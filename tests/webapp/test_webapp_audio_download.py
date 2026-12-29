"""GET /api/sessions/{id}/audio: the master byte for byte, or a WAV of it, behind the token."""

from __future__ import annotations

import array
import io
import json
import logging
import math
import subprocess
import wave

import pytest
from fastapi.testclient import TestClient

from src.audio.ffmpeg_tool import find_ffmpeg
from src.no_window import NO_WINDOW

# An iPhone's mp4 lands in raw.webm, so the download is named from the bytes.
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 8


def _take_with_audio(client: TestClient, chunk: bytes, quality: str = "high") -> str:
    sid = client.post("/api/sessions", json={"quality": quality}).json()["session_id"]
    assert client.post(f"/api/sessions/{sid}/chunk", content=chunk).status_code == 200
    return sid


def test_original_is_the_exact_master_before_and_after_finish(webapp_client):
    client, app, overrides = webapp_client
    sid = _take_with_audio(client, MP4_BYTES)

    before = client.get(f"/api/sessions/{sid}/audio")
    assert before.status_code == 200
    assert before.content == MP4_BYTES
    assert before.headers["content-type"] == "audio/mp4"
    name = before.headers["content-disposition"]
    assert 'filename="take-' in name and name.endswith('-high.m4a"'), name

    # A finish that fails (no ffmpeg can read this) leaves the master as it was.
    client.post(f"/api/sessions/{sid}/finish", json={})
    assert client.get(f"/api/sessions/{sid}/audio").content == MP4_BYTES


def test_no_audio_is_not_found(webapp_client):
    client, _, _ = webapp_client
    sid = client.post("/api/sessions", json={}).json()["session_id"]
    assert client.get(f"/api/sessions/{sid}/audio").status_code == 404
    assert client.get("/api/sessions/nope/audio").status_code == 404


def test_a_remote_caller_without_the_token_is_refused(webapp_client):
    client, app, _ = webapp_client
    sid = _take_with_audio(client, MP4_BYTES)
    app.state.webapp_config.auth_token = "secret-token"

    async def remote(scope, receive, send):
        if scope.get("type") == "http":
            scope["client"] = ("10.0.0.42", 12345)
        await app(scope, receive, send)

    caller = TestClient(remote)
    assert caller.get(f"/api/sessions/{sid}/audio").status_code == 401
    assert caller.get(f"/api/sessions/{sid}/audio?token=secret-token").status_code == 401
    allowed = caller.get(
        f"/api/sessions/{sid}/audio", headers={"Authorization": "Bearer secret-token"},
    )
    assert allowed.content == MP4_BYTES


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to convert")
def test_wav_export_keeps_the_masters_rate_and_channels(webapp_client, tmp_path):
    client, _, _ = webapp_client
    source = tmp_path / "tone.webm"
    subprocess.run(
        [str(find_ffmpeg()), "-loglevel", "error", "-f", "lavfi", "-i",
         "sine=duration=1:sample_rate=48000", "-ac", "2", "-c:a", "libopus", str(source)],
        check=True, creationflags=NO_WINDOW, timeout=60,
    )
    sid = _take_with_audio(client, source.read_bytes())

    res = client.get(f"/api/sessions/{sid}/audio?format=wav")

    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "audio/wav"
    assert res.headers["content-disposition"].endswith('-high.wav"')
    with wave.open(io.BytesIO(res.content), "rb") as wf:
        assert (wf.getnchannels(), wf.getframerate()) == (2, 48000)
        assert wf.getnframes() >= 48000


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to process")
def test_export_presets_leave_the_master_and_podcast_hits_its_loudness(webapp_client, tmp_path):
    client, _, _ = webapp_client
    source = tmp_path / "quiet.webm"
    # Quiet on purpose (about -38 LUFS), so reaching -16 is the chain's work.
    subprocess.run(
        [str(find_ffmpeg()), "-loglevel", "error", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=8:sample_rate=48000", "-af", "volume=-18dB",
         "-c:a", "libopus", str(source)],
        check=True, creationflags=NO_WINDOW, timeout=60,
    )
    sid = _take_with_audio(client, source.read_bytes())

    for preset in ("cleanup", "podcast"):
        res = client.get(f"/api/sessions/{sid}/audio?preset={preset}")
        assert res.status_code == 200, res.text
        assert res.headers["content-disposition"].endswith(f'-high-{preset}.wav"')
        assert "high-pass" in res.headers["x-export-chain"]
        exported = tmp_path / f"{preset}.wav"
        exported.write_bytes(res.content)
        with wave.open(str(exported), "rb") as wf:
            assert (wf.getnchannels(), wf.getframerate()) == (1, 48000)

    measured = subprocess.run(
        [str(find_ffmpeg()), "-nostats", "-i", str(tmp_path / "podcast.wav"),
         "-af", "loudnorm=print_format=json", "-f", "null", "-"],
        check=True, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=60,
    ).stderr
    stats = json.loads(measured[measured.rfind("{"):measured.rfind("}") + 1])
    assert float(stats["input_i"]) == pytest.approx(-16, abs=1)

    plain = client.get(f"/api/sessions/{sid}/audio")
    assert plain.content == source.read_bytes()
    assert "x-export-chain" not in plain.headers


