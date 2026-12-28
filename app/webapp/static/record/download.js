/* Download a take's audio: one sheet (as recorded, as WAV or through an
 * export preset), opened from the recorder card (the take just made), a History take's menu and its sheet.
 *
 * The file is fetched with the bearer token and handed to the browser as a
 * blob, because a plain link could not send the header.
 */

'use strict';

import { els, state } from '../state.js';
import { authFetch, readErrorMessage } from '../api.js';
import { showToastFor } from '../ui.js';
import { initTrim, resetTrim, setTrimTrack, trimParams } from './trim.js';

// The browser reads the blob after the click returns, so the URL outlives it.
const REVOKE_AFTER_MS = 60000;

// The take the sheet downloads, and the button that opened it (null from a
// menu): the toast is shown where that button can be seen.
let sheetId = null;
let sheetOrigin = null;

export function openDownloadSheet(id, origin = null, tracks = 1) {
  sheetId = id;
  sheetOrigin = origin;
  els.downloadTracks.hidden = !(tracks > 1);
  pickTrack('1');
  resetTrim(id);
  els.downloadSheet.showModal();
}

// The recorder card's button: shown once a take's audio is on the PC, whatever
// its transcription does; null hides it.
export function setTakeDownload(id, tracks = 1) {
  state.downloadId = id;
  state.downloadTracks = tracks;
  els.takeDownload.hidden = !id;
}

function pickTrack(track) {
  for (const seg of els.downloadTrack.querySelectorAll('.segmented-item')) {
    seg.setAttribute('aria-pressed', String(seg.dataset.mic === track));
  }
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
    if (!els.downloadTracks.hidden) {
      query.set('track', els.downloadTrack.querySelector('[aria-pressed="true"]').dataset.mic);
    }
    const r = await authFetch(`/api/sessions/${id}/audio?${query}`);
    if (!r.ok) throw new Error(await readErrorMessage(r));
    const named = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') || '');
    const url = URL.createObjectURL(await r.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = named ? named[1] : 'take';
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
    pickTrack(seg.dataset.mic);
    setTrimTrack(seg.dataset.mic);
  });
  els.takeDownload.addEventListener('click', () => {
    openDownloadSheet(state.downloadId, els.takeDownload, state.downloadTracks);
  });
}
