// The equity chart's ranges and broker selector (#2982, docs/product/ui-spec.md "Equity ranges"): the address keeps the
// choice, the total has no day range, the caption names the account and its first recorded day, an account with no
// history says so, and the journal links to the one chart.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as J from './journal.js';
import {equityChart} from './v2-charts.js';

M.setNow(() => Date.parse('2026-11-17T10:00:00Z'));
const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const DESK = {accounts: {alpaca_strategy: {status: 'current', equity: 98000, asOf: '2026-11-17T09:59:00Z'}, kalshi_demo: {balance: {equity_usd: 800}, at: '2026-11-17T09:59:00Z'},
  okx_demo: {equity: 5000, at: '2026-11-17T09:59:00Z', env: 'demo', keys: true, positions: []}}};
const day = (n) => Date.UTC(2026, 9, 14 + n) / 1000;

test('the address keeps the account and range, and an unknown value falls back', () => {
  assert.deepEqual(M.eqFromSearch('?eq=okx.1M'), {account: 'okx', range: '1M'});
  assert.deepEqual(M.eqFromSearch('?eq=total.all'), {account: 'total', range: 'ALL'});
  assert.deepEqual(M.eqFromSearch('?eq=total.1D'), {account: 'total', range: 'ALL'});  // the total is daily
  assert.deepEqual(M.eqFromSearch('?eq=bybit.5Y'), {account: 'bybit', range: '1M'});  // an unknown range falls back to the default month
  assert.deepEqual(M.eqFromSearch('?eq=okx'), {account: 'okx', range: '1M'});
  assert.deepEqual(M.eqFromSearch('?eq=alpaca.1D'), {account: 'alpaca', range: '1D'});  // the day stays one tap away
  assert.equal(M.eqFromSearch('?eq=paper_book.ALL'), null);  // a simulation is never an account here
  assert.equal(M.eqFromSearch(''), null);
  assert.equal(M.eqSearch('', 'okx', '1M'), '?eq=okx.1M');
  assert.equal(M.eqSearch('?eq=okx.1M&x=1', 'alpaca', '1M'), '?x=1');  // the default leaves no mark
  assert.equal(M.eqSearch('', 'alpaca', '1D'), '?eq=alpaca.1D');  // the day is the choice that is written down
  assert.equal(M.equityUrl('alpaca', 'ALL'), '/api/equity?period=ALL');
  assert.equal(M.equityUrl('total', 'ALL'), '/api/equity?period=ALL&venue=total');
  assert.equal(M.eqKey('okx', '1D'), 'okx');  // the day curve stays where the stat strip reads it
  assert.equal(M.eqKey('okx', '1M'), 'okx:1M');
});

test('the panel has the five ranges, the account chips and Total; Total drops the day range', () => {
  const html = V.equityPanel(DESK, null, {account: 'alpaca', range: '1D', quiet: true});
  const ranges = html.match(/data-eqrange="([^"]+)"/g).map(x => x.slice(14, -1));
  assert.deepEqual(ranges, ['1D', '1W', '1M', '3M', 'ALL']);
  assert.match(html, /data-account="total"/);
  assert.match(html, /data-range="1D"/);
  const total = V.equityPanel(DESK, null, {account: 'total', range: '1D', quiet: true});
  assert.deepEqual(total.match(/data-eqrange="([^"]+)"/g).map(x => x.slice(14, -1)), ['1W', '1M', '3M', 'ALL']);
  assert.match(total, /data-range="ALL"/);
  assert.doesNotMatch(html, /paper_book|Kalshi paper/);
});

test('a long range names the account, its first recorded day, the change without marked flows and what is marked', () => {
  const e = {venue: 'bybit', points: [[day(0), 50000], [day(1), 50100], [day(2), 100000]], first_at: '2026-10-14T00:00:00+00:00', change: 100,
    markers: [{at: day(2), kind: 'step', amount: 49900}], at: '2026-11-17T09:58:00+00:00', basis: 'the last recorded read of each UTC day'};
  const html = V.equityPanel(DESK, null, {account: 'bybit', range: 'ALL', equity: e, quiet: true});
  assert.match(html, /Bybit demo · first recorded day 14 Oct · change \+\$100\.00 without 1 marked flow/);
  assert.match(html, /Marked, not performance: 15 Oct|Marked, not performance: 16 Oct/);
  assert.match(html, /step of 20% or more in a day/);
  assert.match(html, /As of \d\d:\d\d IL: the last recorded read of each UTC day\./);
  assert.equal(M.equityCaption(e, 'bybit', '1D'), null);  // the day keeps its own header figures
});

