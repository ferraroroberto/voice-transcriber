"""Measure how far two recording devices' clocks drift apart.

Two microphones on two devices each sample at their own crystal's pace, so two
tracks of one take slide apart. This counts the frames each input delivers
against the PC's monotonic clock; no audio is kept and no sound has to be made:

    .venv\\Scripts\\python.exe scripts\\tools\\device_drift.py --list
    .venv\\Scripts\\python.exe scripts\\tools\\device_drift.py 3 5 --minutes 30

With one device it reports that device against the PC clock only, which is not
the drift between two devices. A device that lost frames, or delivered too few
blocks, is reported as not measured (exit 3), never as no drift.
"""

from __future__ import annotations

# Standard library imports
import argparse
import logging
import sys
import time
from typing import Optional

# Third-party imports
import numpy as np
import sounddevice as sd

logger = logging.getLogger("device_drift")

#: The stretch the drift is stated over.
STATED_MINUTES = 30
#: The first blocks arrive unevenly while a stream settles.
SETTLE_S = 5.0
MIN_BLOCKS = 100


class Clock:
    """One input's frame count against the PC's monotonic clock."""

    def __init__(self, device: int) -> None:
        info = sd.query_devices(device)
        self.name = str(info["name"])
        self.nominal = float(info["default_samplerate"])
        self.frames = 0
        self.lost = False
        self.marks: list[tuple[float, int]] = []
        self.stream = sd.InputStream(
            device=device, samplerate=self.nominal, channels=1, callback=self._block,
        )

    def _block(self, _data: np.ndarray, frames: int, _time: object, status: sd.CallbackFlags) -> None:
        if status and self.marks:
            self.lost = True
        self.frames += frames
        self.marks.append((time.perf_counter(), self.frames))

    def rate_error(self) -> Optional[float]:
        """How much faster than its nominal rate the device runs, as a ratio."""
        if self.lost or not self.marks:
            return None
        start = self.marks[0][0] + SETTLE_S
        return rate_error([m for m in self.marks if m[0] >= start], self.nominal)


def rate_error(marks: list[tuple[float, int]], nominal: float) -> Optional[float]:
    """``fitted rate / nominal - 1`` of ``(seconds, frames)`` marks, or ``None``."""
    if len(marks) < MIN_BLOCKS:
        return None
    seconds, frames = (np.array(column, dtype=float) for column in zip(*marks))
    return float(np.polyfit(seconds - seconds[0], frames, 1)[0] / nominal - 1)


def drift_ms(first: float, second: float, minutes: float = STATED_MINUTES) -> float:
    """Milliseconds two rate errors pull apart over ``minutes``."""
    return (first - second) * minutes * 60_000


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("devices", type=int, nargs="*", help="one or two input device indices")
    parser.add_argument("--minutes", type=float, default=STATED_MINUTES, help="how long to count")
    parser.add_argument("--list", action="store_true", help="list the devices and stop")
    args = parser.parse_args()
    if args.list or not args.devices:
        logger.info(str(sd.query_devices()))
        return 0
    if len(args.devices) > 2:
        parser.error("at most two devices")

    clocks = [Clock(device) for device in args.devices]
    for clock in clocks:
        clock.stream.start()
    time.sleep(args.minutes * 60)
    for clock in clocks:
        clock.stream.stop()
        clock.stream.close()

    errors = []
    for clock in clocks:
        error = clock.rate_error()
        if error is None:
            logger.info(f"⚠️  Not measured: {clock.name} lost frames or delivered too few blocks")
            return 3
        errors.append(error)
        logger.info(f"{clock.name}: {error * 1e6:+.1f} ppm against the PC clock over {args.minutes:g} min")
    if len(errors) == 1:
        logger.info(f"one device: {drift_ms(errors[0], 0):+.1f} ms per {STATED_MINUTES} min against "
                    "the PC clock. Drift between two devices is not measured.")
    else:
        logger.info(f"drift between the two: {drift_ms(*errors):+.1f} ms per {STATED_MINUTES} min")
    return 0


if __name__ == "__main__":
    sys.exit(main())
