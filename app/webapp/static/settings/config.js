/* Config + settings — loads /api/config, renders the Settings groups,
 * saves each setting as it changes, polls /api/status (the Services group),
 * and draws the Record and Settings header lines and the ffmpeg notice.
 */

'use strict';

import { setSwitch } from '../_vendored/controls/switch/switch.js';
import { els, state } from '../state.js';
import { authFetch, promptForPassword, readErrorMessage } from '../api.js';
import { capitalize, copyText, isOn, renderTextCard, setHeadLine, showToast } from '../ui.js';
import { renderHistoryHeadLine } from '../history/history.js';
import { polishModelLabel } from './labels.js';
import { pressedQuality, showQuality } from '../record/quality.js';
import { showComputerInput } from '../record/computer-input.js';

export async function loadConfig() {
  // Single attempt first so we can detect 401 and prompt for the
  // password instead of silently retrying with the same stale state.
  const r = await authFetch('/api/config');
  if (r.status === 401) {
    const ok = await promptForPassword();
    if (!ok) throw new Error('login cancelled');
    return loadConfig();
  }
  if (!r.ok) throw new Error(`/api/config returned ${r.status}`);
  state.config = await r.json();
  state.configIsFallback = false;  // real server config — drop the fallback flag
  populateConfigUI();
}

export function applyConfigDefaults() {
  state.config = state.config || {
    // Empty offline fallback — the real list comes from /api/config,
    // which serves config/webapp_config.json. Hardcoding aliases here
    // would defeat the "edit JSON, no code change" rule.
    polish_model_default: '',
    polish_models_available: [],
    polish_prompt_default: 'filler-words',
    polish_prompts: [{
      id: 'filler-words',
      label: 'Filler-word cleanup',
      description: 'Remove uh/um/like, false starts, repetitions. No rephrasing.',
      system: '(prompt unavailable — server is offline)',
    }],
    languages: [{iso: 'en', label: 'English'}, {iso: 'es', label: 'Spanish'}, {iso: 'it', label: 'Italian'}],
    language_default: 'en',
    force_builtin_mic_default: false,
    preferred_mic_id: null,
    computer_input_id: null,
    recording_quality: 'voice',
    history_retention_days: 30,
    // Latency-collapse defaults must mirror the server's (see
    // src/webapp_config.py DEFAULT_*). Omitting rolling_transcription_enabled
    // here used to make openPartialStream() gate itself off whenever the
    // first /api/config failed — live partials gone for the session while
    // the final transcript still worked.
    partial_interval_seconds: 2.0,
    rolling_transcription_enabled: true,
    vad_auto_stop_enabled: false,
    auto_stop_silence_ms: 1500,
    gain_boost_enabled: false,
    gain_boost_db: 12,
    task_os_enabled: false,
  };
  // Running on guessed defaults — a later visit re-fetches the real config
  // so the server's actual flags (and any disabled rolling) take over.
  state.configIsFallback = true;
  populateConfigUI();
}

export function populateConfigUI() {
  els.polishModel.innerHTML = '';
  for (const model of state.config.polish_models_available) {
    const opt = document.createElement('option');
    opt.value = model;
    opt.textContent = polishModelLabel(model);
    if (model === state.config.polish_model_default) opt.selected = true;
    els.polishModel.appendChild(opt);
  }
  els.polishStyle.innerHTML = '';
  const prompts = state.config.polish_prompts || [];
  for (const p of prompts) {
    const opt = document.createElement('option');
    opt.value = p.id;
    opt.textContent = p.label || p.id;
    if (p.id === state.config.polish_prompt_default) opt.selected = true;
    els.polishStyle.appendChild(opt);
  }
  refreshPromptPreview();
  els.languageSelect.innerHTML = '';
  for (const lang of state.config.languages || []) {
    // Server returns [{iso, label}]; tolerate the legacy bare-string shape
    // for back-compat with any cached client code.
    const iso = (typeof lang === 'string') ? lang : lang.iso;
    const label = (typeof lang === 'string') ? capitalize(lang) : lang.label;
    const opt = document.createElement('option');
    opt.value = iso;
    opt.textContent = label;
    if (iso === state.config.language_default) opt.selected = true;
    els.languageSelect.appendChild(opt);
  }
  for (const setting of SETTINGS) setting.show(state.config[setting.key]);
  renderRecordHeadLine();
  renderHistoryHeadLine();
}

