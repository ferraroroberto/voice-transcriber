/* History — the Latest take card, the day-grouped take list (paged),
 * Select mode for a multi-take copy, Send to task-os, the take sheet (full
 * text, player, numbers, actions, facts) and Settings' delete-all action.
 *
 * One in-memory list (state.historyTakes, newest first) is the source of
 * truth: every page load, select toggle or refresh re-renders the card and
 * the groups from it, so grouping across pages and Select mode never drift
 * from what was fetched.
 */

'use strict';

import { emptyStateEl } from '../_vendored/surfaces/empty-state/empty-state.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { els, state } from '../state.js';
import { isTake } from '../record/take.js';
import { openDownloadSheet, setTakeDownload } from '../record/download.js';
import {
  canShareAudio, initTakeAudio, releaseTakeAudio, shareTakeAudio, showTakeAudio,
} from './take-audio.js';
import { authFetch } from '../api.js';
import {
  capitalize, copyText, formatBytes, formatWhen, hideToast, renderTextCard, renderTranscript,
  setHeadLine, showToast, showToastFor,
} from '../ui.js';
import { mergeForAppend } from '../record/recorder.js';

const HISTORY_PAGE_SIZE = 10;

// The wide layout (design.md layout.wide): the same condition as the
// vendored nav's left rail. There the take sheet's card is shown in place,
// beside the list, instead of in a modal.
const wideLayout = window.matchMedia('(min-width: 1100px) and (pointer: fine)');

// The kebab's floating menu (vendored row-menu). Its Copy, Share, Download,
// Keep, Redo and Delete are the open take's actions too; Refresh reloads the
// list. The Latest card and the day rows have one
// controller each: the Latest card's kebab is one element for the page's life,
// the rows are rebuilt on every render.
const rowMenu = surfaceMenu(createRowMenu());
const latestMenu = surfaceMenu(createRowMenu());
let latestTake = null;
let latestMenuBound = false;

// The vendored menu builds its own element, so this call site stamps the surface id on
// what `attach` returns.
function surfaceMenu(ctl) {
  const attach = ctl.attach;
  ctl.attach = function (key, anchor, items, opts) {
    const menu = attach(key, anchor, items, opts);
    menu.dataset.surface = 'history.take-menu';
    return menu;
  };
  return ctl;
}

function takeMenuItems(getTake) {
  return [
    {
      label: 'Open take', glyph: 'file-text', dataset: { track: 'history.menu-open' },
      onTap: () => openTakeSheet(getTake()),
    },
    {
      label: 'Copy', glyph: 'clipboard', dataset: { track: 'history.menu-copy' },
      onTap: () => copyTake(getTake().session_id),
    },
    {
      label: 'Copy as Markdown', glyph: 'copy', dataset: { track: 'history.menu-copy-md' },
      onTap: () => copyTakeAsMarkdown(getTake().session_id),
    },
    {
      // The share sheet is a phone feature; a browser without it hides the row.
      label: 'Share text', glyph: 'send-horizontal', dataset: { track: 'history.menu-share' },
      hidden: () => typeof navigator.share !== 'function',
      onTap: () => shareText(getTake().session_id),
    },
    {
      label: 'Share audio', glyph: 'audio-lines', dataset: { track: 'history.menu-share-audio' },
      hidden: () => getTake().has_audio === false || !canShareAudio(),
      onTap: () => shareAudio(getTake()),
    },
    {
      // Past the audio window there is nothing left to download.
      label: 'Download audio', glyph: 'download', dataset: { track: 'history.menu-download' },
      hidden: () => getTake().has_audio === false,
      onTap: () => openDownloadSheet(getTake().session_id, null, getTake().tracks),
    },
    {
      label: () => keepLabel(getTake().kept), glyph: 'lock', dataset: { track: 'history.menu-keep' },
      onTap: () => setKept(getTake(), !getTake().kept),
    },
    {
      label: 'Redo transcription', glyph: 'rotate-cw', dataset: { track: 'history.menu-redo' },
      hidden: () => getTake().has_audio === false,
      onTap: () => retranscribe(getTake().session_id),
    },
    {
      // Off until Settings turns it on: it needs task-os running on the PC.
      label: 'Send to task-os', glyph: 'circle-check', dataset: { track: 'history.menu-task-os' },
      hidden: () => !(state.config && state.config.task_os_enabled),
      onTap: () => sendTakeToTaskOs(getTake().session_id),
    },
    {
      label: 'Refresh', glyph: 'refresh-cw', dataset: { track: 'history.menu-refresh' },
      onTap: () => refreshHistory(),
    },
    {
      // A delete is never one stray tap: it opens the take with its Delete
      // already armed, so the second tap there is the confirmation.
      label: 'Delete', glyph: 'trash-2', danger: true, dataset: { track: 'history.menu-delete' },
      onTap: () => {
        openTakeSheet(getTake());
        armDelete();
      },
    },
  ];
}

