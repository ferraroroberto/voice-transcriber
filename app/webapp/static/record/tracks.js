/* The sources inside one take: the two channels of a mic-and-computer take, or
 * the two tracks of a two-mic take. The open take's player and the download
 * sheet both read them here. `source` is 'both', '1' or '2', as the server's
 * `track` numbers them.
 */

'use strict';

import { CHANNEL_NAMES } from './sources.js';

/* What `take` ({tracks, channels}) can be split into; empty for a single source. */
export function takeTracks(take) {
  let names = [];
  if (take.tracks > 1) names = [CHANNEL_NAMES.mic1, CHANNEL_NAMES.mic2];
  else if (take.channels?.length > 1) names = take.channels.map((c) => CHANNEL_NAMES[c]);
  if (!names.length) return [];
  return [{ source: 'both', label: 'Both' },
    ...names.map((label, i) => ({ source: String(i + 1), label }))];
}
