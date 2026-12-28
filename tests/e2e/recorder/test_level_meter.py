"""The level meter: a check before the take, two channels, a latching clip light.

The mic is a synthetic stereo stream (full scale left, quiet right), so the real
worklet measures a known signal; only the session API is mocked. The check's
stream must be the take's: one ``getUserMedia`` for both. ``desktop_only``:
WebKit can't fake a stream.

To watch it fail: drop ``mediaDevices`` from ``takeEnv`` in ``recorder.js`` (the
take asks for the mic again), or ``channelCountMode: 'max'`` in
``peak-level.js`` with ``channelCount: 1`` (one meter).
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

_HOT_MIC = """() => {
  window.__asked = 0;
  window.__streams = [];
  navigator.mediaDevices.getUserMedia = async () => {
    window.__asked += 1;
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const tone = ctx.createOscillator();
    const merger = ctx.createChannelMerger(2);
    for (const [channel, gain] of [[0, 1.5], [1, 0.1]]) {
      const level = ctx.createGain();
      level.gain.value = gain;
      tone.connect(level).connect(merger, 0, channel);
    }
    const out = ctx.createMediaStreamDestination();
    merger.connect(out);
    tone.start();
    window.__streams.push(out.stream);
    window.__mute = () => { tone.disconnect(); };
    return out.stream;
  };
}"""

_LIVE_TRACKS = """() => window.__streams.flatMap((s) => s.getTracks())
  .filter((t) => t.readyState === 'live').length"""


def test_check_then_take_meters_both_channels_and_latches_a_clip(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    page.add_init_script(f"({_HOT_MIC})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    expect(page.locator("#peakMeter")).to_be_hidden()  # Voice: dictation is as it was
    page.click('#recordQuality [data-quality="high"]')

    page.click("#levelCheck")
    rows = page.locator(".peak-row")
    expect(rows).to_have_count(2)
    expect(rows.locator(".peak-name")).to_have_text(["L", "R"])
    left, right = rows.nth(0).locator(".peak-clip"), rows.nth(1).locator(".peak-clip")
    expect(left).to_have_attribute("aria-pressed", "true")
    expect(right).to_have_attribute("aria-pressed", "false")

    start_recording(page)
    assert page.evaluate("window.__asked") == 1, "the take asked for the mic again"
    expect(page.locator("#levelCheck")).to_be_hidden()
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)
    assert page.evaluate(_LIVE_TRACKS) == 0
    # Stays lit after the take, until it is tapped.
    expect(left).to_have_attribute("aria-pressed", "true")
    left.click()
    expect(left).to_have_attribute("aria-pressed", "false")

    # A check releases the mic when it is stopped and when the tab is left.
    page.click("#levelCheck")
    expect(left).to_have_attribute("aria-pressed", "true")
    page.click("#tabHistory")
    page.wait_for_function(f"({_LIVE_TRACKS})() === 0")
    page.click("#tabRecord")
    expect(page.locator("#levelCheck")).to_have_text("Check level")
    surface(page, "record.level-meter")
