"""The processing chains an audio download can apply, as ffmpeg filters.

A preset shapes the downloaded copy only; the master is never touched. Both
chains cut rumble, even out levels and stop peaks; Podcast then sets the
loudness in two passes, the first measuring what the second corrects.
"""

from __future__ import annotations

# Standard library imports
import json
import math
from typing import NamedTuple, Optional

_CLEANUP_FILTERS = (
    "highpass=f=80",
    "acompressor=threshold=-18dB:ratio=2:attack=20:release=250",
    # ``level`` defaults to on, which would raise the take back up to 0 dB.
    "alimiter=limit=-1.5dB:level=disabled",
)
_LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
# loudnorm's measurement key, and the option that hands it to the second pass.
_MEASURED = (
    ("input_i", "measured_I"),
    ("input_tp", "measured_TP"),
    ("input_lra", "measured_LRA"),
    ("input_thresh", "measured_thresh"),
    ("target_offset", "offset"),
)


class ExportPreset(NamedTuple):
    chain: str  # what the download says it applied; ASCII, it travels in a header
    two_pass_loudness: bool


EXPORT_PRESETS = {
    "cleanup": ExportPreset("high-pass, gentle compression, limiter", False),
    "podcast": ExportPreset("high-pass, gentle compression, limiter, loudness -16 LUFS", True),
}


def cleanup_filter() -> str:
    return ",".join(_CLEANUP_FILTERS)


def measure_filter() -> str:
    """The first loudness pass: the chain, then loudnorm printing what it heard."""
    return f"{cleanup_filter()},{_LOUDNORM}:print_format=json"


def loudness_filter(measure_log: str, sample_rate: int) -> Optional[str]:
    """The second pass, from the first one's stderr.

    ``None`` when there is no loudness to correct (silence, or a take shorter
    than the 400 ms a measurement needs). loudnorm works at 192 kHz, so the
    result is brought back to the master's rate.
    """
    start, end = measure_log.rfind("{"), measure_log.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        stats = json.loads(measure_log[start:end + 1])
        values = {option: float(stats[key]) for key, option in _MEASURED}
    except (ValueError, KeyError, TypeError):
        return None
    if not all(math.isfinite(v) for v in values.values()):
        return None
    measured = ":".join(f"{option}={value}" for option, value in values.items())
    return f"{cleanup_filter()},{_LOUDNORM}:{measured}:linear=true,aresample={sample_rate}"
