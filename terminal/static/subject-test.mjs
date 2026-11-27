// #1648 C7 and C9: the "What is this" block, the one open path for a strategy or an asset, and the analyst view.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as S from './subject.js';
import * as A from './analyst-view.js';
import {chartFactsMarkup} from './charts.js';
import {sleevesPanel} from './v2-research.js';
import {aiPanel} from './desk-view.js';

const NOW = Date.parse('2026-11-01T12:00:00Z');
M.setNow(() => NOW);
const alpha = (id, over = {}) => ({id, name: id, edge: 'US sector ETFs', hypothesis: 'Sectors above their 200-day average keep rising.', state: 'PASS', experiment: id, allocation: 0.2, gate: [], ...over});
const exp = (experiment, over = {}) => ({experiment, hypothesis: 'h', strategy: 'sma_trend', universe: ['SPY', 'QQQ'], benchmark: 'SPY', verdict: 'PASS', ...over});
const ctx = {desk: {alphas: [alpha('etf-sma-trend'), alpha('crypto-x', {state: 'AI'})]}, research: {leaderboard: {experiments: [exp('etf-sma-trend')]}}};

test('a strategy says what it is, what it is based on, its experiment file and its gate verdict', () => {
  const w = S.strategyWhatIs(S.findStrategy('etf-sma-trend', ctx), 'etf-sma-trend');
  assert.equal(w.definition, 'Sectors above their 200-day average keep rising.');
  assert.match(w.basedOn, /trades US sector ETFs/); assert.match(w.basedOn, /signal: sma trend/); assert.match(w.basedOn, /universe: SPY, QQQ/);
  assert.equal(w.file, 'lab/experiments/etf-sma-trend.toml');
  assert.equal(w.verdict.word, 'PASS');
  const html = S.whatIsHtml(w);
  assert.match(html, /What is this/); assert.match(html, /Experiment file/); assert.match(html, /blob\/main\/lab\/experiments\/etf-sma-trend\.toml/);
  assert.match(html, /Passed the unseen-data test: trades automatically/);
});

test('the four gate verdicts each carry a plain phrase; unknown states read as explore', () => {
  assert.deepEqual(['PASS', 'INCUBATE', 'FAIL', 'FAILING', 'AI', 'DEMO', ''].map(S.gateWord), ['PASS', 'INCUBATE', 'FAIL', 'FAIL', 'EXPLORE', 'EXPLORE', 'EXPLORE']);
  for (const word of ['PASS', 'INCUBATE', 'FAIL', 'EXPLORE']) assert.ok(S.VERDICTS[word].length > 10);
  const w = S.strategyWhatIs(S.findStrategy('crypto-x', ctx), 'crypto-x');
  assert.equal(w.verdict.label, 'explore'); assert.match(S.whatIsHtml(w), /explore tier, not evidence/);
});

test('an asset names its holders, their files and the best gate verdict among them', () => {
  const w = S.assetWhatIs({symbol: 'SPY', owners: ['etf-sma-trend', 'crypto-x']}, ctx);
  assert.match(w.definition, /\(SPY\): a US-listed fund/); assert.equal(w.verdict.word, 'PASS'); assert.equal(w.file, 'lab/experiments/etf-sma-trend.toml');
  assert.deepEqual(w.holders.map(h => h.id), ['etf-sma-trend', 'crypto-x']);
  const none = S.assetWhatIs({symbol: 'BTC/USD', cls: 'crypto', owners: []}, ctx);
  assert.match(none.definition, /crypto asset/); assert.equal(none.verdict, null); assert.match(S.whatIsHtml(none), /no strategy holds it/);
  assert.match(S.assetWhatIs({symbol: 'KXBTC-1', venue: 'kalshi', name: 'Bitcoin above $85,000'}, ctx).definition, /prediction-market contract/);
});

