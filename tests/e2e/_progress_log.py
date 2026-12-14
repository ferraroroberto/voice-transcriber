"""Keep each gate e2e run's per-test timings in one log in the primary checkout.

``scripts/verify-before-ship.ps1`` loads this with ``-p tests.e2e._progress_log``;
a bare ``pytest`` run never does. The run is collected in memory and appended
when the session ends, to the path ``.fleet.toml`` declares as ``[e2e]
progress_log`` -- resolved against the **primary** checkout, because a linked
worktree is deleted when its branch ships and would take its timings with it.
The line format is the one fleet-config's ``/e2e-audit`` parses.

A run killed before the session ends is not recorded. The log keeps the last
:data:`KEEP_RUNS` runs; gates in sibling worktrees can finish at once, so the
read-append-trim happens under an OS file lock the kernel drops if the holder
dies. A failure to record is reported and never changes the run's result.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import pytest

from src.no_window import NO_WINDOW

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
TIER_ENV = "VT_E2E_ROUTE_TIER"
HEADER = "verify-before-ship run started"
KEEP_RUNS = 20
# A failing test's traceback tail: enough for the crash line and the test frame.
EXCERPT_MAX_LINES = 40
EXCERPT_MAX_LINE_CHARS = 240
GIT_TIMEOUT_S = 30
# Outside the checkout, so a lock file never shows up as untracked there.
LOCK_FILE = Path(tempfile.gettempdir()) / "voice-transcriber-e2e-progress.lock"


def declared_log(repo_root: Path) -> Path:
    """The declared log inside the primary checkout of ``repo_root``.

    Raises ``LookupError`` naming what is missing.
    """
    table = tomllib.loads((repo_root / ".fleet.toml").read_text(encoding="utf-8"))
    rel = table.get("e2e", {}).get("progress_log")
    if not rel:
        raise LookupError(".fleet.toml declares no [e2e] progress_log")
    proc = subprocess.run(  # noqa: S603 -- fixed arguments, no shell
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],  # noqa: S607
        cwd=repo_root, capture_output=True, text=True, encoding="utf-8",
        errors="replace", creationflags=NO_WINDOW, timeout=GIT_TIMEOUT_S, check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise LookupError(f"git could not name the primary checkout: {proc.stderr.strip()}")
    return Path(proc.stdout.strip()).parent / str(rel)


@contextmanager
def _locked(lock_file: Path) -> Iterator[None]:
    """Hold an exclusive lock on ``lock_file``; Windows gives up after about 10 s."""
    with lock_file.open("a+b") as handle:
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            yield


def publish(log: Path, run: str, lock_file: Path = LOCK_FILE) -> None:
    """Append ``run`` to ``log``, keeping only the newest :data:`KEEP_RUNS` runs."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with _locked(lock_file):
        old = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        runs = [r for r in re.split(rf"(?m)^(?={HEADER} )", old + run) if r.strip()]
        # Replace in one step, so a kill mid-write cannot truncate the history.
        # The name keeps the .log suffix the repo ignores.
        staged = log.with_name(f"{log.stem}.{os.getpid()}.tmp.log")
        staged.write_text("".join(runs[-KEEP_RUNS:]), encoding="utf-8")
        os.replace(staged, log)


class Recorder:
    """One session's lines, in the order pytest reported them."""

    def __init__(self, tier: str) -> None:
        self._t0 = time.monotonic()
        self._totals: dict[str, float] = {}
        self.nodes = 0
        self.lines = [f"{HEADER} {time.strftime('%Y-%m-%d %H:%M:%S')}"]
        if tier:
            self.add(f"e2e routing: tier={tier}")

    def add(self, body: str) -> None:
        elapsed = time.monotonic() - self._t0
        self.lines.append(f"[{time.strftime('%H:%M:%S')} +{elapsed:7.1f}s] {body}")

    def report(self, report: pytest.TestReport) -> None:
        """Fold one setup/call/teardown report in; teardown closes the node."""
        total = self._totals.get(report.nodeid, 0.0) + report.duration
        self._totals[report.nodeid] = total
        if report.when in ("setup", "call") and report.outcome != "passed":
            self.add(f"{report.outcome.upper()} ({report.when}) {report.nodeid}")
            if report.failed:
                tail = [ln.rstrip() for ln in report.longreprtext.splitlines() if ln.strip()]
                self.lines.extend(
                    f"    | {ln[:EXCERPT_MAX_LINE_CHARS]}" for ln in tail[-EXCERPT_MAX_LINES:]
                )
        if report.when == "teardown":
            self._totals.pop(report.nodeid, None)
            self.nodes += 1
            self.add(f"DONE  {report.nodeid} ({total:.1f}s)")

    def finish(self, exitstatus: int) -> str:
        self.add(f"pytest session finished (exit status {exitstatus})")
        return "\n".join(self.lines) + "\n"


_recorder: Optional[Recorder] = None


def pytest_sessionstart(session: pytest.Session) -> None:
    global _recorder
    _recorder = Recorder(os.environ.get(TIER_ENV, "").strip())


def pytest_runtest_logstart(nodeid: str, location: tuple) -> None:
    if _recorder:
        _recorder.add(f"START {nodeid}")


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if _recorder:
        _recorder.report(report)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # A run that executed nothing (collection error) would only displace a real one.
    # Under xdist the controller sees every report; a worker would record its share again.
    if not _recorder or not _recorder.nodes or hasattr(session.config, "workerinput"):
        return
    run = _recorder.finish(int(exitstatus))
    try:
        log = declared_log(REPO_ROOT)
        publish(log, run)
        message = f"e2e timings recorded in {log}"
    except (LookupError, OSError, subprocess.TimeoutExpired, tomllib.TOMLDecodeError) as exc:
        message = f"⚠️ e2e timings NOT recorded: {exc}"
        logger.warning(message)
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter:
        reporter.write_line("")
        reporter.write_line(message)
