/* The level meter under the recorder: one dBFS bar per channel with peak hold
 * and a clip latch, live during a take and during a level check before it.
 *
 * It shows for High and Studio only, where the browser's automatic gain is off
 * and the level is the person's to set. A level check opens the mic once and
 * the take that follows records that same stream (`handOver`).
 *
 * A take with the computer's audio is also watched here: a computer channel
 * that stays silent from the start is said so under the recorder.
 */

'use strict';

import { els } from '../state.js';
import { showToast } from '../ui.js';
import {
  FLOOR_DB, SILENT_CHANNEL, canMeterPeaks, createPeakTap, nextChannel,
} from './peak-level.js';
import { pressedQuality } from './quality.js';
import { CHANNEL_NAMES, canCaptureComputer, channelsOf } from './sources.js';
import { releaseStreams, syncSecondMic } from './second-mic.js';
import { syncComputerInput } from './computer-input.js';

let tap = null;
// The level check's mic request, from the tap until a take or a stop claims it.
let check = null;
let taking = false;
let channels = [];
let rows = [];
let rowsFor = '';
// The take's computer channel, watched until it is first heard.
let watched = null;

// The tap reports about twenty times a second: five seconds of nothing.
const SILENT_REPORTS = 100;
// The meter's floor (-60 dBFS) as an amplitude; anything above it is sound.
const HEARD_PEAK = 10 ** (FLOOR_DB / 20);

function metered() {
  return canMeterPeaks() && pressedQuality(els.recordQuality) !== 'voice';
}

function channelName(index, count, labels) {
  if (labels?.[index]) return CHANNEL_NAMES[labels[index]];
  if (count === 1) return 'Mic';
  if (count === 2) return index ? 'R' : 'L';
  return String(index + 1);
}

function buildRow(index, count, labels) {
  const row = document.createElement('div');
  row.className = 'peak-row';
  row.innerHTML = '<span class="peak-name"></span>'
    + '<span class="peak-bar" role="meter" aria-valuemin="-60" aria-valuemax="0">'
    + '<span class="peak-fill"></span><span class="peak-hold"></span></span>'
    + '<span class="peak-value"></span>'
    + '<button type="button" class="button-surface peak-clip" data-track="record.clip-reset">Clip</button>';
  const name = channelName(index, count, labels);
  row.querySelector('.peak-name').textContent = name;
  row.querySelector('.peak-bar').setAttribute('aria-label', `Peak level, ${name}`);
  const clip = row.querySelector('.peak-clip');
  clip.addEventListener('click', () => {
    channels[index] = { ...channels[index], clipped: false };
    paint(index);
  });
  return {
    row,
    fill: row.querySelector('.peak-fill'),
    hold: row.querySelector('.peak-hold'),
    bar: row.querySelector('.peak-bar'),
    value: row.querySelector('.peak-value'),
    clip,
  };
}

// A latched channel keeps its row even when the next input has fewer channels.
function layout(count) {
  const needed = Math.max(count, channels.map((c) => c.clipped).lastIndexOf(true) + 1);
  const labels = tap?.stream?.partner ? ['mic1', 'mic2'] : channelsOf(tap?.stream);
  const key = String(labels);
  if (rows.length === needed && key === rowsFor) return;
  rowsFor = key;
  rows = Array.from({ length: needed }, (_, i) => buildRow(i, needed, labels));
  channels = rows.map((_, i) => channels[i] || SILENT_CHANNEL);
  els.peakRows.replaceChildren(...rows.map((r) => r.row));
  rows.forEach((_, i) => paint(i));
}

const share = (db) => (db - FLOOR_DB) / -FLOOR_DB;

function paint(index) {
  const { fill, hold, bar, value, clip } = rows[index];
  const channel = channels[index];
  const heard = channel.hold > FLOOR_DB;
  fill.style.transform = `scaleX(${share(channel.db)})`;
  hold.style.left = `${share(channel.hold) * 100}%`;
  hold.hidden = !heard;
  bar.setAttribute('aria-valuenow', String(Math.round(channel.db)));
  value.textContent = heard ? `${channel.hold.toFixed(1)} dB` : '—';
  clip.setAttribute('aria-pressed', String(channel.clipped));
  clip.disabled = !channel.clipped;
  clip.title = channel.clipped ? 'Reached full scale — tap to reset' : 'No clipping';
}

