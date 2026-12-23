"""The loopback connect probes, fed each platform's `connect_ex` result.

`src/process_supervisor.is_port_in_use` and the headless launcher's
`scripts/run_named_tunnel._have_listener` both read one errno: 0 means a
listener accepted. The refused and timed-out codes differ per platform, so a
probe comparing against one platform's code would misread the others.
"""

from __future__ import annotations

import importlib
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.runtime import process_supervisor

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"

ACCEPTED = 0
# (refused, timed out): WSAECONNREFUSED / WSAEWOULDBLOCK, then the POSIX errnos.
CONNECT_ERRNOS = {
    "win32": (10061, 10035),
    "darwin": (61, 35),
    "linux": (111, 11),
}


class _FakeSocket:
    def __init__(self, result: int, seen: list) -> None:
        self._result = result
        self._seen = seen

    def __enter__(self) -> "_FakeSocket":
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def settimeout(self, seconds: float) -> None:
        self._seen.append(("timeout", seconds))

    def connect_ex(self, address) -> int:
        self._seen.append(("connect", address))
        return self._result


def _fake_socket_module(result: int, seen: list) -> SimpleNamespace:
    return SimpleNamespace(
        AF_INET=socket.AF_INET,
        SOCK_STREAM=socket.SOCK_STREAM,
        socket=lambda *_args: _FakeSocket(result, seen),
    )


@pytest.fixture
def tunnel(monkeypatch):
    """The launcher module; it imports its siblings as top-level names."""
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    return importlib.import_module("scripts.run_named_tunnel")


def _probe_supervisor(monkeypatch, _tunnel, result: int, seen: list) -> bool:
    monkeypatch.setattr(process_supervisor, "socket", _fake_socket_module(result, seen))
    return process_supervisor.is_port_in_use("127.0.0.1", 8090)


def _probe_tunnel(monkeypatch, tunnel, result: int, seen: list) -> bool:
    monkeypatch.setattr(tunnel, "socket", _fake_socket_module(result, seen))
    return tunnel._have_listener(8090)


PROBES = pytest.mark.parametrize("probe", [_probe_supervisor, _probe_tunnel], ids=["supervisor", "tunnel"])


@PROBES
def test_an_accepted_connect_means_a_listener(monkeypatch, tunnel, probe):
    seen: list = []
    assert probe(monkeypatch, tunnel, ACCEPTED, seen) is True
    assert ("connect", ("127.0.0.1", 8090)) in seen


@PROBES
@pytest.mark.parametrize("platform", list(CONNECT_ERRNOS))
@pytest.mark.parametrize("outcome", [0, 1], ids=["refused", "timed-out"])
def test_every_platforms_failure_errno_means_no_listener(monkeypatch, tunnel, probe, platform, outcome):
    seen: list = []
    assert probe(monkeypatch, tunnel, CONNECT_ERRNOS[platform][outcome], seen) is False
    # Bounded: an unanswered connect must not hang the status poll.
    assert ("timeout", 0.2) in seen


def test_a_wildcard_bind_host_is_probed_on_loopback(monkeypatch):
    """`0.0.0.0` is not a connect target everywhere, so it is never dialled."""
    seen: list = []
    monkeypatch.setattr(process_supervisor, "socket", _fake_socket_module(ACCEPTED, seen))
    assert process_supervisor.is_port_in_use("0.0.0.0", 8090) is True
    assert ("connect", ("127.0.0.1", 8090)) in seen
