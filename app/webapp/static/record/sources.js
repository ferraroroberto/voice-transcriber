/* What a take records: the mic, the computer's audio, both, or two mics.
 *
 * Two mics are two tracks, not channels of one (second-mic.js).
 *
 * Mic alone is the plain getUserMedia stream and never comes through here. With
 * the computer's audio in it, every source is mixed down to one channel of one
 * Web Audio graph (ch1 mic, ch2 computer), so the channels share one clock and
 * the recorder sees a single ordinary stream. Stopping that stream's track
 * releases every source; a source that ends on its own ends it too.
 *
 * The computer side is a screen or tab share, or an input device picked in its
 * place (computer-input.js).
 *
 * Offered for High and Studio only, in Chrome and Edge on a computer: Voice is
 * dictation, and other browsers cannot share audio.
 */

'use strict';

import { els } from '../state.js';
import { pressedQuality, trackSettings } from './quality.js';

export const CHANNEL_NAMES = Object.freeze({
  mic: 'Mic', computer: 'Computer', mic1: 'Mic 1', mic2: 'Mic 2',
});

const CHANNELS = Object.freeze({
  mic: ['mic'], computer: ['computer'], both: ['mic', 'computer'],
});

export function canCaptureComputer() {
  const agent = navigator.userAgentData;
  return Boolean(agent && !agent.mobile && navigator.mediaDevices?.getDisplayMedia
    && globalThis.AudioContext);
}

/* 'mic', 'computer', 'both' or 'mics': what the next take or level check records. */
export function selectedSources() {
  if (!canCaptureComputer() || pressedQuality(els.recordQuality) === 'voice') return 'mic';
  return els.recordSources.querySelector('[aria-pressed="true"]')?.dataset.sources || 'mic';
}

export function showSources(value) {
  for (const seg of els.recordSources.querySelectorAll('.segmented-item')) {
    seg.setAttribute('aria-pressed', String(seg.dataset.sources === value));
  }
}

/* The channel labels of a stream, or null for a plain mic. */
export function channelsOf(stream) {
  return stream?.getAudioTracks()[0]?.channelLabels || null;
}

// The indicator while the computer's audio is captured: over the page and in the
// tab's title, which is what stays in sight once another tab is in front.
let live = 0;
let title = '';

function setBanner(text) {
  els.computerBanner.querySelector('.computer-audio-text').textContent = text;
  document.title = text;
}

function showBanner() {
  if (!live) title = document.title;
  live += 1;
  els.computerBanner.hidden = false;
  setBanner('Listening to computer audio, not recording yet');
}

function hideBanner() {
  live -= 1;
  if (live) return;
  els.computerBanner.hidden = true;
  document.title = title;
}

/* A take has started on `stream`: say so, if it carries the computer's audio. */
export function markRecording(stream) {
  if (channelsOf(stream)?.includes('computer')) setBanner('Recording computer audio');
}

export class SourceError extends Error {
  constructor(message, options) {
    super(message, options);
    this.userMessage = message;
  }
}

// The audio as the device delivers it: processing meant for a voice would gate
// and pump a call or music.
const UNPROCESSED = Object.freeze({
  echoCancellation: false, noiseSuppression: false, autoGainControl: false,
});

async function askInput(deviceId) {
  try {
    return await navigator.mediaDevices.getUserMedia(
      { audio: { ...UNPROCESSED, deviceId: { exact: deviceId } } });
  } catch (err) {
    throw new SourceError('The computer audio input could not be opened', { cause: err });
  }
}

