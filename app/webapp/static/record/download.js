/* Download a take's audio: one sheet (as recorded, as WAV or through an
 * export preset), opened from the recorder card (the take just made), a History take's menu and its sheet.
 *
 * The file is fetched with the bearer token and handed to the browser as a
 * blob, because a plain link could not send the header.
 */

'use strict';

import { els, state } from '../state.js';
import { authFetch, attachmentName, readErrorMessage } from '../api.js';
import { showToastFor } from '../ui.js';
import { initTrim, resetTrim, setTrimTrack, trimParams } from './trim.js';
import { takeTracks } from './tracks.js';

// The browser reads the blob after the click returns, so the URL outlives it.
const REVOKE_AFTER_MS = 60000;

const TWO_MICS_NOTE = 'WAV and processed copies are padded so both tracks start together; '
  + 'As recorded is not. Two devices still drift apart over a long take.';
const CHANNELS_NOTE = 'Both is one file with a source on each side: mic left, computer right. '
  + 'A single source is a WAV or processed copy of it alone.';

// The take the sheet downloads, and the button that opened it (null from a
// menu): the toast is shown where that button can be seen. `twoMics` says a
// source is a master of its own, not a channel of one.
let sheetId = null;
let sheetOrigin = null;
let twoMics = false;

export function openDownloadSheet(id, origin = null, take = {}) {
  sheetId = id;
  sheetOrigin = origin;
  twoMics = take.tracks > 1;
  // Two mics are two files, so there is no one file of both to hand out.
  const tracks = takeTracks(take).filter((t) => !(twoMics && t.source === 'both'));
  els.downloadTracks.hidden = !tracks.length;
  els.downloadTracksNote.textContent = twoMics ? TWO_MICS_NOTE : CHANNELS_NOTE;
  for (const seg of els.downloadTrack.querySelectorAll('.segmented-item')) {
    const track = tracks.find((t) => t.source === seg.dataset.source);
    seg.hidden = !track;
    seg.textContent = track ? sourceName(track) : '';
  }
  pickDownloadSource(tracks[0]?.source || 'both');
  resetTrim(id, pickedTrack());
  els.downloadSheet.showModal();
}

// "Track 1 (mic)": the number the file name carries, and what it holds.
function sourceName({ source, label }) {
  return source === 'both' ? label : `Track ${source} (${label.toLowerCase()})`;
}

// The recorder card's button: shown once a take's audio is on the PC, whatever
// its transcription does; null hides it, as for a take that turned out empty.
export function setTakeDownload(id, take = {}) {
  state.downloadId = id;
  state.downloadTake = take;
  els.takeDownload.hidden = !id;
}

// The `track` the picked source asks the server for; '' for the whole take.
function pickedTrack() {
  const seg = els.downloadTrack.querySelector('[aria-pressed="true"]');
  return !els.downloadTracks.hidden && seg.dataset.source !== 'both' ? seg.dataset.source : '';
}

function pickDownloadSource(source) {
  for (const seg of els.downloadTrack.querySelectorAll('.segmented-item')) {
    seg.setAttribute('aria-pressed', String(seg.dataset.source === source));
  }
  // One channel cut out of a file has no untouched original.
  const cutOut = !twoMics && source !== 'both';
  els.downloadSheet.querySelector('[data-format="original"]').hidden = cutOut;
  els.downloadOriginalNote.hidden = cutOut;
}

async function download({ format, preset }) {
  const id = sheetId;
  const origin = sheetOrigin;
  if (!id) return;
  showToastFor(origin, 'Preparing download…');
  try {
    // As recorded is the master itself, so trim and silence cutting skip it.
    const edit = format === 'original' ? {} : trimParams();
    const query = new URLSearchParams({ ...(preset ? { preset } : { format }), ...edit });
    const track = pickedTrack();
    if (track) query.set('track', track);
    const r = await authFetch(`/api/sessions/${id}/audio?${query}`);
    if (!r.ok) throw new Error(await readErrorMessage(r));
    const url = URL.createObjectURL(await r.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = attachmentName(r, 'take');
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), REVOKE_AFTER_MS);
    const chain = r.headers.get('x-export-chain');
    const said = [chain && `Applied: ${chain}`, r.headers.get('x-track-alignment')].filter(Boolean);
    if (said.length) showToastFor(origin, said.join('. '));
  } catch (err) {
    console.warn('download failed:', err);
    showToastFor(origin, 'Download failed: ' + (err.message || err), 'error');
  }
}

export function initDownloadSheet() {
  const dlg = els.downloadSheet;
  initTrim();
  dlg.querySelector('.detail-close').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  for (const btn of dlg.querySelectorAll('[data-format], [data-preset]')) {
    btn.addEventListener('click', () => {
      dlg.close();
      download(btn.dataset);
    });
  }
  els.downloadTrack.addEventListener('click', (e) => {
    const seg = e.target.closest('.segmented-item');
    if (!seg) return;
    pickDownloadSource(seg.dataset.source);
    setTrimTrack(pickedTrack());
  });
  els.takeDownload.addEventListener('click', () => {
    openDownloadSheet(state.downloadId, els.takeDownload, state.downloadTake);
  });
}
