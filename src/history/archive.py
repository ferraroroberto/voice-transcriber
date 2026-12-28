"""Dated session archive — every recording's full lineage on disk.

Layout:

    archive/
      YYYY/
        MM/
          DD/
            HH-MM-SS-<id>/
              raw.webm                the master: the audio as sent, never re-encoded
                                        (raw.wav for a lossless Studio take)
              audio.wav               derived 16 kHz mono copy, fed to whisper
              transcript.txt          whisper output
              raw2.webm               the second mic's master on a two-device take
                                        (raw2.wav for a lossless one)
              polished.txt            LLM-hub output (only if polished)
              polish_request.json     prompt payload (only if polished)
              polish_response.json    raw hub response (only if polished)
              meta.json               recorder/server params, durations, errors

The whole `archive/` folder is gitignored. Retention has two windows:
audio (`raw.webm`, `audio.wav`) is deleted once a session is older than
the audio window (default 30 days), while the text files and `meta.json`
stay until the longer transcript window (default 365 days) passes and the
whole folder goes. The sweep runs on app start. A session marked ``kept``
is skipped by every sweep, audio and text alike, until it is un-kept.
"""

from __future__ import annotations

# Standard library imports
import json
import logging
import os
import shutil
import time
import uuid
from dataclasses import MISSING, asdict, dataclass, field, fields
from datetime import date, datetime
from pathlib import Path
from typing import Iterator, List, Optional

from src import runtime_files
from src.runtime_data import app_dir_env_var

logger = logging.getLogger(__name__)

DEFAULT_ARCHIVE_DIR = Path(__file__).resolve().parents[2] / "archive"
META_FILENAME = "meta.json"


def default_archive_dir() -> Path:
    """Where the app's takes live when no ``root`` is given.

    A harness that points the app's data directory (``VOICE_TRANSCRIBER_DATA_DIR``)
    at a temp folder must also move the archive, or a disposable instance
    launched from the primary checkout lists the owner's real takes. Unset (the
    live tray) keeps the in-checkout ``archive/`` folder.
    """
    override = os.environ.get(app_dir_env_var("voice-transcriber"), "").strip()
    if override:
        return Path(override) / "archive"
    return DEFAULT_ARCHIVE_DIR


def parse_created_at(value: str) -> Optional[datetime]:
    """Parse a session ``created_at`` string to a naive *local* datetime.

    ``created_at`` is written as ``datetime.now().isoformat(...)`` — naive
    local time. A tz-aware value (e.g. a caller-supplied ``since``) is
    converted to local time and stripped to naive so all comparisons
    happen in one frame. Returns ``None`` if the value can't be parsed.
    """
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _folder_date(folder: Path) -> Optional[date]:
    """Parse the ``YYYY/MM/DD`` date encoded in a session folder's path.

    The archive lays sessions out as ``archive/YYYY/MM/DD/<session>``, so
    the date is available from the path alone — no ``meta.json`` read.
    Returns ``None`` when the parents aren't the expected numeric folders
    (e.g. a stray directory), in which case the caller declines to prune
    on date and hydrates the session normally.
    """
    try:
        day = folder.parent
        month = day.parent
        year = month.parent
        return date(int(year.name), int(month.name), int(day.name))
    except (ValueError, AttributeError):
        return None


