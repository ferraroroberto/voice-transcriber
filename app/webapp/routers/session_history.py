"""History API — list, export, keep and delete the takes on disk."""

from __future__ import annotations

# Standard library imports
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

# Third-party imports
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.webapp.routers.sessions import _shutdown_partial_worker
from src.history import activity_log
from src.history.archive import SessionArchive, parse_created_at

logger = logging.getLogger(__name__)

router = APIRouter()

def _resolve_since(days: Optional[int], since: Optional[str]) -> Optional[datetime]:
    """Compute the window cutoff (naive local) from ``days``/``since``.

    Explicit ``since`` (ISO 8601) wins; otherwise ``days`` is taken as N
    days back from now. Returns ``None`` when neither is given (no
    window). Raises 400 on an unparseable ``since`` or non-positive
    ``days``.
    """
    if since is not None:
        cutoff = parse_created_at(since)
        if cutoff is None:
            raise HTTPException(
                status_code=400, detail=f"unparseable 'since' value: {since!r}"
            )
        return cutoff
    if days is not None:
        if days < 1:
            raise HTTPException(status_code=400, detail="'days' must be >= 1")
        return datetime.now() - timedelta(days=days)
    return None


@router.get("/api/sessions")
async def list_sessions(
    request: Request,
    limit: int = 10,
    offset: int = 0,
    days: Optional[int] = None,
    since: Optional[str] = None,
) -> Dict[str, Any]:
    archive: SessionArchive = request.app.state.archive
    if limit < 1:
        limit = 10
    if offset < 0:
        offset = 0
    window = _resolve_since(days, since)
    # Fetch one extra row so we know whether a further page exists without
    # an O(N) count — this probe is incognito-aware, so it's the
    # authoritative "Load more" signal (``total`` below is a cheap
    # folder count that may include incognito takes).
    page_plus_one = archive.list_sessions(
        limit=limit + 1, offset=offset, since=window
    )
    has_more = len(page_plus_one) > limit
    sessions = page_plus_one[:limit]
    total = archive.count_sessions()
    return {
        "sessions": [_list_row(s) for s in sessions],
        "total": total,
        "has_more": has_more,
        "offset": offset,
        "limit": limit,
    }


@router.get("/api/sessions/transcripts")
async def list_session_transcripts(
    request: Request,
    days: Optional[int] = None,
    since: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """Bulk full-transcript export over a date window — the mining path.

    Returns the full ``transcript`` text for every non-incognito session
    in the window in one call, avoiding the N+1 ``/text`` fetches a
    consumer would otherwise make. Backs the hub dictionary miner.
    Empty transcripts are omitted. Newest-first.
    """
    archive: SessionArchive = request.app.state.archive
    window = _resolve_since(days, since)
    if limit is not None and limit < 1:
        limit = None
    sessions = archive.list_sessions(limit=limit, since=window)
    transcripts: List[Dict[str, Any]] = []
    for s in sessions:
        text = s.read_transcript()
        if text and text.strip():
            transcripts.append(
                {
                    "session_id": s.session_id,
                    "created_at": s.meta.created_at,
                    "transcript": text,
                }
            )
    return {"transcripts": transcripts, "count": len(transcripts)}


@router.delete("/api/sessions")
async def delete_all_sessions(request: Request) -> Dict[str, Any]:
    archive: SessionArchive = request.app.state.archive
    removed = archive.cleanup_all()
    activity_log.record_event("sessions_cleared", payload={"removed": removed})
    # Stop every active worker — sessions they were tied to are gone.
    for sid in list(request.app.state.partial_workers.keys()):
        await _shutdown_partial_worker(request.app, sid)
    return {"removed": removed}


@router.delete("/api/sessions/{session_id}")
async def delete_one_session(
    session_id: str, request: Request
) -> Dict[str, Any]:
    archive: SessionArchive = request.app.state.archive
    if not archive.delete_session(session_id):
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    activity_log.record_event("session_deleted", session_id=session_id)
    await _shutdown_partial_worker(request.app, session_id)
    return {"removed": session_id}


@router.delete("/api/sessions/older-than/{days}")
async def delete_old_sessions(
    days: int, request: Request
) -> Dict[str, Any]:
    if days < 1:
        raise HTTPException(status_code=400, detail="days must be >= 1")
    archive: SessionArchive = request.app.state.archive
    removed, skipped_kept = archive.sweep_older_than(days)
    if removed:
        activity_log.record_event(
            "sessions_cleared", payload={"removed": removed, "older_than_days": days},
        )
    return {"removed": removed, "skipped_kept": skipped_kept}


class _KeepBody(BaseModel):
    kept: bool


@router.put("/api/sessions/{session_id}/kept")
async def set_session_kept(
    session_id: str, body: _KeepBody, request: Request
) -> Dict[str, Any]:
    """Keep a take out of every retention sweep, or put it back in."""
    archive: SessionArchive = request.app.state.archive
    if archive.set_kept(session_id, body.kept) is None:
        raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
    return {"session_id": session_id, "kept": body.kept}


def _list_row(s) -> Dict[str, Any]:
    """One History row. ``word_count`` counts the text Copy takes (the
    polished version when there is one), read once with the previews."""
    transcript = s.read_transcript()
    polished = s.read_polished()
    return {
        "session_id": s.session_id,
        "created_at": s.meta.created_at,
        "language": s.meta.language,
        "source": s.meta.source,
        "quality": s.meta.quality,
        "voice_processing": s.meta.voice_processing,
        "channels": s.meta.channels,
        "tracks": s.track_count,
        "master_format": s.meta.master_format,
        "transcript_chars": s.meta.transcript_chars,
        "polish_model": s.meta.polish_model,
        "polish_prompt_id": s.meta.polish_prompt_id,
        "polish_succeeded": s.meta.polish_succeeded,
        "raw_bytes": s.meta.raw_bytes,
        "audio_bytes": s.audio_bytes(),
        "has_audio": s.has_audio(),
        "kept": s.meta.kept,
        "duration_seconds": s.meta.duration_seconds,
        "served_model": s.meta.served_model,
        "served_host": s.meta.served_host,
        "transcript_preview": _preview(transcript, 200),
        "polished_preview": _preview(polished, 200),
        "word_count": len((polished or transcript or "").split()),
    }


def _preview(text: Optional[str], n: int) -> Optional[str]:
    if not text:
        return None
    text = text.strip().replace("\n", " ")
    return text if len(text) <= n else text[: n - 1] + "…"
