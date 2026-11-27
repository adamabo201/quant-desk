// The AI analyst's decisions on Desk and the method agreement view (owner, 2026-10-23).
import test from 'node:test';
import assert from 'node:assert/strict';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import {agreementHtml} from './agreement.js';

const at = '2026-10-23T07:40:00Z';
const agreement = {counts: {opposed: 1, split: 1, agree: 1, single: 1}, basis: 'Deterministic, from this desk payload; no AI.', rows: [
  {venue: 'kalshi', symbol: 'KXFED-X', name: 'Fed cuts in October?', held: null, status: 'opposed', watch: false, text: 'Kalshi 32% and Polymarket 31% agree against the forecast 60%.',
    votes: [{method: 'forecast (desk analyst)', kind: 'ai', stance: 'p', value: 0.6, detail: '60% (band 50%-70%)'}, {method: 'Kalshi', kind: 'market', stance: 'p', value: 0.32, detail: 'mid 32%'}]},
  {venue: 'alpaca', symbol: 'IEF', held: 'short', status: 'split', watch: true, text: 'Methods split.',
    votes: [{method: 'etf-sma-trend', kind: 'rule', stance: 'flat', detail: 'promoted sleeve, signal out'}, {method: 'etf-tsmom-ls', kind: 'rule', stance: 'short', detail: 'promoted sleeve'},
      {method: 'AI review', kind: 'ai', stance: 'watch', detail: 'Fed Oct 28'}]},
  {venue: 'alpaca', symbol: 'SPY', held: 'long', status: 'agree', watch: false, text: 'Methods agree.',
    votes: [{method: 'etf-sma-trend', kind: 'rule', stance: 'long', detail: ''}, {method: 'etf-tsmom-ls', kind: 'rule', stance: 'long', detail: ''}]},
  {venue: 'alpaca', symbol: 'AAVEUSD', held: null, status: 'single', watch: false, text: 'One method.', votes: [{method: 'crypto-trend-basket', kind: 'rule', stance: 'long', detail: ''}]},
]};
const desk = () => ({
  analyst: {
    ideas: {at, model: 'claude-sonnet-5-5', prompt_version: '6df72aaf', summary: 'No new ideas: the chip drop has no cause on file.', items: [], vetoed: [
      {venue: 'alpaca', id: 'amd-short', symbol: 'AMD', side: 'short', stop_pct: 4, thesis: 'AMD fell 8% with no headline', risk_check: {verdict: 'veto', reason: 'No cause on file: chasing the tape'}}],
      receipt: {lesson: '9 scored vetoes, mean +1.9%: the interval spans zero.', next: {kind: 'unavailable', detail: 'No new veto since the last receipt.'}}},
    reviews: {at, items: [{venue: 'alpaca', symbol: 'NFLX', verdict: 'watch', why: 'Close above 68.7 breaks the thesis.', sleeve: 'ai-ideas', idea_id: 'nflx'},
      {venue: 'alpaca', symbol: 'SPY', verdict: 'keep', why: 'No news of its own.'}]},
  },
  ai_ideas: {open: [{symbol: 'NFLX', side: 'short', id: 'nflx', thesis: 'Guide-down drift'}]},
  agreement,
});

test('the decisions panel shows the decision, what it trades, what it passed on and why, its calls and what it learned', () => {
  const html = DV.aiPanel(D.aiAnalyst(desk(), Date.parse(at)), agreement);
  assert.match(html, /AI analyst · decisions/);
  assert.match(html, /<h3>Decision<\/h3><p class="ai-h">No new ideas: the chip drop has no cause on file\.<\/p>/);
  assert.doesNotMatch(html, /Trading now|Approved, not filled/, 'the trades are under the strategy (#3008), not in the analyst fold');
  assert.match(html, /Vetoed · 1[\s\S]*traded at 25% size[\s\S]*AMD[\s\S]*No cause on file: chasing the tape/);
  assert.match(html, /scored as if taken\. Record unavailable/);
  assert.match(html, /<b>Watch<\/b> NFLX/);
  assert.match(html, /What it learned[\s\S]*interval spans zero[\s\S]*Next: nothing new to learn from · No new veto/);
  assert.match(html, /id="method-agreement"/);
});

test('an ideas post with nothing vetoed says so, never an empty heading', () => {
  const d = desk();
  d.analyst.ideas.vetoed = [];
  assert.match(DV.aiPanel(D.aiAnalyst(d, Date.parse(at)), null), /Vetoed · 0<\/h3><p class="v-empty">No vetoed idea in the latest post\./);
});

