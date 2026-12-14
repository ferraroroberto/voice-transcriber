"""whisper-server has no authentication, so it must listen on this PC only unless a config says otherwise."""

from __future__ import annotations

from pathlib import Path

from src.whisper_server.manager import load_config

_TRACKED = Path(__file__).resolve().parents[2] / "config" / "whisper_server.yaml"


def test_bind_host_defaults_to_loopback(tmp_path: Path) -> None:
    unset = tmp_path / "whisper_server.yaml"
    unset.write_text("server: {}\n", encoding="utf-8")

    assert load_config(unset).bind_host == "127.0.0.1"
    assert load_config(_TRACKED).bind_host == "127.0.0.1"
