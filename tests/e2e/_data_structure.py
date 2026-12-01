"""Settings > Data structure, walked inside the Settings test.

The viewer's own behaviour is proven in project-scaffolding; this proves the
app's wiring against the disposable instance's real ``/api/schema``: the rows,
the sheet inside the app's page, its list and diagram, and Copy Mermaid on a
plain-HTTP page, where the clipboard API is absent and the sheet is modal.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

# A plain-HTTP page has no clipboard API, so the copy goes through a selected
# textarea. The copy event says what was really taken: nothing when the
# textarea sits outside the open modal, where it cannot take focus.
_PLAIN_HTTP = """() => {
  Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
  window.__copied = '';
  document.addEventListener('copy', () => {
    window.__copied = (document.activeElement && document.activeElement.value) || '';
  });
}"""


def _inside_the_screen(page: Page, selector: str) -> None:
    box, size = page.locator(selector).bounding_box(), page.viewport_size
    assert box and size
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"], (selector, box, size)
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"], (selector, box, size)


def walk_data_structure(page: Page) -> None:
    """Settings must be open. Leaves it open, with the sheet closed."""
    rows = page.locator("#dataStructure .data-structure-row")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("Activity log")
    expect(rows.first).to_contain_text("1 table")
    expect(rows.last).to_contain_text("Usage log")
    rows.first.scroll_into_view_if_needed()
    surface(page, "settings.data-structure")

    rows.first.click()
    sheet = page.locator(".data-structure-sheet")
    expect(sheet.locator('.schema-row[data-table="events"]')).to_be_visible()
    page.evaluate(_PLAIN_HTTP)
    sheet.locator(".schema-copy").click()
    expect(sheet.locator(".schema-status")).to_have_text("Mermaid copied")
    copied = page.evaluate("window.__copied")
    assert copied.startswith("erDiagram") and "events" in copied, repr(copied[:80])

    sheet.locator('[data-view="diagram"]').click()
    expect(sheet.locator(".schema-box")).to_have_count(1)
    for part in (".data-structure-sheet", ".data-structure-sheet .schema-close", ".data-structure-sheet .schema-done"):
        _inside_the_screen(page, part)
    assert sheet.locator(".schema-body").evaluate("b => b.scrollWidth <= b.clientWidth")
    surface(page, "settings.data-structure-sheet")
    sheet.locator(".schema-done").click()
    expect(sheet).to_be_hidden()
