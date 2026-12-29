/* Recording lifecycle — the app's side of a take: the server session, the
 * chunk upload, the finish call, background-finalise / resume. The mic and the
 * MediaRecorder are the vendored recorder core (_vendored/controls/recorder), which
 * records the moment the mic is granted and holds the audio until the session
 * opens. The states and their legal moves are declared in take.js
 * (idle → starting → recording → finishing → idle); this module drives them.
 *
 * The VU meter + VAD auto-stop live in level.js, the rolling-transcription
 * SSE stream lives in partials.js, and the screen wake lock lives in
 * wakelock.js — this module owns the moves between states and the one
 * teardown (endCapture) that every way out of `recording` goes through.
 */

'use strict';

import { icon } from '../_vendored/shell/icons/icons.js';
import { els, state } from '../state.js';
import { authFetch } from '../api.js';
import {
  formatBytes, isOn, renderTextCard, renderTranscript, showToast, tryAutoCopy, truncate,
} from '../ui.js';
import { refreshHistory } from '../history/history.js';
import { setupLevelMeter, teardownLevelMeter } from './level.js';
import { createLevelSource } from '../_vendored/controls/rec-wave/rec-wave.js';
import { createRecorder } from '../_vendored/controls/recorder/recorder.js';
import { attachMicNotice } from '../_vendored/controls/mic-notice/mic-notice.js';
import { openPartialStream, closePartialStream } from './partials.js';
import { acquireWakeLock, releaseWakeLock } from './wakelock.js';
import { beginTake, endTake, isTake, transition } from './take.js';
import {
  audioConstraintsFor, pressedQuality, recorderEnvFor, trackSettings, voiceProcessing,
} from './quality.js';
import { canCapturePcm, createPcmCapture } from './pcm-capture.js';
import {
  endMeter, handOver, meterTake, releaseMeter, toggleLevelCheck,
} from './peak-meter.js';
import { setTakeDownload } from './download.js';
import { channelsOf, markRecording, openSources, selectedSources } from './sources.js';
import {
  createSecondTrack, listSecondMics, openMicPair, releaseStreams, stampStart,
} from './second-mic.js';
import { listComputerInputs } from './computer-input.js';

// The take's mic notice (input name, level strip, silent-mic warning) is the
// vendored mic-notice; this module only owns when it starts and ends.
let levelSource = null;
let stopNotice = null;

// Built inside the tap: iOS resumes an AudioContext only within a gesture, and
// the stream arrives later, after the permission prompt.
function primeLevelSource() {
  clearTakeLevel();
  levelSource = createLevelSource();
}

function watchTakeLevel(stream) {
  stopNotice = attachMicNotice(els.micNotice, stream, {
    source: levelSource || undefined,
    timer: false,
    onSilent: () => console.info('[recorder] no sound from the input after the first seconds'),
  });
}

// Safe to call at any point, twice, or with no take running.
function clearTakeLevel() {
  if (stopNotice) { stopNotice(); stopNotice = null; }
  if (levelSource) { levelSource.close(); levelSource = null; }
}

// Record-button label states, sentence case: the mic glyph over
// "Record" at rest (matches the idle markup in index.html), a stop square
// over "Stop" while the mic is live, a spinner while the take finishes.
const LABEL_STOP = '<span class="rec-stop" aria-hidden="true"></span>Stop';
const LABEL_BUSY = '<span class="rec-spinner" aria-hidden="true"></span>';

// Append is active when the Append toggle is on, or when this take was
// started via the Resume button (state.forceAppend) — Resume
// continues the transcript no matter how the toggle is set.
export function appendActive() {
  return isOn(els.appendToggle) || state.forceAppend;
}

// When append is active, glue the new take onto the existing
// transcript with a blank-line separator. Otherwise replace.
export function mergeForAppend(prev, next) {
  if (!appendActive()) return next;
  const prevTrimmed = (prev || '').replace(/\s+$/, '');
  if (!prevTrimmed) return next;
  if (!next) return prevTrimmed;
  return prevTrimmed + '\n\n' + next;
}

// ----------------------------------------------------- mic enumeration

