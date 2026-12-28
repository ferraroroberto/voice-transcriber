/* Recording quality presets: what each one asks of the mic and the recorder.
 *
 * Voice is dictation: the browser's voice processing stays on and it picks its
 * own bitrate, so nothing here touches it. High and Studio turn echo
 * cancellation, noise suppression and automatic gain off and set the bitrate.
 * Studio records compressed audio until lossless capture exists.
 */

'use strict';

// bits per second, by the number of channels the mic delivers
const BITRATES = {
  high: { mono: 128000, stereo: 256000 },
  studio: { mono: 256000, stereo: 510000 },
};

const PROCESSING = ['echoCancellation', 'noiseSuppression', 'autoGainControl'];

// `base` is the app's device pick: true, or `{deviceId}`.
export function audioConstraintsFor(quality, base) {
  if (!BITRATES[quality]) return base;
  const constraints = { ...(base === true ? {} : base), channelCount: { ideal: 2 } };
  for (const name of PROCESSING) constraints[name] = false;
  return constraints;
}

// The recorder core takes no bitrate, only the MediaRecorder class to build
// with (its `env`), so the bitrate goes in through a subclass. The channel count
// is known only once the mic is granted, which is when it is constructed.
export function recorderEnvFor(quality) {
  const bitrates = BITRATES[quality];
  const Base = globalThis.MediaRecorder;
  if (!bitrates || !Base) return {};
  class QualityRecorder extends Base {
    constructor(stream, options) {
      const stereo = trackSettings(stream).channelCount === 2;
      super(stream, { ...options, audioBitsPerSecond: stereo ? bitrates.stereo : bitrates.mono });
    }
  }
  return { MediaRecorder: QualityRecorder };
}

export function trackSettings(stream) {
  const track = stream.getAudioTracks()[0];
  return (track && track.getSettings && track.getSettings()) || {};
}

// What the browser says it did, never what was asked: 'unknown' when it does
// not report all three settings and none is reported on.
export function voiceProcessing(settings) {
  const values = PROCESSING.map((name) => settings[name]);
  if (values.some(Boolean)) return 'on';
  return values.every((v) => v === false) ? 'off' : 'unknown';
}

// The presets are segmented controls: the pressed segment is the state.
export function pressedQuality(control) {
  const seg = control.querySelector('[aria-pressed="true"]');
  return seg ? seg.dataset.quality : 'voice';
}

export function showQuality(control, quality) {
  for (const seg of control.querySelectorAll('.segmented-item')) {
    seg.setAttribute('aria-pressed', String(seg.dataset.quality === quality));
  }
}
