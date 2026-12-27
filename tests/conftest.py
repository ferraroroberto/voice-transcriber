"""Shared pytest fixtures.

Most tests in this suite work with isolated temp directories so the
real `config/` and `archive/` trees stay untouched. Fixtures here own
that isolation in one place.
"""

from __future__ import annotations

# Standard library imports
import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock

# Third-party imports
import pytest

# Local
from src import hub_endpoint

# pytest hook: log files inside the checkout go to a temp folder for the run.
from src.logfiles.log_isolation import pytest_configure  # noqa: F401
from src.runtime_data import app_dir_env_var

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The login password hash (src/password.py) is read on every login, so a run
# must never see the live config/app_password.json: point it at a file that
# does not exist. Assigned, not defaulted, so no outer value reaches the live
# file; servers the suite spawns inherit it.
_PASSWORD_DIR = Path(tempfile.mkdtemp(prefix="voice-transcriber-password-"))
os.environ["APP_PASSWORD_FILE"] = str(_PASSWORD_DIR / "app_password.json")
# Created at import, so no fixture can own it: every pytest process (each xdist
# worker included) removes its own folder when it exits.
atexit.register(shutil.rmtree, _PASSWORD_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolate_runtime_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test off the live app's runtime data and archive.

    The per-app directory variable moves everything resolved through
    ``src.runtime_data`` (the restart settings among them) and the archive, in
    this process and in the servers a test spawns.

    Unconditional rather than opt-in: any test can reach
    :mod:`src.history.activity_log` or build an app, and the live folder sits beside
    every other app's data.
    """
    monkeypatch.setenv(app_dir_env_var("voice-transcriber"), str(tmp_path / "runtime"))

    # The activity log resolves its path at import, so the variable above is
    # too late for it.
    from src.history import activity_log as activity_log_mod

    monkeypatch.setattr(
        activity_log_mod, "DEFAULT_DB_PATH", tmp_path / "activity.sqlite3"
    )
    # The usage log has its own per-file override, which would win over the
    # directory variable if the outer environment set it.
    monkeypatch.setenv("VT_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))


@pytest.fixture(autouse=True)
def _isolate_hub_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep every test off this computer's hub address and its running hubs.

    Returns the endpoints file the resolver reads, absent until a test writes it.
    A test of detection itself removes ``FLEET_HUB_DETECT`` and fakes the probe.
    """
    path = tmp_path / "endpoints.toml"
    monkeypatch.setattr(hub_endpoint, "endpoints_path", lambda: path)
    for name in hub_endpoint.DEFAULTS:
        monkeypatch.delenv(hub_endpoint.env_var(name), raising=False)
    monkeypatch.setenv(hub_endpoint.ENV_DETECT, "off")
    return path


@pytest.fixture
def endpoints_file(_isolate_hub_address: Path) -> Path:
    """This test's machine-local ``~/.fleet/endpoints.toml``."""
    return _isolate_hub_address


@pytest.fixture
def project_root() -> Path:
    """Absolute path to the repo root — useful when a test needs to
    read a real committed file (e.g. the sample config)."""
    return PROJECT_ROOT


@pytest.fixture
def sample_polish_payload() -> dict:
    """The committed `config/webapp_config.sample.json` parsed once per
    test. Lets sample-driven tests assert against the canonical first-
    run defaults without re-encoding them in Python."""
    sample = PROJECT_ROOT / "config" / "webapp_config.sample.json"
    return json.loads(sample.read_text(encoding="utf-8"))


@pytest.fixture
def tmp_config_dir(tmp_path: Path) -> Iterator[Path]:
    """Empty temp directory standing in for `config/`. Tests that need
    a sample.json inside it should write one explicitly via
    `write_sample_config`."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    yield cfg_dir


@pytest.fixture
def write_sample_config(tmp_config_dir: Path):
    """Helper that writes a `webapp_config.sample.json` into the temp
    config dir with the supplied payload. Tests use this to exercise
    the "sample is the source of truth" code path under controlled
    input."""

    def _write(payload: dict) -> Path:
        target = tmp_config_dir / "webapp_config.sample.json"
        target.write_text(json.dumps(payload), encoding="utf-8")
        return target

    return _write


# ---------------------------------------------------------------------------
# Webapp fixtures: isolated FastAPI app with all expensive deps stubbed out.
# ---------------------------------------------------------------------------

@pytest.fixture
def webapp_client(tmp_path: Path, monkeypatch):
    """Build a fresh FastAPI app whose state is wired entirely to temp
    directories + mocks. The real ``app = create_app()`` at the bottom
    of ``app/webapp/server.py`` imports unaffected because we work
    against a private copy here.

    Yields a tuple ``(client, app, state_overrides)`` where
    ``state_overrides`` is a dict the test can mutate to inject custom
    polish/transcription behaviour mid-test.
    """
    from fastapi.testclient import TestClient

    # Isolate the webapp config from the developer's real, gitignored
    # config/webapp_config.json. Without this, local overrides (e.g. a
    # different polish_model_default) leak into create_app() and make
    # sample-driven assertions environment-dependent — passing on a clean
    # CI box, failing on a machine that has run the webapp. Pointing at a
    # non-existent temp path makes load_webapp_config() fall back to
    # WebappConfig(), whose polish defaults come from the committed sample.
    from src.settings import webapp_config as webapp_config_mod
    monkeypatch.setattr(
        webapp_config_mod, "DEFAULT_CONFIG_PATH",
        tmp_path / "webapp_config.json",
    )

    # Replace WhisperServerManager with a stub — the real one spawns
    # subprocesses, binds ports, and reads yaml off disk. None of that
    # is in scope for these tests.
    fake_wsm = MagicMock()
    fake_wsm.config = MagicMock(base_url="http://stub:8090")
    fake_wsm.status.return_value = MagicMock(
        running=False, ownership="none",
        base_url="http://stub:8090", detail="stubbed", listener="none", engine=None, model=None,
    )

    from app.webapp import server as server_mod
    from app.webapp.routers import config as config_router
    monkeypatch.setattr(server_mod, "WhisperServerManager", lambda: fake_wsm)

    # Replace ffmpeg lookup so neither the lifespan probe (server.py) nor
    # /api/status (config router) depends on a binary being installed on
    # the test machine. Both modules bind the name via a direct import,
    # so each one is patched at its own reference.
    monkeypatch.setattr(server_mod, "find_ffmpeg", lambda _root=None: None)
    monkeypatch.setattr(config_router, "find_ffmpeg", lambda _root=None: None)

    app = server_mod.create_app()

    # PolishClient & TranscriptionClient are real objects with mocked
    # underlying sessions, so request shaping still gets exercised.
    polish_mock = MagicMock()
    polish_mock.is_reachable.return_value = True
    polish_mock.base_url = "http://stub:8000"
    app.state.polish_client = polish_mock

    tx_mock = MagicMock()
    tx_mock.transcribe_file.return_value = "stubbed transcript"
    tx_mock.transcribe_wav_bytes.return_value = "stubbed transcript"
    # Real TranscriptionClient starts with empty served-model/host strings
    # (see src/hub/transcription_client.py, #156) — match that here so a test
    # hitting /finish doesn't trip humanize_backend_id() over a MagicMock.
    tx_mock.last_served_model = ""
    tx_mock.last_served_host = ""
    app.state.transcription_client = tx_mock

    # The real webapp_config.json may have a bearer token configured —
    # but tests should run uncontested. Auth tests opt back in by
    # re-setting these fields directly on app.state.webapp_config.
    app.state.webapp_config.auth_token = ""
    app.state.webapp_config.auth_password = ""

    # The PC itself: a token-less remote caller is refused, and most tests
    # exercise the routes, not the gate (test_webapp_api_auth.py does that).
    client = TestClient(app, client=("127.0.0.1", 50000))
    overrides = {"polish": polish_mock, "transcription": tx_mock, "wsm": fake_wsm}
    return client, app, overrides