export async function refreshHistory() {
  // Back to page 1; a refresh also leaves Select mode.
  state.historySelecting = false;
  state.historySelected.clear();
  await fetchHistoryPage(0, true);
  refreshAnalytics();
}

// Today's take count / words-per-minute / estimated time saved, the foot of
// the Latest take card. Refreshed alongside History itself since both
// change together (a new take affects both).
async function refreshAnalytics() {
  if (!els.analyticsSummary) return;
  try {
    const r = await authFetch('/api/analytics/summary');
    if (!r.ok) throw new Error(String(r.status));
    const s = await r.json();
    // The numbers come from our own API (counts/wpm), so innerHTML with the
    // sprite icon prefix is safe here.
    els.analyticsSummary.innerHTML =
      icon('activity') + ' ' + formatAnalyticsSummary(s);
  } catch (err) {
    els.analyticsSummary.textContent = '';
  }
}

function formatAnalyticsSummary(s) {
  if (!s || !s.take_count) return 'No takes yet today';
  const parts = [`${s.take_count} take${s.take_count === 1 ? '' : 's'}`];
  if (typeof s.words_per_minute === 'number') parts.push(`${s.words_per_minute} wpm`);
  if (typeof s.time_saved_minutes === 'number') parts.push(`~${s.time_saved_minutes} min saved`);
  return `Today: ${parts.join(' · ')}`;
}

export async function loadMoreHistory() {
  await fetchHistoryPage(state.historyTakes.length, false);
}

async function fetchHistoryPage(offset, replace) {
  try {
    els.loadMoreHistory.disabled = true;
    const r = await authFetch(
      `/api/sessions?limit=${HISTORY_PAGE_SIZE}&offset=${offset}`
    );
    if (!r.ok) throw new Error(`/api/sessions returned ${r.status}`);
    const data = await r.json();
    const list = data.sessions || [];
    state.historyTakes = replace ? list : state.historyTakes.concat(list);
    state.historyTotal = typeof data.total === 'number' ? data.total : state.historyTakes.length;
    // `has_more` is the authoritative, incognito-aware pagination signal
    // (the server derives it from a one-row-over probe); `total` is a
    // cheap folder count that may run slightly high, so don't gate the
    // button on a shown/total comparison.
    els.loadMoreHistory.hidden = !data.has_more;
    renderHistory();
  } catch (err) {
    console.warn('history page failed:', err);
    setHeadLine(els.historyHeadLine, "Couldn't load history", 'danger');
  }
  finally {
    els.loadMoreHistory.disabled = false;
  }
}

