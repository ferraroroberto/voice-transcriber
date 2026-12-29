/* The open take's audio: the player in the take card and Share audio.
 *
 * An <audio src> cannot send the bearer token, so the recording is fetched
 * into a File and played from a blob URL. The same File is what the share
 * sheet gets: the browser only opens it shortly after a tap, so a file that is
 * already here shares on the first one.
 */

'use strict';

import { els } from '../state.js';
import { authFetch, attachmentName, readErrorMessage } from '../api.js';
import { formatBytes, showToastFor } from '../ui.js';

// A voice take is well under this. A long lossless one is not, so opening it
// waits for a tap before pulling it over the network.
const AUTO_LOAD_MAX_BYTES = 25e6;

// The last recording fetched, and the take the player shows.
let cached = null;   // { id, path, file }
let shown = null;    // { id, url, format, take, source }

// Whether this browser's share sheet takes audio files at all.
export function canShareAudio() {
  if (typeof navigator.share !== 'function' || typeof navigator.canShare !== 'function') return false;
  return ['take.m4a:audio/mp4', 'take.wav:audio/wav'].some((probe) => {
    const [name, type] = probe.split(':');
    return navigator.canShare({ files: [new File([new Uint8Array(1)], name, { type })] });
  });
}

// The sources a take can be played as, or none when there is only one.
function sourceNames(take) {
  if (take.tracks > 1) return ['Both', 'Mic 1', 'Mic 2'];
  return take.channels?.length > 1 ? ['Both', 'Mic', 'Computer'] : [];
}

// Where the player reads `source` from. A mixed pair of tracks and a lone
// channel are built by the server; the rest is a master on its disk.
function sourcePath(take, source, format) {
  const twoTracks = take.tracks > 1;
  if (twoTracks ? source === 'both' : source !== 'both') return `listen?source=${source}`;
  return `audio?format=${format}${twoTracks ? `&track=${source}` : ''}`;
}

const inHandPath = (id, path) => cached?.id === id && cached.path === path;

async function fetchAudio(id, path = 'audio?format=original') {
  if (inHandPath(id, path)) return cached.file;
  const r = await authFetch(`/api/sessions/${encodeURIComponent(id)}/${path}`);
  if (!r.ok) throw new Error(await readErrorMessage(r));
  const blob = await r.blob();
  let name = attachmentName(r, 'take');
  // Share sheets judge a file by its extension, and `.webm` reads as video.
  if (blob.type.startsWith('audio/webm')) name = name.replace(/\.webm$/, '.weba');
  const file = new File([blob], name, { type: blob.type });
  cached = { id, path, file };
  return file;
}

function note(text) {
  els.takeAudioNote.textContent = text;
  els.takeAudioNote.hidden = !text;
}

function clearPlayer() {
  els.takeAudio.pause();
  els.takeAudio.removeAttribute('src');
  els.takeAudio.load();
  els.takeAudio.hidden = true;
  els.takeAudioLoad.hidden = true;
  note('');
  if (shown && shown.url) URL.revokeObjectURL(shown.url);
}

async function play(mine, format) {
  const { source } = mine;
  const path = sourcePath(mine.take, source, format);
  note('Loading audio…');
  try {
    const file = await fetchAudio(mine.id, path);
    // Closed, or another take or source picked meanwhile.
    if (shown !== mine || mine.source !== source) return;
    if (mine.url) URL.revokeObjectURL(mine.url);
    mine.url = URL.createObjectURL(file);
    // A file the server built is already WAV: there is no other copy to try.
    mine.format = path.startsWith('listen') ? 'wav' : format;
    els.takeAudio.src = mine.url;
    els.takeAudio.hidden = false;
    note('');
  } catch (err) {
    console.warn('take audio failed:', err);
    if (shown === mine && mine.source === source) note("Couldn't load the audio");
  }
}

function showTracks(take) {
  const names = sourceNames(take);
  els.takeTracks.hidden = !names.length;
  els.takeTracks.querySelectorAll('.segmented-item').forEach((btn, i) => {
    btn.textContent = names[i] || '';
    btn.setAttribute('aria-pressed', String(i === 0));
  });
}

function pickSource(btn) {
  if (!shown || shown.source === btn.dataset.source) return;
  shown.source = btn.dataset.source;
  for (const b of els.takeTracks.children) b.setAttribute('aria-pressed', String(b === btn));
  els.takeAudio.pause();
  els.takeAudio.hidden = true;
  els.takeAudioLoad.hidden = true;
  play(shown, 'original');
}

// Point the player at `take`; hidden once the take has no audio left.
export function showTakeAudio(take) {
  clearPlayer();
  shown = null;
  els.takePlayer.hidden = take.has_audio === false;
  if (els.takePlayer.hidden) return;
  shown = { id: take.session_id, url: '', format: 'original', take, source: 'both' };
  showTracks(take);
  const inHand = inHandPath(take.session_id, sourcePath(take, shown.source, 'original'));
  if (!inHand && take.audio_bytes > AUTO_LOAD_MAX_BYTES) {
    els.takeAudioLoad.hidden = false;
    els.takeAudioLoad.querySelector('.take-audio-load-label').textContent =
      `Load audio (${formatBytes(take.audio_bytes)})`;
    return;
  }
  play(shown, 'original');
}

export function releaseTakeAudio() {
  clearPlayer();
  shown = null;
  cached = null;
}

export function initTakeAudio() {
  els.takeTracks.addEventListener('click', (e) => {
    const btn = e.target.closest('.segmented-item');
    if (btn) pickSource(btn);
  });
  els.takeAudioLoad.addEventListener('click', () => {
    els.takeAudioLoad.hidden = true;
    if (shown) play(shown, 'original');
  });
  // A browser that cannot decode the master (webm on an older iPhone) gets
  // the WAV copy.
  els.takeAudio.addEventListener('error', () => {
    if (!shown || !shown.url) return;
    if (shown.format === 'original') play(shown, 'wav');
    else note("This browser can't play the recording");
  });
  // A recorder's webm carries no length, so the player cannot seek until it
  // has been sent to the end once.
  els.takeAudio.addEventListener('loadedmetadata', () => {
    if (els.takeAudio.duration !== Infinity) return;
    els.takeAudio.addEventListener('timeupdate', () => { els.takeAudio.currentTime = 0; }, { once: true });
    els.takeAudio.currentTime = Number.MAX_SAFE_INTEGER;
  });
}

/* Share the recording file. Resolves 'lapsed' when fetching it took so long
 * that the browser no longer counts the tap: the file is then in hand, and the
 * next tap shares it. `btn` places the toast. */
export async function shareTakeAudio(id, btn = null) {
  try {
    // Always the recording itself, whichever source the player is on.
    if (!inHandPath(id, 'audio?format=original')) showToastFor(btn, 'Preparing audio…');
    let file = await fetchAudio(id);
    if (!navigator.canShare({ files: [file] })) file = await fetchAudio(id, 'audio?format=wav');
    if (!navigator.canShare({ files: [file] })) {
      showToastFor(btn, "This browser can't share the recording", 'error');
      return 'unsupported';
    }
    await navigator.share({ files: [file] });
    return 'shared';
  } catch (err) {
    if (err && err.name === 'AbortError') return 'cancelled';
    if (err && err.name === 'NotAllowedError') return 'lapsed';
    console.warn('share audio failed:', err);
    showToastFor(btn, 'Share failed: ' + (err.message || err), 'error');
    return 'failed';
  }
}
