"""Unit tests for `src/history/archive.py` — dated session archive."""

from __future__ import annotations

# Standard library imports
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

# Third-party imports
import pytest

# Local imports
from src.history.archive import (
    META_FILENAME,
    POLISH_REQUEST_FILENAME,
    POLISH_RESPONSE_FILENAME,
    POLISHED_FILENAME,
    RAW_AUDIO_FILENAME,
    TRANSCRIPT_FILENAME,
    SessionArchive,
)


@pytest.fixture
def archive(tmp_path: Path) -> SessionArchive:
    return SessionArchive(root=tmp_path / "archive")


# ---------------------------------------------------------------------------
# new_session — folder layout + meta initialisation
# ---------------------------------------------------------------------------

class TestNewSession:
    def test_creates_dated_folder_structure(self, archive: SessionArchive):
        now = datetime(2026, 5, 12, 10, 30, 0)
        s = archive.new_session(language="en", sample_rate=16000, now=now)
        # Folder must be archive/2026/05/12/10-30-00-<hex>
        assert s.folder.parent.parent.parent.parent == archive.root
        assert s.folder.parent.parent.parent.name == "2026"
        assert s.folder.parent.parent.name == "05"
        assert s.folder.parent.name == "12"
        assert s.folder.name.startswith("10-30-00-")

    def test_meta_initialised(self, archive: SessionArchive):
        s = archive.new_session(language="es", sample_rate=22050)
        assert s.meta.language == "es"
        assert s.meta.sample_rate == 22050
        assert s.meta.incognito is False
        assert s.meta.session_id == s.session_id

    def test_meta_file_written_on_create(self, archive: SessionArchive):
        s = archive.new_session()
        assert (s.folder / META_FILENAME).exists()

    def test_incognito_flag_propagates(self, archive: SessionArchive):
        s = archive.new_session(incognito=True)
        assert s.meta.incognito is True

    def test_source_defaults_to_none(self, archive: SessionArchive):
        s = archive.new_session()
        assert s.meta.source is None

    def test_source_propagates(self, archive: SessionArchive):
        s = archive.new_session(source="my-app")
        assert s.meta.source == "my-app"


# ---------------------------------------------------------------------------
# Session writers — append, write_transcript, write_polished, mark_failed
# ---------------------------------------------------------------------------

class TestSessionWriters:
    def test_append_raw_chunk_grows_file_and_updates_meta(self, archive):
        s = archive.new_session()
        size1 = s.append_raw_chunk(b"abc")
        size2 = s.append_raw_chunk(b"defgh")
        assert size1 == 3
        assert size2 == 8
        assert s.meta.raw_bytes == 8
        assert (s.folder / RAW_AUDIO_FILENAME).read_bytes() == b"abcdefgh"

    def test_write_wav(self, archive):
        s = archive.new_session()
        path = s.write_wav(b"WAV_DATA")
        assert path.read_bytes() == b"WAV_DATA"

    def test_write_transcript_updates_char_count(self, archive):
        s = archive.new_session()
        s.write_transcript("hello world")
        assert s.meta.transcript_chars == 11
        assert (s.folder / TRANSCRIPT_FILENAME).read_text(encoding="utf-8") == "hello world"

    def test_write_polished_persists_request_and_response(self, archive):
        s = archive.new_session()
        s.write_polished(
            "clean text",
            model="gemini_flash",
            request_payload={"model": "gemini_flash"},
            response_payload={"id": "msg_x"},
            prompt_id="filler-words",
        )
        assert (s.folder / POLISHED_FILENAME).read_text(encoding="utf-8") == "clean text"
        req = json.loads((s.folder / POLISH_REQUEST_FILENAME).read_text(encoding="utf-8"))
        resp = json.loads((s.folder / POLISH_RESPONSE_FILENAME).read_text(encoding="utf-8"))
        assert req["model"] == "gemini_flash"
        assert resp["id"] == "msg_x"
        assert s.meta.polish_model == "gemini_flash"
        assert s.meta.polish_prompt_id == "filler-words"
        assert s.meta.polish_succeeded is True

    def test_mark_polish_failed_sets_error_metadata(self, archive):
        s = archive.new_session()
        s.mark_polish_failed("gemini_flash", "hub unreachable", prompt_id="filler-words")
        assert s.meta.polish_succeeded is False
        assert s.meta.error == "hub unreachable"
        assert s.meta.polish_model == "gemini_flash"


# ---------------------------------------------------------------------------
# Session readers
# ---------------------------------------------------------------------------