export async function populateMics() {
  els.micSelect.innerHTML = '';
  const sysOpt = document.createElement('option');
  sysOpt.value = '';
  sysOpt.textContent = 'System default';
  els.micSelect.appendChild(sysOpt);

  if (!('mediaDevices' in navigator) || !navigator.mediaDevices.enumerateDevices) {
    return;
  }
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const inputs = devices.filter(d => d.kind === 'audioinput');
    for (const d of inputs) {
      const opt = document.createElement('option');
      opt.value = d.deviceId;
      opt.textContent = d.label || `Mic ${opt.value.slice(0, 6)}`;
      if (state.config && state.config.preferred_mic_id === d.deviceId) {
        opt.selected = true;
      }
      els.micSelect.appendChild(opt);
    }
    listSecondMics(inputs);
    listComputerInputs(inputs);
  } catch (err) { /* iOS sometimes refuses pre-grant — fine */ }
}

// ----------------------------------------------------- record flow

export async function onRecordToggle() {
  if (isTake('idle')) return startRecording();
  if (isTake('recording')) return stopRecording('stop');
}

// A failure worth telling the user about; the message is the toast. Anything
// else thrown gets the generic one.
class StartError extends Error {}

// The take in flight: its recorder (the vendored recorder core), the server
// session opening behind the recording, and why it ended if the user did not
// ask. Null between takes.
let activeTake = null;

// Record is the tap: the mic is asked for inside it and the recording UI
// follows the grant. The server session opens behind the recording (see
// openTakeSession), so nothing server-side sits between tap and capture.
async function startRecording({ forceAppend = false } = {}) {
  if (!transition('starting', 'record tapped')) return;
  beginTake({ forceAppend });
  finishNote = '';
  hideResumeButton();
  setTakeDownload(null);
  // Built inside the tap: iOS resumes an AudioContext only within a gesture.
  primeLevelSource();
  els.recordStatus.textContent = 'Requesting mic…';
  // The preset is fixed at the tap, so the switch is locked until the take settles.
  const take = {
    rec: null, session: null, incognito: isOn(els.incognitoToggle), lostReason: '',
    quality: pressedQuality(els.recordQuality), voiceProcessing: 'unknown', pcm: null,
    sources: selectedSources(), channels: null, second: null, startedMs: null,
  };
  activeTake = take;
  lockQuality(true);
  showCapture('');
  // Built inside the tap for the same iOS reason as the level source.
  if (take.quality === 'studio') take.pcm = openPcmCapture(take);
  if (take.sources === 'mics') take.second = openSecondTrack(take);
  take.rec = createRecorder({
    constraints: micConstraints(take.quality),
    env: takeEnv(take, handOver()),
    openSession: signal => openTakeSession(take, signal),
    onRecording: info => onTakeRecording(take, info),
    onEnd: result => onTakeEnded(take, result),
    onError: failStart,
  });
  await take.rec.start();
}

function micConstraints(quality) {
  return { audio: audioConstraintsFor(quality, buildAudioConstraints()) };
}

// What the recorder core builds the take with. A level check already holds the
// inputs, so its stream is the take's: no second request.
function takeEnv(take, checked) {
  const env = take.pcm ? take.pcm.env : recorderEnvFor(take.quality);
  if (take.second) return pairEnv(take, env, checked);
  if (checked) return { ...env, mediaDevices: { getUserMedia: () => checked } };
  if (take.sources === 'mic') return env;
  return { ...env, mediaDevices: { getUserMedia: c => openSources(take.sources, c) } };
}

// Two mics: the first is the take's own stream, its partner the second track's.
function pairEnv(take, env, checked) {
  const getUserMedia = async (constraints) => {
    const stream = await (checked || openMicPair(constraints, take.quality));
    take.second.stream = stream.partner;
    return stream;
  };
  return { ...stampStart(env, (ms) => { take.startedMs = ms; }), mediaDevices: { getUserMedia } };
}

function openSecondTrack(take) {
  return createSecondTrack({
    quality: take.quality,
    pcm: take.quality === 'studio' && canCapturePcm()
      ? createPcmCapture({ onError: () => failSecond(take) }) : null,
    openSession: async () => {
      await take.session;
      return (chunk) => enqueueChunkUpload(chunk, trackQuery(take, 2));
    },
    onLost: () => {
      take.lostReason = 'second-mic-lost';
      stopRecording('second-mic-lost');
    },
    onFail: () => failSecond(take),
  });
}

