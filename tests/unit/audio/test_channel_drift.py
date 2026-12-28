"""The drift tool reads a known drift off a synthetic take, and refuses an unmatched one."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from scripts.tools.channel_drift import channel_lags, drift_per_minute

_RATE = 8000


def _write(path: Path, mic: np.ndarray, computer: np.ndarray) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(_RATE)
        wav.writeframes(np.column_stack((mic, computer)).astype("<i2").tobytes())


def test_a_mic_that_slips_six_samples_a_minute_is_measured(tmp_path: Path) -> None:
    computer = np.random.default_rng(1).integers(-8000, 8000, _RATE * 250)
    # Each minute the mic hears the computer a further 6 samples late.
    mic = np.concatenate([
        np.roll(computer, 40 + 6 * minute)[minute * 60 * _RATE:(minute + 1) * 60 * _RATE]
        for minute in range(5)
    ])
    _write(tmp_path / "take.wav", mic[: len(computer)], computer)

    _, lags = channel_lags(tmp_path / "take.wav")

    assert [lag for _, lag in lags] == [40, 46, 52, 58, 64]
    assert abs(drift_per_minute(lags) - 6.0) < 0.01


def test_channels_that_share_nothing_give_no_reading(tmp_path: Path) -> None:
    rng = np.random.default_rng(2)
    _write(tmp_path / "take.wav", rng.integers(-8000, 8000, _RATE * 130),
           rng.integers(-8000, 8000, _RATE * 130))

    assert channel_lags(tmp_path / "take.wav")[1] == []
