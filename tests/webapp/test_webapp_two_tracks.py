"""A two-mic take: one track per device, lined up by start time when downloaded."""

from __future__ import annotations

import io
import struct
import wave

import pytest

from src.audio.ffmpeg_tool import find_ffmpeg

RATE = 48000
OPEN = 0xFFFFFFFF
START = 1_800_000_000_000


def _take(sample: int) -> bytes:
    """A streamed one-second 16-bit mono WAV holding ``sample`` throughout."""
    return (
        b"RIFF" + struct.pack("<I", OPEN) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, RATE, RATE * 2, 2, 16)
        + b"data" + struct.pack("<I", OPEN) + struct.pack("<h", sample) * RATE
    )


def _send(client, sid: str, track: int, sample: int, started: str = "") -> None:
    res = client.post(f"/api/sessions/{sid}/chunk?track={track}{started}", content=_take(sample),
                      headers={"Content-Type": "audio/wav"})
    assert res.status_code == 200, res.text


def _two_mic_take(client, started: tuple[str, str]) -> str:
    sid = client.post("/api/sessions", json={"quality": "studio", "tracks": 2}).json()["session_id"]
    _send(client, sid, 1, 8000, started[0])
    _send(client, sid, 2, -8000, started[1])
    return sid


def _frames(body: bytes) -> tuple[int, ...]:
    with wave.open(io.BytesIO(body), "rb") as wf:
        return struct.unpack(f"<{wf.getnframes()}h", wf.readframes(wf.getnframes()))


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to pad and transcribe")
def test_each_mic_is_its_own_track_padded_to_a_shared_start(webapp_client):
    client, app, overrides = webapp_client

    def _transcribe(path, *args):
        with wave.open(str(path), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        return "first voice" if struct.unpack("<h", frames[2000:2002])[0] > 0 else "second voice"

    overrides["transcription"].transcribe_file.side_effect = _transcribe
    # The second recorder started a quarter of a second after the first.
    sid = _two_mic_take(client, (f"&started_ms={START}", f"&started_ms={START + 250}"))
    assert client.post(f"/api/sessions/{sid}/finish", json={}).json()["transcript"] == "first voice"

    session = app.state.archive.get(sid)
    assert [session.raw_path(t).name for t in (1, 2)] == ["raw.wav", "raw2.wav"]
    assert client.get("/api/sessions?limit=10").json()["sessions"][0]["tracks"] == 2
    # As recorded is the untouched master; a WAV copy of it is lined up.
    original = client.get(f"/api/sessions/{sid}/audio?track=2")
    assert original.content == session.raw_path(2).read_bytes()
    assert "x-track-alignment" not in original.headers
    first = client.get(f"/api/sessions/{sid}/audio?format=wav&track=1")
    assert first.headers["x-track-alignment"] == "Aligned: this track started first"
    assert _frames(first.content) == (8000,) * RATE
    second = client.get(f"/api/sessions/{sid}/audio?format=wav&track=2")
    assert second.headers["x-track-alignment"] == "Aligned: 250 ms of silence added before this track"
    assert second.headers["content-disposition"].endswith('-studio-track2.wav"')
    assert _frames(second.content) == (0,) * (RATE // 4) + (-8000,) * RATE

    text = client.post(f"/api/sessions/{sid}/retranscribe?by_channel=true").json()["transcript"]
    assert text == "Mic 1:\nfirst voice\n\nMic 2:\nsecond voice"


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to mix and split")
def test_both_tracks_are_mixed_and_one_channel_is_built_alone(webapp_client):
    client, _, _ = webapp_client
    sid = _two_mic_take(client, (f"&started_ms={START}", f"&started_ms={START + 250}"))
    mixed = _frames(client.get(f"/api/sessions/{sid}/listen?source=both").content)
    assert len(mixed) == RATE + RATE // 4
    assert mixed[RATE // 8] > 0 and mixed[-RATE // 8] < 0
    assert client.get(f"/api/sessions/{sid}/listen?source=1").status_code == 422

    stereo = io.BytesIO()
    with wave.open(stereo, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        wf.writeframes(struct.pack("<hh", 6000, -3000) * RATE)
    two = client.post("/api/sessions", json={"channels": ["mic", "computer"]}).json()["session_id"]
    assert client.post(f"/api/sessions/{two}/chunk", content=stereo.getvalue(),
                       headers={"Content-Type": "audio/wav"}).status_code == 200
    assert _frames(client.get(f"/api/sessions/{two}/audio?format=wav&track=1").content) == (6000,) * RATE
    assert _frames(client.get(f"/api/sessions/{two}/audio?format=wav&track=2").content) == (-3000,) * RATE
    # Its one file already holds both, so there is nothing to mix.
    assert client.get(f"/api/sessions/{two}/listen?source=both").status_code == 400


def test_a_missing_start_is_reported_and_a_single_take_has_no_second_track(webapp_client):
    client, app, _ = webapp_client
    sid = _two_mic_take(client, (f"&started_ms={START}", ""))
    res = client.get(f"/api/sessions/{sid}/audio?format=wav&track=2")
    assert res.headers["x-track-alignment"] == "Not aligned: a start time was not recorded"

    single = client.post("/api/sessions", json={}).json()["session_id"]
    assert client.post(f"/api/sessions/{single}/chunk?track=2", content=b"x").status_code == 400
    assert client.get(f"/api/sessions/{single}/audio?track=2").status_code == 404

    # The audio retention window takes the second mic's recording too.
    session = app.state.archive.get(sid)
    assert app.state.archive._strip_audio(session.folder)
    assert not session.raw_path(2).exists()
