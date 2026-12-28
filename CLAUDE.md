# Project Instructions

Canonical instructions for AI coding agents working in this repository. Claude Code reads this file directly as project memory. Other agents (Cursor, Codex, etc.) reach it via the one-line `AGENTS.md` pointer.

## This repository
Tray-resident local voice-to-text app powered by a bundled whisper.cpp server, with a global hotkey workflow.
See `README.md` for setup and usage; it indexes the topic docs under `docs/` (layout in `docs/layout.md`).

## Internal architecture
`docs/architecture.mmd` is a hand-authored Mermaid diagram of this repo's internal structure — key modules/scripts (launcher, CLI, tray, GUI, webapp, `src/` logic layer), data flow, external dependencies (whisper.cpp, local-llm-hub, Cloudflare); convention: `ferraroroberto/fleet-config#256`. Not crawlable, so **update it in the same PR as any material structural change** (new UI surface, router added or moved, `src/` module relocated).

**Design inventory (fleet-config#1383):** every surface an e2e test opens carries `surface(page, "<tab>.<surface>")` (vendored `tests/e2e/_surface.py`, `[vendored] surface_capture`; `[design.review] theme_storage_key` lets it flip this app's explicit theme). It is inert on every normal run. `/design-review measure voice-transcriber --e2e` arms it on the disposable instance `scripts/design_review_synthetic.py` boots (declared in `.fleet.toml [design.review.synthetic]`; the suite runs with `--e2e-autoboot` so the live-tray guard never fires) and keeps only the tests whose **own body** calls `surface(`. Put the call **after** the test's assertions: the capture flips the theme in place and a colour transition in flight reads as the other theme to a later computed-style assertion. Where both projections run, the first one to reach a surface wins (Chromium desktop).

**Surface map.** A visible change updates `docs/ux-surfaces.yaml` in the same PR; the test that opens a surface calls `surface(page, "<id>")` with that same id.

The pre-ship gate also runs the ratchets below: vendored scripts, rules in `.fleet.toml [<name>_ratchet]`, baseline `.ratchets/<name-with-hyphens>.json`. All run through `python -m scripts.<name>_ratchet_gate` except structure, install-standard, personal-data, port-host and clean-tree, which run the script directly. The rule, its exit codes and how to fix a hit are in `docs/<name>-ratchet.md`; fix at the source rather than baselining.

- `[static_ratchet]`: `docs/ratchets/code/static-ratchet.md`. Node is a prerequisite.
- `[comment_ratchet]`: `docs/ratchets/code/comment-ratchet.md`.
- `[docs_ratchet]`: `docs/ratchets/writing/docs-ratchet.md`.
- `[structure_ratchet]`: `docs/ratchets/code/structure-ratchet.md`. Shape `webapp-tray`, no `extra_roots`; where new code goes: `docs/layout.md`.
- `[instruction_ratchet]`: `docs/ratchets/writing/instruction-ratchet.md`.
- `[doc_refs_ratchet]`: `docs/ratchets/writing/doc-refs-ratchet.md`.
- `[dead_code_ratchet]`: `docs/ratchets/code/dead-code-ratchet.md`.
- `[conventions_ratchet]`: `docs/ratchets/code/conventions-ratchet.md`. Local: `must-use` holds a bare `requests` call to `src/pooled_http.py`, a hub request builds its client id with `src/hub/hub_client_id.py`; `secret-compare` and `git-wrapper` are off because the repo has no such helper.
- `[runtime_write_ratchet]`: `docs/ratchets/safety/runtime-write-ratchet.md`.
- `[usage_track_ratchet]`: `docs/ratchets/web/usage-track-ratchet.md`.
- `[ux_surface_ratchet]`: `docs/ratchets/web/ux-surface-ratchet.md`.
- `[design_lint_ratchet]`: `docs/ratchets/web/design-lint-ratchet.md`.
- `[request_budget_ratchet]`: `docs/ratchets/web/request-budget-ratchet.md`. Local: polls use the vendored `poll` helper and the middleware is the vendored `src/request_timing.py`.
- `[windows_only_ratchet]`: `docs/ratchets/testing/windows-only-ratchet.md`.
- `[probe_fake_ratchet]`: `docs/ratchets/testing/probe-fake-ratchet.md`. Per-platform fakes go in `tests/unit/probes/`; carry a `MAC_NIGHTLY: unverified` line into the finish report and PR body.
- `[port_host_ratchet]`: `docs/ratchets/machine/port-host-ratchet.md`. Ask the vendored `src/hub_endpoint.py` for a hub address, never write it.
- `[clean_tree_ratchet]`: `docs/ratchets/machine/clean-tree-ratchet.md`. Its smoke is `scripts/clean_tree_smoke.py`; keep it off every running service.
- `[install_standard_ratchet]`: `docs/ratchets/machine/install-standard-ratchet.md`.
- `[personal_data_ratchet]`: `docs/ratchets/safety/personal-data-ratchet.md`.
- `[glossary_ratchet]`: `docs/ratchets/writing/glossary-ratchet.md`.
- `[security_ratchet]`: `docs/ratchets/safety/security-ratchet.md`. semgrep, pip-audit and gitleaks are isolated tools on `PATH`.
- `[test_value_ratchet]`: `docs/ratchets/testing/test-value-ratchet.md`. Runs after the unit tests, `new-test-value` only; a new test module adds its `.ratchets/test-value.json` entry in the same change with `--update-baseline --allow-additions`.
Before declaring any webapp-touching change done, run the pre-ship gate:
`C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1`
(never bare `pwsh` — a 0-byte WindowsApps reparse stub that fails non-interactively).

**Restart and verify before hand-off:** the canonical restart is **`.\.venv\Scripts\python.exe -m src.restart_check restart --port 8443` (`./.venv/Scripts/python.exe` in Git Bash; same in every shell; run it in the foreground)** — it runs this checkout's `tray.bat --restart` by absolute path (kills the tray subtree, reclaims webapp port `:8443` by PID scoped to this repo's `.venv` (CommandLine-matched), then starts fresh) and exits non-zero unless a different process serves `HEAD`. Never type the bare `tray.bat --restart`: it is not found from any shell here (by hand only `.\tray.bat` in PowerShell, `./tray.bat` in Git Bash), and Git Bash `cmd.exe /c "tray.bat --restart"` exits 0 having restarted nothing. It deliberately does **not** touch `:8090`/`:8091` (whisper-server / translate-server, mutex-shared with `local-llm-hub`). Don't hand-roll the kill (misses an orphaned port holder). By-hand fallback only: kill the process listening on `:8443` (`Get-NetTCPConnection -LocalPort 8443`) — never a blanket `pythonw`/`python` kill (sister apps and the shared whisper/translate servers must survive) — then relaunch via `tray.bat`. **Confirm the new build is live** via `GET http://127.0.0.1:8443/api/version` (`git_sha` should match `HEAD`) or `GET /healthz`; don't leave a stale process serving.

