/* Entry point — mobile-first voice transcriber.
 *
 * This module wires the others together: it captures the URL token,
 * binds every DOM event to its handler, and runs the boot sequence.
 * The feature logic lives in the imported modules; nothing here does
 * real work beyond sequencing.
 */

'use strict';

import { initNavTabs } from './_vendored/shell/nav/nav-tabs.js';
import { setSwitch } from './_vendored/controls/switch/switch.js';
import { initUsageLog } from './_vendored/data/usage-log/usage-log.js';
import { initDataStructure } from './_vendored/data/data-structure/data-structure.js';
import { bindTextSize } from './_vendored/shell/text-size/text-size.js';
import { buildReadoutText, fmtBuildTime } from './_vendored/shell/page-foot/page-foot.js';
import { initRestartSheet, openRestartSheet } from './_vendored/shell/page-foot/restart-sheet.js';
import { bindSecuritySettings } from './_vendored/access/security-settings/security-settings.js';
import { initStartupUpdate } from './_vendored/shell/page-foot/startup-update.js';
import { bindAutoUpdate } from './_vendored/shell/auto-update/auto-update.js';
import { els, state, captureTokenFromURL, getStoredToken } from './state.js';
import { authFetch } from './api.js';
import { copyText, isOn, renderTextCard, setTextView, shownText, showToast, writeClipboard } from './ui.js';
import { icon } from './_vendored/shell/icons/icons.js';
import {
  applyConfigDefaults,
  bindFfmpegNotice,
  bindSettings,
  initPromptSheet,
  loadConfig,
  refreshPromptPreview,
  refreshStatus,
  renderRecordHeadLine,
} from './settings/config.js';
import {
  finalizeForBackground,
  onLevelCheck,
  onRecordToggle,
  populateMics,
  resumeRecording,
  showCapture,
} from './record/recorder.js';
import { closePartialStream } from './record/partials.js';
import { initPeakMeter, stopLevelCheck } from './record/peak-meter.js';
import { showQuality } from './record/quality.js';
import { pickSources, restoreSources } from './record/sources.js';
import { acquireWakeLock } from './record/wakelock.js';
import { isTake } from './record/take.js';
import {
  initDeleteAll,
  initSelectMode,
  loadMoreHistory,
  refreshHistory,
} from './history/history.js';
import { initTakeSheet } from './history/take-sheet.js';
import { onPolish, onReset, onSaveTranscript } from './record/polish.js';
import { initDownloadSheet } from './record/download.js';
import { refreshSecondMics, syncSecondMic } from './record/second-mic.js';
import { syncComputerInput } from './record/computer-input.js';
import { initBuildWatch } from './_vendored/shell/build-watch/build-watch.js';

captureTokenFromURL();

// Local-only view/tap log: records which views and controls get used
// (never text, names or audio details) into this app's own SQLite file. The
// bearer token rides in a header because a phone on the tunnel is not
// loopback; data-track ids on the controls feed it.
const usage = initUsageLog({
  headers: () => {
    const tok = getStoredToken();
    return tok ? { Authorization: 'Bearer ' + tok } : {};
  },
});

// The vendored nav's handle, set once bindNav has run; declared before init()
// runs so bindNav can assign it.
let navTabs = null;

// The vendored components' reader (build-watch, data-structure): a JSON route
// through the token-aware fetch, rejecting on a non-2xx answer so an
// unauthorized read stays unknown.
function readJson(url) {
  return authFetch(url, { cache: 'no-store' }).then((r) => {
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  });
}

initBuildWatch({ fetchJson: readJson });
init().catch(err => {
  console.error(err);
  showToast('Init failed: ' + err.message + ' — pull down to retry', 'error');
});

// Settings is the vendored full page: a modal <dialog> over the current tab,
// so the tab and its nav state are untouched and closing it returns there.
// Its data-track-view records the visit.
function settingsPage() { return document.getElementById('paneSettings'); }

// Settings > Data structure: read when Settings opens, never polled. Its sheet
// is a modal, so the copy fallback has to select inside it.
const dataStructure = initDataStructure(document.getElementById('dataStructure'), {
  fetchJson: readJson,
  copyText: (text) => writeClipboard(text, document.querySelector('.data-structure-sheet')),
});

// Settings > Security: the Password row reads the route once, on the first visit to
// Settings, so a page load that never opens Settings makes no request for it. The
// sheet updates the row itself after a save.
let securityBound = false;

