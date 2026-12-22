"""`POST /api/sessions/{id}/finish` — rolling-partial shortcut guards (#244)
and the served-by stamp it leaves on the take (#261).

The shortcut serves the worker's last partial instead of running a final
whisper pass. Partials are never translated and always use the session's
own language, so a translate or different-language request must fall
through to the real transcription path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.webapp.routers import sessions as sessions_router

PARTIAL = "partial source-language text"
FINAL = "final transcript"


@pytest.fixture
def finish_ctx(webapp_client, monkeypatch):
    client, app, overrides = webapp_client

    def _fake_transcode(_src, dst: Path, _rate) -> None:
        Path(dst).write_bytes(b"RIFFstub")

    monkeypatch.setattr(sessions_router, "transcode_to_wav", _fake_transcode)
    monkeypatch.setattr(sessions_router, "is_silent_wav", lambda *_a, **_k: (False, -20.0))
    overrides["transcription"].transcribe_file.return_value = FINAL

    sid = client.post("/api/sessions", json={"language": "en"}).json()["session_id"]
    client.post(f"/api/sessions/{sid}/chunk", content=b"audio-bytes")
    # Pretend the rolling worker already transcribed every byte received.
    worker = app.state.partial_workers[sid]
    worker.partial_text = PARTIAL
    worker.last_bytes_at_partial = app.state.archive.get(sid).raw_path().stat().st_size
    return client, overrides, sid


def test_finish_reuses_covering_partial(finish_ctx):
    client, overrides, sid = finish_ctx
    body = client.post(f"/api/sessions/{sid}/finish").json()
    assert body["from_partial"] is True
    assert body["transcript"] == PARTIAL
    overrides["transcription"].transcribe_file.assert_not_called()


def test_finish_translate_skips_partial_shortcut(finish_ctx):
    client, overrides, sid = finish_ctx
    body = client.post(f"/api/sessions/{sid}/finish", params={"translate": "true"}).json()
    assert "from_partial" not in body
    assert body["transcript"] == FINAL
    assert overrides["transcription"].transcribe_file.call_args.args[2] is True


def test_finish_different_language_skips_partial_shortcut(finish_ctx):
    client, overrides, sid = finish_ctx
    body = client.post(f"/api/sessions/{sid}/finish", params={"language": "es"}).json()
    assert "from_partial" not in body
    assert body["transcript"] == FINAL
    assert overrides["transcription"].transcribe_file.call_args.args[1] == "es"


def test_finish_same_language_still_reuses_partial(finish_ctx):
    client, overrides, sid = finish_ctx
    body = client.post(f"/api/sessions/{sid}/finish", params={"language": "en"}).json()
    assert body["from_partial"] is True
    overrides["transcription"].transcribe_file.assert_not_called()


# Served-by persisted on the take (#261): History's take sheet reads it from
# the list payload long after the /finish response is gone.


def _listed(client, sid):
    rows = client.get("/api/sessions").json()["sessions"]
    return next(r for r in rows if r["session_id"] == sid)


@pytest.mark.parametrize("params", [{}, {"translate": "true"}], ids=["partial", "full"])
def test_finish_persists_served_by_on_the_take(finish_ctx, params):
    client, overrides, sid = finish_ctx
    overrides["transcription"].last_served_model = "speech-model-a"
    overrides["transcription"].last_served_host = "box_one"
    body = client.post(f"/api/sessions/{sid}/finish", params=params).json()
    assert (body["served_model"], body["served_host"]) == ("Speech Model A", "Box One")
    row = _listed(client, sid)
    assert (row["served_model"], row["served_host"]) == ("Speech Model A", "Box One")


def test_take_without_served_by_lists_none(finish_ctx):
    client, _overrides, sid = finish_ctx
    row = _listed(client, sid)
    assert row["served_model"] is None and row["served_host"] is None


def test_finish_stops_the_worker_before_the_final_pass(finish_ctx):
    client, overrides, sid = finish_ctx
    worker = client.app.state.partial_workers[sid]
    seen = []
    overrides["transcription"].transcribe_file.side_effect = (
        lambda *_a: seen.append(worker._stop.is_set()) or FINAL
    )
    client.post(f"/api/sessions/{sid}/finish", params={"translate": "true"})
    assert seen == [True]
    assert sid not in client.app.state.partial_workers