// The persisted settings. Each control saves only its own field
// through POST /api/config the moment it changes (numbers on change, i.e.
// commit or blur); a failed save shows an error toast and puts the control
// back to the stored value. Language and Translate are per-session choices
// and stay out of this table. `show` writes a stored value into the
// control, `read` turns the control back into the value to save.
const asNumber = (el, parse) => {
  const n = parse(el.value);
  return Number.isFinite(n) ? n : undefined;
};
const SETTINGS = [
  // The saved preset is what a take starts from: it also sets Record's own
  // switch, which changes one take without saving.
  { key: 'recording_quality', el: () => els.settingsQuality, event: 'click',
    show: (v) => {
      showQuality(els.settingsQuality, v || 'voice');
      showQuality(els.recordQuality, v || 'voice');
    },
    read: () => pressedQuality(els.settingsQuality) },
  { key: 'polish_model_default', el: () => els.polishModel, event: 'change',
    show: (v) => { els.polishModel.value = v || ''; }, read: () => els.polishModel.value },
  { key: 'polish_prompt_default', el: () => els.polishStyle, event: 'change',
    show: (v) => { els.polishStyle.value = v || ''; refreshPromptPreview(); },
    read: () => els.polishStyle.value },
  { key: 'preferred_mic_id', el: () => els.micSelect, event: 'change',
    show: (v) => { els.micSelect.value = v || ''; }, read: () => els.micSelect.value || null },
  // Picked on the Record card, beside Sources.
  { key: 'computer_input_id', el: () => els.computerInput, event: 'change',
    show: showComputerInput, read: () => els.computerInput.value || null },
  { key: 'force_builtin_mic_default', el: () => els.forceBuiltinMic, event: 'click',
    show: (v) => setSwitch(els.forceBuiltinMic, !!v), read: () => isOn(els.forceBuiltinMic) },
  { key: 'gain_boost_enabled', el: () => els.gainBoostToggle, event: 'click',
    show: (v) => setSwitch(els.gainBoostToggle, !!v), read: () => isOn(els.gainBoostToggle) },
  { key: 'gain_boost_db', el: () => els.gainBoostDb, event: 'change',
    show: (v) => { els.gainBoostDb.value = v ?? 12; }, read: () => asNumber(els.gainBoostDb, parseFloat) },
  // Saved server-side as partial_interval_seconds (0 = off); read at the
  // start of each take, so a change mid-take applies from the next one.
  { key: 'rolling_transcription_enabled', el: () => els.liveTranscriptionToggle, event: 'click',
    show: (v) => setSwitch(els.liveTranscriptionToggle, v !== false),
    read: () => isOn(els.liveTranscriptionToggle) },
  { key: 'vad_auto_stop_enabled', el: () => els.vadAutoStopToggle, event: 'click',
    show: (v) => setSwitch(els.vadAutoStopToggle, !!v), read: () => isOn(els.vadAutoStopToggle) },
  // Shown in seconds ("1.5 s"), stored in milliseconds.
  { key: 'auto_stop_silence_ms', el: () => els.autoStopSilence, event: 'change',
    show: (v) => { els.autoStopSilence.value = String((v || 1500) / 1000); },
    read: () => {
      const sec = asNumber(els.autoStopSilence, parseFloat);
      return sec === undefined ? undefined : Math.round(sec * 1000);
    } },
  { key: 'task_os_enabled', el: () => els.taskOsToggle, event: 'click',
    show: (v) => setSwitch(els.taskOsToggle, !!v), read: () => isOn(els.taskOsToggle) },
  { key: 'history_retention_days', el: () => els.retentionDays, event: 'change',
    show: (v) => { els.retentionDays.value = v ?? 30; },
    read: () => asNumber(els.retentionDays, (x) => parseInt(x, 10)) },
];