RAW_AUDIO_FILENAME = "raw.webm"
WAV_AUDIO_FILENAME = "audio.wav"
# A Studio take's lossless master, named for what it holds.
LOSSLESS_AUDIO_FILENAME = "raw.wav"
# The rolling transcription's scratch copies of a take: a snapshot of the master
# (in its container) and that snapshot's WAV. Removed after each pass; one is
# left only when the process dies mid-pass.
PARTIAL_WAV_FILENAME = "partial.wav"
PARTIAL_SNAPSHOT_FILENAMES = {".webm": "partial_raw.webm", ".wav": "partial_raw.wav"}
PARTIAL_AUDIO_FILENAMES = (PARTIAL_WAV_FILENAME, *PARTIAL_SNAPSHOT_FILENAMES.values())
# The second device's master on a two-mic take, on its own clock.
SECOND_RAW_AUDIO_FILENAME = "raw2.webm"
SECOND_LOSSLESS_AUDIO_FILENAME = "raw2.wav"
# (compressed, lossless) by track number.
_TRACK_FILENAMES = {
    1: (RAW_AUDIO_FILENAME, LOSSLESS_AUDIO_FILENAME),
    2: (SECOND_RAW_AUDIO_FILENAME, SECOND_LOSSLESS_AUDIO_FILENAME),
}
AUDIO_FILENAMES = (
    RAW_AUDIO_FILENAME, LOSSLESS_AUDIO_FILENAME,
    SECOND_RAW_AUDIO_FILENAME, SECOND_LOSSLESS_AUDIO_FILENAME, WAV_AUDIO_FILENAME,
    *PARTIAL_AUDIO_FILENAMES,
)
TRANSCRIPT_FILENAME = "transcript.txt"
POLISHED_FILENAME = "polished.txt"
POLISH_REQUEST_FILENAME = "polish_request.json"
POLISH_RESPONSE_FILENAME = "polish_response.json"


def unlink_audio(folder: Path, names: tuple) -> bool:
    """Delete the named files from a session folder; True iff any was removed."""
    dropped = False
    for name in names:
        try:
            (folder / name).unlink()
            dropped = True
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(f"⚠️  Could not drop {name} in {folder.name}: {exc}")
    return dropped


@dataclass
class SessionMeta:
    """Metadata recorded alongside each session."""

    session_id: str
    created_at: str  # ISO 8601, naive local time
    language: Optional[str] = None
    sample_rate: Optional[int] = None
    raw_format: str = "audio/webm;codecs=opus"
    raw_bytes: int = 0
    duration_seconds: Optional[float] = None
    transcript_chars: int = 0
    polish_model: Optional[str] = None
    polish_prompt_id: Optional[str] = None
    polish_succeeded: Optional[bool] = None
    error: Optional[str] = None
    incognito: bool = False  # filtered out of list_sessions when True
    source: Optional[str] = None  # who created it: "webapp", "api", caller label
    # Which STT backend/host served the transcript (persisted so
    # History's take sheet can show it later). None on takes made before that.
    served_model: Optional[str] = None
    served_host: Optional[str] = None
    # Container, codec, channels and sample rate read from the master's bytes
    # (``raw_format`` is only what the caller declared). None on older takes.
    master_format: Optional[dict] = None
    # The web recorder's preset, and what the browser reported for its voice
    # processing. None on older takes and on API callers that send neither.
    quality: Optional[str] = None
    voice_processing: Optional[str] = None
    # What each channel of the master holds ("mic", "computer"), in order. None
    # for a take of the mic alone.
    channels: Optional[list] = None
    # One entry per device of a two-mic take: when its recorder started, in
    # epoch milliseconds, None until reported. None for a single-track take.
    track_starts_ms: Optional[list] = None
    # Out of every retention sweep while True, audio and text alike.
    kept: bool = False
    extra: dict = field(default_factory=dict)


# Per-field type coercion applied when rebuilding a SessionMeta from decoded
# JSON in SessionArchive._hydrate() — fields absent here are passed through
# raw (their Optional[...] type accepts the JSON-native value untouched).
_META_COERCERS = {
    "session_id": str,
    "created_at": str,
    "raw_format": str,
    "raw_bytes": int,
    "transcript_chars": int,
    "incognito": bool,
    "kept": bool,
    "extra": lambda v: dict(v or {}),
}


