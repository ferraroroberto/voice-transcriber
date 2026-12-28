/* Sample peaks per channel: the numbers behind the level meter.
 *
 * An AudioWorklet reads every sample, so a single full-scale one is never
 * missed between two looks. The arithmetic (dBFS, peak hold, clip latch) is
 * pure and needs no browser.
 */

'use strict';

// The bottom of the meter's scale.
export const FLOOR_DB = -60;
// How long a peak stays marked before the mark drops to the live level.
export const HOLD_MS = 1500;
// The highest positive 16-bit sample reads 0.99997, so full scale sits just under 1.
export const CLIP_AT = 0.999;

export const SILENT_CHANNEL = Object.freeze({
  db: FLOOR_DB, hold: FLOOR_DB, holdUntil: 0, clipped: false,
});

export function toDbfs(peak) {
  return peak > 0 ? Math.max(FLOOR_DB, Math.min(0, 20 * Math.log10(peak))) : FLOOR_DB;
}

// One channel after a new peak. The clip latch only ever turns on here.
export function nextChannel(prev, peak, now) {
  const db = toDbfs(peak);
  const held = db < prev.hold && now < prev.holdUntil;
  return {
    db,
    hold: held ? prev.hold : db,
    holdUntil: held ? prev.holdUntil : now + HOLD_MS,
    clipped: prev.clipped || peak >= CLIP_AT,
  };
}

// Served as a blob so the worklet is versioned with this module, like the
// lossless capture's. Posts one peak per channel about twenty times a second.
const WORKLET_SOURCE = `
registerProcessor('peak-tap', class extends AudioWorkletProcessor {
  constructor() {
    super();
    this.peaks = [];
    this.fill = 0;
  }
  process(inputs) {
    const input = inputs[0];
    if (!input.length) return true;
    for (let c = 0; c < input.length; c++) {
      let peak = this.peaks[c] || 0;
      for (let i = 0; i < input[c].length; i++) peak = Math.max(peak, Math.abs(input[c][i]));
      this.peaks[c] = peak;
    }
    this.fill += input[0].length;
    if (this.fill >= sampleRate / 20) {
      this.port.postMessage(this.peaks);
      this.peaks = [];
      this.fill = 0;
    }
    return true;
  }
});
`;

export function canMeterPeaks() {
  return Boolean(globalThis.AudioContext && globalThis.AudioWorkletNode);
}

/* Reads `stream` and calls `onPeaks([peak, ...])`, one entry per channel.
 * Call it inside a tap: iOS resumes an AudioContext only there, so the stream
 * may follow later, through `connect`. `close()` never stops the tracks.
 */
export function createPeakTap(onPeaks) {
  const context = new AudioContext();
  context.resume().catch(() => {});
  let closed = false;
  let stream = null;

  async function open(mic) {
    const url = URL.createObjectURL(new Blob([WORKLET_SOURCE], { type: 'text/javascript' }));
    try {
      await context.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    if (closed) return;
    // `max` and `discrete` keep every channel the source has, unmixed; a mixed
    // track (sources.js) names how many it has.
    const labels = mic.getAudioTracks()[0].channelLabels;
    const count = mic.partner ? 2 : labels?.length;
    const node = new AudioWorkletNode(context, 'peak-tap', {
      ...(count ? { channelCount: count, channelCountMode: 'explicit' }
        : { channelCountMode: 'max' }),
      channelInterpretation: 'discrete',
    });
    node.port.onmessage = (e) => { if (!closed) onPeaks(e.data); };
    if (mic.partner) joinPair(mic).connect(node);
    else context.createMediaStreamSource(mic).connect(node);
    // The node writes no output; the connection keeps it being pulled.
    node.connect(context.destination);
  }

  // Two devices side by side, each folded to one channel, for the bars only.
  function joinPair(mic) {
    const merger = context.createChannelMerger(2);
    [mic, mic.partner].forEach((each, index) => {
      const mono = context.createGain();
      mono.channelCount = 1;
      mono.channelCountMode = 'explicit';
      context.createMediaStreamSource(each).connect(mono);
      mono.connect(merger, 0, index);
    });
    return merger;
  }

  return {
    get stream() { return stream; },
    connect(mic) {
      if (stream || closed) return;
      stream = mic;
      open(mic).catch((err) => console.warn('[level] the input level is not measured:', err));
    },
    close() {
      if (closed) return;
      closed = true;
      context.close().catch(() => {});
    },
  };
}
