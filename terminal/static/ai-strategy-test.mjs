// #3008: the AI paper sleeves are strategies like any other. Their trades are listed under the strategy with one total that
// is the row's realized figure; the analyst fold keeps the analyst's work and links to them.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as D from './desk-model.js';
import * as A from './analyst-view.js';
import * as DV from './desk-view.js';
import {aiIdeaRows, aiIdeasHtml, aiRatingsHtml, aiStrategyTrades} from './ai-strategy.js';
import {analystWork, deskLens} from './ai-lens.js';

const at = '2026-11-18T18:00:00Z';
M.setNow(() => Date.parse(at));
const closed = [
  {id: 'b', symbol: 'CSCO', side: 'long', shares: 6, entry_price: 70, exit_price: 72, entered_at: '2026-11-10T15:00:00Z', exited_at: '2026-11-17T15:00:00Z',
    exit_reason: 'horizon', gross_pnl: 12, costs: 0.5, pnl: 11.5, return_pct: 2.74, vetoed: true},
  {id: 'a', symbol: 'JNJ', side: 'long', shares: 3, entry_price: 150, exit_price: 145, entered_at: '2026-11-05T15:00:00Z', exited_at: '2026-11-09T15:00:00Z',
    exit_reason: 'stop', gross_pnl: -15, costs: 0.4, pnl: -15.4, return_pct: -3.42}];
const usd = {gross: -3, costs: 0.9, realized: -3.9, open: -4.06, net: -7.96, budget: 4872.34};
const ideas = (over = {}) => ({closed, closed_total: 2, realized_before: 0, realized: -3.9, pending: [{id: 'p', symbol: 'AMD', side: 'long', status: 'pending', shares: 2}],
  open: [{id: 'o', symbol: 'ORCL', side: 'long', status: 'open', shares: 3, entry_price: 116.4533, entered_at: '2026-11-18T15:00:45Z', stop_pct: 3, target_pct: 5.5, horizon_days: 5, vetoed: true}],
  scorecard: {all: {n: 2, hit_rate: 0.5, return: {mean: -0.34}, alpha: {mean: -1.1}, excess_tbill: {mean: -0.4}}}, veto_record: {status: 'ok', analyst_vetoes: 8, ideas: 10, rule_skips: 1, recorded_since: '2026-10-05T00:00:00Z'}, ...over});
const aiAlpha = (over = {}) => ({id: 'ai-ideas', name: 'AI ideas', family: 'ai', state: 'AI', edge: 'Desk analyst stock ideas', hypothesis: 'Unproven.', venues: [{id: 'alpaca', role: 'execute'}],
  structure: 'single', allocation: 0.05, cap: null, risk: {drawdown: -0.0016, kill: -0.15, used: 0.0107, kill_basis: 'rule', as_of: at},
  forward: {n: 2, noun: 'closed ideas', pnl: -0.0016, t: -1.1, since: '2026-11-09T15:00:00Z', unit: 'return', return_basis: 'net P&L over today’s budget', series: [['2026-11-09T15:00:00Z', -0.003], ['2026-11-17T15:00:00Z', -0.0008]],
    usd, n_closed: 2, n_open: 1, open_pl: -4.06, net: -7.96}, backtest: {}, gate: [], next: {at: null, text: '2 ideas open or pending'}, experiment: null, ...over});
const desk = (over = {}) => ({at, alphas: [aiAlpha()], ai_ideas: ideas(), accounts: {}, ...over});

test('the AI ideas list under the strategy totals to the row’s realized figure', () => {
  const d = desk(), v = aiIdeaRows(d);
  assert.equal(v.total, d.alphas[0].forward.usd.realized, 'the list total is the realized figure of the row');
  assert.equal(v.costs, 0.9);
  assert.equal(v.complete, true);
  const html = aiIdeasHtml(d.alphas[0], d);
  assert.match(html, /data-ai-total="-3.9"/);
  assert.match(html, /Closed ideas, after costs<\/td><td class="num">2 ideas<\/td><td class="num"><b class="down">−\$3\.90<\/b>/);
  assert.match(html, /CSCO[\s\S]*held to its horizon · 6 sh · reduced to 25% size after the risk check vetoed it/);
  assert.match(html, /JNJ[\s\S]*stop hit · 3 sh/);
  assert.match(html, /\$70\.00 → \$72\.00/);
  assert.match(html, /\+\$11\.50<\/span><small class="av-thesis">\+2\.74% · before costs \+\$12\.00, costs \$0\.50/);
  assert.match(html, /ORCL[\s\S]*open · 3 sh · reduced to 25% size[\s\S]*stop 3% · target 5\.5% · 5 days/);
  assert.match(html, /AMD[\s\S]*waiting for a fill/);
  assert.match(html, /data-ai-identity>Closed −\$3\.00 − costs \$0\.90 = −\$3\.90 realized; open −\$4\.06; net −\$7\.96 on a \$4,872 budget\. Return −0\.16%/);
  assert.doesNotMatch(html, /skipped|vetoed it:/i);
});

