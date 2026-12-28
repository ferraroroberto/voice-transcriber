"""Session API — recording lifecycle, transcription, polish, history.

The ``/api/sessions*`` take routes plus the two text-only entry points
(``/api/polish-text``, ``/api/save-text``); listing and deleting takes is
``session_history``. The shared transcribe path
and the rolling-transcription worker helpers live at the bottom.
"""

from __future__ import annotations

# Standard library imports
import asyncio
import contextlib
import logging
import re
import tempfile
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional

# Third-party imports
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import StreamingResponse

from app.webapp.audio import (
    DEFAULT_SAMPLE_RATE,
    AudioToolMissing,
    AudioTranscodeError,
    channel_to_wav,
    transcode_to_wav,
    wav_duration_seconds,
)
from app.webapp.middleware import require_authenticated
from app.webapp.partial_worker import PartialWorker, encode_sse
from app.webapp.route_pools import AUDIO_FILES, SERVICE_CALLS, run_on
from app.webapp.routers._helpers import current_webapp_config, maybe_json
from src import TranscriptionClient, TranscriptionError, runtime_files
from src.audio.gain import apply_gain_to_wav
from src.audio.master_format import probe_master_format
from src.audio.silence import is_silent_wav
from src.audio.wav_sizes import close_wav_sizes
from src.history import activity_log
from src.history.archive import LOSSLESS_AUDIO_FILENAME, SessionArchive
from src.safe_files.safe_body import limited_body, limited_upload
from src.safe_files.safe_redact import redact
from src.settings.app_config import resolve_iso
from src.settings.webapp_config import (
    RECORDING_QUALITIES,
    VOICE_PROCESSING_STATES,
    WebappConfig,
)
from src.transcript.polish import PolishClient, PolishError
from src.transcript.polish_prompts import PolishPrompt, get_prompt
from src.web.stream_tickets import TICKET_TTL_SECONDS

#: The largest recording or chunk a caller sends: many hours of speech.
MAX_AUDIO_BYTES = 1024 * 1024 * 1024

logger = logging.getLogger(__name__)

router = APIRouter()


# A caller-supplied source label is free text, written to meta.json and
# surfaced as a History badge. Keep it short and trimmed so a stray blob
# can't bloat the row; an absent/blank value falls back to the generic
# "api" tag (a consumer that didn't self-identify).
_MAX_SOURCE_LEN = 40

# How many idle partial-interval periods a rolling-transcription worker
# tolerates before it reaps itself as abandoned:
# a take with no chunk for this long (phone screen locks, tab closed,
# tunnel drops) is never coming back for a /finish or delete to clean it up.
_PARTIAL_WORKER_STALE_MULTIPLIER = 15
_DEFAULT_API_SOURCE = "api"


def _clean_source(value: Any) -> Optional[str]:
    """Normalise a caller-supplied ``source`` to a short trimmed string.

    Returns ``None`` when the value is missing, not a string, or blank —
    the caller decides the default in that case.
    """
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    return trimmed[:_MAX_SOURCE_LEN]


def _one_of(value: Any, allowed: tuple[str, ...]) -> Optional[str]:
    """``value`` when it is one of ``allowed``; anything else is not recorded."""
    return value if value in allowed else None


_CHANNEL_LAYOUTS = (["computer"], ["mic", "computer"])


def _channel_layout(value: Any) -> Optional[list]:
    """``value`` when it is a layout the recorder makes; else not recorded."""
    return value if value in _CHANNEL_LAYOUTS else None


