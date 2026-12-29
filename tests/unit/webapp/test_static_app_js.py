"""Bridge tests for the static JS.

Vitest tests live in `app/webapp/static/__tests__/` but require Node.js.
On a Python-only CI box they're skipped — so this file pins the
behaviour from the Python side too:

1. **Source pins** — the JS file still contains the expected functions
   and key tokens. Catches accidental deletions or renames during
   refactors.
2. **Parity port** — a Python re-implementation of `polishModelLabel`
   is exercised against the same expected outputs the Vitest suite
   asserts. Whenever the JS rule changes (e.g. switch to camelCase),
   update BOTH the Vitest file and the Python port here.
"""

from __future__ import annotations

# Standard library imports
import json
import re
import shutil
import subprocess
from pathlib import Path

# Third-party imports
import pytest

from src.no_window import NO_WINDOW

STATIC_DIR = Path(__file__).resolve().parents[3] / "app" / "webapp" / "static"


# ---------------------------------------------------------------------------
# Source pins — fail loudly if the JS structure changes without warning.
# ---------------------------------------------------------------------------

@pytest.fixture
def app_js() -> str:
    """The full webapp JS source — every ES module under static/
    concatenated. ``app.js`` was split into focused modules (issue #15),
    so these source pins scan the whole module graph, not one file."""
    modules = sorted(p for p in STATIC_DIR.rglob("*.js") if not {"_vendored", "__tests__"} & set(p.parts))
    if not modules:
        pytest.skip("no JS modules found under static/")
    return "\n".join(m.read_text(encoding="utf-8") for m in modules)


