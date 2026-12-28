/* Two mics on two devices: one take, two tracks.
 *
 * Two devices run on their own clocks, so they are never mixed into one file.
 * The first mic records as any take does; this module opens the pair, records
 * the second device with its own recorder, and notes when each recorder really
 * started so a download can line the tracks up.
 */

'use strict';

import { els } from '../state.js';
import { createRecorder } from '../_vendored/controls/recorder/recorder.js';
import { audioConstraintsFor, recorderEnvFor } from './quality.js';
import { SourceError, askMic, selectedSources, showSources } from './sources.js';

// Chrome lists these beside the real devices they stand for.
const ALIASES = ['default', 'communications'];

/* Offer the second mic from `inputs` (enumerateDevices' audio inputs); the
 * "2 mics" choice is only there when there is a second device to pick.
 */
export function listSecondMics(inputs) {
  const first = els.micSelect.value;
  const firstGroup = inputs.find((d) => d.deviceId === (first || 'default'))?.groupId;
  const others = inputs.filter((d) => d.deviceId && !ALIASES.includes(d.deviceId)
    && d.deviceId !== first && !(firstGroup && d.groupId === firstGroup));
  const picked = els.secondMic.value;
  els.secondMic.replaceChildren(...others.map((d, i) => new Option(d.label || `Mic ${i + 2}`, d.deviceId)));
  if (others.some((d) => d.deviceId === picked)) els.secondMic.value = picked;
  els.twoMicsSegment.hidden = !others.length;
  if (!others.length && els.twoMicsSegment.getAttribute('aria-pressed') === 'true') {
    // Not a click: the switch is disabled while a take runs.
    showSources('mic');
    syncSecondMic();
  }
}

/* Read the devices again: one was plugged or pulled, or the first mic changed. */
export async function refreshSecondMics() {
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    listSecondMics(devices.filter((d) => d.kind === 'audioinput'));
  } catch (err) {
    console.warn('[mics] the second mic list was not refreshed:', err);
  }
}

/* Show the second mic's picker only while "2 mics" is what would record. */
export function syncSecondMic() {
  els.twoMics.hidden = selectedSources() !== 'mics';
}

export function releaseStreams(stream) {
  for (const each of [stream, stream.partner]) each?.getTracks().forEach((t) => t.stop());
}

// Two picks can name one piece of hardware, which is not two voices.
function sameDevice(a, b) {
  const [one, two] = [a, b].map((s) => s.getAudioTracks()[0].getSettings?.() || {});
  return Boolean((one.deviceId && one.deviceId === two.deviceId)
    || (one.groupId && one.groupId === two.groupId));
}

/* The first mic's stream, with the second's as `.partner`. Both open or neither:
 * a take that asked for two voices never records just one in silence.
 */
export async function openMicPair(constraints, quality) {
  const deviceId = els.secondMic.value;
  if (!deviceId) throw new SourceError('Choose a second mic');
  const first = await askMic(constraints);
  let second = null;
  try {
    second = await askMic({ audio: audioConstraintsFor(quality, { deviceId: { exact: deviceId } }) });
    if (sameDevice(first, second)) {
      throw new SourceError('Both picks are one device: choose another second mic');
    }
  } catch (err) {
    releaseStreams(first);
    second?.getTracks().forEach((t) => t.stop());
    throw second ? err : new SourceError('The second mic could not be opened', { cause: err });
  }
  first.partner = second;
  return first;
}

/* `env` whose recorder reports, in epoch milliseconds, when it started. */
export function stampStart(env, onStart) {
  const Base = env.MediaRecorder || globalThis.MediaRecorder;
  class Stamped extends Base {
    constructor(...args) {
      super(...args);
      this.addEventListener('start', () => onStart(performance.timeOrigin + performance.now()),
        { once: true });
    }
  }
  return { ...env, MediaRecorder: Stamped };
}

/* The second device's recorder. `pcm` is its lossless capture, built inside the
 * Record tap, or null. `openSession(signal)` is the recorder core's, and `done`
 * resolves with its end result: `{streamed, blob}`.
 */
export function createSecondTrack({ quality, pcm, openSession, onLost, onFail }) {
  let settle;
  let recorder = null;
  let unwatch = null;
  const second = {
    stream: null,
    pcm,
    startedMs: null,
    done: new Promise((resolve) => { settle = resolve; }),
    start() {
      const env = stampStart(pcm ? pcm.env : recorderEnvFor(quality),
        (ms) => { second.startedMs = ms; });
      recorder = createRecorder({
        env: { ...env, mediaDevices: { getUserMedia: () => Promise.resolve(second.stream) } },
        openSession,
        onRecording: ({ stream }) => {
          const tracks = stream.getAudioTracks();
          tracks.forEach((t) => t.addEventListener('ended', onLost));
          unwatch = () => tracks.forEach((t) => t.removeEventListener('ended', onLost));
        },
        onEnd: (result) => { unwatch?.(); settle(result); },
        onError: (err) => { onFail(err); settle({ streamed: false, blob: null }); },
      });
      recorder.start();
    },
    // Idempotent, and `done` resolves whenever it is called: a recorder still
    // arming is cancelled, one never started is let go.
    stop() {
      if (!recorder) {
        second.discard();
        settle({ streamed: false, blob: null });
      } else if (!recorder.stop()) {
        recorder.cancel();
      }
    },
    // For a take that never got as far as recording.
    discard() {
      pcm?.close();
      second.stream?.getTracks().forEach((t) => t.stop());
    },
  };
  return second;
}
