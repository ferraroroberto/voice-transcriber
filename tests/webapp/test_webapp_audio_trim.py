"""Trimmed and silence-cut downloads: the chosen stretch, shorter pauses, an untouched master."""

from __future__ import annotations

import io
import math
import struct
import wave
from array import array

import pytest
from fastapi.testclient import TestClient

from src.audio.ffmpeg_tool import find_ffmpeg

pytestmark = pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to edit")

RATE = 16000
# Seconds where the take speaks; everything between is silence.
TONES = ((0, 1), (4, 5), (8, 9))
LENGTH_S = 11


def _take_with_pauses(client: TestClient) -> tuple[str, bytes]:
    """A two-channel take whose speech alternates sides, with long shared pauses."""
    frames = bytearray()
    for i in range(LENGTH_S * RATE):
        at = i / RATE
        tone = int(9000 * math.sin(2 * math.pi * 440 * at))
        left = tone if 0 <= at < 1 or 4 <= at < 5 else 0
        right = tone if 8 <= at < 9 else 0
        frames += struct.pack("<hh", left, right)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        wf.writeframes(bytes(frames))
    sid = client.post("/api/sessions", json={"quality": "studio"}).json()["session_id"]
    assert client.post(f"/api/sessions/{sid}/chunk", content=buffer.getvalue()).status_code == 200
    return sid, buffer.getvalue()


def _samples(body: bytes) -> tuple[array, array]:
    with wave.open(io.BytesIO(body), "rb") as wf:
        both = array("h", wf.readframes(wf.getnframes()))
    return both[0::2], both[1::2]


def _loud_seconds(channel: array) -> float:
    """Time spent above the noise floor, counted in 10 ms windows."""
    step = RATE // 100
    return sum(max(channel[i:i + step], default=0) > 1000 for i in range(0, len(channel), step)) / 100


def test_trim_starts_and_ends_at_the_chosen_points_and_leaves_the_master(webapp_client):
    client, _, _ = webapp_client
    sid, master = _take_with_pauses(client)

    res = client.get(f"/api/sessions/{sid}/audio?format=wav&start=4&end=8.5")

    assert res.status_code == 200, res.text
    assert res.headers["content-disposition"].endswith('-studio-trim.wav"')
    assert res.headers["x-export-chain"] == "trimmed from 4.0 s to 8.5 s"
    left, right = _samples(res.content)
    assert len(left) == pytest.approx(4.5 * RATE, abs=2)
    # Starts on the second tone and ends half way through the third.
    assert max(left[:RATE // 100]) > 1000
    assert _loud_seconds(right) == pytest.approx(0.5, abs=0.05)
    assert client.get(f"/api/sessions/{sid}/audio").content == master


def test_silence_cutting_shortens_pauses_and_keeps_both_sides_speech(webapp_client):
    client, _, _ = webapp_client
    sid, master = _take_with_pauses(client)

    res = client.get(f"/api/sessions/{sid}/audio?format=wav&cut_silence=true&silence_min=0.5")

    assert res.status_code == 200, res.text
    assert res.headers["content-disposition"].endswith('-studio-nosilence.wav"')
    left, right = _samples(res.content)
    # Three seconds of tone plus three pauses of the chosen half second.
    assert len(left) / RATE == pytest.approx(4.5, abs=0.2)
    assert _loud_seconds(left) == pytest.approx(2, abs=0.05)
    assert _loud_seconds(right) == pytest.approx(1, abs=0.05)
    assert client.get(f"/api/sessions/{sid}/audio").content == master


def test_the_waveform_follows_the_take_and_a_bad_edit_is_refused(webapp_client):
    client, _, _ = webapp_client
    sid, _ = _take_with_pauses(client)

    wave_data = client.get(f"/api/sessions/{sid}/waveform").json()

    assert wave_data["duration_seconds"] == pytest.approx(LENGTH_S, abs=0.01)
    peaks = wave_data["peaks"]
    second = len(peaks) / LENGTH_S
    assert peaks[int(0.5 * second)] > 0.1 and peaks[int(8.5 * second)] > 0.1
    assert peaks[int(2.5 * second)] == 0
    url = f"/api/sessions/{sid}/audio"
    assert client.get(f"{url}?start=1").status_code == 400  # as recorded is never edited
    assert client.get(f"{url}?format=wav&start=5&end=2").status_code == 400
    assert client.get(f"{url}?format=wav&start=60").status_code == 422