## UX surface
*The design-conformance gate the `/issue-{start,finish,yolo}` skills read (convention: `project-scaffolding#83`). This is a live, parseable block — the product is the FastAPI + static PWA under `app/webapp/`.*

- design spec applies: yes        # `no` would make the gate a permanent no-op; this repo serves a real PWA
- paths:
  - app/webapp/static/**/*.css
  - app/webapp/static/**/*.{js,html}
- key views:                      # single tabbed SPA served at `/`
  - /          (Record · History bottom-tab panes + Settings from the header gear, vendored fleet nav)

## CI expectations

- **The Mac nightly is the one CI; this repo has no hosted workflow.** project-scaffolding's `nightly-mac` reads `[ci.nightly]` in `.fleet.toml` and checks `main` from a fresh `.venv`, when it has moved since the last green night and every Sunday. A PR or a push starts no run, so `/issue-finish` has none to wait on.
- **Advisory, not a merge gate:** the local gate (`scripts/verify-before-ship.ps1`) is the per-change contract. A red night opens a `main's nightly gate is red` issue here, which the next green night closes.
- It runs the unit suite, the WebKit/iPhone e2e leg and an iOS Simulator smoke of `/`. Tests that skip off Windows or carry `windows_only`, the Chromium projection and the ratchets run only in the local gate.

## Naming

Before naming anything, read the fleet glossary (`docs/fleet-glossary.md`) and this repo's `GLOSSARY.md`. The glossary ratchet (`fleet_ratchets.glossary_ratchet`) in the gate fails a new use of a word either lists under _Avoid_.
