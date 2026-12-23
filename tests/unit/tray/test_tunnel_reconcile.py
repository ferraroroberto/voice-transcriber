"""The tray's tunnel follows the switch: up while on, down once off."""

from __future__ import annotations

from typing import List, Optional

import pytest

from app.tray import service_supervisor as svc_mod
from src.web import tunnel_switch


class _FakeProc:
    pid = 4242

    def __init__(self) -> None:
        self.returncode: Optional[int] = None

    def poll(self) -> Optional[int]:
        return self.returncode


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch, tmp_path) -> svc_mod.ServiceSupervisor:
    spawned: List[_FakeProc] = []

    def spawn(*_args, **_kwargs) -> _FakeProc:
        proc = _FakeProc()
        spawned.append(proc)
        return proc

    def stop(proc: _FakeProc, name: str) -> None:  # noqa: ARG001
        proc.returncode = 0

    monkeypatch.setattr(svc_mod, "spawn_cloudflared", spawn)
    monkeypatch.setattr(svc_mod, "stop_popen", stop)
    monkeypatch.setattr(svc_mod, "current_auth_token", lambda: "a-token")
    monkeypatch.setattr(svc_mod, "persist_tunnel_url", lambda *_a: None)
    monkeypatch.setattr(svc_mod, "remove_tunnel_url_file", lambda *_a: None)
    fake = object.__new__(svc_mod.ServiceSupervisor)
    fake._notify = lambda *_a: None
    fake._tunnel_config_path = tmp_path / "cloudflared.yml"
    fake._tunnel_url_file = tmp_path / "last_tunnel_url.txt"
    fake._project_root = tmp_path
    fake._cloudflared_proc = None
    fake.tunnel_hostname = "voice.example.com"
    fake._tunnel_lock = svc_mod.threading.Lock()
    fake._tunnel_next_try = 0.0
    fake.spawned = spawned  # type: ignore[attr-defined]
    return fake


def _switch(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    monkeypatch.setattr(tunnel_switch, "tunnel_wanted", lambda: on)


def test_boot_with_switch_off_starts_nothing(services, monkeypatch) -> None:
    _switch(monkeypatch, False)
    services.reconcile_tunnel()
    assert services.spawned == [] and not services.tunnel_running()


def test_switch_on_then_off_starts_then_stops(services, monkeypatch) -> None:
    _switch(monkeypatch, True)
    services.reconcile_tunnel()
    services.reconcile_tunnel()
    assert services.tunnel_running() and len(services.spawned) == 1
    _switch(monkeypatch, False)
    services.reconcile_tunnel()
    assert not services.tunnel_running() and services.spawned[0].returncode == 0


def test_a_crashed_tunnel_restarts_while_on(services, monkeypatch) -> None:
    _switch(monkeypatch, True)
    services.reconcile_tunnel()
    services.spawned[0].returncode = 1
    services.reconcile_tunnel()
    assert len(services.spawned) == 2 and services.tunnel_running()


def test_a_refused_start_waits_before_retrying(services, monkeypatch) -> None:
    monkeypatch.setattr(svc_mod, "current_auth_token", lambda: "")
    _switch(monkeypatch, True)
    services.reconcile_tunnel()
    services.reconcile_tunnel()
    assert services.spawned == [] and services._tunnel_next_try > 0


def test_off_with_no_child_clears_a_stale_url_file(services, monkeypatch) -> None:
    """A URL file a killed tray left behind goes at the first off reconcile."""
    removed: List[object] = []
    monkeypatch.setattr(svc_mod, "remove_tunnel_url_file", removed.append)
    _switch(monkeypatch, False)
    services.reconcile_tunnel()
    assert removed == [services._tunnel_url_file] and services.spawned == []


def test_stopping_the_child_clears_the_url_file(services, monkeypatch) -> None:
    removed: List[object] = []
    monkeypatch.setattr(svc_mod, "remove_tunnel_url_file", removed.append)
    _switch(monkeypatch, True)
    services.reconcile_tunnel()
    assert removed == []
    _switch(monkeypatch, False)
    services.reconcile_tunnel()
    assert removed == [services._tunnel_url_file]
