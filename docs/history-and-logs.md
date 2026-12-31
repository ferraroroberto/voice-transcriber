# History, cleanup and logs

## History and cleanup

Every recording lands in `archive/YYYY/MM/DD/HH-MM-SS-<id>/` with
`raw.webm`, transcoded `audio.wav`, `transcript.txt`, `polished.txt`,
and `meta.json`. `raw.webm` is the master, kept as recorded (`raw.wav` for a lossless Studio take, about 1 GB per hour in stereo; a two-mic take adds `raw2.webm` or `raw2.wav`); `audio.wav` is the 16 kHz mono copy made for Whisper, and `meta.json` names the master's format. The directory is gitignored. When `VOICE_TRANSCRIBER_DATA_DIR` is set (the test suite, the e2e harness and the design-review synthetic instance set it to a temp folder) the archive lives at `<that dir>/archive` instead, so a disposable instance never lists the checkout's real takes. Retention has two windows,
both swept on app start and set in `webapp_config.json`:

- **Audio** (`raw.webm` or `raw.wav`, their `raw2` pair, `audio.wav`) is deleted once a take is older
  than `history_retention_days` (default 30; Settings › Keep audio for).
  The rolling transcription's scratch copies (`partial.wav`, `partial_raw.*`)
  are removed after each pass; app start also removes any that a killed
  process left behind, in kept takes too.
