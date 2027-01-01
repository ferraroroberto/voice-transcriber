/* The open take and what can be done with one take: copy, share, send, keep,
 * redo and delete (the list's kebab runs the same functions), and the take
 * sheet itself (the detail pane on a wide window).
 */

'use strict';

import { els, state } from '../state.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { isTake } from '../record/take.js';
import { openDownloadSheet, setTakeDownload } from '../record/download.js';
import { authFetch } from '../api.js';
import {
  capitalize, copyText, formatBytes, formatWhen, hideToast, renderTextCard, renderTranscript,
  showToast, showToastFor,
} from '../ui.js';
import { mergeForAppend } from '../record/recorder.js';
import { refreshHistory, renderHistory } from './history.js';
import {
  canShareAudio, initTakeAudio, releaseTakeAudio, shareTakeAudio, showTakeAudio,
} from './take-audio.js';

const sheetMenu = createRowMenu();

// The wide layout (design.md layout.wide): the same condition as the
// vendored nav's left rail. There the take sheet's card is shown in place,
// beside the list, instead of in a modal.
export const wideLayout = window.matchMedia('(min-width: 1100px) and (pointer: fine)');

export function languageIso(lang) {
  if (!lang) return '';
  const wanted = String(lang).toLowerCase();
  const hit = ((state.config && state.config.languages) || []).find(
    (l) => typeof l === 'object' && (l.iso === wanted || String(l.label).toLowerCase() === wanted)
  );
  return hit ? hit.iso : '';
}

// Full text of a take. The list payload only carries 200-char previews, so
// fetch on demand: what the user pastes matches what's on disk.
export async function fetchTakeText(id) {
  const r = await authFetch(`/api/sessions/${id}/text`);
  if (!r.ok) throw new Error(await r.text());
  const data = await r.json();
  return data.polished || data.transcript || '';
}

// One take as a Markdown list item: continuation lines are indented so a
// multi-line take stays inside its bullet when pasted into notes or a task.
function asMarkdownBullet(text) {
  const lines = text.trim().split(/\r?\n/);
  return '- ' + lines.map((l, i) => (i && l ? '  ' + l : l)).join('\n');
}

export async function copyTakeAsMarkdown(id) {
  try {
    const full = await fetchTakeText(id);
    if (!full.trim()) {
      showToast('This take has no text', 'error');
      return;
    }
    if (await copyText(asMarkdownBullet(full))) showToast('Copied as Markdown');
  } catch (err) {
    showToast('Copy failed: ' + (err.message || err), 'error');
  }
}

// One tap makes the take an Inbox task. The server does the call (task-os
// trusts the PC, not the phone) and sends the same take only once, so a
// second tap says so instead of making a duplicate.
export async function sendTakeToTaskOs(id) {
  try {
    const r = await authFetch(`/api/sessions/${id}/task-os`, { method: 'POST' });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    showToast(data.outcome === 'created' ? 'Sent to task-os' : 'Already in task-os');
  } catch (err) {
    showToast("Couldn't send to task-os: " + (err.message || err), 'error');
  }
}

// The OS share sheet, with the full text rather than the preview. Closing the
// sheet is a choice, not an error; a browser that refuses the share (the tap's
// activation can lapse during the fetch) gets the text on the clipboard.
export async function shareText(id, btn = null) {
  let full;
  try {
    full = (await fetchTakeText(id)).trim();
  } catch (err) {
    showToastFor(btn, 'Share failed: ' + (err.message || err), 'error');
    return;
  }
  if (!full) {
    showToastFor(btn, 'This take has no text', 'error');
    return;
  }
  try {
    await navigator.share({ text: full });
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    if (await copyText(full, btn)) showToastFor(btn, 'Share unavailable — copied instead');
  }
}

// From the menu a slow fetch outlives the tap: the take then opens with the
// file in hand, and its own Share audio sends it.
export async function shareAudio(take) {
  if (await shareTakeAudio(take.session_id) !== 'lapsed') return;
  await openTakeSheet(take);
  showToastFor(els.takeShareAudio, 'Audio ready: tap Share audio');
}

// `flag` is the tapped button, which flashes "Copied"; a menu pick has none
// and says it in a toast.
export async function copyTake(id, flag) {
  try {
    const full = await fetchTakeText(id);
    if (!full) {
      showToast('This take has no text', 'error');
      return;
    }
    if (await copyText(full, flag) && !flag) showToast('Copied');
  } catch (err) {
    showToast('Copy failed: ' + (err.message || err), 'error');
  }
}