function failSecond(take) {
  take.lostReason = 'second-mic-failed';
  stopRecording('second-mic-failed');
}

// What a two-mic take's chunk says about itself; null for a single track.
function trackQuery(take, track) {
  if (!take.second) return null;
  const started = track === 1 ? take.startedMs : take.second.startedMs;
  return { track, ...(started && { started_ms: Math.round(started) }) };
}

// The meter's level check, on the inputs a take would ask for now.
export function onLevelCheck() {
  return toggleLevelCheck(() => {
    const sources = selectedSources();
    const constraints = micConstraints(pressedQuality(els.recordQuality));
    if (sources === 'mics') return openMicPair(constraints, pressedQuality(els.recordQuality));
    return sources === 'mic'
      ? navigator.mediaDevices.getUserMedia(constraints)
      : openSources(sources, constraints);
  });
}

// Studio's lossless capture, or null when this browser cannot do it: the take is
// then compressed, and says so.
function openPcmCapture(take) {
  if (!canCapturePcm()) {
    showToast('This browser cannot record lossless: Studio is compressed', 'error');
    return null;
  }
  return createPcmCapture({
    onFormat: ({ sampleRate, channels }) => showCapture(
      // On a two-mic take this is one track's format, not the two mics side by side.
      `${take.second ? 'Mic 1 track: ' : ''}Lossless · ${sampleRate / 1000} kHz · `
      + `${channels} channel${channels === 1 ? '' : 's'}`),
    onError: () => {
      showToast('Lossless capture failed — nothing is being recorded', 'error');
      stopRecording('capture failed');
    },
  });
}

// What the take really captured, under the Quality switch; empty hides it.
export function showCapture(text) {
  els.recordCapture.textContent = text;
  els.recordCapture.hidden = !text;
}

// The mic was refused or the recorder could not be built: nothing was
// recorded, so the take is dropped and the button is usable again.
function failStart(err, stage) {
  console.error(`[recorder] starting the take failed (${stage}):`, err);
  activeTake?.pcm?.close();
  activeTake?.second?.discard();
  activeTake = null;
  lockQuality(false);
  releaseMeter();
  clearTakeLevel();
  // The toast goes; that nothing records must stay in sight.
  els.recordStatus.textContent = err?.userMessage ? `Not recording. ${err.userMessage}` : '';
  const refused = err?.userMessage || 'Mic permission denied';
  showToast(stage === 'mic' ? refused : 'Could not start recording', 'error');
  transition('idle', 'start failed');
}

// The mic is live and the recorder is running: show it. Everything here is
// synchronous; a throw finishes the take the normal way so what was recorded
// is kept.
function onTakeRecording(take, { stream, mime }) {
  try {
    state.mimeType = mime;
    noteCapture(take, stream);
    transition('recording', 'mic live');
    els.recordLabel.innerHTML = LABEL_STOP;
    els.recordTimer.hidden = false;
    els.recordTimer.textContent = '00:00';
    els.recordStatus.textContent = 'Recording…';
    els.recordBtn.setAttribute('aria-pressed', 'true');

    state.partialBaseTranscript =
      (appendActive() && state.transcript)
        ? state.transcript.replace(/\s+$/, '')
        : '';
    state.startedAt = Date.now();
    // Live partials land in the transcript, so show it.
    state.textView = 'transcript';
    renderTextCard();

    watchMicEnd(take, stream);
    markRecording(stream);
    // A pause in a call is no reason to end its recording.
    take.second?.start();
    // A quiet first mic says nothing about the other speaker either.
    if (!runsUnattended(take)) setupLevelMeter(stream, () => stopRecording('silence'));
    watchTakeLevel(stream);
    meterTake(stream);
    acquireWakeLock();
    startTimer();
    // Labels become visible after the grant (iOS), so list the mics again.
    populateMics();
  } catch (err) {
    console.error('[recorder] setting up the live take failed:', err);
    showToast('Recording hit a problem — finishing the take', 'error');
    stopRecording('setup failed');
  }
}

// A call or a two-person recording: a pause or a hidden page does not end it.
function runsUnattended(take) {
  return Boolean(take.second || take.channels?.includes('computer'));
}

