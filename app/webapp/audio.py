"""Audio transcoding helpers — webm/opus → 16 kHz mono WAV via ffmpeg.

Whisper.cpp's `whisper-server` uses miniaudio for decoding, which does
not support webm/opus. The browser's `MediaRecorder` produces webm/opus
by default. So we shell out to `ffmpeg` to bridge the two formats.

`ffmpeg` is located by `src.audio.ffmpeg_tool`. If it is not found,
`transcode_to_wav` raises `AudioToolMissing` with the install command.

A take that is already 16 kHz mono 16-bit PCM WAV (the browser's PCM capture)
needs no conversion, so it is copied without ffmpeg and a PC without ffmpeg can
still transcribe it.
"""

from __future__ import annotations

# Standard library imports
import logging
import re
import struct
import subprocess
import wave
from pathlib import Path
from typing import Optional

from src import runtime_files
from src.audio.export_chain import (
    EXPORT_PRESETS,
    cleanup_filter,
    loudness_filter,
    measure_filter,
)
from src.audio.export_edit import (
    WAVEFORM_RATE,
    ExportEdit,
    edit_filters,
    waveform_peaks,
)
from src.audio.ffmpeg_tool import FFMPEG_INSTALL_COMMAND, find_ffmpeg
from src.audio.master_format import probe_master_format
from src.no_window import NO_WINDOW

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_RATE = 16000
# ffmpeg transcodes far faster than real time; 15 min covers hours of speech on a
# loaded box and still frees the request worker if ffmpeg wedges on a bad file.
FFMPEG_TIMEOUT_S = 900


# The fmt and data chunks sit within the first few hundred bytes of a real WAV,
# so a longer search means "not a WAV".
_WAV_HEADER_SCAN_BYTES = 4096
_WAV_PCM_FORMAT = 1
_WAV_OPEN_ENDED_SIZE = 0xFFFFFFFF
_WAV_BYTES_PER_FRAME = 2  # mono, 16-bit
_COPY_CHUNK_BYTES = 1 << 20


class AudioToolMissing(RuntimeError):
    """Raised when ffmpeg cannot be located on the system."""


class AudioTranscodeError(RuntimeError):
    """Raised when ffmpeg returns non-zero."""


