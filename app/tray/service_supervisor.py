"""Owns the tray's three background service lifecycles.

Kept apart from ``TrayApp`` so the three lifecycles — the whisper-server
subprocess, the uvicorn webapp, and the optional named cloudflared tunnel
in front of it — are started together on launch and torn down together
(tunnel first, so the public URL goes 5xx immediately) on quit.
``TrayApp`` supplies a ``notify`` callback for the toasts each lifecycle
transition surfaces, and reads status/labels back through this object
instead of touching ``WhisperServerManager``/``WebappManager`` directly.
"""

from __future__ import annotations

# Standard library imports
import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from app.webapp.manager import WebappManager
from app.webapp.manager import load_config as load_webapp_runtime_config
from src import AppConfig
from src.runtime.process_supervisor import stop_popen
from src.settings.webapp_config import load_webapp_config
from src.web import tunnel_switch
from src.web.tunnel import (
    CloudflaredNotFoundError,
    persist_tunnel_url,
    publish_refusal_reason,
    read_tunnel_hostname,
    remove_tunnel_url_file,
    spawn_cloudflared,
)
from src.whisper_server import OWNERSHIP_OURS, WhisperServerManager

logger = logging.getLogger(__name__)

Notify = Callable[[str, str], None]


def current_auth_token() -> str:
    """Re-read the bearer token at call-time so a freshly rotated token
    lands in a copied URL (or a tunnel start) without needing a tray
    restart."""
    try:
        return load_webapp_config().auth_token
    except Exception:
        return ""