async function saveSetting(setting) {
  const value = setting.read();
  const stored = state.config ? state.config[setting.key] : undefined;
  if (value === undefined) {
    setting.show(stored);
    return;
  }
  if (value === stored) return;
  try {
    const r = await authFetch('/api/config', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ [setting.key]: value }),
    });
    if (!r.ok) throw new Error(await readErrorMessage(r));
    const data = await r.json();
    Object.assign(state.config, data.config || { [setting.key]: value });
    setting.show(state.config[setting.key]);
    if (setting.key === 'history_retention_days') renderHistoryHeadLine();
  } catch (err) {
    console.warn(`saving ${setting.key} failed:`, err);
    setting.show(stored);
    showToast("Couldn't save that setting: " + (err.message || err), 'error');
  }
}

// Wire every persisted setting to save on change. Switches flip in app.js's
// click handler first; this listener runs after it and saves the new state.
export function bindSettings() {
  for (const setting of SETTINGS) {
    setting.el().addEventListener(setting.event, () => saveSetting(setting));
  }
}

export function refreshPromptPreview() {
  const prompts = (state.config && state.config.polish_prompts) || [];
  const id = els.polishStyle.value;
  const hit = prompts.find(p => p.id === id);
  els.polishPromptPreview.value = hit ? hit.system : '';
  const opt = els.polishStyle.selectedOptions[0];
  els.promptSheetNote.textContent =
    `Sent with your text when you tap Polish. Style: ${opt ? opt.textContent : 'none'}.`;
}

// Settings › Polish › Instructions: the prompt in a sheet.
export function initPromptSheet() {
  const dlg = els.promptSheet;
  els.openPromptSheet.addEventListener('click', () => {
    refreshPromptPreview();
    dlg.showModal();
  });
  dlg.querySelector('.detail-close').addEventListener('click', () => dlg.close());
  dlg.querySelector('[data-sheet-done]').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
}

// Transcription goes to the hub first and falls back to the local whisper
// server, so it is offline only when both are down, or when ffmpeg (which
// every take is transcoded through) is missing.
// A probe that has not answered is null (unknown); only an explicit false counts
// as down, so "not checked yet" never reads as an outage.
function transcriptionOffline(s) {
  return (s.whisper.running === false && s.llm_hub.reachable === false) || s.ffmpeg_present === false;
}

// Record's header line: the dictation language as one plain fact,
// replaced by the single exception that matters most. Precedence, first
// wins: transcription offline (danger), Incognito (neutral), the Translate
// route (attention), Polish unavailable (attention).
export function renderRecordHeadLine() {
  const s = state.services;
  const opt = els.languageSelect.selectedOptions[0];
  const language = opt ? opt.textContent : '';
  if (s && transcriptionOffline(s)) {
    setHeadLine(els.recordHeadLine, 'Transcription offline', 'danger');
  } else if (isOn(els.incognitoToggle)) {
    setHeadLine(els.recordHeadLine, "Incognito: not saved", 'neutral');
  } else if (isOn(els.translateToggle)) {
    setHeadLine(els.recordHeadLine, `${language} to English`, 'attention');
  } else if (s && s.llm_hub.reachable === false) {
    setHeadLine(els.recordHeadLine, 'Polish unavailable', 'attention');
  } else {
    setHeadLine(els.recordHeadLine, language);
  }
}

// True when any probe in a status reply has not answered yet (null).
function servicesUnknown(s) {
  return s.whisper.running === null || s.llm_hub.reachable === null || s.ffmpeg_present === null;
}

// One row's [alive, value]: true/false once the probe answered, null
// ("Unknown") while it has not.
function serviceRow(alive, up, down) {
  if (alive === null) return [null, 'Unknown'];
  return [alive, alive ? up : down];
}