class TestSessionReaders:
    def test_read_transcript_returns_text(self, archive):
        s = archive.new_session()
        s.write_transcript("the body")
        assert s.read_transcript() == "the body"

    def test_read_transcript_when_missing(self, archive):
        s = archive.new_session()
        assert s.read_transcript() is None

    def test_read_polished_when_missing(self, archive):
        s = archive.new_session()
        assert s.read_polished() is None


# ---------------------------------------------------------------------------
# list_sessions / get / count / delete
# ---------------------------------------------------------------------------

class TestSessionListing:
    def _make(self, archive: SessionArchive, ts: datetime, incognito: bool = False):
        s = archive.new_session(now=ts, incognito=incognito)
        s.write_meta()
        return s

    def test_list_newest_first(self, archive):
        a = self._make(archive, datetime(2026, 1, 1))
        b = self._make(archive, datetime(2026, 5, 12))
        c = self._make(archive, datetime(2026, 3, 1))
        out = archive.list_sessions()
        ids = [s.session_id for s in out]
        assert ids == [b.session_id, c.session_id, a.session_id]

    def test_list_excludes_incognito(self, archive):
        self._make(archive, datetime(2026, 1, 1))
        self._make(archive, datetime(2026, 1, 2), incognito=True)
        assert len(archive.list_sessions()) == 1

    def test_count_is_cheap_folder_count(self, archive):
        # count_sessions() is a name-only folder walk (no meta reads) so it
        # stays cheap as the archive grows (#139); it counts *all* folders,
        # incognito included. Incognito exclusion for pagination lives in
        # the endpoint's `has_more` probe, not here.
        self._make(archive, datetime(2026, 1, 1))
        self._make(archive, datetime(2026, 1, 2), incognito=True)
        assert archive.count_sessions() == 2

    def test_list_still_excludes_incognito(self, archive):
        # The listing itself (unlike the raw count) still drops incognito.
        self._make(archive, datetime(2026, 1, 1))
        self._make(archive, datetime(2026, 1, 2), incognito=True)
        assert len(archive.list_sessions()) == 1

    def test_pagination(self, archive):
        for i in range(5):
            self._make(archive, datetime(2026, 1, i + 1))
        page = archive.list_sessions(limit=2, offset=1)
        assert len(page) == 2

    def test_list_hydrates_only_the_page(self, archive, monkeypatch):
        # Acceptance criterion for #139: a page of N hydrates ~N sessions,
        # not the whole archive. Spy on _hydrate and assert the call count
        # is bounded by the page size, not the total session count.
        for i in range(25):
            self._make(archive, datetime(2026, 1, 1 + i))
        calls = {"n": 0}
        real_hydrate = archive._hydrate

        def counting_hydrate(folder):
            calls["n"] += 1
            return real_hydrate(folder)

        monkeypatch.setattr(archive, "_hydrate", counting_hydrate)
        page = archive.list_sessions(limit=5, offset=0)
        assert len(page) == 5
        # 5 collected, all non-incognito → exactly 5 hydrations, never 25.
        assert calls["n"] <= 6

    def test_since_window_keeps_only_recent(self, archive):
        old = self._make(archive, datetime.now() - timedelta(days=30))
        new = self._make(archive, datetime.now() - timedelta(hours=1))
        out = archive.list_sessions(since=datetime.now() - timedelta(days=7))
        ids = [s.session_id for s in out]
        assert new.session_id in ids
        assert old.session_id not in ids

    def test_since_window_boundary_is_inclusive(self, archive):
        ts = datetime(2026, 5, 12, 10, 0, 0)
        s = self._make(archive, ts)
        # A session whose created_at == since is kept (>=).
        out = archive.list_sessions(since=ts)
        assert [x.session_id for x in out] == [s.session_id]

    def test_since_window_still_excludes_incognito(self, archive):
        self._make(archive, datetime.now() - timedelta(hours=1))
        self._make(archive, datetime.now() - timedelta(hours=2), incognito=True)
        out = archive.list_sessions(since=datetime.now() - timedelta(days=7))
        assert len(out) == 1

    def test_since_drops_unparseable_created_at(self, archive):
        s = self._make(archive, datetime.now() - timedelta(hours=1))
        # Corrupt created_at so it can't be parsed — windowed query drops it.
        meta = json.loads((s.folder / META_FILENAME).read_text(encoding="utf-8"))
        meta["created_at"] = "not-a-date"
        (s.folder / META_FILENAME).write_text(json.dumps(meta), encoding="utf-8")
        out = archive.list_sessions(since=datetime.now() - timedelta(days=7))
        assert out == []

    def test_get_by_id(self, archive):
        s = self._make(archive, datetime(2026, 1, 1))
        found = archive.get(s.session_id)
        assert found is not None
        assert found.session_id == s.session_id

    def test_get_unknown_returns_none(self, archive):
        assert archive.get("does-not-exist") is None

    def test_delete_session_removes_folder(self, archive):
        s = self._make(archive, datetime(2026, 1, 1))
        assert archive.delete_session(s.session_id) is True
        assert not s.folder.exists()

    def test_delete_unknown_session_returns_false(self, archive):
        assert archive.delete_session("nope") is False


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------

