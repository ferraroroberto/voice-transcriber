"""The ASR choice setup recorded for this PC, in the ignored ``config/asr_choice.json``.

``hub`` means a hub on this PC serves the transcribe role's speech recognition,
so the app starts no whisper.cpp of its own. ``own`` means no hub does.
``unknown`` means a hub could not be asked: it is never read as ``own``, though
the app then behaves as it does without a hub, so dictation still works.
:mod:`src.hub.hub_asr` asks and writes; this module only reads.

Stdlib-only at import: the installer's checklist runs this file directly
(``.fleet.toml [[install.check]]``), exit 0 for ``hub``, 1 for ``own`` or never
asked, 2 for ``unknown``.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

CHOICE_HUB = "hub"
CHOICE_OWN = "own"
CHOICE_UNKNOWN = "unknown"
_EXIT_CODES = {CHOICE_HUB: 0, CHOICE_OWN: 1, CHOICE_UNKNOWN: 2}

FILE_NAME = "asr_choice.json"
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / FILE_NAME


@dataclass(frozen=True)
class AsrChoice:
    choice: str  # CHOICE_* constant
    reason: str = ""
    hub_url: str = ""  # set when `choice` is hub
    asr_port: Optional[int] = None  # where that hub's ASR backend listens

    @property
    def hub_asr_url(self) -> str:
        """The hub whose ASR was chosen; empty for every other choice."""
        return self.hub_url if self.choice == CHOICE_HUB else ""


def load_asr_choice(path: Path = DEFAULT_PATH) -> Optional[AsrChoice]:
    """The recorded choice, ``None`` when setup never asked, ``unknown`` when
    the record cannot be read."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return _unreadable(path, type(exc).__name__)
    if not isinstance(raw, dict) or raw.get("choice") not in _EXIT_CODES:
        return _unreadable(path, "no known choice in it")
    hub_url = str(raw.get("hub_url") or "").rstrip("/")
    if raw["choice"] == CHOICE_HUB and not hub_url:
        return _unreadable(path, "it names no hub")
    port = raw.get("asr_port")
    return AsrChoice(
        choice=raw["choice"],
        reason=str(raw.get("reason") or ""),
        hub_url=hub_url,
        asr_port=port if isinstance(port, int) else None,
    )


def _unreadable(path: Path, why: str) -> AsrChoice:
    return AsrChoice(CHOICE_UNKNOWN, reason=f"{path.name} could not be read: {why}")


def main() -> int:
    recorded = load_asr_choice()
    if recorded is None:
        sys.stdout.write("setup has not asked a hub\n")
        return _EXIT_CODES[CHOICE_OWN]
    sys.stdout.write(recorded.reason + "\n")
    return _EXIT_CODES[recorded.choice]


if __name__ == "__main__":
    sys.exit(main())
