"""The ASR choice setup takes from a hub, and what the app does with it.

Only the hub's HTTP session and the port probe are faked: the choice is written
to a real config folder, then read back by the app config loader, the whisper
server manager and the installer's checklist probe.
"""

from __future__ import annotations

import json
import logging
import shutil
import socket
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional
from unittest.mock import MagicMock

import pytest
import requests

from src import installer
from src.hub.asr_choice import (
    CHOICE_HUB,
    CHOICE_OWN,
    CHOICE_UNKNOWN,
    FILE_NAME,
    AsrChoice,
    load_asr_choice,
)
from src.hub.hub_asr import record_asr_choice
from src.hub.transcription_client import transcribe_hub
from src.no_window import NO_WINDOW
from src.settings.app_config import load_app_config
from src.whisper_server import HUB_ASR_ELSEWHERE, HUB_ASR_WAITING, WhisperServerManager
from src.whisper_server import manager as manager_module

REPO_ROOT = Path(__file__).resolve().parents[3]
FULL = "http://127.0.0.1:8000"
LITE = "http://127.0.0.1:8020"


def _roles(model_id: str = "whisper", fallback: Optional[List[str]] = None) -> dict:
    return {"roles": {"audio.transcribe": {"model_id": model_id, "fallback": fallback or []}}}


def _health(*backends: tuple, status: str = "ok") -> dict:
    return {
        "status": status,
        "backends": [{"id": i, "backend": kind, "port": port} for i, kind, port in backends],
    }


class _Hub:
    """What answers on this fake PC: full URL -> ``(status code, body)``."""

    def __init__(self, base: str = LITE, roles: object = None, health: object = None, code: int = 200) -> None:
        self.base = base
        self.answers: Dict[str, object] = {
            base + "/v1/models": (200, {"data": []}),
            base + "/admin/api/roles": (200, _roles()) if roles is None else roles,
            base + "/v1/audio/health": (
                (code, _health(("whisper", "whisper", 8090))) if health is None else health
            ),
        }
        self.asked: List[str] = []
        self.client_ids: List[object] = []

    def get(self, url: str, timeout: float, headers: Optional[Dict[str, str]] = None) -> MagicMock:
        self.asked.append(url)
        self.client_ids.append((headers or {}).get("X-Client-Id"))
        answer = self.answers.get(url, (404, {}))
        if isinstance(answer, Exception):
            raise answer
        code, body = answer
        response = MagicMock(status_code=code)
        if isinstance(body, Exception):
            response.json.side_effect = body
        else:
            response.json.return_value = body
        return response

    def port_held(self, host: str, port: int) -> bool:
        return self.base.endswith(f":{port}")


class _NoHub(_Hub):
    def port_held(self, host: str, port: int) -> bool:
        return False


def _record(config_dir: Path, hub: _Hub, llm_hub_url: Optional[str] = None) -> AsrChoice:
    if llm_hub_url is not None:
        (config_dir / "webapp_config.json").write_text(
            json.dumps({"llm_hub_url": llm_hub_url}), encoding="utf-8"
        )
    written = record_asr_choice(config_dir, hub, hub.port_held)
    assert load_asr_choice(config_dir / FILE_NAME) == written
    return written


# ------------------------------------------------------------ the three answers


@pytest.mark.parametrize(
    "hub",
    [
        _Hub(),
        # A backend still loading its model: the hub answers 503 "degraded".
        _Hub(health=(503, _health(("whisper", "whisper", 8090), status="degraded"))),
        # Only the role's fallback is served on this PC.
        _Hub(roles=(200, _roles("parakeet", ["whisper"]))),
    ],
    ids=["ready", "loading", "fallback-only"],
)
def test_a_local_asr_backend_records_the_hub(tmp_path, hub):
    choice = _record(tmp_path, hub)

    assert (choice.choice, choice.hub_url, choice.asr_port) == (CHOICE_HUB, LITE, 8090)


