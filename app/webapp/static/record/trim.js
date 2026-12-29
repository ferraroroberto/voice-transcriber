/* The "Trim and cut silence" sheet, opened from the download sheet: a waveform
 * with an in and an out point, and a switch that shortens pauses. All of it
 * shapes the downloaded copy; the master is never edited.
 *
 * The waveform is read from the PC only when the sheet is opened, so a plain
 * download costs no extra request.
 */

'use strict';

import { authFetch, readErrorMessage } from '../api.js';
import { isOn } from '../ui.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';

// The shortest stretch the two points may hold, and the step they move in.
const STEP_S = 0.1;

let takeId = null;
let track = '';   // the `track` asked for; '' is the whole take
// Seconds of the loaded track; 0 until its waveform has arrived.
let duration = 0;
let peaks = [];
let start = 0;
let end = 0;
// The load in flight, so a late reply for another take or track is dropped.
let loading = 0;

const $ = (id) => document.getElementById(id);

function seconds(value) {
  return value.toFixed(1);
}

// A typed number of seconds, with a point or a comma; NaN when it is neither.
function typed(box) {
  return Number(box.value.replace(',', '.'));
}

function draw() {
  const canvas = $('trimWave');
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !peaks.length) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext('2d');
  ctx.scale(scale, scale);
  const css = getComputedStyle(canvas);
  const kept = css.getPropertyValue('--accent').trim();
  const cut = css.getPropertyValue('--control-border').trim();
  const slot = width / peaks.length;
  // Scaled to the loudest slice, so a quiet take still shows its shape.
  const loudest = Math.max(...peaks) || 1;
  peaks.forEach((peak, i) => {
    const at = ((i + 0.5) / peaks.length) * duration;
    const bar = Math.max(1, (peak / loudest) * height);
    ctx.fillStyle = at >= start && at <= end ? kept : cut;
    ctx.fillRect(i * slot, (height - bar) / 2, Math.max(1, slot - 0.5), bar);
  });
  ctx.fillStyle = css.getPropertyValue('--ink').trim();
  for (const at of [start, end]) {
    ctx.fillRect(Math.min(width - 2, (at / duration) * width), 0, 2, height);
  }
}

// One write path for both points: the slider, the number box and the drawing.
function setPoints(nextStart, nextEnd) {
  start = Math.min(Math.max(0, nextStart), duration - STEP_S);
  end = Math.max(Math.min(duration, nextEnd), start + STEP_S);
  for (const [id, value] of [['trimStart', start], ['trimEnd', end]]) {
    $(id).value = String(value);
    $(`${id}Box`).value = seconds(value);
  }
  showKept();
  draw();
}

// The kept length is what the points hold; silence cutting shortens it further.
function showKept() {
  if (!duration) return;
  const more = isOn($('cutSilence')) ? ', before silence is cut' : '';
  $('trimSummary').textContent =
    `Keeping ${seconds(end - start)} s of ${seconds(duration)} s${more}`;
}

function reset() {
  loading += 1;
  duration = 0;
  peaks = [];
  $('trimPoints').hidden = true;
  $('trimSummary').textContent = '';
}

async function load() {
  reset();
  const ticket = loading;
  $('trimSummary').textContent = 'Reading the waveform…';
  try {
    const r = await authFetch(`/api/sessions/${takeId}/waveform${track ? `?track=${track}` : ''}`);
    if (!r.ok) throw new Error(await readErrorMessage(r));
    const data = await r.json();
    if (ticket !== loading) return;
    if (!(data.duration_seconds > STEP_S)) throw new Error('this take is too short to trim');
    duration = data.duration_seconds;
    peaks = data.peaks;
    for (const id of ['trimStart', 'trimEnd']) $(id).max = String(duration);
    $('trimPoints').hidden = false;
    setPoints(0, duration);
  } catch (err) {
    if (ticket !== loading) return;
    console.warn('waveform failed:', err);
    $('trimSummary').textContent = "Couldn't read the waveform: " + (err.message || err);
  }
}

// What the download sheet says its converted copies will have cut.
function showApplied() {
  const params = trimParams();
  const said = [];
  if (params.start || params.end) said.push(`keep ${seconds(start)} to ${seconds(end)} s`);
  if (params.cut_silence) said.push('cut silence');
  $('trimApplied').hidden = !said.length;
  $('trimApplied').textContent = said.length ? `WAV and processed copies: ${said.join(', ')}.` : '';
}

/* Nothing cut, for the take the download sheet is about to show. */
export function resetTrim(id, first = '') {
  takeId = id;
  track = first;
  setSwitch($('cutSilence'), false);
  $('silenceOptions').hidden = true;
  reset();
  showApplied();
}

// The points belong to one track's waveform, so another track starts uncut.
export function setTrimTrack(next) {
  if (next === track) return;
  track = next;
  reset();
  showApplied();
}

/* The query fields a converted copy takes; empty when nothing is to be cut. */
export function trimParams() {
  const params = {};
  if (duration && start >= STEP_S / 2) params.start = seconds(start);
  if (duration && end <= duration - STEP_S / 2) params.end = seconds(end);
  if (isOn($('cutSilence'))) {
    params.cut_silence = 'true';
    for (const [name, id] of [['silence_db', 'silenceLevel'], ['silence_min', 'silenceMin']]) {
      params[name] = $(id).querySelector('[aria-pressed="true"]').dataset.value;
    }
  }
  return params;
}

export function initTrim() {
  const sheet = $('trimSheet');
  $('openTrim').addEventListener('click', () => {
    sheet.showModal();
    if (duration) draw();
    else load();
  });
  for (const btn of sheet.querySelectorAll('.detail-close, [data-sheet-done]')) {
    btn.addEventListener('click', () => sheet.close());
  }
  sheet.addEventListener('click', (e) => { if (e.target === sheet) sheet.close(); });
  sheet.addEventListener('close', showApplied);
  $('trimStart').addEventListener('input', (e) => setPoints(Math.min(Number(e.target.value), end - STEP_S), end));
  $('trimEnd').addEventListener('input', (e) => setPoints(start, Math.max(Number(e.target.value), start + STEP_S)));
  $('trimStartBox').addEventListener('change', (e) => setPoints(typed(e.target) || 0, end));
  $('trimEndBox').addEventListener('change', (e) => setPoints(start, typed(e.target) || duration));
  $('cutSilence').addEventListener('click', () => {
    const on = !isOn($('cutSilence'));
    setSwitch($('cutSilence'), on);
    $('silenceOptions').hidden = !on;
    showKept();
  });
  for (const id of ['silenceLevel', 'silenceMin']) {
    $(id).addEventListener('click', (e) => {
      const chosen = e.target.closest('.segmented-item');
      if (!chosen) return;
      for (const seg of $(id).querySelectorAll('.segmented-item')) {
        seg.setAttribute('aria-pressed', String(seg === chosen));
      }
    });
  }
  new ResizeObserver(() => draw()).observe($('trimWave'));
}