class TestCleanup:
    def test_cleanup_older_than_keeps_recent(self, archive, tmp_path):
        recent = archive.new_session(now=datetime.now())
        old = archive.new_session(now=datetime.now() - timedelta(days=10))
        # Backdate the old folder's mtime so the cleanup picks it up.
        old_time = time.time() - 100 * 86400
        import os
        os.utime(old.folder, (old_time, old_time))
        removed = archive.cleanup_older_than(days=30)
        assert removed == 1
        assert recent.folder.exists()
        assert not old.folder.exists()

    def _aged_take(self, archive, age_days: int):
        """A complete take whose folder is ``age_days`` old (date + mtime)."""
        s = archive.new_session(now=datetime.now() - timedelta(days=age_days))
        (s.folder / RAW_AUDIO_FILENAME).write_bytes(b"webm")
        (s.folder / "audio.wav").write_bytes(b"wav")
        s.write_transcript("hello there")
        s.write_meta()
        stamp = time.time() - age_days * 86400
        os.utime(s.folder, (stamp, stamp))
        return s

    def test_text_outlives_audio(self, archive):
        old = self._aged_take(archive, 100)
        removed = archive.cleanup_older_than(days=30, text_days=365)
        assert removed == 0
        assert (old.folder / TRANSCRIPT_FILENAME).read_text(encoding="utf-8") == "hello there"
        assert (old.folder / META_FILENAME).exists()
        assert not (old.folder / RAW_AUDIO_FILENAME).exists()
        assert not (old.folder / "audio.wav").exists()
        assert archive.get(old.session_id).has_audio() is False

    def test_partial_audio_does_not_outlive_the_audio_window(self, archive):
        old = self._aged_take(archive, 100)
        for name in ("partial.wav", "partial_raw.webm", "partial_raw.wav"):
            (old.folder / name).write_bytes(b"audio")
        stamp = time.time() - 100 * 86400
        os.utime(old.folder, (stamp, stamp))
        archive.cleanup_older_than(days=30, text_days=365)
        left = [p.name for p in old.folder.iterdir() if p.suffix in (".wav", ".webm")]
        assert left == []

    def test_leftover_partials_go_and_the_take_keeps_its_audio(self, archive):
        take = self._aged_take(archive, 5)
        (take.folder / "partial.wav").write_bytes(b"audio")
        stamp = take.folder.stat().st_mtime - 5 * 86400
        os.utime(take.folder, (stamp, stamp))
        assert archive.drop_partial_audio() == 1
        assert not (take.folder / "partial.wav").exists()
        assert (take.folder / RAW_AUDIO_FILENAME).exists()
        # The retention clock is the folder's mtime; cleaning must not restart it.
        assert take.folder.stat().st_mtime == pytest.approx(stamp, abs=1)

    def test_session_past_text_window_is_deleted(self, archive):
        ancient = self._aged_take(archive, 400)
        assert archive.cleanup_older_than(days=30, text_days=365) == 1
        assert not ancient.folder.exists()

    def test_recent_session_keeps_its_audio(self, archive):
        fresh = self._aged_take(archive, 5)
        archive.cleanup_older_than(days=30, text_days=365)
        assert (fresh.folder / RAW_AUDIO_FILENAME).exists()
        assert archive.get(fresh.session_id).has_audio() is True

    def test_text_never_deleted_before_its_window(self, archive):
        """Dropping the audio must not restart or shorten the text clock."""
        s = self._aged_take(archive, 364)
        archive.cleanup_older_than(days=30, text_days=365)
        assert (s.folder / TRANSCRIPT_FILENAME).exists()
        # Sweeping twice (as every boot does) keeps the same stamp.
        archive.cleanup_older_than(days=30, text_days=365)
        assert (s.folder / TRANSCRIPT_FILENAME).exists()
        age_days = (time.time() - s.folder.stat().st_mtime) / 86400
        assert 363.9 < age_days < 364.1

    def test_incognito_session_does_not_get_the_text_window(self, archive):
        s = archive.new_session(
            now=datetime.now() - timedelta(days=100), incognito=True
        )
        s.write_transcript("private")
        s.write_meta()
        stamp = time.time() - 100 * 86400
        os.utime(s.folder, (stamp, stamp))
        assert archive.cleanup_older_than(days=30, text_days=365) == 1
        assert not s.folder.exists()

    def test_kept_session_survives_a_sweep_that_removes_an_unkept_one(self, archive):
        kept = self._aged_take(archive, 400)
        plain = self._aged_take(archive, 400)
        archive.set_kept(kept.session_id, True)
        assert archive.sweep_older_than(days=30, text_days=365) == (1, 1)
        assert not plain.folder.exists()
        assert (kept.folder / RAW_AUDIO_FILENAME).exists()
        assert (kept.folder / TRANSCRIPT_FILENAME).exists()
        assert archive.get(kept.session_id).meta.kept is True

    def test_kept_session_keeps_its_audio_past_the_audio_window(self, archive):
        old = self._aged_take(archive, 100)
        archive.set_kept(old.session_id, True)
        archive.cleanup_older_than(days=30, text_days=365)
        assert archive.get(old.session_id).has_audio() is True

    def test_unkeeping_returns_the_session_to_normal_retention(self, archive):
        old = self._aged_take(archive, 400)
        archive.set_kept(old.session_id, True)
        archive.set_kept(old.session_id, False)
        assert archive.sweep_older_than(days=30, text_days=365) == (1, 0)
        assert not old.folder.exists()

    def test_set_kept_on_unknown_session_returns_none(self, archive):
        assert archive.set_kept("nope", True) is None

    def test_a_kept_recent_session_is_not_counted_as_skipped(self, archive):
        fresh = self._aged_take(archive, 2)
        archive.set_kept(fresh.session_id, True)
        assert archive.sweep_older_than(days=30) == (0, 0)

    def test_text_window_shorter_than_audio_window_is_ignored(self, archive):
        old = self._aged_take(archive, 40)
        assert archive.cleanup_older_than(days=30, text_days=10) == 1
        assert not old.folder.exists()

    def test_listing_includes_text_only_sessions(self, archive):
        old = self._aged_take(archive, 100)
        archive.cleanup_older_than(days=30, text_days=365)
        listed = archive.list_sessions()
        assert [s.session_id for s in listed] == [old.session_id]
        assert listed[0].read_transcript() == "hello there"

    def test_cleanup_all_wipes_everything(self, archive):
        archive.new_session()
        archive.new_session(now=datetime(2026, 5, 12))
        n = archive.cleanup_all()
        assert n == 2
        assert archive.list_sessions() == []


