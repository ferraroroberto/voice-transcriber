"""Record starts the instant it is tapped: nothing server-side sits in front of it.

The mic is granted and the recorder runs before the server session exists. The
session opens behind the recording; the audio recorded meanwhile is held in the
browser and goes to the server, in order, once the session answers.

Here ``POST /api/sessions`` is held unanswered. The take must still be
recording, no chunk may have left the browser, and after the session is
released the held chunks must arrive first, then the take must finish
normally. The recorder core logs one ``[dictation] timing`` line per take; it
must name the mic and recording steps.
``desktop_only`` — WebKit can't fake a media stream.

To watch it fail: await the session create before starting the recorder in
``recorder.js`` (``aria-pressed`` never turns true while the session is held).
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

_SESSION = {
    "session_id": "e2e-held-sess",
    "folder": "",
    "created_at": "2026-05-21T00:00:00Z",
    "incognito": False,
}


def test_recording_runs_while_the_session_is_still_being_created(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")

    held: list[Route] = []

    def _hold_session_post(route: Route) -> None:
        if route.request.method == "POST":
            held.append(route)
        else:
            route.fallback()

    # Registered after the mock, so it sees the session POST first.
    page.route("**/api/sessions", _hold_session_post)
    chunk_requests: list[str] = []
    page.on("request", lambda r: chunk_requests.append(r.url) if r.url.endswith("/chunk") else None)
    timing_lines: list[str] = []
    page.on(
        "console",
        lambda m: timing_lines.append(m.text) if "[dictation] timing" in m.text else None,
    )
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    # Recording, with the session still unanswered.
    start_recording(page)
    expect(page.locator("#recordLabel")).to_have_text("Stop")
    assert held, "the session POST should be in flight, behind the recording"

    # Chunks are cut every second; none may reach the server before the session.
    page.wait_for_timeout(2_500)
    assert chunk_requests == []
    surface(page, "record.recorder")

    # The session answers: the held chunks are sent first, in order. Live chunks
    # come a second apart, so only the held backlog can make two inside 900 ms.
    with page.expect_request(
        lambda r: r.url.endswith("/chunk") and len(chunk_requests) >= 2, timeout=900
    ):
        held[0].fulfill(json=_SESSION)

    page.click("#recordBtn")
    expect(page.locator("#transcript")).to_have_value("spoken words", timeout=10_000)
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false")

    assert len(timing_lines) == 1, timing_lines
    assert "mic " in timing_lines[0] and "recording " in timing_lines[0], timing_lines[0]
    assert "(streamed)" in timing_lines[0], timing_lines[0]
