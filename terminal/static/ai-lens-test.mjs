// The AI lens (#2603): the analyst's call and the bias check come from served fields only, and nothing renders without them.
import test from 'node:test';
import assert from 'node:assert/strict';
import {biasCheck, analystQuote, ideasRecord, deskLens, researchLens} from './ai-lens.js';
import {aiLens, answerBlock} from './v2-ui.js';

const NOW = '2026-11-13T18:00:00Z';
const row = (symbol, status, extra = {}) => ({venue: 'alpaca', symbol, held: 'long', status, watch: false, votes: [], ...extra});
const read = (an = {}) => ({session_summary: {analyst: {headline: 'Rates lead, stocks follow', summary: 'Yields rose.', model: 'vertex:google/gemini-3.5-flash', freshness: 'fresh', accepted_at: '2026-11-13T17:00:00Z', ...an}}});

test('an opposed held name leads the bias check, in amber, with each vote in the hover', () => {
  const c = biasCheck({rows: [row('SPY', 'agree'), row('XLE', 'opposed', {votes: [{method: 'ai-ideas', stance: 'long'}, {method: 'etf-sma-trend', stance: 'flat'}]})]}, {held: true});
  assert.equal(c.text, 'Rules and AI take opposite sides on XLE.');
  assert.equal(c.tone, 'warn');
  assert.match(c.title, /XLE: ai-ideas: long; etf-sma-trend: flat/);
});
test('the Desk counts held names only; agreement alone reads as agreement', () => {
  const c = biasCheck({rows: [row('SPY', 'agree'), row('GLD', 'agree'), row('NVDA', 'opposed', {held: null})]}, {held: true});
  assert.equal(c.text, 'Rules and AI agree on 2 held names.');
  assert.equal(c.tone, 'up');
});
test('an AI flag on a held name is said before a split', () => {
  const c = biasCheck({rows: [row('QQQ', 'split'), row('BMY', 'agree', {watch: true})]}, {held: true});
  assert.equal(c.text, 'AI flags BMY; the rules still hold it.');
});
test('a failed agreement read says so and never reads as "no disagreement"', () => {
  assert.match(biasCheck({error: 'KeyError'}).text, /unavailable/);
  assert.equal(biasCheck(null), null);
  assert.equal(biasCheck({rows: []}), null);
});
test('the analyst quote names the model and its age, and an old read is amber', () => {
  const q = analystQuote(read(), NOW);
  assert.equal(q.quote, 'Rates lead, stocks follow');
  assert.match(q.by, /Gemini/);
  assert.equal(q.stale, false);
  assert.equal(analystQuote(read({freshness: 'stale'}), NOW).stale, true);
  assert.equal(analystQuote(read({headline: ''}), NOW), null);
  assert.equal(analystQuote(null, NOW), null);
});
test('the AI ideas record is the served scorecard, marked too few under ten', () => {
  assert.equal(ideasRecord({ai_ideas: {scorecard: {all: {n: 0}}}}), null);
  const r = ideasRecord({ai_ideas: {scorecard: {all: {n: 7, hit_rate: 0.571, alpha: {mean: 0.004}}}}});
  assert.match(r.text, /^AI ideas: 7 closed, 57% hit, \+0\.4% each vs SPY \(too few\)\.$/);
  assert.equal(r.tone, '');
});
test('no AI field served: no lens, and the answer block is unchanged', () => {
  assert.equal(deskLens({}, null, NOW), null);
  assert.equal(researchLens({}), null);
  assert.equal(aiLens(null), '');
  assert.equal(answerBlock({headline: 'x'}), answerBlock({headline: 'x', lens: null}));
});
test('the lens renders the quote and at most two checks inside the answer block', () => {
  const lens = deskLens({agreement: {rows: [row('XLE', 'opposed')]}}, read(), NOW);
  const html = answerBlock({headline: 'Book up.', lens: {...lens, checks: [...lens.checks, {text: 'a'}, {text: 'b'}]}});
  assert.match(html, /class="answer-lens"/);
  assert.match(html, /“Rates lead, stocks follow”/);
  assert.equal((html.match(/class="lens-c/g) || []).length, 2);
});

test('Markets lens sets the AI sentiment beside the rules regime; Trades lens counts what the risk check did (#2606)', async () => {
  const {marketsLens, tradesLens} = await import('./ai-lens.js');
  const desk = {brief: {sentiment: 'Fearful', at: '2026-11-21T07:00:00Z'}};
  const calm = marketsLens(desk, {regime: {label: 'risk-off'}}).checks[0];
  assert.match(calm.text, /AI reads sentiment as fearful; the rules' regime is risk-off\.$/);
  assert.equal(calm.tone, '');
  const clash = marketsLens({brief: {sentiment: 'Greedy'}}, {regime: {label: 'risk-off'}}).checks[0];
  assert.match(clash.text, /opposite ways/);
  assert.equal(clash.tone, 'warn');
  assert.equal(marketsLens({}, {regime: {label: 'risk-off'}}), null);
  assert.equal(tradesLens({}), null);
});
