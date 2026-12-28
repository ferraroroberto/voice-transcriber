# 🎙️ Voice Transcription

Local, fast, always-on voice-to-text. Audio goes to the local-llm-hub
first (parakeet with a whisper failover); a bundled
[`whisper.cpp`](https://github.com/ggerganov/whisper.cpp) server is the
fallback when the hub is unreachable (see
[where the hub is](docs/configuration.md#where-the-hub-is)). Setup asks a hub on this PC whether it
serves speech recognition, and when it does the app starts no whisper.cpp of
its own ([the ASR choice](docs/configuration.md#the-asr-choice-setup-records)).
Designed as a drop-in WhisperFlow replacement: tray-resident app, global
hotkey, instant record → transcribe → clipboard. CUDA on by default (via
the CUDA prebuilt), falls back to CPU cleanly.

Self-contained: the whisper.cpp binary and the `ggml-large-v3-turbo.bin`
model live in the repo's `vendor/` folder, so no shared system install is
required.

## 🚀 Install

Follow [docs/start-here.md](docs/start-here.md): numbered steps from a fresh clone to the first dictation and phone access, each with a check. Updating, migrating and uninstalling: [docs/install.md](docs/install.md).

## 📋 Modes of use

| Command                  | What it does                                                              |
|--------------------------|---------------------------------------------------------------------------|
| `tray.bat`               | Resident tray icon + global hotkey (default: `F8` — **tap to toggle**, **hold ≥ 600 ms for push-to-talk**). Result auto-pastes at the caret in the focused window. Day-to-day default. Also boots whisper-server, the webapp on `:8443`, and the Cloudflare tunnel when `webapp/cloudflared.yml` exists and the tunnel is switched on (off by default; [Remote access](docs/remote-access.md#daily-use)). |
| `scripts\webapp.bat`     | Standalone FastAPI webapp on `https://127.0.0.1:8443` — for headless / dev use. The tray spawns this for you in normal use. |
| `scripts\webapp_tunnel_named.bat` | Webapp + Cloudflare named tunnel without the tray — for headless boxes. Tray.bat already covers this in normal use. See [Persistent URL via Cloudflare tunnel](docs/remote-access.md#persistent-url-via-cloudflare-tunnel) for the one-time setup. |
| `scripts\server.bat start / stop / status / logs` | Direct control of the whisper-server process.      |

Or use the Python entry point directly:

```bash
.venv/Scripts/python.exe scripts/launcher.py  # defaults to tray
.venv/Scripts/python.exe scripts/launcher.py tray
.venv/Scripts/python.exe scripts/launcher.py record [--language MODE] [--start-server]
.venv/Scripts/python.exe scripts/launcher.py transcribe <file> [--language MODE]
.venv/Scripts/python.exe scripts/launcher.py gui
.venv/Scripts/python.exe scripts/launcher.py server start|stop|status|logs
```

All subcommands accept `--debug` and `--config path/to/config.json`.

## 🔁 Restart

`tray.bat --restart` kills the tray subtree, reclaims the webapp port `:8443` by PID scoped to this repo's `.venv`, then starts fresh. It reclaims no other port: a server on `:8090` / `:8091` (whisper-server / translate-server, shared with `local-llm-hub`) that something else started stays up ([restart matrix](docs/quick-reference.md#restart-matrix)). Confirm the new build is live with `GET http://127.0.0.1:8443/api/version` (`git_sha` matches `HEAD`) or `GET /healthz`.

## ✅ Verifying changes

Before declaring any webapp-touching change done, run the pre-ship gate:

```powershell
C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -File scripts/verify-before-ship.ps1
```

It byte-compiles, runs every ratchet declared in `.fleet.toml`, the non-e2e pytest suite, then the diff-routed Playwright e2e on a disposable instance. A green run ends with `✅ Ready to ship.` Full list: [docs/testing.md](docs/testing.md).

## 📚 Documentation

One line per feature; each links to its reference doc.

| Topic | What it covers |
|---|---|
| [Start here](docs/start-here.md) | Install and first run as numbered steps, each with a check and a fallback; the steps only a human can do |
| [Quick reference](docs/quick-reference.md) | Processes, ports, where state lives and the restart matrix, on one page |
| [Install, update and migrate](docs/install.md) | `setup.bat` on a fresh PC, the update commands, `-Replace`, `-InPlace` and `-MigrateFrom` (which ignored configs, state and certificates are carried over), uninstall |
| [Configuration](docs/configuration.md) | `config/config.json`, the optional companion files (vocabulary, snippets, speaker blocklist, disfluencies), `config/whisper_server.yaml` (`local` vs `external` mode), which model is serving, GPU / CPU build choice, first-run checklist |
| [Repository layout](docs/layout.md) | The `src/` (logic) + `app/` (UI surfaces) tree, file by file, the declared `webapp-tray` shape and its exceptions |
| [Mobile web app](docs/webapp-usage.md) | Where to launch from, local HTTPS cert, iPhone Home Screen install, daily use, Append / Incognito / Tk controls, downloading a take's audio, silence skip, gain boost, text size, rolling transcription, auto-stop, switching apps, the status line |
| [Translation and polish](docs/polish-and-translation.md) | 🌐 Translate toggle and the second whisper-server, polish models, the polish style library |
| [History, cleanup and logs](docs/history-and-logs.md) | History tab, retention, the persistent activity log, the usage log |
| [Data structure viewer](docs/history-and-logs.md#data-structure) | Settings > Data structure: the tables and links of the app's two databases, as a list, a diagram or Mermaid text |
| [Remote access](docs/remote-access.md) | Bearer-token auth: every caller but the PC itself needs the token, so with none set only the PC is served, password gate, Persistent URL via Cloudflare tunnel, Cloudflare Access policy |
| [Consuming the session API](docs/consuming-the-session-api.md) | The webapp's session API (`POST /api/sessions` → `/chunk` → `/events` → `/finish` → `/retranscribe`, plus single-shot `/upload`) as a supported integration surface for other fleet apps. Same-host callers bypass auth and only need `verify=False` for the loopback cert |
| [Troubleshooting](docs/troubleshooting.md) | Symptom → cause → fix table |
| [iPhone debugging](docs/iphone-debugging.md) | iOS PWA and certificate troubleshooting |
| [Testing](docs/testing.md) | pytest, Playwright browser tests, the pre-ship gate, Vitest, per-file coverage |
| [Webapp architecture](docs/webapp-architecture.md) | Why the webapp is shaped the way it is |
| [Take lifecycle](docs/take-lifecycle.md) | The browser recorder's declared states (`idle`, `starting`, `recording`, `finishing`), the legal moves, the one teardown and who reads the state |
| [UX surface map](docs/ux-surfaces.yaml) | Every tab, sheet, dialog, menu, state and gesture, with how it is reached and what it holds; held to the markup by a gate ratchet. `python -m fleet_ratchets.ux_surface_map` writes the readable page with diagrams (generated, never committed) |
| [Internal structure diagram](docs/architecture.mmd) | Hand-authored Mermaid diagram of modules and data flow |
| [Market scan](docs/market-scan/initial-scan.md) | Voice-dictation market research notes |

## 🔗 See also

- [ferraroroberto/local-llm-hub](https://github.com/ferraroroberto/local-llm-hub)
  — the sibling hub for local LLMs. When its speech-recognition backend holds
  port 8090, the app checks what answers there and reuses it by default
  (`mode: external` in `config/whisper_server.yaml`); `mode: local` opts out
  of sharing. See [configuration](docs/configuration.md).
- [ggerganov/whisper.cpp](https://github.com/ggerganov/whisper.cpp)
  — upstream inference engine and release artefacts.