def test_every_question_to_the_hub_names_its_feature(tmp_path):
    hub = _Hub()
    _record(tmp_path, hub)

    assert hub.client_ids
    assert set(hub.client_ids) == {"voice-transcriber/hub-probe"}


@pytest.mark.parametrize(
    "hub",
    [
        _Hub(roles=(200, {"roles": {}})),
        _Hub(health=(503, _health(status="none"))),
        # The role's models run on another PC; the hub here serves other audio.
        _Hub(roles=(200, _roles("parakeet", ["whisper"])),
             health=(200, _health(("whisper_translate", "whisper", 8091), ("piper", "tts", 8096)))),
    ],
    ids=["no-role", "no-audio", "role-served-elsewhere"],
)
def test_a_hub_with_no_local_asr_for_the_role_records_own(tmp_path, hub):
    assert _record(tmp_path, hub).choice == CHOICE_OWN


def test_no_hub_configured_or_running_records_own(tmp_path):
    hub = _NoHub()

    assert _record(tmp_path, hub).choice == CHOICE_OWN
    assert hub.asked == []


def test_a_configured_hub_on_another_pc_records_own(tmp_path):
    hub = _Hub()

    assert _record(tmp_path, hub, "http://hub.example:8000").choice == CHOICE_OWN
    assert hub.asked == []


@pytest.mark.parametrize(
    "hub",
    [
        _Hub(roles=requests.ConnectionError("refused")),
        _Hub(roles=(404, {})),
        _Hub(roles=(401, {})),
        _Hub(roles=(200, ValueError("not JSON"))),
        _Hub(roles=(200, {"other": 1})),
        _Hub(health=requests.Timeout("slow")),
        _Hub(health=(200, {"status": "ok"})),
        _Hub(health=(503, _health(status="refused"))),
    ],
    ids=["down", "no-route", "unauthorised", "not-json", "no-roles", "health-slow",
         "no-backends", "refused-target"],
)
def test_a_hub_that_cannot_be_asked_or_does_not_say_records_unknown(tmp_path, caplog, hub):
    with caplog.at_level(logging.WARNING):
        choice = _record(tmp_path, hub, LITE)

    assert choice.choice == CHOICE_UNKNOWN
    assert choice.hub_asr_url == ""
    assert "unknown" in caplog.text


@pytest.mark.parametrize(
    "answer", [requests.Timeout("slow"), (503, {})], ids=["silent", "server-error"]
)
def test_an_unnamed_listener_that_does_not_answer_is_unknown(tmp_path, answer):
    hub = _Hub()
    hub.answers[LITE + "/v1/models"] = answer

    assert _record(tmp_path, hub).choice == CHOICE_UNKNOWN


def test_a_listener_that_is_not_a_hub_is_passed_over(tmp_path):
    hub = _Hub()
    hub.answers[FULL + "/v1/models"] = (404, {})
    hub.port_held = lambda host, port: True  # type: ignore[method-assign]

    assert _record(tmp_path, hub).hub_url == LITE


def test_a_configured_value_that_names_no_host_is_unknown(tmp_path):
    assert _record(tmp_path, _Hub(), "127.0.0.1:8020").choice == CHOICE_UNKNOWN


def test_a_config_that_cannot_be_read_is_unknown(tmp_path):
    (tmp_path / "webapp_config.json").write_text("{not json", encoding="utf-8")

    assert _record(tmp_path, _Hub()).choice == CHOICE_UNKNOWN


def test_an_unreadable_record_is_unknown_not_own(tmp_path):
    (tmp_path / FILE_NAME).write_text("{not json", encoding="utf-8")

    assert load_asr_choice(tmp_path / FILE_NAME).choice == CHOICE_UNKNOWN
    assert load_asr_choice(tmp_path / "absent.json") is None


