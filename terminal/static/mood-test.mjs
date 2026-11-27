import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {moodModel, moodGloss, moodReadingRows, readingWhen} from './mood.js';
import {marketState, marketStateRows, marketsPage} from './v2-markets.js';
import {createSources} from './sources.js';

const read = {regime: {label: 'risk-on'}, mood: {headline: 'Risk-off: rates up, crypto funding cooling', stance: 'risk_off', change: 'neutral', at: '2026-10-14T07:00:00Z',
  sources: ['FRED', 'Coinglass'], drivers: [
    {id: 'us10y', label: '10Y yield', value: 4.42, unit: '%', change_1d: 0.12, direction: 'supports_risk_off', why: '10Y up in a day: pressure on long-duration ETFs', tier: 1, source: 'FRED', at: '2026-10-14T06:00:00Z'},
    {id: 'funding', label: 'BTC funding', value: 6, unit: 'bp', change_1d: null, direction: 'neutral', why: 'Funding flat'}],
  for_us: [{symbol: 'TLT', text: 'Short TLT benefits from rising yields'}]}};

test('mood gloss: not served says so in one line; a failed market read shows nothing here; bad shapes are dropped', () => {
  assert.match(moodGloss({regime: {}}).lead, /Mood not served yet: <code>market_read\.mood<\/code>/);
  assert.deepEqual(moodGloss(null), {lead: '', src: ''});
  const m = moodModel({mood: {stance: 'sideways', drivers: [null, 'x', {id: 'a'}], for_us: 'no'}});
  assert.equal(m.stance, null); assert.equal(m.drivers.length, 1); assert.deepEqual(m.forUs, []);
});

test('the mood is one plain line under the regime, never a second verdict', () => {
  const g = moodGloss(read);
  assert.equal(g.lead, '<p class="mood-headline">Rates up, crypto funding cooling</p>', 'a headline that restates a stance drops that lead');
  assert.doesNotMatch(g.lead, /mood-stance|turned from|Risk-on|Risk-off/);
  assert.match(g.src, /Mood line computed .* IL · rules, not a model/);
  assert.equal(moodModel({mood: {stance: 'neutral', headline: 'Breadth narrow; rates flat'}}).headline, 'Breadth narrow; rates flat');
});

const rd = (id, name, greed, extra = {}) => ({id, key: id, name, display: '1', greed, lean: 'greed', ...extra});
test('readings: one row per canonical id, sorted by pull', () => {
  const sentiment = {
    stocks: {readings: [rd('vix.level', 'VIX', 0.55), rd('putcall.equity', 'Put/call', 0.95)]},
    crypto: {readings: [rd('funding.btc', 'BTC funding', 0.1), rd('funding.btc', 'BTC perp funding', 0.1)]}};
  assert.deepEqual(moodReadingRows(sentiment).map(x => x.id), ['putcall.equity', 'funding.btc', 'vix.level']);
});

test('readings: parses session close as_of timestamps and filters unserved placeholder items', () => {
  const sentiment = {
    stocks: {readings: [rd('vix', 'VIX', 0.8, {as_of: '2026-11-06 close'}), rd('trend', 'Trend regime score', 0.6, {as_of: '2026-11-06'}),
      rd('etf_flows_5d', 'ETF flows (5d)', null, {status: 'not_served', value: null})]},
    crypto: {readings: [rd('btc_basis', 'BTC quarterly basis', null, {status: 'not_served', value: null})]}};
  const rows = moodReadingRows(sentiment);
  assert.equal(rows.length, 2, 'not_served rows are excluded');
  assert.match(readingWhen(rows[0].r), /06 Nov close/);
  assert.equal(readingWhen({}), 'time unknown');
});