class TestAppJsSourcePins:
    def test_polish_model_label_function_present(self, app_js: str):
        assert "function polishModelLabel" in app_js

    def test_label_function_uses_underscore_split(self, app_js: str):
        # The whole point of the refactor: split on '_', not look up
        # in a hardcoded map. If a future refactor swaps split() for a
        # map lookup, this assertion fires.
        match = re.search(
            r"function polishModelLabel\([^\)]*\)\s*\{(.*?)\}",
            app_js,
            re.DOTALL,
        )
        assert match is not None, "polishModelLabel body not found"
        body = match.group(1)
        assert ".split('_')" in body or '.split("_")' in body
        assert "toUpperCase" in body

    def test_background_finalize_wired(self, app_js: str):
        """Backgrounding the app mid-record must finalise the take rather
        than letting it die silently. Pins the function and its wiring
        into the visibilitychange / pagehide handlers (issue #12)."""
        assert "function finalizeForBackground" in app_js
        # The visibilitychange handler must call it when a recording is
        # in flight, and pagehide must make the same best-effort call.
        assert "finalizeForBackground();" in app_js, "the visibilitychange handler calls it"
        assert "finalizeForBackground({ leaving: true })" in app_js, (
            "pagehide says the page is leaving, which ends a computer-audio take too"
        )
        # The /finish request carries keepalive so it can outlive an iOS
        # page freeze when the take is finalised due to backgrounding.
        assert "keepalive: state.backgroundFinalized" in app_js

    def test_resume_button_wired(self, app_js: str):
        """The ▶ Resume button continues a background-finalised take by
        force-appending, regardless of the ➕ Append toggle (issue #14)."""
        assert "function resumeRecording" in app_js
        assert "function appendActive" in app_js
        assert "state.forceAppend" in app_js
        assert "showResumeButton" in app_js
        assert "hideResumeButton" in app_js

    def test_chunk_upload_retries_before_dropping(self, app_js: str):
        """A failed /chunk POST must be retried with backoff, not silently
        dropped — the first chunk carries the WebM header, so losing it
        makes the whole take unparseable by ffmpeg (issue #192)."""
        assert "CHUNK_RETRY_DELAYS_MS" in app_js
        match = re.search(
            r"function enqueueChunkUpload\([^\)]*\)\s*\{(.*?\n\})",
            app_js,
            re.DOTALL,
        )
        assert match is not None, "enqueueChunkUpload body not found"
        body = match.group(1)
        assert "CHUNK_RETRY_DELAYS_MS" in body
        # Exhausting every retry must flag the take and warn the user
        # rather than discarding the chunk with no trace.
        assert "state.hadDroppedChunk = true" in body
        assert "showToast(" in body

    def test_build_version_line_wired(self, app_js: str):
        """The SPA must fetch /api/version on boot and render it into the
        #buildInfo line so the loaded build is glanceable (issue #13)."""
        assert "function loadVersion" in app_js
        assert "loadVersion()" in app_js
        assert "/api/version" in app_js
        assert "buildInfo" in app_js

    def test_record_flow_self_identifies_source(self, app_js: str):
        """The webapp's record flow must tag its created sessions with
        source 'webapp' so History can tell UI-dictated takes apart from
        externally-sourced (session-API consumer) ones (issue #59)."""
        assert "source: 'webapp'" in app_js

    def test_history_names_the_source_in_plain_text(self, app_js: str):
        """History attributes each take to its source (issue #59) as plain
        meta text, hiding the transport-only "api" fallback on rows (#264)."""
        assert "rowSourceLabel(s.source)" in app_js
        assert "source-badge" not in app_js

    def test_served_by_lives_in_the_take_sheet(self, app_js: str, index_html: str):
        """Which STT backend/host served a take (issue #156) is the take
        sheet's Served by row (#261); the line under the record button that
        showed it for the last take only is gone (#262)."""
        assert "updateModelRoute" not in app_js
        assert 'id="modelRoute"' not in index_html
        assert 'id="takeServedBy"' in index_html
        assert "servedByLabel(s)" in app_js

    def test_save_transcript_preserves_icon_markup(self, app_js: str):
        """`onSaveTranscript` must swap `innerHTML`, not `textContent` — the
        idle label carries a leading `<svg>` sprite icon that `textContent`
        would delete permanently on the first Save (issue #178)."""
        match = re.search(
            r"function onSaveTranscript\([^\)]*\)\s*\{(.*?)\n\}",
            app_js,
            re.DOTALL,
        )
        assert match is not None, "onSaveTranscript body not found"
        body = match.group(1)
        assert "saveTranscript.innerHTML" in body
        assert "saveTranscript.textContent" not in body

    def test_password_prompt_uses_vendored_sign_in_with_existing_token_key(
        self, app_js: str
    ):
        """`promptForPassword` hands the sign-in to the vendored sheet (which
        shares one in-flight promise across re-entrant 401s) and stores the
        token under the app's existing key, so no device is signed out."""
        match = re.search(
            r"function promptForPassword\([^\)]*\)\s*\{(.*?)\n\}",
            app_js,
            re.DOTALL,
        )
        assert match is not None, "promptForPassword body not found"
        body = match.group(1)
        assert "requestSignIn(" in body
        assert "endpoint: '/api/login'" in body
        assert "localStorage.setItem(TOKEN_KEY, token)" in body
        assert "TOKEN_KEY = 'vt_auth_token'" in app_js

    def test_reset_guards_against_mid_recording_tap(self, app_js: str):
        """`onReset` must bail out unless the session is idle — otherwise a
        tap mid-recording nulls `state.sessionId` out from under the still-
        running MediaRecorder (issue #178)."""
        match = re.search(
            r"function onReset\([^\)]*\)\s*\{(.*?)\n\}",
            app_js,
            re.DOTALL,
        )
        assert match is not None, "onReset body not found"
        body = match.group(1)
        assert "!isTake('idle')" in body

    def test_no_hardcoded_alias_list_in_offline_fallback(self, app_js: str):
        """`applyConfigDefaults` should not hardcode the alias list — the
        offline fallback should be empty so the model list always comes
        from /api/config (which reads the JSON sample). The webapp
        team's earlier check-in had a hardcoded array here; this test
        guards against regressing to that shape."""
        # Find the applyConfigDefaults block.
        # applyConfigDefaults is a top-level export in config.js, so its
        # closing brace sits at column 0 (`\n}`).
        match = re.search(
            r"function applyConfigDefaults\([^\)]*\)\s*\{(.*?)\n\}",
            app_js,
            re.DOTALL,
        )
        assert match is not None, "applyConfigDefaults body not found"
        body = match.group(1)
        # No alias strings in the body. We allow them anywhere else in
        # app.js (e.g. in tests, comments) but not in this fallback.
        forbidden = ["claude_haiku", "claude_sonnet", "claude_opus",
                     "gemini_lite", "gemini_flash", "gemini_pro"]
        for token in forbidden:
            assert token not in body, (
                f"applyConfigDefaults must not hardcode {token!r} — "
                f"the offline fallback should be empty so the model "
                f"list always comes from the server."
            )


