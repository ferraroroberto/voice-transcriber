# Testing

The repo ships a pytest suite covering the Python modules, the FastAPI
routes, the bearer-token middleware, and an end-to-end smoke test that
boots a real `uvicorn` process. The JS in `app/webapp/static/app.js`
has a tiny Vitest harness too (optional — only runs when Node.js is
installed) plus a Python parity port so the rule stays correct even on
Python-only machines.

## Install the test dependencies

```bat
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## Run the suite

```bat
:: Everything, including the slow smoke test (~7 s)
.venv\Scripts\python.exe -m pytest

:: Fast iteration — skip the uvicorn-boot smoke test (~2 s)
.venv\Scripts\python.exe -m pytest -m "not smoke"

:: One module at a time
.venv\Scripts\python.exe -m pytest tests\unit\transcription\test_polish.py -v
```

## Playwright browser smoke tests

A `pytest-playwright` suite under `tests/e2e/` catches SPA boot regressions (JS errors, empty `<select>`s, broken settings toggle, broken sign-in sheet) plus regression pins for past iPhone-only bugs (cache hygiene, background-finalize, ▶ Resume). Instance selection is guarded by the vendor-verbatim `tests/e2e/_e2e_live_guard.py` (adopted fleet-wide byte-identical): a bare `pytest tests/e2e` with the tray up **refuses to run** with a guard message rather than silently adopting it; with the tray down it boots its own disposable instance instead. Set `VT_E2E_LIVE=1` (`scripts/run-e2e.ps1` does) to explicitly *adopt* the live tray on `https://127.0.0.1:8443` for read-only smoke checks — this repo never kills it to satisfy the opt-in (`tray.bat --restart` owns that). Set `VT_E2E_BASE_URL` to point the suite at a different instance (bypasses the guard, since it's already an explicit choice of target).

Every test runs in **two engine projections**: Chromium-desktop and **WebKit + iPhone** (the iOS-Safari engine family, projected onto an `iPhone 15 Pro Max` viewport). Pin one engine for a faster loop with `--browser chromium`. The record-flow regression tests are marked `desktop_only`: they need Chromium's fake-media-stream flags and skip under the WebKit projection.