test('the drawer shows What is this first, then the holders; a strategy drawer has no chart and lists its holdings', () => {
  const what = S.assetWhatIs({symbol: 'SPY', owners: ['etf-sma-trend']}, ctx);
  const html = chartFactsMarkup({kind: 'alpaca', symbol: 'SPY'}, {what, position: null, news: [{headline: 'Fed holds', at: '2026-10-31T12:00:00Z', url: 'https://example.com/a'}]});
  assert.ok(html.indexOf('What is this') < html.indexOf('Not held by the strategy account'));
  assert.match(html, /Held by/); assert.match(html, /data-subject="strategy:etf-sma-trend"/); assert.match(html, /Fed holds/);
  const sw = S.strategyWhatIs(S.findStrategy('etf-sma-trend', ctx), 'etf-sma-trend');
  const sf = chartFactsMarkup({kind: 'strategy', id: 'etf-sma-trend'}, {what: sw, gate: [], holdings: [{key: 'alpaca|SPY', name: 'SPY', size: '12', side: 'long'}]});
  assert.match(sf, /What is this/); assert.match(sf, /data-subject="asset:alpaca\|SPY"/);
  assert.match(S.newsHtml([]), /No recent headline/); assert.equal(S.newsHtml(null), '');
});

test('Desk and Research open a strategy the same way: one data-subject key and one handler', () => {
  const key = S.subjectKey('strategy', 'etf-sma-trend');
  assert.deepEqual(S.parseSubject(key), {kind: 'strategy', id: 'etf-sma-trend'});
  assert.deepEqual(S.parseSubject('asset:alpaca|SPY'), {kind: 'asset', id: 'alpaca|SPY'});
  assert.equal(S.parseSubject('bogus'), null);
  const desk = sleevesPanel({at: '2026-11-02T10:00:00Z', alphas: [{id: 'etf-sma-trend', name: 'ETF trend', state: 'PASS', leanings: [], venues: []}]});
  assert.match(desk, /data-subject="strategy:etf-sma-trend"/);
  const research = readFileSync(new URL('./v2-research.js', import.meta.url), 'utf8');
  assert.match(research, /data-subject="strategy:\$\{esc\(a\.id\)\}"/); assert.match(research, /data-subject="strategy:\$\{esc\(e\.experiment\)\}"/);
  const v2 = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.equal([...v2.matchAll(/function openSubject\(/g)].length, 1);
  assert.match(v2, /t\.closest\('\[data-subject\]'\)/);
});

// ---- C9
const desk = (over = {}) => ({alphas: [alpha('ai-ideas', {name: 'AI ideas', family: 'ai', forward: {n: 4, pnl: 0.0125, unit: 'return', noun: 'closed ideas'}})], forecasts: [{outcome: {brier_ai: 0.2}}, {outcome: {brier_ai: 0.1}}], ...over});

test('the last run does not take credit for older ideas, and old ideas say so', () => {
  const now = Date.parse('2026-11-03T14:35:00Z');
  const ai = {model: 'gemini', ranAt: '2026-11-03T14:31:00Z', ideas: {at: '2026-10-29T14:49:00Z', model: 'claude-sonnet', approved: [{name: 'MA', side: 'long', thesis: 't'}], passed: []}, open: []};
  const v = A.analystView(ai, desk({analyst: {runs: {runs: [{at: '2026-11-03T14:31:00Z', status: 'acted', model: 'vertex:google/gemini-3.5-flash'}], next_run_at: null, error: null}}}), now);
  assert.match(A.analystLead(v), /by Gemini 3\.5 Flash\. 1 idea from 29 Oct 16:49 IL by Claude Sonnet: 1 sized, waiting\./);
  assert.equal(v.rows[0].did.why, 'approved, no fill recorded');
  assert.match(A.analystViewHtml(v), /These ideas are .* old\. The scheduled brief writes no ideas/);
  const fresh = A.analystView(ai, desk({analyst: {runs: {runs: [], next_run_at: null, error: null}}}), Date.parse('2026-10-29T16:00:00Z'));
  assert.equal(fresh.ideasOld, false); assert.equal(fresh.rows[0].did.why, 'approved, waiting for a fill');
  assert.doesNotMatch(A.analystViewHtml(fresh), /These ideas are/);
});

test('shadow ideas are labelled never traded, with their score after costs and against SPY', () => {
  assert.equal(A.shadowHtml(null), '');
  assert.match(A.shadowHtml({n: 0}), /never traded\. The first ones post/);
  const html = A.shadowHtml({n: 2, open: 1, scored: 1, wins: 1, mean_return_pct: 3.2, mean_excess_pct: 1.1, vetoed_scored: 0,
    rows: [{symbol: 'AAPL', side: 'long', verdict: 'approve', thesis: '<t>', status: 'scored', return_pct: 3.2, exit: 'target', decided_at: '2026-11-12T14:45:00+00:00'}, {symbol: 'PLTR', side: 'short', verdict: 'veto', thesis: 'x', status: 'open'}]});
  assert.match(html, /never traded; not evidence\. 1 open\. 1 of 1 scored made money, mean \+3\.2% after costs, \+1\.1% against SPY/);
  assert.match(html, /&lt;t&gt;/); assert.match(html, /vetoed/); assert.match(html, />open</);
  assert.match(html, /written 12 Nov 16:45 IL/);   // #2483: a thesis is dated, not read as of the last run
  assert.match(html, /written time unknown/);
  assert.match(A.shadowHtml({error: 'OSError'}), /unavailable \(OSError\)/);
});

test('a run that failed before the call credits no model', () => {
  const ai = {model: 'claude-sonnet-5-5', ideas: {approved: [], passed: []}, ranAt: '2026-11-02T07:30:00Z'};
  const v = A.analystView(ai, desk({analyst: {runs: {runs: [{at: '2026-11-02T07:30:00Z', status: 'load_error', model: null}], next_run_at: null, error: null}}}));
  assert.equal(v.model, null);
  const html = A.analystViewHtml(v);
  assert.match(html, /Last run failed/); assert.doesNotMatch(html, /Answered by/);
  assert.match(A.analystViewHtml({...v, last: {...v.last, status: 'rejected', detail: 'answer refused: <no JSON>'}}), /Last run failed: answer refused: &lt;no JSON&gt;/); assert.match(html, /load_error/);
});

test('the analyst view says plainly that the analyst has not run and when it runs next', () => {
  const v = A.analystView(null, desk({analyst: {runs: {runs: [], next_run_at: '2026-11-02T07:30:00+00:00', error: null}}}));
  assert.equal(v.ran, false);
  const html = A.analystViewHtml(v);
  assert.match(html, /has not run yet/); assert.match(html, /Next scheduled run: Mon, 02 Nov, 07:30 UTC|Next scheduled run: .*07:30 UTC/);
  assert.doesNotMatch(html, /<table/);
  assert.match(aiPanel(null, null, html), /has not run yet/);
});

test('the analyst view puts what it said beside what the bot did, with the model and its record', () => {
  const ai = {model: 'gemini-2.5-pro', at: '2026-11-02T07:31:00Z', open: [{symbol: 'NVDA', side: 'long'}], passes: {n: 2, lost: 1, mean: -0.4}, calls: null,
    ideas: {approved: [{name: 'NVDA', side: 'long', thesis: 'Earnings beat', conviction: 0.7}, {name: 'AMD', side: 'long', thesis: 'Sympathy', conviction: 'medium'}],
      passed: [{name: 'TSLA', side: 'short', thesis: 'Weak', reason: 'above the per-idea risk cap', conviction: 0.4}]}};
  const v = A.analystView(ai, desk({analyst: {runs: {runs: [{at: '2026-11-02T07:30:00Z', status: 'ok', model: 'gemini-2.5-pro', tokens_in: 900, tokens_out: 300}], next_run_at: '2026-11-02T14:30:00+00:00'}}}));
  assert.deepEqual(v.rows.map(r => [r.name, r.did.word]), [['NVDA', 'Filled'], ['AMD', 'Sized'], ['TSLA', 'Quarter size']]);
  assert.equal(v.backend, 'Gemini');
  const html = A.analystViewHtml(v);
  assert.match(html, /3 ideas[^:]*: 1 filled, 1 sized, waiting, 1 vetoed, quarter size/); assert.match(html, /gemini-2\.5-pro/); assert.match(html, /above the per-idea risk cap\. Vetoed by the risk check; the bot trades it at 25% of the normal size/);
  assert.match(html, />70%</); assert.match(html, />medium</);
  assert.doesNotMatch(html, /4 ideas, \+12\.50/, 'its P&L is under the strategy, not in this view');
  assert.match(html, /data-analyst-strategies[^>]*>Its trades and P&amp;L are under the strategy: <a href="#research\/sleeve%3Aai-ideas">/);
  assert.match(html, /0\.150 over 2 settled forecasts/); assert.match(html, /1 would have won, 1 would have lost/);
});
