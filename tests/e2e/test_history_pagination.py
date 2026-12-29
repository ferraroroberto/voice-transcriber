"""E2E: History — the Latest take card, day-grouped rows paged by the
server's ``has_more`` flag (issue #139), Select mode, and the take sheet.

Route-mocks ``/api/sessions`` so the contract is exercised in a real
browser without seeding a large archive: page 0 reports ``has_more=true``
("Show older takes" shows), the final page ``has_more=false`` (it hides).
Four takes share each day, so one day straddles the page boundary and must
stay one group (#264). All text is invented.
"""

from __future__ import annotations

import io
import re
import wave
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page, Route, expect

from tests.e2e._helpers import PLAIN_HTTP
from tests.e2e._surface import surface

_TOTAL = 15
_PAGE = 10


def _take(i: int) -> dict:
    return {
        "session_id": f"sess-{i:02d}",
        # Newest first, four takes a day: 0-3 share a day, 8-11 straddle
        # the page boundary at 10.
        "created_at": f"2026-05-{28 - i // 4:02d}T{20 - i % 4:02d}:15:00",
        "transcript_preview": f"take number {i}",
        "word_count": 10 + i,
        "source": "webapp" if i % 2 else "api",
        "language": "es" if i == 2 else "en",
        # Past the audio window only the text is left.
        **({"has_audio": False} if i == 1 else {}),
        # The newest take carries the served-by stamp (#261); older ones
        # predate it.
        **({"served_model": "Speech Model A", "served_host": "Box One",
            "duration_seconds": 27, "audio_bytes": 2_400_000} if i == 0 else {}),
    }


def _mock_sessions(page: Page) -> None:
    """Serve ``sessions[offset:offset+limit]`` + a ``has_more`` flag."""

    def _handler(route: Route) -> None:
        req = route.request
        if req.method != "GET":
            route.fulfill(json={})
            return
        qs = parse_qs(urlparse(req.url).query)
        offset = int(qs.get("offset", ["0"])[0])
        limit = int(qs.get("limit", ["10"])[0])
        route.fulfill(json={
            "sessions": [_take(i) for i in range(offset, min(offset + limit, _TOTAL))],
            "total": _TOTAL,
            "has_more": offset + limit < _TOTAL,
            "offset": offset,
            "limit": limit,
        })

    page.route("**/api/sessions**", _handler)


def _phone(page: Page) -> None:
    """These stories cover the phone layout; Chromium's default 1280px window
    is the wide one (#266), whose take detail is a pane, not a sheet."""
    page.set_viewport_size({"width": 390, "height": 844})


def _assert_delete_is_last(sheet: Locator) -> None:
    """Delete take is the sheet's last element, below the Info facts."""
    assert sheet.locator("#takeCard > :last-child").get_attribute("id") == "takeDelete"
    facts = sheet.locator(".take-sheet-facts").bounding_box()
    assert sheet.locator("#takeDelete").bounding_box()["y"] >= facts["y"] + facts["height"]


def _text_route(sid: str):
    # One parameter: Playwright hands a second one the request.
    return lambda route: route.fulfill(json={"transcript": f"full text of {sid}"})


def _texts(page: Page, ids: list[str]) -> None:
    for sid in ids:
        page.route(
            f"**/api/sessions/{sid}/text",
            _text_route(sid),
        )


