"""Defaults and limits `load_config` holds: a loopback bind, and a PID file that stays in the project."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.safe_files.safe_paths import PathRefused
from src.whisper_server.manager import load_config

_TRACKED = Path(__file__).resolve().parents[3] / "config" / "whisper_server.yaml"


def test_bind_host_defaults_to_loopback(tmp_path: Path) -> None:
    unset = tmp_path / "whisper_server.yaml"
    unset.write_text("server: {}\n", encoding="utf-8")

    assert load_config(unset).bind_host == "127.0.0.1"
    assert load_config(_TRACKED).bind_host == "127.0.0.1"


def test_a_pid_file_outside_the_project_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "whisper_server.yaml"
    outside.write_text("pid_file: ../elsewhere.pid\n", encoding="utf-8")

    with pytest.raises(PathRefused):
        load_config(outside)