// History's header line: "N takes · kept D days", counted from the
// same list `total` the pages draw from, with D the retention setting; "N
// selected" in Select mode. Also re-run when the config (and so the
// retention) reloads.
export function renderHistoryHeadLine() {
  if (state.historySelecting) {
    setHeadLine(els.historyHeadLine, `${state.historySelected.size} selected`);
    return;
  }
  const n = state.historyTotal;
  if (typeof n !== 'number') return;
  const days = state.config && state.config.history_retention_days;
  const takes = `${n} take${n === 1 ? '' : 's'}`;
  setHeadLine(els.historyHeadLine, days ? `${takes} · audio kept ${days} days` : takes);
}

// ------------------------------------------------------------ rendering

function renderHistory() {
  const takes = state.historyTakes;
  const selecting = state.historySelecting;
  els.historyGroups.classList.toggle('selecting', selecting);
  renderLatestCard(selecting ? null : takes[0]);
  // The newest take is the Latest card; in Select mode it is a row too.
  const rows = selecting ? takes : takes.slice(1);
  els.historyGroups.replaceChildren(...dayGroups(rows));
  rowMenu.endRender();
  renderEmptyState(takes.length);
  renderHistoryHeadLine();
  renderSelectBar();
  // Wide: the detail pane always shows a take — the one picked, or else the
  // newest — so the right column is never an empty hole.
  if (wideLayout.matches && !state.historySelecting) {
    const open = takes.find((t) => t.session_id === state.historyOpenId) || takes[0];
    if (open) openTakeSheet(open);
    else closeTakeSheet();
  }
}

// The canonical fleet empty-state (vendored component) whenever the list can
// legitimately render zero takes — never a silent blank area.
function renderEmptyState(count) {
  const existing = els.historyGroups.parentElement.querySelector(':scope > .empty-state');
  if (existing) existing.remove();
  if (count === 0) {
    const empty = emptyStateEl('history', 'No takes yet — record something');
    empty.dataset.surface = 'history.empty';
    els.historyGroups.after(empty);
  }
}

// The Latest take card: the newest take, whatever its source, with
// one-tap Copy — the owner's most common History action.
function renderLatestCard(s) {
  els.latestCard.hidden = !s;
  if (!s) return;
  els.latestWhen.textContent = formatWhen(s.created_at).replace(',', '');
  els.latestText.textContent = s.polished_preview || s.transcript_preview || '(no transcript)';
  els.latestMeta.textContent = '';
  els.latestMeta.append(...takeMeta(s));
  els.latestOpen.onclick = () => openTakeSheet(s);
  els.latestCopy.onclick = () => copyTake(s.session_id, els.latestCopy);
  latestTake = s;
  if (!latestMenuBound) {
    latestMenu.attach('latest', els.latestMore, takeMenuItems(() => latestTake));
    latestMenuBound = true;
  }
}

const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

function dayLabel(d) {
  const days = Math.round((midnight(new Date()) - midnight(d)) / 86400000);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
}

// Rows grouped under one overline per day, in list order. Built from the
// whole loaded list, so a page that continues a day extends its group.
function dayGroups(rows) {
  const groups = [];
  let current = null;
  for (const s of rows) {
    const d = new Date(s.created_at);
    const key = Number.isNaN(d.getTime()) ? 'unknown' : String(midnight(d));
    if (!current || current.key !== key) {
      current = { key, label: Number.isNaN(d.getTime()) ? 'Undated' : dayLabel(d), takes: [] };
      groups.push(current);
    }
    current.takes.push(s);
  }
  const out = [];
  groups.forEach((g, i) => {
    const head = document.createElement('div');
    head.className = 'day-head';
    const label = document.createElement('span');
    label.className = 'overline day-label';
    label.textContent = g.label;
    const n = document.createElement('span');
    n.className = 'overline day-count';
    n.textContent = String(g.takes.length);
    head.append(label, n);
    // Select mode is entered from the first group's head (not while in it:
    // the bottom bar's Cancel leaves).
    if (i === 0 && !state.historySelecting) {
      const sel = document.createElement('button');
      sel.type = 'button';
      sel.id = 'selectTakes';
      sel.className = 'button-ghost day-select';
      sel.dataset.track = 'history.select';
      sel.textContent = 'Select';
      sel.addEventListener('click', () => setSelecting(true));
      head.append(sel);
    }
    const card = document.createElement('section');
    card.className = 'card history-card';
    const ul = document.createElement('ul');
    ul.className = 'history-list';
    ul.append(...g.takes.map(renderHistoryItem));
    card.append(ul);
    out.push(head, card);
  });
  return out;
}