class ServiceSupervisor:
    """Starts, stops, and reports status for whisper-server, the webapp,
    and the cloudflared tunnel — the tray's three background subsystems."""

    def __init__(
        self,
        config: AppConfig,
        tunnel_config_path: Path,
        tunnel_url_file: Path,
        project_root: Path,
        notify: Notify,
    ) -> None:
        self.config = config
        self.server = WhisperServerManager()
        self.webapp = WebappManager(load_webapp_runtime_config(config.webapp))
        self._notify = notify
        self._tunnel_config_path = tunnel_config_path
        self._tunnel_url_file = tunnel_url_file
        self._project_root = project_root
        self._cloudflared_proc: Optional[subprocess.Popen] = None
        # Cloudflare named tunnel — off unless webapp/tunnel_switch.json turns
        # it on (src/web/tunnel_switch.py). Hostname is read from
        # webapp/cloudflared.yml; a missing config skips the tunnel entirely.
        self.tunnel_hostname: Optional[str] = read_tunnel_hostname(tunnel_config_path)
        self._tunnel_lock = threading.Lock()
        self._tunnel_stop = threading.Event()
        self._tunnel_next_try = 0.0

    # ------------------------------------------------------------- lifecycle

    def start_all(self) -> None:
        """Kick off whichever subsystems are configured, each on its own
        background thread so a slow/failed one doesn't block the others."""
        if not self.server.status().running:
            threading.Thread(target=self.start_server, daemon=True).start()
        if self.webapp.config.enabled:
            threading.Thread(target=self.start_webapp, daemon=True).start()
        if self.tunnel_hostname is not None:
            threading.Thread(target=self._supervise_tunnel, name="tunnel", daemon=True).start()

    def stop_all(self) -> None:
        """Shutdown ordering: tunnel first so the public URL goes 5xx
        immediately while the rest of the cleanup runs, then webapp, then
        whisper-server."""
        self._tunnel_stop.set()
        self.stop_tunnel()
        try:
            webapp_status = self.webapp.status()
            if webapp_status.ownership == OWNERSHIP_OURS:
                self.webapp.stop()
        except Exception as exc:
            logger.debug(f"webapp shutdown failed: {exc}")
        status = self.server.status()
        if status.running and status.ownership == OWNERSHIP_OURS:
            self._notify("Whisper server", "🛑 Stopped")
            # winotify dispatches the toast via a powershell subprocess; give
            # it a moment to spawn before os._exit(0) tears everything down.
            time.sleep(0.5)
            self.server.stop()

    # ------------------------------------------------------------- server

    def start_server(self) -> None:
        try:
            status = self.server.start()
            self._notify("Whisper server", "✅ Running" if status.running else f"⏳ {status.detail}")
        except RuntimeError as e:
            self._notify("Server failed to start", str(e))

    def stop_server(self) -> None:
        self.server.stop()

    def model_label(self) -> str:
        try:
            desc = self.server.describe()
            return f"🧠 {desc.serving_name}"
        except Exception:
            return "🧠 model: ?"

    # ------------------------------------------------------------- webapp

    def start_webapp(self) -> None:
        try:
            self.webapp.start()
            logger.info(f"🌐 Webapp ready at {self.webapp.base_url}")
        except RuntimeError as exc:
            logger.warning(f"⚠️  Webapp failed to start: {exc}")
            self._notify("Webapp failed to start", str(exc))

    def restart_webapp(self) -> None:
        try:
            self.webapp.stop()
            self.webapp.start()
            self._notify("Webapp", f"✅ Restarted at {self.webapp.base_url}")
        except RuntimeError as exc:
            self._notify("Webapp restart failed", str(exc))

    def webapp_label(self) -> str:
        try:
            status = self.webapp.status()
            if status.running:
                return f"🌐 webapp :{status.port}"
            return "🌐 webapp: down"
        except Exception:
            return "🌐 webapp: ?"

    # ------------------------------------------------------------- tunnel

    def _supervise_tunnel(self) -> None:
        """Keep cloudflared matching the switch file until the tray quits."""
        while not self._tunnel_stop.is_set():
            try:
                self.reconcile_tunnel()
            except Exception as exc:  # noqa: BLE001 — the loop must outlive one bad pass
                logger.warning(f"⚠️  tunnel reconcile failed: {exc}")
            self._tunnel_stop.wait(tunnel_switch.RECONCILE_SECONDS)

    def tunnel_running(self) -> bool:
        proc = self._cloudflared_proc
        return proc is not None and proc.poll() is None

    def reconcile_tunnel(self) -> None:
        """Start or stop cloudflared so it matches ``webapp/tunnel_switch.json``."""
        wanted = tunnel_switch.tunnel_wanted()
        with self._tunnel_lock:
            if wanted and not self.tunnel_running():
                if time.monotonic() < self._tunnel_next_try:
                    return
                if self._cloudflared_proc is not None:
                    logger.warning(
                        f"⚠️  cloudflared exited (code={self._cloudflared_proc.returncode}); restarting"
                    )
                    self._cloudflared_proc = None
                logger.info("ℹ️  tunnel switched on — starting cloudflared")
                if not self.start_tunnel():
                    self._tunnel_next_try = time.monotonic() + tunnel_switch.RETRY_AFTER_FAILURE_SECONDS
            elif not wanted:
                if self._cloudflared_proc is not None:
                    logger.info("ℹ️  tunnel switched off — stopping cloudflared")
                # Also with no child: a URL file left by a killed tray is stale.
                self._stop_tunnel_locked()

    def start_tunnel(self) -> bool:
        """Spawn cloudflared against webapp/cloudflared.yml; ``False`` when
        it did not start. Best-effort — a missing cloudflared binary or a
        failed launch is logged but doesn't take the tray down."""
        refusal = publish_refusal_reason(current_auth_token())
        if refusal is not None:
            logger.warning(f"⚠️  Cloudflare tunnel not started: {refusal}")
            self._notify("Cloudflare tunnel", f"Not started — {refusal}")
            return False
        try:
            self._cloudflared_proc = spawn_cloudflared(
                self._tunnel_config_path, self._project_root, log_file=tunnel_switch.LOG_FILE,
            )
        except CloudflaredNotFoundError:
            logger.warning(
                "⚠️  cloudflared not on PATH — public URL won't be reachable. "
                "Install: winget install Cloudflare.cloudflared"
            )
            self._notify(
                "Cloudflare tunnel",
                "cloudflared not on PATH — install via winget",
            )
            return False
        except OSError as exc:
            logger.warning(f"⚠️  cloudflared failed to launch: {exc}")
            self._notify("Cloudflare tunnel", f"Failed to start: {exc}")
            return False
        logger.info(
            f"🌍 Cloudflare tunnel started → https://{self.tunnel_hostname} "
            f"(pid={self._cloudflared_proc.pid})"
        )
        if self.tunnel_hostname is not None:
            persist_tunnel_url(self.tunnel_hostname, self._tunnel_url_file)
        return True

    def stop_tunnel(self) -> None:
        with self._tunnel_lock:
            self._stop_tunnel_locked()

    def _stop_tunnel_locked(self) -> None:
        proc = self._cloudflared_proc
        self._cloudflared_proc = None
        if proc is not None:
            stop_popen(proc, name="cloudflared")
        remove_tunnel_url_file(self._tunnel_url_file)
