"""Two mics record as two tracks of one take, each holding only its own device.

The two devices are synthetic tones of their own pitch (440 Hz and 1500 Hz), so
the real recorders and lossless worklets are checked. Only the session API is
mocked. ``desktop_only``: the source picker is Chromium's.

To watch it fail: in ``second-mic.js`` set ``first.partner = first``.
"""

from __future__ import annotations

import json
import math
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, Request, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

_FAKE_DEVICES = """() => {
  const tone = async (hz) => {
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const osc = ctx.createOscillator();
    osc.frequency.value = hz;
    const level = ctx.createGain();
    level.gain.value = 0.5;
    const out = ctx.createMediaStreamDestination();
    out.channelCount = 1;
    osc.connect(level).connect(out);
    osc.start();
    return out.stream;
  };
  const device = (id, label) => ({ kind: 'audioinput', deviceId: id, groupId: id, label });
  navigator.mediaDevices.enumerateDevices = async () => [
    device('one', 'Desk mic'), device('two', 'Guest mic')];
  navigator.mediaDevices.getUserMedia = (c) => {
    const id = c.audio?.deviceId?.exact;
    if (id === 'two' && window.__unplugged) {
      return Promise.reject(new DOMException('gone', 'NotFoundError'));
    }
    return tone(id === 'two' ? 1500 : 440);
  };
}"""


def _power(wav: bytes, hz: int) -> float:
    """Share of full scale a 24-bit take's first channel holds at ``hz``, over half a second."""
    data = wav[44:]
    frame = 3 * int.from_bytes(wav[22:24], "little")
    samples = [int.from_bytes(data[i:i + 3], "little", signed=True)
               for i in range(24000 * frame, 48000 * frame, frame)]
    step = 2 * math.pi * hz / 48000
    real = sum(s * math.cos(step * i) for i, s in enumerate(samples))
    imag = sum(s * math.sin(step * i) for i, s in enumerate(samples))
    return 2 * math.hypot(real, imag) / len(samples) / 0x800000


def _open_two_mics(page: Page, base_url: str) -> None:
    mock_session_apis(page, "spoken words")
    page.add_init_script(f"({_FAKE_DEVICES})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    page.click('#recordQuality [data-quality="studio"]')
    page.click('#recordSources [data-sources="mics"]')


def test_two_mics_record_two_tracks_with_their_start_times(authed_page: Page, base_url: str) -> None:
    page = authed_page
    tracks: dict[str, list[bytes]] = {"1": [], "2": []}
    starts: dict[str, float] = {}
    created: list[dict] = []

    def _keep(request: Request) -> None:
        parts = urlsplit(request.url)
        if parts.path.endswith("/chunk"):
            query = parse_qs(parts.query)
            tracks[query["track"][0]].append(request.post_data_buffer or b"")
            starts[query["track"][0]] = float(query["started_ms"][0])
        elif parts.path.endswith("/api/sessions") and request.method == "POST":
            created.append(json.loads(request.post_data or "{}"))

    page.on("request", _keep)
    _open_two_mics(page, base_url)
    # The first mic is never offered as the second.
    expect(page.locator("#secondMic option")).to_have_text(["Desk mic", "Guest mic"])
    page.select_option("#secondMic", "two")
    expect(page.locator("#twoMics")).to_contain_text("not as stereo")

    start_recording(page)
    expect(page.locator(".peak-name")).to_have_text(["Mic 1", "Mic 2"])
    expect(page.locator("#recordCapture")).to_have_text(re.compile("^Mic 1 track: Lossless"))
    expect(page.locator("#secondMic")).to_be_disabled()
    page.wait_for_timeout(1500)
    page.click("#recordBtn")
    expect(page.locator("#recordStatus")).to_contain_text("The text is Mic 1 only", timeout=10_000)
    assert created[0]["tracks"] == 2, created
    one, two = b"".join(tracks["1"]), b"".join(tracks["2"])
    assert _power(one, 440) > 0.3 and _power(one, 1500) < 0.01
    assert _power(two, 1500) > 0.3 and _power(two, 440) < 0.01
    assert abs(starts["1"] - starts["2"]) < 2000, starts

    page.click("#takeDownload")
    expect(page.locator("#downloadTrack")).to_be_visible()
    expect(page.locator("#downloadTracks")).to_contain_text("padded")
    page.click("#downloadSheet .detail-close")
    surface(page, "record.two-mics")


def test_a_second_mic_that_will_not_open_records_nothing(authed_page: Page, base_url: str) -> None:
    page = authed_page
    _open_two_mics(page, base_url)
    page.select_option("#secondMic", "two")
    page.evaluate("window.__unplugged = true")
    page.click("#recordBtn")
    expect(page.locator("#toast")).to_contain_text("The second mic could not be opened")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#recordBtn")).to_be_enabled()
    # Voice is dictation: the picker and its second mic are gone.
    page.click('#recordQuality [data-quality="voice"]')
    expect(page.locator("#twoMics")).to_be_hidden()
    expect(page.locator("#recordStatus")).not_to_have_text(re.compile("Recording"))
