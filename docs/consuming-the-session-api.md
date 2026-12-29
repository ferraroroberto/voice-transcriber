# Consuming the session API

A guide for **downstream apps** that want robust, never-lose-it
recording + transcription without re-implementing the
`MediaRecorder → chunk-to-disk → whisper` plumbing. Call this app's
session API instead.

This is a **supported, consumable integration surface**. The
voice-transcriber is the canonical local audio service in the fleet,
the way [`local-llm-hub`](https://github.com/ferraroroberto/local-llm-hub)
is the canonical LLM hub — downstream apps proxy to it over loopback
rather than duplicating the capture/transcribe stack.

First consumer: another local app's Audio Audit
integration.

> **Contract status.** The `/api/sessions*` routes documented here are
> a **stable contract**, kept current with the sections above rather
> than a separate changelog — history lives in `git log --
> app/webapp/routers/sessions.py` and the issue/PR trail. Pin the build
> you tested against via `GET /api/version` (`git_sha`) if you need
> certainty across upgrades.

---

## TL;DR

Two ways to get a transcript:

1. **Single-shot** — you already have a complete audio blob. One call:
   `POST /api/sessions` → `POST /api/sessions/{id}/upload`. Simplest.
2. **Streamed (never-lose-it)** — you're recording live and want the
   audio safe on disk as it arrives, with rolling partial transcripts:
   `POST /api/sessions` → repeated `POST .../chunk` (1 s cadence) →
   optional `GET .../events` (SSE) → `POST .../finish`. If the caller
   dies mid-record, the streamed audio is already on disk and
   recoverable via `POST .../retranscribe`.

Same-host callers need no auth and `verify=False` on the loopback cert.

---

## Base URL, transport, auth

| Concern | Same-host (loopback) consumer | Remote consumer |
|---|---|---|
| Base URL | `https://127.0.0.1:8443` | your Cloudflare URL, e.g. `https://voice.<domain>` |
| TLS | self-signed loopback cert → `verify=False` | Cloudflare terminates TLS; normal verification |
| Auth | **none** — loopback IPs bypass the gate | bearer token always required; with none configured remote access is off |

**Loopback bypass.** `app/webapp/middleware.py` lets any caller from
`127.0.0.1`, `::1`, or `localhost` through without a token — the same
mechanism the tk window uses. A downstream app running on the same PC
needs no credentials at all.

**Self-signed cert.** The webapp serves HTTPS on loopback so the local
browser keeps a secure context for `getUserMedia`. A same-host HTTP
client must skip verification (`httpx.Client(verify=False)` /
`curl -k`) — the cert is not in your client's trust store.

**Remote auth.** Non-loopback callers must present the `auth_token`
from `config/webapp_config.json`; while it is empty every remote call is
refused. Present it in an `Authorization: Bearer <token>` header. The
token is never accepted from the query string, because a URL lands in
logs, browser history and `Referer` headers. The one call a browser
makes without headers, the SSE stream, uses a single-use ticket instead
(see the SSE section).

Exempt paths that never need the token: `/`, `/static/*`, `/healthz`,
`/install-ca`, `/api/login`, `/api/version`.

---

## Lifecycle overview

```
POST /api/sessions                       create  → {session_id, ...}
  │
  ├── single-shot ──────────────────────────────────────────────┐
  │   POST /api/sessions/{id}/upload      whole blob → transcript │
  │                                                               │
  └── streamed ──────────────────────────────────────────────────┤
      POST /api/sessions/{id}/chunk       raw bytes, 1 s cadence  │
      GET  /api/sessions/{id}/events      SSE partial/final       │
      POST /api/sessions/{id}/finish      canonical transcript    │
                                                                  │
      POST /api/sessions/{id}/retranscribe   recover a saved take │
                                                                  │
  DELETE /api/sessions/{id}              drop (e.g. incognito)    ┘
```

Every chunk is archived to disk the moment it lands, **before**
`/finish`, so a dropped connection or dead phone is always recoverable.

---

## Endpoints

### `POST /api/sessions` — create

Request body (JSON, all optional):

```json
{ "language": "en", "incognito": false, "source": "my-app" }
```

- `language` — Whisper ISO code (`en`, `es`, …) or lowercase English
  name (`english`, …). Defaults to the app's configured language.
- `incognito` — when `true`, the session never appears in the History
  list. Pair with `DELETE` when you're done (see
  [Incognito](#incognito)).
- `quality` (`voice`, `high`, `studio`) and `voice_processing` (`off`, `on`, `unknown`) — optional: how the audio was captured, as the web recorder reports it. Stored with the session and listed by `GET /api/sessions`; any other value is stored as not recorded.
- `channels` — optional: what each channel of the audio holds, `["computer"]` or `["mic", "computer"]`. Stored and listed; with two, `POST /api/sessions/{id}/retranscribe?by_channel=true` returns one block of text per channel.
- `tracks` — optional: `2` for a take of two devices, each with its own track (see `/chunk`). `GET /api/sessions` lists `tracks`; `retranscribe?by_channel=true` then returns one block per track, and `/finish` transcribes track 1.
- `source` — a short label identifying who created the session, so the
  take is **attributable** in History rather than indistinguishable from
  a take dictated in the voice-transcriber UI. Pass your app's name
  (e.g. `"my-app"`); it's trimmed and capped at 40 chars. When
  omitted it defaults to `"api"` (a consumer that didn't self-identify);
  the webapp's own UI records `"webapp"`. See
  [History attribution](#history-attribution).

Response:

```json
{
  "session_id": "14-32-07-a1b2c3d4",
  "folder": "<repo>\\archive\\2026\\06\\11\\14-32-07-a1b2c3d4",
  "created_at": "2026-06-11T14:32:07",
  "incognito": false,
  "source": "my-app"
}
```

`session_id` is the handle for every subsequent call.

---

### `POST /api/sessions/{id}/chunk` — stream a chunk

Append one streamed audio chunk to the session's raw file on disk. The
body is the **raw chunk bytes** — no multipart wrapping. Send the
`Content-Type` header matching your recorder's MIME (`audio/webm` or
`audio/mp4` — see [MIME / format](#mime--format)).

On a two-track session, `?track=1|2` says which device the chunk is from and `?started_ms=<epoch milliseconds>` when that recorder started (the first value per track is kept). Send one chunk at a time. Track 2 lands in `raw2.webm` (or `raw2.wav`).

The recommended cadence is **one chunk per second** (this is what the
browser client uses: `MediaRecorder.start(1000)`), which keeps latency
low and survives connection drops.

Response:

```json
{ "session_id": "14-32-07-a1b2c3d4", "raw_bytes": 24576 }
```

`raw_bytes` is the cumulative size on disk. An empty body is a no-op
that just echoes the current size. Each chunk also nudges the
rolling-transcription worker so the next partial pass picks up the new
bytes.

---

### `GET /api/sessions/{id}/events` — rolling transcripts (SSE)

A [Server-Sent Events](https://developer.mozilla.org/docs/Web/API/Server-sent_events)
stream of rolling transcription. Open it right after you start
streaming chunks; consume events until `final`. Optional — skip it if
you only want the transcript at the end.

Two event kinds:

| `event:` | `data:` payload | Meaning |
|---|---|---|
| `partial` | `{"version": 3, "transcript": "..."}` | A rolling pass over the audio so far. `version` increments each pass; later passes can revise earlier words (whisper is a sliding-context model). |
| `final`   | `{"transcript": "..."}` | The canonical transcript — fired by `/finish`. Stop reading after this. |

The stream opens with a `:ok` comment line to flush proxies, and
backfills the latest `partial` so a late subscriber sees current state
immediately.

**Auth note for `EventSource`.** Browser `EventSource` can't set
headers, so a remote consumer first trades its token for a ticket:
`POST /api/sessions/{id}/events-ticket` (with the `Authorization`
header) returns `{"ticket": "...", "expires_in": 30}`, and the stream
opens with `GET /api/sessions/{id}/events?ticket=<ticket>`. A ticket is
random, valid for 30 seconds, bound to that session and to the caller's
address, and works once: a dropped stream asks for a new one. A client
that can set headers skips the ticket and sends the bearer header on the
stream request. Same-host consumers need nothing.

Disable rolling transcription entirely with the Settings › Dictation ›
Live transcription switch (`POST /api/config` with
`{"rolling_transcription_enabled": false}`, saved as
`partial_interval_seconds: 0` in `config/webapp_config.json`) — then no
`partial` events fire and you rely on `/finish` alone.

---

### `POST /api/sessions/{id}/finish` — canonical transcript

Close a streamed session: stop the rolling worker, transcode the
accumulated raw audio to WAV, run whisper, persist `transcript.txt`,
return the text. Broadcasts the `final` SSE event and tears down the
worker. The worker is woken from its wait at once, and a preview pass
already running ends before the final pass starts, so the two never run
together.

Query params (both optional):

- `language` — override the session's language for this pass.
- `translate` — `true` routes to the translate-capable whisper instance
  (`:8091`, speak-X-get-English). Default `false`.

Optional JSON body: `{ "duration_seconds": 12.4 }` (recorded in meta).
The web page also sends `capture`, its own account of each source of a
mic-and-computer take; it only reaches the server log.
Without it the server measures the take from its audio.

Response:

```json
{
  "session_id": "14-32-07-a1b2c3d4",
  "transcript": "the canonical text",
  "language": "en",
  "from_partial": true,
  "served_model": "Parakeet",
  "served_host": "Mac Mini M4"
}
```

`from_partial` is present and `true` when the last rolling partial
already covered the whole take, so whisper was not re-run.
`served_model`/`served_host` are the humanized hub backend/host
that served the transcription (e.g. a raw `mac-mini-m4` becomes `Mac
Mini M4`); both are `null` when nothing was recorded. They're also
persisted onto the take's meta, so `GET /api/sessions` rows carry
the same two fields. On **near-silent** audio the response is instead:

```json
{ "session_id": "...", "transcript": "", "language": "en", "silent": true, "dbfs": -57.3 }
```

(the loudness gate skips whisper so it can't hallucinate on empty
input).

Errors: `400` if no chunks were ever received, `503` if ffmpeg is
missing, `500` on transcode failure, `502` on a whisper error.

---

### `GET /api/sessions/{id}/audio` — download the recording

The master byte for byte, with its content type and a `take-<date>_<time>-<preset>.<ext>` file name in `Content-Disposition`; the type is read from the bytes. `?format=wav` returns 16-bit PCM WAV at the master's rate and channel count (a WAV master comes as it is). `?preset=cleanup` (high-pass, gentle compression, limiter) or `?preset=podcast` (the same plus two-pass loudness to -16 LUFS) returns a processed 16-bit WAV at the master's rate and channels, named `…-<preset>.wav`, with the chain in the `X-Export-Chain` header; the master is not changed, and a take too short or quiet to set its loudness answers `500`. On a two-track take `?track=2` picks the second device; converted copies are padded so the tracks start together and `X-Track-Alignment` says how, or that a start was never recorded. Errors: `404` unknown session or no audio left, `503` WAV asked for without ffmpeg.

A converted copy (`format=wav` or a preset) can also be edited: `start` and `end` (seconds) trim it, and `cut_silence=true` shortens every pause longer than `silence_min` seconds (0.2 to 10, default 1) below `silence_db` (-80 to -10, default -40) to that length. `X-Export-Chain` names the edit and the file name gains `-trim` / `-nosilence`. `400` for an edit of the recording as recorded or `end` not after `start`, `422` when nothing is left.

`?track=1|2` picks one mic of a two-device take, or one source of a take recorded with `channels: ["mic", "computer"]` (`1` mic, `2` computer). One source of the latter exists only as `format=wav` or a `preset`; asking for it as recorded is a `400`. Without `track` the file holds every channel. Names end `-track1`, `-track2`, `-both`, `-track1-mic` or `-track2-computer`.

### `GET /api/sessions/{id}/waveform` — length and peaks

`{"duration_seconds": 11.0, "peaks": [0.0, 0.27, …]}`: up to 400 peaks (0 to 1) of the channels mixed down, on the same timeline `start` and `end` cut. `?track=1|2` picks a device or a source, as for `/audio`. Errors: `404` as above, `503` without ffmpeg.

### `POST /api/sessions/{id}/upload` — single-shot

For when you already have a complete audio blob (no streaming).
**Multipart** form upload — field name `file`:

```
POST /api/sessions/{id}/upload?language=en&translate=false
Content-Type: multipart/form-data
  file=<the audio blob>
```

The whole blob is persisted to disk first (so it survives any later
failure), then transcoded + transcribed. Same response shape as
`/finish` (including the `silent` variant). Errors: `400` on an empty
upload, plus the same `503/500/502` transcode/whisper errors.

---

### `POST /api/sessions/{id}/retranscribe` — recover a saved take

Re-run whisper on the raw audio already on disk — the crash-recovery
path. Use it when a streamed session's caller died before `/finish`
landed: the chunks are still on disk, so this recovers the transcript
after the fact. Same query params and response shape as `/finish`.
`404` if the raw audio is missing, which includes a take past the
audio retention window (only its text is left).

---

### Reading back: text, list, delete

- `GET /api/sessions/{id}/text` → `{session_id, transcript, polished}`
  — the full text (the list endpoint only returns 200-char previews).
- `GET /api/sessions?limit=10&offset=0` → `{sessions: [...], total, has_more, offset, limit}`
  — history list with per-session metadata + previews. Each session
  entry carries its `source` (see [History attribution](#history-attribution))
  and the `served_model`/`served_host` pair `/finish` returns (`null`
  when nothing was recorded) alongside `created_at`, `language`, and the
  transcript/polished previews. `has_more` is the authoritative
  "another page exists" flag — the server
  derives it from an incognito-aware one-row-over probe, so page on it
  rather than on `offset + len(sessions) < total`. `total` is a **cheap
  folder count** kept O(directory-walk) so the list stays fast as the
  archive grows; it counts every session folder, so with incognito
  takes on disk it can read a few higher than the number of rows you can
  actually page to. The listing itself still excludes incognito sessions.
- `DELETE /api/sessions/{id}` → `{removed: "<id>"}` — drop one session
  (folder and all). `404` if unknown.
- `DELETE /api/sessions` → `{removed: <count>}` — drop everything.

#### Date-window retrieval (`days` / `since`)

`GET /api/sessions` accepts an optional date window so a consumer can
pull a last-N-days slice directly instead of paging the whole history
and filtering client-side:

- `days=N` → only sessions created within the last `N` days.
- `since=<ISO 8601>` → only sessions created at or after that instant;
  overrides `days` when both are given.

The window is applied **before** `offset`/`limit`, and incognito
sessions stay excluded. A non-positive `days` or an unparseable `since`
returns `400`. Timestamps are compared in the server's local time
frame (the same frame `created_at` is written in).

```bash
# the 7-day history window, newest first
curl -sk "https://127.0.0.1:8443/api/sessions?days=7&limit=200" | jq '.total'
```

#### Bulk transcript export (`GET /api/sessions/transcripts`)

For mining/analytics over a window without the N+1 `/text` fetches, the
bulk endpoint returns every non-incognito session's **full transcript**
in one call:

```
GET /api/sessions/transcripts?days=7        → {transcripts: [...], count}
```

Each entry is `{session_id, created_at, transcript}` (newest-first);
empty/whitespace-only transcripts are omitted. Accepts the same
`days`/`since` window as the list endpoint, plus an optional `limit`.

```bash
curl -sk "https://127.0.0.1:8443/api/sessions/transcripts?days=7" \
  | jq '.count'
```

> **Blessed use-case: transcript mining.** The hub's dictionary miner
> consumes this window/bulk surface over loopback to infer recurring
> domain vocabulary and mis-transcriptions, then suggests glossary
> updates. The corpus stays here (provider-agnostic ownership); the hub
> depends only on this documented contract + a configured base URL. Pin
> the tested build via `GET /api/version` (`git_sha`).

### `GET /api/version` — build identity (pin point)

```json
{ "git_sha": "4400645", "built_at": "2026-06-11T...", "asset_hash": "ab12cd34" }
```

Exempt from auth. Use `git_sha` to pin the build you integration-tested
against. `GET /healthz` → `{"ok": true, "service": "voice-transcriber-webapp"}`
for a plain liveness probe.

---

## MIME / format

The `Content-Type` you send on each `/chunk` (and on `/upload`) should
match the bytes your recorder emits. The browser client's
`pickMimeType` ladder picks the first supported of:

```
audio/webm;codecs=opus   ← Chrome/Firefox/Android
audio/webm
audio/mp4;codecs=mp4a.40.2   ← iOS Safari (often the only one)
audio/mp4
```

So expect `audio/webm` from most clients and `audio/mp4` from iOS
Safari. **The server doesn't care what you label it** — on disk the raw
file is named `raw.webm` regardless of the real container (a WAV streamed to a
`quality: studio` session is `raw.wav`), and
ffmpeg sniffs the actual format at transcode time. Send a truthful
`Content-Type` anyway; it's recorded in `meta.json` as `raw_format`.

**The raw file is the take's master.** It is never re-encoded, and its audio is never rewritten
(on a `raw.wav` only the header's two size fields are filled in at `/finish`):
every transcription works from a derived 16 kHz mono copy (`audio.wav`), which
is where a stereo master is downmixed. A second `/upload` with *different*
audio on a session that already holds a recording answers `409`; re-sending
the same bytes is a normal retry. What the file really is goes into
`meta.json` as `master_format` (`container`, `codec`, `channels`,
`sample_rate`), read from its bytes; a `null` field could not be established
(anything but WAV needs `ffprobe` for the last three).

If you're a non-browser consumer with arbitrary audio, anything ffmpeg
can decode works for the single-shot `/upload` path.

> ffmpeg is needed to transcode webm, mp4 or any other container. It is
> looked for on `PATH`, in `vendor/ffmpeg/` and where winget puts it
> (`%LOCALAPPDATA%\Microsoft\WinGet`). The webapp logs a warning at boot if
> it's missing; `/finish` and `/upload` return `503` for those until it's
> installed (`winget install --id Gyan.FFmpeg --exact --source winget`),
> with no restart needed afterwards.
>
> A take that is already **16 kHz mono 16-bit PCM WAV** needs no ffmpeg:
> the server reads the header (never the file extension) and copies it.
> A streamed take may be one open-ended WAV (RIFF and data lengths
> `0xFFFFFFFF` or 0); its length is taken from the bytes received.

---

## Safety guarantees

- **Chunks hit disk before `/finish`.** Every `/chunk` body is appended
  to `archive/YYYY/MM/DD/HH-MM-SS-<id>/raw.webm` (or `raw.wav`) immediately. A dropped
  connection, killed process, or dead phone never loses the audio
  already streamed.
- **Recover with `/retranscribe`.** After a crash, call it on the same
  `session_id` to pull the transcript from the saved raw audio.
- **Silence gate.** Near-silent takes skip whisper entirely (the
  `silent: true` response), so you never get a hallucinated
  "Thanks for watching!" on an empty recording.

---

## History attribution

Every transcription this app produces lands in History — including ones
triggered by **other apps** through this session API, not just takes
dictated in the voice-transcriber UI. That makes History the **single
source of truth for transcription across the fleet**: an externally
triggered take is never lost just because it was dictated from another
app's 🎤 button.

To keep History a *usable* cross-fleet audit trail, each session records
a **`source`** so an externally triggered take is **attributable**, not
indistinguishable from a manual one:

- The webapp's own UI records `"webapp"`.
- A session-API caller passes its own label on create — e.g.
  `{"source": "my-app"}`. Pass your app's name so your takes are
  identifiable.
- A create with no `source` defaults to `"api"`.

`source` is surfaced in `GET /api/sessions` (per-session field) and in
the webapp's History panel as plain meta text beside the word count and
duration (e.g. `61 words · 0:27 · my-app`) — `"webapp"` renders as
*This app*, and the generic `"api"` fallback is hidden from the row
entirely since it names the transport rather than the caller; a take's
own sheet still shows it verbatim.

The guarantee is **attribution, not retention exemption**: an
attributed take still obeys the retention windows (audio 30 days, text 365 by default) and the
[Incognito](#incognito) opt-out below.

## Incognito

A consumer that doesn't want its takes sitting in History for the
audio retention window:

1. `POST /api/sessions` with `{ "incognito": true }` — the session is
   flagged server-side and excluded from `GET /api/sessions`.
2. Do the normal record/finish/transcribe flow.
3. `DELETE /api/sessions/{id}` when done — the folder is removed from
   disk.

The session works normally during its lifetime; incognito only governs
History visibility and your obligation to clean it up.

---

## End-to-end examples

### curl — single-shot

```bash
# 1. create a session (loopback, no auth, -k for the self-signed cert)
SID=$(curl -sk -X POST https://127.0.0.1:8443/api/sessions \
  -H 'Content-Type: application/json' \
  -d '{"language":"en"}' | jq -r .session_id)

# 2. upload a complete clip and get the transcript
curl -sk -X POST "https://127.0.0.1:8443/api/sessions/$SID/upload?language=en" \
  -F file=@clip.webm | jq .transcript
```

### Python `httpx` — streamed, never-lose-it

```python
import time
import httpx

BASE = "https://127.0.0.1:8443"
# Same-host: loopback bypasses auth, verify=False for the self-signed cert.
client = httpx.Client(base_url=BASE, verify=False, timeout=120.0)

# 1. create
sid = client.post("/api/sessions", json={"language": "en"}).json()["session_id"]

# 2. stream raw chunks as they arrive (1 s cadence mirrors the browser)
for chunk in produce_audio_chunks():           # your source of bytes
    client.post(
        f"/api/sessions/{sid}/chunk",
        content=chunk,                          # raw body, NOT multipart
        headers={"Content-Type": "audio/webm"},
    )
    time.sleep(1.0)

# 3. finish → canonical transcript (chunks are already safe on disk)
result = client.post(f"/api/sessions/{sid}/finish", params={"language": "en"})
print(result.json()["transcript"])

# If this process had died before /finish, recover later with:
#   client.post(f"/api/sessions/{sid}/retranscribe", params={"language": "en"})
```

### Python — consuming the SSE partial stream

```python
import json
import httpx

with httpx.Client(base_url=BASE, verify=False, timeout=None) as c:
    with c.stream("GET", f"/api/sessions/{sid}/events") as resp:
        event = None
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                payload = json.loads(line.split(":", 1)[1].strip())
                if event == "partial":
                    print("partial", payload["version"], payload["transcript"])
                elif event == "final":
                    print("FINAL", payload["transcript"])
                    break
# Remote consumers that can't set Authorization (EventSource) POST
# /api/sessions/{sid}/events-ticket first and append ?ticket=<ticket>.
```

---

## Error reference

| Status | When | Notes |
|---|---|---|
| `400` | empty `/upload`, or `/finish` with no chunks; unknown polish model | bad request shape |
| `401` | remote caller, token missing/wrong, or no token configured on the PC | loopback never sees this |
| `404` | unknown `session_id`; `/retranscribe` with no raw audio | |
| `424` | polish failed (LLM hub unreachable) | 424 not 502 so the JSON body survives the Cloudflare tunnel |
| `500` | transcode (ffmpeg) failure | |
| `502` | whisper transcription error | |
| `503` | ffmpeg not installed | install ffmpeg, retry |

For the contract's history — what changed, when, and why — see `git log
-- app/webapp/routers/sessions.py` and the closing issue/PR for each
change; pin the build you integration-tested against via `GET
/api/version` (`git_sha`).
