/* Lossless capture for the Studio preset: PCM from an AudioWorklet, streamed as
 * one 24-bit WAV at the rate and channel count the audio graph delivers.
 *
 * It stands in for MediaRecorder through the recorder core's `env` seam, so the
 * chunking, upload and single-upload fallback are the same as a compressed take.
 * The header goes out first with open-ended sizes, which the server closes when
 * the take finishes. Every later chunk is whole frames, so a lost one leaves a
 * gap and the file still reads.
 */

'use strict';

const BYTES_PER_SAMPLE = 3;
const OPEN_ENDED = 0xFFFFFFFF;
// How long a stop waits for the worklet's last block: a suspended context
// (backgrounded phone) never answers.
const FLUSH_TIMEOUT_MS = 500;
// A multiple of the frame size for 1 to 8 channels (about 8 MB), so a lost
// piece of a split upload leaves the channels in place.
const PIECE_BYTES = 3 * 840 * 3200;

// Served as a blob so the worklet is versioned with this module: a second
// static file would be cached under a URL no import stamps.
const WORKLET_SOURCE = `
registerProcessor('pcm-tap', class extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.frames = options.processorOptions.chunkFrames;
    this.planes = null;
    this.fill = 0;
    this.started = false;
    this.port.onmessage = () => { this.send(); this.port.postMessage(null); this.done = true; };
  }
  send() {
    if (!this.fill) return;
    const planes = this.planes.map((p) => p.slice(0, this.fill));
    this.port.postMessage(planes, planes.map((p) => p.buffer));
    this.fill = 0;
  }
  process(inputs) {
    const input = inputs[0];
    if (this.done) return false;
    if (!input.length) return true;
    // The first audio: when this recorder really started.
    if (!this.started) { this.started = true; this.port.postMessage('started'); }
    // The first block fixes the channel count: the header can name only one.
    if (!this.planes) this.planes = input.map(() => new Float32Array(this.frames));
    const length = input[0].length;
    for (let c = 0; c < this.planes.length; c++) {
      this.planes[c].set(input[c] || input[0], this.fill);
    }
    this.fill += length;
    if (this.fill + length > this.frames) this.send();
    return true;
  }
});
`;

export function canCapturePcm() {
  return Boolean(globalThis.AudioContext && globalThis.AudioWorkletNode);
}

export function wavHeader(sampleRate, channels) {
  // More than two channels needs the extensible form to be read as such.
  const extensible = channels > 2;
  const fmtSize = extensible ? 40 : 16;
  const view = new DataView(new ArrayBuffer(28 + fmtSize));
  const tag = (at, text) => [...text].forEach((ch, i) => view.setUint8(at + i, ch.charCodeAt(0)));
  tag(0, 'RIFF');
  view.setUint32(4, OPEN_ENDED, true);
  tag(8, 'WAVE');
  tag(12, 'fmt ');
  view.setUint32(16, fmtSize, true);
  view.setUint16(20, extensible ? 0xFFFE : 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * channels * BYTES_PER_SAMPLE, true);
  view.setUint16(32, channels * BYTES_PER_SAMPLE, true);
  view.setUint16(34, BYTES_PER_SAMPLE * 8, true);
  if (extensible) {
    view.setUint16(36, 22, true);
    view.setUint16(38, BYTES_PER_SAMPLE * 8, true);
    view.setUint32(40, 0, true); // no speaker positions claimed
    // the PCM sub-format GUID
    [1, 0, 0, 0, 0, 0, 0x10, 0, 0x80, 0, 0, 0xAA, 0, 0x38, 0x9B, 0x71]
      .forEach((byte, i) => view.setUint8(44 + i, byte));
  }
  tag(20 + fmtSize, 'data');
  view.setUint32(24 + fmtSize, OPEN_ENDED, true);
  return new Uint8Array(view.buffer);
}

// A finished take's blob cut for upload: the header travels with the first piece.
export function splitTake(blob, channels, pieceBytes = PIECE_BYTES) {
  const pieces = [];
  let from = 0;
  let to = (channels > 2 ? 68 : 44) + pieceBytes;
  while (from < blob.size) {
    pieces.push(blob.slice(from, to, blob.type));
    from = to;
    to += pieceBytes;
  }
  return pieces;
}