One-time setup:

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m playwright install chromium webkit
```

Then with the tray running (`tray.bat`):

```powershell
.\scripts\run-e2e.ps1
# or directly:
$env:VT_E2E_LIVE = "1"
& .\.venv\Scripts\python.exe -m pytest -m smoke -v tests/e2e
```

Without a tray, a bare run already boots its own disposable webapp on a free port (the live-tray port being free means nothing to adopt). `--e2e-autoboot` (or `VT_E2E_AUTOBOOT=1`) forces that same disposable path unconditionally, regardless of whether a tray is running — this is what the pre-ship gate uses, so it never touches a live tray.

### Keeping the e2e run off the loopback port pool

Every TCP connection a browser closes leaves its (ephemeral port, server port) pair in TIME_WAIT for minutes, and on Windows a `connect()` that lands on such a pair fails as `net::ERR_ADDRESS_IN_USE`, on whichever page loads next and unrelated to the diff. Three things keep the suite from adding to that, and none touches the machine's port range or `TcpTimedWaitDelay`:

- **One browser context per engine and worker.** The `authed_page` fixture opens its pages in a session-scoped `_shared_context` instead of a fresh context per test; a fresh context starts with an empty HTTP cache and closes its connection to the app on teardown. Isolation is kept by `_reset_context`, which clears the page's storage and routes and the context's cookies and permissions after every test. A test that needs its own context (different `browser_context_args`, say) builds one with `browser.new_context(...)` and closes it.
- **Keep-alive health polling.** `_wait_healthz` polls through one `requests.Session`, so the readiness check reuses a connection.
- **A named failure.** A failure whose text carries `ERR_ADDRESS_IN_USE` leads with `PORT POOL EXHAUSTED` and the run ends with a section of that name listing the affected tests (`tests/e2e/_port_pool.py`), so the gate output reads as a host-capacity problem, not a page defect: wait a few minutes and re-run.

To measure, sample `netstat -ano -p tcp` every 200 ms during the run and count the distinct new loopback TIME_WAIT pairs whose server port is the disposable app's. A serial full run leaves about 4 such pairs, down from about 20 with a fresh context per test; the host's other apps add their own ~3 pairs a second, so count only the app's port.

### The e2e timing record

The gate loads `tests/e2e/_progress_log.py` on its e2e run, which appends per-test START/DONE/FAILED lines, the routed tier and the exit status to `webapp/verify-progress.log` (`.fleet.toml [e2e] progress_log`, gitignored). The path is resolved against the **primary** checkout, so a run from a linked worktree outlives the worktree; the newest 20 runs are kept. `/e2e-audit` reads it for where the browser leg's time goes and for its red history. With two workers the START lines of different tests interleave; each DONE line still carries that test's own seconds. A bare `pytest tests/e2e` records nothing, nor does a run killed before the session ends, and a log that cannot be written prints `e2e timings NOT recorded` without changing the test result.

## Verifying changes before ship

For any change touching the webapp, run the pre-ship gate before declaring it done:

```powershell
C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1
```

It byte-compiles `app src tests`, runs the **static ratchet** (no new duplicate block, unused import/variable, ruff bugbear `B` or security `S` finding beyond `.static-ratchet-baseline.json`; needs Node for `npx jscpd`, and `ruff` from `requirements-dev.txt` in the `.venv`), runs the **docs ratchet** (`README.md` stays within 40 KiB and neither it nor `docs/**/*.md` gains a history marker, meaning an issue reference, a dated heading or a changelog heading, beyond `.docs-ratchet-baseline.json`; a doc states the present-tense why and leaves history to git, PRs and issues), runs the **structure ratchet** (shape `webapp-tray`, no `extra_roots`; no file past 1,000 lines, Python/JS function past 100 lines, or flat directory past 40 modules, and no `src` module importing `app`, beyond `.structure-ratchet-baseline.json`; a tracked root folder outside the declared shape fails too, never baselined), runs the **conventions ratchet** (no `no-window`, `logging-not-print` or `no-drive-path` rule gains a hit in any file beyond `.conventions-ratchet-baseline.json`; exit 3, a file that could not be parsed, fails as NOT CONFIRMED), runs the **comment ratchet** (no file gains an issue reference in a `.py`, `.js`, `.css` or `.ps1` comment beyond `.comment-ratchet-baseline.json`; exit 3, a file that could not be scanned, fails as NOT CONFIRMED), runs the **instruction ratchet** (no prompt-audit rule gains a violation in `CLAUDE.md` or `AGENTS.md`, and neither passes its size cap, beyond `.instruction-ratchet-baseline.json`; exit 3, a file that could not be read, fails as NOT CONFIRMED), runs the **doc references ratchet** (every repo path, `python -m` module, relative link and loopback port that `README.md`, `CLAUDE.md` and `docs/**/*.md` name resolves against the tracked tree and `.fleet.toml`, beyond `.doc-refs-ratchet-baseline.json`; the other services' ports are listed in `allow_refs`; exit 3, a doc that could not be read, fails as NOT CONFIRMED), runs the **dead code ratchet** (no function, class or method that no tracked Python file references by name, tests included, beyond `.dead-code-ratchet-baseline.json`; routes, dunders and test hooks are built-in entry points; exit 3, a Python file that could not be parsed, fails as NOT CONFIRMED), runs the **runtime write ratchet** (no tracked Python file gains a write target — `open` for writing, `Path.write_*`, `mkdir`, a log `FileHandler`, `sqlite3.connect`, a copy destination — resolving under a code folder, beyond `.runtime-write-ratchet-baseline.json`; exit 3, a new target it cannot resolve, fails as NOT CONFIRMED), runs the **usage track ratchet** (no control gains a missing or runtime-built `data-track`/`data-track-view` id, and the app keeps the vendored usage log started and mounted, beyond `.usage-track-ratchet-baseline.json`; `usage-log-wired` is never baselined; exit 3, a file that could not be read or closed, fails as NOT CONFIRMED), runs the **design lint ratchet** (where the design spec applies, a new design-system contract finding or a vendored UI file edited in the app fails beyond `.ratchets/design-lint.json`; exit 3 is not confirmed and fails ([design-lint-ratchet.md](ratchets/web/design-lint-ratchet.md))), runs the **UX surface ratchet** (every surface root carries a `data-surface` id with an entry in `docs/ux-surfaces.yaml`, no entry is orphaned or duplicated, the map renders, and the page `fleet_ratchets.ux_surface_map` generates from it is never committed, beyond `.ratchets/ux-surface.json`; exit 3, a file that could not be read or closed, fails as NOT CONFIRMED), runs the **request budget ratchet** (no file's count of fixed-rate browser polls that reach the server, polls under 2 s, unwatched server loops, directory scans in a request handler, default-pool work or a missing timing middleware rises above `.request-budget-ratchet-baseline.json`; exit 3, a file that could not be read or parsed, fails as NOT CONFIRMED), runs the **windows only ratchet** (no test that imports a Windows-only module, reads a Windows-only API or environment variable, or plants a Windows install lacks the `windows_only` marker, a platform `skipif` or a platform guard, beyond `.windows-only-ratchet-baseline.json`; the Mac nightly's unit leg excludes the marker; exit 3, a test module that could not be read or parsed, fails as NOT CONFIRMED), runs the **probe fake ratchet** (every process, port or listener probe module named in `.fleet.toml [probe_fake_ratchet]` has a test that fakes each platform's probe output, beyond `.ratchets/probe-fake.json`, and a branch that changes one changes a test that imports it; a diff touching a probe prints `MAC_NIGHTLY: unverified`, and the Mac nightly stays unverified until a green night; it diffs against `origin/main`; exit 3, git or a file that could not be read, fails as NOT CONFIRMED), runs the **install standard ratchet** (no installer module is missing or behind the scaffold's, `[install.migrate]` parses, and `docs/install.md` keeps its Install, Update and Migrate sections, beyond `.ratchets/install-standard.json`; exit 3, a piece that could not be checked, fails as NOT CONFIRMED), runs the **personal data ratchet** (no tracked file gains an absolute local path, a personal email, the owner's handle used as a value or a word from the machine-local term list beyond `.ratchets/personal-data.json`, kept at zero; `LICENSE` is excluded because it names the copyright holder by decision and the team copy drops it at publish; the output names file, line and rule, never the matched text; exit 3, which includes a missing term list, fails as NOT CONFIRMED), runs the **port host ratchet** (no script or code file gains a port literal, a LAN or tailnet host, or a local LLM hub address beyond `.ratchets/port-host.json`; the hub's address comes from `src/hub_endpoint.py`; exit 3, a file that could not be listed, read or parsed, fails as NOT CONFIRMED), runs the **clean tree ratchet** (a disposable webapp start on a free port with a scratch data folder, `scripts/clean_tree_smoke.py`, adds, changes or deletes no path `git status` lists beyond `.ratchets/clean-tree.json`; it asks no running service; exit 3, a tree or smoke that could not be observed, fails as NOT CONFIRMED), runs the **glossary ratchet** (no tracked file gains a word the fleet glossary or `GLOSSARY.md` lists under _Avoid_ beyond `.ratchets/glossary.json`, and no glossary entry is malformed; exit 3, a glossary or file that could not be read, fails as NOT CONFIRMED), runs the **security ratchet** (ruff's bandit codes, Semgrep with `the package's security_rules/` and pip-audit: a new High finding, or a new finding in a file the change touches, fails beyond `.ratchets/security.json`; a listed scanner that is missing or silent is exit 3, NOT CONFIRMED), runs the non-e2e pytest suite, then runs the Playwright e2e suite (Chromium + WebKit/iPhone) on **two workers** (`pytest-xdist`), each against its own **disposable webapp booted on a free port** and torn down. The e2e stage is **routed by the diff** (`scripts/e2e_route.py` over the `.fleet.toml [e2e]` rules): a docs- or backend-only diff skips it and prints the router's reason, a static asset runs the smoke target, one surface runs its slice, and anything the router cannot read (error, empty diff, unclassified path) runs the whole suite, and so does any run with `CI=true` set. The request-budget test is then rerun on WebKit unless the e2e leg's own report shows it ran there and passed — so a running tray on :8443 is left untouched, and a forgotten tray can't let a regression pass silently. Exits non-zero on the first failure; a green run ends with `✅ Ready to ship.`

