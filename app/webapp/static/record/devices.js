/* Which physical input a device id names.
 *
 * Chrome lists the aliases "default" and "communications" beside the real
 * devices they stand for, and a track opened through one reports the alias as
 * its device id. Comparing raw ids would miss that the default mic and a picked
 * input are the same hardware.
 */

'use strict';

const ALIASES = ['default', 'communications'];

export function isAlias(deviceId) {
  return ALIASES.includes(deviceId);
}

/* The real device id behind `deviceId` in `inputs` (enumerateDevices' audio
 * inputs), or '' when it cannot be told. An alias shares its device's group and
 * ends in its label ("Default - Desk mic"); the group alone is not enough, since
 * every endpoint of one mixer can share it.
 */
export function realDeviceId(deviceId, inputs) {
  if (!deviceId || !isAlias(deviceId)) return deviceId || '';
  const alias = inputs.find((d) => d.deviceId === deviceId);
  if (!alias?.label) return '';
  const real = inputs.filter((d) => !isAlias(d.deviceId) && d.label
    && d.groupId === alias.groupId && alias.label.endsWith(d.label));
  return real.length === 1 ? real[0].deviceId : '';
}

/* 'one', 'two' or 'unknown': whether two open inputs are the same device. */
export function compareDevices(a, b, inputs) {
  if (a && a === b) return 'one';
  const [one, two] = [a, b].map((id) => realDeviceId(id, inputs));
  if (!one || !two) return 'unknown';
  return one === two ? 'one' : 'two';
}