// ---------------------------------------------------------------- the one market-state panel
const comp = (key, name, pts, extra = {}) => ({key, name, value: 1.5, unit: '% 20d', z: pts / 10, scored: true, contribution_pts: pts, source_info: {key: 'alpaca_bars', name: 'Alpaca bars', tier: 1}, metric: {status: 'ok', observed_session: '2026-11-06'}, ...extra});
const stateRead = {
  regime: {score: -19, score_prev: -12, score_change: -7, score_prev_session: '2026-11-06', label: 'neutral', computed_at: '2026-11-09T10:00:00Z', conviction: 0.4, metric: {status: 'ok', scored_components: ['vix', 'credit', 'breadth']},
    components: [comp('vix', 'VIX level', -9, {value: 19.4, unit: 'pts'}), comp('credit', 'Credit (HYG vs IEF)', -6), comp('breadth', 'Breadth (RSP vs SPY)', 3),
      comp('oil', 'Crude oil (USO)', 0, {scored: false, contribution_pts: null})]},
  gauges: {vix: {level: 19.4}, fear_greed: {stocks: {value: 28, label: 'Fear', as_of: '2026-11-06T20:00:00Z'}, crypto: {value: 61, label: 'Greed', as_of: '2026-11-09T00:00:00Z'}}},
  mood: read.mood,
  sentiment: {stocks: {readings: [rd('vix', 'VIX', 0.3, {lean: 'fear', display: '19.4', as_of: '2026-11-06 close'}), rd('credit', 'Credit (HYG vs IEF)', 0.4, {lean: 'neutral', display: '-1.2% 20d'}),
      rd('putcall', 'Put/call (10d)', 0.2, {lean: 'fear', display: '1.05', as_of: '2026-11-06 close'})]},
    crypto: {readings: [rd('btc_funding', 'BTC funding', 0.9, {display: '+12%/yr', market: 'crypto'})]}}};

test('market state: every input once, with value, direction, points or "not scored", and as-of', () => {
  const keys = marketStateRows(stateRead).map(x => x.key);
  assert.deepEqual([...keys].sort(), ['breadth', 'btc_funding', 'credit', 'fear_greed_crypto', 'fear_greed_stocks', 'oil', 'putcall', 'vix']);
  assert.equal(new Set(keys).size, keys.length, 'VIX and credit are in the regime components and the mood readings, and show once');
  const html = marketState(stateRead, createSources());
  assert.deepEqual([...html.matchAll(/data-state-input="([^"]+)"/g)].map(m => m[1]).slice(0, 3), ['vix', 'credit', 'breadth'], 'scored inputs lead, largest points first');
  assert.equal((html.match(/data-state-input="vix"/g) || []).length, 1);
  assert.match(html, /<span class="down">▼ risk-off<\/span>/); assert.match(html, /<span class="up">▲ risk-on<\/span>/);
  assert.match(html, /−9\.0/); assert.match(html, /not scored/);
  assert.match(html, /add up to −12\.0; the score is shown as the same whole number[^>]*>Regime score<\/th><td class="n">−12<\/td><td colspan="4"><\/td>/, 'the total row is the sum of the printed points (−9, −6, +3), not the served score, in the headline whole-number format');
  assert.match(html, /Conviction 0\.40\. Conviction is how strongly/);
  assert.match(html, /5 inputs watched, not scored/);
  assert.match(html, /Fear &amp; greed, stocks \(CNN\)/);
  assert.match(html, /<p class="mood-headline">Rates up, crypto funding cooling<\/p>/);
});

test('one verdict: the panel carries no mood stance and none of the retired reading or driver panels', () => {
  const page = marketsPage({}, stateRead, {});
  for (const gone of ['id="mood"', 'id="mood-readings"', 'mood-stance', 'Readings behind the mood', 'What drives the regime', 'id="regime-drivers"', 'mood-readings-table']) assert.ok(!page.includes(gone), gone);
  assert.equal((page.match(/id="regime-drivers-panel"/g) || []).length, 1);
  assert.equal((page.match(/data-state-input="vix"/g) || []).length, 1, 'VIX is one row on the page');
  assert.equal((page.match(/data-state-input="credit"/g) || []).length, 1);
});

test('the Markets module defines no second mood or readings panel', () => {
  const src = readFileSync(new URL('./mood.js', import.meta.url), 'utf8') + readFileSync(new URL('./v2-markets.js', import.meta.url), 'utf8');
  for (const name of ['moodPanel', 'moodReadings', 'marketRegimeDrivers', 'regimeDrivers', 'marketAnalystRead']) assert.ok(!src.includes(name), name);
});
