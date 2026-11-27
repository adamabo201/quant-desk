// The 2026-11-24 trader-lens audit, batch 1 (#3612): unknown is a dash with a reason, a pause says where it holds and where the
// sleeve trades, the April-test figure leads Research, and the top bar never scrolls sideways.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import {realizedText, costsAnswer, executionCockpitPanel} from './v2-execution.js';
import {pausedNote, researchModel, researchStats, sleevesPanel} from './v2-research.js';
import {sourceReason, journalPage} from './journal.js';
import {marketSectorRow} from './v2-markets.js';

const NOW = '2026-11-24T09:20:00Z', now = Date.parse(NOW);
M.setNow(() => now);
const src = f => readFileSync(new URL(f, import.meta.url), 'utf8');

const PAUSE = {decided: '2026-10-24', by: 'user', reason: 'paused on Alpaca'};
const sleeve = (id, extra = {}) => ({id, name: id, state: 'INCUBATE', risk: {kill: -0.25, drawdown: -0.02, used: 0.08, kill_basis: 'rule', as_of: NOW},
  forward: {unit: 'return', pnl: -0.02, n: 20, since: '2026-10-01T00:00:00Z'}, ...extra});
const split = (cryptoVenue, extra = {}) => ({at: NOW, alphas: [sleeve('crypto-trend', extra), sleeve('etf-sma-trend')],
  plan: {value: {limits: {sleeve_pauses: {'crypto-trend': {...PAUSE, venue: 'alpaca'}}}}}, settings: {env: {CRYPTO_VENUE: {value: cryptoVenue}}}});

test('B: a sleeve paused on Alpaca and trading on Bybit says both, per venue, and is counted live', () => {
  const d = split('bybit', {paused: PAUSE});
  assert.equal(M.pauseWhere(d.alphas[0], d), 'Paused on Alpaca · trading on Bybit demo');
  assert.equal(M.isPaused(d.alphas[0], d), false, 'it trades, so no page counts it as paused');
  assert.equal(pausedNote(d.alphas[0], d), '');
  const html = sleevesPanel(d), row = html.match(/<tr class="row" data-sleeve="crypto-trend"[\s\S]*?<\/tr>/)[0];
  assert.match(row, /Paused on Alpaca · trading on Bybit demo/);
  assert.doesNotMatch(row, />PAUSED<|resumed on/);
  assert.equal(researchModel(d, null, null, now).live.length, 2);
});
test('B: where the sleeve still trades on the paused venue, the pause stands and names the venue', () => {
  const d = split('alpaca', {paused: PAUSE});
  assert.equal(M.isPaused(d.alphas[0], d), true);
  assert.match(pausedNote(d.alphas[0], d), /^Paused on Alpaca by the owner 2026-10-24/);
  assert.equal(M.pauseVenues(sleeve('etf-sma-trend'), d), null, 'no name is hard-coded: a sleeve with no venue rule is unaffected');
});

test('A: the strip leads with the April-test sleeve on its fill record, then the account; no mean, no trials', () => {
  const ff = {status: 'reconciled', pnl: 0.031, available_n: 40, n: 41};
  const d = {at: NOW, alphas: [sleeve('credit-spread-equity-filter', {state: 'PASS'}), sleeve('etf-sma-trend', {forward_fill: ff})],
    accounts: {alpaca_strategy: {status: 'current', equity: 99000, dayChangeUSD: -120, asOf: NOW}}};
  const html = researchStats(d, {leaderboard: {total_trials: 1063}}, null, now);
  assert.deepEqual([...html.matchAll(/data-stat="(\w+)"/g)].map(m => m[1]), ['live', 'forward', 'account', 'drawdown', 'decisions']);
  assert.match(html, /<dt>April test return<\/dt><dd class="stat-v up">[^]*?\+3\.10%/);
  assert.match(html, /40 of 126 sessions/);
  assert.match(html, /<dt>Account equity<\/dt>[\s\S]*?\$99,000/);
  assert.doesNotMatch(html, /mean of|Trials|1063|luck-adjusted/);
  const none = researchStats({...d, accounts: {alpaca_strategy: {error: 'down'}}}, null, null, now);
  assert.match(none, /data-stat="account"[\s\S]*?stat-na/, 'an unread account is a dash');
});

