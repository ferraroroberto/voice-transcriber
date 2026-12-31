// Vitest tests for the number row's parser. Run with:
//
//   npx vitest run app/webapp/static/__tests__/

import { describe, it, expect } from 'vitest';

import { parseNumber } from '../_vendored/controls/row-control/number-row.js';

const WHOLE = { min: 0, max: 24, decimal: false };
const DECIMAL = { min: 0.2, max: 10, decimal: true };

describe('parseNumber', () => {
  it.each([
    ['0', WHOLE, 0],
    [' 24 ', WHOLE, 24],
    ['25', WHOLE, null],
    ['1.5', WHOLE, null],
    ['', WHOLE, null],
    ['-1', WHOLE, null],
    ['1e1', WHOLE, null],
    ['0.2', DECIMAL, 0.2],
    ['1,5', DECIMAL, 1.5],
    ['3', DECIMAL, 3],
    ['0.1', DECIMAL, null],
    ['1.', DECIMAL, null],
  ])('%j reads as %s', (text, rule, expected) => {
    expect(parseNumber(text, rule)).toBe(expected);
  });
});
