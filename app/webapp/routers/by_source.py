"""Transcribing a take one source at a time, and naming what served it.

A multi-source take holds a channel per source in one master; a two-mic take
holds a track per device. ``record_served`` is shared with the whole-take path
in ``sessions``.
"""

from __future__ import annotations

# Standard library imports
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

# Third-party imports
from fastapi import HTTPException, Request

from app.webapp.audio import (
    DEFAULT_SAMPLE_RATE,
    AudioToolMissing,
    AudioTranscodeError,
    channel_to_wav,
    transcode_to_wav,
)
from app.webapp.route_pools import AUDIO_FILES, SERVICE_CALLS, run_on
from app.webapp.routers._helpers import current_webapp_config
from src import TranscriptionClient, TranscriptionError
from src.audio.gain import apply_gain_to_wav
from src.audio.silence import is_silent_wav
from src.history import activity_log
from src.safe_files.safe_redact import redact
from src.settings.app_config import resolve_iso
from src.settings.webapp_config import WebappConfig


async def transcribe_by_source(
    request: Request,
    session,
    language: Optional[str],
    translate: bool,
) -> Dict[str, Any]:
    """One transcript with a headed block for each channel of the master, or
    each track of a two-mic take.

    A silent source is named as such and never reaches whisper.
    """
    cfg: WebappConfig = current_webapp_config(request.app)
    client: TranscriptionClient = request.app.state.transcription_client
    chosen_lang = language or session.meta.language or request.app.state.app_config.language
    iso = resolve_iso(chosen_lang)
    blocks = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for index, (heading, master, channel) in enumerate(_sources(session)):
                if not master.exists():
                    blocks.append(f"{heading}:\n(no audio was received)")
                    continue
                wav = Path(tmp) / f"source{index}.wav"
                if channel is None:
                    await run_on(AUDIO_FILES, transcode_to_wav, master, wav, DEFAULT_SAMPLE_RATE)
                else:
                    await run_on(AUDIO_FILES, channel_to_wav, master, wav, channel)
                silent, _ = await run_on(
                    AUDIO_FILES, is_silent_wav, wav, cfg.silence_dbfs_threshold,
                )
                text = ""
                if not silent:
                    if cfg.gain_boost_enabled:
                        await run_on(AUDIO_FILES, apply_gain_to_wav, wav, cfg.gain_boost_db)
                    text = await run_on(SERVICE_CALLS, client.transcribe_file, wav, iso, translate)
                blocks.append(f"{heading}:\n{(text or '').strip() or '(silent)'}")
    except AudioToolMissing as exc:
        raise HTTPException(status_code=503, detail=redact(exc))
    except (AudioTranscodeError, TranscriptionError) as exc:
        session.meta.error = str(exc)
        session.write_meta()
        activity_log.record_event(
            "transcribe_failed", session_id=session.session_id, outcome="error",
            source=session.meta.source, error=str(exc),
        )
        raise HTTPException(status_code=502, detail=redact(exc))

    text = "\n\n".join(blocks)
    session.write_transcript(text)
    session.meta.language = chosen_lang
    served = record_served(session, client)
    session.write_meta()
    activity_log.record_event(
        "transcribed", session_id=session.session_id, source=session.meta.source,
        duration_seconds=session.meta.duration_seconds,
        word_count=len(text.split()),
        payload={"language": iso, "by_channel": True},
    )
    return {
        "session_id": session.session_id,
        "transcript": text,
        "language": chosen_lang,
        **served,
    }


def _sources(session) -> list[tuple[str, Path, Optional[int]]]:
    """``(heading, master, channel)`` of each source; no channel means all of it."""
    if session.track_count > 1:
        return [
            (f"Mic {track}", session.raw_path(track), None)
            for track in range(1, session.track_count + 1)
        ]
    return [
        (source.capitalize(), session.raw_path(), index)
        for index, source in enumerate(session.meta.channels)
    ]


def record_served(session, client: TranscriptionClient) -> Dict[str, str]:
    """Stamp the client's last served backend/host onto the take's meta
    (the caller writes it) and return the display pair for the response.

    Persisted so History's take sheet can say which service served a take
    long after the ``/finish`` response is gone. An empty pair (no call
    recorded yet) leaves the meta at None, which the sheet shows as
    "Not recorded".
    """
    model = humanize_backend_id(client.last_served_model)
    host = humanize_backend_id(client.last_served_host)
    session.meta.served_model = model or None
    session.meta.served_host = host or None
    return {"served_model": model, "served_host": host}


def humanize_backend_id(raw: str) -> str:
    """Turn a hub registry id (``parakeet``, ``mac-mini-m4``) into a display
    label (``Parakeet``, ``Mac Mini M4``) for the served-model indicator.
    Hyphens/underscores become spaces, each word is title-cased —
    a heuristic, not a lookup against the hub's own ``display_name`` fields
    (avoiding a second hub call just to prettify a label users only glance
    at)."""
    if not raw:
        return ""
    return " ".join(word.capitalize() for word in re.split(r"[-_]+", raw) if word)
