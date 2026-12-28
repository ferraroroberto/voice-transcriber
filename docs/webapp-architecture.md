# Mobile webapp — architecture & design record

Durable design rationale for the mobile-first FastAPI web interface and the
`src/` (logic) vs `app/` (UI) layout. This is a *reference* record — the
"why", not a changelog. For what shipped when, see `git log` and the PRs.

## Goal

A WhisperFlow-equivalent on the iPhone: open a web app, tap one big
button, dictate, get the transcript copied to the clipboard, optionally
polish it through the local LLM hub. **Never lose a recording**, even
if the connection drops mid-take. Same flow available from any other
device with a mic + browser.

The app is mobile-first but works identically from a desktop browser
sitting at the PC (loopback) or from anywhere else in the world, over
the same Cloudflare tunnel.

## Why FastAPI, not Streamlit

Streamlit re-runs the whole script on every interaction. That breaks a
press-and-hold or tap-toggle recorder because the `MediaRecorder` object
is destroyed on each rerun. The community components for mic input
(`streamlit-webrtc`, `audio-recorder-streamlit`) all hit the same wall
and are clunky on iOS Safari.

FastAPI + a hand-written single-page HTML/JS:

- `MediaRecorder` API in vanilla JS: ~30 LOC, works directly on the page.
- `navigator.clipboard.writeText()` works in the same tap event — required
  by iOS Safari, which only allows clipboard writes inside a synchronous
  user-gesture handler.
- Chunked upload via `MediaRecorder.ondataavailable` every second → server
  appends to disk *while recording* → crash-resistant.
- Tiny: uvicorn + FastAPI + a single static page. No client-side
  framework.

Streamlit stays a great fit for the form-heavy apps in the monorepo.
It's the wrong
tool for a single huge-button voice recorder.

## Network exposure

One context per launcher, both live from the same `tray.bat`:

| Context | Path | Reason |
|---|---|---|
| Sitting at the PC | Loopback (`https://127.0.0.1:8443`) | No tunnel needed; a local self-signed cert gives Safari/Chrome the secure context `getUserMedia` requires. |
| Anywhere else (phone, work PC, hotel Wi-Fi) | Cloudflare named tunnel | Public HTTPS URL, no firewall changes, real edge TLS. |

