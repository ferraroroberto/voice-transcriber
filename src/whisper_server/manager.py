"""Whisper-server process manager — mirrors `local-llm-hub/src/backend_process.py`.

One singleton process per project, keyed by `config/whisper_server.yaml`.
The port is fixed, so the OS guarantees mutual exclusion. When someone else
already holds it, the listener is identified first (`identity.py`): a
speech-recognition backend is adopted, reported as EXTERNAL and never stopped;
anything else is not "running", and `start()` refuses with the reason.

When setup recorded that a hub on this PC serves speech recognition
(`src/hub/asr_choice.py`), an empty port is left empty: nothing is spawned, so the
hub's backend can still bind it while its model loads.
"""

from __future__ import annotations

# Standard library imports
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

# Third-party imports
import requests
import yaml

from src import runtime_files
from src.hub.asr_choice import CHOICE_UNKNOWN, AsrChoice, load_asr_choice
from src.hub.asr_choice import FILE_NAME as ASR_CHOICE_FILE
from src.runtime.process_supervisor import (
    OWNERSHIP_EXTERNAL,
    OWNERSHIP_NONE,
    OWNERSHIP_OURS,
    is_port_in_use,
    ownership_of,
    spawn_managed,
    stop_pid,
    stop_popen,
    wait_until_ready,
)
from src.safe_files.safe_paths import path_inside
from src.whisper_server.identity import (
    ENGINE_WHISPER_CPP,
    LISTENER_ASR,
    LISTENER_NONE,
    LISTENER_NOT_ASR,
    LISTENER_UNCONFIRMED,
    identify_listener,
)

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover - psutil is listed in the root requirements
    psutil = None  # type: ignore

logger = logging.getLogger(__name__)

# Valid values for `mode` in whisper_server.yaml. Default is MODE_EXTERNAL:
# MODE_LOCAL hard-fails at the next (re)start if a sibling
# project happens to be holding the mutex-shared port, which is a silent
# regression waiting to happen; only the committed whisper_server.yaml is
# authoritative, this default is just the safe fallback for a config that
# omits `mode` entirely.
MODE_LOCAL = "local"        # we own the server — refuse if host:port is externally held
MODE_EXTERNAL = "external"  # reuse an already-running server if present, else spawn
_VALID_MODES = (MODE_LOCAL, MODE_EXTERNAL)

# `ServerStatus.hub_asr`, set only while nothing listens and the hub's ASR was chosen.
HUB_ASR_WAITING = "waiting"      # its backend belongs on this port and is not there yet
HUB_ASR_ELSEWHERE = "elsewhere"  # its backend listens on another port

# Stop-ladder grace periods. Unmeasured estimates: a CUDA model unload plus
# buffered-log flush can take several seconds, so terminate gets a generous
# window before the hard kill; kill only waits for the OS to reap the process.
STOP_TERMINATE_TIMEOUT_S = 8
STOP_KILL_TIMEOUT_S = 5


@dataclass(frozen=True)
class ServerConfig:
    host: str
    bind_host: str
    port: int
    binary_path: Path
    model_path: Path
    args: List[str]
    pid_file: Path
    log_ring_size: int
    startup_timeout_seconds: float
    poll_interval_seconds: float
    request_timeout_seconds: float
    project_root: Path
    mode: str = MODE_EXTERNAL
    asr_choice: Optional[AsrChoice] = None  # None when setup never asked a hub

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def log_file(self) -> Path:
        """Where the spawned server's stdout/stderr lands — beside the PID file.

        A file (not a pipe) so a later CLI process can read it and the server
        keeps a valid stdout after the process that spawned it exits.
        """
        return self.pid_file.with_suffix(".log")


@dataclass
class ServerStatus:
    running: bool
    ownership: str  # OWNERSHIP_* constant
    pid: Optional[int] = None
    port: Optional[int] = None
    base_url: Optional[str] = None
    detail: str = ""
    listener: str = LISTENER_NONE  # LISTENER_* constant: what holds the port
    engine: Optional[str] = None  # of an ASR listener
    model: Optional[str] = None  # None when that listener does not report one
    hub_asr: str = ""  # HUB_ASR_* constant, or empty


