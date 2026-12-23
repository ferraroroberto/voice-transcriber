"""The Settings "Live transcription" switch.

The switch is saved as ``partial_interval_seconds`` (0 = off) and reported
back as ``rolling_transcription_enabled``. Off means a take runs no rolling
partial worker and Stop transcribes the whole file once; the interval is fixed
when a take's worker is created, so flipping the switch mid-take leaves that
take alone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.webapp.routers import sessions as sessions_router
from src.settings import webapp_config as webapp_config_mod
from src.settings.webapp_config import (
    DEFAULT_PARTIAL_INTERVAL_SECONDS,
    rolling_interval_for,
)

FINAL = "whole-file transcript"


def _set_switch(client, enabled):
    return client.post("/api/config", json={"rolling_transcription_enabled": enabled})


def _stored_interval() -> float:
    saved = json.loads(webapp_config_mod.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    return saved["partial_interval_seconds"]


@pytest.fixture
def take_client(webapp_client, monkeypatch):
    client, app, overrides = webapp_client

    def _fake_transcode(_src, dst: Path, _rate) -> None:
        Path(dst).write_bytes(b"RIFFstub")

    monkeypatch.setattr(sessions_router, "transcode_to_wav", _fake_transcode)
    monkeypatch.setattr(sessions_router, "is_silent_wav", lambda *_a, **_k: (False, -20.0))
    overrides["transcription"].transcribe_file.return_value = FINAL
    return client, app, overrides


def _start_take(client) -> str:
    sid = client.post("/api/sessions", json={"language": "en"}).json()["session_id"]
    client.post(f"/api/sessions/{sid}/chunk", content=b"audio-bytes")
    return sid


@pytest.mark.parametrize(
    ("enabled", "current", "expected"),
    [
        (False, 2.0, 0.0),
        (False, 0.0, 0.0),
        (True, 0.0, DEFAULT_PARTIAL_INTERVAL_SECONDS),
        (True, 3.5, 3.5),
    ],
)
def test_rolling_interval_for(enabled, current, expected):
    assert rolling_interval_for(enabled, current) == expected


def test_switch_persists_and_is_reported(webapp_client):
    client, _app, _ = webapp_client
    assert client.get("/api/config").json()["rolling_transcription_enabled"] is True

    off = _set_switch(client, False)
    assert off.status_code == 200
    assert off.json()["config"]["rolling_transcription_enabled"] is False
    assert _stored_interval() == 0
    assert client.get("/api/config").json()["rolling_transcription_enabled"] is False

    on = _set_switch(client, True).json()["config"]
    assert on["rolling_transcription_enabled"] is True
    assert on["partial_interval_seconds"] == DEFAULT_PARTIAL_INTERVAL_SECONDS
    assert _stored_interval() == DEFAULT_PARTIAL_INTERVAL_SECONDS


def test_switch_rejects_a_non_boolean(webapp_client):
    client, _app, _ = webapp_client
    r = _set_switch(client, "no")
    assert r.status_code == 400
    assert client.get("/api/config").json()["rolling_transcription_enabled"] is True


def test_off_runs_no_partial_worker_and_finishes_on_the_whole_file(take_client):
    client, app, overrides = take_client
    _set_switch(client, False)
    sid = _start_take(client)

    worker = app.state.partial_workers[sid]
    assert worker._task is None  # no background partial loop was started

    body = client.post(f"/api/sessions/{sid}/finish").json()
    assert body["transcript"] == FINAL
    assert "from_partial" not in body
    overrides["transcription"].transcribe_file.assert_called_once()
    assert sid not in app.state.partial_workers


def test_flipping_the_switch_mid_take_keeps_that_take(take_client):
    client, app, overrides = take_client
    sid = _start_take(client)  # switch on: the take's worker loop runs
    worker = app.state.partial_workers[sid]
    assert worker._task is not None

    _set_switch(client, False)
    client.post(f"/api/sessions/{sid}/chunk", content=b"more-audio")
    assert app.state.partial_workers[sid] is worker  # same worker, not replaced

    body = client.post(f"/api/sessions/{sid}/finish").json()
    assert body["transcript"] == FINAL
    assert sid not in app.state.partial_workers
    # The next take picks the new setting up.
    next_sid = _start_take(client)
    assert app.state.partial_workers[next_sid]._task is None