def test_latest_card_day_groups_select_mode_and_paging(
    authed_page: Page, base_url: str
) -> None:
    """History opens on the Latest take card (one-tap Copy of the newest
    take), then one-line rows under a heading per day. Select mode replaces
    the checkbox column: rows tick instead of copying, the bar copies oldest
    first, and leaving restores the rows. "Show older takes" extends the day
    it continues instead of repeating its heading."""
    _phone(authed_page)
    _mock_sessions(authed_page)
    _texts(authed_page, ["sess-00", "sess-02"])
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")

    latest = authed_page.locator("#latestCard")
    expect(latest).to_be_visible()
    expect(latest.locator("#latestText")).to_have_text("take number 0")
    # The generic "api" source names the transport, so it is not shown.
    expect(latest.locator("#latestMeta")).to_have_text("10 words · 0:27")
    with authed_page.expect_request("**/api/sessions/sess-00/text"):
        latest.locator("#latestCopy").click()

    rows = authed_page.locator("#historyGroups .take-row")
    expect(rows).to_have_count(_PAGE - 1)  # the newest is the card
    second = rows.first
    expect(second.locator(".take-time")).to_have_text(re.compile(r"^(19:15|0?7:15\s?PM)$"))
    expect(second.locator(".meta-text")).to_have_text("11 words · This app")
    expect(rows.nth(1).locator(".lang-chip")).to_have_text("ES")
    expect(rows.first.locator(".lang-chip")).to_have_count(0)

    load_more = authed_page.locator("#loadMoreHistory")
    expect(load_more).to_be_visible()  # has_more=true → button shown
    # The header line counts the list's own `total` (#261), not the pages shown.
    expect(authed_page.locator("#historyHeadLine")).to_have_text(
        re.compile(rf"^{_TOTAL} takes · kept \d+ days$")
    )
    heads = authed_page.locator("#historyGroups .day-head")
    expect(heads).to_have_count(3)  # days of takes 1-3, 4-7, 8-9
    surface(authed_page, "history.take-list")
    expect(authed_page.locator(".take-row .take-tick:visible")).to_have_count(0)

    # The vendored ghost tier draws Select; its 36px box keeps a 44px target.
    select = authed_page.locator("#selectTakes")
    expect(select).to_have_class(re.compile(r"\bbutton-ghost\b"))
    assert select.evaluate(
        """el => {
          el.scrollIntoView({ block: 'center' });
          const r = el.getBoundingClientRect();
          const x = r.left + r.width / 2;
          // 44px: 4 above and 4 below the 36px box.
          return r.width >= 44 && [r.top - 3.5, r.bottom + 3.5].every(
            (py) => document.elementFromPoint(x, py) === el);
        }"""
    ), "Select lost its 44px hit target"

    authed_page.click("#selectTakes")
    expect(authed_page.locator("#latestCard")).to_be_hidden()
    expect(rows).to_have_count(_PAGE)  # the newest is a row while selecting
    expect(authed_page.locator("#historyGroups .history-more")).to_have_count(0)
    rows.nth(0).locator(".history-main").click()
    rows.nth(2).locator(".history-main").click()
    expect(authed_page.locator("#selectCount")).to_have_text("2 takes · oldest first")
    expect(authed_page.locator("#historyHeadLine")).to_have_text("2 selected")
    surface(authed_page, "history.select-bar")

    fetched: list[str] = []
    authed_page.on(
        "request",
        lambda r: fetched.append(r.url.rsplit("/", 2)[-2]) if r.url.endswith("/text") else None,
    )
    authed_page.click("#copySelection")
    expect(authed_page.locator("#selectBar")).to_be_hidden()
    assert fetched == ["sess-02", "sess-00"], fetched  # oldest first
    expect(authed_page.locator("#latestCard")).to_be_visible()
    expect(rows).to_have_count(_PAGE - 1)

    authed_page.click("#selectTakes")
    authed_page.click("#selectCancel")
    expect(authed_page.locator("#selectBar")).to_be_hidden()
    expect(authed_page.locator("#historyGroups .history-more")).to_have_count(_PAGE - 1)

    load_more.click()
    expect(rows).to_have_count(_TOTAL - 1)  # second page appended
    expect(load_more).to_be_hidden()  # has_more=false → button hidden
    expect(heads).to_have_count(4)  # 8-11 is still one day: no repeated heading
    counts = [int(t) for t in heads.locator(".day-count").all_inner_texts()]
    assert counts == [3, 4, 4, 3], counts
    # Delete-all lives in Settings › History since #265, never beside Copy.
    expect(authed_page.locator("#paneHistory #cleanAll")).to_have_count(0)


