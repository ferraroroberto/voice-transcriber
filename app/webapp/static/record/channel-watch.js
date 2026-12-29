/* Watches each channel of a take that carries the computer's audio: warns when
 * one stays silent from the start, and keeps what it measured for the log.
 *
 * It holds two levels per source: what the input delivered, and what reached the
 * recorded track. A silent file is then traced to a dead input or to the mix.
 */

'use strict';

import { FLOOR_DB } from './peak-level.js';

// The meter reports about twenty times a second: five seconds of nothing.
const SILENT_REPORTS = 100;
// The meter's floor (-60 dBFS) as an amplitude; anything above it is sound.
const HEARD_PEAK = 10 ** (FLOOR_DB / 20);

// A quiet room can sit under the floor while the other side talks, so only a
// mic that delivers nothing at all is called silent.
const heardAbove = (name) => (name === 'mic' ? 0 : HEARD_PEAK);

function warningFor(name, input) {
  if (name === 'mic') return 'No sound from the mic: is it muted, or the wrong one?';
  return input
    ? `No computer audio from ${input}: is the app playing into it?`
    : 'No computer audio: is the app playing through your default output?';
}

const toDb = (peak) => (peak > 0 ? Math.round(200 * Math.log10(peak)) / 10 : null);

/* `labels` are the channels of `track` (sources.js); `warn(text)` shows the
 * warning, '' clears it.
 */
export function createChannelWatch(track, labels, warn) {
  const peaks = labels.map(() => 0);
  let reports = 0;
  let shown = '';

  function summary() {
    const info = track.captureInfo();
    return {
      ...info,
      sources: info.sources.map((source, i) => ({
        ...source, source_db: toDb(source.peak), recorded_db: toDb(peaks[i]), peak: undefined,
      })),
    };
  }

  function log(when) {
    console.info(`[recorder] channel levels ${when}: ${JSON.stringify(summary())}`);
  }

  return {
    // One meter report: the peak of each recorded channel since the last.
    take(now) {
      now.forEach((peak, i) => { if (i in peaks) peaks[i] = Math.max(peaks[i], peak); });
      track.sampleSources();
      reports += 1;
      if (reports === SILENT_REPORTS) log('after the first seconds');
      if (reports < SILENT_REPORTS) return;
      const text = labels.filter((name, i) => peaks[i] <= heardAbove(name))
        .map((name) => warningFor(name, track.computerInput)).join(' ');
      if (text === shown) return;
      shown = text;
      warn(text);
    },
    // The take is over: log the whole of it, and return it for the server's log.
    end() {
      log('over the take');
      return summary();
    },
  };
}
