"""The gate reruns the request budget on WebKit unless the e2e leg proved it ran it.

`verify-before-ship.ps1` reads the leg's JUnit report to decide. The function
(between the `webkit-budget-covered` markers) is run for real over invented
reports: only a WebKit case that ran and passed counts, so a narrowed leg, a
skipped or failed test, or no report at all still runs the WebKit stage.
"""

from __future__ import annotations

# Standard library imports
import os
import re
import subprocess
import sys
from pathlib import Path

# Third-party imports
import pytest

# Local imports
from scripts.tools.webkit_budget_check import discover_targets
from src.no_window import NO_WINDOW

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = REPO_ROOT / "scripts" / "verify-before-ship.ps1"
POWERSHELL = Path(os.environ.get("SystemRoot", "")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
RUN_TIMEOUT_S = 120

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the gate is a Windows PowerShell script")


def _block() -> str:
    text = GATE.read_text(encoding="utf-8").replace("\r\n", "\n")
    match = re.search(r"# webkit-budget-covered:begin\n(.*?)# webkit-budget-covered:end", text, re.DOTALL)
    assert match, "the gate lost its webkit-budget-covered block"
    return match.group(1)


def _case(engine: str, body: str = "", module: str = "tests.e2e.webapp.test_request_budget") -> str:
    return f'<testcase classname="{module}" name="test_budget[{engine}]">{body}</testcase>'


def _covered(report: Path) -> bool:
    script = f'$ErrorActionPreference = "Stop"\n{_block()}\nTest-LegRanWebkitBudget "{report}"\n'
    run = subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=RUN_TIMEOUT_S,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() in ("True", "False"), run.stdout
    return run.stdout.strip() == "True"


@windows_only
@pytest.mark.parametrize(
    ("cases", "covered"),
    [
        (_case("chromium") + _case("webkit"), True),
        (_case("chromium"), False),
        (_case("webkit", "<skipped message='no config'/>"), False),
        (_case("webkit", "<failure message='over budget'/>"), False),
        (_case("webkit", "<error message='budget unknown'/>"), False),
        (_case("webkit", module="tests.e2e.webapp.test_smoke"), False),
    ],
    ids=["ran-and-passed", "chromium-only", "skipped", "failed", "errored", "other-module"],
)
def test_only_a_passing_webkit_case_counts(tmp_path: Path, cases: str, covered: bool) -> None:
    report = tmp_path / "leg.xml"
    report.write_text(
        f'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite>{cases}</testsuite></testsuites>',
        encoding="utf-8",
    )
    assert _covered(report) is covered


@windows_only
@pytest.mark.parametrize("content", [None, "", "not xml <"], ids=["missing", "empty", "malformed"])
def test_an_unreadable_report_is_not_coverage(tmp_path: Path, content: str | None) -> None:
    report = tmp_path / "leg.xml"
    if content is not None:
        report.write_text(content, encoding="utf-8")
    assert _covered(report) is False


def test_the_block_names_every_budget_test_module() -> None:
    """A second budget module must be added to the check, or the gate would not look for it."""
    assert discover_targets(REPO_ROOT) == ["tests/e2e/webapp/test_request_budget.py"]
    assert "tests.e2e.webapp.test_request_budget" in _block()


def test_the_leg_writes_the_report_the_check_reads() -> None:
    gate = GATE.read_text(encoding="utf-8")
    assert '"--junitxml=$legReport"' in gate
    assert "elseif (Test-LegRanWebkitBudget $legReport)" in gate
    _block().encode("ascii")  # Windows PowerShell 5.1 reads a BOM-less file as ANSI