test('the total says when it is of the newest ideas only, and counts a pre-record balance', () => {
  const d = desk({ai_ideas: ideas({closed_total: 30, realized_before: 5})}), v = aiIdeaRows(d);
  assert.equal(v.complete, false);
  assert.equal(v.total, 1.1);  // 5 booked before the record, plus the two closed ideas
  const html = aiIdeasHtml(d.alphas[0], d);
  assert.match(html, /Newest 2 of 30 closed ideas; the total is of those/);
  assert.match(html, /30 ideas/);
  assert.match(html, /\+\$5\.00 booked before the record/);
});

test('an AI ideas sleeve with nothing booked says what happens next, and a missing record is said', () => {
  assert.match(aiIdeasHtml(aiAlpha(), desk({ai_ideas: ideas({closed: [], closed_total: 0, open: [], pending: []})})), /No idea has been booked yet/);
  assert.match(aiIdeasHtml(aiAlpha(), {at}), /The ideas record is not served/);
  assert.equal(aiStrategyTrades({id: 'etf-sma-trend'}, desk()), '', 'no other strategy gets an AI list');
});

test('the AI ratings detail lists its holdings and fill NAV', () => {
  const a = {id: 'ai-ratings', family: 'ai', ai: {kind: 'ratings', budget: 5000, book: {nav: 0.97, peak: 1.02, realized_usd: 12, unrealized_usd: -30, as_of: '2026-11-18T15:00:00Z'},
    holdings: [{symbol: 'NVDA', qty: 10, entry_price: 180, mark: 177, unrealized_usd: -30, rating: 'OW', conviction: 0.8, rated_at: '2026-11-16T00:00:00Z'},
      {symbol: 'AMD', qty: 4, entry_price: null, mark: 100, unrealized_usd: null, rating: null}]}};
  const html = aiStrategyTrades(a, desk());
  assert.match(html, /data-ai-book>Fill NAV 0\.970 \(peak 1\.020\), realized \+\$12\.00, unrealized −\$30\.00 · as of .* IL · budget \$5,000/);
  assert.match(html, /NVDA[\s\S]*OW, conviction 80% · rated 16 Nov[\s\S]*10 sh<small class="av-thesis">\$180\.00 → \$177\.00[\s\S]*−\$30\.00/);
  assert.match(html, /AMD[\s\S]*rating not recorded[\s\S]*entry fill not booked/);
  assert.match(aiRatingsHtml({id: 'ai-ratings', ai: {book: {status: 'no_book', reason: 'no fill of the sleeve yet'}, holdings: []}}), /Fill NAV unavailable: no fill of the sleeve yet[\s\S]*Holds nothing yet/);
});

test('the strategy detail carries the list, and the row reads like a sleeve: return, closed ideas, drawdown against the kill', () => {
  const d = desk(), html = V.sleevesPanel(d, {open: M.sleeveKey('ai-ideas'), venue: 'all', state: 'all'});
  assert.match(html, /data-ai-trades="ai-ideas"/);
  assert.match(html, /data-ai-total="-3.9"/);
  assert.match(html, /<small class="rs-sessions">· 2 closed<\/small>/, 'a closed-idea count is not called sessions');
  assert.match(html, /<b class="st st-ai">AI PAPER<\/b>/, 'labelled as an AI paper sleeve, not RESEARCH');
  assert.match(html, /−0\.2% <small>\/ −15%<\/small>/, 'drawdown is negative-is-down, beside its kill');
  assert.doesNotMatch(V.sleevesPanel(d, {venue: 'all', state: 'all'}), /data-ai-trades/, 'the list is in the detail only');
});

test('the 126-session record is the named candidate, counting only its available fill sessions', () => {
  // A longer record on another sleeve (even a positive one) must not turn it green; the candidate counts only the valuations it could price.
  const alphas = [{id: 'ai-ratings', forward_fill: {status: 'reconciled', pnl: 0.1, n: 200, available_n: 200}},
    {id: 'etf-tsmom-ls', forward_fill: {status: 'reconciled', pnl: 0.05, n: 140, available_n: 140}},
    {id: 'etf-sma-trend', forward_fill: {status: 'reconciled', pnl: -0.02, n: 130, available_n: 40}}];
  const rec = x => D.realMoney({desk: {alphas: x}, system: null}).items.find(i => i.key === 'record');
  assert.deepEqual([rec(alphas).met, rec(alphas).detail], [false, '40/126 fill sessions']);
  const long = alphas.map(a => a.id === 'etf-sma-trend' ? {...a, forward_fill: {...a.forward_fill, pnl: 0.02, n: 130, available_n: 100}} : a);
  assert.deepEqual([rec(long).met, rec(long).detail], [false, '100/126 fill sessions'], 'n counts unavailable valuations; available_n does not');
  const done = alphas.map(a => a.id === 'etf-sma-trend' ? {...a, forward_fill: {...a.forward_fill, pnl: 0.02, available_n: 126}} : a);
  assert.equal(rec(done).met, true);
  assert.equal(D.aprilTest({desk: {alphas: long}, system: null}).sessions, 100, 'the April test reads the same record');
});