// "webapp" is this app; "api" is the server's generic fallback, which names
// the transport rather than the sending app, so a row hides it (the take
// sheet shows it verbatim). Any other value is the caller's own label.
function rowSourceLabel(src) {
  if (src === 'webapp') return 'This app';
  if (!src || src === 'api') return '';
  return src;
}

function languageIso(lang) {
  if (!lang) return '';
  const wanted = String(lang).toLowerCase();
  const hit = ((state.config && state.config.languages) || []).find(
    (l) => typeof l === 'object' && (l.iso === wanted || String(l.label).toLowerCase() === wanted)
  );
  return hit ? hit.iso : '';
}

// A row's meta: "61 words · 0:27 · This app" as plain text, then a neutral
// language chip only when the take is not in the default language.
function takeMeta(s) {
  const parts = [];
  if (typeof s.word_count === 'number') parts.push(`${s.word_count} word${s.word_count === 1 ? '' : 's'}`);
  if (typeof s.duration_seconds === 'number') parts.push(formatClock(s.duration_seconds));
  const src = rowSourceLabel(s.source);
  if (src) parts.push(src);
  // Voice is the usual preset, so a row names only the others.
  if (s.quality && s.quality !== 'voice') parts.push(capitalize(s.quality));
  const nodes = [];
  if (s.kept) {
    const lock = document.createElement('span');
    lock.className = 'kept-mark';
    lock.title = 'Kept: never cleaned up';
    lock.setAttribute('role', 'img');
    lock.setAttribute('aria-label', 'Kept');
    lock.innerHTML = icon('lock');
    nodes.push(lock);
  }
  const text = document.createElement('span');
  text.className = 'meta-text';
  text.textContent = parts.join(' · ');
  nodes.push(text);
  const iso = languageIso(s.language);
  const defaultIso = state.config && state.config.language_default;
  if (iso && defaultIso && iso !== String(defaultIso).toLowerCase()) {
    const chip = document.createElement('span');
    chip.className = 'lang-chip';
    chip.textContent = iso.toUpperCase();
    chip.title = languageLabel(s.language);
    nodes.push(chip);
  }
  return nodes;
}

function formatTime(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

// One take is one action-row (design.md): the time as its lead, one line
// of text, plain meta, and one trailing kebab that opens the take menu. Tapping the
// row opens the take; in Select mode it ticks it instead, and the lead
// shows the tick.
function renderHistoryItem(s) {
  const li = document.createElement('li');
  li.className = 'take-row';
  li.dataset.surface = 'history.take-row';
  li.dataset.sessionId = s.session_id;
  const picked = state.historySelected.has(s.session_id);
  li.classList.toggle('picked', picked);
  li.classList.toggle('open', s.session_id === state.historyOpenId);

  const lead = document.createElement('span');
  lead.className = 'take-lead';
  const time = document.createElement('span');
  time.className = 'take-time';
  time.textContent = formatTime(s.created_at);
  const tick = document.createElement('span');
  tick.className = 'take-tick';
  tick.setAttribute('aria-hidden', 'true');
  lead.append(time, tick);

  const main = document.createElement('button');
  main.type = 'button';
  main.className = 'history-main';
  main.dataset.track = 'history.take';
  main.dataset.sessionId = s.session_id;
  if (state.historySelecting) {
    main.setAttribute('aria-pressed', String(picked));
    main.title = 'Select this take';
  }
  // Outside Select mode the row has no title: it is a whole-row action-row
  // named by its own text.

  const preview = document.createElement('span');
  preview.className = 'preview';
  preview.textContent = s.polished_preview || s.transcript_preview || '(no transcript)';

  const meta = document.createElement('span');
  meta.className = 'meta';
  if (state.historySelecting) {
    const when = document.createElement('span');
    when.className = 'meta-time';
    when.textContent = formatTime(s.created_at) + ' · ';
    meta.append(when);
  }
  meta.append(...takeMeta(s));
  main.append(preview, meta);
  main.addEventListener('click', () => {
    if (state.historySelecting) toggleSelected(s.session_id);
    else openTakeSheet(s);
  });
  li.append(lead, main);

  if (!state.historySelecting) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'icon-button history-more';
    more.dataset.track = 'history.take-more';
    more.setAttribute('aria-label', 'More actions');
    more.innerHTML = icon('ellipsis-vertical');
    rowMenu.attach(s.session_id, more, takeMenuItems(() => s));
    li.append(more);
  }
  return li;
}

