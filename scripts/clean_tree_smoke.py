r"""The clean-tree ratchet's start smoke: the webapp alone, its boot probes off.

``[clean_tree_ratchet]`` in ``.fleet.toml`` runs this on a free port with a
scratch runtime-data folder; it takes ``app.webapp.serve``'s flags::

    & .\.venv\Scripts\python.exe -m scripts.clean_tree_smoke --port <free port>

The app's start-up asks the hub and the whisper-server whether they answer, and
on a developer PC those are the live ones. The ratchet only watches the work
tree, so the smoke skips those probes and calls no running service.
"""

from __future__ import annotations

import sys

from app.webapp import serve
from src.runtime.probe_cache import ProbeCache


def main() -> int:
    ProbeCache.prime = lambda self: None  # type: ignore[method-assign]
    return serve.main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