@router.post("/api/sessions")
async def create_session(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    archive: SessionArchive = request.app.state.archive
    app_cfg = request.app.state.app_config
    language = body.get("language") or app_cfg.language
    incognito = bool(body.get("incognito", False))
    # The webapp's own record flow self-identifies as "webapp"; an
    # external consumer can pass its own label (e.g. "my-app").
    # A create with no source is an API caller that didn't self-identify.
    source = _clean_source(body.get("source")) or _DEFAULT_API_SOURCE
    session = archive.new_session(
        language=language,
        sample_rate=app_cfg.sample_rate,
        incognito=incognito,
        source=source,
        quality=_one_of(body.get("quality"), RECORDING_QUALITIES),
        voice_processing=_one_of(body.get("voice_processing"), VOICE_PROCESSING_STATES),
        channels=_channel_layout(body.get("channels")),
    )
    if not incognito:
        activity_log.record_event(
            "session_created", session_id=session.session_id, source=source,
        )
    return {
        "session_id": session.session_id,
        "folder": str(session.folder),
        "created_at": session.meta.created_at,
        "incognito": incognito,
        "source": source,
    }


@router.post("/api/sessions/{session_id}/upload")
async def upload_and_transcribe(
    session_id: str,
    request: Request,
    file: UploadFile = File(...),
    language: Optional[str] = None,
    translate: bool = False,
) -> Dict[str, Any]:
    """Single-shot upload — receive whole audio blob, transcribe, return.

    A separate path from the chunked ``/chunk`` + ``/finish`` flow below,
    for callers that already have the whole recording in hand.
    """
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")

    # Persist the raw upload so it survives any subsequent failure.
    raw_bytes = await limited_upload(file, MAX_AUDIO_BYTES)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="empty upload")

    # A master is written once. The same bytes again is a retry.
    raw_path = session.raw_path()
    if not raw_path.exists() or raw_path.stat().st_size == 0:
        runtime_files.save_bytes(raw_path, raw_bytes)
        session.meta.raw_bytes = len(raw_bytes)
        session.meta.raw_format = file.content_type or "audio/webm;codecs=opus"
        session.write_meta()
    elif raw_path.stat().st_size != len(raw_bytes) or raw_path.read_bytes() != raw_bytes:
        raise HTTPException(
            status_code=409,
            detail="this session already holds a recording: create a new session for another one",
        )

    async with _recording_master_format(session):
        return await _transcribe_session_payload(request, session, language, translate=translate)


@router.post("/api/sessions/{session_id}/chunk")
async def append_chunk(session_id: str, request: Request) -> Dict[str, Any]:
    """Append a streamed audio chunk to the session's raw file.

    Body is the raw chunk bytes (no multipart wrapping — the client
    sends the binary blob directly so latency stays low and the
    server can persist it to disk before the recording even ends).
    """
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    body = await limited_body(request, MAX_AUDIO_BYTES)
    if not body:
        return {"session_id": session_id, "raw_bytes": session.meta.raw_bytes}
    size = session.append_raw_chunk(body)
    ctype = request.headers.get("content-type")
    if ctype and not session.meta.raw_format:
        session.meta.raw_format = ctype
    # Don't rewrite meta.json on every chunk — too much I/O. /finish writes it.
    # Kick the rolling-transcription worker so the next pass picks
    # up the freshly-appended bytes. No-op when the feature is off
    # (partial_interval_seconds == 0) or when the worker can't be
    # spawned (e.g. silence-skip flow).
    _ensure_partial_worker(request.app, session).mark_dirty()
    return {"session_id": session_id, "raw_bytes": size}


@router.post(
    "/api/sessions/{session_id}/events-ticket",
    dependencies=[Depends(require_authenticated)],
)
async def mint_events_ticket(session_id: str, request: Request) -> Dict[str, Any]:
    """A single-use ticket that opens this session's event stream once.

    ``EventSource`` cannot send ``Authorization``, and a bearer token in
    the URL would leak into logs and history. The page calls this with its
    header, then opens ``/events?ticket=<ticket>``; the ticket is bound to
    this session and to the caller's address, and expires in seconds.
    """
    if request.app.state.archive.get(session_id) is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    caller = request.client.host if request.client else ""
    ticket = request.app.state.stream_tickets.mint(session_id, caller)
    return {"ticket": ticket, "expires_in": int(TICKET_TTL_SECONDS)}


