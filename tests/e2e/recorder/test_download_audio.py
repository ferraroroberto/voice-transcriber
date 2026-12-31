"""A take's audio downloads from the Record tab before its text lands, and from History.

The real recorder runs on Chromium's fake mic; the session API is mocked.
``desktop_only``: WebKit can't fake a stream.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]


def _audio(route: Route) -> None:
    url = route.request.url
    preset = "podcast" if "preset=podcast" in url else None
    wanted = "wav" if preset or "format=wav" in url else "webm"
    name = f"take-e2e-{preset}.{wanted}" if preset else f"take-e2e.{wanted}"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if preset:
        headers["X-Export-Chain"] = "high-pass, loudness -16 LUFS"
    route.fulfill(body=b"audio", content_type=f"audio/{wanted}", headers=headers)


def _download(page: Page, choice: str, attribute: str = "format") -> str:
    expect(page.locator("#downloadSheet")).to_be_visible()
    with page.expect_download() as got:
        page.click(f'#downloadSheet [data-{attribute}="{choice}"]')
    expect(page.locator("#downloadSheet")).to_be_hidden()
    return got.value.suggested_filename


def test_download_from_the_take_and_from_history(authed_page: Page, base_url: str) -> None:
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})
    mock_session_apis(page, "spoken words")
    held: list[Route] = []
    page.route("**/api/sessions/*/finish**", lambda route: held.append(route))
    page.route("**/api/sessions/*/audio**", _audio)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    expect(page.locator("#takeDownload")).to_be_hidden()

    start_recording(page)
    page.click("#recordBtn")

    # The transcript is still pending: the audio is already downloadable.
    expect(page.locator("#takeDownload")).to_be_visible(timeout=10_000)
    expect(page.locator("#recordBtn")).to_be_disabled()
    page.click("#takeDownload")
    assert _download(page, "original") == "take-e2e.webm"
    held[0].fulfill(json={"session_id": "e2e", "transcript": "spoken words", "language": "en"})
    expect(page.locator("#recordBtn")).to_be_enabled()
    page.click("#takeDownload")
    assert _download(page, "wav") == "take-e2e.wav"
    page.click("#resetBtn")
    expect(page.locator("#takeDownload")).to_be_hidden()

    row = {
        "session_id": "e2e-old", "created_at": "2026-05-21T10:00:00",
        "transcript_preview": "spoken words", "word_count": 2,
    }
    page.route(
        "**/api/sessions?**",
        lambda route: route.fulfill(json={"sessions": [row], "total": 1, "offset": 0, "limit": 10}),
    )
    page.reload(wait_until="domcontentloaded")
    page.click("#tabHistory")
    page.click("#latestMore")
    page.get_by_role("menuitem", name="Download audio").click()
    assert _download(page, "original") == "take-e2e.webm"
    page.click("#latestMore")
    page.get_by_role("menuitem", name="Open take").click()
    page.click("#takeSheetDownload")
    assert _download(page, "wav") == "take-e2e.wav"
    page.click("#takeSheetDownload")
    assert _download(page, "podcast", "preset") == "take-e2e-podcast.wav"
    expect(page.get_by_text("Applied: high-pass, loudness -16 LUFS")).to_be_visible()
    page.route(
        "**/api/sessions/*/waveform**",
        lambda route: route.fulfill(json={"duration_seconds": 10.0, "peaks": [0.1, 0.8, 0.0, 0.4]}),
    )
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if "/audio?" in r.url else None)
    page.click("#takeSheetDownload")
    page.click("#openTrim")
    page.fill("#trimStartBox", "2.5")
    page.press("#trimStartBox", "Tab")
    page.fill("#trimEndBox", "8")
    page.press("#trimEndBox", "Tab")
    page.click("#cutSilence")
    expect(page.locator("#trimSummary")).to_have_text(
        "Keeping 5.5 s of 10.0 s, before silence is cut")
    page.click("#trimSheet [data-sheet-done]")
    expect(page.locator("#trimApplied")).to_have_text(
        "WAV and processed copies: keep 2.5 to 8.0 s, cut silence.")
    assert _download(page, "wav") == "take-e2e.wav"
    assert asked[-1].endswith("format=wav&start=2.5&end=8.0&cut_silence=true&silence_db=-40&silence_min=1")
    # A reopened sheet starts uncut, and As recorded never carries an edit.
    page.click("#takeSheetDownload")
    expect(page.locator("#trimApplied")).to_be_hidden()
    page.click("#openTrim")
    expect(page.locator("#trimSummary")).to_have_text("Keeping 10.0 s of 10.0 s")
    page.fill("#trimStartBox", "3")
    page.press("#trimStartBox", "Tab")
    page.click("#trimSheet [data-sheet-done]")
    assert _download(page, "original") == "take-e2e.webm"
    assert asked[-1].endswith("/audio?format=original")
    page.click("#takeSheetDownload")
    expect(page.locator("#downloadSheet")).to_be_visible()
    surface(page, "history.download-sheet")
    page.click("#openTrim")
    expect(page.locator("#trimPoints")).to_be_visible()
    # Keyboard focus is the row's fill alone: neither field in it draws a ring.
    for field in ("#trimStart", "#trimStartBox"):
        ring = page.locator(field).evaluate("el => { el.focus(); return getComputedStyle(el).outlineStyle; }")
        assert ring == "none", field
    surface(page, "history.trim")