@dataclass
class Session:
    """Handle to a single archive folder."""

    session_id: str
    folder: Path
    meta: SessionMeta

    # ---------------------------------------------------------------- writers

    def append_raw_chunk(self, chunk: bytes, track: int = 1) -> int:
        """Append a streamed audio chunk; return the new on-disk size.

        Each chunk is appended as soon as it arrives so a connection drop
        mid-recording never loses data.
        """
        path = self.raw_path(track)
        if (
            self.meta.quality == "studio"
            and not path.exists()
            and chunk[:4] == b"RIFF" and chunk[8:12] == b"WAVE"
        ):
            path = self.folder / _TRACK_FILENAMES[track][1]
            if track == 1:
                self.meta.raw_format = "audio/wav"
                self.write_meta()
        with runtime_files.open_for_write(path, "ab") as fh:
            fh.write(chunk)
        size = path.stat().st_size
        # ``raw_bytes`` is the first track's: the rolling transcript follows it.
        if track == 1:
            self.meta.raw_bytes = size
        return size

    def write_wav(self, wav_bytes: bytes) -> Path:
        path = self.folder / WAV_AUDIO_FILENAME
        runtime_files.save_bytes(path, wav_bytes)
        return path

    def write_transcript(self, text: str) -> Path:
        path = self.folder / TRANSCRIPT_FILENAME
        runtime_files.save_text(path, text)
        self.meta.transcript_chars = len(text)
        return path

    def write_polished(
        self,
        polished_text: str,
        model: str,
        request_payload: dict,
        response_payload: dict,
        prompt_id: Optional[str] = None,
    ) -> Path:
        runtime_files.save_text(self.folder / POLISHED_FILENAME, polished_text)
        runtime_files.save_text(
            self.folder / POLISH_REQUEST_FILENAME,
            json.dumps(request_payload, indent=2, ensure_ascii=False),
        )
        runtime_files.save_text(
            self.folder / POLISH_RESPONSE_FILENAME,
            json.dumps(response_payload, indent=2, ensure_ascii=False),
        )
        self.meta.polish_model = model
        self.meta.polish_prompt_id = prompt_id
        self.meta.polish_succeeded = True
        return self.folder / POLISHED_FILENAME

    def mark_polish_failed(
        self,
        model: str,
        error: str,
        prompt_id: Optional[str] = None,
    ) -> None:
        self.meta.polish_model = model
        self.meta.polish_prompt_id = prompt_id
        self.meta.polish_succeeded = False
        self.meta.error = error

    def write_meta(self) -> Path:
        path = self.folder / META_FILENAME
        runtime_files.save_text(
            path, json.dumps(asdict(self.meta), indent=2, ensure_ascii=False)
        )
        return path

    # ---------------------------------------------------------------- readers

    def read_transcript(self) -> Optional[str]:
        path = self.folder / TRANSCRIPT_FILENAME
        return path.read_text(encoding="utf-8") if path.exists() else None

    def read_polished(self) -> Optional[str]:
        path = self.folder / POLISHED_FILENAME
        return path.read_text(encoding="utf-8") if path.exists() else None

    def raw_path(self, track: int = 1) -> Path:
        compressed, lossless = (self.folder / name for name in _TRACK_FILENAMES[track])
        return lossless if lossless.exists() else compressed

    @property
    def track_count(self) -> int:
        return len(self.meta.track_starts_ms or [None])

    def mark_track_start(self, track: int, started_ms: float) -> None:
        """Keep the first start reported for a track of a two-mic take."""
        starts = self.meta.track_starts_ms
        if starts and starts[track - 1] is None:
            starts[track - 1] = started_ms
            self.write_meta()

    def track_lead_ms(self, track: int) -> Optional[int]:
        """Silence that lines ``track`` up with the earlier one.

        None when a start was never recorded: the tracks cannot be aligned,
        which is not the same as needing no padding.
        """
        starts = self.meta.track_starts_ms
        if not starts or any(start is None for start in starts):
            return None
        return round(starts[track - 1] - min(starts))

    def wav_path(self) -> Path:
        return self.folder / WAV_AUDIO_FILENAME

    def audio_bytes(self) -> Optional[int]:
        """Size of the recording on disk, every track; None without one."""
        paths = [self.raw_path(t) for t in range(1, self.track_count + 1)]
        return sum(p.stat().st_size for p in paths if p.exists()) or None

    def has_audio(self) -> bool:
        """False once the audio window has pruned the recording (text-only)."""
        return self.raw_path().exists()


