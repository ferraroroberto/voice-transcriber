"""Studio streams a lossless WAV at the source's rate with every channel.

The mic is a synthetic 48 kHz stereo stream (tone left, silence right), so the
real worklet's interleaving is checked sample by sample; only the session API is
mocked. ``desktop_only``: WebKit can't fake a stream.

To watch it fail: drop ``channelCountMode: 'max'`` and add ``channelCount: 1,
channelCountMode: 'explicit'`` in ``pcm-capture.js`` (the take comes out mono).
"""

from __future__ import annotations

import struct

import pytest
from playwright.sync_api import Page, Request, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

_STEREO_MIC = """() => {
  navigator.mediaDevices.getUserMedia = async () => {
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const tone = ctx.createOscillator();
    const level = ctx.createGain();
    level.gain.value = 0.5;
    const merger = ctx.createChannelMerger(2);
    tone.connect(level).connect(merger, 0, 0);
    const out = ctx.createMediaStreamDestination();
    merger.connect(out);
    tone.start();
    return out.stream;
  };
}"""


def test_studio_uploads_a_48k_stereo_lossless_wav(authed_page: Page, base_url: str) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    chunks: list[bytes] = []

    def _keep(request: Request) -> None:
        if request.url.split("?")[0].endswith("/chunk"):
            chunks.append(request.post_data_buffer or b"")

    page.on("request", _keep)
    page.add_init_script(f"({_STEREO_MIC})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.click('#recordQuality [data-quality="studio"]')
    start_recording(page)
    expect(page.locator("#recordCapture")).to_have_text("Lossless · 48 kHz · 2 channels")
    page.wait_for_timeout(1500)
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)

    take = b"".join(chunks)
    assert take[:4] == b"RIFF" and take[8:16] == b"WAVEfmt ", take[:16]
    tag, channels, rate, _, align, bits = struct.unpack("<HHIIHH", take[20:36])
    assert (tag, channels, rate, align, bits) == (1, 2, 48000, 6, 24)
    data = take[44:]
    assert len(data) % align == 0 and len(data) > rate * align, len(data)
    left = [int.from_bytes(data[i:i + 3], "little", signed=True) for i in range(0, len(data), 6)]
    right = data[3::6] + data[4::6] + data[5::6]
    assert max(left) > 0x300000, max(left)
    assert not any(right), "the silent channel picked up the other one"
    surface(page, "record.recorder")

    # The take sheet says what the stored file holds.
    row = {
        "session_id": "e2e-studio", "created_at": "2026-05-21T10:00:00", "quality": "studio",
        "voice_processing": "off", "transcript_preview": "spoken words", "word_count": 2,
        "master_format": {"codec": "pcm_s24le", "channels": 2, "sample_rate": 48000},
    }
    page.route(
        "**/api/sessions?**",
        lambda route: route.fulfill(json={"sessions": [row], "total": 1, "offset": 0, "limit": 10}),
    )
    page.reload(wait_until="domcontentloaded")
    page.click("#tabHistory")
    page.click("#latestMore")
    page.get_by_role("menuitem", name="Open take").click()
    expect(page.locator("#takeQuality")).to_have_text("Studio · lossless 48 kHz, 2 ch")