Remote access is Cloudflare-only: the tray has no "Copy Tailscale URL"
entry, and the [launch table](webapp-usage.md#where-to-launch-from-where-to-reach-it) documents only the loopback and
Cloudflare rows above. The PC may still run Tailscale for unrelated
reasons, and a tailnet peer that knows the machine's Tailscale IP can
still technically reach `:8443` directly — the bearer-token middleware
(below) requires the same token from that peer as from the tunnel — but
it is not a documented or promoted way to reach this app.

**HTTPS is mandatory** for the loopback context because iOS/desktop
Safari refuses `getUserMedia` over plain HTTP. `scripts/gen_ssl_cert.py`
provisions a self-signed CA + leaf cert used *only* for that loopback
endpoint; the webapp also serves a `voice-transcriber-ca.mobileconfig`
profile at `/install-ca` for anyone trusting that cert manually.

The Settings page does not surface the `/install-ca` link — phones
reach the app over Cloudflare, which terminates real TLS at the edge,
so they never need the local-CA trust dance at all. The endpoint
itself still serves, for legacy direct-`:8443` setups.

For the Cloudflare path the certificate question goes away entirely —
Cloudflare terminates TLS — but a bearer token is enforced, since the
URL is publicly reachable until the tunnel closes.

## Launching, unified

The tray is the umbrella process. Starting `tray.bat` brings up the
whisper-server **and** the web app under the same adopt-or-spawn pattern.
The tray menu offers "Web app: <url>", "Copy local URL", "Copy Cloudflare
URL", and "Restart web app".

Three launch surfaces, **identical feature surface**:

| Launcher | What it spawns | Used when |
|---|---|---|
| `tray.bat` | whisper + webapp + tray icon + hotkey | Daily driver |
| `scripts\webapp.bat` | webapp only (adopts whisper if running) | Headless box, dev mode |
| `python scripts/launcher.py …` | CLI entry point — `tray`, `gui`, `record`, `transcribe`, `server` | Scripting / Stream Deck |

## Layout — aligned with the monorepo

The other repos in `automation/` (`local-llm-hub` and
other local apps) use:

- `src/` for non-UI logic (no UI imports)
- `app/` for UI surfaces (Streamlit, tk, FastAPI)

voice-transcriber follows the same `src/` + `app/` split. The canonical,
up-to-date directory tree lives in [layout.md](layout.md) — this section
records *why* the split exists, not the current file list.

## Decisions and tradeoffs

### Audio format
**webm/opus** on the wire, transcoded to wav server-side via ffmpeg.
~6× smaller than WAV, important on cellular. Adds `ffmpeg` to the
vendored binaries (next to whisper-server).

### Polish model
The available alias set and default are defined in `config/webapp_config.sample.json` — that file is the single source of truth, so this section cannot drift. "Set as default" persists the choice to `config/webapp_config.json`. The polish prompt removes filler words, false starts, and word repetitions only — no summarizing, rephrasing, reordering, or adding/removing ideas.

### Polish trigger
Manual button, not auto-on-transcribe.

### Mic selection
Web `navigator.mediaDevices.enumerateDevices()` selector with a
**"Force built-in mic"** toggle that filters out Bluetooth devices and
pins the iPhone's built-in mic by `deviceId`. iOS caveat: device labels
are obscured until permission is granted, and iOS sometimes routes
audio through Bluetooth at the system level regardless. Best-effort —
documented in [webapp-usage.md](webapp-usage.md).

### History
Audio auto-cleanup after 30 days and text cleanup after 365 on app start (cron-on-boot pattern), plus a
"Delete all takes…" action under Settings › History, confirmed in a
sheet before it runs. Sessions live in
`archive/YYYY/MM/DD/HH-MM-SS-<id>/` with raw.webm, audio.wav,
transcript.txt, polished.txt, meta.json, polish_request.json,
polish_response.json. Whole `archive/` is gitignored.

`raw.webm` is the take's master and is written once: chunks append, and an
upload of different audio over it is refused. Everything that changes samples
(downmix, resample to 16 kHz, gain) acts on the derived `audio.wav`, so a
higher-quality capture is never degraded by transcribing it.
`src/audio/master_format.py` reads the master's real format into `meta.json`,
beside the transcription rather than before it.

A Studio take's master is `raw.wav`: the browser streams 24-bit PCM with a
header whose sizes are open, and `src/audio/wav_sizes.py` writes the real ones
when the take finishes or is redone.

### Crash recovery
Every chunk lands on disk during recording. If the iPhone dies mid-take,
the partial `raw.webm` is still on the PC. A take's detail sheet exposes
a "Redo transcription" action so a saved take can always be redriven.

### Service status
`/api/status` is served from memory. `src/runtime/probe_cache.py` refreshes the whisper, hub and ffmpeg probes on worker threads (primed at startup, re-run by a read once an answer is older than 10 s). The handler is a plain `def`, so even its bounded wait (0.2 s) never holds the event loop that `/api/version` and the rest share. An answer is served with its age up to 60 s. A probe with no usable answer is `null` in the reply (`whisper.running`, `llm_hub.reachable`, `ffmpeg_present`); the UI shows it as Unknown and re-asks, never as up or down. `?recheck_ffmpeg=true` drops the cached ffmpeg answer first, which is what Record's **Check again** sends after an install; the reply's `ffmpeg_install_command` is the command the notice offers to copy.

### Tray = umbrella
`config/config.json` gains a `webapp.enabled` flag (default `true`).
When the tray boots it adopt-or-spawns uvicorn on `:8443` the same way
it adopt-or-spawns whisper-server on `:8090`. Set `webapp.enabled:false`
to keep the tray purely as it is today.

### Cloudflare named-tunnel URL discovery
`scripts/run_named_tunnel.py` reads the hostname from the tunnel's YAML
config and writes `https://<hostname>` to `webapp/last_tunnel_url.txt`
before cloudflared even starts (the URL is fixed, not discovered from
stdout). The tray menu reads that file and offers "📋 Copy Cloudflare URL"
so you can grab it from your phone via the launcher without seeing the PC
console.

## Bearer-token auth for the public tunnel

`scripts\webapp_tunnel_named.bat` puts the recorder on a persistent
`https://<your-domain>` URL. Anyone who guesses or intercepts that
URL while the tunnel is up can record / transcribe / polish on the home
PC, burning local hardware and (for the `claude-*` models) Claude
subscription quota. Loopback traffic is inherently local, so this only
matters once the Cloudflare tunnel (or a Tailscale peer reaching
`:8443` directly) exposes the app beyond the PC — a built-in,
built-in token gate covers both.

- **No token, PC only.** `auth_token` defaults to `""`. With an empty token
  no remote caller can present a match, so the middleware refuses every
  caller that is not the PC itself (LAN and Tailscale peers included) with a
  401 naming the missing token, and the server logs a ❌ line at startup.
  The listener stays on every interface so setting a token turns remote
  access on without a restart. `src/web/tunnel.py`'s `publish_refusal_reason`
  also refuses to spawn cloudflared while `auth_token` is empty, so the
  tunnel never publishes a URL that could only answer 401.
- **Loopback always bypasses.** `client.host in {"127.0.0.1", "::1"}`
  goes straight through, so the tk main window's reuse of the API and any
  local probe / script keeps working without the token. There is no
  Tailnet IP-range bypass — a Tailscale peer reaching `:8443` directly
  must carry the token too, the same as the tunnel.
- **Page boot is exempt.** `/`, `/static/*`, `/healthz`, `/install-ca`
  remain reachable so the JS can load and pick up the token from a
  tokenised first visit before any API call fires. `/api/login` is also exempt — a
  device with no token yet has to be able to reach it to trade a
  password for one — and `/api/version` is exempt so the build line
  renders before the visitor has authenticated.
- **Token accepted from the header only.** Every gated call carries
  `Authorization: Bearer <token>`; the server never reads the token from a
  query string. The page itself is how a phone bootstraps: navigating to
  `…/?token=…` for the very first time loads `/` (exempt, never reads the
  token), and the JS strips `?token=` from the URL via
  `history.replaceState` after stashing it in `localStorage`, so the Home
  Screen icon stays clean. The session event stream, which `EventSource`
  opens without headers, presents a single-use ticket
  (`POST /api/sessions/{id}/events-ticket`, `src/web/stream_tickets.py`):
  random, 30 seconds, bound to the session and the caller's address,
  redeemed once.
- **Response headers.** `app/webapp/security_headers.py` adds
  `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: no-referrer` to every reply, a 401 included.
- **Constant-time compare.** `hmac.compare_digest`, not `==`.

`scripts/gen_token.py` generates / rotates / clears the token
(`secrets.token_urlsafe(32)` → `webapp_config.json`).

### Password gate (companion to the token)

A long tokenised URL is awkward to paste on every fresh device, and on
iOS PWAs whose `localStorage` is partitioned from Safari's main jar the
token sometimes doesn't carry over. `python -m src.password set` (the
vendored `src/password.py`), or Settings > Security > Password (the vendored
`src/security_routes.py`, `GET`/`POST /api/security/password` behind the same
gate as the restart), stores a password's salted hash in
`config/app_password.json`; until it runs, `config/webapp_config.json`'s
legacy `auth_password` is checked instead. It lets a device trade it for the bearer token instead of needing the
tokenised URL:

