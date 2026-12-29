"""A take's audio: the master, a converted or edited copy of it, and its waveform."""

from __future__ import annotations

# Standard library imports
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Literal, Optional

# Third-party imports
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from app.webapp.audio import (
    AudioToolMissing,
    AudioTranscodeError,
    export_processed_wav,
    export_wav,
    mix_tracks_wav,
    take_waveform,
    wav_duration_seconds,
)
from app.webapp.route_pools import AUDIO_FILES, run_on
from app.webapp.routers.sessions import _close_lossless_master
from src.audio.export_chain import EXPORT_PRESETS
from src.audio.export_edit import ExportEdit, describe_edit
from src.audio.master_format import sniff_container
from src.history.archive import Session, parse_created_at
from src.safe_files.safe_redact import redact

logger = logging.getLogger(__name__)

router = APIRouter()

# The download's extension and content type, by the container the master's own
# bytes name (its file name does not: an iPhone's mp4 lands in ``raw.webm``).
_DOWNLOAD_TYPES = {
    "webm": ("webm", "audio/webm"),
    "matroska": ("mka", "audio/x-matroska"),
    "mp4": ("m4a", "audio/mp4"),
    "ogg": ("ogg", "audio/ogg"),
    "wav": ("wav", "audio/wav"),
    "flac": ("flac", "audio/flac"),
}
_UNKNOWN_TYPE = ("bin", "application/octet-stream")
_SNIFF_BYTES = 64


# One bar for every couple of pixels of the widest sheet.
_WAVEFORM_BUCKETS = 400


def _take_master(request: Request, session_id: str, track: int) -> tuple[Session, Path]:
    """The take and the master of one of its tracks, or a 404."""
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    if track > session.track_count:
        raise HTTPException(status_code=404, detail="this take holds one track")
    master = session.raw_path(track)
    if not master.exists() or master.stat().st_size == 0:
        raise HTTPException(status_code=404, detail="this take has no audio")
    return session, master


def _take_source(
    request: Request, session_id: str, track: Optional[int],
) -> tuple[Session, Path, Optional[int]]:
    """The take, the master holding what ``track`` names, and its channel there.

    A two-mic take has a master per track. A mic-and-computer take has one
    master with a channel per source, so ``track`` picks a channel; no ``track``
    is the whole file (the first mic of a two-mic take).
    """
    session = request.app.state.archive.get(session_id)
    if (track and session is not None and session.track_count == 1
            and len(session.meta.channels or []) > 1):
        return (*_take_master(request, session_id, 1), track - 1)
    return (*_take_master(request, session_id, track or 1), None)


def _export_edit(
    start: Optional[float] = Query(None, ge=0, allow_inf_nan=False),
    end: Optional[float] = Query(None, gt=0, allow_inf_nan=False),
    cut_silence: bool = False,
    silence_db: float = Query(-40.0, ge=-80, le=-10),
    silence_min: float = Query(1.0, ge=0.2, le=10),
) -> ExportEdit:
    if start is not None and end is not None and end <= start:
        raise HTTPException(status_code=400, detail="'end' must be after 'start'")
    return ExportEdit(start, end, cut_silence, silence_db, silence_min)


def _ffmpeg_failure(exc: Exception, what: str) -> HTTPException:
    logger.warning(f"⚠️  {what} failed: {exc}")
    status = 503 if isinstance(exc, AudioToolMissing) else 500
    return HTTPException(status_code=status, detail=redact(exc))