function openSettings() {
  // The mic picker lives there, and a check left running would be out of sight.
  stopLevelCheck();
  const page = settingsPage();
  if (!page.open) page.showModal();
  if (!securityBound) {
    securityBound = true;
    bindSecuritySettings(document.getElementById('securityPasswordRow'), {
      fetchJson: restartGet,
      postJson: restartPost,
      restart: openRestartSheet,
    });
  }
  refreshStatus();
  dataStructure.refresh();
}

async function init() {
  // Each step is wrapped so a single transient blip (iOS waking the
  // tailnet, Safari dropping a stale TLS connection) doesn't leave the
  // page dead. We bind events even if config/status fail so the user
  // can pull-to-refresh manually.
  bindEvents();
  try {
    await loadConfig();
  } catch (err) {
    console.warn('loadConfig failed, using defaults:', err);
    applyConfigDefaults();
    showToast('Config load failed — using defaults · pull to retry', 'error');
  }
  try { await populateMics(); } catch (err) { console.warn('populateMics:', err); }
  refreshStatus();
  refreshHistory();
  loadVersion();
  initRestartSheet({ fetchJson: restartGet, postJson: restartPost });
  initStartupUpdate({ fetchJson: restartGet, postJson: restartPost });
  bindAutoUpdate(document.getElementById('autoUpdateRow'), { fetchJson: restartGet, postJson: restartPost });
}

// Surface the loaded build (Settings › Info and the page footer) so "is the
// phone running the current code?" is answerable. Nothing here reloads the
// page; the build-watch prompt offers a reload on a tap.

// The restart sheet reads the route's JSON, and a POST's status itself (a refusal is an answer).
async function restartGet(url) {
  const r = await authFetch(url);
  if (!r.ok) throw new Error(String(r.status));
  return r.json();
}

async function restartPost(url, body) {
  const r = await authFetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  let data = null;
  try { data = await r.json(); } catch (_) { data = null; }
  return { status: r.status, body: data };
}

async function loadVersion() {
  if (!els.buildInfo) return;
  try {
    const r = await authFetch('/api/version');
    if (!r.ok) throw new Error(String(r.status));
    const v = await r.json();
    const sha = v.git_sha || '?';
    const ts = fmtBuildTime(v.built_at || '');
    els.buildInfo.textContent = ts ? `${sha} · ${ts}` : sha;
    if (els.buildReadout) els.buildReadout.textContent = buildReadoutText(sha, v.built_at || '');
  } catch (_) {
    // Non-critical — say it plainly rather than alarming the user.
    els.buildInfo.textContent = 'Unavailable';
    if (els.buildReadout) els.buildReadout.textContent = '';
  }
}

function bindEvents() {
  els.recordBtn.addEventListener('click', onRecordToggle);
  els.levelCheck.addEventListener('click', onLevelCheck);
  initPeakMeter();
  if (els.resumeBtn) els.resumeBtn.addEventListener('click', resumeRecording);
  // Copy takes whichever version the Text card is showing.
  els.copyText.addEventListener('click', () => copyText(shownText(), els.copyText));
  els.textView.addEventListener('click', (e) => {
    const seg = e.target.closest('.segmented-item');
    if (seg) setTextView(seg.dataset.view);
  });

  // Keep state in sync with manual edits — paste, typing, deletion all flow
  // through here; both versions keep their edits across a view switch.
  els.transcript.addEventListener('input', () => {
    state.transcript = els.transcript.value;
    renderTextCard();
  });
  els.polished.addEventListener('input', () => {
    state.polished = els.polished.value;
    renderTextCard();
  });

  els.resetBtn.addEventListener('click', onReset);
  els.polishBtn.addEventListener('click', onPolish);
  els.saveTranscript.addEventListener('click', onSaveTranscript);
  els.polishStyle.addEventListener('change', refreshPromptPreview);

  bindNav();
  els.loadMoreHistory.addEventListener('click', loadMoreHistory);
  initSelectMode();
  initTakeSheet();
  initDeleteAll();
  initDownloadSheet();
  initPromptSheet();
  bindFfmpegNotice();

  bindSwitches();
  bindAppearance();
  els.languageSelect.addEventListener('change', renderRecordHeadLine);

  bindPageLifecycle();
}

function bindNav() {
  // Fleet bottom-tab nav (vendored component — _vendored/shell/nav/). Settings is
  // no tab (fleet NAV-03): every pane's header gear opens it (openSettings).
  navTabs = initNavTabs({
    storageKey: 'voice-transcriber.tab',
    scrollResetSelector: '.app',
    onChange: (tab) => {
      // dynamic-id-exempt: `tab` is one of the nav's constant data-tab values.
      usage.trackView(tab);
      // The mic is never left open behind another tab.
      if (tab !== 'record') stopLevelCheck();
      // History refreshes itself on open — no Refresh button.
      if (tab === 'history') refreshHistory();
    },
  });
  for (const gear of document.querySelectorAll('.home-settings')) {
    gear.addEventListener('click', openSettings);
  }
  settingsPage().querySelector('.settings-page-close').addEventListener('click', () => settingsPage().close());
}

