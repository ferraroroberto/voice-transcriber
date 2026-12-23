"""Record the ASR choice, then fetch whisper.cpp and the ggml model into `vendor/whisper.cpp/`.

The installer's dependency step (`[install.deps]` in `.fleet.toml`). It asks the
hub on this PC whether it serves speech recognition and writes the answer to the
ignored `config/asr_choice.json`, then runs the two fetch scripts in order. Each
fetch returns at once when its file is already in place, so a rerun costs
nothing and is how the hub is asked again.

Usage:
    python scripts/setup_assets.py
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

# Run as `python scripts/setup_assets.py`, sys.path[0] is scripts/, so the two
# fetch scripts import by their bare names and the repo root is added for `src`.
import download_model
import install_whisper_cpp

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import requests  # noqa: E402

from src.hub.hub_asr import record_asr_choice  # noqa: E402

log = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        with requests.Session() as session:
            record_asr_choice(PROJECT_ROOT / "config", session)
    except OSError as exc:
        log.error("Could not record the speech recognition choice: %s", exc)
        return 1
    return install_whisper_cpp.main() or download_model.main()


if __name__ == "__main__":
    sys.exit(main())
