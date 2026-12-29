"""What a multi-source take really captured, in the server log at info level.

A silent file says nothing about why. These lines separate a source that
delivered nothing from one lost in the browser's mix, and from one a download
merely hid.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.webapp.audio import AudioToolMissing, AudioTranscodeError, channel_levels_db
from app.webapp.route_pools import AUDIO_FILES, run_on
from src.history.archive import Session
from src.safe_files.safe_redact import redact

logger = logging.getLogger(__name__)
# The server runs at warning, which would drop the only trace of a silent take.
logger.setLevel(logging.INFO)

_FIELDS = (
    "device", "group", "rate", "channels", "muted", "enabled", "state", "source_db", "recorded_db",
)


def _plain(value: Any) -> str:
    """A client's value as one short word, so it cannot forge a log line."""
    return "none" if value is None else re.sub(r"[^\w.\-]", "", str(value))[:24]


def log_capture_report(session_id: str, report: Any) -> None:
    """Log the browser's own account of each source; anything malformed is skipped."""
    if not isinstance(report, dict) or not isinstance(report.get("sources"), list):
        return
    said = "; ".join(
        " ".join([_plain(s.get("name")), *(f"{f}={_plain(s.get(f))}" for f in _FIELDS)])
        for s in report["sources"][:2] if isinstance(s, dict)
    )
    logger.info(
        f"ℹ️  take {session_id}: browser capture, graph {_plain(report.get('context'))} "
        f"at {_plain(report.get('rate'))} Hz, devices {_plain(report.get('devices'))}: {said}"
    )


async def log_channel_levels(session: Session) -> None:
    """Log the RMS level of each channel in the take's master file."""
    sid, names = session.session_id, session.meta.channels or []
    try:
        levels = await run_on(AUDIO_FILES, channel_levels_db, session.raw_path())
    except (AudioToolMissing, AudioTranscodeError) as exc:
        logger.info(f"ℹ️  take {sid}: channel levels unknown ({redact(exc)})")
        return
    said = ", ".join(f"{name} {level:.1f} dBFS" for name, level in zip(names, levels, strict=False))
    logger.info(f"ℹ️  take {sid}: {len(levels)} channels in the file; RMS {said or 'unknown'}")