def test_a_tap_on_a_take_opens_the_take_sheet(
    authed_page: Page, base_url: str
) -> None:
    """One tap on a take's text opens it, on a row and on the Latest card
    (#733): full text, player, the four numbers, the actions, the facts, and
    Delete last, which needs a second tap and never raises the browser's own
    confirm()."""
    _phone(authed_page)
    _mock_sessions(authed_page)
    full = "take number 0, and the rest of it that the preview cut"
    authed_page.route(
        "**/api/sessions/sess-00/text",
        lambda route: route.fulfill(json={"transcript": full}),
    )
    _texts(authed_page, ["sess-01"])
    native_dialogs: list[str] = []
    authed_page.on("dialog", lambda d: (native_dialogs.append(d.message), d.dismiss()))
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")

    rows = authed_page.locator("#historyGroups .take-row")
    sheet = authed_page.locator("#takeSheet")
    rows.first.locator(".history-main").click()
    expect(sheet.locator("#takeSheetText")).to_have_text("full text of sess-01")
    sheet.locator(".detail-close").click()

    authed_page.locator("#latestText").click()
    expect(sheet).to_be_visible()
    expect(sheet.locator("#takeSheetText")).to_have_text(full)
    expect(sheet.locator("#takeServedBy")).to_have_text("Speech Model A · Box One")
    expect(sheet.locator("#takeLength")).to_have_text("0:27")
    expect(sheet.locator("#takeWords")).to_have_text("12")
    expect(sheet.locator("#takeRecorded")).to_contain_text(re.compile(r"20:15|8:15\s?PM"))
    expect(sheet.locator("#takeSize")).to_have_text("2.29 MB")
    expect(sheet.locator("#takeSource")).to_have_text("api")  # verbatim in the sheet
    for control in ("#takeCopy", "#takeDelete"):
        expect(sheet.locator(control)).to_be_visible()
    # The destructive control is never the largest one in its dialog.
    heights = {
        c: sheet.locator(c).evaluate("el => el.getBoundingClientRect().height")
        for c in ("#takeCopy", "#takeDelete")
    }
    assert heights["#takeCopy"] >= heights["#takeDelete"] - 1
    _assert_delete_is_last(sheet)
    surface(authed_page, "history.take-sheet")

    # Plain HTTP: the sheet's Copy still takes the full text, and one the
    # browser refuses says so. Either toast shows inside the sheet, because the
    # page's own sits under the modal.
    authed_page.evaluate(PLAIN_HTTP)
    sheet.locator("#takeCopy").click()
    assert authed_page.evaluate("window.__copied") == full
    toast = sheet.locator(".sheet-toast")
    expect(toast).to_have_text("Copied (fallback)")
    authed_page.evaluate("document.execCommand = () => false")
    sheet.locator("#takeCopy").click()
    expect(toast).to_have_text(re.compile(r"^Couldn't copy"))
    assert toast.evaluate(
        """el => { const b = el.getBoundingClientRect();
          return el.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2)); }"""
    )
    expect(authed_page.get_by_text(re.compile(r"^Copied")).filter(visible=True)).to_have_count(0)

    delete = sheet.locator("#takeDelete")
    deletes: list[str] = []
    authed_page.on("request", lambda r: deletes.append(r.url) if r.method == "DELETE" else None)
    delete.click()
    expect(delete).to_have_text("Tap again to delete")
    assert deletes == []
    with authed_page.expect_request(lambda r: r.method == "DELETE" and r.url.endswith("/api/sessions/sess-00")):
        delete.click()
    expect(sheet).to_be_hidden()

    # An older take predates the stamp; closing disarms the delete row.
    rows.first.locator(".history-more").click()
    authed_page.get_by_role("menuitem", name="Open take").click()
    expect(sheet.locator("#takeServedBy")).to_have_text("Not recorded")
    sheet.locator("#takeMore").click()  # no audio left to redo
    expect(authed_page.get_by_role("menuitem")).to_have_text(["Keep this take"])
    authed_page.keyboard.press("Escape")
    expect(delete).to_have_text("Delete take")
    sheet.locator(".detail-close").click()
    expect(sheet).to_be_hidden()
    assert native_dialogs == []


