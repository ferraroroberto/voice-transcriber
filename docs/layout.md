# Repository layout

The repo follows the monorepo's `src/` (logic) + `app/` (UI surfaces) split — same convention used by `local-llm-hub` and other local apps. Its shape is `webapp-tray` (declared in `.fleet.toml`); the canonical tree and the placement rules for new code are in project-scaffolding's `docs/repo-layout.md`, and the structure ratchet holds this repo to them. The exceptions are listed at the end.

```
voice-transcriber/
├── setup.bat                      # runs src/installer.py (venv, deps, configs, whisper.cpp + model, checklist)
├── tray.bat                       # default daily launcher (boots whisper + webapp + Cloudflare tunnel)
├── requirements.txt
├── .gitignore
├── src/                           # ── LOGIC layer (no UI imports) ──
│   ├── app_config.py              # AppConfig loader
│   ├── recorder.py                # sounddevice capture
│   ├── transcription_client.py    # HTTP → whisper server
│   ├── diagnostics.py             # log ring + port-owner introspection
│   ├── polish.py                  # local-llm-hub client (system-prompt-driven polish)
│   ├── hub_endpoint.py            # vendored: where the local LLM hub is (saved setting, variable, ~/.fleet/endpoints.toml, detection, default)
│   ├── hub_client_id.py           # the X-Client-Id header every hub request carries, one id per feature
│   ├── hub_asr.py                 # setup's question to the hub: does it serve speech recognition on this PC
│   ├── asr_choice.py              # the recorded answer (config/asr_choice.json); stdlib-only, also the checklist probe
│   ├── asset_check.py             # refuses a missing, empty or corrupt download before the fetch scripts open it
│   ├── polish_prompts.py          # loader for the polish-style library
│   ├── archive.py                 # dated session folders + audio/text retention cleanup
│   ├── activity_log.py            # SQLite events log, 365-day retention
│   ├── analytics.py               # today's take count / wpm / time-saved
│   ├── usage_log.py               # vendored: local view/tap usage log (router + SQLite)
│   ├── schema_routes.py           # vendored: reads a SQLite file's tables and links, never a row
│   ├── request_timing.py          # vendored: Server-Timing middleware and timed named pools (not yet wired in)
│   ├── login_lockout.py           # vendored: per-client password lock-out + guessing alert
│   ├── security_routes.py         # vendored: GET/POST /api/security/password, the Settings Set password sheet's route
│   ├── stream_tickets.py          # single-use, short-lived tickets that open the session event stream (EventSource sends no header)
│   ├── safe_outbound.py           # vendored: SSRF-safe outbound fetch (the installer's download goes through it)
│   ├── webhook_replay.py          # vendored: webhook replay guard (this app has no webhook route)
│   ├── ps_script.py               # vendored: starts a PowerShell script under any execution policy; tray.bat uses it
│   ├── installer.py               # vendored: the clone-and-setup installer setup.bat runs (stdlib only; docs/install.md)
│   ├── installer_migrate.py       # vendored: setup.bat -MigrateFrom (copy, install, start, verify)
│   ├── installer_declaration.py   # vendored: reads [install.endpoint] and [install.migrate] from .fleet.toml
│   ├── installer_inplace.py       # vendored: setup.bat -Replace / -InPlace (stop, rename to a backup, swap in a fresh clone, migrate)
│   ├── ports_scan.py              # vendored: who listens on a TCP port; a failed or partial scan is unknown, never free
│   ├── notify/                    # vendored: Telegram notifier (the guessing alert's transport)
│   ├── webapp_config.py           # typed loader for config/webapp_config.json
│   ├── vocabulary.py              # per-language vocab prompts + hot-reload
│   ├── snippets.py                # word-boundary keyword expansion + hot-reload
│   ├── silence.py                 # RMS dBFS gate
│   ├── gain.py                    # quiet-env gain boost — post-silence-gate
│   ├── speaker_label.py           # strip fabricated leading speaker labels
│   ├── disfluency.py              # strip spoken filler words (uh/um) + hot-reload
│   ├── static_versioning.py       # content-hash asset URLs (JS: whole import graph)
│   ├── recording_pipeline.py      # silence-gate -> gain-boost -> transcribe
│   ├── hot_reload_json.py         # shared mtime-cached JSON loader
│   ├── inject.py                  # clipboard + caret paste
│   ├── mic_glyph.py               # runtime state-tinted tray renderer
│   ├── tunnel.py                  # cloudflared spawn/persist/stop, rotated tunnel log
│   ├── tunnel_switch.py           # whether the tunnel is switched on (webapp/tunnel_switch.json)
│   ├── ffmpeg_tool.py             # finds ffmpeg (PATH, vendor/, winget folders); the one install command; the installer's probe
│   ├── probe_cache.py             # background-refreshed cache for slow reachability probes (/api/status)
│   ├── process_supervisor.py      # shared adopt-or-spawn primitives: ownership ladder, spawn recipe, stop, readiness (whisper + webapp managers)
│   └── whisper_server/
│       ├── manager.py             # spawn / kill / health / PID / describe
│       └── identity.py            # what holds the ASR port: speech recognition, something else, or unconfirmed
├── app/                           # ── UI surfaces ──
│   ├── cli/
│   │   ├── main.py                # argparse dispatcher
│   │   └── commands/              # record, transcribe, gui, tray, server
│   ├── tray/                      # desktop surface: tray icon + the tkinter window it hosts
│   │   ├── tray.py                # pystray icon/menu, event pump, record->transcribe->notify
│   │   ├── hotkey_controller.py   # PTT tap/hold state machine, pynput listener
│   │   ├── service_supervisor.py  # whisper-server + webapp + cloudflared lifecycles
│   │   ├── single_instance.py     # Windows mutex — one tray at a time
│   │   ├── app.py                 # tkinter main window: composition + window lifecycle
│   │   ├── server_panel.py        # status traffic light, model line, start/stop
│   │   ├── transcript_panel.py    # last-transcription box, Copy/Reset/Append
│   │   ├── polish_panel.py        # polish row: style/model pickers, polished text
│   │   ├── recording_popup.py     # compact VU popup
│   │   └── diagnostics_window.py
│   └── webapp/                    # FastAPI mobile-first web UI
│       ├── server.py              # wiring: create_app(), lifespan, static mount
│       ├── manager.py             # adopt-or-spawn for uvicorn (used by tray)
│       ├── middleware.py          # bearer-token auth, loopback bypass, event-stream ticket redeem
│       ├── security_headers.py    # X-Frame-Options, nosniff and Referrer-Policy on every reply
│       ├── audio.py               # ffmpeg webm->wav transcode (PCM WAV copied as-is); locating it is src/ffmpeg_tool.py
│       ├── partial_worker.py      # rolling ~2s partial transcription
│       ├── event_loop.py          # selector event-loop shim (Windows :8443 wedge fix)
│       ├── routers/               # sessions · auth · config · misc · activity · analytics · data_structure
│       │   └── _helpers.py        # shared router helpers
│       └── static/
│           ├── index.html         # tabbed SPA (Record · History; Settings opens from the header gear), big-button mobile-first
│           ├── app.js             # module wiring / boot sequence
│           ├── take.js            # the take lifecycle: states, legal moves, transition(), isTake()
│           ├── recorder.js        # the app's side of a take: session, chunk upload, finish; drives the take lifecycle on the vendored recorder core
│           ├── level.js           # VAD auto-stop
│           ├── vad.js             # pure VAD helpers (Silence length → trigger ms)
│           ├── labels.js          # pure label helpers (polish-model alias → display label)
│           ├── partials.js        # rolling-transcription SSE stream
│           ├── wakelock.js        # screen wake lock during recording
│           ├── api.js             # fetch wrappers for server endpoints
│           ├── state.js           # shared runtime state
│           ├── ui.js              # DOM helpers and rendering
│           ├── config.js          # client-side config constants
│           ├── history.js         # session history display
│           ├── polish.js          # polish-text UI flow
│           ├── styles.css         # fleet design tokens (light + dark), recorder and shared rules
│           ├── styles-views.css  # History, Settings and the wide layout; loaded after styles.css
│           └── _vendored/         # fleet components, byte-verbatim from project-scaffolding
│                                  #   (base · nav · home-head · toast · text-size · segmented · usage-log · icons · card · switch · select-native · modal · empty-state · button · rec-wave · mic-notice · row-menu · data-structure)
├── assets/                        # static files the apps ship: tray icon, Stream Deck icon
├── webapp/
│   └── cloudflared.sample.yml     # committed template for the gitignored webapp/cloudflared.yml (named tunnel)
├── config/
│   ├── config.json                # app config (language, hotkey, mics, webapp section)
│   ├── whisper_server.yaml        # whisper-server mode, paths, port, CLI args
│   ├── polish_prompts.json        # committed — polish-style library (system prompts)
│   ├── webapp_config.json         # gitignored — polish model/style, retention, mic prefs
│   ├── asr_choice.json            # gitignored — setup's ASR choice: hub, own or unknown
│   └── webapp_config.sample.json  # committed schema example
├── docs/
│   ├── install.md                 # install (with uninstall), update, migrate
│   ├── configuration.md           # config.json, whisper_server.yaml, model, GPU/CPU, first run
│   ├── layout.md                  # this tree
│   ├── webapp-usage.md            # mobile web app: setup, daily use, per-feature behaviour
│   ├── polish-and-translation.md  # translate toggle, polish models and styles
│   ├── history-and-logs.md        # History tab, retention, activity log, usage log
│   ├── remote-access.md           # bearer token, password gate, Cloudflare tunnel + Access
│   ├── troubleshooting.md         # symptom -> cause -> fix
│   ├── testing.md                 # pytest, Playwright, pre-ship gate, per-file coverage
│   ├── webapp-architecture.md     # webapp design & architecture record
│   ├── architecture.mmd           # hand-authored internal-structure diagram
│   ├── ux-surfaces.yaml           # UX surface map: every tab, sheet, dialog, menu, state and gesture (`ux_surface_map.py` writes its readable page, not committed)
│   ├── consuming-the-session-api.md  # session API integration guide
│   ├── iphone-debugging.md        # iOS PWA / cert troubleshooting
│   └── market-scan/               # market research notes
├── scripts/
│   ├── launcher.py                # entry point (python scripts/launcher.py tray|record|gui|…)
│   ├── webapp.bat                 # standalone FastAPI webapp launcher (no tunnel)
│   ├── webapp_tunnel_named.bat    # webapp + named Cloudflare tunnel, no tray (headless use)
│   ├── server.bat                 # raw whisper-server start|stop|status|logs
│   ├── install_whisper_cpp.py     # download (or --from copy) a prebuilt whisper.cpp
│   ├── download_model.py          # fetch ggml model from HF
│   ├── setup_assets.py            # the installer's dependency step: records the ASR choice, then both fetches
│   ├── gen_ssl_cert.py            # self-signed CA + iOS .mobileconfig
│   ├── gen_token.py               # generate/rotate/clear the bearer auth token
│   ├── gen_app_icons.py           # regenerate PWA/favicon/Stream Deck icons from the fleet brand SVG
│   ├── run_named_tunnel.py        # headless uvicorn + named cloudflared tunnel (no tray)
│   ├── design_review_synthetic.py # throwaway webapp for `/design-review` (synthetic and `--e2e` runs)
│   ├── run-e2e.ps1                # Playwright e2e suite against the live tray
│   ├── static_ratchet.py          # vendored static-analysis ratchet (duplicates, unused imports/variables)
│   ├── static_ratchet_gate.py     # the gate's wrapper around it: exit 3 (a detector could not run) fails
│   ├── docs_ratchet.py            # vendored docs ratchet (README size, history markers in README/docs)
│   ├── docs_ratchet_gate.py       # the gate's wrapper around it: exit 3 (the docs could not be read) fails
│   ├── structure_ratchet.py       # vendored structure ratchet (file size, function length, flat dirs, src→app imports, root layout)
│   ├── port_host_ratchet.py       # vendored port-host ratchet (port, LAN host and hub-address literals)
│   ├── conventions_ratchet.py     # vendored conventions ratchet (no-window, logging-not-print, no-drive-path, password-input-vendored)
│   ├── conventions_ratchet_gate.py # the gate's wrapper around it: exit 3 (a file could not be parsed) fails
│   ├── comment_ratchet.py         # vendored comment ratchet (issue references in product-code comments)
│   ├── comment_ratchet_gate.py    # the gate's wrapper around it: exit 3 (a file could not be scanned) fails
│   ├── instruction_ratchet.py     # vendored instruction ratchet (prompt-audit rules and size caps over CLAUDE.md / AGENTS.md)
│   ├── instruction_ratchet_gate.py # the gate's wrapper around it: exit 3 (an instruction file could not be read) fails
│   ├── doc_refs_ratchet.py        # vendored doc references ratchet (paths, modules and ports named in README / CLAUDE.md / docs)
│   ├── doc_refs_ratchet_gate.py   # the gate's wrapper around it: exit 3 (a doc could not be read) fails
│   ├── dead_code_ratchet.py       # vendored dead code ratchet (functions, classes and methods nothing references)
│   ├── dead_code_ratchet_gate.py  # the gate's wrapper around it: exit 3 (a Python file could not be parsed) fails
│   ├── ux_surface_ratchet.py      # vendored UX surface ratchet (data-surface ids and the map)
│   ├── ux_surface_ratchet_gate.py # the gate's wrapper around it: exit 3 (a file could not be read or closed) fails
│   ├── ux_surface_map.py          # vendored generator: docs/ux-surfaces.yaml to a readable page, on demand
│   ├── design_lint_ratchet.py     # vendored design lint ratchet (design contract findings, in-app vendored edits)
│   ├── request_budget_ratchet.py  # vendored request budget ratchet (fixed-rate polls, short polls, unwatched loops, default-pool work, timing middleware)
│   ├── request_budget_scan.py     # vendored JS and Python readers the request budget ratchet loads
│   ├── request_budget_ratchet_gate.py # the gate's wrapper around it: exit 3 (a file could not be read or parsed) fails
│   ├── install_standard_ratchet.py # vendored install standard ratchet (installer modules, migration table, playbook sections)
│   ├── glossary_ratchet.py        # vendored glossary ratchet (words the glossaries avoid)
│   ├── windows_only_ratchet.py    # vendored windows-only ratchet (tests that need Windows without the windows_only marker or a platform guard)
│   ├── windows_only_ratchet_gate.py # the gate's wrapper around it: exit 3 (a test module could not be read or parsed) fails
│   ├── probe_fake_ratchet.py      # vendored probe fake ratchet (process and port probes without a per-platform fake, or changed without one)
│   ├── probe_fake_ratchet_gate.py # the gate's wrapper around it: exit 3 (git or a file could not be read) fails
│   ├── e2e_route.py               # the gate's wrapper around classify_e2e.py: any unreadable verdict runs the full e2e suite
│   └── verify-before-ship.ps1     # pre-ship gate: byte-compile, static, docs, structure, conventions, comment, instruction, doc references, dead code, UX surface, request budget, windows-only and probe fake ratchets, pytest, diff-routed disposable-instance e2e
├── archive/                       # gitignored runtime data — sessions
└── vendor/                        # gitignored, populated by setup.bat
    └── whisper.cpp/
        ├── whisper-server(.exe)
        ├── *.dll                  # CUDA runtime (Windows, cublas build)
        └── models/
            └── ggml-large-v3-turbo.bin
```

## Exceptions

No folder is declared in `extra_roots`; the `webapp-tray` preset already lists `webapp/` (the committed `cloudflared.sample.yml` template; the tray reads the gitignored `webapp/cloudflared.yml` copied from it, path in `app/tray/tray.py`, steps in `docs/remote-access.md`).

- The baseline `.structure-ratchet-baseline.json` is empty: no file, function or directory is over its limit, so any new offender fails the gate. The webapp API tests live in `tests/webapp/` to keep `tests/` under the module limit.