function lockQuality(locked) {
  els.secondMic.disabled = locked;
  els.computerInput.disabled = locked;
  for (const control of [els.recordQuality, els.recordSources]) {
    for (const seg of control.querySelectorAll('.segmented-item')) seg.disabled = locked;
  }
}

// What the granted mic really does, stored with the take. A browser may ignore
// the preset's request, which the user has to hear about before recording on.
function noteCapture(take, stream) {
  const settings = trackSettings(stream);
  take.voiceProcessing = voiceProcessing(settings);
  take.channels = channelsOf(stream);
  console.info(`[recorder] quality ${take.quality}: voice processing ${take.voiceProcessing},`
    + ` channels ${settings.channelCount ?? 'unknown'}`);
  if (take.quality !== 'voice' && take.voiceProcessing === 'on') {
    showToast('This browser kept voice processing on', 'error');
  }
}

// Open the take's server session. Chunks recorded before it answers are held
// by the recorder and flushed to the sink returned here, in order. A session
// that never opens leaves the take on the single upload (sendAsOneUpload).
function openTakeSession(take, signal) {
  take.session = openServerSession(take);
  return take.session.then(id => {
    if (signal.aborted) return null;
    state.sessionId = id;
    openPartialStream(id);
    return (chunk) => enqueueChunkUpload(chunk, trackQuery(take, 1));
  });
}

// Clean up a lingering incognito session from the previous take, then create
// this take's. Throws a StartError when the request fails.
async function openServerSession(take) {
  const { incognito } = take;
  await cleanupIncognitoSession();
  try {
    const res = await authFetch('/api/sessions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        language: els.languageSelect.value,
        incognito,
        source: 'webapp',
        quality: take.quality,
        voice_processing: take.voiceProcessing,
        ...(take.channels && { channels: take.channels }),
        ...(take.second && { tracks: 2 }),
      }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const session = await res.json();
    if (incognito) state.incognitoSessionId = session.session_id;
    return session.session_id;
  } catch (err) {
    console.warn('creating the session failed:', err);
    throw new StartError('Could not create session');
  }
}

// Send the whole take as one chunk: the session never opened while recording,
// so the audio only exists in the browser. The session still being created
// is reused; one that failed is tried once more.
async function sendAsOneUpload(take, blob) {
  if (!blob) throw new StartError('Nothing was recorded');
  let id = null;
  try { id = await take.session; } catch (_) { /* tried once while recording */ }
  if (!id) id = await openServerSession(take);
  state.sessionId = id;
  // A lossless take is too large for one request through the tunnel.
  for (const piece of take.pcm ? take.pcm.pieces(blob) : [blob]) {
    enqueueChunkUpload(piece, trackQuery(take, 1));
  }
}

// The second recorder's last chunks must be queued before the take is finished.
async function settleSecondTrack(take) {
  const { second } = take;
  second.stop();
  const result = await second.done;
  if (result.streamed || !result.blob) return;
  for (const piece of second.pcm ? second.pcm.pieces(result.blob) : [result.blob]) {
    enqueueChunkUpload(piece, trackQuery(take, 2));
  }
}

// The mic ending (unplugged, permission revoked) ends the recorder on its own;
// this only names the reason. The listener lives as long as this take.
let stopWatchingMic = null;

function watchMicEnd(take, stream) {
  const tracks = stream.getAudioTracks();
  const onEnded = () => {
    let reason = 'mic-lost';
    if (tracks[0]?.lostSource === 'computer') {
      reason = tracks[0].computerInput ? 'computer-input-lost' : 'computer-lost';
    }
    take.lostReason = reason;
    stopRecording(reason);
  };
  tracks.forEach(t => t.addEventListener('ended', onEnded));
  stopWatchingMic = () => tracks.forEach(t => t.removeEventListener('ended', onEnded));
}

// What the sources of the take just stopped delivered (peak-meter.js), or null.
let captured = null;

// Everything a take owes on the way out of `recording`, whatever ended it:
// a tap, silence, backgrounding, the recorder or the mic. Safe to call twice.
// The recorder core releases the mic itself when the take ends.
function endCapture() {
  stopTimer();
  teardownLevelMeter();
  clearTakeLevel();
  captured = endMeter();
  releaseWakeLock();
  // The /finish call will broadcast a `final` SSE event then close the
  // worker; closing here too frees the connection a fraction earlier.
  closePartialStream();
  if (stopWatchingMic) { stopWatchingMic(); stopWatchingMic = null; }
}

