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
let cached = null;   // { id, format, file }
let shown = null;    // { id, url, format }

// Whether this browser's share sheet takes audio files at all.
export function canShareAudio() {
  if (typeof navigator.share !== 'function' || typeof navigator.canShare !== 'function') return false;
  return ['take.m4a:audio/mp4', 'take.wav:audio/wav'].some((probe) => {
    const [name, type] = probe.split(':');
    return navigator.canShare({ files: [new File([new Uint8Array(1)], name, { type })] });
  });
}

async function fetchAudio(id, format = 'original') {
  if (cached && cached.id === id && cached.format === format) return cached.file;
  const r = await authFetch(`/api/sessions/${encodeURIComponent(id)}/audio?format=${format}`);
  if (!r.ok) throw new Error(await readErrorMessage(r));
  const blob = await r.blob();
  let name = attachmentName(r, 'take');
  // Share sheets judge a file by its extension, and `.webm` reads as video.
  if (blob.type.startsWith('audio/webm')) name = name.replace(/\.webm$/, '.weba');
  const file = new File([blob], name, { type: blob.type });
  cached = { id, format, file };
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
  note('Loading audio…');
  try {
    const file = await fetchAudio(mine.id, format);
    if (shown !== mine) return;   // closed, or another take opened meanwhile
    if (mine.url) URL.revokeObjectURL(mine.url);
    mine.url = URL.createObjectURL(file);
    mine.format = format;
    els.takeAudio.src = mine.url;
    els.takeAudio.hidden = false;
    note('');
  } catch (err) {
    console.warn('take audio failed:', err);
    if (shown === mine) note("Couldn't load the audio");
  }
}

// Point the player at `take`; hidden once the take has no audio left.
export function showTakeAudio(take) {
  clearPlayer();
  shown = null;
  els.takePlayer.hidden = take.has_audio === false;
  if (els.takePlayer.hidden) return;
  shown = { id: take.session_id, url: '', format: 'original' };
  const inHand = cached && cached.id === take.session_id;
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
    if (!(cached && cached.id === id)) showToastFor(btn, 'Preparing audio…');
    let file = cached && cached.id === id ? cached.file : await fetchAudio(id);
    if (!navigator.canShare({ files: [file] })) file = await fetchAudio(id, 'wav');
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
