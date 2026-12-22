"""The gate's e2e timing record lands in the primary checkout and stays readable.

``tests/e2e/_progress_log.py`` is run for real: a child pytest loads it the way
the gate does, in a throwaway linked worktree, and the log must appear in that
worktree's primary checkout. No browser and no webapp are involved.
"""

from __future__ import annotations

# Standard library imports
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

# Third-party imports
import pytest

# Local imports
from src.no_window import NO_WINDOW
from tests.e2e import _progress_log as progress

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_TIMEOUT_S = 60


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd, check=True, capture_output=True, creationflags=NO_WINDOW, timeout=RUN_TIMEOUT_S,
    )


def _repo_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """A primary checkout carrying the plugin, and a linked worktree of it."""
    primary = tmp_path / "primary"
    for rel in ("tests/__init__.py", "tests/e2e/__init__.py", "src/__init__.py"):
        (primary / rel).parent.mkdir(parents=True, exist_ok=True)
        (primary / rel).write_text("", encoding="utf-8")
    shutil.copy(str(sys.modules["src.no_window"].__file__), primary / "src" / "no_window.py")
    shutil.copy(Path(progress.__file__), primary / "tests" / "e2e" / "_progress_log.py")
    (primary / ".fleet.toml").write_text(
        '[e2e]\nprogress_log = "webapp/verify-progress.log"\n', encoding="utf-8"
    )
    (primary / "tests" / "e2e" / "test_two.py").write_text(
        "def test_passes():\n    pass\n\ndef test_fails():\n    assert 1 == 2\n",
        encoding="utf-8",
    )
    _git(primary, "init", "-q")
    # The machine's commit hooks are not under test in this throwaway repo.
    _git(primary, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    _git(primary, "add", ".")
    _git(primary, "commit", "-q", "-m", "seed")
    worktree = tmp_path / "linked"
    _git(primary, "worktree", "add", "-q", str(worktree))
    return primary, worktree


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_a_worktree_run_is_recorded_in_the_primary_checkout(
    tmp_path: Path, workers: list[str]
) -> None:
    primary, worktree = _repo_with_worktree(tmp_path)
    scratch = tmp_path / "temp"
    scratch.mkdir()
    env = {**os.environ, progress.TIER_ENV: "full", "TEMP": str(scratch), "TMP": str(scratch),
           "TMPDIR": str(scratch), "PYTHONUTF8": "1"}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/e2e", "-q", "-p", "tests.e2e._progress_log", *workers],
        cwd=worktree, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW, timeout=RUN_TIMEOUT_S,
    )

    # The test run's own verdict is untouched by the recording.
    assert run.returncode == 1, run.stdout + run.stderr
    assert "e2e timings recorded in" in run.stdout
    assert not (worktree / "webapp").exists()
    text = (primary / "webapp" / "verify-progress.log").read_text(encoding="utf-8")
    assert text.startswith(f"{progress.HEADER} ")
    assert text.count(progress.HEADER) == 1, "one run, one record, however many workers"
    assert "] e2e routing: tier=full" in text
    assert "] START tests/e2e/test_two.py::test_passes" in text
    assert "] DONE  tests/e2e/test_two.py::test_passes (" in text
    assert "] FAILED (call) tests/e2e/test_two.py::test_fails" in text
    assert "    | " in text
    assert "] pytest session finished (exit status 1)" in text


def test_only_the_newest_runs_are_kept(tmp_path: Path) -> None:
    log = tmp_path / "verify-progress.log"
    for i in range(progress.KEEP_RUNS + 3):
        progress.publish(log, f"{progress.HEADER} run-{i}\nbody-{i}\n", tmp_path / "lock")

    text = log.read_text(encoding="utf-8")
    assert text.count(progress.HEADER) == progress.KEEP_RUNS
    assert "body-2\n" not in text
    assert "body-3\n" in text
    assert text.endswith(f"body-{progress.KEEP_RUNS + 2}\n")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["lock", "verify-progress.log"]


def test_a_missing_declaration_is_named_not_guessed(tmp_path: Path) -> None:
    (tmp_path / ".fleet.toml").write_text("[e2e]\n", encoding="utf-8")
    with pytest.raises(LookupError, match="progress_log"):
        progress.declared_log(tmp_path)


def test_this_repo_declares_an_ignored_log_and_the_gate_loads_the_plugin() -> None:
    table = tomllib.loads((REPO_ROOT / ".fleet.toml").read_text(encoding="utf-8"))
    # `*.log` is what keeps the record, and its staged copy, out of git status.
    assert table["e2e"]["progress_log"].endswith(".log")
    gate = (REPO_ROOT / "scripts" / "verify-before-ship.ps1").read_text(encoding="utf-8")
    assert "tests.e2e._progress_log" in gate
    assert progress.TIER_ENV in gate