// Why a take ended without the user asking, shown in the status line and a
// toast so it never looks like a normal stop.
const SELF_STOP_NOTES = {
  'recorder-stopped': 'The recorder stopped',
  'mic-lost': 'The mic was disconnected',
  'computer-lost': 'Computer audio sharing stopped',
  'computer-input-lost': 'The computer audio input was disconnected',
  'second-mic-lost': 'The second mic was disconnected',
  'second-mic-failed': 'The second mic stopped recording',
};

// The reason the current take finished, when it was not a normal stop.
let finishNote = '';

function withNote(text) {
  return finishNote ? `${finishNote} — ${text}` : text;
}

// recording → finishing: the button goes busy and the capture is torn down.
// False when the take was not recording (already finishing, or never live).
function beginFinish(reason) {
  if (!transition('finishing', reason)) return false;
  finishNote = SELF_STOP_NOTES[reason] || '';
  if (finishNote) showToast(finishNote + ' — finishing the take', 'error');
  els.recordStatus.textContent = withNote('Uploading…');
  els.recordLabel.innerHTML = LABEL_BUSY;
  els.recordBtn.disabled = true;
  endCapture();
  return true;
}

function stopRecording(reason = 'stop') {
  const take = activeTake;
  if (!take || !beginFinish(reason)) return;
  take.second?.stop();
  try {
    take.rec.stop();
  } catch (err) {
    // The recorder already ended on its own; its stop event settles the take.
    console.warn('[recorder] stop on an ended recorder:', err);
  }
}

// Mobile browsers can't keep a web page recording in the background.
// iOS suspends the page and revokes the mic the moment you switch apps
// or lock the screen; there is no web API to capture audio in the
// background. (Android Chrome can keep a mic-capturing tab alive, but
// relying on that would make the two platforms behave differently.)
// So when the page is backgrounded mid-record we finalise the take
// now — the audio streamed so far is transcribed and saved instead of
// silently lost. With Append on, the next take continues the same
// transcript when the user returns.
// A take of the computer's audio or of two mics is the exception: it is desktop
// only, where the page keeps recording behind whatever is in front.
export function finalizeForBackground({ leaving = false } = {}) {
  if (!isTake('recording')) return;
  if (!leaving && activeTake && runsUnattended(activeTake)) return;
  state.backgroundFinalized = true;
  stopRecording('background');
}

// "Continue this text" — shown only after a take was finalised by
// backgrounding, beside a smaller Record. It starts a fresh take that
// force-appends onto the existing transcript regardless of the
// Append toggle, so the seam across the app-switch is invisible.
export function resumeRecording() {
  if (!isTake('idle')) return;
  startRecording({ forceAppend: true });
}

function showResumeButton() {
  if (els.resumeBtn) els.resumeBtn.hidden = false;
}

export function hideResumeButton() {
  if (els.resumeBtn) els.resumeBtn.hidden = true;
}

// Delays (ms) between retry attempts on a failed /chunk POST. A dropped
// chunk isn't just missing audio — if it's the *first* chunk, the WebM
// container loses its EBML/Segment/Tracks header and the whole take
// becomes unrecoverable by ffmpeg. Retrying
// in-place preserves upload order since chunks are chained.
const CHUNK_RETRY_DELAYS_MS = [300, 800, 1500];

async function uploadChunkOnce(chunk, query) {
  const suffix = query ? `?${new URLSearchParams(query)}` : '';
  const r = await authFetch(`/api/sessions/${state.sessionId}/chunk${suffix}`, {
    method: 'POST',
    headers: { 'Content-Type': chunk.type || state.mimeType || 'audio/webm' },
    body: chunk,
  });
  if (!r.ok) {
    throw new Error(`HTTP ${r.status}: ${await r.text().catch(() => '')}`);
  }
}

