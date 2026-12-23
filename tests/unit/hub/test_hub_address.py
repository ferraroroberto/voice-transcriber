"""The hub address a computer sets once, outside every tracked file.

Runs from the shipped `config/config.json` and the webapp config sample through
the transcription client and `PolishClient`, with only the HTTP sessions faked.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from src.hub import transcription_client as tx
from src.hub.asr_choice import CHOICE_OWN, CHOICE_UNKNOWN
from src.hub.hub_asr import ask_hub
from src.settings.app_config import load_app_config
from src.settings.webapp_config import SAMPLE_CONFIG_PATH, load_webapp_config
from src.transcript.polish import PolishClient, PolishError

REPO_ROOT = Path(__file__).resolve().parents[3]
MACHINE = "http://127.0.0.1:8130"
SAVED = "http://127.0.0.1:8140"
WHISPER = "http://127.0.0.1:8090"


def _answer(body: dict) -> MagicMock:
    response = MagicMock(status_code=200, headers={})
    response.json.return_value = body
    return response


def _posted_by_transcription(tmp_path: Path, saved: str = "") -> str:
    shutil.copy(REPO_ROOT / "config" / "config.json", tmp_path / "config.json")
    config = load_app_config(tmp_path / "config.json")
    if saved:
        config.transcribe_base_url = saved
    client = tx.build_transcription_client(config, WHISPER)
    client._session = MagicMock()
    client._session.post.return_value = _answer({"text": "words"})
    client.transcribe_wav_bytes(b"RIFF")
    return client._session.post.call_args.args[0]


def _posted_by_polish(saved: str = "") -> str:
    client = PolishClient(saved or load_webapp_config(SAMPLE_CONFIG_PATH).llm_hub_url)
    client._session = MagicMock()
    client._session.post.return_value = _answer({"content": [{"type": "text", "text": "clean"}]})
    client.polish("dirty", model="m")
    return client._session.post.call_args.args[0]


def test_the_machine_file_moves_transcription_and_polish(tmp_path, endpoints_file):
    endpoints_file.write_text(f'local_llm_hub = "{MACHINE}"\n', encoding="utf-8")

    assert _posted_by_transcription(tmp_path) == MACHINE + "/v1/audio/transcriptions"
    assert _posted_by_polish() == MACHINE + "/v1/messages"


def test_a_saved_address_wins_over_the_machine_file(tmp_path, endpoints_file):
    endpoints_file.write_text(f'local_llm_hub = "{MACHINE}"\n', encoding="utf-8")

    assert _posted_by_transcription(tmp_path, SAVED) == SAVED + "/v1/audio/transcriptions"
    assert _posted_by_polish(SAVED) == SAVED + "/v1/messages"


def test_a_broken_machine_file_reaches_no_hub(tmp_path, endpoints_file, monkeypatch, caplog):
    endpoints_file.write_text('local_llm_hub = "127.0.0.1:8130"\n', encoding="utf-8")
    monkeypatch.setattr(tx, "pooled_request", MagicMock(side_effect=AssertionError("asked a hub")))

    # Dictation still works, on the app's own whisper-server only.
    assert _posted_by_transcription(tmp_path) == WHISPER + "/v1/audio/transcriptions"
    assert "not an http(s) URL" in caplog.text
    reason = tx.transcription_unavailable_reason(load_app_config(tmp_path / "config.json"), False)
    assert "address is unknown" in reason

    with pytest.raises(PolishError, match="not an http"):
        _posted_by_polish()
    session = MagicMock()
    session.get.side_effect = requests.ConnectionError("refused")
    assert ask_hub("", session).choice == CHOICE_UNKNOWN
    session.get.assert_not_called()


def test_setup_asks_the_hub_the_machine_file_names(endpoints_file):
    endpoints_file.write_text('local_llm_hub = "http://hub.example:8000"\n', encoding="utf-8")

    assert ask_hub("", MagicMock()).choice == CHOICE_OWN