// ------------------------------------------------------------ Select mode

function setSelecting(on) {
  state.historySelecting = on;
  state.historySelected.clear();
  renderHistory();
}

function toggleSelected(id) {
  if (state.historySelected.has(id)) state.historySelected.delete(id);
  else state.historySelected.add(id);
  renderHistory();
}

function renderSelectBar() {
  els.selectBar.hidden = !state.historySelecting;
  const n = state.historySelected.size;
  els.selectCount.textContent = `${n} take${n === 1 ? '' : 's'} · oldest first`;
  els.copySelection.disabled = n === 0;
}

export function initSelectMode() {
  els.selectCancel.addEventListener('click', () => setSelecting(false));
  els.copySelection.addEventListener('click', onCopySelection);
}

// Full text of a take. The list payload only carries 200-char previews, so
// fetch on demand: what the user pastes matches what's on disk.
async function fetchTakeText(id) {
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

async function copyTakeAsMarkdown(id) {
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
async function sendTakeToTaskOs(id) {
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
async function shareText(id, btn = null) {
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
async function shareAudio(take) {
  if (await shareTakeAudio(take.session_id) !== 'lapsed') return;
  await openTakeSheet(take);
  showToastFor(els.takeShareAudio, 'Audio ready: tap Share audio');
}

// `flag` is the tapped button, which flashes "Copied"; a menu pick has none
// and says it in a toast.
async function copyTake(id, flag) {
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
function releaseDeletedSession(id) {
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

function languageLabel(lang) {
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

function formatClock(sec) {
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

function armDelete() {
  clearTimeout(deleteArmTimer);
  els.takeDelete.dataset.armed = '1';
  els.takeDelete.querySelector('.take-delete-label').textContent = 'Tap again to delete';
  deleteArmTimer = setTimeout(disarmDelete, DELETE_ARM_MS);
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
    row.classList.toggle('open', row.dataset.sessionId === state.historyOpenId);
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

function closeTakeSheet() {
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

async function openTakeSheet(s) {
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
  els.takeRedo.hidden = s.has_audio === false;
  els.takeSheetDownload.hidden = s.has_audio === false;
  els.takeShareText.hidden = typeof navigator.share !== 'function';
  els.takeShareAudio.hidden = s.has_audio === false || !canShareAudio();
  showTakeAudio(s);
  els.takeByChannel.hidden = s.has_audio === false
    || ((s.channels?.length || 0) < 2 && !(s.tracks > 1));
  els.takeByChannel.querySelector('.take-by-channel-label').textContent =
    s.tracks > 1 ? 'Transcribe each track' : 'Transcribe each channel';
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

function keepLabel(kept) {
  return kept ? 'Kept, tap to release' : 'Keep this take';
}

function showKept(kept) {
  els.takeKeep.setAttribute('aria-pressed', String(kept));
  els.takeKeep.querySelector('.take-keep-label').textContent = keepLabel(kept);
}

async function setKept(take, kept, btn = null) {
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

export function initTakeSheet() {
  const dlg = els.takeSheet;
  initTakeAudio();
  placeTakeCard();
  wideLayout.addEventListener('change', () => {
    placeTakeCard();
    if (wideLayout.matches) renderHistory();
  });
  els.takeCard.querySelector('.detail-close').addEventListener('click', closeTakeSheet);
  // A tap on the backdrop (the dialog element itself, outside its card) dismisses.
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  dlg.addEventListener('close', () => {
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
    if (sheetTake) openDownloadSheet(sheetTake.session_id, els.takeSheetDownload, sheetTake.tracks);
  });
  els.takeKeep.addEventListener('click', () => {
    if (!sheetTake) return;
    setKept(sheetTake, els.takeKeep.getAttribute('aria-pressed') !== 'true', els.takeKeep);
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
  els.takeRedo.addEventListener('click', () => {
    const id = sheetTake && sheetTake.session_id;
    // Unchanged → no language query, so the server reuses the take's own.
    const lang = els.takeLanguage.value;
    const changed = lang !== els.takeLanguage.dataset.initial;
    closeTakeSheet();
    if (id) retranscribe(id, changed ? lang : '');
  });
  els.takeByChannel.addEventListener('click', () => {
    const id = sheetTake && sheetTake.session_id;
    const lang = els.takeLanguage.value;
    const changed = lang !== els.takeLanguage.dataset.initial;
    closeTakeSheet();
    if (id) retranscribe(id, changed ? lang : '', true);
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

async function retranscribe(id, language = '', byChannel = false) {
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

// Settings › History › Delete all takes: confirmed in a sheet, never
// the browser's confirm().
async function deleteAllTakes() {
  try {
    const r = await authFetch('/api/sessions', { method: 'DELETE' });
    if (!r.ok) throw new Error(await r.text());
    const data = await r.json();
    showToast(`Removed ${data.removed} take${data.removed === 1 ? '' : 's'}`);
    releaseDeletedSession(null);
    refreshHistory();
  } catch (err) {
    showToast("Couldn't delete the takes", 'error');
  }
}

export function initDeleteAll() {
  const dlg = els.deleteAllSheet;
  els.cleanAll.addEventListener('click', () => dlg.showModal());
  dlg.querySelector('.detail-close').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  els.confirmDeleteAll.addEventListener('click', async () => {
    dlg.close();
    await deleteAllTakes();
  });
}

// Multi-take copy (Select mode). The picked takes are joined in the order
// people read them — oldest first — with a blank line between takes so it is
// obvious where one ends and the next begins. A copy leaves Select mode.
export async function onCopySelection() {
  const btn = els.copySelection;
  if (!state.historySelected.size) return;
  const restoreLabel = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = '…';
  try {
    // The list is newest-first; reverse it for oldest-first.
    const ids = state.historyTakes
      .map((s) => s.session_id)
      .filter((id) => state.historySelected.has(id))
      .reverse();
    const parts = [];
    for (const id of ids) {
      const text = (await fetchTakeText(id).catch(() => '')).trim();
      if (text) parts.push(text);
    }
    btn.innerHTML = restoreLabel;
    if (!parts.length) {
      showToast('Selected takes have no text', 'error');
      return;
    }
    // A copy that failed keeps the picks, so the same tap can try again.
    if (!(await copyText(parts.join('\n\n')))) return;
    showToast(`Copied ${parts.length} take${parts.length === 1 ? '' : 's'}`);
    setSelecting(false);
  } catch (err) {
    showToast('Copy failed: ' + (err.message || err), 'error');
  } finally {
    btn.innerHTML = restoreLabel;
    btn.disabled = state.historySelected.size === 0;
  }
}
