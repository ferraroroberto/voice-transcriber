"""Every dropdown the app draws itself is a fleet one.

Two shapes are allowed: the vendored ``select-native``, and the borderless row
select the vendored ``settings-group`` defines, inside its ``label.settings-row``.
``_vendored/`` is skipped: those bytes are held by the design lint ratchet.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Tuple

_STATIC = Path(__file__).resolve().parents[3] / "app" / "webapp" / "static"
# A select built in script carries no markup to check, so it is refused outright.
_SCRIPTED_SELECT = re.compile(r"""createElement\(\s*['"`]select['"`]|<select\b""", re.I)


class _SelectScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.bespoke: List[Tuple[int, str]] = []
        self._in_settings_row = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str]]) -> None:
        named = dict(attrs)
        classes = set((named.get("class") or "").split())
        if tag == "label":
            self._in_settings_row = "settings-row" in classes
        if tag != "select" or "select-native" in classes:
            return
        if self._in_settings_row and "settings-row-select" in classes:
            return
        self.bespoke.append((self.getpos()[0], named.get("id") or "(no id)"))

    def handle_endtag(self, tag: str) -> None:
        if tag == "label":
            self._in_settings_row = False


def _app_files(pattern: str) -> List[Path]:
    return [p for p in sorted(_STATIC.rglob(pattern)) if "_vendored" not in p.parts]


def _bespoke_in_markup(markup: str) -> List[Tuple[int, str]]:
    scan = _SelectScan()
    scan.feed(markup)
    return scan.bespoke


def test_the_scan_tells_bespoke_from_fleet_selects() -> None:
    markup = (
        '<select id="a" class="select-native wide"></select>\n'
        '<label class="settings-row"><select id="b" class="settings-row-select"></select></label>\n'
        '<label class="mode-item"><select id="c"></select></label>\n'
        '<select id="d" class="settings-row-select"></select>\n'
    )
    assert _bespoke_in_markup(markup) == [(3, "c"), (4, "d")]


def test_no_bespoke_select_in_the_app() -> None:
    pages = _app_files("*.html")
    assert pages, f"no page found under {_STATIC}"
    hits = [
        f"{page.name}:{line} {ident}"
        for page in pages
        for line, ident in _bespoke_in_markup(page.read_text(encoding="utf-8"))
    ]
    hits += [
        f"{script.name}: builds a select in script"
        for script in _app_files("*.js")
        if _SCRIPTED_SELECT.search(script.read_text(encoding="utf-8"))
    ]
    assert not hits, (
        "bespoke select; use class=\"select-native\" (_vendored/controls/select-native), "
        f"or a settings-group row: {hits}"
    )