def _scan_pcm_wav(src: Path, sample_rate: int) -> Optional[tuple[int, int]]:
    """Return ``(data_offset, data_bytes)`` when ``src`` is mono 16-bit PCM WAV at ``sample_rate``.

    The format comes from the file header, never the extension. A data length
    of ``0xFFFFFFFF`` or 0, or one running past the end of the file, marks an
    open-ended streamed take: the length is then the rest of the file, whole
    frames only. ``None`` means "not this shape" and the caller transcodes.
    """
    try:
        file_size = src.stat().st_size
        with open(src, "rb") as fh:
            head = fh.read(_WAV_HEADER_SCAN_BYTES)
    except OSError:
        return None
    if len(head) < 12 or head[0:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None

    pos = 12
    fmt_ok = False
    while pos + 8 <= len(head):
        chunk_id = head[pos:pos + 4]
        (chunk_size,) = struct.unpack("<I", head[pos + 4:pos + 8])
        body = pos + 8
        if chunk_id == b"fmt ":
            if chunk_size < 16 or body + 16 > len(head):
                return None
            tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", head[body:body + 16])
            fmt_ok = (
                tag == _WAV_PCM_FORMAT and channels == 1 and bits == 16 and rate == sample_rate
            )
            if not fmt_ok:
                return None
        elif chunk_id == b"data":
            if not fmt_ok:
                return None
            declared = chunk_size
            remaining = file_size - body
            if declared in (0, _WAV_OPEN_ENDED_SIZE) or declared > remaining:
                declared = remaining
            return body, declared - declared % _WAV_BYTES_PER_FRAME
        # Chunks are word-aligned: a pad byte follows an odd size.
        pos = body + chunk_size + (chunk_size & 1)
    return None


def _copy_pcm_wav(src: Path, dst: Path, data_offset: int, data_bytes: int, sample_rate: int) -> None:
    """Write ``dst`` as a closed canonical 44-byte-header WAV holding ``src``'s PCM."""
    header = (
        b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE"
        + b"fmt " + struct.pack(
            "<IHHIIHH", 16, _WAV_PCM_FORMAT, 1, sample_rate,
            sample_rate * _WAV_BYTES_PER_FRAME, _WAV_BYTES_PER_FRAME, 16,
        )
        + b"data" + struct.pack("<I", data_bytes)
    )
    written = 0
    with open(src, "rb") as fin, runtime_files.open_for_write(dst, "wb") as fout:
        fout.write(header)
        fin.seek(data_offset)
        while written < data_bytes:
            block = fin.read(min(_COPY_CHUNK_BYTES, data_bytes - written))
            if not block:
                break
            fout.write(block)
            written += len(block)
        if written < data_bytes:
            # The file shrank under us: keep the header honest about what landed.
            fout.seek(4)
            fout.write(struct.pack("<I", 36 + written))
            fout.seek(40)
            fout.write(struct.pack("<I", written))


def transcode_to_wav(
    src: Path,
    dst: Path,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    ffmpeg_path: Optional[Path] = None,
) -> Path:
    """Transcode any input file to 16 kHz mono PCM WAV at ``dst``.

    Overwrites ``dst`` if it exists. A take that is already mono 16-bit PCM WAV
    at ``sample_rate`` is copied with a closed header instead, so it needs no ffmpeg.
    """
    pcm = _scan_pcm_wav(src, sample_rate)
    if pcm is not None:
        logger.debug(f"🎞️  {src.name} is already {sample_rate} Hz mono PCM WAV, skipping ffmpeg")
        _copy_pcm_wav(src, dst, pcm[0], pcm[1], sample_rate)
        return dst

    _run_ffmpeg(
        src, dst, ["-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le"], ffmpeg_path,
    )
    return dst


def channel_to_wav(src: Path, dst: Path, channel: int, sample_rate: int = DEFAULT_SAMPLE_RATE) -> Path:
    """Write one channel of ``src`` (0 is the first) to ``dst``, ready for whisper."""
    _run_ffmpeg(
        src, dst,
        ["-vn", "-af", f"pan=mono|c0=c{channel}", "-ar", str(sample_rate), "-c:a", "pcm_s16le"],
    )
    return dst


def mix_tracks_wav(first: Path, second: Path, dst: Path, leads_ms: tuple[int, int] = (0, 0)) -> Path:
    """Write two tracks played together to ``dst``, each after its lead silence."""
    parts = [
        f"[{index}:a]{','.join(_lead_filter(lead) or ['anull'])}[a{index}]"
        for index, lead in enumerate(leads_ms)
    ]
    # Summed at full level with a limiter: amix's own scaling would halve both voices.
    parts.append("[a0][a1]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95[out]")
    _run_ffmpeg(
        first, dst,
        ["-i", str(second), "-filter_complex", ";".join(parts), "-map", "[out]",
         "-c:a", "pcm_s16le", "-rf64", "auto"],
    )
    return dst


def _lead_filter(lead_ms: int) -> list[str]:
    """Filters that put ``lead_ms`` of silence before the audio, if any."""
    return [f"adelay={lead_ms}:all=1"] if lead_ms > 0 else []


def _channel_filter(channel: Optional[int]) -> list[str]:
    """Filters that keep one channel of the source (0 is the first), if one is named."""
    return [] if channel is None else [f"pan=mono|c0=c{channel}"]


def channel_levels_db(src: Path) -> list[float]:
    """RMS level of each channel of ``src`` in dBFS, ``-inf`` for digital silence."""
    log = _run_ffmpeg(
        src, "-",
        ["-vn", "-af", "astats=measure_perchannel=RMS_level:measure_overall=none", "-f", "null"],
        log_level="info",
    )
    return [float(value) for value in re.findall(r"RMS level dB:\s*(\S+)", log)]


def export_wav(
    src: Path, dst: Path, lead_ms: int = 0, edit: ExportEdit = ExportEdit(),
    channel: Optional[int] = None,
) -> Path:
    """Decode ``src`` to 16-bit PCM WAV at ``dst``, keeping its rate.

    Every channel is kept unless ``channel`` names the one to write alone.
    """
    filters = [*_channel_filter(channel), *_lead_filter(lead_ms), *edit_filters(edit)]
    chain = ["-af", ",".join(filters)] if filters else []
    # ``-rf64 auto`` keeps a take past 4 GiB readable.
    _run_ffmpeg(src, dst, ["-vn", *chain, "-c:a", "pcm_s16le", "-rf64", "auto"])
    return dst


def export_processed_wav(
    src: Path, dst: Path, preset: str, lead_ms: int = 0, edit: ExportEdit = ExportEdit(),
    channel: Optional[int] = None,
) -> Path:
    """Write ``src`` through an export preset to a 16-bit PCM WAV at ``dst``.

    The master's rate and channels are kept (or only ``channel``); ``src`` is only
    read. ``edit`` runs before the preset, on the take with its lead silence in place.
    """
    before = [*_channel_filter(channel), *_lead_filter(lead_ms), *edit_filters(edit)]
    wav_args = ["-c:a", "pcm_s16le", "-rf64", "auto"]
    if not EXPORT_PRESETS[preset].two_pass_loudness:
        chain = ",".join([*before, cleanup_filter()])
        _run_ffmpeg(src, dst, ["-vn", "-af", chain, *wav_args])
        return dst

    rate = (probe_master_format(src) or {}).get("sample_rate")
    if not rate:
        raise AudioTranscodeError("could not read the take's sample rate")
    # loudnorm prints its measurement at info level; the null muxer writes nothing.
    measured = ",".join([*before, measure_filter()])
    log = _run_ffmpeg(src, "-", ["-vn", "-af", measured, "-f", "null"], log_level="info")
    second = loudness_filter(log, int(rate))
    if second is None:
        raise AudioTranscodeError("this take is too short or too quiet to set its loudness")
    chain = ",".join([*before, second])
    _run_ffmpeg(src, dst, ["-vn", "-af", chain, *wav_args])
    return dst


def take_waveform(
    src: Path, folder: Path, buckets: int, lead_ms: int = 0, channel: Optional[int] = None,
) -> tuple[float, list[float]]:
    """``(seconds, peaks)`` of ``src`` as a converted copy would play it.

    ``folder`` takes the throwaway mono PCM the peaks are read from.
    """
    pcm = folder / "waveform.pcm"
    filters = [*_channel_filter(channel), *_lead_filter(lead_ms)]
    _run_ffmpeg(
        src, pcm,
        ["-vn", *(["-af", ",".join(filters)] if filters else []), "-ac", "1", "-ar", str(WAVEFORM_RATE),
         "-c:a", "pcm_s16le", "-f", "s16le"],
    )
    return waveform_peaks(pcm, buckets)


def _run_ffmpeg(
    src: Path, dst: Path | str, output_args: list[str], ffmpeg_path: Optional[Path] = None,
    log_level: str = "error",
) -> str:
    """Run ffmpeg from ``src`` to ``dst``; return what it wrote to stderr."""
    tool = ffmpeg_path or find_ffmpeg()
    if tool is None:
        raise AudioToolMissing(
            f"ffmpeg not found. Install it in PowerShell with `{FFMPEG_INSTALL_COMMAND}` "
            "or drop `ffmpeg.exe` into `vendor/ffmpeg/`."
        )

    cmd = [str(tool), "-y", "-nostats", "-loglevel", log_level, "-i", str(src), *output_args, str(dst)]
    logger.debug(f"🎞️  ffmpeg {' '.join(cmd[1:])}")
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=NO_WINDOW,
            timeout=FFMPEG_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        raise AudioTranscodeError(f"ffmpeg timed out after {FFMPEG_TIMEOUT_S}s transcoding {src.name}") from None
    except OSError as exc:
        raise AudioTranscodeError(f"ffmpeg failed to launch: {exc}") from exc

    if result.returncode != 0:
        raise AudioTranscodeError(
            f"ffmpeg exited {result.returncode}: {result.stderr.strip()[-500:]}"
        )
    return result.stderr


def wav_duration_seconds(path: Path) -> Optional[float]:
    """Length of a PCM WAV in seconds (frames / rate), or ``None``.

    ``None`` means "could not tell" (missing or unreadable file), never zero:
    a caller must not log a fabricated duration for a take it could not measure.
    """
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
    except (OSError, EOFError, wave.Error) as exc:
        logger.warning(f"⚠️  Could not read duration of {path}: {exc}")
        return None
    if rate <= 0:
        return None
    return frames / rate