- **`POST /api/login` swaps a password for the bearer token.** It is
  deliberately outside the bearer gate (`app/webapp/routers/auth.py`) —
  a device with no token has to be able to reach it — so it is the one
  endpoint a caller can exercise repeatedly without presenting a
  credential.
- **The vendored `LoginLockout` (`src/login_lockout.py`) bounds that
  exposure.** A small free allowance (5 attempts) covers a fat-fingered
  human on a phone keyboard; past that, each further rejected attempt
  from the same client waits out a doubling delay (2s → 300s ceiling) and
  is answered `429` with `Retry-After`, so an unbounded guess rate never
  materialises without ever locking the owner out permanently. A client
  quiet for an hour starts over, and the PC itself (the loopback check in
  `middleware.is_pc_itself`) is never locked out. State is in memory, so
  a restart clears it.
- **Guessing alerts the owner.** Three wrong passwords in a row from one
  client send one message (app name, client address, count; never the
  password or token) to the coding-alerts Telegram chat through the
  vendored `src/notify`, from a thread so the login never waits on it; the
  vendored `src/login_alert.py` sends it, the same in every fleet app. At
  most one alert goes out per five minutes across all clients. Until
  `notifier` is `telegram` in the ignored `webapp_config.json`, with
  `telegram_bot_token` and `telegram_alert_chat_id` set there, the alert
  is logged as `unconfigured` at warning level instead of sent.
- **Failed and throttled attempts are logged** with the requesting
  client IP to `webapp/auth.log`, in addition to the normal server log,
  so suspicious access is visible without scrolling full server logs.
- **The password is a UX wrapper, not a second secret store.** The
  bearer token must already be set (`gen_token.py`) for the password to
  do anything — login just hands the existing token back once the
  password checks out via `hmac.compare_digest`.
