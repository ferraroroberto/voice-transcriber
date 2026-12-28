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

// The browser reads the blob after the click returns, so the URL outlives it.
const REVOKE_AFTER_MS = 60000;

// The take the sheet downloads, and the button that opened it (null from a
// menu): the toast is shown where that button can be seen.
let sheetId = null;
let sheetOrigin = null;

export function openDownloadSheet(id, origin = null) {
  sheetId = id;
  sheetOrigin = origin;
  els.downloadSheet.showModal();
}

// The recorder card's button: shown once a take's audio is on the PC, whatever
// its transcription does; null hides it.
export function setTakeDownload(id) {
  state.downloadId = id;
  els.takeDownload.hidden = !id;
}

async function download({ format, preset }) {
  const id = sheetId;
  const origin = sheetOrigin;
  if (!id) return;
  showToastFor(origin, 'Preparing download…');
  try {
    const r = await authFetch(`/api/sessions/${id}/audio?${new URLSearchParams(preset ? { preset } : { format })}`);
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
    if (chain) showToastFor(origin, `Applied: ${chain}`);
  } catch (err) {
    console.warn('download failed:', err);
    showToastFor(origin, 'Download failed: ' + (err.message || err), 'error');
  }
}

export function initDownloadSheet() {
  const dlg = els.downloadSheet;
  dlg.querySelector('.detail-close').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  for (const btn of dlg.querySelectorAll('[data-format], [data-preset]')) {
    btn.addEventListener('click', () => {
      dlg.close();
      download(btn.dataset);
    });
  }
  els.takeDownload.addEventListener('click', () => {
    openDownloadSheet(state.downloadId, els.takeDownload);
  });
}