# ------------------------------------------------------------ what the app does


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _manager(tmp_path: Path, choice: Optional[AsrChoice]) -> WhisperServerManager:
    """The shipped server config on an empty port, with no binary to spawn."""
    config = replace(
        manager_module.load_config(REPO_ROOT / "config" / "whisper_server.yaml"),
        port=_free_port(),
        binary_path=tmp_path / "whisper-server",
        pid_file=tmp_path / ".whisper_server.pid",
        project_root=tmp_path,
        asr_choice=choice,
    )
    return WhisperServerManager(config)


@pytest.mark.parametrize("same_port", [True, False], ids=["same-port", "other-port"])
def test_the_hub_choice_spawns_nothing_on_an_empty_port(tmp_path, mocker, same_port):
    spawn = mocker.patch.object(manager_module, "spawn_managed")
    manager = _manager(tmp_path, None)
    port = manager.config.port if same_port else manager.config.port + 1
    manager.config = replace(
        manager.config, asr_choice=AsrChoice(CHOICE_HUB, hub_url=LITE, asr_port=port)
    )

    status = manager.start()

    spawn.assert_not_called()
    assert status.running is False
    assert status.hub_asr == (HUB_ASR_WAITING if same_port else HUB_ASR_ELSEWHERE)
    assert ("waiting for the hub's ASR" in status.detail) is same_port


@pytest.mark.parametrize(
    "choice",
    [None, AsrChoice(CHOICE_OWN), AsrChoice(CHOICE_UNKNOWN, reason="hub down")],
    ids=["never-asked", "own", "unknown"],
)
def test_every_other_choice_starts_whisper_cpp(tmp_path, choice):
    # Reaching the missing-binary check is the attempt to start our own server.
    with pytest.raises(RuntimeError, match="binary not found"):
        _manager(tmp_path, choice).start()


def test_the_hub_choice_sends_transcription_to_that_hub(tmp_path):
    shutil.copy(REPO_ROOT / "config" / "config.json", tmp_path / "config.json")
    shipped = transcribe_hub(load_app_config(tmp_path / "config.json")).url

    _record(tmp_path, _Hub())
    assert transcribe_hub(load_app_config(tmp_path / "config.json")).url == LITE

    _record(tmp_path, _Hub(roles=requests.ConnectionError("refused")), LITE)
    assert transcribe_hub(load_app_config(tmp_path / "config.json")).url == shipped


@pytest.mark.parametrize(
    "choice, expected",
    [(CHOICE_HUB, "available"), (CHOICE_OWN, "off"),
     (CHOICE_UNKNOWN, "unknown"), (None, "off")],
)
def test_the_declared_checklist_item_reports_the_recorded_choice(tmp_path, choice, expected):
    """The declared command runs as a file, with no package imports, in a throwaway clone."""
    (tmp_path / "src" / "hub").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    shutil.copy(REPO_ROOT / "src" / "hub" / "asr_choice.py", tmp_path / "src" / "hub" / "asr_choice.py")
    if choice is not None:
        (tmp_path / "config" / FILE_NAME).write_text(
            json.dumps({"choice": choice, "hub_url": LITE, "reason": "r"}), encoding="utf-8"
        )
    venv_exe = installer.venv_python(tmp_path)
    venv_exe.parent.mkdir(parents=True)
    venv_exe.write_text("", encoding="utf-8")
    declared = [c for c in installer.load_plan(REPO_ROOT).checks if c.name == "Hub speech recognition"]

    def run_here(command, **kwargs):
        return subprocess.run(
            [sys.executable, *command[1:]], cwd=kwargs["cwd"], capture_output=True,
            timeout=kwargs["timeout"], check=False, creationflags=NO_WINDOW,
        )

    report = installer.Report(what_if=False)
    installer.build_checklist(tmp_path, installer.Plan(checks=declared), report, run_here, {})

    assert [state for state, item, _ in report.optional if item == "Hub speech recognition"] == [expected]
