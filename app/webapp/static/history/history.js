/* History — the Latest take card, the day-grouped take list (paged),
 * each take's kebab, Select mode for a multi-take copy and Settings'
 * delete-all action. What the kebab runs on one take is in take-sheet.js.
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
import { openDownloadSheet } from '../record/download.js';
import { authFetch } from '../api.js';
import { copyText, formatWhen, capitalize, setHeadLine, showToast } from '../ui.js';
import {
  armDelete, closeTakeSheet, copyTake, copyTakeAsMarkdown, fetchTakeText, formatClock, keepLabel,
  languageIso, languageLabel, openTakeSheet, releaseDeletedSession, retranscribe,
  sendTakeToTaskOs, setKept, shareAudio, shareText, wideLayout,
} from './take-sheet.js';
import { canShareAudio } from './take-audio.js';

const HISTORY_PAGE_SIZE = 10;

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
      onTap: () => openDownloadSheet(getTake().session_id, null, getTake()),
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
  setHeadLine(els.historyHeadLine, days ? `${takes} · kept ${days} days` : takes);
}

// ------------------------------------------------------------ rendering

export function renderHistory() {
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
  li.className = 'take-row row-hover';
  li.dataset.surface = 'history.take-row';
  li.dataset.sessionId = s.session_id;
  const picked = state.historySelected.has(s.session_id);
  li.classList.toggle('is-selected', picked);
  li.classList.toggle('is-open', s.session_id === state.historyOpenId);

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
  main.className = 'history-main row-main';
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
  const restoreLabel = [...btn.childNodes];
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
    btn.replaceChildren(...restoreLabel);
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
    btn.replaceChildren(...restoreLabel);
    btn.disabled = state.historySelected.size === 0;
  }
}
