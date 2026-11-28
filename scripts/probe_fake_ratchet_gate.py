r"""Gate stage for the probe fake ratchet: run the vendored script, label its exit code.

    & .\.venv\Scripts\python.exe -m scripts.probe_fake_ratchet_gate

Exit 3 from `scripts/probe_fake_ratchet.py` means git could not list the tree or find
the merge base, or a file could not be read or parsed, so nothing was checked; it fails
here as NOT CONFIRMED. The script's `MAC_NIGHTLY: unverified` line is echoed with the
rest of its output. The shared runner is `static_ratchet_gate.run`;
`verify-before-ship.ps1` calls this wrapper, never the script.
"""

from __future__ import annotations

import sys
from pathlib import Path

from scripts import static_ratchet_gate

SCRIPT = static_ratchet_gate.REPO_ROOT / "scripts" / "probe_fake_ratchet.py"

EXIT_PASS, EXIT_RISE, EXIT_CONFIG, EXIT_NOT_CONFIRMED = 0, 1, 2, 3

# A few `git` calls and an `ast` pass over the test modules; this only bounds a hung
# `git` child.
RUN_TIMEOUT_S = 180

_FAIL_LABELS = {
    EXIT_RISE: "a probe lacks a platform fake or changed without one, or the baseline is missing",
    EXIT_CONFIG: "bad [probe_fake_ratchet] table, baseline or arguments",
    EXIT_NOT_CONFIRMED: "NOT CONFIRMED -- git or a file could not be read, so nothing was checked",
}


def classify_exit(code: int) -> tuple[bool, str]:
    """`(ok, label)` for one script exit code. Only 0 passes."""
    if code == EXIT_PASS:
        return True, "every probe has its platform fakes beyond the baseline"
    return False, _FAIL_LABELS.get(code, f"unexpected exit {code}")


def run(script: Path = SCRIPT) -> int:
    """Run `script`, echo its output, then the verdict. Returns the gate's exit code."""
    return static_ratchet_gate.run(
        script, name="probe fake ratchet", timeout_s=RUN_TIMEOUT_S, classify=classify_exit
    )


if __name__ == "__main__":
    sys.exit(run())
