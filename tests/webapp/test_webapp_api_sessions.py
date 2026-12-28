"""FastAPI tests for the session endpoints: create / list / get-text /
delete / older-than. Polish on existing sessions covered in this file too."""

from __future__ import annotations

# Standard library imports
import os
import time
from datetime import datetime, timedelta

from app.webapp.routers.by_source import humanize_backend_id

# Local imports
from src.transcript.polish import PolishError, PolishResult


class TestHumanizeBackendId:
    """Served-model/host display label for the Record-tab indicator (#156)."""

    def test_hyphenated_id(self):
        assert humanize_backend_id("mac-mini-m4") == "Mac Mini M4"

    def test_single_word_id(self):
        assert humanize_backend_id("parakeet") == "Parakeet"

    def test_underscored_id(self):
        assert humanize_backend_id("whisper_turbo") == "Whisper Turbo"

    def test_empty_string_passthrough(self):
        assert humanize_backend_id("") == ""

    def test_local_fallback_sentinel_reads_naturally(self):
        assert humanize_backend_id("whisper (local fallback)") == "Whisper (local fallback)"


class TestCreateSession:
    def test_creates_with_defaults(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/sessions", json={})
        assert resp.status_code == 200
        body = resp.json()
        assert body["session_id"]
        assert body["incognito"] is False

    def test_incognito_flag_propagates(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/sessions", json={"incognito": True})
        assert resp.json()["incognito"] is True

    def test_source_defaults_to_api_when_absent(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/sessions", json={})
        assert resp.json()["source"] == "api"

    def test_source_caller_label_recorded(self, webapp_client):
        client, app, _ = webapp_client
        body = client.post(
            "/api/sessions", json={"source": "my-app"}
        ).json()
        assert body["source"] == "my-app"
        same = app.state.archive.get(body["session_id"])
        assert same.meta.source == "my-app"

    def test_blank_source_falls_back_to_api(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/sessions", json={"source": "   "})
        assert resp.json()["source"] == "api"

    def test_source_is_trimmed_and_capped(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post(
            "/api/sessions", json={"source": "  " + "x" * 80 + "  "}
        )
        assert resp.json()["source"] == "x" * 40


class TestListSessions:
    def test_returns_empty_when_no_sessions(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.get("/api/sessions")
        assert resp.status_code == 200
        body = resp.json()
        assert body["sessions"] == []
        assert body["total"] == 0

    def test_returns_newest_first(self, webapp_client):
        client, app, _ = webapp_client
        archive = app.state.archive
        a = archive.new_session(now=datetime(2026, 1, 1))
        b = archive.new_session(now=datetime(2026, 5, 12))
        a.write_meta(); b.write_meta()
        resp = client.get("/api/sessions")
        ids = [s["session_id"] for s in resp.json()["sessions"]]
        assert ids == [b.session_id, a.session_id]

    def test_pagination(self, webapp_client):
        client, app, _ = webapp_client
        archive = app.state.archive
        for i in range(5):
            s = archive.new_session(now=datetime(2026, 1, i + 1))
            s.write_meta()
        resp = client.get("/api/sessions?limit=2&offset=1")
        body = resp.json()
        assert len(body["sessions"]) == 2
        assert body["total"] == 5

    def test_excludes_incognito_from_listing(self, webapp_client):
        client, app, _ = webapp_client
        archive = app.state.archive
        normal = archive.new_session(now=datetime(2026, 1, 1))
        normal.write_meta()
        secret = archive.new_session(now=datetime(2026, 1, 2), incognito=True)
        secret.write_meta()
        body = client.get("/api/sessions").json()
        # The listing drops the incognito take (only the normal row
        # surfaces), and `has_more` is False so the button hides — even
        # though the cheap folder count (`total`) includes the incognito
        # folder. See #139.
        surfaced = [s["session_id"] for s in body["sessions"]]
        assert surfaced == [normal.session_id]
        assert secret.session_id not in surfaced
        assert body["has_more"] is False
        assert body["total"] == 2

    def test_has_more_true_when_more_pages(self, webapp_client):
        client, app, _ = webapp_client
        archive = app.state.archive
        for i in range(3):
            archive.new_session(now=datetime(2026, 1, i + 1)).write_meta()
        first = client.get("/api/sessions?limit=2&offset=0").json()
        assert len(first["sessions"]) == 2
        assert first["has_more"] is True
        second = client.get("/api/sessions?limit=2&offset=2").json()
        assert len(second["sessions"]) == 1
        assert second["has_more"] is False

    def test_has_more_ignores_incognito_tail(self, webapp_client):
        # Two loadable takes + one incognito. A page of 10 shows both and
        # must report has_more=False (no reachable next page), so the
        # incognito folder can't wedge the Load-more button. See #139.
        client, app, _ = webapp_client
        archive = app.state.archive
        archive.new_session(now=datetime(2026, 1, 1)).write_meta()
        archive.new_session(now=datetime(2026, 1, 2)).write_meta()
        archive.new_session(now=datetime(2026, 1, 3), incognito=True).write_meta()
        body = client.get("/api/sessions?limit=10").json()
        assert len(body["sessions"]) == 2
        assert body["has_more"] is False

    def test_includes_transcript_preview(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("hello world")
        s.write_meta()
        body = client.get("/api/sessions").json()
        assert body["sessions"][0]["transcript_preview"] == "hello world"

    def test_word_count_counts_the_text_copy_takes(self, webapp_client):
        """History's row meta (#264): the polished text when there is one,
        else the transcript, and 0 for a take with no text."""
        client, app, _ = webapp_client
        plain = app.state.archive.new_session()
        plain.write_transcript("one two three\nfour")
        plain.write_meta()
        polished = app.state.archive.new_session()
        polished.write_transcript("uh one um two three")
        polished.write_polished("one two three", "test-model", {}, {})
        polished.write_meta()
        empty = app.state.archive.new_session()
        empty.write_meta()
        counts = {
            r["session_id"]: r["word_count"]
            for r in client.get("/api/sessions").json()["sessions"]
        }
        assert counts == {plain.session_id: 4, polished.session_id: 3, empty.session_id: 0}

    def test_surfaces_source(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session(source="my-app")
        s.write_meta()
        body = client.get("/api/sessions").json()
        assert body["sessions"][0]["source"] == "my-app"

    def test_has_audio_false_once_audio_is_pruned(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("kept words")
        s.write_meta()
        s.raw_path().write_bytes(b"webm")
        row = client.get("/api/sessions").json()["sessions"][0]
        assert row["has_audio"] is True
        assert row["audio_bytes"] == 4  # read from the file, not the meta
        s.raw_path().unlink()
        row = client.get("/api/sessions").json()["sessions"][0]
        assert row["has_audio"] is False
        assert row["audio_bytes"] is None
        assert row["transcript_preview"] == "kept words"

    def test_retranscribe_404_for_text_only_session(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("kept words")
        s.write_meta()
        resp = client.post(f"/api/sessions/{s.session_id}/retranscribe")
        assert resp.status_code == 404


class TestListSessionsWindow:
    def test_days_window_filters_old(self, webapp_client):
        from datetime import timedelta
        client, app, _ = webapp_client
        archive = app.state.archive
        archive.new_session(now=datetime.now() - timedelta(days=30)).write_meta()
        archive.new_session(now=datetime.now() - timedelta(hours=1)).write_meta()
        body = client.get("/api/sessions?days=7").json()
        assert body["total"] == 2  # total ignores the window
        assert len(body["sessions"]) == 1  # only the recent one in the window

    def test_days_zero_is_400(self, webapp_client):
        client, _, _ = webapp_client
        assert client.get("/api/sessions?days=0").status_code == 400

    def test_unparseable_since_is_400(self, webapp_client):
        client, _, _ = webapp_client
        assert client.get("/api/sessions?since=not-a-date").status_code == 400


class TestBulkTranscripts:
    def test_returns_full_transcripts_in_window(self, webapp_client):
        from datetime import timedelta
        client, app, _ = webapp_client
        archive = app.state.archive
        recent = archive.new_session(now=datetime.now() - timedelta(hours=1))
        recent.write_transcript("x" * 300)
        recent.write_meta()
        old = archive.new_session(now=datetime.now() - timedelta(days=30))
        old.write_transcript("ancient")
        old.write_meta()
        body = client.get("/api/sessions/transcripts?days=7").json()
        assert body["count"] == 1
        assert len(body["transcripts"][0]["transcript"]) == 300
        assert body["transcripts"][0]["session_id"] == recent.session_id

    def test_omits_empty_transcripts(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_meta()  # no transcript written
        body = client.get("/api/sessions/transcripts").json()
        assert body["count"] == 0

    def test_excludes_incognito(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session(incognito=True)
        s.write_transcript("secret")
        s.write_meta()
        body = client.get("/api/sessions/transcripts").json()
        assert body["count"] == 0


class TestGetSessionText:
    def test_returns_full_text(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("a" * 300)
        s.write_meta()
        resp = client.get(f"/api/sessions/{s.session_id}/text")
        body = resp.json()
        assert len(body["transcript"]) == 300
        assert body["polished"] == ""

    def test_404_for_unknown_session(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.get("/api/sessions/does-not-exist/text")
        assert resp.status_code == 404


class TestDeleteSessions:
    def test_delete_one(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_meta()
        resp = client.delete(f"/api/sessions/{s.session_id}")
        assert resp.status_code == 200
        assert resp.json()["removed"] == s.session_id
        # Subsequent get returns 404.
        assert client.get(f"/api/sessions/{s.session_id}/text").status_code == 404

    def test_delete_unknown_returns_404(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.delete("/api/sessions/does-not-exist")
        assert resp.status_code == 404

    def test_delete_all(self, webapp_client):
        client, app, _ = webapp_client
        for _ in range(3):
            app.state.archive.new_session().write_meta()
        resp = client.delete("/api/sessions")
        assert resp.status_code == 200
        assert resp.json()["removed"] == 3

    def test_delete_older_than_validates_days(self, webapp_client):
        client, _, _ = webapp_client
        assert client.delete("/api/sessions/older-than/0").status_code == 400
        # Valid value returns 0 deletions when there's nothing to prune.
        ok = client.delete("/api/sessions/older-than/30")
        assert ok.status_code == 200
        assert ok.json()["removed"] == 0


class TestKeepSession:
    def _old(self, app, age_days: int):
        s = app.state.archive.new_session(now=datetime.now() - timedelta(days=age_days))
        s.write_transcript("words")
        s.write_meta()
        stamp = time.time() - age_days * 86400
        os.utime(s.folder, (stamp, stamp))
        return s

    def test_keep_marks_the_row_and_survives_delete_older_than(self, webapp_client):
        client, app, _ = webapp_client
        kept = self._old(app, 60)
        plain = self._old(app, 60)
        resp = client.put(f"/api/sessions/{kept.session_id}/kept", json={"kept": True})
        assert resp.status_code == 200
        assert resp.json()["kept"] is True
        rows = {r["session_id"]: r for r in client.get("/api/sessions").json()["sessions"]}
        assert rows[kept.session_id]["kept"] is True
        assert rows[plain.session_id]["kept"] is False

        swept = client.delete("/api/sessions/older-than/30").json()
        assert swept == {"removed": 1, "skipped_kept": 1}
        assert kept.folder.exists() and not plain.folder.exists()

    def test_unkeep_clears_the_flag(self, webapp_client):
        client, app, _ = webapp_client
        s = self._old(app, 1)
        client.put(f"/api/sessions/{s.session_id}/kept", json={"kept": True})
        client.put(f"/api/sessions/{s.session_id}/kept", json={"kept": False})
        assert client.get("/api/sessions").json()["sessions"][0]["kept"] is False

    def test_unknown_session_is_404(self, webapp_client):
        client, _, _ = webapp_client
        assert client.put("/api/sessions/nope/kept", json={"kept": True}).status_code == 404


class TestPolishSession:
    def test_happy_path(self, webapp_client):
        client, app, overrides = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("uh, dirty input")
        s.write_meta()
        overrides["polish"].polish.return_value = PolishResult(
            polished_text="dirty input",
            model="gemini_flash",
            request_payload={},
            response_payload={"id": "msg_x"},
        )
        resp = client.post(
            f"/api/sessions/{s.session_id}/polish",
            json={"model": "gemini_flash"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["polished"] == "dirty input"

    def test_404_when_session_missing(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post(
            "/api/sessions/does-not-exist/polish",
            json={"model": "gemini_flash"},
        )
        assert resp.status_code == 404

    def test_400_when_no_transcript_yet(self, webapp_client):
        client, app, _ = webapp_client
        s = app.state.archive.new_session()
        s.write_meta()
        resp = client.post(
            f"/api/sessions/{s.session_id}/polish",
            json={"model": "gemini_flash"},
        )
        assert resp.status_code == 400
        assert "no transcript" in resp.json()["detail"]

    def test_edited_transcript_overwrites_archive(self, webapp_client):
        client, app, overrides = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("original")
        s.write_meta()
        overrides["polish"].polish.return_value = PolishResult(
            polished_text="ok", model="gemini_flash",
            request_payload={}, response_payload={},
        )
        client.post(
            f"/api/sessions/{s.session_id}/polish",
            json={"model": "gemini_flash", "transcript": "edited"},
        )
        # Confirm the on-disk transcript was overwritten.
        same = app.state.archive.get(s.session_id)
        assert same.read_transcript() == "edited"

    def test_polish_failure_returns_424(self, webapp_client):
        client, app, overrides = webapp_client
        s = app.state.archive.new_session()
        s.write_transcript("body")
        s.write_meta()
        overrides["polish"].polish.side_effect = PolishError("upstream down")
        resp = client.post(
            f"/api/sessions/{s.session_id}/polish",
            json={"model": "gemini_flash"},
        )
        assert resp.status_code == 424
        # Failure metadata is persisted on the session.
        same = app.state.archive.get(s.session_id)
        assert same.meta.polish_succeeded is False
        assert same.meta.error == "upstream down"


def test_quality_preset_is_stored_with_the_take_and_listed(webapp_client) -> None:
    client, _app, _mocks = webapp_client
    asked = {"quality": "high", "voice_processing": "off"}
    high = client.post("/api/sessions", json=asked).json()["session_id"]
    junk = client.post("/api/sessions", json={"quality": "ultra"}).json()["session_id"]

    rows = {r["session_id"]: r for r in client.get("/api/sessions").json()["sessions"]}
    assert (rows[high]["quality"], rows[high]["voice_processing"]) == ("high", "off")
    assert (rows[junk]["quality"], rows[junk]["voice_processing"]) == (None, None)

    refused = client.post("/api/config", json={"recording_quality": "ultra"})
    assert refused.status_code == 400, refused.text