// The Text card keeps showing a deleted take's text. Dropping its session id
// makes that text an unsaved paste again (Polish stops posting to a removed
// session, Save reappears). Only while idle: mid-take the id is still the
// live /chunk and /finish target. `id` null means every take was removed.
export function releaseDeletedSession(id) {
  releaseTakeAudio();
  if (!id || state.downloadId === id) setTakeDownload(null);
  if (!isTake('idle') || !state.sessionId) return;
  if (id && state.sessionId !== id) return;
  state.sessionId = null;
  renderTextCard();
}

async function deleteTake(id) {
  try {
    const r = await authFetch(`/api/sessions/${id}`, { method: 'DELETE' });
    if (!r.ok) throw new Error(await r.text());
    releaseDeletedSession(id);
    // Refresh the whole list so counts and pagination stay correct.
    refreshHistory();
  } catch (err) {
    showToast('Delete failed: ' + (err.message || err), 'error');
  }
}

// ------------------------------------------------------------ take sheet

const NOT_RECORDED = 'Not recorded';
// How long the armed "Tap again to delete" waits for the second tap.
const DELETE_ARM_MS = 4000;

// The sheet is one shared <dialog>; it remembers which take opened it and the
// full text once fetched (Copy reads it, so it never copies the preview).
let sheetTake = null;
let sheetText = '';
let deleteArmTimer = null;

// The sheet shows the stored source verbatim, "api" included; only
// this app's own "webapp" reads as a name.
function sourceLabel(src) {
  if (!src) return NOT_RECORDED;
  return src === 'webapp' ? 'This app' : src;
}

// The sheet says the preset, and when High or Studio did not get what it asked for.
function qualityLabel(s) {
  if (!s.quality) return NOT_RECORDED;
  let name = capitalize(s.quality);
  // A lossless take says what it holds, read from the file itself.
  const format = s.master_format;
  if (format?.codec?.startsWith('pcm') && format.sample_rate && format.channels) {
    name += ` · lossless ${format.sample_rate / 1000} kHz, ${format.channels} ch`;
  }
  if (s.tracks > 1) name += ` · ${s.tracks} mic tracks`;
  if (s.channels?.length) {
    name += ` · ${s.channels.map((c, i) => `ch${i + 1} ${c}`).join(', ')}`;
  }
  if (s.quality === 'voice' || s.voice_processing === 'off') return name;
  return s.voice_processing === 'on'
    ? `${name} · voice processing stayed on`
    : `${name} · processing not confirmed`;
}

export function languageLabel(lang) {
  if (!lang) return NOT_RECORDED;
  const wanted = String(lang).toLowerCase();
  const hit = ((state.config && state.config.languages) || []).find(
    (l) => typeof l === 'object' && (l.iso === wanted || String(l.label).toLowerCase() === wanted)
  );
  return hit ? hit.label : capitalize(String(lang));
}

// The Language fact is a select so Redo can run in another language. Preset
// to the take's own language; a take that predates the field (or holds one the
// list no longer names) gets its own first option so nothing is silently
// swapped, and redoing in it sends no language, as before.
function fillTakeLanguage(lang) {
  const sel = els.takeLanguage;
  sel.innerHTML = '';
  const known = languageIso(lang);
  if (!known) sel.appendChild(new Option(languageLabel(lang), lang || ''));
  for (const l of (state.config && state.config.languages) || []) {
    if (typeof l === 'object') sel.appendChild(new Option(l.label, l.iso));
  }
  sel.value = known || lang || '';
  sel.dataset.initial = sel.value;
}

