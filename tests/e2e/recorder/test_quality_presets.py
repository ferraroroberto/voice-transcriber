"""Voice records as before; High turns voice processing off and sets the bitrate.

The real Chromium ``getUserMedia`` and ``MediaRecorder`` run on the fake mic;
only the session API is mocked. ``desktop_only``: WebKit can't fake a stream.

To watch it fail: drop ``env: recorderEnvFor(take.quality)`` in ``recorder.js``
(High records at the browser's own bitrate).
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

# Keep what the take really used: the constraints asked, the options the
# recorder was built with, and the granted track's own settings.
_SPY = """() => {
  window.__takes = [];
  const gum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  let asked = null;
  navigator.mediaDevices.getUserMedia = (c) => { asked = c.audio; return gum(c); };
  const start = MediaRecorder.prototype.start;
  MediaRecorder.prototype.start = function (...args) {
    window.__takes.push({
      asked,
      bitrate: this.audioBitsPerSecond,
      settings: this.stream.getAudioTracks()[0].getSettings(),
    });
    return start.apply(this, args);
  };
}"""


def _take(page: Page) -> dict:
    with page.expect_request(
        lambda r: r.method == "POST" and r.url.endswith("/api/sessions")
    ) as created:
        start_recording(page)
    expect(page.locator('#recordQuality [data-quality="voice"]')).to_be_disabled()
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)
    expect(page.locator('#recordQuality [data-quality="voice"]')).to_be_enabled()
    return created.value.post_data_json


def test_voice_is_untouched_and_high_records_unprocessed(authed_page: Page, base_url: str) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    page.add_init_script(f"({_SPY})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    expect(page.locator('#recordQuality [data-quality="voice"]')).to_have_attribute("aria-pressed", "true")

    voice = _take(page)
    page.click('#recordQuality [data-quality="high"]')
    high = _take(page)

    used_voice, used_high = page.evaluate("window.__takes")
    assert voice["quality"] == "voice"
    assert used_voice["asked"] is True, used_voice
    assert used_voice["settings"]["echoCancellation"], used_voice

    assert (high["quality"], high["voice_processing"]) == ("high", "off")
    settings = used_high["settings"]
    for name in ("echoCancellation", "noiseSuppression", "autoGainControl"):
        assert settings[name] is False, settings
    wanted = 256_000 if settings.get("channelCount") == 2 else 128_000
    assert used_high["bitrate"] == wanted, used_high
    assert used_voice["bitrate"] != wanted, used_voice
    surface(page, "record.recorder")

    # History names the preset, and says when it did not get what it asked for.
    row = {
        "session_id": "e2e-high", "created_at": "2026-05-21T10:00:00", "quality": "high",
        "voice_processing": "on", "transcript_preview": "spoken words", "word_count": 2,
    }
    page.route(
        "**/api/sessions?**",
        lambda route: route.fulfill(json={"sessions": [row], "total": 1, "offset": 0, "limit": 10}),
    )
    page.reload(wait_until="domcontentloaded")
    page.click("#tabHistory")
    expect(page.locator("#latestMeta")).to_contain_text("High")
    page.click("#latestMore")
    page.get_by_role("menuitem", name="Open take").click()
    expect(page.locator("#takeQuality")).to_have_text("High · voice processing stayed on")