# ---------------------------------------------------------------------------
# Python parity port — runnable proof the rule is correct.
# ---------------------------------------------------------------------------

def polish_model_label_py(model_id) -> str:
    """Python mirror of the JS function in app.js. Keep in sync; the
    Vitest suite asserts the same expectations on the JS side."""
    text = str(model_id or "")
    parts = [seg for seg in text.split("_") if seg]
    return " ".join(seg[0].upper() + seg[1:] for seg in parts)


class TestPolishModelLabelParity:
    @pytest.mark.parametrize("inp,expected", [
        ("claude_haiku",  "Claude Haiku"),
        ("claude_sonnet", "Claude Sonnet"),
        ("claude_opus",   "Claude Opus"),
        ("gemini_lite",   "Gemini Lite"),
        ("gemini_flash",  "Gemini Flash"),
        ("gemini_pro",    "Gemini Pro"),
        ("gemini_2_flash", "Gemini 2 Flash"),
        ("brand_new_model", "Brand New Model"),
        ("whisper", "Whisper"),
        ("", ""),
        (None, ""),
        ("foo__bar", "Foo Bar"),
        ("_foo", "Foo"),
        ("foo_", "Foo"),
    ])
    def test_matches_vitest_expectations(self, inp, expected):
        assert polish_model_label_py(inp) == expected


# ---------------------------------------------------------------------------
# Button-emphasis contract (issue #190).
# ---------------------------------------------------------------------------

@pytest.fixture
def styles_css() -> str:
    return "\n".join(
        (STATIC_DIR / name).read_text(encoding="utf-8")
        for name in ("styles/styles.css", "styles/row-control.css", "styles/styles-views.css")
    )


@pytest.fixture
def index_html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