# ---------------------------------------------------------------------------
# _hydrate — recovers gracefully from stale/missing meta
# ---------------------------------------------------------------------------

class TestHydrate:
    def test_hydrate_missing_meta_falls_back_to_folder_name(self, archive):
        s = archive.new_session()
        (s.folder / META_FILENAME).unlink()
        again = archive.get(s.session_id)
        assert again is not None
        assert again.meta.session_id == s.session_id

    def test_hydrate_corrupt_meta_falls_back(self, archive):
        s = archive.new_session()
        (s.folder / META_FILENAME).write_text("not json", encoding="utf-8")
        again = archive.get(s.session_id)
        assert again is not None
        assert again.meta.session_id == s.session_id

    def test_hydrate_round_trips_source(self, archive):
        """A source recorded on create survives a write_meta → hydrate cycle."""
        s = archive.new_session(source="my-app")
        again = archive.get(s.session_id)
        assert again is not None
        assert again.meta.source == "my-app"

    def test_hydrate_missing_source_is_none(self, archive):
        """Legacy sessions (meta predating the source field) hydrate with
        source=None rather than raising."""
        s = archive.new_session()
        meta = json.loads((s.folder / META_FILENAME).read_text(encoding="utf-8"))
        meta.pop("source", None)  # simulate a pre-source archive
        (s.folder / META_FILENAME).write_text(json.dumps(meta), encoding="utf-8")
        again = archive.get(s.session_id)
        assert again is not None
        assert again.meta.source is None

    def test_hydrate_preserves_polish_model_string(self, archive):
        """Old archived sessions with the previous `agentic_light` model
        name should still load — the field is a free string with no
        enum constraint."""
        s = archive.new_session()
        meta = json.loads((s.folder / META_FILENAME).read_text(encoding="utf-8"))
        meta["polish_model"] = "agentic_light"  # legacy value
        (s.folder / META_FILENAME).write_text(
            json.dumps(meta), encoding="utf-8"
        )
        again = archive.get(s.session_id)
        assert again is not None
        assert again.meta.polish_model == "agentic_light"
