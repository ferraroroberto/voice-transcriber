"""Mic and computer audio land in separate channels of one take.

Both inputs are synthetic tones of their own pitch (mic 440 Hz, computer
1500 Hz, itself stereo), so the real graph and lossless worklet are checked: each
channel of the uploaded WAV must hold its own tone and none of the other. Only
the session API is mocked. ``desktop_only``: the source picker is Chromium's.

To watch it fail: in ``sources.js`` connect both ``mono`` nodes to merger input 0.
"""

from __future__ import annotations

import json
import math
import re
import struct

import pytest
from playwright.sync_api import Page, Request, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

_FAKE_INPUTS = """() => {
  const tone = async (hz, channels) => {
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const osc = ctx.createOscillator();
    osc.frequency.value = hz;
    const level = ctx.createGain();
    level.gain.value = 0.5;
    const out = ctx.createMediaStreamDestination();
    out.channelCount = channels;
    osc.connect(level).connect(out);
    osc.start();
    return out.stream;
  };
  navigator.mediaDevices.getUserMedia = () => tone(440, 1);
  navigator.mediaDevices.getDisplayMedia = async () => {
    const stream = await tone(1500, 2);
    window.__shared = stream.getAudioTracks()[0];
    return stream;
  };
  window.__hide = () => {
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  };
}"""


def _power(samples: list[int], hz: int, rate: int) -> float:
    """Share of full scale that ``samples`` holds at ``hz``."""
    step = 2 * math.pi * hz / rate
    real = sum(s * math.cos(step * i) for i, s in enumerate(samples))
    imag = sum(s * math.sin(step * i) for i, s in enumerate(samples))
    return 2 * math.hypot(real, imag) / len(samples) / 0x800000


def test_both_sources_record_as_two_separate_channels(authed_page: Page, base_url: str) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    chunks: list[bytes] = []
    created: list[dict] = []

    def _keep(request: Request) -> None:
        path = request.url.split("?")[0]
        if path.endswith("/chunk"):
            chunks.append(request.post_data_buffer or b"")
        elif path.endswith("/api/sessions") and request.method == "POST":
            created.append(json.loads(request.post_data or "{}"))

    page.on("request", _keep)
    page.add_init_script(f"({_FAKE_INPUTS})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")

    # Voice is dictation: no picker, whatever was picked before.
    expect(page.locator("#sourcesItem")).to_be_hidden()
    page.click('#recordQuality [data-quality="studio"]')
    page.click('#recordSources [data-sources="both"]')
    banner = page.locator("#computerAudio")
    expect(banner).to_be_hidden()

    start_recording(page)
    expect(banner).to_have_text("Recording computer audio")
    expect(page.locator("#recordCapture")).to_have_text(re.compile(r"Lossless · [\d.]+ kHz · 2 channels"))
    expect(page.locator(".peak-name")).to_have_text(["Mic", "Computer"])
    page.wait_for_timeout(1500)
    # Turning to the call being recorded must not end the take.
    page.evaluate("window.__hide()")
    page.wait_for_timeout(300)
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "true")
    surface(page, "record.computer-audio")
    # The share ending does.
    page.evaluate("window.__shared.dispatchEvent(new Event('ended'))")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)
    expect(page.locator("#recordStatus")).to_contain_text("Computer audio sharing stopped")
    expect(banner).to_be_hidden()
    assert created[0]["channels"] == ["mic", "computer"], created

    take = b"".join(chunks)
    tag, channels, rate = struct.unpack("<HHI", take[20:28])
    assert (tag, channels) == (1, 2)
    data = take[44:]
    frames = [data[i:i + 6] for i in range(24000 * 6, 48000 * 6, 6)]
    mic = [int.from_bytes(f[:3], "little", signed=True) for f in frames]
    computer = [int.from_bytes(f[3:], "little", signed=True) for f in frames]
    assert _power(mic, 440, rate) > 0.3 and _power(mic, 1500, rate) < 0.01
    assert _power(computer, 1500, rate) > 0.3 and _power(computer, 440, rate) < 0.01


def test_computer_only_is_one_channel_and_a_refused_share_says_so(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    page.add_init_script(f"({_FAKE_INPUTS})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    page.click('#recordQuality [data-quality="studio"]')
    page.click('#recordSources [data-sources="computer"]')
    start_recording(page)
    expect(page.locator("#recordCapture")).to_have_text(re.compile(r"Lossless · [\d.]+ kHz · 1 channel$"))
    expect(page.locator(".peak-name")).to_have_text(["Computer"])
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)

    page.evaluate("""() => { navigator.mediaDevices.getDisplayMedia = async () => {
        throw new DOMException('dismissed', 'NotAllowedError'); }; }""")
    page.click("#recordBtn")
    expect(page.locator("#toast")).to_contain_text("Computer audio was not shared")
    expect(page.locator("#computerAudio")).to_be_hidden()
    expect(page.locator("#recordBtn")).to_be_enabled()
