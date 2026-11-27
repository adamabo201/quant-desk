import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

// Trades on every width (#2142 b2): fluid columns, a two-line phone row, 44 px taps. The browser proof is
// qa/staging/render-trades.spec.js; these guards fail at source level without the fix.
const css = readFileSync(new URL('./v2.css', import.meta.url), 'utf8');
const journalCss = readFileSync(new URL('./journal.css', import.meta.url), 'utf8');
const js = readFileSync(new URL('./v2-execution.js', import.meta.url), 'utf8');
const ordersRules = css.split('\n').filter(l => /#orders|#probe-table/.test(l));
const page = js.slice(js.indexOf('export function executionPage'), js.indexOf('function costsSegment'));
const probes = js.slice(js.indexOf('export function probesPanel'));

test('v2.css braces balance (a stray } swallowed the next rule)', () => {
  const bare = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/"[^"\n]*"/g, '');
  assert.equal(bare.split('{').length, bare.split('}').length);
});
test('the Trades tables set no column width in pixels', () => {
  for (const l of ordersRules) assert.doesNotMatch(l, /data-w|width:\s*\d+px\s*!important/, l);
  assert.doesNotMatch(page, /\bw: '/);
  assert.doesNotMatch(probes, /\bw: '/);
});
test('every blotter and probe column names its cell (c-*) for the phone row', () => {
  for (const c of ['when', 'status', 'side', 'sym', 'size', 'price', 'slip', 'pnl', 'strategy']) assert.match(page, new RegExp(`cls: 'c-${c}'`));
  for (const c of ['probe', 'actual', 'assumed', 'last']) assert.match(probes, new RegExp(`cls: 'c-${c}'`));
});
test('a phone row is two lines: symbol, side, size, price, then time, strategy, vs mid, P&L, status', () => {
  const phone = css.slice(css.indexOf('/* Trades on a phone'));
  assert.match(phone, /#orders \.tbl tr\.row \{ display: flex; flex-wrap: wrap/);
  assert.match(phone, /tr\.row::after \{ content: ""; flex: 0 0 100%/);
  for (const c of ['c-size', 'c-price', 'c-when', 'c-strategy', 'c-slip', 'c-pnl', 'c-status']) assert.match(phone, new RegExp(`td\\.${c} \\{ order:`));
  assert.match(phone, /display: none/);
});
test('tablets keep time, size, price and P&L; wide screens keep the strategy', () => {
  assert.match(css, /min-width: 768px\) and \(max-width: 1199px\) \{ #orders \.tbl :is\(th, td\):is\(\.c-when, \.c-size, \.c-price, \.c-pnl\)/);
  assert.match(css, /min-width: 1200px\) and \(max-width: 1599px\) \{ #orders \.tbl :is\(th, td\)\.c-strategy/);
});
test('Trades controls are 44 px on a phone, under the width query and the coarse pointer', () => {
  const touch = css.slice(css.indexOf('/* 44 px taps on a phone: the status filter'));
  assert.match(touch, /^[^\n]*\n@media \(max-width: 767px\), \(hover: none\) and \(pointer: coarse\)/);
  for (const sel of ['.trd-filter > button', '.dk-more > summary', '.execution-evidence > summary']) assert.ok(touch.includes(sel), sel);
  assert.match(touch, /min-height: var\(--tap\)/);
  assert.match(journalCss, /@media \(max-width: 767px\), \(hover: none\) and \(pointer: coarse\)[\s\S]*\.jr-nav a[\s\S]*var\(--tap\)/);
});