export function formatClock(sec) {
  const total = Math.round(sec);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

// The list's count until the full text has landed, then the text's own.
function wordsLabel(s, text) {
  if (text) return String(text.trim().split(/\s+/).filter(Boolean).length);
  return typeof s.word_count === 'number' ? String(s.word_count) : NOT_RECORDED;
}

// The size is the server's, read from the files on its disk.
function sizeLabel(s) {
  const size = s.audio_bytes ? formatBytes(s.audio_bytes) : '';
  if (size) return s.tracks > 1 ? `${size}, ${s.tracks} tracks` : size;
  return s.has_audio === false ? 'Audio removed' : NOT_RECORDED;
}

function servedByLabel(s) {
  if (!s.served_model) return NOT_RECORDED;
  return s.served_host ? `${s.served_model} · ${s.served_host}` : s.served_model;
}

export function armDelete() {
  clearTimeout(deleteArmTimer);
  els.takeDelete.dataset.armed = '1';
  els.takeDelete.querySelector('.take-delete-label').textContent = 'Tap again to delete';
  showArmedDelete();
  deleteArmTimer = setTimeout(disarmDelete, DELETE_ARM_MS);
}

// Delete is the sheet's last element, so arming it from a take's menu can leave
// it below the fold of a short screen. Also run whenever the card resizes: the
// full text and the player arrive later and push it down. A no-op when it is
// already on screen.
function showArmedDelete() {
  if (els.takeDelete.dataset.armed) els.takeDelete.scrollIntoView({ block: 'nearest' });
}

function disarmDelete() {
  clearTimeout(deleteArmTimer);
  deleteArmTimer = null;
  delete els.takeDelete.dataset.armed;
  els.takeDelete.querySelector('.take-delete-label').textContent = 'Delete take';
}

// Mark the row whose take the wide layout's detail pane shows.
function markOpenRow() {
  for (const row of els.historyGroups.querySelectorAll('.take-row')) {
    row.classList.toggle('is-open', row.dataset.sessionId === state.historyOpenId);
  }
}

// Put the take card where the layout wants it: in the detail pane beside the
// list on a wide window, in the modal sheet otherwise. Moving the one card
// keeps one renderer and one set of handlers for both.
function placeTakeCard() {
  if (wideLayout.matches) {
    if (els.takeSheet.open) els.takeSheet.close();
    if (els.takeCard.parentElement !== els.takeDetail) els.takeDetail.append(els.takeCard);
  } else {
    if (els.takeCard.parentElement !== els.takeSheet) els.takeSheet.append(els.takeCard);
    els.takeDetail.hidden = true;
    state.historyOpenId = null;
    markOpenRow();
    if (!els.takeSheet.open) releaseTakeAudio();
  }
}

export function closeTakeSheet() {
  if (wideLayout.matches) {
    els.takeDetail.hidden = true;
    state.historyOpenId = null;
    markOpenRow();
    disarmDelete();
    releaseTakeAudio();
    sheetTake = null;
  } else {
    els.takeSheet.close();
  }
}

export async function openTakeSheet(s) {
  if (sheetTake && sheetTake.session_id === s.session_id && wideLayout.matches && !els.takeDetail.hidden) {
    sheetTake = s;
    showKept(s.kept === true);
    return;
  }
  sheetTake = s;
  sheetText = '';
  disarmDelete();
  // The preview fills the box at once; the full text replaces it on arrival.
  els.takeSheetText.textContent = s.polished_preview || s.transcript_preview || '';
  els.takeSheetText.scrollTop = 0;
  els.takeLength.textContent = typeof s.duration_seconds === 'number'
    ? formatClock(s.duration_seconds) : NOT_RECORDED;
  els.takeWords.textContent = wordsLabel(s, '');
  els.takeRecorded.textContent = formatWhen(s.created_at);
  els.takeSize.textContent = sizeLabel(s);
  fillTakeLanguage(s.language);
  els.takeSource.textContent = sourceLabel(s.source);
  els.takeQuality.textContent = qualityLabel(s);
  els.takeServedBy.textContent = servedByLabel(s);
  // Past the audio window only the text is left, so there is nothing to redo.
  els.takeSheetDownload.hidden = s.has_audio === false;
  els.takeShareText.hidden = typeof navigator.share !== 'function';
  els.takeShareAudio.hidden = s.has_audio === false || !canShareAudio();
  showTakeAudio(s);
  showKept(s.kept === true);
  if (wideLayout.matches) {
    state.historyOpenId = s.session_id;
    els.takeDetail.hidden = false;
    markOpenRow();
  } else {
    els.takeSheet.showModal();
  }
  try {
    const full = await fetchTakeText(s.session_id);
    if (sheetTake?.session_id !== s.session_id) return;  // closed, or another take opened meanwhile
    sheetText = full;
    els.takeSheetText.textContent = full || '(no transcript)';
    els.takeWords.textContent = wordsLabel(s, full);
  } catch (err) {
    console.warn('take text failed:', err);
  }
}

export function keepLabel(kept) {
  return kept ? 'Release this take' : 'Keep this take';
}

function showKept(kept) {
  els.takeKeptChip.hidden = !kept;
}

export async function setKept(take, kept, btn = null) {
  try {
    const r = await authFetch(`/api/sessions/${encodeURIComponent(take.session_id)}/kept`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kept }),
    });
    if (!r.ok) throw new Error(String(r.status));
  } catch (err) {
    console.warn('keep failed:', err);
    showToastFor(btn, "Couldn't change that", 'error');
    return;
  }
  take.kept = kept;
  if (sheetTake?.session_id === take.session_id) showKept(kept);
  renderHistory();
}

