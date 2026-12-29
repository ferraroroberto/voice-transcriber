/* Where the computer side of a take comes from: the browser's share prompt, or
 * an audio input device.
 *
 * A share hears what reaches the default output only, so an app that a mixer
 * sends elsewhere is silent in it. The mixer's stream mix, exposed as an input,
 * carries that audio. The pick is saved with the other settings.
 */

'use strict';

import { els } from '../state.js';
import { selectedSources } from './sources.js';

// Chrome lists these beside the real devices they stand for.
const ALIASES = ['default', 'communications'];
const SHARE = 'Screen or tab share';

/* Offer `inputs` (enumerateDevices' audio inputs), keeping the current pick. */
export function listComputerInputs(inputs) {
  const picked = els.computerInput.value;
  const devices = inputs.filter((d) => d.deviceId && !ALIASES.includes(d.deviceId));
  els.computerInput.replaceChildren(new Option(SHARE, ''),
    ...devices.map((d, i) => new Option(d.label || `Input ${i + 1}`, d.deviceId)));
  showComputerInput(picked);
}

/* Select `deviceId`. A saved device that is not listed stays picked, so a take
 * fails on it instead of quietly recording something else.
 */
export function showComputerInput(deviceId) {
  const value = deviceId || '';
  const listed = [...els.computerInput.options].some((o) => o.value === value);
  if (!listed) els.computerInput.add(new Option('Saved input (not found)', value));
  els.computerInput.value = value;
}

/* Show the picker only while the computer's audio is what would record. */
export function syncComputerInput() {
  els.computerFrom.hidden = !['computer', 'both'].includes(selectedSources());
}
