"""A Studio take's WAV is stored whole as a lossless master, its sizes closed at /finish."""

from __future__ import annotations

import struct
import wave

import pytest

from src.audio.ffmpeg_tool import find_ffmpeg

RATE = 48000
OPEN = 0xFFFFFFFF


def _streamed_header() -> bytes:
    """What the browser's PCM capture sends first: 24-bit stereo, sizes open."""
    return (
        b"RIFF" + struct.pack("<I", OPEN) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, RATE, RATE * 6, 6, 24)
        + b"data" + struct.pack("<I", OPEN)
    )


def _second_of_audio() -> bytes:
    frame = (0x200000).to_bytes(3, "little") + (-0x100000).to_bytes(3, "little", signed=True)
    return frame * RATE


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to derive the copy")
def test_a_streamed_studio_take_is_a_closed_lossless_master(webapp_client):
    client, app, overrides = webapp_client
    overrides["transcription"].transcribe_file.return_value = "hello there"
    sid = client.post("/api/sessions", json={"quality": "studio"}).json()["session_id"]

    chunks = [_streamed_header() + _second_of_audio(), _second_of_audio()]
    for chunk in chunks:
        res = client.post(f"/api/sessions/{sid}/chunk", content=chunk,
                          headers={"Content-Type": "audio/wav"})
        assert res.status_code == 200, res.text
    assert client.post(f"/api/sessions/{sid}/finish", json={}).json()["transcript"] == "hello there"

    session = app.state.archive.get(sid)
    assert session.raw_path().name == "raw.wav"
    # A strict reader sees the real length, and the samples are the ones sent.
    with wave.open(str(session.raw_path()), "rb") as wf:
        assert (wf.getnchannels(), wf.getframerate(), wf.getsampwidth()) == (2, RATE, 3)
        assert wf.getnframes() == 2 * RATE
    assert session.raw_path().read_bytes()[44:] == _second_of_audio() * 2
    assert session.meta.master_format == {
        "container": "wav", "codec": "pcm_s24le", "channels": 2, "sample_rate": RATE,
    }
    assert session.meta.raw_format == "audio/wav"
    with wave.open(str(session.wav_path()), "rb") as wf:
        assert (wf.getnchannels(), wf.getframerate()) == (1, 16000)


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to split the channels")
def test_a_two_source_take_keeps_its_labels_and_transcribes_each_channel(webapp_client):
    client, app, overrides = webapp_client
    heard: list[int] = []

    def _transcribe(path, *args):
        with wave.open(str(path), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        # The first sample tells the channels apart: the fake take's are opposite in sign.
        heard.append(struct.unpack("<h", frames[2000:2002])[0])
        return "from the mic" if heard[-1] > 0 else "from the computer"

    overrides["transcription"].transcribe_file.side_effect = _transcribe
    body = {"quality": "studio", "channels": ["mic", "computer"]}
    sid = client.post("/api/sessions", json=body).json()["session_id"]
    client.post(f"/api/sessions/{sid}/chunk", content=_streamed_header() + _second_of_audio(),
                headers={"Content-Type": "audio/wav"})
    client.post(f"/api/sessions/{sid}/finish", json={})

    row = client.get("/api/sessions?limit=10").json()["sessions"][0]
    assert row["channels"] == ["mic", "computer"]

    res = client.post(f"/api/sessions/{sid}/retranscribe?by_channel=true")

    assert res.json()["transcript"] == "Mic:\nfrom the mic\n\nComputer:\nfrom the computer", res.text
    assert app.state.archive.get(sid).read_transcript() == res.json()["transcript"]
    plain = client.post("/api/sessions", json={"channels": ["made up"]}).json()["session_id"]
    assert app.state.archive.get(plain).meta.channels is None
    client.post(f"/api/sessions/{plain}/chunk", content=_streamed_header() + _second_of_audio())
    assert client.post(f"/api/sessions/{plain}/retranscribe?by_channel=true").status_code == 400
