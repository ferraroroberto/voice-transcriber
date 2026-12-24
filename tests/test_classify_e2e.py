"""Anti-drift guard for this repo's `.fleet.toml` `[e2e]` table.

Loads the real `.fleet.toml` and asserts representative paths land in the
tier their rule intends — an edit that silently under-routes a real e2e
surface fails here. Mechanism + fail-safe behavior are covered by
project-scaffolding's own `tests/test_classify_e2e.py`; this file only
guards this repo's declared rules.
"""

from __future__ import annotations

from pathlib import Path

from scripts.classify_e2e import classify, load_config

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_FLEET_TOML = REPO_ROOT / ".fleet.toml"


def test_real_fleet_toml_declares_usable_e2e_table() -> None:
    cfg = load_config(REAL_FLEET_TOML)
    assert cfg.source == "declared", (
        "this repo's .fleet.toml must declare a usable [e2e] table"
    )
    assert cfg.rules, "at least one [[e2e.rule]] must be declared"


def test_real_rules_route_representative_paths() -> None:
    cfg = load_config(REAL_FLEET_TOML)

    def tier(*paths: str) -> str:
        return classify(list(paths), cfg).tier

    # The webapp (routers + static css/js/html) -> full.
    assert tier("app/webapp/routers/activity.py") == "full"
    assert tier("app/webapp/static/app.js") == "full"
    assert tier("app/webapp/static/styles/styles.css") == "full"
    assert tier("app/webapp/static/index.html") == "full"

    # The e2e suite itself + its boot conftest -> full.
    assert tier("tests/e2e/webapp/test_smoke.py") == "surface"
    assert tier("tests/e2e/conftest.py") == "full"

    # Inert static assets -> static.
    assert tier("app/webapp/static/icons/icon-192.png") == "static"
    assert tier("app/webapp/static/icons/favicon.ico") == "static"

    # Tray/GUI, CLI, shared logic, tests, docs, markdown -> skip.
    assert tier("app/tray/service_supervisor.py") == "skip"
    # ...except the lock primitive the webapp manager imports -> full.
    assert tier("app/tray/single_instance.py") == "full"
    assert tier("app/cli/main.py") == "skip"
    assert tier("src/settings/app_config.py") == "skip"
    assert tier("tests/unit/core/test_app_config.py") == "skip"
    assert tier("tests/fixtures/whisper_cpp_releases.json") == "skip"
    assert tier("scripts/gen_token.py") == "skip"
    assert tier("docs/architecture.mmd") == "skip"
    assert tier("README.md") == "skip"
    assert tier(".ignore") == "skip"
    assert tier("LICENSE") == "skip"
    # ...except the root conftest, which the browser suite loads too -> full.
    assert tier("tests/conftest.py") == "full"

    # Vendored component READMEs are docs -> skip, but riding with the
    # component's own css/js they still force full (#216).
    assert tier("app/webapp/static/_vendored/shell/nav/README.md") == "skip"
    assert tier(
        "app/webapp/static/_vendored/shell/nav/nav-tabs.css",
        "app/webapp/static/_vendored/shell/nav/README.md",
    ) == "full"

    # Mixed real diff (gui + webapp) -> full.
    assert tier("app/tray/service_supervisor.py", "app/webapp/static/app.js") == "full"


def test_ratchet_baseline_routes_to_skip() -> None:
    cfg = load_config(REAL_FLEET_TOML)
    assert classify([".ratchets/static.json"], cfg).tier == "skip"
    assert classify([".ratchets/docs.json"], cfg).tier == "skip"
    assert classify([".ratchets/conventions.json"], cfg).tier == "skip"
    assert classify([".ratchets/comment.json"], cfg).tier == "skip"
    assert classify([".ratchets/instruction.json"], cfg).tier == "skip"
    assert classify([".ratchets/doc-refs.json"], cfg).tier == "skip"
    assert classify([".ratchets/dead-code.json"], cfg).tier == "skip"
    # The whole folder, so a newly enabled ratchet needs no routing rule of its own.
    for name in ("personal-data", "glossary", "probe-fake", "windows-only", "not-yet-enabled"):
        assert classify([f".ratchets/{name}.json"], cfg).tier == "skip", name
    # A baseline riding with app code is still routed by the app code.
    mixed = [".ratchets/glossary.json", "app/webapp/static/app.js"]
    assert classify(mixed, cfg).tier == "full"
