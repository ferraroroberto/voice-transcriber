"""`src/diagnostics.port_owner`, fed each platform's listener scan.

What `psutil` can see differs: Windows refuses details of system processes,
macOS refuses the whole system-wide scan without root, and Linux lists another
user's socket with no pid. The image path and the listen address differ too.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional

import psutil
import pytest

from src.runtime import diagnostics

PORT = 8090


def _conn(ip: str, pid: Optional[int], status: str = psutil.CONN_LISTEN, port: int = PORT):
    return SimpleNamespace(laddr=SimpleNamespace(ip=ip, port=port), status=status, pid=pid)


class _FakeProcess:
    """Each attribute is a value to return, or an exception to raise."""

    def __init__(self, *, name: Any, exe: Any, cmdline: Any) -> None:
        self._answers = {"name": name, "exe": exe, "cmdline": cmdline}

    def _answer(self, key: str):
        value = self._answers[key]
        if isinstance(value, Exception):
            raise value
        return value

    def name(self):
        return self._answer("name")

    def exe(self):
        return self._answer("exe")

    def cmdline(self):
        return self._answer("cmdline")


def _install(monkeypatch, connections: Any, processes: Optional[dict] = None) -> List[int]:
    looked_up: List[int] = []

    def _net_connections(kind: str):
        if isinstance(connections, Exception):
            raise connections
        return connections

    def _process(pid: int):
        looked_up.append(pid)
        found = (processes or {})[pid]
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(diagnostics.psutil, "net_connections", _net_connections)
    monkeypatch.setattr(diagnostics.psutil, "Process", _process)
    return looked_up


def _binary(folder: Path, name: str, siblings: tuple = ()) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    for each in (name, *siblings):
        (folder / each).write_bytes(b"x")
    return str(folder / name)


def test_windows_listener_with_cuda_dlls(monkeypatch, tmp_path):
    exe = _binary(tmp_path / "whisper.cpp", "whisper-server.exe", ("cublas64_12.dll", "ggml-cuda.dll"))
    looked_up = _install(
        monkeypatch,
        [
            _conn("127.0.0.1", 999, status=psutil.CONN_ESTABLISHED),
            _conn("0.0.0.0", 998, port=PORT + 1),
            _conn("0.0.0.0", 4120),
        ],
        {4120: _FakeProcess(name="whisper-server.exe", exe=exe, cmdline=[exe, "--port", str(PORT)])},
    )

    owner = diagnostics.port_owner(PORT)

    assert looked_up == [4120]  # only the listener on this port
    assert (owner.pid, owner.name, owner.exe) == (4120, "whisper-server.exe", exe)
    assert diagnostics.infer_backend(owner, []) == diagnostics.BACKEND_CUDA_BUILD


def test_windows_refused_process_details_keep_the_name(monkeypatch):
    denied = psutil.AccessDenied(4)
    _install(monkeypatch, [_conn("0.0.0.0", 4)], {4: _FakeProcess(name="System", exe=denied, cmdline=denied)})

    owner = diagnostics.port_owner(PORT)

    assert (owner.pid, owner.name, owner.exe, owner.cmdline) == (4, "System", "", [])


@pytest.mark.parametrize("refusal", [psutil.AccessDenied(), PermissionError(1, "Operation not permitted")])
def test_macos_refused_system_wide_scan_names_no_owner(monkeypatch, refusal):
    looked_up = _install(monkeypatch, refusal)

    assert diagnostics.port_owner(PORT) is None
    assert looked_up == []


def test_macos_ipv6_listener_with_framework_python_image(monkeypatch, tmp_path):
    """A framework Python reports its `Python.app` binary, not the launch path."""
    app_dir = tmp_path / "Python.framework" / "Versions" / "3.12" / "Resources" / "Python.app" / "Contents" / "MacOS"
    exe = _binary(app_dir, "Python")
    _install(
        monkeypatch,
        [_conn("::1", 501)],
        {501: _FakeProcess(name="Python", exe=exe, cmdline=[".venv/bin/python", "-m", "faster_whisper_server"])},
    )

    owner = diagnostics.port_owner(PORT)

    assert (owner.pid, owner.exe, owner.exe_dir_files) == (501, exe, ["Python"])
    assert diagnostics.infer_backend(owner, []) == diagnostics.BACKEND_UNKNOWN


def test_macos_zombie_listener_keeps_the_pid_only(monkeypatch):
    _install(monkeypatch, [_conn("::", 502)], {502: psutil.ZombieProcess(502)})

    owner = diagnostics.port_owner(PORT)

    assert (owner.pid, owner.name, owner.exe) == (502, "", "")


def test_linux_other_users_socket_has_no_pid(monkeypatch):
    looked_up = _install(monkeypatch, [_conn("0.0.0.0", None)])

    assert diagnostics.port_owner(PORT) is None
    assert looked_up == []


def test_linux_unreadable_image_still_reads_the_no_gpu_flag(monkeypatch):
    process = _FakeProcess(
        name="whisper-server",
        exe=psutil.AccessDenied(77),
        cmdline=["/opt/whisper/whisper-server", "--no-gpu"],
    )
    _install(monkeypatch, [_conn("127.0.0.1", 77)], {77: process})

    owner = diagnostics.port_owner(PORT)

    assert owner.exe == ""
    assert diagnostics.infer_backend(owner, []) == diagnostics.BACKEND_CPU