The last stdout line of every run is `GATE-RESULT: PASS` or `GATE-RESULT: FAIL` (an unhandled terminating error is printed on stdout first). Never pipe the gate when its exit code matters, since `... | tail` reports `tail`'s status and turns a red run green; a caller that cannot avoid a pipe asserts on that line, and a run with no such line is not a pass.

**Design inventory.** Every surface an e2e test opens carries one `surface(page, "<tab>.<surface>")` call (the vendored `tests/e2e/_surface.py`, tracked as `surface_capture` in `.fleet.toml [vendored]`). It is a no-op on every normal run. `/design-review measure voice-transcriber --e2e` arms it on a disposable instance (`scripts/design_review_synthetic.py`, never the live tray) and measures each tagged surface in light and dark. A new overlay or state takes one `surface(...)` call in the test that opens it, placed after its assertions and directly in the test body (a call inside a helper does not select the test).

## Optional: JS tests via Vitest

```bat
npm install
npm test
```

Skipped automatically when Node.js isn't on `PATH` — the Python suite
still covers the same logic via the parity port in
`tests\unit\webapp\test_static_app_js.py`.

## What each file covers

| File | What it pins |
|------|--------------|
| `tests\webapp\test_webapp_config.py` | First-run defaults come from `webapp_config.sample.json` (not Python); regression guard that no model-name literal sneaks back into `src\settings\webapp_config.py`; `reload_if_changed` serves a file another process rewrote |
| `tests\unit\transcription\test_polish.py` | Hub client request shape, `<think>` stripping, error wrapping |
| `tests\unit\hub\test_hub_discovery.py` | Which hub polishes when none is named: `:8000` first, `:8020` when it is silent or not a hub, nothing sent when neither answers, a hub that goes away looked for again; a configured URL wins even when silent |
| `tests\unit\hub\test_hub_address.py` | The endpoints file moves transcription and polish, a saved address wins over it, a broken value reaches no hub, and setup asks the hub the file names |
| `tests\unit\hub\test_asr_choice.py` | The ASR choice setup takes from a faked hub (`hub`, `own`, `unknown`), then what follows it: nothing spawned on an empty port, transcription sent to that hub, and the checklist item run as declared |
| `tests\unit\transcription\test_polish_prompts.py` | Library load, dedupe, built-in fallback |
| `tests\unit\core\test_app_config.py` | 100-language Whisper map, ISO normalisation, validation |
| `tests\test_silence.py` | RMS dBFS gate (int16, float, 8-bit, stereo WAV) |
| `tests\test_gain.py` | Quiet-environment gain boost — amplitude math, int16 clipping, in-place WAV boost, fail-open on unsupported sample width |
| `tests\unit\audio\test_recording_pipeline.py` | `finalize_transcript` — the strip -> append-merge -> clipboard-copy tail shared by the tray and the tk window |
| `tests\unit\core\test_archive.py` | Dated session folders, hydrate, cleanup |
| `tests\unit\core\test_activity_log.py` | Persistent SQLite events log — record, read, count, prune-older-than |
| `tests\unit\core\test_analytics.py` | Today's usage summary — take count / wpm / time-saved, derived from the activity log |
| `tests\test_audio.py` | ffmpeg webm->wav transcode wrapper, incl. `CREATE_NO_WINDOW` on Windows and the PCM WAV no-ffmpeg passthrough |
| `tests\unit\install\test_ffmpeg_install.py` | ffmpeg is found in a faked WinGet links folder or Gyan package folder by the next look, with no restart; the checklist offers it as optional with the one install command, and its declared probe runs as a file |
| `tests\unit\tray\test_ffmpeg_menu.py` | The tray's ffmpeg items show only while ffmpeg is missing; Copy puts the install command on the clipboard, Check again hides them once it is found |
| `tests\unit\tray\test_tunnel_reconcile.py` | The tray's tunnel follows `webapp/tunnel_switch.json`: nothing starts while it is off, on starts one cloudflared, off stops it, a crash restarts while on, a refused start waits, and the saved URL file is cleared whenever the tunnel is off |
| `tests\unit\tray\test_tunnel_log.py` | The tunnel log is a size-rotated file with a few backups: the default limits, rotation while cloudflared output is pumped through, and no leak into the app's own log |
| `tests\unit\tray\test_tunnel_switch.py` | Only an unexpired `{"on": true}` in the switch file reads as on; a missing file, any other value or an `until` without a UTC offset is off |
| `tests\unit\webapp\test_server_log.py` | The tray-started web app's output goes to its own `server.log` |
| `tests\unit\webapp\test_event_loop.py` | Selector event-loop shim wiring + accept-loop resilience — root cause of the :8443 wedge |
| `tests\unit\core\test_probe_cache.py` | `ProbeCache` on a fake clock and a stuck probe — fresh/stale/too-old reads, a probe that has not answered is unknown (never up or down), one probe in flight at a time, a failing probe stays unknown |
| `tests\test_process_supervisor.py` | Shared adopt-or-spawn primitives — TCP probe, ownership ladder, spawn recipe, stop ladder, readiness poll, and a guard that neither manager calls `Popen` itself — composed by both `WhisperServerManager` and `WebappManager` |
| `tests\unit\probes\test_loopback_connect.py` | The two loopback connect probes (`is_port_in_use` and the headless tunnel launcher's) fed the Windows, macOS and Linux `connect_ex` codes: only 0 means a listener, the connect is bounded, and `0.0.0.0` is dialled as loopback |
| `tests\unit\probes\test_stop_pid.py` | The adopted-pid stop ladder fed faked `psutil` answers: terminate, kill after the grace period, a zombie or vanished pid as a no-op, a refused signal raised |
| `tests\unit\probes\test_port_owner.py` | `port_owner` fed each platform's listener scan: CUDA DLLs beside a Windows binary, a refused macOS system-wide scan, an IPv6 framework-Python listener, a Linux socket with no pid |
| `tests\unit\probes\test_adopted_pid.py` | Which process the whisper manager may stop (path case, symlinks, refused scans, reused pid, not listening) and what `describe` reports when memory cannot be read, per platform |
| `tests\unit\whisper_server\test_whisper_server_manager.py` | `WhisperServerManager` across process boundaries — `stop` / `logs` / `status` work off the PID file and log file a prior process left on disk, not in-memory state |
| `tests\unit\whisper_server\test_bind_default.py` | A spawned whisper-server listens on loopback unless the config says otherwise, both for an omitted `bind_host` and for the tracked `config/whisper_server.yaml` |
| `tests\unit\whisper_server\test_shared_port.py` | Who owns the shared ASR port — real fake listeners for a hub ASR backend, whisper.cpp, a non-ASR program and a silent one: adopt with engine and model, refuse without spawning, spawn our own on a free port, and the same facts in `/api/status` |
| `tests\unit\build_watch\test_no_self_reload.py` | No page script outside `_vendored/` calls `location.reload()`: a newer build is offered by the build-watch prompt, never reloaded by itself |
| `tests\unit\harness\test_e2e_live_guard.py` | Live-tray adoption guard — free-port autoboot vs. refuse-without-opt-in |
| `tests\unit\gate\test_gate_result.py` | The gate's last stdout line is `GATE-RESULT: PASS` or `GATE-RESULT: FAIL` on a pass, a failed stage, a missing `.venv` and an early terminating error (the verdict helper runs for real over captured stdout); exit codes stay 0 and 1 and every `exit` goes through the verdict |
| `tests\unit\install\test_install_declaration.py` | This app's `[install]` declaration run through the vendored installer with a fake runner: a fresh clone gets its ignored configs and a second run changes nothing, `-WhatIf` writes nothing, an existing `webapp_config.json` keeps its values and gains missing keys after a backup, a registry is never rewritten, and every file the installer creates or backs up is gitignored; every `[install.migrate]` copy path is gitignored and every declared secret is among the copied files; a migration carries the whisper server and model in `vendor/` |
| `tests\unit\install\test_install_password_check.py` | The checklist's sign-in password item, its declared probe run for real against a throwaway clone: a stored hash or the legacy `auth_password` reads `available`; no file, an empty or corrupt one, or one without a usable hash reads `off`; an unreadable one reads `unknown`; the probe answers without importing the `src` package's dependencies |
| `tests\unit\install\test_asset_download.py` | Both fetch scripts with the network faked: an empty, truncated, bad-CRC or non-zip whisper.cpp archive extracts nothing and the error names it; an empty model is removed, and one already on disk is downloaded again |
| `tests\unit\install\test_whisper_cpp_asset.py` | `scripts/install_whisper_cpp.py` over a recorded upstream release list: an assetless `releases/latest` is walked past, both CUDA naming schemes are matched, a CPU-only PC never gets a CUDA zip, the chosen release and archive layout are reported, and `--from` copies a working install but nothing from a broken one |
| `tests\unit\install\test_whisper_cpp_replace.py` | `scripts/install_whisper_cpp.py --force` over an existing install, with a fake archive nested under `Release/`: the server and DLLs are replaced, a DLL the download does not carry and a stranded `Release/` are removed, `models/` is kept; a download with no server, or a server in use, replaces nothing |
| `tests\unit\harness\test_progress_log.py` | The gate's e2e timing record: a child pytest in a throwaway linked worktree writes it into the primary checkout without changing the run's verdict, once per run with or without xdist workers, only the newest runs are kept, a missing `[e2e] progress_log` is named, and the gate loads the plugin |
| `tests\unit\harness\test_port_pool.py` | The e2e harness names a drained loopback port pool: a failure carrying `ERR_ADDRESS_IN_USE` is relabelled `PORT POOL EXHAUSTED` and listed in its own terminal-summary section, with or without xdist workers; an ordinary failure is not |
| `tests\unit\harness\test_gate_webkit_budget.py` | The gate skips its WebKit request-budget rerun only when the e2e leg's JUnit report holds a passing WebKit case: a narrowed, skipped, failed or unreadable report still runs it |
| `tests\unit\gate\test_e2e_route.py` | The gate's e2e-routing stage never narrows on a verdict it can't read — a failing or unreadable classifier runs the full suite with the reason spelled out; a readable `skip` or `full` verdict is honoured |
| `tests\unit\harness\test_e2e_spawn_isolation.py` | The e2e harness's spawned app writes activity/usage data only under the harness's own temp data root, never the real runtime-data folder; two xdist workers never get the same port or server log |
| `tests\unit\harness\test_log_isolation.py` | No log handler writes inside the checkout during a test run, so fixture sign-ins never reach the live `webapp/auth.log`; repeated setup keeps one handler |
| `tests\test_classify_e2e.py` | Anti-drift guard for this repo's `.fleet.toml` `[e2e]` table — representative paths land in the tier their rule intends |
| `tests\unit\gate\test_static_ratchet_gate.py` | The gate's static-ratchet (and conventions-ratchet) stage maps `fleet_ratchets.static_ratchet`'s exit codes — exit 3 (no `npx`/`ruff`, a timeout) fails as NOT CONFIRMED, never a pass or a skip |
| `tests\unit\gate\test_docs_ratchet_gate.py` | The gate's docs-ratchet stage maps `fleet_ratchets.docs_ratchet`'s exit codes the same way — exit 3 (could not read the docs) fails as NOT CONFIRMED |
| `tests\unit\ratchets\test_ratchet_stages.py` | The gate's comment / instruction / doc-refs / dead-code / probe-fake ratchet stages map their vendored scripts' exit codes the same way, and each stage is declared in `.fleet.toml` with its script vendored and its baseline committed |
| `tests\unit\repo\test_testing_doc_coverage.py` | This table itself — every tracked `tests\**\test_*.py` module has a row here |
| `tests\unit\ratchets\test_gate_doc_ratchet_coverage.py` | This section's own ratchet count — the gate paragraph names exactly as many `**<name> ratchet**` stages as `.fleet.toml` enables, so a dropped or forgotten stage fails loudly |
| `tests\unit\ratchets\test_sample_config_refs.py` | Every `scripts/...` path and `python -m` module named in a `config/*.sample.json` comment exists, so a fresh install never follows a dead command (the doc-refs ratchet does not scan JSON) |
| `tests\test_recorder.py` | PortAudio device hot-plug recovery — device-table refresh + retry-once on stream-open failure |
| `tests\unit\core\test_runtime_files.py` | `src\runtime_files.py` guarded writers refuse a path under a code folder and write anywhere else |
| `tests\unit\tray\test_single_instance.py` | Named-mutex primitive (`app/tray/single_instance.py`) — importable contract + in-process behaviour |
| `tests\unit\audio\test_vocabulary.py` | Per-language vocab prompts + hot-reload on mtime |
| `tests\unit\audio\test_snippets.py` | Word-boundary keyword expansion + hot-reload |
| `tests\unit\audio\test_speaker_label.py` | Strip fabricated leading speaker labels (titled + assistant-name family + blocklist) |
| `tests\unit\audio\test_disfluency.py` | Spoken filler-word strip — built-in list, elongations, punctuation/case repair, config override + hot-reload |
| `tests\unit\transcription\test_transcription_client.py` | whisper-server multipart shape, translate routing |
| `tests\unit\cli\test_cli_ensure_server.py` | `BaseCommand._ensure_server` honours the hub-first record gate — record/transcribe keep working when the hub is reachable even if the local whisper-server is down |
| `tests\unit\cli\test_cli_language.py` | `record` / `transcribe --language` accepts the full 100-language Whisper set (ISO code or English name), not just a legacy three-entry tuple |
| `tests\unit\cli\test_cli_record.py` | The CLI `record` command runs takes through `handle_take` — a silent take never reaches whisper, an audible one is transcribed and emitted |
| `tests\unit\cli\test_cli_server_cmd.py` | `server stop` exits 0 once the stop has run; `status` keeps mapping not-running to exit 1 |
| `tests\unit\core\test_secret_compare.py` | `secrets_equal` accepts non-ASCII text, and no code outside `src\web\secret_compare.py` calls `compare_digest` |
| `tests\webapp\test_webapp_api_basics.py` | `/healthz`, `/api/config` GET+POST, `/api/status` (and its `recheck_ffmpeg` re-probe), cache hygiene + build identity (`/` revalidated, every stamped `/static/*` asset immutable, `?v=<hash>` stamps match on-disk content, `/api/version` shape + `asset_hash` equals the `app.js` stamp) |
| `tests\webapp\test_webapp_status_responsiveness.py` | A stuck `/api/status` probe never holds up `/api/version`, `/api/analytics/summary`, `/api/config` or `/healthz` on the shared event loop, and reports the unanswered probe as `null` within its bounded wait |
| `tests\webapp\test_design_review_synthetic_isolation.py` | The design-review synthetic instance's spawn environment keeps the archive and the activity database inside its temp state dir, checked in a fresh interpreter |
| `tests\api\security\test_security_contract.py` | The remote-control contract: a redirect to the cloud metadata address is refused by `safe_outbound`, and a session event-stream ticket opens one connection, never two; the replay control carries a `security-contract-exempt` marker because the app has no webhook route, and `require_contract = true` makes the security ratchet fail if the file is emptied |
| `tests\unit\security\test_stream_tickets.py` | The single-use ticket store behind the event stream: one redemption, bound to its session and caller, expiry, a bounded count |
| `tests\webapp\test_webapp_api_auth.py` | Bearer-token middleware (loopback bypass, header only, a query token refused, exempt paths); the event-stream ticket route and its redemption; the security headers on every reply; `/api/login` lock-out on a fake clock (401s, then 429 with `Retry-After`, success after the wait, the PC never locked) and the guessing alert on a fake notifier (once per streak, no secrets in the text) |
| `tests\webapp\test_webapp_api_security.py` | The Settings password route `/api/security/password`: Not set until a hash is stored, the old plaintext value counting as set, a saved password accepted by `/api/login` with no restart, a too-short one refused and nothing stored, no echo of the password in any reply, a remote caller refused without the token and allowed with it |
| `tests\webapp\test_webapp_restart.py` | The build readout's `/api/restart` route: lists the one tray recipe, refuses a remote caller without the token and a cross-origin POST, refuses when the middleware is missing; never posts a same-origin restart; the startup update check runs when the app boots (never `not-started`) and Update automatically is off by default |
| `tests\webapp\test_root_launchers.py` | The launchers live in `scripts/`: the root holds none of them, `tray.bat`'s process match finds both the old and new spelling and launches `scripts\launcher.py`, each moved `.bat` finds the repo root, and the launcher prints a usage line for a bad command |
| `tests\test_access_guards.py` | Pre-publish request gates — `publish_refusal_reason` blocks cloudflared from spawning while `auth_token` is empty |
| `tests\webapp\test_webapp_api_activity.py` | `GET /api/activity` — persistent activity log API |
| `tests\webapp\test_webapp_api_analytics.py` | `GET /api/analytics/summary` — usage analytics API |
| `tests\webapp\test_webapp_api_polish.py` | `/api/polish-text`, `/api/save-text`, `_resolve_model`, `_preview` |
| `tests\webapp\test_webapp_api_sessions.py` | Session CRUD, polish-on-session, 404/400/424 paths |
| `tests\webapp\test_task_os.py` | Send to task-os: the payload (one-line title, full take in the description), the idempotency keys, loopback-only certificate skip and a distinct status and message for each failure; the route is refused while the setting is off, never hands the task-os URL to the client, sends the polished text once per take (a replay reports it as already there), 404s an unknown take and 503s when task-os is down |
| `tests\webapp\test_webapp_api_data_structure.py` | `GET /api/schema` behind Settings > Data structure: both databases listed with their tables and no row value or path, nothing written beside a database, one not yet written reads Unknown and is not created, and the bearer-token gate |
| `tests\webapp\test_webapp_api_usage.py` | The vendored usage log mounted in the webapp — events land in the app's own usage SQLite file behind the bearer-token gate |
| `tests\webapp\test_webapp_compression.py` | The stream-safe gzip middleware wiring — it's the outermost layer, and the session SSE feed still delivers its first chunk at once |
| `tests\webapp\test_webapp_finish_partial.py` | `POST /api/sessions/{id}/finish`'s rolling-partial shortcut — serves the worker's last partial instead of a final whisper pass, plus the served-by stamp it leaves; a translate or different-language request falls through to the real transcription path |
| `tests\webapp\test_webapp_finish_stop.py` | Stop returns at once — `/finish` wakes the preview worker out of its sleep, waits for a pass already running, and a stopped pass over out-of-date audio skips whisper |
| `tests\webapp\test_webapp_live_transcription.py` | The Settings Live transcription switch — saved as `partial_interval_seconds` (0 = off) and reported as `rolling_transcription_enabled`; off runs no partial worker loop and Stop transcribes the whole file; a mid-take flip leaves that take's worker alone |
| `tests\webapp\test_webapp_pcm_wav_no_ffmpeg.py` | A closed or open-ended 16 kHz mono PCM WAV take (upload, or streamed chunks then finish) transcribes with ffmpeg absent; a webm take still returns 503 |
| `tests\unit\repo\test_orphan_css.py` | Every class a first-party `styles*.css` selector names is used by the static HTML/JS or the Python emitting markup (an orphaned rule fails) |
| `tests\unit\webapp\test_no_bespoke_select.py` | Every `select` in the app's own pages is the vendored `select-native` or a `settings-group` row select, and no script builds one |
| `tests\unit\webapp\test_static_app_js.py` | `polishModelLabel` parity + source pins across the static/ JS module graph |
| `tests\unit\webapp\test_take_lifecycle.py` | The take lifecycle in `take.js`, run under Node: every legal move is taken and every other move is refused with one console error and no change; `state.mode` is written only by `take.js` and no reader compares it to a string. The recorder-level exits (self-stop, a throwing `MediaRecorder`, a failed session create, a denied mic) are the Vitest table in `app/webapp/static/__tests__/take.test.js` |
| `tests\webapp\test_webapp_event_language.py` | The `transcribed` event stores `payload.language` as an ISO code on both write paths (upload/finish and the rolling-partial shortcut) while the response and `meta.language` keep the requested spelling |
| `tests\webapp\test_webapp_take_duration.py` | A take's `duration_seconds` is derived from the transcoded WAV when the client omits it (upload, finish, and the rolling-partial shortcut), a client-reported value still wins, and an unreadable WAV leaves it NULL |
| `tests\webapp\test_webapp_smoke.py` | Real `uvicorn` boot, `/healthz` + `/api/config` over HTTP (marked `smoke`) |
| `tests\e2e\webapp\test_smoke.py` | Playwright browser-E2E, one test per first-screen flow (marked `smoke`; boots its own disposable instance by default, or adopts a live tray via `VT_E2E_LIVE=1`). Record pane: boots without JS errors, both Polish `<select>`s populate, no sign-in sheet for a signed-in device, the record circle and switch pills render, controls inherit the body font, the header toggles are unpainted glyphs, and the incognito chip and text areas draw the `control-border` token in light and dark. Settings > Security: the Password row reads Not set, the Set password sheet refuses a short or mismatched entry before any request and says when a good one applies (the route is stubbed). Text card: dictate, Polish (its success toast is neutral), switch views, Clear. Settings: each control saves its own field as it changes, a refused save reverts with an error toast (the only tinted, assertive one), Services/About, the delete-all and Polish-prompt sheets, Data structure (the rows, the sheet's list and diagram, and Copy Mermaid with no clipboard API, as on plain HTTP), and the text size steps scale the root font and survive a reload. Sign-in: a wrong password keeps the Esc-proof `<dialog>` open, the right one closes it |
| `tests\e2e\webapp\test_page_header.py` | Settings is never a tab: the nav lists only Record and History, every pane opens with the `home-head` row carrying the theme toggle and the Settings gear, the gear reaches Settings from any tab until a tab is chosen, and the build footer ends every tab clear of the phone pill's fade; each pane's context line names only exceptions and never wraps |
| `tests\e2e\test_history_pagination.py` | History on the phone layout: the Latest take card, day groups, Select mode (copies oldest first) and "Show older takes" driven by the server's `has_more` flag; a row tap fetches the take's text and the kebab's Open take shows the take sheet (two-tap Delete); the kebab's Share, Copy as Markdown and Delete (armed in the sheet) with their usage-track ids, and no Share row without a share sheet; with Send to task-os on, its row posts the take and confirms; the empty state |
| `tests\e2e\webapp\test_viewport.py` | The WebKit projection applies the `iPhone 15 Pro Max` viewport descriptor; on the Chromium desktop window the nav is a left rail, Record and History lay out side by side, both History kebabs open the row menu (Open take, Copy as Markdown, Refresh in place, Delete), the picked row's tint sits the card padding in from each border in light and dark, and below the breakpoint the panes stack |
| `tests\e2e\webapp\test_rendered_geometry.py` | Rendered geometry through the vendored `_geometry.py` on the 320/390/430/772px x light/dark matrix, walked on one page load: no horizontal overflow on Record, History or Settings; on the touch (WebKit) projection every visible control reaches 44px with no overlapping hit areas |
| `tests\e2e\recorder\test_background_finalize.py` | Backgrounding mid-record (`visibilitychange`) finalises the in-flight take instead of dropping it, then Continue this text restarts recording with the earlier transcript in place, and the resumed take is finalised by `pagehide` too (`desktop_only`) |
| `tests\e2e\recorder\test_mic_notice.py` | The recorder names the live input, draws the vendored waveform on the take's one stream (a single `getUserMedia`), warns when a muted input delivers no sound and clears it when sound returns; the warning names Remote Desktop for *Remote Audio* (`desktop_only`) |
| `tests\e2e\webapp\test_request_budget.py` | The main page keeps its request budget on a fake clock (on Chromium and the WebKit/iPhone projection; the gate's WebKit stage reruns it when the e2e leg did not prove the WebKit run): a visible minute within `[request_budget] visible_requests_per_minute` in `.fleet.toml`, a hidden minute with nothing but the usage log's one flush when the tab hides, and at most one catch-up read per path on return. A missing or unusable budget key raises `RequestBudgetUnknown` (reported as an error, never a pass). The vendored probe is `tests/e2e/budget/_request_budget.py` |
| `tests\e2e\recorder\test_start_failure.py` | Record survives a flaky connection: with the initial `/api/config` load and every `POST /api/sessions` aborted, the take still records, Stop shows the failure toast and `Failed — this take was not saved`, and the same button then starts a real take whose live partials still subscribe (`desktop_only`) |
| `tests\e2e\recorder\test_record_instant.py` | Recording starts before the server session exists: with `POST /api/sessions` held unanswered the take is recording and no chunk has left the browser; once released the held chunks arrive first, the take finishes, and the core logs one streamed `[dictation] timing` line (`desktop_only`) |