def _left_right(wav_bytes: bytes) -> list[list[int]]:
    """The samples of each channel of a 16-bit WAV."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        count = wf.getnchannels()
        samples = array.array("h", wf.readframes(wf.getnframes()))
    return [list(samples[c::count]) for c in range(count)]


def _power(samples: list[int], hz: int, rate: int = 48000) -> float:
    step = 2 * math.pi * hz / rate
    real = sum(s * math.cos(step * i) for i, s in enumerate(samples))
    imag = sum(s * math.sin(step * i) for i, s in enumerate(samples))
    return 2 * math.hypot(real, imag) / len(samples) / 0x8000


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to split channels")
def test_a_mic_and_computer_take_downloads_as_both_or_one_source(
    webapp_client, tmp_path, caplog, monkeypatch,
):
    client, _, _ = webapp_client
    source = tmp_path / "both.webm"
    # Mic 440 Hz on the left, computer 1500 Hz on the right.
    subprocess.run(
        [str(find_ffmpeg()), "-loglevel", "error",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1:sample_rate=48000",
         "-f", "lavfi", "-i", "sine=frequency=1500:duration=1:sample_rate=48000",
         "-filter_complex", "[0:a][1:a]join=inputs=2:channel_layout=stereo", "-c:a", "libopus",
         str(source)],
        check=True, creationflags=NO_WINDOW, timeout=60,
    )
    sid = client.post(
        "/api/sessions", json={"quality": "high", "channels": ["mic", "computer"]},
    ).json()["session_id"]
    client.post(f"/api/sessions/{sid}/chunk", content=source.read_bytes())
    base = f"/api/sessions/{sid}/audio"

    both = client.get(f"{base}?format=wav")
    assert both.headers["content-disposition"].endswith('-high-both.wav"')
    left, right = _left_right(both.content)
    assert _power(left, 440) > 0.05 and _power(left, 1500) < 0.01
    assert _power(right, 1500) > 0.05 and _power(right, 440) < 0.01
    assert client.get(base).content == source.read_bytes()

    for track, name, own, other in ((1, "mic", 440, 1500), (2, "computer", 1500, 440)):
        for query, suffix in (("format=wav", ""), ("preset=cleanup", "-cleanup")):
            res = client.get(f"{base}?{query}&track={track}")
            assert res.status_code == 200, res.text
            assert res.headers["content-disposition"].endswith(
                f'-high-track{track}-{name}{suffix}.wav"')
            (only,) = _left_right(res.content)
            assert _power(only, own) > 0.05 and _power(only, other) < 0.01
        assert client.get(f"{base}?track={track}").status_code == 400
        assert client.get(f"/api/sessions/{sid}/waveform?track={track}").status_code == 200

    capture = {"context": "running", "rate": 48000, "devices": "two", "sources": [
        {"name": "mic", "device": "a1b2", "source_db": -20.5, "recorded_db": -20.5},
        {"name": "computer\nforged line", "source_db": None, "recorded_db": None}]}
    # At the level the server runs at, which must not drop these lines.
    monkeypatch.setattr(logging.getLogger(), "level", logging.WARNING)
    client.post(f"/api/sessions/{sid}/finish", json={"capture": capture})
    said = [r.getMessage() for r in caplog.records if "channels in the file" in r.getMessage()]
    assert said and "2 channels" in said[0] and "mic -" in said[0] and "computer -" in said[0], said
    (report,) = [r.getMessage() for r in caplog.records if "browser capture" in r.getMessage()]
    assert "mic device=a1b2" in report and "source_db=-20.5" in report
    assert "source_db=none" in report and "\n" not in report
