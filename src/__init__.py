"""Logic layer — audio capture, HTTP client, app config, diagnostics.

UI surfaces (`app/tray/`, `app/cli/`, `app/webapp/`) consume this package;
nothing in here imports any UI framework. See `CLAUDE.md` for the
`src/` ↔ `app/` split convention shared across the monorepo.
"""

# The shared helpers (`from src.<name> import ...`) come from the pinned fleet-helpers package; a file of the
# same name in this folder wins. Keep this block first: project-scaffolding's docs/helpers-package.md.
import importlib.util
import sys

_can_install = sys.prefix != sys.base_prefix and importlib.util.find_spec("pip") is not None
if importlib.util.find_spec("fleet_helpers") is None and _can_install:
    # Code pulled onto a .venv from before the pin: install that one line, once. Elsewhere (setup on the
    # system Python) a module that needs no helper still runs, and one that does fails naming it.
    import subprocess
    from pathlib import Path

    _reqs = Path(__file__).resolve().parent.parent / "requirements.txt"
    _lines = _reqs.read_text(encoding="utf-8").splitlines() if _reqs.is_file() else []
    # no-window-exempt: runs before the package that holds the shared constant is installed
    _NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    _PIN_TIMEOUT_S = 120  # one small wheel over HTTPS; past this the start fails with pip's error
    for _pin in [ln.strip() for ln in _lines if ln.startswith("fleet-helpers")]:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", _pin], check=True,
                       timeout=_PIN_TIMEOUT_S, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    importlib.invalidate_caches()
if importlib.util.find_spec("fleet_helpers") is not None:
    import fleet_helpers

    __path__.append(fleet_helpers.MODULES)

from src.audio.recorder import AudioRecorder, RecordingError
from src.hub.transcription_client import (
    TranscriptionClient,
    TranscriptionError,
    build_transcription_client,
    transcription_unavailable_reason,
)
from src.runtime.diagnostics import (
    BACKEND_CPU,
    BACKEND_CUDA,
    BACKEND_CUDA_BUILD,
    BACKEND_UNKNOWN,
    PortOwner,
    app_log_handler,
    attach_app_log_handler,
    infer_backend,
    port_owner,
)
from src.settings.app_config import (
    WHISPER_LANGUAGES,
    AppConfig,
    load_app_config,
    resolve_iso,
)

__all__ = [
    "AppConfig",
    "AudioRecorder",
    "BACKEND_CPU",
    "BACKEND_CUDA",
    "BACKEND_CUDA_BUILD",
    "BACKEND_UNKNOWN",
    "PortOwner",
    "RecordingError",
    "TranscriptionClient",
    "TranscriptionError",
    "WHISPER_LANGUAGES",
    "build_transcription_client",
    "transcription_unavailable_reason",
    "resolve_iso",
    "app_log_handler",
    "attach_app_log_handler",
    "infer_backend",
    "load_app_config",
    "port_owner",
]
