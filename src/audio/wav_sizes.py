"""Close the sizes of a WAV that was streamed with them open.

A lossless take goes out header first, before its length is known. Once the take
is in, the RIFF and data sizes are written from the file's real length, so audio
editors read it; the samples are not touched.
"""

from __future__ import annotations

# Standard library imports
import logging
import struct
from pathlib import Path

from src import runtime_files

logger = logging.getLogger(__name__)

_HEADER_BYTES = 4096
# A WAV size field is 32 bits: a longer take keeps its open-ended marker.
_MAX_SIZE = 0xFFFFFFFE


def close_wav_sizes(path: Path) -> bool:
    """Set ``path``'s RIFF and data sizes from its length.

    ``False`` when they were left as they are: not a WAV, or past 4 GiB.
    """
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            head = fh.read(_HEADER_BYTES)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE" or size - 8 > _MAX_SIZE:
            logger.info(f"ℹ️  {path.name} keeps its open-ended sizes ({size} bytes)")
            return False
        pos, align = 12, 1
        while pos + 8 <= len(head):
            chunk_id = head[pos:pos + 4]
            (chunk_size,) = struct.unpack("<I", head[pos + 4:pos + 8])
            if chunk_id == b"fmt " and pos + 22 <= len(head):
                align = struct.unpack("<H", head[pos + 20:pos + 22])[0] or 1
            elif chunk_id == b"data":
                body = pos + 8
                # Whole frames only, in case the last write was cut short.
                data = (size - body) - (size - body) % align
                with runtime_files.open_for_write(path, "r+b") as out:
                    out.seek(4)
                    out.write(struct.pack("<I", size - 8))
                    out.seek(pos + 4)
                    out.write(struct.pack("<I", data))
                return True
            pos += 8 + chunk_size + (chunk_size & 1)
    except OSError as exc:
        logger.warning(f"⚠️  Could not close the sizes of {path}: {exc}")
    return False
