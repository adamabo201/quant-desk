// The strategy sheet (#3686): the opened Research row of a strategy with a fill record. Answer line, four figures, two charts,
// what it costs and holds. Every figure is a served field; a null is a dash with its reason; no threshold is copied.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as D from './desk-model.js';
import * as C from './v2-charts.js';

const at = '2026-11-25T16:00:00Z';
M.setNow(() => Date.parse(at));
const d1 = '2026-11-20T20:05:00Z', d2 = '2026-11-21T20:05:00Z', d3 = '2026-11-24T20:05:00Z';
const range = (over = {}) => ({days: 4, windows: 300, percentile: 41, p5: -0.012, p50: 0.004, verdict: 'in_range', ...over});
const strategy = (over = {}, ff = {}) => ({
  id: 'etf-sma-trend', name: 'ETF trend', family: 'trend', edge: 'ETFs', hypothesis: 'h', venues: [{id: 'alpaca', role: 'execute'}], structure: 'single',
  state: 'PASS', allocation: 0.5, cap: null, paused: null, sleeve_state: 'trading',
  risk: {drawdown: -0.031, kill: -0.2, used: 0.155, kill_basis: 'rule', as_of: d3}, next: {text: 'rebalance'},
  forward: {n: 3, pnl: 0.021, since: d1, unit: 'return', basis: 'model', series: [[d1, 0], [d2, 0.01], [d3, 0.021]]},
  forward_fill: {basis: 'fill', n: 3, available_n: 3, pnl: 0.012, pnl_at: d3, since: d1, unit: 'return', status: 'reconciled', reason: null, series: [[d1, 0], [d2, 0.006], [d3, 0.012]],
    fill_nav: [[d1, 1], [d2, 1.006], [d3, 1.012]], model_nav: [[d1, 1], [d2, 1.01], [d3, 1.021]], estimated: [], meta: {as_of: d3, source: 'valuations.jsonl', basis: 'broker-confirmed', status: 'ok'}, ...ff},
  divergence: {latest: 0.009, series: [[d1, 0], [d2, 0.004], [d3, 0.009]]},
  backtest: {holdout_sharpe: 0.9, t: 2, dsr: 0.9, expected: null, range: range()},
  vs_benchmark: {benchmark: 'SPY', fill_return: 0.012, benchmark_return: 0.02, sessions: 3, start: '2026-11-20', end: '2026-11-24', reason: null},
  vs_tbills: {fill_return: 0.012, cash_return: 0.001, excess: 0.011, days: 4, as_of: d3, reason: null},
  cost: {cost_bp: 3.1, assumed_bp: 5, fills: 40, verdict: 'within', basis: 'fee plus impact'},
  gate: [], experiment: 'etf-sma-trend', ...over});
const desk = alphas => ({at, alphas, accounts: {}, sleeve_dollars: {as_of: d3, sleeves: {'etf-sma-trend': {allocation: 10000, realized: 20, unrealized: 100, fees: 1, nav_usd: 10119, identity_gap: 0, fills: 4, status: 'ok'}}}});
const open = (a, d = desk([a])) => V.sleevesPanel(d, {open: M.sleeveKey(a.id), venue: 'all', state: 'all'});
const text = html => html.replace(/<[^>]+>/g, ' ').replace(/&#39;/g, "'").replace(/\s+/g, ' ');

test('the opened row leads with one sentence, then four figures, then the two charts and what it costs', () => {
  const html = open(strategy());
  const order = ['data-sheet-answer', 'class="stat-strip strat-sheet-stats"', 'data-sheet-block="backtest"', 'data-sheet-block="limit"', 'data-sheet-block="costs"'].map(s => html.indexOf(s));
  assert.ok(order.every(i => i >= 0) && order.every((i, n) => !n || i > order[n - 1]), order.join());
  assert.match(text(html), /Actual value \+1\.20% after 3 sessions, inside its backtest range; 16% of its loss limit used\./);
  for (const key of ['fill', 'range', 'limit', 'beside']) assert.match(html, new RegExp(`data-stat="${key}"`));
  assert.match(html, /data-chart="alpha-range" data-id="etf-sma-trend"/);
  assert.match(html, /data-chart="alpha" data-id="etf-sma-trend"/);
  assert.match(text(html), /The limit reads planned value, not actual value\./);
  assert.match(html, /<details class="pg-fold" data-session-disclosure="sheet-more:etf-sma-trend">/, 'the rest is under More');
  assert.equal((html.match(/<dt>Allocation<\/dt>/g) || []).length, 1, 'one home for the allocation');
});

test('the range word is the served verdict; a missing range says why', () => {
  const said = v => text(open(strategy({backtest: {range: range({verdict: v})}})));
  assert.match(said('watch'), /on the watch line of its backtest range/);
  assert.match(said('below'), /below its backtest range/);
  const early = text(open(strategy({backtest: {range: range({verdict: 'too_early', percentile: null, p5: null, p50: null, days: 3, windows: 0})}})));
  assert.match(early, /too early to compare with its backtest/);
  assert.match(early, /too early to compare: the record is 3 days/);
  const none = strategy({backtest: {range: null}});
  assert.match(text(open(none)), /no backtest comparison \(no backtest curve is served to compare with\)/);
  const unreconciled = strategy({backtest: {range: null}}, {status: 'unavailable', reason: 'order c1 still new', pnl: null});
  const html = open(unreconciled);
  assert.match(text(html), /Actual value not read \(order c1 still new\)/);
  assert.match(html, /data-stat="fill"[^>]*data-tip="Actual value[^"]*order c1 still new/);
  assert.match(html, /<span class="stat-na">—<\/span>/);
});