async function askShare() {
  // Without it, sharing a tab brings that tab to the front.
  const controller = globalThis.CaptureController ? new CaptureController() : null;
  controller?.setFocusBehavior?.('no-focus-change');
  let display;
  try {
    display = await navigator.mediaDevices.getDisplayMedia({
      // A picture cannot be left out; one frame a second keeps it cheap.
      video: { frameRate: 1 },
      audio: { ...UNPROCESSED },
      systemAudio: 'include',
      ...(controller && { controller }),
    });
  } catch (err) {
    throw new SourceError('Computer audio was not shared', { cause: err });
  }
  if (!display.getAudioTracks().length) {
    display.getTracks().forEach((t) => t.stop());
    throw new SourceError('No audio was shared: share again with “Also share audio” ticked');
  }
  return display;
}

export async function askMic(constraints) {
  try {
    return await navigator.mediaDevices.getUserMedia(constraints);
  } catch (err) {
    throw new SourceError('Mic permission denied', { cause: err });
  }
}

/* The stream for `kind` ('computer' or 'both'); `constraints` is the mic's. Call
 * it inside a tap: the share prompt is only allowed there, so the computer side
 * is asked first.
 */
export async function openSources(kind, constraints) {
  const held = [];
  let context = null;
  const release = () => {
    held.forEach((s) => s.getTracks().forEach((t) => t.stop()));
    context?.close().catch(() => {});
  };
  try {
    const deviceId = els.computerInput.value;
    const computer = await (deviceId ? askInput(deviceId) : askShare());
    held.push(computer);
    const streams = { computer };
    if (kind === 'both') {
      streams.mic = await askMic(constraints);
      held.push(streams.mic);
      if (deviceId && trackSettings(streams.mic).deviceId === deviceId) {
        throw new SourceError('Mic and computer are one device: choose another computer input');
      }
    }
    // At the first source's own rate, so the mic is not resampled.
    const rate = trackSettings(streams[CHANNELS[kind][0]]).sampleRate;
    context = new AudioContext(rate ? { sampleRate: rate } : undefined);
    await context.resume();
    const mixed = mix(context, CHANNELS[kind], streams, release);
    if (deviceId) {
      mixed.getAudioTracks()[0].computerInput = computer.getAudioTracks()[0].label || 'the input';
    }
    return mixed;
  } catch (err) {
    release();
    throw err;
  }
}

// A node that keeps `count` channels apart.
function discrete(node, count, interpretation = 'discrete') {
  node.channelCount = count;
  node.channelCountMode = 'explicit';
  node.channelInterpretation = interpretation;
  return node;
}

function mix(context, labels, streams, release) {
  // The track's channel count is fixed when the node is built.
  const out = new MediaStreamAudioDestinationNode(context, {
    channelCount: labels.length, channelCountMode: 'explicit', channelInterpretation: 'discrete',
  });
  const merger = context.createChannelMerger(labels.length);
  labels.forEach((label, index) => {
    // `speakers` folds a stereo source into its one channel.
    const mono = discrete(context.createGain(), 1, 'speakers');
    context.createMediaStreamSource(streams[label]).connect(mono);
    mono.connect(merger, 0, index);
  });
  merger.connect(out);
  dressTrack(out.stream.getAudioTracks()[0], context, labels, streams, release);
  return out.stream;
}

// The mixed track answers for its sources: their settings, their end, their release.
function dressTrack(track, context, labels, streams, release) {
  const first = streams[labels[0]];
  const settings = {
    ...trackSettings(first), channelCount: labels.length, sampleRate: context.sampleRate,
  };
  const stop = track.stop.bind(track);
  let released = false;
  track.getSettings = () => ({ ...settings });
  track.channelLabels = [...labels];
  // The mic notice prints this after "Mic:" on one short line.
  Object.defineProperty(track, 'label', {
    value: streams.mic ? 'on, with computer audio' : 'none, computer audio only',
  });
  track.stop = () => {
    stop();
    if (released) return;
    released = true;
    release();
    hideBanner();
  };
  for (const label of labels) {
    for (const source of streams[label].getTracks()) {
      source.addEventListener('ended', () => {
        if (released || track.lostSource) return;
        track.lostSource = label;
        track.dispatchEvent(new Event('ended'));
      });
    }
  }
  showBanner();
}