class SessionArchive:
    """Top-level archive — creates sessions, lists them, prunes old ones."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root is not None else default_archive_dir()
        runtime_files.make_dirs(self.root)

    # ------------------------------------------------------ create / lookup

    def new_session(
        self,
        language: Optional[str] = None,
        sample_rate: Optional[int] = None,
        now: Optional[datetime] = None,
        incognito: bool = False,
        source: Optional[str] = None,
        quality: Optional[str] = None,
        voice_processing: Optional[str] = None,
        channels: Optional[list] = None,
        tracks: int = 1,
    ) -> Session:
        ts = now or datetime.now()
        session_id = ts.strftime("%H-%M-%S-") + uuid.uuid4().hex[:8]
        folder = (
            self.root
            / ts.strftime("%Y")
            / ts.strftime("%m")
            / ts.strftime("%d")
            / session_id
        )
        runtime_files.make_dirs(folder)

        meta = SessionMeta(
            session_id=session_id,
            created_at=ts.isoformat(timespec="seconds"),
            language=language,
            sample_rate=sample_rate,
            incognito=incognito,
            source=source,
            quality=quality,
            voice_processing=voice_processing,
            channels=channels,
            track_starts_ms=[None] * tracks if tracks > 1 else None,
        )
        session = Session(session_id=session_id, folder=folder, meta=meta)
        session.write_meta()
        logger.info(f"📁 New session {session_id} → {folder}")
        return session

    def get(self, session_id: str) -> Optional[Session]:
        """Look up one session by id.

        Sorted newest-first rather than an unordered walk: this sits on
        the hottest path in the app — once a second for the whole
        duration of every recording via
        ``POST /api/sessions/{id}/chunk``, plus once each for
        ``/events``/``/finish``/``/polish``/``/text``/``/retranscribe``
        — and a live session is always one of the newest folders, so the
        match lands in the first few entries instead of scanning the
        whole retention window.
        """
        for folder in self._iter_session_folders(sorted_=True):
            if folder.name == session_id:
                return self._hydrate(folder)
        return None

    def list_sessions(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        since: Optional[datetime] = None,
    ) -> List[Session]:
        """Newest-first listing, optionally paginated and date-windowed.

        Incognito sessions are excluded — they exist on disk while the
        recording flow needs them but never surface in History.

        ``since`` (naive local datetime) keeps only sessions created at or
        after that instant — the date-window retrieval the hub dictionary
        miner uses. A session whose ``created_at`` can't be parsed is
        dropped from a windowed query rather than leaking ancient data;
        with no ``since`` it is kept unconditionally. The window is
        applied before ``offset``/``limit``.

        Cost scales with ``offset + limit``, not with the whole archive:
        folder names sort chronologically, so we walk newest-first and
        hydrate lazily, stopping as soon as the requested page is filled
        — a page of 10 reads ~10 ``meta.json`` files, not N. A windowed
        query additionally prunes whole day-folders that fall before the
        window instead of hydrating them.
        """
        # How many matches we must gather before slicing off ``offset``.
        needed = offset + limit if limit is not None else None
        collected: List[Session] = []
        for folder in self._iter_session_folders(sorted_=True):
            if since is not None:
                folder_day = _folder_date(folder)
                # Newest-first: once a whole day sits before the window,
                # every remaining folder is older still — stop descending.
                if folder_day is not None and folder_day < since.date():
                    break
            session = self._hydrate(folder)
            if session.meta.incognito:
                continue
            if since is not None:
                created = parse_created_at(session.meta.created_at)
                if created is None or created < since:
                    continue
            collected.append(session)
            if needed is not None and len(collected) >= needed:
                break
        return collected[offset:] if offset else collected

    def count_sessions(self) -> int:
        """Session-folder count for the History 'X of Y' hint.

        A cheap name-only directory walk — no ``meta.json`` reads — so it
        stays fast as the archive grows. This counts *all* session
        folders, including the rare incognito ones that never surface in
        History; reading every meta just to subtract a handful would
        reintroduce the O(N) cost this avoids. The authoritative
        "is there another page" signal is the ``has_more`` flag the
        ``/api/sessions`` endpoint derives from an incognito-aware lazy
        fetch, so pagination stays correct despite the small over-count.
        """
        return sum(1 for _ in self._iter_session_folders(sorted_=True))

    def delete_session(self, session_id: str) -> bool:
        """Remove one session folder. Returns True iff it existed."""
        for folder in self._iter_session_folders():
            if folder.name == session_id:
                shutil.rmtree(folder, ignore_errors=True)
                self._prune_empty_date_folders()
                return True
        return False

    def set_kept(self, session_id: str, kept: bool) -> Optional[Session]:
        """Mark a session kept (or normal again); None when it does not exist."""
        session = self.get(session_id)
        if session is None:
            return None
        session.meta.kept = kept
        session.write_meta()
        logger.info(f"📌 Session {session_id} {'kept out of' if kept else 'back in'} pruning")
        return session

    # ------------------------------------------------------ housekeeping

    def cleanup_older_than(self, days: int, text_days: Optional[int] = None) -> int:
        """Prune sessions past their retention window; return folders removed."""
        return self.sweep_older_than(days, text_days)[0]

    def sweep_older_than(
        self, days: int, text_days: Optional[int] = None
    ) -> tuple[int, int]:
        """Prune past the retention windows; return ``(removed, skipped_kept)``.

        Without ``text_days`` a session older than ``days`` is deleted whole.
        With a ``text_days`` longer than ``days``, a session between the two
        windows keeps its text and ``meta.json`` but loses its audio, and
        only one older than ``text_days`` is deleted whole. An incognito
        session never gets the longer text window: the owner asked for it
        not to sit on disk. A kept session is left whole and counted in
        ``skipped_kept`` when it was old enough to be touched.
        """
        now = time.time()
        cutoff = now - days * 86400
        text_cutoff = now - max(text_days or days, days) * 86400
        removed = 0
        stripped = 0
        skipped = 0
        for folder in list(self._iter_session_folders()):
            try:
                mtime = folder.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                continue
            meta = self._hydrate(folder).meta
            if meta.kept:
                skipped += 1
                continue
            if mtime < text_cutoff or meta.incognito:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
            elif self._strip_audio(folder):
                stripped += 1
        if removed:
            logger.info(f"🧹 Pruned {removed} sessions past their retention window")
        if stripped:
            logger.info(f"🧹 Dropped the audio of {stripped} sessions older than {days} days")
        if skipped:
            logger.info(f"📌 Left {skipped} kept sessions out of the sweep")
        self._prune_empty_date_folders()
        return removed, skipped

    def drop_partial_audio(self) -> int:
        """Remove scratch copies left in any take; return the takes cleaned.

        For app start only, while no pass is running. Kept takes are included:
        a scratch copy is not the take's audio.
        """
        cleaned = sum(
            self._strip_audio(folder, PARTIAL_AUDIO_FILENAMES)
            for folder in list(self._iter_session_folders())
        )
        if cleaned:
            logger.info(f"🧹 Removed leftover partial audio from {cleaned} sessions")
        return cleaned

    def cleanup_all(self) -> int:
        """Wipe every session. Returns the count removed."""
        removed = 0
        for folder in list(self._iter_session_folders()):
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
        self._prune_empty_date_folders()
        if removed:
            logger.info(f"🧹 Cleared {removed} sessions")
        return removed

    # ---------------------------------------------------------------- helpers

    def _iter_dirs(self, parent: Path, *, sorted_: bool) -> List[Path]:
        """List ``parent``'s subdirectories.

        ``sorted_=True`` orders them reverse-lexically by name — folder
        names encode the timestamp (``YYYY/MM/DD/HH-MM-SS-<id>``), so this
        is chronological newest-first without hydrating anything. Shared by
        every YYYY/MM/DD/session walk in this class (session listing,
        counting, cleanup, and prune) so the four-level layout is declared
        exactly once.
        """
        dirs = [p for p in parent.iterdir() if p.is_dir()]
        if sorted_:
            dirs.sort(key=lambda p: p.name, reverse=True)
        return dirs

    def _iter_session_folders(self, *, sorted_: bool = False) -> Iterator[Path]:
        """Walk YYYY/MM/DD/<session> and yield each session folder.

        ``sorted_=True`` yields newest-first (see :meth:`_iter_dirs`) — the
        foundation that lets ``list_sessions``/``count_sessions`` page
        and window without reading any ``meta.json`` up front. Sub-second
        ties (same ``HH-MM-SS``,
        different id suffix) order arbitrarily, exactly as the previous
        ``created_at`` sort did (``created_at`` is second-resolution).
        """
        if not self.root.exists():
            return
        for year in self._iter_dirs(self.root, sorted_=sorted_):
            for month in self._iter_dirs(year, sorted_=sorted_):
                for day in self._iter_dirs(month, sorted_=sorted_):
                    yield from self._iter_dirs(day, sorted_=sorted_)

    def _strip_audio(self, folder: Path, names: tuple = AUDIO_FILENAMES) -> bool:
        """Delete a session's audio files; True iff any was removed.

        Removing a file bumps the folder's mtime, which is the clock both
        retention windows read, so the original stamp is put back — else the
        text window would restart the moment the audio goes.
        """
        try:
            before = folder.stat()
        except OSError:
            return False
        dropped = unlink_audio(folder, names)
        if dropped:
            os.utime(folder, ns=(before.st_atime_ns, before.st_mtime_ns))
        return dropped

    def _prune_empty_date_folders(self) -> None:
        """Tidy up YYYY/MM/DD folders that no longer contain sessions."""
        if not self.root.exists():
            return
        for year in self._iter_dirs(self.root, sorted_=False):
            for month in self._iter_dirs(year, sorted_=False):
                for day in self._iter_dirs(month, sorted_=False):
                    if not any(day.iterdir()):
                        try:
                            day.rmdir()
                        except OSError:
                            pass
                if not any(month.iterdir()):
                    try:
                        month.rmdir()
                    except OSError:
                        pass
            if not any(year.iterdir()):
                try:
                    year.rmdir()
                except OSError:
                    pass

    def _hydrate(self, folder: Path) -> Session:
        """Rebuild a ``Session`` from a folder's ``meta.json``.

        Driven off ``dataclasses.fields(SessionMeta)`` instead of a
        hand-listed rebuild, mirroring how the write side
        (``write_meta``) already derives from the dataclass via
        ``asdict`` — so a field added to ``SessionMeta`` stays in sync on
        both sides instead of silently dropping on reload.
        ``session_id``/``created_at`` fall back to values derived from
        the folder itself rather than the dataclass's own defaults; the
        rest fall back to whatever ``SessionMeta`` already declares.
        """
        fallback_created_at = datetime.fromtimestamp(
            folder.stat().st_mtime
        ).isoformat(timespec="seconds")
        folder_defaults = {"session_id": folder.name, "created_at": fallback_created_at}

        raw: dict = {}
        meta_path = folder / META_FILENAME
        if meta_path.exists():
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                logger.warning(f"⚠️  Stale meta for {folder.name}: {exc}")
                raw = {}

        kwargs = {}
        for f in fields(SessionMeta):
            if f.name in folder_defaults:
                default = folder_defaults[f.name]
            elif f.default is not MISSING:
                default = f.default
            elif f.default_factory is not MISSING:  # type: ignore[misc]
                default = f.default_factory()
            else:
                default = None
            value = raw.get(f.name, default)
            coerce = _META_COERCERS.get(f.name)
            kwargs[f.name] = coerce(value) if coerce else value

        return Session(session_id=folder.name, folder=folder, meta=SessionMeta(**kwargs))