@router.get("/api/sessions/{session_id}/events")
async def session_events(session_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events stream for one session's partial transcripts.

    The client opens this on record start and consumes ``partial`` and
    ``final`` events as they arrive. Cloudflare passes SSE through
    cleanly without any special config. A remote caller presents the
    single-use ``?ticket=`` from ``events-ticket`` (EventSource has no
    custom headers); the middleware redeems it.
    """
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    worker = _ensure_partial_worker(request.app, session)

    async def event_gen():
        # Open with a comment so intermediaries flush the connection
        # immediately — some proxies buffer until the first message.
        yield ":ok\n\n"
        try:
            async for evt in worker.subscribe():
                if await request.is_disconnected():
                    break
                yield encode_sse(evt.kind, evt.payload)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/api/sessions/{session_id}/finish")
async def finish_session(
    session_id: str,
    request: Request,
    language: Optional[str] = None,
    translate: bool = False,
) -> Dict[str, Any]:
    """Close a chunked session, transcode, transcribe, return text.

    The rolling worker is stopped first, so no preview pass runs beside the
    final one. When rolling transcription is enabled and the latest partial
    already covers the full audio (no new bytes since the last
    pass), we skip the final whisper call and serve the partial.
    """
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    raw_path = session.raw_path()
    if not raw_path.exists() or raw_path.stat().st_size == 0:
        raise HTTPException(
            status_code=400,
            detail="no chunks received — nothing to transcribe",
        )
    # Sync the on-disk reality back into meta (chunk endpoint skips this).
    await _close_lossless_master(session)
    session.meta.raw_bytes = raw_path.stat().st_size
    body = await maybe_json(request)
    duration = body.get("duration_seconds")
    if isinstance(duration, (int, float)):
        session.meta.duration_seconds = float(duration)
    session.write_meta()

    worker: Optional[PartialWorker] = (
        request.app.state.partial_workers.get(session_id)
    )
    # A pass still running is awaited here, and may leave a partial that
    # covers the whole take.
    if worker is not None:
        await worker.quiesce()
    try:
        async with _recording_master_format(session):
            result = _serve_covering_partial(request, session, worker, language, translate)
            if result is None:
                result = await _transcribe_session_payload(
                    request, session, language, translate=translate,
                )
        # Broadcast the final transcript to any open SSE stream.
        if worker is not None:
            await worker.finalise(result.get("transcript", "") or "")
        return result
    finally:
        # Also on a failed transcription: a stopped worker is never reaped.
        await _shutdown_partial_worker(request.app, session_id)


def _serve_covering_partial(
    request: Request,
    session: Any,
    worker: Optional[PartialWorker],
    language: Optional[str],
    translate: bool,
) -> Optional[Dict[str, Any]]:
    """The /finish reply built from the last partial, or None if it won't do.

    Even a one-byte difference is enough to justify a final pass — Cloudflare
    can briefly buffer the last chunk and we want the canonical transcript on
    disk. Partials are always transcribed (not translated) in the session's own
    language, so a translate request or a different language must fall through.
    """
    app_cfg = request.app.state.app_config
    partial_iso = resolve_iso(session.meta.language or app_cfg.language)
    requested_iso = resolve_iso(language) if language else partial_iso
    if (
        worker is None
        or not worker.partial_text
        or worker.last_bytes_at_partial != session.meta.raw_bytes
        or translate
        or requested_iso != partial_iso
    ):
        return None
    text = worker.partial_text
    session.write_transcript(text)
    session.meta.language = language or session.meta.language
    _ensure_duration(session)
    # The partial passes ran on the same shared client, so its last
    # served pair is the best answer available for this take.
    served = _record_served(session, request.app.state.transcription_client)
    session.write_meta()
    activity_log.record_event(
        "transcribed", session_id=session.session_id, source=session.meta.source,
        duration_seconds=session.meta.duration_seconds,
        word_count=len(text.split()) if text else 0,
        payload={"language": partial_iso, "from_partial": True},
    )
    return {
        "session_id": session.session_id,
        "transcript": text,
        "language": session.meta.language,
        "from_partial": True,
        **served,
    }


@router.post("/api/sessions/{session_id}/retranscribe")
async def retranscribe(
    session_id: str,
    request: Request,
    language: Optional[str] = None,
    translate: bool = False,
    by_channel: bool = False,
) -> Dict[str, Any]:
    """Re-run whisper on an existing raw audio file (crash-recovery flow).

    ``by_channel`` transcribes each channel of a multi-source take on its own,
    one block of text per source.
    """
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    if not session.raw_path().exists():
        raise HTTPException(
            status_code=404,
            detail="raw audio missing — nothing to re-transcribe",
        )
    if by_channel and len(session.meta.channels or []) < 2:
        raise HTTPException(status_code=400, detail="this take holds one source")
    # A take that never reached /finish still has its sizes open.
    await _close_lossless_master(session)
    async with _recording_master_format(session):
        if by_channel:
            return await _transcribe_channels(request, session, language, translate)
        return await _transcribe_session_payload(request, session, language, translate=translate)


async def _polish_and_persist(
    session: Any,
    text: str,
    model: str,
    prompt: PolishPrompt,
    polish_client: PolishClient,
) -> Dict[str, Any]:
    try:
        result = await run_on(
            SERVICE_CALLS, polish_client.polish, text, model=model, system=prompt.system,
        )
    except PolishError as exc:
        session.mark_polish_failed(model, str(exc), prompt_id=prompt.id)
        session.write_meta()
        activity_log.record_event(
            "polish_failed", session_id=session.session_id, outcome="error",
            error=str(exc), payload={"model": model},
        )
        # 424 (Failed Dependency) instead of 502 so the Cloudflare
        # tunnel passes the JSON body through to the browser. Cloudflare
        # rewrites any 5xx from origin into its own HTML error page,
        # which clobbers the rich "upstream <addr> unreachable: ..."
        # message the hub returns.
        raise HTTPException(status_code=424, detail=str(exc))
    session.write_polished(
        result.polished_text,
        model=result.model,
        request_payload=result.request_payload,
        response_payload=result.response_payload,
        prompt_id=prompt.id,
    )
    session.write_meta()
    activity_log.record_event(
        "polished", session_id=session.session_id,
        word_count=len(result.polished_text.split()) if result.polished_text else 0,
        payload={"model": result.model},
    )
    return {
        "session_id": session.session_id,
        "polished": result.polished_text,
        "model": result.model,
        "prompt_id": prompt.id,
    }


@router.post("/api/sessions/{session_id}/polish")
async def polish_session(session_id: str, request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    cfg: WebappConfig = current_webapp_config(request.app)
    model = _resolve_model(body.get("model"), cfg)
    prompt = _resolve_prompt(body.get("prompt_id"), cfg)

    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")

    # The client may send the (possibly user-edited) transcript so the
    # archive matches what's on screen. Persist it before polishing.
    edited = body.get("transcript")
    if isinstance(edited, str) and edited.strip():
        session.write_transcript(edited)
        session.write_meta()
        transcript = edited
    else:
        transcript = session.read_transcript()
    if not transcript:
        raise HTTPException(
            status_code=400,
            detail="no transcript yet — record first",
        )

    polish_client: PolishClient = request.app.state.polish_client
    return await _polish_and_persist(session, transcript, model, prompt, polish_client)


@router.post("/api/polish-text")
async def polish_text(request: Request) -> Dict[str, Any]:
    """Polish arbitrary pasted text without a recording.

    Creates a text-only session (no raw audio) so the result lands in
    History alongside dictated takes.
    """
    body = await maybe_json(request)
    cfg: WebappConfig = current_webapp_config(request.app)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    model = _resolve_model(body.get("model"), cfg)
    prompt = _resolve_prompt(body.get("prompt_id"), cfg)
    language = body.get("language")
    if language is not None and not isinstance(language, str):
        language = None

    archive: SessionArchive = request.app.state.archive
    session = archive.new_session(language=language, source="webapp")
    activity_log.record_event(
        "session_created", session_id=session.session_id, source="webapp",
    )
    session.write_transcript(text)
    session.write_meta()

    polish_client: PolishClient = request.app.state.polish_client
    return await _polish_and_persist(session, text, model, prompt, polish_client)


@router.post("/api/save-text")
async def save_text(request: Request) -> Dict[str, Any]:
    """Save arbitrary pasted text as a history entry without polishing.

    Mirrors /api/polish-text but skips the LLM call — the text lands in
    the archive as if it had been dictated, so the user can polish it
    later from the History list (or just keep it as a record).
    """
    body = await maybe_json(request)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    language = body.get("language")
    if language is not None and not isinstance(language, str):
        language = None

    archive: SessionArchive = request.app.state.archive
    session = archive.new_session(language=language, source="webapp")
    activity_log.record_event(
        "session_created", session_id=session.session_id, source="webapp",
    )
    session.write_transcript(text)
    session.write_meta()
    return {
        "session_id": session.session_id,
        "transcript": text,
    }


@router.get("/api/sessions/{session_id}/text")
async def get_session_text(session_id: str, request: Request) -> Dict[str, Any]:
    """Return the full transcript and polished text for one session.

    The list endpoint only returns 200-char previews to keep the page
    light; this endpoint backs the history Copy buttons so the user
    gets the full text, not the truncated preview.
    """
    session = request.app.state.archive.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    return {
        "session_id": session.session_id,
        "transcript": session.read_transcript() or "",
        "polished": session.read_polished() or "",
    }


# --------------------------------------------------------------- helpers


async def _close_lossless_master(session) -> None:
    """Write a streamed WAV master's real sizes; only its header changes."""
    path = session.raw_path()
    if path.name == LOSSLESS_AUDIO_FILENAME:
        await run_on(AUDIO_FILES, close_wav_sizes, path)


@contextlib.asynccontextmanager
async def _recording_master_format(session) -> AsyncIterator[None]:
    """Record the master's format on the take, probing beside the block's work
    so a transcription does not wait for it. Recorded on a failed one too."""
    probe = asyncio.ensure_future(
        run_on(AUDIO_FILES, probe_master_format, session.raw_path())
    )
    try:
        yield
    finally:
        session.meta.master_format = await probe
        session.write_meta()


async def _transcribe_session_payload(
    request: Request,
    session,
    language: Optional[str],
    translate: bool = False,
) -> Dict[str, Any]:
    """Shared finish path: transcode → whisper → write transcript → meta."""
    app_cfg = request.app.state.app_config
    raw_path = session.raw_path()
    wav_path = session.wav_path()

    try:
        await run_on(
            AUDIO_FILES, transcode_to_wav, raw_path, wav_path, DEFAULT_SAMPLE_RATE,
        )
    except AudioToolMissing as exc:
        activity_log.record_event(
            "transcribe_failed", session_id=session.session_id, outcome="error",
            source=session.meta.source, error=str(exc),
        )
        raise HTTPException(status_code=503, detail=redact(exc))
    except AudioTranscodeError as exc:
        session.meta.error = str(exc)
        session.write_meta()
        activity_log.record_event(
            "transcribe_failed", session_id=session.session_id, outcome="error",
            source=session.meta.source, error=str(exc),
        )
        raise HTTPException(status_code=500, detail=f"transcode failed: {redact(exc)}")

    chosen_lang = language or session.meta.language or app_cfg.language
    iso = resolve_iso(chosen_lang)

    # Silence gate — skip whisper entirely on near-silent audio so it
    # can't hallucinate "Thanks for watching" on an empty take.
    cfg: WebappConfig = current_webapp_config(request.app)
    silent, dbfs = await run_on(
        AUDIO_FILES, is_silent_wav, wav_path, cfg.silence_dbfs_threshold,
    )
    if silent:
        session.write_transcript("")
        session.meta.language = chosen_lang
        session.meta.extra["silence_dbfs"] = round(dbfs, 1)
        session.write_meta()
        logger.info(
            f"🤫 Skipped whisper for {session.session_id}: "
            f"{dbfs:.1f} dBFS < {cfg.silence_dbfs_threshold} dBFS threshold"
        )
        activity_log.record_event(
            "silence_skipped", session_id=session.session_id,
            source=session.meta.source, payload={"dbfs": round(dbfs, 1)},
        )
        return {
            "session_id": session.session_id,
            "transcript": "",
            "language": chosen_lang,
            "silent": True,
            "dbfs": round(dbfs, 1),
        }

    # Quiet-environment gain boost — amplifies the take before whisper sees
    # it. Runs after the silence gate so the gate's calibration is unaffected.
    if cfg.gain_boost_enabled:
        await run_on(AUDIO_FILES, apply_gain_to_wav, wav_path, cfg.gain_boost_db)

    client: TranscriptionClient = request.app.state.transcription_client
    try:
        text = await run_on(
            SERVICE_CALLS, client.transcribe_file, wav_path, iso, translate,
        )
    except TranscriptionError as exc:
        session.meta.error = str(exc)
        session.write_meta()
        activity_log.record_event(
            "transcribe_failed", session_id=session.session_id, outcome="error",
            source=session.meta.source, error=str(exc),
        )
        raise HTTPException(status_code=502, detail=redact(exc))

    text = (text or "").strip()
    session.write_transcript(text)
    session.meta.language = chosen_lang
    _ensure_duration(session)
    served = _record_served(session, client)
    session.write_meta()
    activity_log.record_event(
        "transcribed", session_id=session.session_id, source=session.meta.source,
        duration_seconds=session.meta.duration_seconds,
        word_count=len(text.split()) if text else 0,
        payload={"language": iso},
    )

    return {
        "session_id": session.session_id,
        "transcript": text,
        "language": chosen_lang,
        **served,
    }


async def _transcribe_channels(
    request: Request,
    session,
    language: Optional[str],
    translate: bool,
) -> Dict[str, Any]:
    """One transcript with a headed block for each channel of the master.

    A silent channel is named as such and never reaches whisper.
    """
    cfg: WebappConfig = current_webapp_config(request.app)
    client: TranscriptionClient = request.app.state.transcription_client
    chosen_lang = language or session.meta.language or request.app.state.app_config.language
    iso = resolve_iso(chosen_lang)
    blocks = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for index, source in enumerate(session.meta.channels):
                wav = Path(tmp) / f"channel{index}.wav"
                await run_on(AUDIO_FILES, channel_to_wav, session.raw_path(), wav, index)
                silent, _ = await run_on(
                    AUDIO_FILES, is_silent_wav, wav, cfg.silence_dbfs_threshold,
                )
                text = ""
                if not silent:
                    if cfg.gain_boost_enabled:
                        await run_on(AUDIO_FILES, apply_gain_to_wav, wav, cfg.gain_boost_db)
                    text = await run_on(SERVICE_CALLS, client.transcribe_file, wav, iso, translate)
                blocks.append(f"{source.capitalize()}:\n{(text or '').strip() or '(silent)'}")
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
    served = _record_served(session, client)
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


def _ensure_duration(session) -> None:
    """Fill ``meta.duration_seconds`` from the take's WAV when the client sent none.

    API callers never report a duration, so without this every one of their
    ``transcribed`` events logs NULL and words-per-minute is computed from the
    PWA minority. A client-reported value (wall-clock, pauses included) wins.
    """
    if session.meta.duration_seconds is not None:
        return
    derived = wav_duration_seconds(session.wav_path())
    if derived is not None:
        session.meta.duration_seconds = round(derived, 2)


def _record_served(session, client: TranscriptionClient) -> Dict[str, str]:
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


def _resolve_prompt(
    prompt_id: Optional[str],
    cfg: WebappConfig,
) -> PolishPrompt:
    """Pick the prompt the client asked for, falling back to config default
    and finally to the first available entry."""
    pid = prompt_id if isinstance(prompt_id, str) and prompt_id else None
    if not pid:
        pid = cfg.polish_prompt_default
    return get_prompt(pid)


def _resolve_model(model: Any, cfg: WebappConfig) -> str:
    """Pick the polish model the client asked for, falling back to the
    configured default. Reject anything not in ``polish_models_available``
    with HTTP 400 so a typo can't waste a 120-second hub timeout (and
    trip the Cloudflare tunnel's 100 s edge cutoff with an HTML error
    page that the frontend can't render usefully)."""
    candidate = model if isinstance(model, str) and model.strip() else cfg.polish_model_default
    if candidate not in cfg.polish_models_available:
        raise HTTPException(
            status_code=400,
            detail=(
                f"unknown polish model {candidate!r}; "
                f"allowed: {cfg.polish_models_available}"
            ),
        )
    return candidate


def _ensure_partial_worker(app: FastAPI, session) -> PartialWorker:
    """Get-or-create the rolling-transcription worker for ``session``.

    Returns a worker even when rolling transcription is disabled — its
    ``mark_dirty`` and ``subscribe`` methods are cheap no-ops in that
    case (no background loop ever runs, no events ever fire). Keeping
    the handler call sites unconditional simplifies the code.
    """
    workers: Dict[str, PartialWorker] = app.state.partial_workers
    existing = workers.get(session.session_id)
    if existing is not None:
        return existing

    cfg: WebappConfig = current_webapp_config(app)
    app_cfg = app.state.app_config
    interval = float(cfg.partial_interval_seconds or 0.0)

    transcription_client: TranscriptionClient = app.state.transcription_client

    def _resolve_iso_for_session() -> Optional[str]:
        chosen = session.meta.language or app_cfg.language
        return resolve_iso(chosen)

    async def _transcribe(wav_path: Path) -> str:
        # Partial passes have no silence gate to stay orthogonal to — apply
        # the boost unconditionally so partial and final transcripts share
        # the same audio quality.
        if cfg.gain_boost_enabled:
            await run_on(AUDIO_FILES, apply_gain_to_wav, wav_path, cfg.gain_boost_db)
        iso = _resolve_iso_for_session()
        return await run_on(
            SERVICE_CALLS, transcription_client.transcribe_file, wav_path, iso, False,
        )

    async def _transcode(src: Path, dst: Path) -> None:
        await run_on(
            AUDIO_FILES, transcode_to_wav, src, dst, DEFAULT_SAMPLE_RATE,
        )

    effective_interval = interval if interval > 0 else 2.0
    worker = PartialWorker(
        session=session,
        interval_seconds=effective_interval,
        transcribe=_transcribe,
        transcode=_transcode,
        # Only worth reaping a worker whose loop is actually running.
        stale_after_seconds=(
            effective_interval * _PARTIAL_WORKER_STALE_MULTIPLIER if interval > 0 else 0.0
        ),
        on_stale=lambda: workers.pop(session.session_id, None),
    )
    workers[session.session_id] = worker
    if interval > 0:
        worker.start()
    return worker


async def _shutdown_partial_worker(app: FastAPI, session_id: str) -> None:
    worker = app.state.partial_workers.pop(session_id, None)
    if worker is not None:
        await worker.stop()