// Float planes to interleaved little-endian 24-bit.
export function encodePcm24(planes) {
  const channels = planes.length;
  const frames = planes[0].length;
  const out = new Uint8Array(frames * channels * BYTES_PER_SAMPLE);
  let at = 0;
  for (let i = 0; i < frames; i++) {
    for (let c = 0; c < channels; c++) {
      const s = Math.max(-1, Math.min(1, planes[c][i]));
      const v = Math.min(0x7FFFFF, Math.round(s * 0x800000));
      out[at++] = v & 0xFF;
      out[at++] = (v >> 8) & 0xFF;
      out[at++] = (v >> 16) & 0xFF;
    }
  }
  return out;
}

// The context runs at the mic's own rate when the browser reports it, so the
// audio is never resampled; `primed` is the one made inside the tap.
function contextFor(primed, rate) {
  if (primed && (!rate || primed.sampleRate === rate)) return primed;
  if (primed) primed.close().catch(() => {});
  return new AudioContext(rate ? { sampleRate: rate } : undefined);
}

class PcmRecorder extends EventTarget {
  // `claim(rate)` hands over the context to run in.
  constructor(stream, { claim, onFormat, onError }) {
    super();
    this.stream = stream;
    this.onFormat = onFormat;
    this.onError = onError;
    this.mimeType = 'audio/wav';
    this.state = 'inactive';
    const settings = stream.getAudioTracks()[0].getSettings?.() || {};
    this.context = claim(settings.sampleRate);
  }

  start(chunkMs) {
    this.state = 'recording';
    this.ready = this.open(chunkMs).catch((err) => {
      console.error('[recorder] lossless capture failed to start:', err);
      this.onError?.(err);
    });
  }

  async open(chunkMs) {
    const context = this.context;
    const url = URL.createObjectURL(new Blob([WORKLET_SOURCE], { type: 'text/javascript' }));
    try {
      await context.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    await context.resume();
    this.source = context.createMediaStreamSource(this.stream);
    // `max` and `discrete` keep every channel the source has, unmixed. A mixed
    // track (sources.js) names its channels: its source node reads as two until
    // the first audio arrives, so the count is taken from the labels.
    const labels = this.stream.getAudioTracks()[0].channelLabels;
    this.node = new AudioWorkletNode(context, 'pcm-tap', {
      ...(labels ? { channelCount: labels.length, channelCountMode: 'explicit' }
        : { channelCountMode: 'max' }),
      channelInterpretation: 'discrete',
      processorOptions: { chunkFrames: Math.round(context.sampleRate * chunkMs / 1000) },
    });
    this.node.port.onmessage = (e) => this.take(e.data);
    this.source.connect(this.node);
    // The node writes no output; the connection keeps it being pulled.
    this.node.connect(context.destination);
  }

  take(planes) {
    if (planes === 'started') {
      this.dispatchEvent(new Event('start'));
      return;
    }
    if (!planes) {
      this.flushed?.();
      return;
    }
    const parts = [encodePcm24(planes)];
    if (!this.channels) {
      this.channels = planes.length;
      parts.unshift(wavHeader(this.context.sampleRate, this.channels));
      this.onFormat?.({ sampleRate: this.context.sampleRate, channels: this.channels });
    }
    const event = new Event('dataavailable');
    event.data = new Blob(parts, { type: this.mimeType });
    this.dispatchEvent(event);
  }

  stop() {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    this.finish();
  }

  async finish() {
    await this.ready;
    if (this.node) {
      let timer;
      await new Promise((resolve) => {
        this.flushed = resolve;
        timer = setTimeout(resolve, FLUSH_TIMEOUT_MS);
        this.node.port.postMessage('flush');
      });
      clearTimeout(timer);
      this.node.port.onmessage = null;
      this.source.disconnect();
      this.node.disconnect();
    }
    this.context.close().catch(() => {});
    this.dispatchEvent(new Event('stop'));
  }
}

/* One take's capture. `prime` is done at creation, inside the Record tap (iOS
 * resumes an AudioContext only there); `env` is what the recorder core builds
 * with; `onFormat({sampleRate, channels})` reports what is being written, and
 * `onError(err)` that nothing can be.
 */
export function createPcmCapture({ onFormat, onError } = {}) {
  let primed = canCapturePcm() ? new AudioContext() : null;
  let written = 0;
  const hooks = {
    claim: (rate) => {
      const context = contextFor(primed, rate);
      primed = null;
      return context;
    },
    onFormat: (format) => {
      written = format.channels;
      onFormat?.(format);
    },
    onError,
  };

  return {
    env: {
      MediaRecorder: class extends PcmRecorder {
        constructor(stream) { super(stream, hooks); }
      },
    },
    pieces: (blob) => splitTake(blob, written),
    // For a take that never built its recorder (mic refused).
    close: () => { primed?.close().catch(() => {}); primed = null; },
  };
}