test('the analyst fold shows the analyst’s work and links to the strategy, with no trade list and no P&L', () => {
  const d = desk({analyst: {runs: {runs: [
    {at: '2026-11-18T14:45:00Z', status: 'ok', model: 'claude-opus', job: 'desk_ideas'},
    {at: '2026-11-18T14:30:00Z', status: 'rejected', model: null, job: 'desk_brief', detail: 'answer refused: ungrounded number'},
    {at: '2026-11-18T14:30:00Z', status: 'llm', model: 'vertex:google/gemini-3.8-flash', job: 'desk_analyst'}], next_run_at: '2026-11-18T20:30:00Z'}}});
  const ai = {model: 'claude-opus', open: [{symbol: 'ORCL', side: 'long'}], ideas: {at: '2026-11-18T14:45:00Z', approved: [], passed: [{name: 'ORCL', side: 'long', thesis: 'Tape is weak', reason: 'risk-off tape', conviction: 0.4}]}};
  const v = A.analystView(ai, d, Date.parse(at));
  assert.deepEqual(v.jobs.map(j => j.label), ['Analyst', 'Brief', 'Ideas']);
  assert.deepEqual(v.rows.map(r => [r.name, r.did.word]), [['ORCL', 'Filled']]);
  assert.match(v.rows[0].did.why, /trading now at 25% size/);
  const html = A.analystViewHtml(v, {record: '<section id="section:ai-record">scorecard</section>'});
  assert.match(html, /<b>Ideas<\/b> .* · ok · Claude Opus/);
  assert.match(html, /<li class="warn-line"><b>Brief<\/b> .* · rejected · answer refused: ungrounded number/);
  assert.match(html, /Its trades and P&amp;L are under the strategy: <a href="#research\/sleeve%3Aai-ideas">AI ideas<\/a>/);
  assert.match(html, /id="section:ai-record">scorecard/);
  assert.doesNotMatch(html, /Trading now|\$\d|USD/, 'no dollars: the P&L is under the strategy');
  const panel = DV.aiPanel(D.aiAnalyst(d), null, html);
  assert.doesNotMatch(panel, /Trading now|Approved, not filled/);
});

test('the Desk carries one analyst-work line that links to the work log', () => {
  const d = desk({analyst: {runs: {runs: [{at: '2026-11-18T17:30:00Z', status: 'ok', job: 'desk_ideas'}]},
    ideas: {items: [{id: 'a'}, {id: 'b'}], vetoed: [{id: 'c'}]}}});
  const w = analystWork(d, Date.parse(at));
  assert.match(w.text, /^Analyst work: last run .* · 3 ideas in its latest post \(2 approved, 1 vetoed\)\.$/);
  assert.equal(w.href, '#research/ai-analyst');
  assert.deepEqual(deskLens(d, null).checks.map(c => c.href), ['#research/ai-analyst']);
  assert.equal(analystWork({}), null);
  const failed = analystWork(desk({analyst: {runs: {runs: [{at: '2026-11-18T17:30:00Z', status: 'act_error', job: 'desk_analyst'}]}}}), Date.parse(at));
  assert.equal(failed.tone, 'warn');
  assert.match(failed.text, /last run .* failed · no ideas post yet/);
});

test('the ai-ratings sleeve shows its stops and its weekly rebalance, labelled a model view (#2766)', () => {
  const ai = {book: {status: 'ok', nav: 0.97}, holdings: [],
    stops: {NVDA: {stop: 160, status: 'armed', as_of: '2026-11-18T15:00:00+00:00'}},
    rebalance: {week: '2026-W47', as_of: '2026-11-16T15:00:00+00:00', chosen: ['NVDA'], exits: {AMD: 'cut to UW'}, held_back: {TSLA: 'its stop sold it: waits for a rating made after the stop'}, beyond_top: 2, label: 'model view, not advice; paper only'}};
  const html = aiRatingsHtml({id: 'ai-ratings', ai});
  assert.match(html, /data-stop="NVDA"[^>]*><b class="sym">NVDA<\/b> stop \$160\.00/);
  assert.match(html, /Weekly rebalance 2026-W47, run [^<]*? IL: holds NVDA; exits AMD \(cut to UW\); held back TSLA \(its stop sold it[^)]*\); 2 more Overweights/);
  assert.match(html, /model view, not advice; paper only\./);
  assert.doesNotMatch(aiRatingsHtml({id: 'ai-ratings', ai: {book: {}, holdings: []}}), /Stops and weekly rebalance/);
});