// Setup chose the hub's ASR, so an empty fallback port is expected: named for
// what it is and not tinted as down.
const HUB_ASR_VALUES = { waiting: "Waiting for the hub's ASR", elsewhere: 'Left to the hub' };

function fallbackRow(whisper) {
  const chosen = whisper.running === false && HUB_ASR_VALUES[whisper.hub_asr];
  return chosen ? [null, chosen] : serviceRow(whisper.running, 'Ready', 'Not running');
}

// Settings › Services: one row per probe, the value in plain words and only a
// down probe toned (danger). Unknown (the poll failed, or a probe has not
// answered yet) says so.
function renderServices(s) {
  let rows;
  if (s) {
    const hub = s.llm_hub.reachable;
    const whisper = s.whisper.running;
    // Transcription is up if either route is; down only once both said so.
    const route = hub || whisper ? true : (hub === false && whisper === false ? false : null);
    rows = [
      ['svcTranscription', ...(route === null ? [null, 'Unknown']
        : [route, hub ? 'Ready' : route ? 'On the local fallback' : 'Down'])],
      ['svcFallback', ...fallbackRow(s.whisper)],
      ['svcPolish', ...serviceRow(hub, 'Ready', 'Not reachable')],
      ['svcAudio', ...serviceRow(s.ffmpeg_present, 'Ready', 'Missing')],
    ];
  } else {
    rows = ['svcTranscription', 'svcFallback', 'svcPolish', 'svcAudio'].map((id) => [id, null, 'Unknown']);
  }
  for (const [id, alive, value] of rows) {
    const v = document.getElementById(id + 'Value');
    v.textContent = value;
    if (alive === false) v.dataset.tone = 'danger';
    else delete v.dataset.tone;
  }
}

// A reply with an unanswered probe is re-asked shortly, a few times at most,
// so the Services rows settle without the user reopening Settings.
const STATUS_RETRY_MS = 2000;
const STATUS_RETRY_MAX = 3;
let statusRetryTimer = null;
let statusRetries = 0;

// Record's "Audio conversion unavailable" notice. Only an answered probe
// moves it: a failed poll or an unanswered probe leaves it as it was.
function renderFfmpegNotice(s) {
  if (!s || s.ffmpeg_present === null) return;
  els.ffmpegCommand.textContent = s.ffmpeg_install_command || '';
  els.ffmpegNotice.hidden = s.ffmpeg_present !== false;
}

async function onFfmpegRecheck() {
  await refreshStatus({ recheckFfmpeg: true });
  const present = state.services ? state.services.ffmpeg_present : null;
  if (present === true) showToast('ffmpeg found: audio conversion is ready');
  else if (present === false) showToast('ffmpeg is still not found');
  else showToast("Couldn't check for ffmpeg", 'error');
}

export function bindFfmpegNotice() {
  els.ffmpegCopy.addEventListener('click', async () => {
    if (await copyText(els.ffmpegCommand.textContent)) {
      showToast('Command copied: paste it into PowerShell');
    }
  });
  els.ffmpegRecheck.addEventListener('click', onFfmpegRecheck);
}

export async function refreshStatus({ recheckFfmpeg = false } = {}) {
  clearTimeout(statusRetryTimer);
  try {
    const r = await authFetch(recheckFfmpeg ? '/api/status?recheck_ffmpeg=true' : '/api/status');
    if (!r.ok) throw new Error(`/api/status returned ${r.status}`);
    const s = await r.json();
    state.services = s;
    state.servicesFailed = false;
    if (servicesUnknown(s) && statusRetries < STATUS_RETRY_MAX) {
      statusRetries += 1;
      statusRetryTimer = setTimeout(refreshStatus, STATUS_RETRY_MS);
    } else {
      statusRetries = 0;
    }
  } catch (err) {
    console.warn('status poll failed:', err);
    state.services = null;
    state.servicesFailed = true;
  }
  renderServices(state.services);
  renderFfmpegNotice(state.services);
  renderRecordHeadLine();
  renderTextCard();
}
