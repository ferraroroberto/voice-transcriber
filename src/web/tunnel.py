"""Shared Cloudflare named-tunnel lifecycle: read the configured hostname,
spawn ``cloudflared``, and persist the public URL.

Both the tray (``app/tray/tray.py``, auto-spawned as part of normal
``tray.bat`` startup) and the headless ``scripts/run_named_tunnel.py``
front the same webapp through the same ``cloudflared tunnel --config …
run`` process and the same ``webapp/last_tunnel_url.txt`` persistence
(with ``?token=…`` appended when an ``auth_token`` is configured) — this
module is the one place that lives so a fix lands once instead of twice.
Teardown of the spawned process goes through
``src.runtime.process_supervisor.stop_popen``, the single owner of the
CTRL_BREAK/terminate/kill ladder.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import IO, Optional

import yaml

from src import runtime_files
from src.no_window import NO_WINDOW
from src.settings.webapp_config import append_auth_token, load_webapp_config

logger = logging.getLogger(__name__)

# cloudflared's own --logfile appends forever, so the tray pipes its output
# through a size-rotated file instead: at most (1 + LOG_BACKUP_COUNT) files of
# LOG_MAX_BYTES each, 4 MiB in all, however long the tunnel stays up.
LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUP_COUNT = 3


class CloudflaredNotFoundError(RuntimeError):
    """``cloudflared`` isn't on PATH."""


def read_tunnel_hostname(config_path: Path) -> Optional[str]:
    """Pull the first ``ingress[].hostname`` out of a cloudflared config.

    Returns ``None`` when the file is missing or unparseable — callers
    treat either case as "no tunnel" and skip spawning cloudflared.
    """
    if not config_path.exists():
        return None
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning(f"⚠️  Could not parse {config_path}: {exc}")
        return None
    for entry in data.get("ingress") or []:
        if isinstance(entry, dict) and entry.get("hostname"):
            return str(entry["hostname"]).strip()
    return None


def configured_auth_token() -> str:
    """The bearer token from ``webapp_config.json``, re-read at call time.

    An unreadable config yields ``""`` — so a launcher gating on
    :func:`publish_refusal_reason` fails closed rather than open.
    """
    try:
        return (load_webapp_config().auth_token or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"could not read auth_token: {exc}")
        return ""


def publish_refusal_reason(auth_token: str) -> Optional[str]:
    """Return why the tunnel must not be published, or ``None`` to proceed.

    With an empty ``auth_token`` the bearer middleware refuses every remote
    caller, so a tunnel published without one would only serve 401s; refusing
    the spawn says why up front instead. Every caller of :func:`spawn_cloudflared` (the tray's
    ``ServiceSupervisor`` and ``scripts/run_named_tunnel.py``) refuses the
    spawn and surfaces the reason.
    """
    if not (auth_token or "").strip():
        return (
            "no auth_token configured — refusing to publish the webapp on a "
            "public hostname without one. Run scripts/gen_token.py, then "
            "start the tunnel again."
        )
    return None


def open_rotating_log(
    log_file: Path,
    *,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
) -> logging.Logger:
    """A private logger that writes bare lines to a size-rotated ``log_file``.

    Not registered with the logging manager and not propagating, so
    cloudflared's output never lands in the app's own log.
    """
    runtime_files.make_dirs(log_file.parent)
    handler = runtime_files.rotating_log_handler(log_file, max_bytes, backup_count)
    handler.setFormatter(logging.Formatter("%(message)s"))
    sink = logging.Logger("cloudflared.output", level=logging.INFO)
    sink.propagate = False
    sink.addHandler(handler)
    return sink


def pump_output(stream: IO[str], sink: logging.Logger) -> None:
    """Copy ``stream`` into ``sink`` line by line until EOF, then close the sink.

    EOF arrives when cloudflared exits, so the thread ends with the process.
    """
    try:
        for line in stream:
            sink.info(line.rstrip("\r\n"))
    except (OSError, ValueError) as exc:
        logger.debug(f"cloudflared output pump stopped: {exc}")
    finally:
        for handler in list(sink.handlers):
            handler.close()
            sink.removeHandler(handler)


def spawn_cloudflared(
    config_path: Path,
    cwd: Path,
    *,
    capture_output: bool = False,
    log_file: Optional[Path] = None,
) -> subprocess.Popen:
    """Start ``cloudflared tunnel --config <config_path> run``.

    Raises ``CloudflaredNotFoundError`` when the binary isn't on PATH.
    ``capture_output=True`` (the headless script, which streams the log to
    its own stdout) pipes stdout+stderr merged as text; the tray's
    fire-and-forget use passes ``log_file`` to keep the connection log, which
    a background thread writes through a size-rotated file (see
    :data:`LOG_MAX_BYTES`). With neither, the output goes to ``DEVNULL``.
    """
    bin_path = shutil.which("cloudflared")
    if bin_path is None:
        raise CloudflaredNotFoundError(
            "cloudflared not found on PATH. Install: "
            "winget install Cloudflare.cloudflared"
        )
    cmd = [bin_path, "tunnel", "--config", str(config_path), "run"]
    sink: Optional[logging.Logger] = None
    if log_file is not None and not capture_output:
        try:
            sink = open_rotating_log(log_file)
        except (OSError, ValueError) as exc:
            logger.warning(f"⚠️  Could not open {log_file}, tunnel log disabled: {exc}")
    logger.info(f"🌐 Starting cloudflared: {' '.join(cmd)}")
    kw: dict = dict(cwd=str(cwd))
    if capture_output or sink is not None:
        kw.update(
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    else:
        kw.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW
    proc = subprocess.Popen(cmd, **kw)
    if sink is not None:
        threading.Thread(
            target=pump_output, args=(proc.stdout, sink), name="cloudflared-log", daemon=True
        ).start()
    return proc


def persist_tunnel_url(hostname: str, url_file: Path) -> None:
    """Write the public URL (with ``?token=…`` when configured) to
    ``url_file`` so external tooling (the launcher hub) can find it."""
    url = f"https://{hostname}"
    token = configured_auth_token()
    if token:
        url = append_auth_token(url, token)
    try:
        runtime_files.make_dirs(url_file.parent)
        runtime_files.save_text(url_file, url + "\n")
        logger.info(f"📡 Tunnel URL → {url_file}")
        logger.info(f"   https://{hostname}")
        if token:
            logger.info(
                "🔐 auth_token is set — the URL above includes ?token=… so "
                "the phone bootstraps on first load."
            )
    except OSError as exc:
        logger.warning(f"⚠️  Could not write {url_file}: {exc}")


def remove_tunnel_url_file(url_file: Path) -> None:
    """Delete the persisted URL file, if any — so a dead tunnel doesn't
    leave a stale URL for external tooling to pick up."""
    try:
        if url_file.exists():
            url_file.unlink()
    except OSError:
        pass
