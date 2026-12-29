# Repository layout

The repo follows the monorepo's `src/` (logic) + `app/` (UI surfaces) split — same convention used by `local-llm-hub` and other local apps. Its shape is `webapp-tray` (declared in `.fleet.toml`); the canonical tree and the placement rules for new code are in project-scaffolding's `docs/repo-layout.md`, and the structure ratchet holds this repo to them. The exceptions are listed at the end.

```
voice-transcriber/
├── setup.bat                      # runs src/installer.py (venv, deps, configs, whisper.cpp + model, checklist)
├── tray.bat                       # default daily launcher (boots whisper + webapp + Cloudflare tunnel)
├── requirements.txt
├── .gitignore
├── src/                           # ── LOGIC layer (no UI imports) ──
│   ├── installer.py               # vendored: the clone-and-setup installer setup.bat runs (stdlib only; docs/install.md)
│   ├── installer_migrate.py       # vendored: setup.bat -MigrateFrom (copy, install, start, verify)
│   ├── installer_declaration.py   # vendored: reads [install.endpoint] and [install.migrate] from .fleet.toml
│   ├── installer_inplace.py       # vendored: setup.bat -Replace / -InPlace (stop, rename to a backup, swap in a fresh clone, migrate)
│   ├── ports_scan.py              # vendored: who listens on a TCP port; a failed or partial scan is unknown, never free
│   ├── whisper_server/
│   │   ├── manager.py             # spawn / kill / health / PID / describe
│   │   └── identity.py            # what holds the ASR port: speech recognition, something else, or unconfirmed
│   ├── audio/
│   │   ├── recorder.py                # sounddevice capture
│   │   ├── gain.py                    # quiet-env gain boost — post-silence-gate
│   │   ├── silence.py                 # RMS dBFS gate
│   │   ├── export_chain.py            # the download's clean-up and podcast filter chains
│   │   ├── export_edit.py             # the download's trim and silence-cut filters, and the waveform peaks
│   │   ├── master_format.py           # names the master's container, codec, channels and rate from its bytes
│   │   ├── wav_sizes.py               # writes a streamed WAV's real sizes once the take is in
│   │   ├── ffmpeg_tool.py             # finds ffmpeg (PATH, vendor/, winget folders); the one install command; the installer's probe
│   │   ├── recording_pipeline.py      # silence-gate -> gain-boost -> transcribe
│   │   └── mic_glyph.py               # runtime state-tinted tray renderer
│   ├── transcript/
│   │   ├── disfluency.py              # strip spoken filler words (uh/um) + hot-reload
│   │   ├── speaker_label.py           # strip fabricated leading speaker labels
│   │   ├── snippets.py                # word-boundary keyword expansion + hot-reload
│   │   ├── vocabulary.py              # per-language vocab prompts + hot-reload
│   │   ├── polish.py                  # local-llm-hub client (system-prompt-driven polish)
│   │   └── polish_prompts.py          # loader for the polish-style library
│   ├── hub/
│   │   ├── hub_asr.py                 # setup's question to the hub: does it serve speech recognition on this PC
│   │   ├── hub_client_id.py           # the X-Client-Id header every hub request carries, one id per feature
│   │   ├── asr_choice.py              # the recorded answer (config/asr_choice.json); stdlib-only, also the checklist probe
│   │   └── transcription_client.py    # HTTP → whisper server
│   ├── history/
│   │   ├── archive.py                 # dated session folders + audio/text retention cleanup
│   │   ├── activity_log.py            # SQLite events log, 365-day retention
│   │   └── analytics.py               # today's take count / wpm / time-saved
│   ├── settings/
│   │   ├── app_config.py              # AppConfig loader
│   │   ├── webapp_config.py           # typed loader for config/webapp_config.json
│   │   └── hot_reload_json.py         # shared mtime-cached JSON loader
│   ├── runtime/
│   │   ├── process_supervisor.py      # shared adopt-or-spawn primitives: ownership ladder, spawn recipe, stop, readiness (whisper + webapp managers)
│   │   ├── probe_cache.py             # background-refreshed cache for slow reachability probes (/api/status)
│   │   ├── diagnostics.py             # log ring + port-owner introspection
│   │   └── asset_check.py             # refuses a missing, empty or corrupt download before the fetch scripts open it
│   ├── web/
│   │   ├── static_versioning.py       # content-hash asset URLs (JS: whole import graph)
│   │   ├── stream_tickets.py          # single-use, short-lived tickets that open the session event stream (EventSource sends no header)
│   │   ├── tunnel.py                  # cloudflared spawn/persist/stop, rotated tunnel log
│   │   └── tunnel_switch.py           # whether the tunnel is switched on (webapp/tunnel_switch.json)
│   └── delivery/
│       └── inject.py                  # clipboard + caret paste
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
│       ├── audio.py               # ffmpeg webm->wav transcode (PCM WAV copied as-is); locating it is src/audio/ffmpeg_tool.py
│       ├── capture_log.py         # what each source of a multi-source take delivered, at info level in the server log
│       ├── partial_worker.py      # rolling ~2s partial transcription
│       ├── event_loop.py          # selector event-loop shim (Windows :8443 wedge fix)
│       ├── routers/               # sessions · by_source · session_history · session_audio · auth · config · misc · activity · analytics · data_structure
│       │   └── _helpers.py        # shared router helpers
│       └── static/
│           ├── index.html         # tabbed SPA (Record · History; Settings opens from the header gear), big-button mobile-first
│           ├── app.js             # module wiring / boot sequence
│           ├── api.js             # fetch wrappers for server endpoints
│           ├── state.js           # shared runtime state
│           ├── ui.js              # DOM helpers and rendering
│           ├── _vendored/         # fleet components, byte-verbatim from project-scaffolding
│           │                      #   (base · nav · home-head · toast · text-size · segmented · usage-log · icons · card · switch · select-native · modal · empty-state · button · rec-wave · mic-notice · row-menu · data-structure)
│           ├── styles/
│           │   ├── styles.css         # fleet design tokens (light + dark), recorder and shared rules
│           │   ├── row-control.css    # the borderless picker and number rows; app-neutral, written to move to the scaffold
│           │   └── styles-views.css  # History, Settings and the wide layout; loaded after styles.css
│           ├── record/
│           │   ├── recorder.js        # the app's side of a take: session, chunk upload, finish; drives the take lifecycle on the vendored recorder core
│           │   ├── quality.js         # recording quality presets: mic constraints, bitrate, what the browser did
│           │   ├── pcm-capture.js     # Studio's lossless capture: AudioWorklet PCM as a 24-bit WAV, in the recorder core's MediaRecorder seam
│           │   ├── sources.js         # computer audio, alone or beside the mic: one channel each, and its on-screen indicator
│           │   ├── tracks.js          # the sources inside one take (channels or tracks), for the player and the download sheet
│           │   ├── devices.js         # which physical input a device id names, aliases resolved
│           │   ├── channel-watch.js   # warns of a silent source in a computer-audio take, and measures each for the log
│           │   ├── computer-input.js  # the Computer from picker: the share prompt or an input device
│           │   ├── second-mic.js      # two mics on two devices: opens the pair, records the second as its own track, stamps each start
│           │   ├── level.js           # VAD auto-stop
│           │   ├── peak-meter.js      # High/Studio level meter and level check
│           │   ├── download.js        # the download sheet: a take's audio as recorded, as WAV or through an export preset
│           │   ├── trim.js            # the download sheet's waveform, in and out points and silence cutting
│           │   ├── peak-level.js      # its per-channel peaks (AudioWorklet), dBFS, peak hold, clip latch
│           │   ├── vad.js             # pure VAD helpers (Silence length → trigger ms)
│           │   ├── wakelock.js        # screen wake lock during recording
│           │   ├── take.js            # the take lifecycle: states, legal moves, transition(), isTake()
│           │   ├── partials.js        # rolling-transcription SSE stream
│           │   └── polish.js          # polish-text UI flow
│           ├── history/
│           │   ├── history.js         # the take list, Latest card, Select mode
│           │   ├── take-sheet.js      # the open take and the actions on one take
│           │   └── take-audio.js      # the open take's player and Share audio
│           └── settings/
│               ├── config.js          # client-side config constants
│               ├── number-row.js      # a number row's check on blur, its limits and its error line
│               └── labels.js          # pure label helpers (polish-model alias → display label)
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
│   ├── clean_tree_smoke.py        # the clean tree ratchet's start smoke: the webapp with its boot probes off
│   ├── run-e2e.ps1                # Playwright e2e suite against the live tray
│   ├── gates/                     # the gate's wrappers around the ratchets
│   │   ├── static_ratchet_gate.py     # the gate's wrapper around it: exit 3 (a detector could not run) fails
│   │   ├── docs_ratchet_gate.py       # the gate's wrapper around it: exit 3 (the docs could not be read) fails
│   │   ├── conventions_ratchet_gate.py # the gate's wrapper around it: exit 3 (a file could not be parsed) fails
│   │   ├── comment_ratchet_gate.py    # the gate's wrapper around it: exit 3 (a file could not be scanned) fails
│   │   ├── instruction_ratchet_gate.py # the gate's wrapper around it: exit 3 (an instruction file could not be read) fails
│   │   ├── doc_refs_ratchet_gate.py   # the gate's wrapper around it: exit 3 (a doc could not be read) fails
│   │   ├── dead_code_ratchet_gate.py  # the gate's wrapper around it: exit 3 (a Python file could not be parsed) fails
│   │   ├── ux_surface_ratchet_gate.py # the gate's wrapper around it: exit 3 (a file could not be read or closed) fails
│   │   ├── request_budget_ratchet_gate.py # the gate's wrapper around it: exit 3 (a file could not be read or parsed) fails
│   │   ├── windows_only_ratchet_gate.py # the gate's wrapper around it: exit 3 (a test module could not be read or parsed) fails
│   │   ├── probe_fake_ratchet_gate.py # the gate's wrapper around it: exit 3 (git or a file could not be read) fails
│   ├── ledger/                    # the unit run ledger: vendored wrapper, pytest reporter, spawn probe and weekly test value burst
│   │   └── run-weekly-burst.bat       # the weekly scheduled job's entry point
│   ├── e2e_route.py               # the gate's wrapper around classify_e2e.py: any unreadable verdict runs the full e2e suite
│   └── verify-before-ship.ps1     # pre-ship gate: byte-compile, static, docs, structure, conventions, comment, instruction, doc references, dead code, UX surface, request budget, windows-only, probe fake and clean tree ratchets, pytest, diff-routed disposable-instance e2e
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
