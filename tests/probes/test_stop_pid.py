"""`src/process_supervisor.stop_pid`, fed what each platform's `psutil` answers.

The adopted-pid stop ladder signals a process this manager never spawned. How
the platform reports an exited, hung or foreign process differs, so each shape
is faked here.
"""

from __future__ import annotations

from typing import Optional

import psutil
import pytest

from src.runtime.process_supervisor import stop_pid

PID = 4120


class _FakeProcess:
    def __init__(self, *, on_terminate: Optional[Exception] = None, hangs: bool = False) -> None:
        self.calls: list = []
        self._on_terminate = on_terminate
        self._hangs = hangs

    def terminate(self) -> None:
        self.calls.append("terminate")
        if self._on_terminate is not None:
            raise self._on_terminate

    def kill(self) -> None:
        self.calls.append("kill")

    def wait(self, timeout: float) -> int:
        self.calls.append(("wait", timeout))
        if self._hangs and "kill" not in self.calls:
            raise psutil.TimeoutExpired(timeout, PID)
        return 0


def _install(monkeypatch, process: _FakeProcess) -> None:
    monkeypatch.setattr(psutil, "Process", lambda _pid: process)


def _stop() -> None:
    stop_pid(PID, name="whisper-server", terminate_timeout=8, kill_timeout=5)


def test_windows_hard_terminate_needs_no_kill(monkeypatch):
    """`terminate` is already a hard kill on Windows, so the wait returns."""
    process = _FakeProcess()
    _install(monkeypatch, process)
    _stop()
    assert process.calls == ["terminate", ("wait", 8)]


def test_windows_protected_process_is_not_reported_as_stopped(monkeypatch):
    """Access is denied rather than the process being gone: the caller must see it."""
    _install(monkeypatch, _FakeProcess(on_terminate=psutil.AccessDenied(PID)))
    with pytest.raises(psutil.AccessDenied):
        _stop()


def test_macos_ignored_sigterm_is_killed_after_the_grace_period(monkeypatch):
    process = _FakeProcess(hangs=True)
    _install(monkeypatch, process)
    _stop()
    assert process.calls == ["terminate", ("wait", 8), "kill", ("wait", 5)]


def test_macos_unreaped_zombie_counts_as_already_gone(monkeypatch):
    """POSIX keeps an exited, unreaped child visible as a zombie."""
    process = _FakeProcess(on_terminate=psutil.ZombieProcess(PID))
    _install(monkeypatch, process)
    _stop()
    assert process.calls == ["terminate"]


def test_linux_vanished_pid_is_a_noop(monkeypatch):
    looked_up: list = []

    def _gone(pid: int):
        looked_up.append(pid)
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", _gone)
    _stop()
    assert looked_up == [PID]
