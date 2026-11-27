// Candles and up/down fills take the design system's --up and --down (docs/product/ui-spec.md "Charts": #22ab94 / #f7525f),
// read from the page when a chart is drawn; v2-charts.js holds no colours of its own for them.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {candleColors} from './v2-charts.js';

const theme = readFileSync(new URL('./theme.css', import.meta.url), 'utf8');
const root = theme.match(/--up: (#[0-9a-f]{6}); --down: (#[0-9a-f]{6});/);

test('candle colours are the spec colours, which are theme.css --up and --down', () => {
  assert.deepEqual([root[1], root[2]], ['#22ab94', '#f7525f']);
  assert.deepEqual(candleColors(), {up: '#22ab94', down: '#f7525f'});
  assert.doesNotMatch(readFileSync(new URL('./v2-charts.js', import.meta.url), 'utf8'), /#f0f3f6|#151e2b|#c8d1dc|#22c55e|#f23645/);
});

test('the page theme wins: a light theme draws its own --up and --down', () => {
  globalThis.document = {documentElement: {}};
  globalThis.getComputedStyle = () => ({getPropertyValue: name => ({'--up': ' #089981 ', '--down': ' #e0303f '})[name] || ''});
  try { assert.deepEqual(candleColors(), {up: '#089981', down: '#e0303f'}); }
  finally { delete globalThis.document; delete globalThis.getComputedStyle; }
});