@dataclass
class ServerDescription:
    """Everything a user might want to see to confirm *what* is serving.

    Populated from (a) the static config (model path, args), (b) the model
    file on disk (size), (c) the running process (RSS memory, if ours) and
    (d) the captured whisper.cpp startup log lines (backend, params). Any
    field may be `None` when the data is not available (e.g. server not
    running, log not yet drained, psutil missing).
    """

    # --- static config --------------------------------------------------
    mode: str
    model_path: Path
    model_filename: str
    model_display_name: str
    model_size_bytes: Optional[int]
    model_exists: bool
    binary_path: Path
    binary_exists: bool
    host: str
    port: int
    base_url: str
    extra_args: List[str]
    threads: Optional[int]
    processors: Optional[int]
    inference_path: Optional[str]

    # --- runtime --------------------------------------------------------
    pid: Optional[int]
    ownership: str
    running: bool
    process_rss_bytes: Optional[int]
    # Parsed from whisper.cpp's startup log lines — see `_parse_runtime_info`.
    runtime_info: Dict[str, str]
    # What an ASR listener says about itself.
    engine: Optional[str] = None
    served_model: Optional[str] = None

    @property
    def serving_name(self) -> str:
        """The model to show: an external backend's own report wins over the
        configured whisper model, which is not what is serving then."""
        if self.ownership == OWNERSHIP_EXTERNAL and self.served_model:
            return f"{self.engine}: {self.served_model}"
        return self.model_display_name

    def summary_line(self) -> str:
        """One-line human summary — used in GUI status labels and toasts."""
        if self.serving_name != self.model_display_name:
            return self.serving_name
        mem = (
            f", {_human_bytes(self.process_rss_bytes)} RSS"
            if self.process_rss_bytes is not None
            else ""
        )
        size = (
            f" ({_human_bytes(self.model_size_bytes)})"
            if self.model_size_bytes is not None
            else ""
        )
        return f"{self.model_display_name}{size}{mem}"

    def multiline(self) -> List[str]:
        """Multi-line block used by the CLI `server status` output."""
        lines: List[str] = []
        lines.append(f"📐 mode      : {self.mode}")
        if self.ownership == OWNERSHIP_EXTERNAL and self.engine:
            lines.append(
                f"🔌 serving   : {self.engine}: {self.served_model or '(model not reported)'}"
            )
        lines.append(f"🧠 model     : {self.model_display_name}")
        lines.append(f"   path      : {self.model_path}")
        if self.model_size_bytes is not None:
            lines.append(f"   size      : {_human_bytes(self.model_size_bytes)}")
        elif not self.model_exists:
            lines.append("   size      : (file missing)")
        lines.append(f"🛠️  binary    : {self.binary_path}"
                     + ("" if self.binary_exists else "  (missing)"))
        lines.append(f"🌐 endpoint  : {self.base_url}"
                     + (self.inference_path or ""))
        thread_bits = []
        if self.threads is not None:
            thread_bits.append(f"threads={self.threads}")
        if self.processors is not None:
            thread_bits.append(f"processors={self.processors}")
        if thread_bits:
            lines.append(f"⚙️  runtime   : {', '.join(thread_bits)}")
        if self.process_rss_bytes is not None:
            lines.append(f"💾 memory    : {_human_bytes(self.process_rss_bytes)} (pid {self.pid})")
        if self.runtime_info:
            for key, value in self.runtime_info.items():
                lines.append(f"   {key:<10}: {value}")
        return lines


