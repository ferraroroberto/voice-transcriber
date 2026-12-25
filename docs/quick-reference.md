# Quick reference: how Voice Transcriber works

Voice Transcriber is a tray app for Windows that turns speech into text: tap F8, speak, and the text is pasted at the caret. A web app gives a phone or another browser the same, with a history of takes. Installing it: [start-here.md](start-here.md).

## Processes

| Process | Started by | Does |
|---|---|---|
| Tray (`scripts\launcher.py tray`) | `tray.bat` | Holds the icon and the global hotkey, and starts and stops the three below |
| Web app (`app.webapp.serve`) | the tray, or `scripts\webapp.bat` without it | Serves the web UI and its API; HTTPS once a certificate exists, else HTTP |
| `whisper-server` (whisper.cpp) | the tray, when nothing listens on `:8090` and setup did not choose the hub's speech recognition | Local transcription |
| `cloudflared` | the tray, when `webapp\cloudflared.yml` exists and a token is set | Publishes the web app at your own address |

Transcription goes to [local-llm-hub](https://github.com/ferraroroberto/local-llm-hub) first, and falls back to the local `whisper-server` when the hub cannot be reached. The hub also serves polish and translation; this app starts none of it.

**Who owns the whisper server:** whoever started it. The tray adopts a speech recognition server that already listens on `:8090` (for example the hub's) and never stops it; it stops on exit only the one it started. `mode` in `config\whisper_server.yaml` decides this ([configuration](configuration.md#configwhisper_serveryaml--server-level)).

## Ports

| Port | Serves | Notes |
|---|---|---|
| `8443` | The web app | This app's own. `webapp.port` in `config\config.json` changes it. Listens on every network interface |
| `8090` | Speech recognition | Shared with the hub. Set in `config\whisper_server.yaml` |
| `8000` | local-llm-hub | Not this app's. Another address goes in `~/.fleet/endpoints.toml` ([where the hub is](configuration.md#where-the-hub-is)) |
| `8091` | Translation | The hub's. `translate_base_url` in `config\config.json` ([translation](polish-and-translation.md#translation)) |

With no `auth_token`, every caller that reaches `8443` is let in; with one, only this PC skips it ([remote access](remote-access.md)).

## Where state lives

An update keeps your own files; the tracked settings follow the repo. Paths are relative to the repo folder unless said otherwise.

| State | Location |
|---|---|
| App settings (tracked, the app only reads them) | `config\config.json`, `config\whisper_server.yaml`, `config\polish_prompts.json` |
| Web app settings, including the token | `config\webapp_config.json` |
| Your word lists | `config\vocabulary.json`, `snippets.json`, `speaker_blocklist.json`, `disfluencies.json` |
| Sign-in password (salted hash) | `config\app_password.json` |
| Speech recognition choice setup recorded | `config\asr_choice.json` |
| Take history: audio, transcripts, facts | `archive\`. Web app and session API takes only; hotkey and desktop window takes are not saved ([history](history-and-logs.md#history-and-cleanup)) |
| Activity and usage logs (SQLite) | outside the repo, in the `voice-transcriber` folder of the runtime-data root ([activity log](history-and-logs.md#persistent-activity-log)) |
| whisper.cpp binary and model | `vendor\` |
| Certificates and tunnel | `webapp\certificates\`, `webapp\cloudflared.yml`; the tunnel credentials are in your user profile's `.cloudflared` folder |
| Failed sign-ins, web app server output, whisper server output | `webapp\auth.log`, `webapp\server.log` (tray-started web app; capped at 2 MB, three older files beside it), `.whisper_server.log` |

Secrets are the token, the password hash, the certificate keys and the tunnel credentials. The app reads no `.env`.

## Restart matrix

The restart command, which succeeds only when a new process serves the checked-out commit:

```powershell
.\.venv\Scripts\python.exe -m src.restart_check restart --port 8443
```

It needs the shared tray helper that `fleet-config` installs. Without it, right-click the tray icon, choose **Quit**, and run `.\tray.bat`.

| You changed | Restart |
|---|---|
| Python under `app\` or `src\` | the restart command |
| Files under `app\webapp\static\` | the restart command (asset versions are computed at start) |
| `config\config.json`, `config\whisper_server.yaml`, the certificate or the tunnel config | the restart command |
| The token or the hub address in `config\webapp_config.json` | the restart command |
| Word lists or `polish_prompts.json` | nothing, they are read again when they change or are used |
| The hub setup (added, moved or reconfigured) | `.\.venv\Scripts\python.exe scripts\setup_assets.py`, then the restart command |
| Requirements, after a pull | `.\setup.bat`, then the restart command ([update](install.md#update)) |

A restart stops the tray and every process it started, so a `whisper-server` the tray started comes up again with the new tray. Of the ports, it reclaims only `8443`; a server on `8090` or `8091` that something else started stays up. A `whisper-server` the app did not start is restarted wherever it was started.

The build the running process serves is at `GET /api/version`; `GET /healthz` says it is alive. Compare `git_sha` with `git rev-parse --short HEAD` before calling a change live.

## Go deeper

- [Configuration](configuration.md): every setting, which model serves a take, GPU or CPU.
- [Mobile web app](webapp-usage.md): daily use on a phone.
- [Remote access](remote-access.md): token, password, tunnel.
- [History and logs](history-and-logs.md): retention, the activity and usage logs.
- [Repository layout](layout.md) and [internal structure diagram](architecture.mmd): where the code is.
- [Webapp architecture](webapp-architecture.md): why the web app is shaped as it is.
- [Install, update, migrate, uninstall](install.md).
- [Troubleshooting](troubleshooting.md): symptom, cause, fix.