test('agreement: only disagreements show; agreed and one-method rows and the basis fold, every status labelled', () => {
  const html = agreementHtml(agreement);
  const [shown, folded] = html.split('data-session-disclosure="agreement-more"');
  assert.match(shown, /ag-opposed[\s\S]*Fed cuts in October\?[\s\S]*agree against the forecast/);
  assert.match(shown, /ag-split[\s\S]*Flagged[\s\S]*IEF[\s\S]*held short[\s\S]*ETF trend<\/b> <span class="">○ out[\s\S]*ETF momentum L\/S<\/b> <span class="down">▼ short/);
  assert.doesNotMatch(shown, /SPY|AAVEUSD|no AI\./);
  assert.match(folded, /2 more instruments<\/summary>[\s\S]*SPY[\s\S]*AAVEUSD[\s\S]*no AI\./);
  assert.match(html, /1 opposed<\/span> · <span class="ag-split">1 split[\s\S]*1 agree[\s\S]*1 one view/);
  assert.match(html, /no AI\./);
});

test('agreement: a failed build is said, and no view renders nothing', () => {
  assert.match(agreementHtml({error: 'KeyError: plan'}), /Method agreement unavailable: KeyError: plan/);
  assert.equal(agreementHtml(null), '');
});

test('the pass record says how passed ideas scored, and judges only on the clustered interval', () => {
  const learning = a => ({vetoes: {analyst: a, recent: [{reason_code: 'analyst_veto', score_status: 'pending'}, {reason_code: 'analyst_veto', score_status: 'scored'}]}});
  const small = D.passRecord(learning({n: 9, lost: 2, mean_return_pct: 1.9, mean_return_ci95: [-1.2, 5], clustered: {status: 'insufficient'}}));
  assert.deepEqual(small, {n: 9, lost: 2, mean: 1.9, ci: [-1.2, 5], pending: 1, verdict: 'too few to judge'});
  assert.match(DV.passLine(small), /Record: 9 scored passes, 2 would have lost, mean \+1\.9% \(-1\.2% to \+5\.0%\) · 1 pending · <b>too few to judge<\/b> · hypothetical/);
  assert.equal(D.passRecord(learning({n: 30, lost: 8, mean_return_pct: 2, clustered: {status: 'ok', mean_return_ci95: [0.4, 3.6]}})).verdict, 'passed ideas have been winners: it may be too cautious');
  assert.equal(D.passRecord(learning({n: 30, lost: 22, mean_return_pct: -2, clustered: {status: 'ok', mean_return_ci95: [-3.6, -0.4]}})).verdict, 'passing has been right: the passed ideas lost');
  assert.equal(D.passRecord({}), null);
  const d = desk(); d.analyst.learning = learning({n: 0, lost: 0});
  assert.match(DV.aiPanel(D.aiAnalyst(d, Date.parse(at))), /Record: 0 scored passes · 1 pending · <b>none scored yet<\/b>/);
});

test('the call record says how its watch and exit calls on rule positions turned out, against its keep calls', () => {
  const learning = {position_calls: {verdict: 'too few to judge', flagged: {n: 3, pending: 1, held_lost: 2, mean_return_pct: -0.4}, keep: {n: 20, pending: 4, held_lost: 9, mean_return_pct: 0.2}}};
  const c = D.callRecord(learning);
  assert.deepEqual(c, {n: 3, lost: 2, mean: -0.4, pending: 1, keepMean: 0.2, verdict: 'too few to judge'});
  assert.match(DV.callLine(c), /Watch and exit calls on rule positions, scored 5 sessions on: 3 scored calls, 2 then lost, held side mean -0\.4% \(after keep calls \+0\.2%\) · 1 pending · <b>too few to judge<\/b> · hypothetical/);
  assert.equal(D.callRecord({}), null);
  assert.equal(DV.callLine(null), '');
  const d = desk(); d.analyst.learning = learning;
  const html = DV.aiPanel(D.aiAnalyst(d, Date.parse(at)));
  // the records fold under one verdict line
  assert.match(html, /<summary>Track record · passes [^<]+ · calls too few to judge<\/summary><p class="ai-p muted ai-pass-record">[\s\S]*ai-call-record/);
  assert.doesNotMatch(html.split('data-session-disclosure="ai-record"')[0], /ai-pass-record|ai-call-record/);
});