function bindSwitches() {
  // Fleet switches (vendored component): a tap flips the state through the
  // one setSwitch() write path; reads everywhere go through isOn().
  const flipOnTap = (el, after) => el.addEventListener('click', () => {
    setSwitch(el, !isOn(el));
    if (after) after();
  });
  flipOnTap(els.translateToggle, renderRecordHeadLine);
  flipOnTap(els.gainBoostToggle);
  flipOnTap(els.vadAutoStopToggle);
  flipOnTap(els.liveTranscriptionToggle);
  flipOnTap(els.taskOsToggle);
  flipOnTap(els.forceBuiltinMic);
  // Persisted settings save as they change; registered after the
  // flips above so a switch saves its new state.
  // The pressed segment is set first, so bindSettings saves the new choice.
  for (const control of [els.recordQuality, els.settingsQuality]) {
    control.addEventListener('click', (e) => {
      const seg = e.target.closest('.segmented-item');
      if (!seg) return;
      showQuality(control, seg.dataset.quality);
      if (control === els.recordQuality) showCapture('');
    });
  }
  bindSettings();
  restoreSources();
  els.recordSources.addEventListener('click', (e) => {
    const seg = e.target.closest('.segmented-item');
    if (seg) pickSources(seg.dataset.sources);
    syncSecondMic();
    syncComputerInput();
  });
  // The second mic is never the first one, and a plugged or pulled device changes the list.
  els.micSelect.addEventListener('change', refreshSecondMics);
  navigator.mediaDevices?.addEventListener?.('devicechange', refreshSecondMics);

  // The recorder's mode switches (append / incognito) are the same vendored
  // switch; a flip refreshes the record header line.
  flipOnTap(els.appendToggle, renderRecordHeadLine);
  flipOnTap(els.incognitoToggle, renderRecordHeadLine);
}

function bindAppearance() {
  // Theme toggle (the fleet pattern), one per pane header: the
  // pre-paint snippet in index.html already stamped html[data-theme]; a button
  // just flips it. The sun/moon glyph swap is pure CSS keyed on the attribute.
  for (const toggle of document.querySelectorAll('.theme-toggle')) {
    toggle.addEventListener('click', () => {
      const dark = document.documentElement.dataset.theme !== 'dark';
      document.documentElement.dataset.theme = dark ? 'dark' : 'light';
      try { localStorage.setItem('voice-transcriber.theme', dark ? 'dark' : 'light'); } catch (_) {}
    });
  }

  // Text size (fleet escape from the zoom lock): persists to
  // voice-transcriber.textsize and stamps html[data-textsize] on every tap, so
  // there is nothing for Save to do. The boot script handles first paint.
  bindTextSize(document.getElementById('textSizeControl'), 'voice-transcriber');
}

function bindPageLifecycle() {
  // Finalise a take when the page goes away (the recorder core releases the
  // mic with it, so the iOS recording indicator turns off). Also
  // opportunistically reload config when the tab becomes visible again, in
  // case Tailscale was asleep.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      stopLevelCheck();
      if (isTake('recording')) {
        // App switch / screen lock mid-record — finalise the take so it
        // is saved rather than dying silently. See finalizeForBackground.
        finalizeForBackground();
      }
    } else if (document.visibilityState === 'visible') {
      if (state.backgroundFinalized && isTake('finishing')) {
        els.recordStatus.innerHTML =
          icon('pause') + ' Paused while you were away — finalising…';
      }
      // The platform auto-releases the screen wake lock whenever the page
      // is hidden; re-acquire if we came back while still recording (the
      // Android background-record case the original one-shot missed).
      if (isTake('recording')) acquireWakeLock();
      // Re-fetch config when it never loaded, or when we're running on the
      // offline fallback (a cold-Tailscale first load) — so the real server
      // flags, including rolling transcription, replace the guesses once the
      // link is warm.
      if (!state.config || state.configIsFallback) loadConfig().catch(() => {});
    }
  });
  window.addEventListener('pagehide', () => {
    // pagehide can mean the page is being discarded outright — make a
    // best-effort finalise so the take is saved, not just left as
    // streamed chunks for History → Redo to recover.
    if (isTake('recording')) finalizeForBackground({ leaving: true });
    stopLevelCheck();
    closePartialStream();
  });
}
