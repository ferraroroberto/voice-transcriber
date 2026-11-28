"""`src/whisper_server/manager`'s process probes, fed each platform's answers.

`_adopted_pid` decides whether the manager may stop a process: its image must
be the configured binary and it must listen on the configured port. `describe`
reads that process's memory. Path comparison rules, symlinks, listen addresses
and refusals differ per platform, so each is faked.
"""

from __future__ import annotations

import ntpath
import posixpath
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from typing import Any, Optional

import psutil
import pytest

from src.whisper_server import manager as manager_mod
from src.whisper_server.manager import ServerConfig, ServerStatus, WhisperServerManager

PID = 4120
PORT = 8090

WINDOWS_BINARY = PureWindowsPath("\\apps\\whisper\\whisper-server.exe")
DARWIN_LINK = PurePosixPath("/opt/homebrew/bin/whisper-server")
DARWIN_CELLAR = "/opt/homebrew/Cellar/whisper-cpp/1.7.0/bin/whisper-server"
LINUX_BINARY = PurePosixPath("/opt/whisper/whisper-server")


def _listener(ip: str, port: int = PORT, status: str = psutil.CONN_LISTEN):
    return SimpleNamespace(laddr=SimpleNamespace(ip=ip, port=port), status=status)


class _FakeProcess:
    """Each answer is a value to return, or an exception to raise."""

    def __init__(self, *, exe: Any = "", connections: Any = (), rss: Any = 0) -> None:
        self._exe, self._connections, self._rss = exe, connections, rss

    @staticmethod
    def _answer(value: Any):
        if isinstance(value, Exception):
            raise value
        return value

    def exe(self):
        return self._answer(self._exe)

    def net_connections(self, kind: str):
        return self._answer(self._connections)

    def memory_info(self):
        return SimpleNamespace(rss=self._answer(self._rss))


def _manager(tmp_path: Path, binary, pid: Optional[int] = PID) -> WhisperServerManager:
    pid_file = tmp_path / ".whisper_server.pid"
    if pid is not None:
        pid_file.write_text(str(pid), encoding="utf-8")
    return WhisperServerManager(
        ServerConfig(
            host="127.0.0.1",
            bind_host="127.0.0.1",
            port=PORT,
            binary_path=binary,
            model_path=tmp_path / "model.bin",
            args=[],
            pid_file=pid_file,
            log_ring_size=100,
            startup_timeout_seconds=1,
            poll_interval_seconds=0.1,
            request_timeout_seconds=0.1,
            project_root=tmp_path,
        )
    )


def _fake_paths(monkeypatch, flavour, links: Optional[dict] = None) -> None:
    """One platform's path comparison rules, whatever host the test runs on."""
    resolved = links or {}
    path = SimpleNamespace(
        normcase=flavour.normcase,
        realpath=lambda p: resolved.get(str(PurePosixPath(p)) if flavour is posixpath else str(p), str(p)),
    )
    monkeypatch.setattr(manager_mod, "os", SimpleNamespace(path=path))


def _install(monkeypatch, process: _FakeProcess) -> None:
    monkeypatch.setattr(manager_mod.psutil, "Process", lambda _pid: process)


def test_windows_image_path_matches_without_regard_to_case(monkeypatch, tmp_path):
    _fake_paths(monkeypatch, ntpath)
    _install(monkeypatch, _FakeProcess(exe=str(WINDOWS_BINARY).upper(), connections=[_listener("0.0.0.0")]))

    assert _manager(tmp_path, WINDOWS_BINARY)._adopted_pid() == PID


def test_macos_symlinked_binary_resolves_to_the_running_image(monkeypatch, tmp_path):
    """A listener on the IPv6 wildcard (`*:8090`) still counts."""
    _fake_paths(monkeypatch, posixpath, {str(DARWIN_LINK): DARWIN_CELLAR})
    _install(monkeypatch, _FakeProcess(exe=DARWIN_CELLAR, connections=[_listener("::")]))

    assert _manager(tmp_path, DARWIN_LINK)._adopted_pid() == PID


@pytest.mark.parametrize(
    "process",
    [
        _FakeProcess(exe=psutil.AccessDenied(PID)),
        _FakeProcess(exe=str(DARWIN_LINK), connections=psutil.AccessDenied(PID)),
        _FakeProcess(exe=psutil.ZombieProcess(PID)),
    ],
    ids=["image-refused", "socket-scan-refused", "zombie"],
)
def test_macos_probe_that_cannot_see_stays_hands_off(monkeypatch, tmp_path, process):
    _fake_paths(monkeypatch, posixpath)
    _install(monkeypatch, process)

    assert _manager(tmp_path, DARWIN_LINK)._adopted_pid() is None


@pytest.mark.parametrize(
    "connections",
    [
        [],
        [_listener("127.0.0.1", status=psutil.CONN_ESTABLISHED)],
        [_listener("127.0.0.1", port=PORT + 1)],
    ],
    ids=["no-sockets", "not-listening", "other-port"],
)
def test_linux_our_binary_not_listening_on_the_port_is_not_adopted(monkeypatch, tmp_path, connections):
    _fake_paths(monkeypatch, posixpath)
    _install(monkeypatch, _FakeProcess(exe=str(LINUX_BINARY), connections=connections))

    assert _manager(tmp_path, LINUX_BINARY)._adopted_pid() is None


def test_linux_reused_pid_running_another_image_is_not_adopted(monkeypatch, tmp_path):
    _fake_paths(monkeypatch, posixpath)
    _install(monkeypatch, _FakeProcess(exe="/usr/bin/nginx", connections=[_listener("0.0.0.0")]))

    assert _manager(tmp_path, LINUX_BINARY)._adopted_pid() is None


@pytest.mark.parametrize(
    "platform, answer, expected",
    [
        ("win32", 512 * 1024 * 1024, 512 * 1024 * 1024),
        ("darwin", psutil.AccessDenied(PID), None),
        ("darwin", psutil.ZombieProcess(PID), None),
        ("linux", psutil.NoSuchProcess(PID), None),
        ("linux", PermissionError(13, "Permission denied"), None),
    ],
)
def test_describe_reads_memory_or_says_nothing(monkeypatch, tmp_path, platform, answer, expected):
    _install(monkeypatch, _FakeProcess(rss=answer))
    manager = _manager(tmp_path, tmp_path / "whisper-server", pid=None)
    status = ServerStatus(running=True, ownership="external", pid=PID, port=PORT)

    assert manager.describe(status).process_rss_bytes == expected
