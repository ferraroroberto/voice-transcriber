"""Measure the drift between the two channels of a mic + computer take.

Record with **Sources: Both** while the computer plays speech or music through
speakers the mic can hear, then run this on the downloaded take:

    .venv\\Scripts\\python.exe scripts\\tools\\channel_drift.py take.wav

The mic then carries a copy of the computer channel. Its delay behind that
channel is found once a window by cross-correlation: a steady delay means the
channels stay together, a delay that moves is drift. A window where the two do
not match well enough is left out, and too few matching windows is reported as
not measured (exit 3), never as no drift.
"""

from __future__ import annotations

# Standard library imports
import argparse
import logging
import sys
import tempfile
import wave
from pathlib import Path
from typing import Optional

# Third-party imports
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Local imports
from app.webapp.audio import export_wav  # noqa: E402

logger = logging.getLogger("channel_drift")

#: How long a stretch is correlated, and how often one is taken.
WINDOW_S = 10.0
STEP_S = 60.0
#: The furthest the mic is expected to trail the computer channel.
MAX_LAG_S = 0.5
#: A correlation peak this far above the typical value counts as a match.
MIN_SHARPNESS = 8.0
MIN_WINDOWS = 3


def window_lag(mic: np.ndarray, computer: np.ndarray, max_lag: int) -> Optional[int]:
    """Samples ``mic`` trails ``computer`` by, or ``None`` when they do not match."""
    size = 1 << int(np.ceil(np.log2(len(mic) + len(computer))))
    cross = np.fft.rfft(mic, size) * np.conj(np.fft.rfft(computer, size))
    # Phase transform: a room's colouring would otherwise smear the peak.
    cross /= np.abs(cross) + 1e-12
    correlation = np.fft.irfft(cross, size)
    near = np.concatenate((correlation[-max_lag:], correlation[: max_lag + 1]))
    peak = int(np.argmax(np.abs(near)))
    typical = float(np.sqrt(np.mean(near**2)))
    if typical == 0 or abs(near[peak]) / typical < MIN_SHARPNESS:
        return None
    return peak - max_lag


def channel_lags(path: Path) -> tuple[int, list[tuple[float, int]]]:
    """``(sample_rate, [(seconds, lag_samples), ...])`` of a two-channel 16-bit WAV."""
    with wave.open(str(path), "rb") as wav:
        rate, channels, width = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
        if channels != 2 or width != 2:
            raise ValueError(f"expected 2 channels of 16-bit audio, got {channels} x {width * 8}-bit")
        window, step = int(WINDOW_S * rate), int(STEP_S * rate)
        lags: list[tuple[float, int]] = []
        for start in range(0, max(wav.getnframes() - window, 0) + 1, step):
            wav.setpos(start)
            pairs = np.frombuffer(wav.readframes(window), dtype="<i2").reshape(-1, 2).astype(float)
            lag = window_lag(pairs[:, 0], pairs[:, 1], int(MAX_LAG_S * rate))
            if lag is not None:
                lags.append((start / rate, lag))
    return rate, lags


def drift_per_minute(lags: list[tuple[float, int]]) -> float:
    """Samples of drift per minute: the slope of the lags over time."""
    seconds, samples = zip(*lags)
    return float(np.polyfit(np.array(seconds) / 60.0, np.array(samples, dtype=float), 1)[0])


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("take", type=Path, help="the take's audio, any format ffmpeg reads")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "take.wav"
        export_wav(args.take, wav)
        rate, lags = channel_lags(wav)
    for seconds, lag in lags:
        logger.info(f"minute {seconds / 60:5.1f}: mic trails by {lag} samples ({lag / rate * 1000:.2f} ms)")
    if len(lags) < MIN_WINDOWS:
        logger.info(f"⚠️  Not measured: {len(lags)} matching window(s), {MIN_WINDOWS} needed. "
                    "Play audio through speakers the mic can hear.")
        return 3
    spread = max(lag for _, lag in lags) - min(lag for _, lag in lags)
    logger.info(f"drift {drift_per_minute(lags):+.2f} samples per minute over {len(lags)} windows, "
                f"delay spread {spread} samples ({spread / rate * 1000:.2f} ms)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