- **Text** (`transcript.txt`, `polished.txt`, `meta.json`) stays until
  `transcript_retention_days` (default 365), then the whole folder is
  deleted. The text window is never shorter than the audio window, and an
  [incognito](webapp-usage.md#incognito-mode) take is deleted at the audio
  window.

A **kept** take (the take sheet's *Keep this take*, `PUT
/api/sessions/{id}/kept` with `{"kept": true}`) is skipped by both windows and
by `DELETE /api/sessions/older-than/{days}`, which reports how many it left
alone as `skipped_kept`. A lock marks it in History; releasing it returns the
take to normal retention. Delete take and Delete all still remove it.

A take past the audio window stays in History as text only: Copy and the
facts work, *Redo transcription* is hidden, and `POST
/api/sessions/{id}/retranscribe` answers `404`.

History lives on its **own tab** in the bottom navigation (fleet nav
contract) and refreshes itself every time you open it. It opens on the
**Latest take** card: the newest take, whatever app it came from, with a
full-width **Copy** (the full text from disk) and a ⋮ menu.
Below it, the other takes sit in **day groups** (Today, Yesterday, then
weekday and date), one line each: the time, the start of the text, and a
meta line such as `61 words · 0:27 · This app`. The list loads the **10
newest** entries, and **Show older takes** at the bottom loads the next
10, continuing a day's group rather than repeating its heading.

On a wide desktop window (1100px or more, with a mouse) the nav becomes
a left rail, **Record** puts the recorder beside its Text card, and
**History** shows the picked take (the same full text, Copy, Redo, facts
and Delete as the phone's sheet) beside the list, opening on the newest
take. Settings keeps its centred column.

Each row names its source in plain text: *This app* for takes dictated
in this UI, or a consumer's own label (e.g. `my-app`) for
transcriptions triggered by another app through the
[session API](consuming-the-session-api.md). The server's generic
fallback `api` names the transport rather than the app, so a row hides
it, and the take's sheet shows it verbatim. A take in a language other
than the default carries a small language chip (e.g. `ES`). History is
the single attributable source of truth for transcription across the
fleet — externally triggered takes are captured *and* identifiable,
not just recoverable on disk.

A `Today: N takes · X wpm · ~Y min saved` line closes the Latest take
card — today's take count, an estimated dictation speed, and how
long that would have taken to type by hand (assuming a ~40 wpm typing
baseline; both figures are estimates, not precise measurements). It
reads `📊 No takes yet today` until the first completed take of the
day.

**Select** (on the first day's heading) turns the list into a picker:
tapping a row ticks it instead of opening it, and a bar at the bottom
offers **Copy**, which joins the picked takes' full text oldest first
with a blank line between them, and **Cancel**. **Delete all takes…**,
at the foot of Settings, deletes every saved recording after a confirmation
sheet.

Each row follows the fleet's action-row pattern — the time on the left,
the take in the middle, one overflow button on the right:

- **Tap the take's text** (on a row or on the Latest take card) — opens the
  take: on a phone a sheet, on a wide window the pane beside the list.
- **The open take** holds the full text with one **Copy**, an audio player for
  the recording, and its numbers: *Length*, *Words*, *Recorded* and *File size*
  (the server's size of the file on disk; a two-mic take says it counts both
  tracks; Share audio sends mic 1). A take with two sources can be played as
  *Both* or one of them. One row holds *Share text*, *Share audio* and
  *Download*, and the header's **⋮** holds *Redo transcription* (re-runs
  whisper on the saved audio), *Transcribe each channel* and *Keep this take*
  (a kept take shows a *Kept* chip by the title). Then *Language* (a select preset to the take's
  language, so a take dictated in the wrong one is redone in the right one),
  *Source*, *Quality* and *Served by*. *Delete take* is last, below those
  facts, as a red button: the
  first tap turns it into *Tap again to delete*, the second calls
  `DELETE /api/sessions/{id}` to remove that one take.
- **⋮ menu** — the same actions without opening the take: *Copy* (the full text
  from disk), *Share text*, *Share audio*, *Download audio*, *Keep this take*,
  *Redo transcription* and *Delete* (last, in red: it opens the take with its
  Delete already armed, so the second tap there confirms). It also has *Open
  take*, *Copy as Markdown* (the take as a bullet, later lines indented),
  *Send to task-os* (shown once **Settings → History → Send to task-os** is on,
  it makes the take an Inbox task) and *Refresh*.
- **Sharing** — *Share text* hands the text to the OS share sheet (copied
  instead if the browser refuses). *Share audio* hands it the recording file.
  Each is shown only where the browser can do it, and the audio actions and
  player go once the take's audio is past its retention. The open take fetches
  the recording when it opens, so its *Share audio* works on the first tap; a
  recording over 25 MB waits for *Load audio*. From the menu a slow fetch can
  outlive the tap, and the take then opens so a second tap shares it.

Every tab's header carries one live line beside its title: Record shows
the dictation language, or the one exception that applies (in order:
*Transcription offline*, Incognito, the Translate route, *Polish
unavailable*); History shows *N takes · kept D days*; Settings shows *All
services up* or names the first failing service.

### Persistent activity log

Unlike `archive/` (audio pruned after 30 days, text after 365), every session-lifecycle event
— created, transcribed, transcribe/polish failures, polished, deleted —
is also written to a separate, much longer-lived SQLite log, retained
for 365 days and pruned on boot. It lives outside the git
checkout, at `C:\sqlite\voice-transcriber\activity.sqlite3` by default
— resolved by `src/runtime_data.py`, overridable (highest precedence
first) via `VT_ACTIVITY_DB_PATH` (full file path), `VOICE_TRANSCRIBER_DATA_DIR`
(this app's own data directory), or `FLEET_DATA_ROOT` (the fleet-wide
root; the app's directory is `<root>/voice-transcriber`). Because that
path is outside the checkout, it's invisible to `git ls-files` and
needs its own backup source. This is what backs
the analytics line above, and it's also where to look for *why*
something failed after its archive folder is long gone: `GET
/api/activity` (optional `event_type` / `since` epoch-seconds /
`limit` query params, newest first) returns the raw event trail. No
dedicated UI page for it yet — it's an API, curl or open it in a
browser.

### Usage log

The app records which views and controls get used, and on which device
class, so a design review reads real frequency instead of asking. The
vendored `usage-log` client posts batched events to this app's own origin
only; the vendored `src/usage_log.py` router stores them in
`usage.sqlite3` beside the activity log (same runtime-data directory,
override with `VT_USAGE_DB_PATH`). It sits behind the same bearer-token
gate as every other `/api` route. Controls opt in with a constant
`data-track="<id>"`; each tab and Settings is reported as a view. Never
recorded: transcripts, file names, audio details, query strings, IPs or
the raw user-agent (only event kind, view or control id, a per-visit
session id, device class and timestamps). `GET /api/usage/summary`
returns the counts.

## Data structure

Settings > Data structure shows how the two databases above are built: one
row each, opening a sheet with the tables as a list or a diagram, and Copy
Mermaid. `GET /api/schema` reads the files each time Settings opens, behind
the same bearer-token gate as the rest of `/api`. It sends table, column and
index names, types and links, never a row or a file path, and creates nothing
beside a database. A database that has not been written yet reads Unknown.
The viewer is the vendored `data-structure` component with
`src/schema_routes.py`; `app/webapp/server.py` declares the two files.