function warnSilent(text) {
  els.computerSilent.textContent = text;
  els.computerSilent.hidden = !text;
}

function watchComputer(peaks) {
  if (!watched) return;
  if (peaks[watched.index] > HEARD_PEAK) {
    watched = null;
    warnSilent('');
    return;
  }
  watched.reports += 1;
  if (watched.reports !== SILENT_REPORTS) return;
  console.info('[recorder] the computer track is silent after the first seconds');
  warnSilent(watched.input
    ? `No computer audio from ${watched.input}: is the app playing into it?`
    : 'No computer audio: is the app playing through your default output?');
}

function onPeaks(peaks) {
  watchComputer(peaks);
  layout(peaks.length);
  const now = performance.now();
  peaks.forEach((peak, i) => {
    channels[i] = nextChannel(channels[i], peak, now);
    paint(i);
  });
}

function sync() {
  els.sourcesItem.hidden = !(canCaptureComputer() && pressedQuality(els.recordQuality) !== 'voice');
  syncSecondMic();
  els.peakMeter.hidden = !metered();
  els.levelCheck.hidden = taking;
  els.levelCheck.setAttribute('aria-pressed', String(Boolean(check)));
  els.levelCheck.textContent = check ? 'Stop check' : 'Check level';
  syncComputerInput();
}

// Drop the graph; the bars fall to silence and a lit clip latch stays lit.
function closeTap() {
  if (!tap) return;
  tap.close();
  tap = null;
  channels = channels.map((c) => ({ ...SILENT_CHANNEL, clipped: c.clipped }));
  rows.forEach((_, i) => paint(i));
}

/* Release the level check's mic. Safe to call at any time. */
export function stopLevelCheck() {
  if (!check) return;
  const pending = check;
  check = null;
  closeTap();
  pending.then(releaseStreams, () => {});
  sync();
}

/* The level check button. `openMic()` asks for the mic as a take would. */
export async function toggleLevelCheck(openMic) {
  if (check) { stopLevelCheck(); return; }
  if (taking || !metered()) return;
  tap = createPeakTap(onPeaks);
  const pending = openMic();
  check = pending;
  sync();
  try {
    const stream = await pending;
    // Stopped, or taken over by a take, while the permission prompt was up.
    if (check !== pending) return;
    stream.getAudioTracks().forEach((t) => t.addEventListener('ended', () => {
      if (check === pending) stopLevelCheck();
    }));
    tap.connect(stream);
  } catch (err) {
    if (check !== pending) return;
    console.warn('[level] the level check could not open its input:', err);
    stopLevelCheck();
    showToast(err.userMessage || 'Mic permission denied', 'error');
  }
}

/* A take begins, inside its Record tap. Returns the level check's mic request
 * for the take to record, or null when no check runs. */
export function handOver() {
  const pending = check;
  check = null;
  taking = true;
  if (!metered()) closeTap();
  else if (!tap) tap = createPeakTap(onPeaks);
  sync();
  return pending;
}

/* The take's live stream. */
export function meterTake(stream) {
  if (!tap) return;
  const index = channelsOf(stream)?.indexOf('computer') ?? -1;
  if (index >= 0) {
    watched = { index, reports: 0, input: stream.getAudioTracks()[0].computerInput };
  }
  tap.connect(stream);
}

/* The take stopped recording, or never started. */
export function endMeter() {
  watched = null;
  warnSilent('');
  closeTap();
}

/* The take has settled: the check is offered again. */
export function releaseMeter() {
  closeTap();
  taking = false;
  sync();
}

export function initPeakMeter() {
  // Every way the preset changes (a tap, the saved default) lands on aria-pressed.
  new MutationObserver(() => {
    stopLevelCheck();
    sync();
  }).observe(els.recordQuality, { subtree: true, attributeFilter: ['aria-pressed'] });
  // A check holds the inputs it opened, so another choice ends it.
  els.recordSources.addEventListener('click', stopLevelCheck);
  els.secondMic.addEventListener('change', stopLevelCheck);
  els.computerInput.addEventListener('change', stopLevelCheck);
  sync();
}
