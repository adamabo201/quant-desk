import test from 'node:test';
import assert from 'node:assert/strict';
import {createSources, collectSources, sourcesFooter} from './sources.js';
import {marketRegimeCard, marketState, marketsPage, regimeSentence} from './v2-views.js';

test('sources are numbered once, in first-use order, with the worst state kept', () => {
  const r = createSources();
  assert.match(r.mark({key: 'a', name: 'A', tier: 1}, {state: 'ok'}), />\(1\)</);
  assert.match(r.mark({key: 'b', name: 'B'}), />\(2\)</);
  assert.match(r.mark({key: 'a', name: 'A'}, {state: 'stale', as_of: '2026-10-01T00:00:00Z'}), />\(1\)</);
  assert.equal(r.mark(null), '');
  const [a, b] = r.entries();
  assert.deepEqual([a.n, a.uses, a.state, b.n], [1, 2, 'stale', 2]);
  const html = r.footer();
  assert.equal((html.match(/<li id="src-/g) || []).length, 2);
  assert.match(html, /id="sources"/);
});

test('footer: fallback names what it stands in for and where it was served from; an empty page still has the footer', () => {
  const r = createSources();
  r.mark({key: 'okx', name: 'OKX funding'}, {state: 'fallback', fallback_for: 'Binance funding', served_from: 'cache'});
  assert.match(r.footer(), /fallback for Binance funding · served from cache/);
  assert.equal(sourcesFooter([]), '');
  const c = collectSources([{rows: [{source_info: {key: 'x', name: 'X'}, state: 'ok'}, {source_info: {key: 'x', name: 'X'}}]}]);
  assert.equal(c.entries().length, 1);
});

const regime = {score: 40, label: 'risk-on', computed_at: '2026-11-01T10:00:00Z', threshold_distance: {risk_on: {threshold: 25, pts: -15}, risk_off: {threshold: -25, pts: -65}},
  conviction: 0.8, score_history: [{at: '2026-10-29T10:00:00Z', score: 10}, {at: '2026-10-30T10:00:00Z', score: 30}, {at: '2026-11-01T10:00:00Z', score: 40}],
  metric: {scored_components: ['credit', 'vix']},
  components: [{key: 'credit', name: 'Credit', value: 1.2, z: 1, contribution_pts: 8, metric: {status: 'ok', source: 'FRED'}}, {key: 'vix', name: 'VIX', value: 20, z: -2, contribution_pts: -12, metric: {status: 'ok', source: 'Cboe'}}]};

test('the regime sentence says what the number is and how near a line it sits; what moves it is the Market state table', () => {
  const lines = {risk_on: {threshold: 25}, risk_off: {threshold: -25}};
  assert.equal(regimeSentence({...regime, threshold_distance: lines}), 'Risk-on at +40.');
  assert.match(regimeSentence({label: 'neutral', score: -23, threshold_distance: lines}), /^Neutral at −23, close to risk-off\./);
  assert.match(regimeSentence({label: 'risk-off', score: -26, threshold_distance: lines}), /^Risk-off at −26, close to neutral\./);
  assert.match(regimeSentence({label: 'neutral', score: 3, threshold_distance: lines}), /^Neutral at \+3\.$/);
  assert.equal(regimeSentence({}), 'Risk regime unavailable.');
});

test('regime panel: answer, chart with labelled thresholds, drivers by contribution with marks; no dial, no dispersion', () => {
  const read = {regime, gauges: {vix: {level: 19.4}}}, html = marketRegimeCard(read) + marketState(read);
  assert.ok(html.indexOf('regime-answer') < html.indexOf('regime-chart') && html.indexOf('regime-chart') < html.indexOf('id="market-state"'));
  assert.match(html, /Risk-on \+25[\s\S]*Risk-off −25/);
  assert.deepEqual([...html.matchAll(/data-state-input="([^"]+)"/g)].map(x => x[1]), ['vix', 'credit']);
  assert.doesNotMatch(regimeSentence(regime), /Pulling it down|Holding it up/, 'the drivers have one home');
  assert.match(html, /Conviction is how strongly/); assert.match(html, /VIX 19\.4 is the market&#39;s expected/);
  assert.doesNotMatch(html, /dispersion|dial|to risk-on/i);
});

test('Markets page ends with the Sources list and has no per-section Sources & method', () => {
  const html = marketsPage({}, {regime, sentiment: {stocks: {readings: [{id: 'vix.level', name: 'VIX', display: '19', greed: 0.4, lean: 'neutral', source_info: {key: 'cboe', name: 'Cboe', tier: 1}}]}}}, {});
  assert.ok(html.indexOf('id="market-state"') < html.indexOf('id="sources"'));
  assert.ok(html.trimEnd().endsWith('</details></div>'));  // one collapsed chip at the bottom
  assert.doesNotMatch(html, /Sources &amp; method/);
  assert.equal((html.match(/id="src-\d+"/g) || []).length, 2);  // FRED and Cboe; the Cboe reading dedupes by key
});