class TestHistoryButtonEmphasis:
    """History's Copy (the Latest take card's, or the Select
    bar's) is the scaffold's surface tier; the list foot is a quiet ghost and delete-all is never a peer of
    Copy (issues #190, #264, #265). The tiers are markup-level, so a rename or a
    stray tier regresses it silently."""

    def test_copy_is_the_surface_tier_and_the_foot_is_quiet(self, index_html: str):
        assert 'id="latestCopy" type="button" class="button-surface' in index_html
        assert 'id="copySelection" type="button" class="button-surface' in index_html
        foot = re.search(r'<div class="history-foot">(.*?)</div>', index_html, re.S)
        assert foot, "history-foot block not found"
        assert 'id="loadMoreHistory" type="button" class="button-ghost compact' in foot.group(1)
        assert 'id="refreshHistory"' not in index_html
        # Delete-all lives in Settings › History as the destructive tier.
        assert 'id="cleanAll"' not in foot.group(1)
        assert 'id="cleanAll" type="button" class="button-tint danger" aria-haspopup="dialog"' in index_html

    def test_history_row_is_tap_to_open_with_one_overflow(
        self, app_js: str, index_html: str
    ):
        """A take is an action-row (design.md): tapping the body opens it and
        one overflow button holds its actions. The row builds no per-row
        button strip; in the sheet Copy is the surface tier and Delete comes
        last, below the Info facts, as the outlined destructive button (unfilled at rest), confirmed
        by a second tap rather than the browser's confirm() (#213, #261, #281)."""
        assert "main.className = 'history-main';" in app_js
        assert "more.className = 'icon-button history-more';" in app_js
        assert "button-ghost compact history-copy" not in app_js
        assert "main.title = 'Copy" not in app_js
        assert "button-tint" not in app_js
        sheet = re.search(r'<dialog id="takeSheet".*?</dialog>', index_html, re.S)
        assert sheet, "takeSheet dialog not found"
        body = sheet.group(0)
        order = ['id="takeSheetText"', 'id="takeCopy"', 'id="takeSheetDownload"', 'id="takeLanguage"', 'id="takeServedBy"', 'id="takeDelete"']
        assert [body.index(i) for i in order] == sorted(body.index(i) for i in order)
        assert re.search(r'id="takeCopy"[^>]*class="button-primary ', body)
        assert body.count("button-primary") == 1
        assert re.search(r'id="takeDelete"[^>]*class="button-tint danger detail-save-btn"', body)
        assert "take-sheet-delete" not in body
        assert "confirm('Delete this take?')" not in app_js

    def test_source_badge_has_one_style_for_every_source(
        self, styles_css: str, app_js: str
    ):
        """The accent is reserved for the next action, so no source
        attribution badge competes with it."""
        assert "source-badge.external" not in styles_css
        assert "' external'" not in app_js

    def test_settings_apply_instantly_with_right_aligned_values(
        self, styles_css: str, app_js: str, index_html: str
    ):
        """Settings (#265): values read from the control's right edge, there
        is no Save button, and no browser confirm() remains anywhere."""
        assert 'class="settings-row-select"' in index_html
        assert "setting-pick" not in index_html
        assert 'id="saveSettings"' not in index_html
        assert "bindSettings()" in app_js
        assert "confirm(" not in app_js.replace("confirm()", "")

    def test_settings_pane_is_the_vendored_settings_group(
        self, styles_css: str, index_html: str
    ):
        """The groups, rows and trailing items come from the vendored
        settings-group component: the app's own stylesheets declare none of
        its rules, and the markup uses its classes."""
        assert "_vendored/surfaces/settings-group/settings-group.css" in index_html
        assert not re.search(r"\.settings-group(-title)?\s*[{,]", styles_css)
        assert not re.search(r"\.setting-(row|pick|number|glyph|value|label)", styles_css)
        assert "settings-group-title" not in index_html
        assert "avatar" not in index_html
        assert not re.search(r"class=\"[^\"]*setting-(row|label|pick|number|glyph|value)", index_html)

    def test_number_fields_have_no_prefix_sign(self, index_html: str):
        """A number field is the field and its unit after it, never a sign before it."""
        assert 'class="settings-row-unit">+<' not in index_html
        assert index_html.count('class="settings-row-input"') == 3
        assert 'type="number"' not in index_html

    def test_every_setting_row_control_ends_in_one_glyph(self, index_html: str):
        """On a settings surface a picker ends in chevron-down and a number in a pencil."""
        rows = re.findall(r'<label class="settings-row row-control">.*?</label>', index_html, re.S)
        assert len(rows) == 6
        for row in rows:
            glyph = "#i-chevron-down" if "<select" in row else "#i-pencil"
            assert re.findall(r'settings-row-chevron" aria-hidden="true"><use href="([^"]+)"', row) == [glyph]


# ---------------------------------------------------------------------------
# Neutral toast (issue #226, fleet COLOR-05).
# ---------------------------------------------------------------------------

class TestNeutralToast:
    """The toast is the vendored neutral frosted one: only an error tints.
    A local `.toast` rule or a `success` kind is how the green one returns."""

    def test_no_local_toast_rules_or_success_tint(self, styles_css: str):
        assert ".toast.success" not in styles_css
        assert not re.search(r"^\.toast\b", styles_css, re.MULTILINE)

    def test_show_toast_is_the_vendored_one_and_no_caller_passes_success(
        self, app_js: str
    ):
        assert "from './_vendored/surfaces/toast/toast.js'" in app_js
        assert "'success'" not in app_js