test('unknown figures are dashes with a reason, never zeros', () => {
  const a = strategy({risk: {kill_basis: 'rule'}, vs_benchmark: null, vs_tbills: null, cost: null, backtest: {range: null}});
  const html = open(a, {...desk([a]), sleeve_dollars: null});
  assert.match(html, /data-stat="limit"[^>]*data-tip="Loss limit used[^"]*no loss-limit reading is served/);
  assert.match(html, /data-stat="beside"[^>]*data-tip="[^"]*no benchmark is served for this strategy/);
  assert.match(text(html), /no cost record is served/);
  assert.match(text(html), /no dollar line is served for this strategy/);
  assert.match(text(html), /loss limit use not served/);
});

test('a strategy with fewer than two reconciled days shows no chart, only the served reason', () => {
  const a = strategy({}, {series: [[d1, 0]], fill_nav: [[d1, 1]], model_nav: [[d1, 1]], available_n: 1, status: 'inception', reason: 'first valuation only'});
  a.forward.series = [[d1, 0]];
  const html = open(a);
  assert.doesNotMatch(html, /data-chart="alpha-range"|data-chart="alpha"/);
  assert.equal((html.match(/data-sheet-dash/g) || []).length, 2);
  assert.match(text(html), /first valuation only/);
});

test('paused and stopped strategies lead with that; the dollar line and the loss limit rule have one home each', () => {
  const paused = open(strategy({paused: {by: 'user', decided: '2026-11-22', reason: 'venue move'}}));
  assert.match(text(paused), /Paused by the owner 2026-11-22: venue move\. Actual value/);
  const stopped = open(strategy({state: 'FAILING', sleeve_state: 'killed', next: {text: 'killed 2026-11-23: stopped until revived by hand'}}));
  assert.match(text(stopped), /Stopped 2026-11-23: stopped until revived by hand\. Actual value/);
  const html = open(strategy());
  assert.equal((html.match(/data-sleeve-dollars=/g) || []).length, 1);
  assert.equal((html.match(/<dt>Rule<\/dt>/g) || []).length, 1);
});

test('the words are plain and nothing is copied: no INCUBATE, kill, sleeve or NAV in view, no threshold in the code', () => {
  const trial = open(strategy({state: 'INCUBATE'}));
  // The dollar line's identity ("= NAV $...") is the wording ui-spec fixes for it; everything else is plain words.
  const visible = text(trial.replace(/ (?:data-tip|title|aria-label)="[^"]*"/g, '').replace(/<p data-sleeve-dollars[\s\S]*?<\/p>/, ''));
  assert.doesNotMatch(visible, /INCUBATE|\bkill|\bsleeve\b|\bNAV\b/i, visible.match(/.{40}(?:INCUBATE|\bkill|\bsleeve\b|\bNAV\b).{40}/i)?.[0]);
  for (const f of ['v2-research.js', 'v2-charts.js']) {
    const src = readFileSync(new URL(`./${f}`, import.meta.url), 'utf8');
    const sheet = f === 'v2-research.js' ? src.slice(src.indexOf('function strategySheet'), src.indexOf('function alphaDetail')) : src.slice(src.indexOf('export function rangeChart'), src.indexOf('// Forward cumulative P&L'));
    assert.doesNotMatch(sheet, /\b126\b|0\.05\b|0\.2\b|-0\.25|\b(?:5|20)\s*[<>]/, f);
  }
  const model = readFileSync(new URL('./desk-model.js', import.meta.url), 'utf8');
  const reading = model.slice(model.indexOf('export function sheetReading'), model.indexOf('// Sleeves without per-asset leanings'));
  assert.doesNotMatch(reading, /\b126\b|0\.05\b|0\.2\b|-0\.25/);
});

test('scanners and AI rows keep the old detail, not the sheet', () => {
  const scanner = strategy({id: 'crypto_fair', state: 'DEMO', forward_fill: null, divergence: null, forward: {n: 5, pnl: 1, unit: 'USD per contract', series: [[d1, 0], [d2, 1], [d3, 1]]}});
  const html = open(scanner);
  assert.doesNotMatch(html, /data-sheet=/);
  assert.match(html, /class="chart ch-alpha"/);
  assert.doesNotMatch(open(strategy({id: 'ai-ratings', family: 'ai', state: 'AI'})), /data-sheet=/);
});

test('rangeChart draws the actual value and the served 5th percentile and median at its last day', () => {
  const old = globalThis.LightweightCharts, raf = globalThis.requestAnimationFrame, charts = [];
  globalThis.requestAnimationFrame = f => f();
  globalThis.LightweightCharts = {LineSeries: 'line', createChart: (el, opts) => {
    const c = {opts, series: [], remove() {}, timeScale: () => ({fitContent() {}}), panes: () => []};
    c.addSeries = (type, options) => { const s = {type, options, priceLines: [], setData(d) { this.data = d; }, applyOptions() {}, createPriceLine(o) { this.priceLines.push(o); }}; c.series.push(s); return s; };
    charts.push(c); return c;
  }};
  try {
    C.rangeChart({}, strategy({}, {series: [[d1, 0], [d2, null], [d3, 0.012]]}));
    const [line, low, mid] = charts[0].series;
    assert.deepEqual(line.data.map(p => p.value ?? null), [0, null, 0.012], 'a gap stays a gap');
    assert.equal(low.data[0].value, -0.012);
    assert.equal(mid.data[0].value, 0.004);
    assert.equal(low.data[0].time, line.data.at(-1).time, 'the dots sit at the last day');
    C.destroyCharts();
    C.rangeChart({}, strategy({backtest: {range: null}}));
    assert.equal(charts[1].series.length, 1, 'no served range, no dots');
  } finally { C.destroyCharts(); globalThis.LightweightCharts = old; globalThis.requestAnimationFrame = raf; }
});