test('E: no round trip closed is a dash with its reason, never "$0.00 ... n=0"', () => {
  const html = realizedText({realized_pnl: 0, closed_total: 0, since: '2026-09-25T00:00:00Z'});
  assert.match(html, /no round trip has closed since/);
  assert.doesNotMatch(html, /\$0\.00|n=0/);
  assert.match(realizedText({realized_pnl: 12.5, closed_total: 3, since: '2026-09-25T00:00:00Z'}), /n=3 round trips/);
});
test('E: no measured fill is not "0% of volume filled better than mid"', () => {
  const html = executionCockpitPanel({}, {count: 0, measured: 0, slippage_bp: {}, price_improvement: {count: 0, volume_pct: 0, avg_improvement_bp: null}});
  assert.doesNotMatch(html, /0% of volume/);
  assert.match(html, /no fill measured against a mid yet/);
});
test('E: the headline never prints "0 fills: median —", and a venue name keeps its capital', () => {
  const d = {at: NOW, venues: [{id: 'alpaca', name: 'Alpaca', quality: {n: 0, fills: 0, since: null}}], plan: {}};
  const clauses = M.executionAnswer(d);
  assert.ok(!clauses.some(c => /0 fills|median —/.test(c.text)), JSON.stringify(clauses.map(c => c.text)));
  assert.match(M.tradesSentence([{text: 'Next 16:30 IL: 2 planned'}, {text: 'Alpaca preview unavailable'}]), /; Alpaca preview unavailable\.$/);
  assert.match(M.tradesSentence([{text: 'Last session: 2 of 2 filled'}, {text: 'Fills since 3 Nov: median +1.0 bp'}]), /; fills since/);
});
test('E: the Journal says a missing record file in plain words and keeps the served text in the hover', () => {
  const r = sourceReason({name: 'Close reasons', reason: 'fill_splits.jsonl not found, so positions are unattributed'});
  assert.deepEqual([r.text, r.raw.startsWith('fill_splits.jsonl')], ['no record yet', true]);
  assert.deepEqual(sourceReason({name: 'x', reason: 'Alpaca timed out'}), {text: 'Alpaca timed out', raw: ''});
  assert.deepEqual(sourceReason({name: 'x', status: 'stale'}), {text: 'stale', raw: ''});
});
test('E: the Desk says the account was not read when its equity curve fails for that reason', () => {
  const v2 = src('./v2.js');
  assert.match(v2, /The account was not read, so there is no equity curve to draw/);
  assert.match(v2, /M\.alpacaMissing\(data\.desk\) \|\| M\.accountReadFailed\(data\.desk\?\.accounts\?\.alpaca_strategy\)/);
});

test('F: the Costs segment opens with its own answer: median, count and what was assumed', () => {
  const d = {at: NOW, probes: {value: {equity: {probes: 3, avg_actual_cost_bps: 2.1, model_cost_bps: 6}}}};
  const html = costsAnswer(d, {as_of: NOW, measured: 12, count: 14, slippage_bp: {p50: 0.8}});
  assert.match(html, /Fills cost a median \+0\.8 bp against the mid over 12 measured fills; test orders paid 2\.1 bp a round trip against 6\.0 bp assumed\./);
  assert.match(costsAnswer({at: NOW}, {as_of: NOW, measured: 0, count: 0}), /No fill has a recorded mid yet, so what fills cost is unknown; no test order has a measured cost yet\./);
  const cockpit = executionCockpitPanel(d, {count: 14, measured: 12, slippage_bp: {p50: 0.8, p10: -1, p90: 3}});
  assert.match(cockpit, /2\.1 <small>bp vs 6\.0 bp assumed/);
  assert.doesNotMatch(cockpit.match(/cockpit-stats-strip[\s\S]*?cockpit-grid/)[0], /P10|P90|P99/);
  assert.equal((cockpit.match(/Execution quality/g) || []).length, 1, 'one title');
});
test('F: the shell links the desk icon, so no page asks for /favicon.ico', () => {
  for (const f of ['./index.html', './login.html', './legal.html']) assert.match(src(f), /<link rel="icon" href="\/intro-icon\.svg" type="image\/svg\+xml">/, f);
});

test('C: the tablet bar tightens its tabs so "No heartbeat" fits at 768 to 1023 px', () => {
  assert.match(src('./theme.css'), /@media \(min-width: 768px\) and \(max-width: 1023px\) \{ \.v2 \.v-head \{ gap: var\(--sp-2\); \} \.workspace \.v-tabs a \{ padding: 0 var\(--sp-2\); \} \}/);
});

test('D: a sector table with no usable return is one muted line, never rows of dashes', () => {
  const html = marketSectorRow({sectors: []});
  assert.match(html, /id="market-sectors"/);
  assert.match(html, /No sector return is supplied yet/);
  assert.doesNotMatch(html, /<table|sector-table/);
});

test('E: a month with no closed position shows a dash for its P&L and day counts, and the raw file error in plain words', () => {
  const month = {at: NOW, month: '2026-11', tz: 'Asia/Jerusalem', note: 'x', days: {}, totals: {pnl: 0, trades: 0, wins: 0, losses: 0, green_days: 0, red_days: 0},
    sources: [{name: 'Close reasons', status: 'unavailable', reason: 'fill_splits.jsonl not found, so no close reason is known'}]};
  const html = journalPage({months: {'2026-11': month}, days: {}}, '2026-11', now);
  assert.doesNotMatch(html, /\$0\.00|0 \/ 0/);
  assert.match(html, /Close reasons: no record yet/);
  assert.doesNotMatch(html.replace(/data-tip="[^"]*"/g, ''), /fill_splits/);
});