class TestElsHandlesExist:
    """Every `els.<name>` the app touches must be a key of state.js's `els`
    table. A handle left behind when its element moved (the level strip went
    to the vendored mic-notice) reads `undefined`, and the first property
    access throws inside a timer where no e2e test looks."""

    def test_every_els_reference_has_an_entry(self):
        state_src = (STATIC_DIR / "state.js").read_text(encoding="utf-8")
        table = re.search(
            r"export const els = \{(.*?)\n\};", state_src, re.DOTALL
        )
        assert table is not None, "els table not found in state.js"
        keys = set(re.findall(r"^\s*(\w+):", table.group(1), re.MULTILINE))
        assert keys, "els table parsed empty"

        missing: dict[str, list[str]] = {}
        for module in sorted(p for p in STATIC_DIR.rglob("*.js") if not {"_vendored", "__tests__"} & set(p.parts)):
            if module.name == "state.js":
                continue
            src = module.read_text(encoding="utf-8")
            for name in set(re.findall(r"\bels\.(\w+)", src)):
                if name not in keys:
                    missing.setdefault(module.name, []).append(name)
        assert not missing, f"els handles with no entry in state.js: {missing}"


class TestAutoStopSilenceLength:
    """Settings › Sound › Silence length must drive the VAD auto-stop
    trigger (#283). The control was renamed in #265 and the stale DOM
    lookup silently fell back to 1500 ms."""

    def test_level_reads_the_stored_value_not_a_dom_key(self):
        level = (STATIC_DIR / "record" / "level.js").read_text(encoding="utf-8")
        assert "silenceTriggerMs(state.config)" in level
        assert "autoStopSilenceMs" not in level

    def test_trigger_follows_the_stored_silence_length(self):
        node = shutil.which("node")
        if node is None:
            pytest.skip("Node.js not on PATH")
        script = (
            "import { silenceTriggerMs } from './record/vad.js';"
            "console.log(JSON.stringify(["
            "silenceTriggerMs({auto_stop_silence_ms: 3000}),"
            "silenceTriggerMs({auto_stop_silence_ms: 700}),"
            "silenceTriggerMs({}),"
            "silenceTriggerMs(null),"
            "silenceTriggerMs({auto_stop_silence_ms: 0})]));"
        )
        result = subprocess.run(
            [node, "--input-type=module", "-e", script],
            cwd=str(STATIC_DIR),
            capture_output=True,
            text=True,
            creationflags=NO_WINDOW,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == [3000, 700, 1500, 1500, 1500]


# ---------------------------------------------------------------------------
# Optional: actually run Vitest when Node is available.
# ---------------------------------------------------------------------------

class TestVitestSuite:
    def test_vitest_runs_if_node_present(self):
        """Best-effort: if Node + Vitest are installed, run the JS
        suite. Otherwise skip gracefully — Node isn't a hard
        dependency."""
        if shutil.which("node") is None or shutil.which("npx") is None:
            pytest.skip("Node.js not on PATH — install Node to run JS tests")
        node_modules = STATIC_DIR.parent.parent.parent / "node_modules" / "vitest"
        if not node_modules.exists():
            pytest.skip(
                "Vitest not installed — run `npm install` from repo root"
            )
        import subprocess
        result = subprocess.run(
            ["npx", "vitest", "run", "app/webapp/static/__tests__/"],
            cwd=str(STATIC_DIR.parent.parent.parent),
            capture_output=True,
            text=True,
            shell=True,  # npx on Windows needs cmd resolution
            creationflags=NO_WINDOW,
        )
        if result.returncode != 0:
            pytest.fail(
                f"Vitest failed:\nSTDOUT:\n{result.stdout}\n"
                f"STDERR:\n{result.stderr}"
            )
