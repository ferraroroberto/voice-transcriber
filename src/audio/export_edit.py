"""Trim and silence cutting for a downloaded copy, as ffmpeg filters.

Both shape the copy only, ahead of any export preset, so a preset's loudness is
measured on the audio that is kept. Times are seconds into the copy as it would
come out uncut: the same timeline the waveform shows.
"""

from __future__ import annotations

# Standard library imports
from array import array
from pathlib import Path
from typing import NamedTuple, Optional

# The waveform needs the shape of the take, not its sound.
WAVEFORM_RATE = 8000
_FULL_SCALE = 32768
_SAMPLE_BYTES = 2
_READ_SAMPLES = 1 << 16


class ExportEdit(NamedTuple):
    start: Optional[float] = None
    end: Optional[float] = None
    cut_silence: bool = False
    silence_db: float = -40.0
    silence_min: float = 1.0

    @property
    def trims(self) -> bool:
        return self.start is not None or self.end is not None

    def __bool__(self) -> bool:
        return self.trims or self.cut_silence


def edit_filters(edit: ExportEdit) -> list[str]:
    """The filters for ``edit``, in the order they must run."""
    filters: list[str] = []
    if edit.trims:
        bounds = []
        if edit.start is not None:
            bounds.append(f"start={edit.start:.3f}")
        if edit.end is not None:
            bounds.append(f"end={edit.end:.3f}")
        # Count time in samples, as the waveform does, not by the container's stamps.
        filters += ["asetpts=N/SR/TB", "atrim=" + ":".join(bounds), "asetpts=PTS-STARTPTS"]
    if edit.cut_silence:
        threshold = f"{edit.silence_db:g}dB"
        # Every pause longer than ``silence_min`` is shortened to that length.
        # ``stop_mode=all`` cuts only where every channel is quiet, so a two-channel
        # take keeps one side's speech while the other side listens.
        filters.append(
            f"silenceremove=start_periods=1:start_threshold={threshold}"
            f":start_silence={edit.silence_min:g}"
            f":stop_periods=-1:stop_threshold={threshold}"
            f":stop_duration={edit.silence_min:g}:stop_mode=all"
        )
    return filters


def describe_edit(edit: ExportEdit) -> str:
    """What the download says was cut (ASCII, it travels in a header)."""
    said = []
    if edit.trims:
        start = f"{edit.start:.1f} s" if edit.start is not None else "the start"
        end = f"{edit.end:.1f} s" if edit.end is not None else "the end"
        said.append(f"trimmed from {start} to {end}")
    if edit.cut_silence:
        said.append(f"pauses over {edit.silence_min:g} s shortened (below {edit.silence_db:g} dB)")
    return ", ".join(said)


def waveform_peaks(pcm: Path, buckets: int) -> tuple[float, list[float]]:
    """``(seconds, peaks)`` of a mono 16-bit PCM file at :data:`WAVEFORM_RATE`.

    Each peak is the loudest sample of one equal slice, 0 to 1. The file is read
    in chunks, so an hour-long take costs no more memory than a short one.
    """
    total = pcm.stat().st_size // _SAMPLE_BYTES
    if not total:
        return 0.0, []
    buckets = min(buckets, total)
    peaks = [0] * buckets
    position = 0
    with open(pcm, "rb") as fh:
        while block := fh.read(_READ_SAMPLES * _SAMPLE_BYTES):
            samples = array("h", block[: len(block) - len(block) % _SAMPLE_BYTES])
            offset = 0
            while offset < len(samples):
                bucket = position * buckets // total
                # The first sample of the next bucket.
                boundary = -(-(bucket + 1) * total // buckets)
                piece = samples[offset : offset + boundary - position]
                peaks[bucket] = max(peaks[bucket], max(piece), -min(piece))
                offset += len(piece)
                position += len(piece)
    return total / WAVEFORM_RATE, [round(min(p / _FULL_SCALE, 1.0), 3) for p in peaks]