_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def _human_bytes(n: Optional[int]) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in _SIZE_UNITS:
        if size < 1024 or unit == _SIZE_UNITS[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{n} B"


# Recognised lines in whisper.cpp's stderr on startup. The values carry
# exactly the information users want to eyeball to confirm the model:
# backend (CPU vs CUDA/Metal), model type + param count, languages. Keys are
# stable, human-readable labels; values are the tails of the matching lines.
_RUNTIME_PATTERNS: List[tuple[str, "re.Pattern[str]"]] = [
    ("backend",    re.compile(r"whisper_backend_init[^:]*:\s*(.+)$")),
    ("model type", re.compile(r"whisper_model_load:\s*type\s*=\s*(.+)$")),
    ("params",     re.compile(r"whisper_model_load:\s*(?:model\s+size|n_params)\s*=\s*(.+)$")),
    ("mem used",   re.compile(r"whisper_model_load:\s*model ctx\s*=\s*(.+)$")),
    ("languages",  re.compile(r"whisper_model_load:\s*n_langs\s*=\s*(.+)$")),
    ("system",     re.compile(r"system_info:\s*(.+)$")),
]


def _parse_runtime_info(log_lines: List[str]) -> Dict[str, str]:
    """Scan the captured server log for whisper.cpp's one-shot diagnostics.

    Later matches win — the server re-logs on each model reload, so the most
    recent line is the authoritative one.
    """
    found: Dict[str, str] = {}
    for line in log_lines:
        for label, pattern in _RUNTIME_PATTERNS:
            m = pattern.search(line)
            if m:
                found[label] = m.group(1).strip()
    return found


_LOG_HEAD_BYTES = 64 * 1024
_LOG_TAIL_BYTES = 512 * 1024


def _read_log_lines(path: Path, *, tail: bool) -> List[str]:
    """Read the first (`tail=False`) or last (`tail=True`) chunk of the server
    log as lines. Bounded so a server that has been up for days stays cheap
    to inspect. Missing/unreadable file → ``[]``."""
    try:
        with open(path, "rb") as fh:
            if tail:
                size = fh.seek(0, os.SEEK_END)
                fh.seek(max(0, size - _LOG_TAIL_BYTES))
                raw = fh.read()
                lines = raw.decode("utf-8", errors="replace").splitlines()
                # A mid-file seek lands inside a line — drop the fragment.
                return lines[1:] if size > _LOG_TAIL_BYTES else lines
            return fh.read(_LOG_HEAD_BYTES).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _infer_display_name(model_filename: str) -> str:
    """`ggml-large-v3-turbo.bin` → `large-v3-turbo`."""
    stem = model_filename
    for suffix in (".bin", ".gguf"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    if stem.startswith("ggml-"):
        stem = stem[len("ggml-"):]
    return stem or model_filename


def _parse_args_flags(args: List[str]) -> Dict[str, Optional[str]]:
    """Pull a handful of known flags out of the extra-args list."""
    out: Dict[str, Optional[str]] = {
        "threads": None,
        "processors": None,
        "inference-path": None,
    }
    i = 0
    while i < len(args):
        token = args[i]
        if token in ("--threads", "-t") and i + 1 < len(args):
            out["threads"] = args[i + 1]
            i += 2
            continue
        if token in ("--processors", "-p") and i + 1 < len(args):
            out["processors"] = args[i + 1]
            i += 2
            continue
        if token == "--inference-path" and i + 1 < len(args):
            out["inference-path"] = args[i + 1]
            i += 2
            continue
        i += 1
    return out


def _resolve_binary(project_root: Path, raw: str) -> Path:
    p = (project_root / raw).resolve()
    if p.exists():
        return p
    if sys.platform == "win32" and not raw.endswith(".exe"):
        alt = p.with_suffix(".exe")
        if alt.exists():
            return alt
    return p  # return the non-existent path; caller decides


def load_config(config_path: Optional[Path] = None) -> ServerConfig:
    """Load `config/whisper_server.yaml` from the project root (or an override).

    The project root is the directory containing `src/`.
    """
    project_root = Path(__file__).resolve().parent.parent.parent
    if config_path is None:
        config_path = project_root / "config" / "whisper_server.yaml"
    else:
        config_path = Path(config_path).resolve()

    raw: Dict[str, Any] = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

    server = raw.get("server") or {}
    binary = raw.get("binary") or {}
    model = raw.get("model") or {}
    health = raw.get("health") or {}

    mode = str(raw.get("mode", MODE_EXTERNAL)).strip().lower()
    if mode not in _VALID_MODES:
        raise ValueError(
            f"whisper_server.yaml `mode` must be one of {_VALID_MODES}, got {mode!r}"
        )

    return ServerConfig(
        host=str(server.get("host", "127.0.0.1")),
        bind_host=str(server.get("bind_host", "127.0.0.1")),
        port=int(server.get("port", 8090)),
        binary_path=_resolve_binary(project_root, str(binary.get("path", "vendor/whisper.cpp/whisper-server"))),
        model_path=(project_root / str(model.get("path", "vendor/whisper.cpp/models/ggml-large-v3-turbo.bin"))).resolve(),
        args=list(raw.get("args", []) or []),
        # The app writes and deletes this file (and its .log sibling), so a
        # value that leads outside the project is refused.
        pid_file=path_inside(project_root, str(raw.get("pid_file", ".whisper_server.pid"))),
        log_ring_size=int(raw.get("log_ring_size", 1000)),
        startup_timeout_seconds=float(health.get("startup_timeout_seconds", 60)),
        poll_interval_seconds=float(health.get("poll_interval_seconds", 0.5)),
        request_timeout_seconds=float(health.get("request_timeout_seconds", 1.5)),
        project_root=project_root,
        mode=mode,
        asr_choice=load_asr_choice(config_path.parent / ASR_CHOICE_FILE),
    )


class WhisperServerManager:
    """Start / stop / health-check a local whisper.cpp server."""

    def __init__(self, config: Optional[ServerConfig] = None) -> None:
        self.config: ServerConfig = config or load_config()
        self._proc: Optional[subprocess.Popen] = None
        self._session = requests.Session()

    # ------------------------------------------------------------------ status

    def is_reachable(self) -> bool:
        """HTTP health check — whisper.cpp server answers 200 on `/`."""
        url = self.config.base_url + "/"
        try:
            # security-exempt: base_url is the owner's whisper-server address from config, a loopback sibling; no request names it
            # probe-fake-exempt: comment-only change, the probe behaves as before
            r = self._session.get(url, timeout=self.config.request_timeout_seconds)
            return r.status_code == 200
        except requests.RequestException:
            return False

    def is_port_in_use(self) -> bool:
        """Low-level port probe — works even if HTTP is not yet listening."""
        return is_port_in_use(self.config.host, self.config.port)

    def status(self) -> ServerStatus:
        held = self.is_port_in_use()
        ownership = ownership_of(self._proc, reachable=held)
        port, base_url = self.config.port, self.config.base_url

        if ownership == OWNERSHIP_OURS:
            return ServerStatus(
                running=True,
                ownership=ownership,
                pid=self._proc.pid,
                port=port,
                base_url=base_url,
                detail="running (started by this process)",
                listener=LISTENER_ASR,
                engine=ENGINE_WHISPER_CPP,
                model=_infer_display_name(self.config.model_path.name),
            )

        if not held:
            hub_asr, detail = self._idle_state()
            return ServerStatus(
                running=False,
                ownership=ownership,
                port=port,
                base_url=base_url,
                detail=detail,
                hub_asr=hub_asr,
            )

        found = identify_listener(
            self._session, base_url, self.config.request_timeout_seconds
        )
        if found.kind == LISTENER_ASR:
            served = " ".join(part for part in (found.engine, found.model) if part)
            note = f", {found.note}" if found.note else ""
            return ServerStatus(
                running=True,
                ownership=ownership,
                pid=self._adopted_pid(),
                port=port,
                base_url=base_url,
                detail=f"running (external — started elsewhere: {served}{note})",
                listener=found.kind,
                engine=found.engine,
                model=found.model,
            )

        what = (
            "a listener that is not speech recognition"
            if found.kind == LISTENER_NOT_ASR
            else "a listener that could not be identified"
        )
        return ServerStatus(
            running=False,
            ownership=OWNERSHIP_NONE,
            port=port,
            base_url=base_url,
            detail=f"port {port} is held by {what} ({found.note})",
            listener=found.kind,
        )

    def _idle_state(self) -> tuple[str, str]:
        """``(hub_asr, detail)`` for a port nothing listens on."""
        choice = self.config.asr_choice
        if choice is None or not choice.hub_asr_url:
            return "", "not running"
        port = self.config.port
        if choice.asr_port not in (None, port):
            return HUB_ASR_ELSEWHERE, (
                f"not started: the hub at {choice.hub_asr_url} serves speech "
                f"recognition on port {choice.asr_port}"
            )
        return HUB_ASR_WAITING, (
            f"waiting for the hub's ASR on port {port} (setup chose the hub at "
            f"{choice.hub_asr_url}, so whisper.cpp is not started)"
        )

    # ------------------------------------------------------------------- start

    def start(self, wait: bool = True) -> ServerStatus:
        """Start the server, honouring the configured `mode`.

        - `mode=local`: refuse to reuse an externally-held port. If
          something else is already bound to host:port, raise
          `RuntimeError` so the caller can surface the conflict.
        - `mode=external`: reuse an already-running speech-recognition
          backend untouched; fall back to spawning our own when nothing is
          listening so the app still works without the sibling hub.

        With the hub's ASR chosen by setup, an empty port is returned as it
        is: nothing is spawned.

        In both modes a port held by anything that did not identify itself
        as speech recognition raises `RuntimeError`: nothing is spawned
        against it.

        Idempotent — returns the current status when the server is already
        ours.
        """
        current = self.status()
        if current.running and current.ownership == OWNERSHIP_OURS:
            logger.info(f"ℹ️  Whisper server already {current.detail}")
            return current
        self._refuse_foreign_listener(current)
        if current.running:  # externally held
            if self.config.mode == MODE_EXTERNAL:
                logger.info(
                    f"🔗 Reusing external ASR at {current.base_url}: {current.engine} "
                    f"{current.model or '(model not reported)'} (mode=external)"
                )
                return current
            raise RuntimeError(
                f"❌ Port {self.config.port} is already in use by another process "
                f"(mode=local refuses to share). Stop the other server first, or "
                f"switch `mode: external` in whisper_server.yaml to reuse it."
            )

        if current.hub_asr:
            logger.info(f"⏳ Whisper server {current.detail}")
            return current
        choice = self.config.asr_choice
        if choice is not None and choice.choice == CHOICE_UNKNOWN:
            logger.warning(
                f"⚠️  Speech recognition choice is unknown ({choice.reason}); starting "
                "whisper.cpp. Rerun scripts/setup_assets.py once the hub is up."
            )

        self._validate_paths()
        self._spawn()

        if wait:
            self._wait_until_ready()

        return self.status()

    def _spawn(self) -> None:
        """Launch whisper.cpp, capturing its output, and record its PID."""
        cmd = self._build_command()
        logger.info(f"🚀 Starting whisper-server: {' '.join(str(c) for c in cmd)}")

        extra_env: Dict[str, str] = {}
        if sys.platform == "win32":
            # Let the binary find sibling CUDA DLLs.
            extra_env["PATH"] = (
                str(self.config.binary_path.parent)
                + os.pathsep
                + os.environ.get("PATH", "")
            )

        try:
            # Output goes to a file the child owns outright, so it outlives
            # this process (`scripts/server.bat start` exits right after spawning)
            # and `scripts/server.bat logs` / `status` can read it later.
            log_handle = runtime_files.open_for_write(self.config.log_file, "wb")
        except OSError as e:
            raise RuntimeError(
                f"❌ cannot open whisper-server log {self.config.log_file}: {e}"
            ) from e

        try:
            self._proc = spawn_managed(
                cmd,
                name="whisper-server",
                cwd=self.config.project_root,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                extra_env=extra_env,
                not_found_message=lambda _exc: (
                    f"❌ whisper-server binary not found: {self.config.binary_path}"
                ),
            )
        finally:
            log_handle.close()  # the child holds its own inherited handle

        self._write_pid_file(self._proc.pid)

    def _refuse_foreign_listener(self, current: ServerStatus) -> None:
        """Raise when the port is held by anything but speech recognition."""
        if current.listener not in (LISTENER_NOT_ASR, LISTENER_UNCONFIRMED):
            return
        retry = (
            " If it is still starting up, try again."
            if current.listener == LISTENER_UNCONFIRMED
            else ""
        )
        message = (
            f"❌ Not starting whisper.cpp: {current.detail}. Stop that process "
            f"or free port {self.config.port}.{retry}"
        )
        logger.warning(message)
        raise RuntimeError(message)

    # -------------------------------------------------------------------- stop

    def stop(self) -> ServerStatus:
        """Stop the server we started. Never touches an EXTERNAL server.

        "We started" includes an earlier process of this project (e.g. a
        previous `scripts/server.bat start`): the PID file it wrote identifies it.
        """
        status = self.status()
        # A server of ours that stopped answering is unidentified, not external,
        # so a held port with no child of this process is checked the same way.
        if status.ownership == OWNERSHIP_EXTERNAL or (
            self._proc is None and status.listener != LISTENER_NONE
        ):
            adopted = self._adopted_pid()
            if adopted is None:
                logger.info(
                    f"✋ Leaving the listener on port {self.config.port} running (not ours)"
                )
                return status
            self._stop_pid(adopted)
            self._clear_pid_file()
            return ServerStatus(
                running=False,
                ownership=OWNERSHIP_NONE,
                port=self.config.port,
                base_url=self.config.base_url,
                detail="stopped",
            )
        if not status.running or self._proc is None:
            logger.info("ℹ️  Whisper server was not running")
            self._clear_pid_file()
            return ServerStatus(
                running=False,
                ownership=OWNERSHIP_NONE,
                port=self.config.port,
                base_url=self.config.base_url,
                detail="not running",
            )

        p = self._proc
        try:
            stop_popen(
                p,
                name="whisper-server",
                terminate_timeout=STOP_TERMINATE_TIMEOUT_S,
                kill_timeout=STOP_KILL_TIMEOUT_S,
            )
        finally:
            self._proc = None
            self._clear_pid_file()

        return ServerStatus(
            running=False,
            ownership=OWNERSHIP_NONE,
            port=self.config.port,
            base_url=self.config.base_url,
            detail="stopped",
        )

    # -------------------------------------------------------------- diagnostics

    def log_lines(self) -> List[str]:
        """Tail of the log of the server this project spawned (this process
        or an earlier one). Empty when nothing of ours is serving — the file
        would otherwise describe a long-dead run next to someone else's server."""
        if self._proc is None and self._adopted_pid() is None:
            return []
        return _read_log_lines(self.config.log_file, tail=True)[-self.config.log_ring_size:]

    def describe(self, status: Optional[ServerStatus] = None) -> ServerDescription:
        """Collect everything that identifies *what* is serving.

        Safe to call when the server is not running — static fields come
        from the config, runtime fields are `None`. When the server is
        ours, process RSS is read via `psutil`; when it's external, we
        still show the config and whatever log lines we've captured.
        """
        if status is None:
            status = self.status()

        model_path = self.config.model_path
        try:
            model_size: Optional[int] = (
                model_path.stat().st_size if model_path.exists() else None
            )
        except OSError:
            model_size = None

        args_flags = _parse_args_flags(self.config.args)

        rss: Optional[int] = None
        target_pid = status.pid
        if target_pid is not None and psutil is not None:
            try:
                rss = psutil.Process(target_pid).memory_info().rss
            except (psutil.Error, OSError):
                rss = None

        # whisper.cpp prints its diagnostics once at startup, so read the head
        # of the log too — per-request output pushes them out of the tail.
        log = self.log_lines()
        head = _read_log_lines(self.config.log_file, tail=False) if log else []
        runtime_info = _parse_runtime_info(head + log)

        return ServerDescription(
            mode=self.config.mode,
            model_path=model_path,
            model_filename=model_path.name,
            model_display_name=_infer_display_name(model_path.name),
            model_size_bytes=model_size,
            model_exists=model_path.exists(),
            binary_path=self.config.binary_path,
            binary_exists=self.config.binary_path.exists(),
            host=self.config.host,
            port=self.config.port,
            base_url=self.config.base_url,
            extra_args=list(self.config.args),
            threads=int(args_flags["threads"]) if args_flags["threads"] else None,
            processors=int(args_flags["processors"]) if args_flags["processors"] else None,
            inference_path=args_flags["inference-path"],
            pid=status.pid,
            ownership=status.ownership,
            running=status.running,
            process_rss_bytes=rss,
            runtime_info=runtime_info,
            engine=status.engine,
            served_model=status.model,
        )

    # ------------------------------------------------------------------ helpers

    def _validate_paths(self) -> None:
        if not self.config.binary_path.exists():
            raise RuntimeError(
                f"❌ whisper-server binary not found at {self.config.binary_path}. "
                f"Build or install whisper.cpp into "
                f"{self.config.binary_path.parent.relative_to(self.config.project_root)}."
            )
        if not self.config.model_path.exists():
            raise RuntimeError(
                f"❌ whisper model file not found at {self.config.model_path}. "
                f"Download it with whisper.cpp's `download-ggml-model` script."
            )

    def _build_command(self) -> List[str]:
        cmd: List[str] = [
            str(self.config.binary_path),
            "--host", self.config.bind_host,
            "--port", str(self.config.port),
            "--model", str(self.config.model_path),
        ]
        cmd.extend(self.config.args)
        return cmd

    def _adopted_pid(self) -> Optional[int]:
        """PID from our PID file when it provably still names *our* server.

        The file alone can be stale (PID reuse), so the process must also be
        running the configured binary and listening on the configured port —
        otherwise it is someone else's and stays hands-off.
        """
        pid = self._read_pid_file()
        if pid is None or psutil is None:
            return None
        try:
            proc = psutil.Process(pid)
            if os.path.normcase(os.path.realpath(proc.exe())) != os.path.normcase(
                os.path.realpath(self.config.binary_path)
            ):
                return None
            connections = proc.net_connections(kind="inet")
        except (psutil.Error, OSError):
            return None
        for conn in connections:
            if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == self.config.port:
                return pid
        return None

    def _stop_pid(self, pid: int) -> None:
        """terminate() -> kill() ladder for a process we did not Popen here."""
        stop_pid(
            pid,
            name="whisper-server",
            terminate_timeout=STOP_TERMINATE_TIMEOUT_S,
            kill_timeout=STOP_KILL_TIMEOUT_S,
        )

    def _wait_until_ready(self) -> None:
        def _not_alive_message() -> str:
            tail = "\n".join(self.log_lines()[-20:])
            return f"❌ whisper-server exited before becoming ready.\nLast output:\n{tail}"

        wait_until_ready(
            still_alive=lambda: self._proc is not None and self._proc.poll() is None,
            is_reachable=self.is_reachable,
            timeout_seconds=self.config.startup_timeout_seconds,
            poll_interval_seconds=self.config.poll_interval_seconds,
            not_alive_message=_not_alive_message,
            timeout_message=(
                f"❌ whisper-server did not become ready within "
                f"{self.config.startup_timeout_seconds}s"
            ),
        )
        logger.info(f"✅ Whisper server ready at {self.config.base_url}")

    def _write_pid_file(self, pid: int) -> None:
        try:
            runtime_files.save_text(self.config.pid_file, str(pid))
        except OSError as e:
            logger.warning(f"⚠️  Could not write PID file {self.config.pid_file}: {e}")

    def _clear_pid_file(self) -> None:
        try:
            if self.config.pid_file.exists():
                # security-exempt: load_config keeps pid_file inside the project folder; no page or API writes it
                self.config.pid_file.unlink()
        except OSError as e:
            logger.warning(f"⚠️  Could not remove PID file {self.config.pid_file}: {e}")

    def _read_pid_file(self) -> Optional[int]:
        try:
            if self.config.pid_file.exists():
                return int(self.config.pid_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        return None
