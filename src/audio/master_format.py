"""Name the format of a take's master file: container, codec, channels, sample rate.

The master is what the recorder sent, kept byte for byte; its file name and the
declared content type say nothing reliable about it, so the bytes are read. A WAV
header is parsed here and needs no tool; anything else is asked of ffprobe. A
field that could not be established is ``None``, never a guess.
"""

from __future__ import annotations

# Standard library imports
import json
import logging
import struct
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from src.audio.ffmpeg_tool import find_ffprobe
from src.no_window import NO_WINDOW

logger = logging.getLogger(__name__)

# ffprobe reads headers only, so this bounds a wedged process, not a long take.
_FFPROBE_TIMEOUT_S = 15
_HEADER_BYTES = 4096
_WAV_PCM, _WAV_FLOAT, _WAV_EXTENSIBLE = 1, 3, 0xFFFE


def probe_master_format(path: Path) -> Optional[Dict[str, Any]]:
    """``{container, codec, channels, sample_rate}`` of ``path``.

    ``None`` when the file could not be read at all.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(_HEADER_BYTES)
    except OSError as exc:
        logger.warning(f"⚠️  Could not read the master {path}: {exc}")
        return None
    fmt: Dict[str, Any] = {
        "container": sniff_container(head), "codec": None, "channels": None, "sample_rate": None,
    }
    if fmt["container"] == "wav":
        fmt.update(_wav_stream(head))
    else:
        fmt.update(_ffprobe_stream(path))
    return fmt


def sniff_container(head: bytes) -> Optional[str]:
    """The container a file's first bytes name, or ``None``."""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"\x1a\x45\xdf\xa3":  # EBML: WebM names itself in the DocType
        return "webm" if b"webm" in head[:64] else "matroska"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"fLaC":
        return "flac"
    return None


def _wav_stream(head: bytes) -> Dict[str, Any]:
    pos = 12
    while pos + 8 <= len(head):
        chunk_id = head[pos:pos + 4]
        (size,) = struct.unpack("<I", head[pos + 4:pos + 8])
        body = pos + 8
        if chunk_id == b"fmt " and body + 16 <= len(head):
            tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", head[body:body + 16])
            # The extensible form carries the real tag at the start of its sub-format.
            if tag == _WAV_EXTENSIBLE and body + 26 <= len(head):
                (tag,) = struct.unpack("<H", head[body + 24:body + 26])
            codec = None
            if tag == _WAV_PCM:
                codec = "pcm_u8" if bits == 8 else f"pcm_s{bits}le"
            elif tag == _WAV_FLOAT:
                codec = f"pcm_f{bits}le"
            return {"codec": codec, "channels": channels, "sample_rate": rate}
        pos = body + size + (size & 1)
    return {}


def _ffprobe_stream(path: Path) -> Dict[str, Any]:
    tool = find_ffprobe()
    if tool is None:
        logger.info("ℹ️  ffprobe not found: the master's codec, channels and rate stay unknown")
        return {}
    cmd = [
        str(tool), "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,channels,sample_rate", "-of", "json", str(path),
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False, creationflags=NO_WINDOW, timeout=_FFPROBE_TIMEOUT_S,
        )
        stream = json.loads(result.stdout)["streams"][0]
        rate = stream.get("sample_rate")
        return {
            "codec": stream.get("codec_name"),
            "channels": stream.get("channels"),
            "sample_rate": int(rate) if rate else None,
        }
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError) as exc:
        logger.warning(f"⚠️  ffprobe could not name the format of {path.name}: {exc}")
        return {}