@router.get("/api/sessions/{session_id}/waveform")
async def take_waveform_peaks(
    session_id: str, request: Request, track: Optional[int] = Query(None, ge=1, le=2),
) -> Dict[str, Any]:
    """The track's length and peaks, on the timeline a trimmed copy is cut from."""
    session, master, channel = _take_source(request, session_id, track)
    lead = session.track_lead_ms(track or 1) if session.track_count > 1 else None
    folder = Path(tempfile.mkdtemp(prefix="voice-transcriber-waveform-"))
    try:
        seconds, peaks = await run_on(
            AUDIO_FILES, take_waveform, master, folder, _WAVEFORM_BUCKETS, lead or 0, channel,
        )
    except (AudioToolMissing, AudioTranscodeError) as exc:
        raise _ffmpeg_failure(exc, f"Waveform of {session_id}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return {"duration_seconds": round(seconds, 3), "peaks": peaks}


class _ExportResponse(FileResponse):
    """A converted copy, removed with its temp folder once sent or abandoned."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(Path(self.path).parent, ignore_errors=True)


@router.get("/api/sessions/{session_id}/audio")
async def download_audio(
    session_id: str,
    request: Request,
    format: Literal["original", "wav"] = "original",
    preset: Optional[Literal["cleanup", "podcast"]] = None,
    track: Optional[int] = Query(None, ge=1, le=2),
    edit: ExportEdit = Depends(_export_edit),
) -> FileResponse:
    """The take's master as recorded, or a WAV copy of it.

    ``format=wav`` converts it unchanged; ``preset`` runs an export chain over
    a copy (always WAV) and names the chain in ``X-Export-Chain``.

    ``track`` picks a mic of a two-mic take, or one source of a mic-and-computer
    take (``1`` mic, ``2`` computer), which only a converted copy can hold.
    Without it the file holds every source. Converted copies of a two-mic take
    get leading silence so both tracks start together, as ``X-Track-Alignment``
    says.

    ``start``/``end`` trim a converted copy and ``cut_silence`` shortens its
    pauses, named in ``X-Export-Chain``. The master is never edited.
    """
    if edit and preset is None and format == "original":
        raise HTTPException(status_code=400, detail="the recording as recorded is never edited")
    session, master, channel = _take_source(request, session_id, track)
    converts = preset is not None or format == "wav"
    if channel is not None and not converts:
        raise HTTPException(
            status_code=400, detail="one source has no recording of its own: ask for WAV or a preset",
        )
    with open(master, "rb") as fh:
        container = sniff_container(fh.read(_SNIFF_BYTES))

    two_tracks = session.track_count > 1
    lead = session.track_lead_ms(track or 1) if two_tracks and converts else None
    headers = {}
    applied = [describe_edit(edit), EXPORT_PRESETS[preset].chain if preset else ""]
    if any(applied):
        headers["X-Export-Chain"] = ", ".join(filter(None, applied))
    if two_tracks and converts:
        headers["X-Track-Alignment"] = (
            "Not aligned: cutting silence moves this track against the other"
            if edit.cut_silence else _alignment_note(lead)
        )

    untouched = format == "original" or (
        container == "wav" and not lead and not edit and channel is None
    )
    if preset is None and untouched:
        if format == "wav":
            # A take that never reached /finish still has its sizes open.
            await _close_lossless_master(session)
        extension, media_type = _DOWNLOAD_TYPES.get(container or "", _UNKNOWN_TYPE)
        return FileResponse(
            master, media_type=media_type, headers=headers or None,
            filename=_download_name(session, extension, track=track or 1),
        )

    folder = Path(tempfile.mkdtemp(prefix="voice-transcriber-export-"))
    target = folder / "export.wav"
    try:
        if preset is None:
            converted = await run_on(
                AUDIO_FILES, export_wav, master, target, lead or 0, edit, channel,
            )
        else:
            converted = await run_on(
                AUDIO_FILES, export_processed_wav, master, target, preset, lead or 0, edit,
                channel,
            )
    except (AudioToolMissing, AudioTranscodeError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise _ffmpeg_failure(exc, f"WAV export of {session_id}")
    if edit and wav_duration_seconds(converted) == 0:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status_code=422, detail="nothing is left after trimming and cutting silence")
    marks = [("trim", edit.trims), ("nosilence", edit.cut_silence), (preset, preset)]
    return _ExportResponse(
        converted, media_type="audio/wav", headers=headers or None,
        filename=_download_name(
            session, "wav", "-".join(m for m, on in marks if on), track or 1, channel,
        ),
    )


@router.get("/api/sessions/{session_id}/listen")
async def listen_to_both(
    session_id: str, request: Request, source: Literal["both"],
) -> FileResponse:
    """Both tracks of a two-mic take mixed into one WAV to play: no master holds it.

    Everything else plays from ``/audio``.
    """
    session, master = _take_master(request, session_id, 1)
    if session.track_count < 2:
        raise HTTPException(status_code=400, detail="this take holds one track")
    _take_master(request, session_id, 2)

    folder = Path(tempfile.mkdtemp(prefix="voice-transcriber-listen-"))
    target = folder / "listen.wav"
    leads = (session.track_lead_ms(1) or 0, session.track_lead_ms(2) or 0)
    try:
        await run_on(AUDIO_FILES, mix_tracks_wav, master, session.raw_path(2), target, leads)
    except (AudioToolMissing, AudioTranscodeError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise _ffmpeg_failure(exc, f"Mix of {session_id}")
    return _ExportResponse(target, media_type="audio/wav")


def _alignment_note(lead_ms: Optional[int]) -> str:
    """What the download says about its place beside the other track (ASCII)."""
    if lead_ms is None:
        return "Not aligned: a start time was not recorded"
    if not lead_ms:
        return "Aligned: this track started first"
    return f"Aligned: {lead_ms} ms of silence added before this track"


def _download_name(
    session: Session, extension: str, export: Optional[str] = None, track: int = 1,
    channel: Optional[int] = None,
) -> str:
    """``take-<date>_<time>[-<quality>][-<sources>][-<export preset>].<extension>``.

    ``<sources>`` is ``track<n>`` on a two-mic take, and ``both``,
    ``track1-mic`` or ``track2-computer`` on a mic-and-computer one.
    """
    created = parse_created_at(session.meta.created_at)
    stamp = created.strftime("%Y-%m-%d_%H-%M-%S") if created else session.session_id
    preset = f"-{session.meta.quality}" if session.meta.quality else ""
    channels = session.meta.channels or []
    sources = ""
    if session.track_count > 1:
        sources = f"-track{track}"
    elif len(channels) > 1:
        sources = "-both" if channel is None else f"-track{channel + 1}-{channels[channel]}"
    applied = f"-{export}" if export else ""
    return f"take-{stamp}{preset}{sources}{applied}.{extension}"
