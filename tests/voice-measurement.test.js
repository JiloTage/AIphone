import test from 'node:test';
import assert from 'node:assert/strict';
import { speechRequests, summarize } from '../scripts/measure-voice.mjs';

test('a saved voice measurement inherits the reference and settings from the call', () => {
  const [baseline] = speechRequests(false);
  assert.equal(baseline.reference_id, '');
  assert.equal(baseline.options.seed, 42);
  assert.deepEqual(speechRequests(true)[0], { type: 'speak', id: '1', text: baseline.text });
});

test('a fast overall stream can still run out between sentences', () => {
  const chunks = [{ at: 300, bytes: 65_280 }, { at: 1230, bytes: 192_000 }, { at: 1650, bytes: 96_000 }];
  assert.deepEqual(summarize(100, chunks, 1700, 48000), {
    firstMs: 200, totalMs: 1600, seconds: 3.68, rtfx: 2.3, minMarginMs: -250,
  });
});

test('packet timing uses the stream rate and does not invent a margin for one packet', () => {
  const chunk = { at: 100, bytes: 24_000 };
  assert.equal(summarize(0, [chunk], 120, 24000).minMarginMs, null);
  assert.equal(summarize(0, [chunk, { ...chunk, at: 400 }], 420, 24000).minMarginMs, 200);
  assert.throws(() => summarize(0, [], 420, 24000));
  assert.throws(() => summarize(0, [{ ...chunk, bytes: 1 }], 420, 48000));
});