// Both tracks share one chain, so the server never takes two chunks of a take at once.
function enqueueChunkUpload(chunk, query = null) {
  state.pendingUploads += 1;
  state.uploadChain = state.uploadChain.then(async () => {
    try {
      let lastErr = null;
      for (let attempt = 0; attempt <= CHUNK_RETRY_DELAYS_MS.length; attempt += 1) {
        try {
          await uploadChunkOnce(chunk, query);
          state.bytesSent += chunk.size;
          lastErr = null;
          break;
        } catch (err) {
          lastErr = err;
          const delay = CHUNK_RETRY_DELAYS_MS[attempt];
          if (delay !== undefined) {
            console.warn(`chunk upload failed, retrying in ${delay}ms`, err);
            await new Promise(res => setTimeout(res, delay));
          }
        }
      }
      if (lastErr) {
        // Every retry exhausted — this chunk is permanently lost. Flag
        // the take so the user knows the transcript may be corrupt
        // instead of silently discarding it.
        state.hadDroppedChunk = true;
        console.error('chunk upload permanently failed after retries', lastErr);
        showToast('Recording upload glitch — audio may be incomplete', 'error');
      }
    } finally {
      state.pendingUploads -= 1;
    }
  });
}

// Waits for every queued chunk to land, showing how many are left; the server
// only transcodes and transcribes once the take is whole.
async function flushUploads() {
  const flushStatus = setInterval(() => {
    if (state.pendingUploads > 0) {
      els.recordStatus.textContent = withNote(
        `Finalising upload · ${state.pendingUploads} chunk${state.pendingUploads === 1 ? '' : 's'} left`);
    }
  }, 200);
  els.recordStatus.textContent = withNote('Finalising upload…');
  try {
    await state.uploadChain;
  } finally {
    clearInterval(flushStatus);
  }
}

// The status line of a take that transcribed.
function doneStatus(take, serverMs, speed) {
  if (state.backgroundFinalized) return 'Saved while you were away — Continue adds to the same text';
  return withNote(take.second
    ? 'Done. The text is Mic 1 only; History can transcribe each track'
    : `Done in ${(serverMs / 1000).toFixed(1)} s · ${speed}× realtime — tap Copy or Polish`);
}

