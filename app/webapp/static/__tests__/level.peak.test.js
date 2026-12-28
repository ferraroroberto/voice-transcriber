// Vitest tests for the level meter's arithmetic (record/peak-level.js).
//
//   npx vitest run app/webapp/static/__tests__/

import { describe, expect, it } from 'vitest';

import {
  FLOOR_DB, HOLD_MS, SILENT_CHANNEL, nextChannel, toDbfs,
} from '../record/peak-level.js';

describe('toDbfs', () => {
  it('reads full scale as 0 and silence as the floor', () => {
    expect(toDbfs(1)).toBe(0);
    expect(toDbfs(1.5)).toBe(0);
    expect(toDbfs(0)).toBe(FLOOR_DB);
    expect(toDbfs(0.5)).toBeCloseTo(-6.02, 2);
  });
});

describe('nextChannel', () => {
  it('holds a peak, then lets the mark fall', () => {
    const loud = nextChannel(SILENT_CHANNEL, 0.5, 1000);
    const held = nextChannel(loud, 0.1, 1000 + HOLD_MS - 1);
    expect(held.hold).toBe(loud.db);
    expect(held.db).toBeCloseTo(-20, 5);
    expect(nextChannel(held, 0.1, 1000 + HOLD_MS).hold).toBe(held.db);
  });

  it('latches a clip at full scale and keeps it through quieter audio', () => {
    expect(nextChannel(SILENT_CHANNEL, 0.99, 0).clipped).toBe(false);
    const clipped = nextChannel(SILENT_CHANNEL, 32767 / 32768, 0);
    expect(clipped.clipped).toBe(true);
    expect(nextChannel(clipped, 0, HOLD_MS * 2).clipped).toBe(true);
  });
});