// Redo in the Language select's language; unchanged sends none, so the server
// reuses the take's own.
function redoOpenTake(byChannel = false) {
  const id = sheetTake && sheetTake.session_id;
  const lang = els.takeLanguage.value;
  const changed = lang !== els.takeLanguage.dataset.initial;
  closeTakeSheet();
  if (id) retranscribe(id, changed ? lang : '', byChannel);
}

// The open take's less frequent actions, behind the sheet's kebab.
function sheetMenuItems() {
  const noAudio = () => sheetTake?.has_audio === false;
  return [
    {
      label: 'Redo transcription', glyph: 'rotate-cw', dataset: { track: 'take.redo' },
      hidden: noAudio,
      onTap: () => redoOpenTake(),
    },
    {
      label: () => (sheetTake?.tracks > 1 ? 'Transcribe each track' : 'Transcribe each channel'),
      glyph: 'audio-lines', dataset: { track: 'take.by-channel' },
      hidden: () => noAudio()
        || ((sheetTake?.channels?.length || 0) < 2 && !(sheetTake?.tracks > 1)),
      onTap: () => redoOpenTake(true),
    },
    {
      label: () => keepLabel(sheetTake?.kept === true), glyph: 'lock', dataset: { track: 'take.keep' },
      onTap: () => { if (sheetTake) setKept(sheetTake, sheetTake.kept !== true, els.takeMore); },
    },
  ];
}

export function initTakeSheet() {
  const dlg = els.takeSheet;
  initTakeAudio();
  placeTakeCard();
  new ResizeObserver(showArmedDelete).observe(els.takeCard);
  const menu = sheetMenu.attach('take', els.takeMore, sheetMenuItems());
  menu.dataset.surface = 'history.take-sheet-menu';
  wideLayout.addEventListener('change', () => {
    placeTakeCard();
    if (wideLayout.matches) renderHistory();
  });
  els.takeCard.querySelector('.detail-close').addEventListener('click', closeTakeSheet);
  // A tap on the backdrop (the dialog element itself, outside its card) dismisses.
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  dlg.addEventListener('close', () => {
    sheetMenu.close();
    disarmDelete();
    releaseTakeAudio();
    hideToast(els.takeToast);
    sheetTake = null;
  });
  els.takeCopy.addEventListener('click', () => {
    if (!sheetText) {
      const why = sheetTake ? 'Still loading this take' : 'This take has no text';
      showToastFor(els.takeCopy, why, 'error');
      return;
    }
    copyText(sheetText, els.takeCopy);
  });
  els.takeSheetDownload.addEventListener('click', () => {
    if (sheetTake) openDownloadSheet(sheetTake.session_id, els.takeSheetDownload, sheetTake);
  });
  els.takeShareText.addEventListener('click', () => {
    if (sheetTake) shareText(sheetTake.session_id, els.takeShareText);
  });
  els.takeShareAudio.addEventListener('click', async () => {
    if (!sheetTake) return;
    if (await shareTakeAudio(sheetTake.session_id, els.takeShareAudio) === 'lapsed') {
      showToastFor(els.takeShareAudio, 'Audio ready: tap Share audio again');
    }
  });
  // Two taps on the same row delete: the first arms it ("Tap again to
  // delete"), the second confirms. It disarms after a few seconds and
  // whenever the sheet closes. Replaces the native confirm() (fleet modal
  // contract: never the browser's own dialogs).
  els.takeDelete.addEventListener('click', async () => {
    const id = sheetTake && sheetTake.session_id;
    if (!id) return;
    if (!els.takeDelete.dataset.armed) {
      armDelete();
      return;
    }
    closeTakeSheet();
    await deleteTake(id);
  });
}

export async function retranscribe(id, language = '', byChannel = false) {
  // Redo repoints state.sessionId at the old take; mid-recording that would
  // redirect the live take's remaining /chunk and /finish calls to it.
  if (!isTake('idle')) {
    showToast('Finish the current take first', 'error');
    return;
  }
  showToast('Re-transcribing…');
  try {
    const query = new URLSearchParams();
    if (language) query.set('language', language);
    if (byChannel) query.set('by_channel', 'true');
    const r = await authFetch(
      `/api/sessions/${id}/retranscribe${query.size ? `?${query}` : ''}`,
      { method: 'POST' },
    );
    if (!r.ok) throw new Error(await r.text());
    const data = await r.json();
    state.sessionId = id;
    renderTranscript(mergeForAppend(state.transcript, data.transcript || ''));
    if (sheetTake?.session_id === id) sheetTake = null;
    refreshHistory();
    showToast('Done');
  } catch (err) {
    showToast('Re-transcribe failed', 'error');
  }
}