// The recorder core's end of this take (the mic is already released); runs
// once however the take ended. `result.streamed` says the session connected
// and took the chunks as they were recorded, otherwise the whole take is
// `result.blob`.
async function onTakeEnded(take, result) {
  if (activeTake === take) activeTake = null;
  // A recorder that stopped by itself arrives here still `recording`.
  if (isTake('recording')) beginFinish(take.lostReason || 'recorder-stopped');
  // Captured before the finally clears the flag — drives whether the
  // Resume button is offered once this take settles.
  const wasBackgrounded = state.backgroundFinalized;
  try {
    if (!result.streamed) await sendAsOneUpload(take, result.blob);
    if (take.second) await settleSecondTrack(take);
    await flushUploads();
    // The audio is whole on the PC, so it can be downloaded before the text is.
    setTakeDownload(state.sessionId, { tracks: take.second ? 2 : 1, channels: take.channels });

    const elapsedSec = Math.max(0, (Date.now() - state.startedAt) / 1000);
    els.recordStatus.textContent =
      `Server: ffmpeg, then whisper · ${formatDuration(elapsedSec)} of audio…`;
    const t0 = Date.now();
    const translate = isOn(els.translateToggle);
    const finishUrl =
      `/api/sessions/${state.sessionId}/finish` +
      `?language=${encodeURIComponent(els.languageSelect.value)}` +
      `&translate=${translate ? 'true' : 'false'}`;
    if (translate) {
      els.recordStatus.textContent =
        `Server: ffmpeg, then translate (cold-start ~5 s on first call)…`;
    }
    const r = await authFetch(finishUrl, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        duration_seconds: elapsedSec, ...(captured && { capture: captured }),
      }),
      // When the take is being finalised because the app was backgrounded,
      // keepalive lets the request outlive an iOS page freeze/discard.
      keepalive: state.backgroundFinalized,
    });
    if (!r.ok) {
      const text = await r.text();
      throw new Error(text || `${r.status}`);
    }
    const data = await r.json();
    const serverMs = Date.now() - t0;
    if (data.silent) {
      // Recording was below the silence threshold — whisper was skipped
      // so it can't hallucinate. Don't touch the transcript box; the
      // user may still have accumulated text from earlier takes.
      els.recordStatus.textContent = take.second
        ? 'Mic 1 was silent: open the take in History to transcribe each track'
        : `Empty audio (${data.dbfs} dBFS) — skipped`;
      showToast(take.second ? 'Mic 1 was silent' : 'Empty audio — nothing transcribed');
      // The second mic of a pair may still hold a voice.
      if (!take.second) setTakeDownload(null);
      refreshHistory();
      return;
    }
    // Merge against the pre-take base, not state.transcript (which
    // already includes any partial that arrived via SSE — using it
    // would double-append the take onto the base prefix). The take
    // already lives on disk, so renderTranscript's saveTranscript
    // rule is correct here too (saving again would duplicate it).
    renderTranscript(
      mergeForAppend(state.partialBaseTranscript, data.transcript || ''),
      { at: new Date(), seconds: elapsedSec },
    );
    // Auto-copy reads from the textarea so what lands on the clipboard
    // is exactly what's on screen — including the merged accumulator
    // when Append is on.
    const transcriptForCopy = els.transcript.value;
    if (transcriptForCopy) await tryAutoCopy(transcriptForCopy, els.copyText);
    const speed = elapsedSec > 0 ? (elapsedSec / (serverMs / 1000)).toFixed(1) : '?';
    els.recordStatus.textContent = doneStatus(take, serverMs, speed);
    refreshHistory();
  } catch (err) {
    console.error(err);
    if (err instanceof StartError) {
      // No session ever opened, so the audio never left the browser.
      els.recordStatus.textContent = 'Failed — this take was not saved';
      showToast(err.message, 'error');
    } else {
      els.recordStatus.textContent = 'Failed — recording is still on the PC, see History';
      showToast('Transcribe failed: ' + truncate(err.message || String(err), 120), 'error');
    }
    refreshHistory();
  } finally {
    els.recordBtn.disabled = false;
    lockQuality(false);
    releaseMeter();
    els.recordLabel.innerHTML = icon('mic') + 'Record';
    els.recordTimer.hidden = true;
    els.recordBtn.setAttribute('aria-pressed', 'false');
    finishNote = '';
    transition('idle', 'take settled');
    renderTextCard();
    endTake();
    // Offer the one-tap continue only when this take ended because the
    // app was backgrounded and there is a transcript to continue.
    if (wasBackgrounded && state.transcript) showResumeButton();
  }
}

function buildAudioConstraints() {
  const wantBuiltin = isOn(els.forceBuiltinMic);
  const deviceId = els.micSelect.value;
  if (deviceId) return { deviceId: { exact: deviceId } };
  if (wantBuiltin) {
    // best-effort: if labels are visible, prefer one whose label hints "built-in"
    const opts = Array.from(els.micSelect.options).filter(o => o.value);
    const hit = opts.find(o => /built[- ]?in|iphone microphone|internal/i.test(o.textContent));
    if (hit) return { deviceId: { exact: hit.value } };
  }
  return true;
}

// ----------------------------------------------------- timer

function startTimer() {
  state.timer = setInterval(() => {
    const elapsedMs = Date.now() - state.startedAt;
    const elapsed = Math.floor(elapsedMs / 1000);
    const mm = String(Math.floor(elapsed / 60)).padStart(2, '0');
    const ss = String(elapsed % 60).padStart(2, '0');
    els.recordTimer.textContent = `${mm}:${ss}`;
    // Don't trample the VAD status line during its update window —
    // peak / silence readouts would flicker every 250 ms otherwise.
    if (Date.now() >= state.vadStatusOwnedUntil) {
      els.recordStatus.textContent =
        `Recording · ${formatBytes(state.bytesSent)} streamed to PC`;
    }
  }, 250);
}

function formatDuration(sec) {
  if (sec < 60) return `${sec.toFixed(1)} s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec - m * 60);
  return `${m}m ${s}s`;
}

function stopTimer() {
  if (state.timer) clearInterval(state.timer);
  state.timer = null;
}

export async function cleanupIncognitoSession() {
  const id = state.incognitoSessionId;
  if (!id) return;
  state.incognitoSessionId = null;
  try {
    await authFetch(`/api/sessions/${id}`, { method: 'DELETE' });
  } catch (_) {
    // best-effort — server-side retention will reap it eventually
  }
}