test('an account with no stored history says so and why, never draws a line', () => {
  const none = {venue: 'okx', points: [], first_at: null, markers: [], change: null, at: '2026-11-17T09:58:00+00:00'};
  const cap = M.equityCaption(none, 'okx', 'ALL');
  assert.match(cap.empty, /No recorded history for OKX demo/);
  assert.match(cap.empty, /first day it has read/);
  assert.deepEqual(cap.lines, []);
});

test('the total says which accounts it adds, which it leaves out and why, and that it is play money', () => {
  const e = {venue: 'total', points: [[day(1), 100], [day(2), 101]], first_at: '2026-10-15T00:00:00+00:00', change: 1, markers: [], at: '2026-11-17T09:58:00+00:00',
    accounts: [{venue: 'alpaca', name: 'Alpaca paper', first_at: '2026-10-14T00:00:00+00:00'}, {venue: 'okx', name: 'OKX demo', first_at: '2026-10-15T00:00:00+00:00'}],
    excluded: [{venue: 'bybit', reason: 'no recorded equity yet'}], basis: 'the sum of each account\'s daily bar'};
  const cap = M.equityCaption(e, 'total', 'ALL');
  assert.match(cap.lines[0], /^Total, paper and demo money · first recorded day 15 Oct/);
  assert.match(cap.lines[1], /Adds Alpaca paper \(from 14 Oct\), OKX demo \(from 15 Oct\), on the days all have a bar\. Not added: Bybit \(no recorded equity yet\)\./);
  const failed = M.equityCaption({venue: 'total', points: [], unavailable: 'Alpaca paper: read failed, no total', excluded: [], first_at: null}, 'total', 'ALL');
  assert.equal(failed.empty, 'No total: Alpaca paper: read failed, no total.');
});

test('a range with no bar yet names the first recorded day instead of a blank chart', () => {
  const cap = M.equityCaption({venue: 'kalshi', points: [], first_at: '2026-10-20T00:00:00+00:00'}, 'kalshi', '1W');
  assert.match(cap.empty, /Kalshi demo has no recorded bar in this range; its first recorded day is 20 Oct/);
});

test('the daily chart marks a deposit or step on its day and starts the baseline at the first day', () => {
  const calls = {};
  const series = {setData: d => { calls.data = d; }, createPriceLine: o => { calls.line = o; }};
  globalThis.LightweightCharts = {
    BaselineSeries: 'baseline',
    createSeriesMarkers: (s, m) => { calls.markers = m; },
    createChart: (_el, opts) => { calls.opts = opts; return {addSeries: (_t, o) => { calls.series = o; return series; }, timeScale: () => ({fitContent() {}}), panes: () => []}; },
  };
  globalThis.requestAnimationFrame = () => 0;
  equityChart({}, {range: 'ALL', base_value: 999, points: [[day(0), 100], [day(1), 150]], markers: [{at: day(1), kind: 'cashflow', amount: 50}]});
  assert.equal(calls.opts.timeScale.timeVisible, false);  // a date axis, not a clock
  assert.equal(calls.series.baseValue.price, 100);  // the first day, not the provider's base
  assert.equal(calls.line.title, 'first day');
  assert.equal(calls.markers.length, 1);
  assert.equal(calls.markers[0].time, day(1));
  assert.match(calls.markers[0].text, /^deposit \+\$50$/);
  equityChart({}, {range: '1D', base_value: 999, points: [[day(0), 100], [day(1), 150]]});
  assert.equal(calls.opts.timeScale.timeVisible, true);
  assert.equal(calls.series.baseValue.price, 999);
  delete globalThis.LightweightCharts;
});

test('the journal links to the one chart on the total, all time; the Desk wires the link and the address', () => {
  const html = J.journalPage({months: {}, days: {}}, null);
  assert.match(html, /<a href="#desk\/equity" data-eq="total\.ALL">Account equity since the first recorded day, by broker/);
  const app = read('./v2.js');
  assert.match(app, /closest\('a\[data-eq\]'\)/);
  assert.match(app, /history\.replaceState\(history\.state, '', `\$\{location\.pathname\}\$\{search\}\$\{location\.hash\}`\)/);
  assert.match(app, /'account', 'eqrange'/);
});