# Stands in for the OS share sheet and the clipboard so a test reads what the
# menu handed them; ClipboardItem is dropped so the writeText path is the one
# taken.
_SHARE_AND_CLIPBOARD = """
window.__shared = [];
window.__copied = [];
navigator.share = async (data) => { window.__shared.push(data); };
navigator.canShare = () => true;
window.ClipboardItem = undefined;
Object.defineProperty(navigator, 'clipboard', {
  value: { writeText: async (t) => { window.__copied.push(t); } },
});
"""


def test_take_menu_shares_copies_markdown_and_arms_delete(
    authed_page: Page, base_url: str
) -> None:
    """The kebab menu acts on the take without opening it: Share text hands the
    full text to the OS share sheet, Copy as Markdown writes it as a bullet
    with continuation lines indented, and Delete opens the take with its own
    Delete already armed, so nothing is removed until the second tap. Every
    row carries a usage-track id."""
    _phone(authed_page)
    _mock_sessions(authed_page)
    authed_page.add_init_script(_SHARE_AND_CLIPBOARD)
    authed_page.route(
        "**/api/sessions/sess-00/text",
        lambda route: route.fulfill(json={"transcript": "first line\nsecond line"}),
    )
    _texts(authed_page, ["sess-01"])
    deletes: list[str] = []
    authed_page.on("request", lambda r: deletes.append(r.url) if r.method == "DELETE" else None)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")

    menu = authed_page.get_by_role("menu")
    items = menu.get_by_role("menuitem")
    authed_page.locator("#latestMore").click()
    expect(items).to_have_text([
        "Open take", "Copy", "Copy as Markdown", "Share text", "Share audio", "Download audio",
        "Keep this take", "Redo transcription", "Refresh", "Delete",
    ])
    tracks = items.evaluate_all("els => els.map(e => e.dataset.track)")
    assert tracks == [
        "history.menu-open", "history.menu-copy", "history.menu-copy-md",
        "history.menu-share", "history.menu-share-audio", "history.menu-download",
        "history.menu-keep", "history.menu-redo", "history.menu-refresh", "history.menu-delete",
    ]
    # Every row's glyph exists in the page's inline sprite: a name the sprite
    # lacks draws nothing and leaves the row's label out of line.
    unresolved = items.evaluate_all(
        """els => els.filter(e => {
          const use = e.querySelector('svg use');
          return !use || !document.querySelector(use.getAttribute('href'));
        }).map(e => e.textContent)"""
    )
    assert unresolved == [], unresolved

    items.filter(has_text="Share text").click()
    expect(menu).to_have_count(0)
    authed_page.wait_for_function("window.__shared.length === 1")
    assert authed_page.evaluate("window.__shared") == [{"text": "first line\nsecond line"}]

    authed_page.locator("#latestMore").click()
    items.filter(has_text="Copy as Markdown").click()
    authed_page.wait_for_function("window.__copied.length === 1")
    assert authed_page.evaluate("window.__copied") == ["- first line\n  second line"]

    # A refused copy says so, and the menu's own "Copied as Markdown" stays away.
    authed_page.evaluate(
        """() => { navigator.clipboard.writeText = async () => { throw new Error('refused'); };
          document.execCommand = () => false; }"""
    )
    authed_page.locator("#latestMore").click()
    items.filter(has_text="Copy as Markdown").click()
    expect(authed_page.locator("#toast")).to_have_text(re.compile(r"^Couldn't copy"))

    # On a short phone the armed button is still brought on screen.
    authed_page.set_viewport_size({"width": 375, "height": 600})
    authed_page.locator("#latestMore").click()
    items.filter(has_text="Delete").click()
    sheet = authed_page.locator("#takeSheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator("#takeDelete")).to_have_text("Tap again to delete")
    expect(sheet.locator("#takeDelete")).to_be_in_viewport(ratio=1)
    assert deletes == []
    with authed_page.expect_request(
        lambda r: r.method == "DELETE" and r.url.endswith("/api/sessions/sess-00")
    ):
        sheet.locator("#takeDelete").click()
    expect(sheet).to_be_hidden()


def test_open_take_plays_its_audio_and_shares_the_file(authed_page: Page, base_url: str) -> None:
    """The open take plays the recording and its Share audio hands that file
    to the share sheet; Keep from the menu shows in the open take, and a take
    past its audio window offers neither (#733)."""
    _phone(authed_page)
    _mock_sessions(authed_page)
    authed_page.add_init_script(_SHARE_AND_CLIPBOARD)
    _texts(authed_page, ["sess-00", "sess-01"])
    authed_page.route("**/api/sessions/sess-00/audio?*", lambda route: route.fulfill(
        body=b"not really audio", content_type="audio/mp4",
        headers={"content-disposition": 'attachment; filename="take-invented.m4a"'},
    ))
    authed_page.route("**/api/sessions/sess-00/kept", lambda route: route.fulfill(json={"kept": True}))
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")

    authed_page.locator("#latestMore").click()
    authed_page.get_by_role("menuitem", name="Keep this take").click()
    sheet = authed_page.locator("#takeSheet")
    authed_page.locator("#latestText").click()
    expect(sheet.locator("#takeKeptChip")).to_be_visible()
    sheet.locator("#takeMore").click()
    expect(authed_page.get_by_role("menuitem", name="Release this take")).to_be_visible()
    surface(authed_page, "history.take-sheet-menu")
    authed_page.keyboard.press("Escape")
    expect(sheet).to_be_visible()  # Escape closed the menu, not the sheet
    expect(sheet.locator("#takeAudio")).to_have_attribute("src", re.compile(r"^blob:"))
    sheet.locator("#takeShareAudio").click()
    authed_page.wait_for_function("window.__shared.length === 1")
    assert authed_page.evaluate(
        "window.__shared[0].files.map(f => [f.name, f.type, f.size])"
    ) == [["take-invented.m4a", "audio/mp4", 16]]
    sheet.locator(".detail-close").click()

    authed_page.locator("#historyGroups .take-row").first.locator(".history-main").click()
    expect(sheet.locator("#takePlayer")).to_be_hidden()
    expect(sheet.locator("#takeShareAudio")).to_be_hidden()
    expect(sheet.locator("#takeShareText")).to_be_visible()
    expect(sheet.locator("#takeSize")).to_have_text("Audio removed")


def test_a_two_source_take_plays_both_or_one_and_shares_the_recording(
    authed_page: Page, base_url: str
) -> None:
    """A mic-and-computer take offers Both, Mic and Computer under its player,
    each loading its own audio; Share audio still sends the recording, and a
    one-source take has no chooser (#742)."""
    _phone(authed_page)
    takes = [
        {**_take(0), "channels": ["mic", "computer"], "has_audio": True},
        {**_take(1), "has_audio": True},
    ]
    authed_page.route("**/api/sessions**", lambda route: route.fulfill(
        json={"sessions": takes, "total": 2, "has_more": False, "offset": 0, "limit": 10}))
    authed_page.add_init_script(_SHARE_AND_CLIPBOARD)
    _texts(authed_page, ["sess-00", "sess-01"])
    asked: list[str] = []

    # Audio the browser can decode, or the player retries with a WAV copy.
    clip = io.BytesIO()
    with wave.open(clip, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(bytes(1600))

    def _audio(route: Route) -> None:
        asked.append(route.request.url.split("/api/sessions/")[1])
        name = "listen.wav" if "/listen" in route.request.url else "recording.wav"
        route.fulfill(body=clip.getvalue(), content_type="audio/wav",
                      headers={"content-disposition": f'attachment; filename="{name}"'})

    for pattern in ("**/api/sessions/*/audio?*", "**/api/sessions/*/listen?*"):
        authed_page.route(pattern, _audio)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")
    authed_page.locator("#latestText").click()

    sheet = authed_page.locator("#takeSheet")
    sources = sheet.locator("#takeTracks .segmented-item")
    expect(sources).to_have_text(["Both", "Mic", "Computer"])
    expect(sources.nth(0)).to_have_attribute("aria-pressed", "true")
    expect(sheet.locator("#takeAudio")).to_have_attribute("src", re.compile(r"^blob:"))
    for name, path in (("Computer", "audio?format=wav&track=2"), ("Mic", "audio?format=wav&track=1")):
        with authed_page.expect_response(lambda r: r.url.endswith(path)):
            sheet.get_by_role("button", name=name, exact=True).click()
        expect(sheet.get_by_role("button", name=name, exact=True)).to_have_attribute(
            "aria-pressed", "true")
    sheet.locator("#takeShareAudio").click()
    authed_page.wait_for_function("window.__shared.length === 1")
    assert asked[0] == "sess-00/audio?format=original"
    # A browser that cannot decode the original also asks for its WAV copy.
    assert [u for u in asked if "track=" in u] == [
        "sess-00/audio?format=wav&track=2", "sess-00/audio?format=wav&track=1"]
    assert authed_page.evaluate("window.__shared[0].files.map(f => f.name)") == ["recording.wav"]
    actions = sheet.locator(".take-action").all()
    widths = {round(button.bounding_box()["width"]) for button in actions}
    assert len(actions) == 3 and len(widths) == 1, widths
    # The header's kebab and close keep separate tap targets.
    assert authed_page.evaluate("""() => {
      const edge = (s, side) => { const e = document.querySelector(s);
        return e.getBoundingClientRect()[side]
          + (side === 'left' ? 1 : -1) * (parseFloat(getComputedStyle(e, '::before')[side]) || 0); };
      return edge('#takeCard .detail-close', 'left') - edge('#takeMore', 'right');
    }""") >= 0
    surface(authed_page, "history.take-sheet")
    sheet.locator(".detail-close").click()

    authed_page.locator("#historyGroups .take-row").first.locator(".history-main").click()
    expect(sheet.locator("#takeTracks")).to_be_hidden()


def test_take_menu_hides_share_without_a_share_sheet(authed_page: Page, base_url: str) -> None:
    """A browser with no navigator.share (most desktops) gets no dead Share row."""
    _phone(authed_page)
    _mock_sessions(authed_page)
    authed_page.add_init_script("delete Navigator.prototype.share; delete navigator.share;")
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")
    authed_page.locator("#latestMore").click()
    expect(authed_page.get_by_role("menu").get_by_role("menuitem")).to_have_text(
        ["Open take", "Copy", "Copy as Markdown", "Download audio", "Keep this take",
         "Redo transcription", "Refresh", "Delete"]
    )


def test_take_menu_sends_to_task_os_when_turned_on(authed_page: Page, base_url: str) -> None:
    """With Send to task-os on, the menu gains the row: it carries its
    usage-track id and a sprite glyph, and a tap posts the take to the
    server's task-os route and confirms with a toast."""
    _phone(authed_page)
    _mock_sessions(authed_page)

    def _config_on(route: Route) -> None:
        if route.request.method != "GET":
            route.continue_()
            return
        body = route.fetch().json()
        body["task_os_enabled"] = True
        route.fulfill(json=body)

    authed_page.route("**/api/config", _config_on)
    sent: list[str] = []

    def _task_os(route: Route) -> None:
        sent.append(route.request.method)
        route.fulfill(json={"ok": True, "outcome": "created", "task_id": 1, "title": "x"})

    authed_page.route("**/api/sessions/sess-00/task-os", _task_os)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")
    authed_page.locator("#latestMore").click()

    row = authed_page.get_by_role("menu").get_by_role("menuitem", name="Send to task-os")
    expect(row).to_have_count(1)
    assert row.evaluate("e => e.dataset.track") == "history.menu-task-os"
    assert row.evaluate(
        "e => !!document.querySelector(e.querySelector('svg use').getAttribute('href'))"
    )
    row.click()
    expect(authed_page.locator("#toast")).to_contain_text("Sent to task-os")
    assert sent == ["POST"]


def test_empty_history_shows_the_empty_state(authed_page: Page, base_url: str) -> None:
    """No takes yet: the Latest card stays hidden and the vendored empty state
    says so, instead of a blank pane."""
    authed_page.route("**/api/sessions?*", lambda route: route.fulfill(json={
        "sessions": [], "total": 0, "has_more": False, "offset": 0, "limit": _PAGE,
    }))
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.click("#tabHistory")
    expect(authed_page.locator("#paneHistory .empty-state")).to_contain_text("No takes yet")
    expect(authed_page.locator("#latestCard")).to_be_hidden()
    surface(authed_page, "history.empty")


def test_redo_runs_in_the_language_chosen_in_the_take_sheet(
    authed_page: Page, base_url: str
) -> None:
    """The sheet's Language fact is a select preset to the take's language
    (#642): redoing with another one sends it, redoing with the preset sends
    no language so the server reuses the take's own. Record holds the one
    dictation language picker, so Settings no longer carries a second."""
    _phone(authed_page)
    _mock_sessions(authed_page)
    _texts(authed_page, ["sess-00", "sess-02"])
    redo_urls: list[str] = []

    def _redo(route: Route) -> None:
        redo_urls.append(route.request.url)
        route.fulfill(json={"session_id": "sess-02", "transcript": "texto rehecho", "language": "en"})

    authed_page.route("**/api/sessions/sess-02/retranscribe**", _redo)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    record_language = authed_page.locator("#paneRecord #languageSelect")
    expect(record_language).to_be_visible()
    expect(authed_page.locator("#settingsPanel #languageSelect")).to_have_count(0)
    authed_page.wait_for_function("document.getElementById('languageSelect').options.length > 1")

    authed_page.click("#tabHistory")
    rows = authed_page.locator("#historyGroups .take-row")
    sheet = authed_page.locator("#takeSheet")
    language = sheet.locator("#takeLanguage")

    def _open_sess_02() -> None:
        rows.nth(1).locator(".history-more").click()  # sess-02, the Spanish take
        authed_page.get_by_role("menuitem", name="Open take").click()
        expect(sheet).to_be_visible()

    _open_sess_02()
    expect(language).to_have_value("es")
    assert language.evaluate("el => getComputedStyle(el).textAlignLast") == "right"

    language.select_option("en")
    def _redo_from_menu() -> None:
        sheet.locator("#takeMore").click()
        authed_page.get_by_role("menuitem", name="Redo transcription").click()

    _redo_from_menu()
    expect(authed_page.locator("#toast")).to_have_text("Done")
    assert redo_urls[-1].endswith("/api/sessions/sess-02/retranscribe?language=en"), redo_urls

    _open_sess_02()
    expect(language).to_have_value("es")  # the sheet reads the take, not the last redo
    _redo_from_menu()
    expect(authed_page.locator("#toast")).to_have_text("Done")
    assert redo_urls[-1].endswith("/api/sessions/sess-02/retranscribe"), redo_urls
    surface(authed_page, "history.take-sheet")
