"""The master is kept as sent; Whisper gets a derived 16 kHz mono copy."""

from __future__ import annotations

import io
import struct
import subprocess
import wave

import pytest

from src.audio.ffmpeg_tool import find_ffmpeg, find_ffprobe
from src.no_window import NO_WINDOW

RATE = 48000


def _stereo_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        wf.writeframes(struct.pack("<hh", 8000, -4000) * RATE)
    return buf.getvalue()


def _stereo_webm(tmp_path) -> bytes:
    source = tmp_path / "source.wav"
    source.write_bytes(_stereo_wav())
    out = tmp_path / "take.webm"
    subprocess.run(
        [str(find_ffmpeg()), "-y", "-loglevel", "error", "-i", str(source), "-c:a", "libopus", str(out)],
        check=True, creationflags=NO_WINDOW, timeout=60,
    )
    return out.read_bytes()


@pytest.fixture
def take(webapp_client):
    client, app, overrides = webapp_client
    # A configured capture rate must not reach the copy Whisper is fed.
    app.state.app_config.sample_rate = RATE
    overrides["transcription"].transcribe_file.return_value = "hello there"
    sid = client.post("/api/sessions", json={}).json()["session_id"]
    return client, app, sid


def _assert_master_and_copy(app, sid: str, master: bytes, expected_format: dict) -> None:
    session = app.state.archive.get(sid)
    assert session.raw_path().read_bytes() == master
    assert session.meta.master_format == expected_format
    with wave.open(str(session.wav_path()), "rb") as wf:
        assert (wf.getnchannels(), wf.getframerate()) == (1, 16000)


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to derive the copy")
def test_stereo_48k_master_survives_transcription_and_retranscription(take):
    client, app, sid = take
    master = _stereo_wav()
    expected = {"container": "wav", "codec": "pcm_s16le", "channels": 2, "sample_rate": RATE}
    files = {"file": ("take.wav", master, "audio/wav")}

    assert client.post(f"/api/sessions/{sid}/upload", files=files).status_code == 200
    _assert_master_and_copy(app, sid, master, expected)

    assert client.post(f"/api/sessions/{sid}/retranscribe").status_code == 200
    _assert_master_and_copy(app, sid, master, expected)


@pytest.mark.skipif(find_ffprobe() is None, reason="needs ffmpeg and ffprobe")
def test_streamed_webm_master_is_named_from_its_bytes(take, tmp_path):
    client, app, sid = take
    master = _stereo_webm(tmp_path)
    half = len(master) // 2
    for part in (master[:half], master[half:]):
        client.post(f"/api/sessions/{sid}/chunk", content=part)

    assert client.post(f"/api/sessions/{sid}/finish").status_code == 200
    _assert_master_and_copy(
        app, sid, master,
        {"container": "webm", "codec": "opus", "channels": 2, "sample_rate": RATE},
    )


def test_a_second_recording_cannot_overwrite_the_master(take):
    client, app, sid = take
    url = f"/api/sessions/{sid}/upload"
    master = _stereo_wav()
    client.post(url, files={"file": ("take.wav", master, "audio/wav")})

    refused = client.post(url, files={"file": ("other.wav", master[:-4], "audio/wav")})
    retried = client.post(url, files={"file": ("take.wav", master, "audio/wav")})

    assert refused.status_code == 409
    assert retried.status_code != 409
    assert app.state.archive.get(sid).raw_path().read_bytes() == master
