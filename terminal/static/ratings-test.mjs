// Quant Desk ratings (#2478, UI_SPEC "Research"): the section, its filters, the row drawer and the record strip.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as V from './v2-views.js';
import {parseHash} from './v2-model.js';

const at = '2026-11-12T20:00:00Z';
const rating = (symbol, over = {}) => ({symbol, asset: symbol.endsWith('/USD') ? 'crypto' : 'stock', asof: '2026-11-12', at, model: 'qwen3:14b',
  prompt_version: 'abc1234', sheet_sha: 'a'.repeat(64), rating: 'OW', conviction: 0.7, target_pct: 18, thesis: 'Cloud revenue compounds.',
  bear_case: 'Multiple compresses.', catalysts: ['Earnings 2026-11-20'], street_stance: 'agree', street_reason: 'Banks are Buy too.',
  refs: ['px.ret_12m', 'street.consensus'], age_days: 1, stale: false,
  street: {counts: {Buy: 5, Hold: 2, Sell: 0}, newest: {firm: 'Citigroup', to: 'Buy', at: '2026-11-03T14:00:00Z'}}, ...over});
const payload = (over = {}) => ({label: 'Model view, not advice; paper only.', as_of: at, count: 3, stale: 0, by_rating: {OW: 1, N: 1, UW: 1},
  street: {covered: 2, agree: 1, agreement: 0.5, copying: false, coverage: 'headlines'},
  ratings: [rating('NVDA'), rating('XOM', {rating: 'UW', target_pct: -12, street_stance: 'disagree', street: {counts: {Buy: 0, Hold: 0, Sell: 0}, newest: null}}),
    rating('BTC/USD', {rating: 'N', target_pct: 2, street_stance: 'no-coverage', street_reason: ''})],
  record: {status: 'pending', reason: 'not scored yet'}, ...over});
const okRecord = {status: 'ok', as_of: at, prices_as_of: '2026-11-12', horizons: ['1m', '3m', '6m', '12m'],
  ours: {calls: 3, '1m': {by_rating: {OW: {n: 4, hits: 3, mean_excess_pct: 2}, N: {n: 0, hits: 0}, UW: {n: 2, hits: 1, mean_excess_pct: -1}}, ow_minus_uw_pct: 1}},
  street: {calls: 6, '1m': {by_rating: {OW: {n: 5, hits: 2}, N: {n: 0, hits: 0}, UW: {n: 1, hits: 1}}, ow_minus_uw_pct: null}}};
const panel = (p, ui = {}, opts = {}) => V.ratingsPanel(p, ui, opts);

test('the section names its answer first and labels every rating as a model view', () => {
  const html = panel(payload());
  assert.match(html, /<h2>Quant Desk ratings<\/h2>/);
  assert.ok(html.indexOf('class="rt-answer"') < html.indexOf('<table'));
  assert.match(html, /Overweight 1, Neutral 1, Underweight 1 of 3 names; agrees with the banks on 50% of the 2 they cover/);
  assert.match(html, /Model view, not advice; paper only\./);
  assert.equal((html.match(/class="rt-r /g) || []).length, 3);
  assert.equal((html.match(/title="[A-Za-z]+\. Model view, not advice; paper only\."/g) || []).length, 3, 'each rating chip carries the label');
  assert.match(html, /as of /);
});

test('a young record is an honest pending state, not zeros', () => {
  const html = panel(payload());
  assert.match(html, /data-ratings-pending/);
  assert.match(html, /Record pending\. Each is scored 1, 3, 6 and 12 months/);
  const strip = html.match(/<dl class="stat-strip[\s\S]*?<\/dl>/)[0];
  assert.equal((strip.match(/is-missing/g) || []).length, 3);
  assert.doesNotMatch(strip.split('data-stat="agree"')[0], /\d%/);
  assert.match(strip, /data-stat="agree"[\s\S]*?50%/);
});

test('a scored record shows ours against the banks, the spread and the horizon', () => {
  const html = panel(payload({record: okRecord}));
  assert.doesNotMatch(html, /data-ratings-pending/);
  const strip = html.match(/<dl class="stat-strip[\s\S]*?<\/dl>/)[0];
  assert.match(strip, /data-stat="ours"[\s\S]*?67%[\s\S]*?1m against 6 scored calls/);
  assert.match(strip, /data-stat="banks"[\s\S]*?50%/);
  assert.match(strip, /data-stat="spread"[\s\S]*?\+1\.0%/);
  assert.deepEqual(V.ratingsRecord(okRecord).h, '1m');
});

test('a record that cannot be read says so', () => {
  const html = panel(payload({record: {status: 'error', reason: 'the record is not JSON'}}));
  assert.match(html, /could not be read \(the record is not JSON\)/);
});

test('filters narrow the rows by rating and by crypto', () => {
  const p = payload();
  assert.deepEqual(V.ratingsRows(p, {ratingFilter: 'UW'}).map(r => r.symbol), ['XOM']);
  assert.deepEqual(V.ratingsRows(p, {ratingAsset: 'crypto'}).map(r => r.symbol), ['BTC/USD']);
  assert.deepEqual(V.ratingsRows(p, {ratingFilter: 'OW', ratingAsset: 'crypto'}), []);
  assert.deepEqual(V.ratingsFilterValue('nonsense'), {ratingFilter: 'all'});
  const html = panel(p, {ratingFilter: 'UW'});
  assert.match(html, /data-rating="XOM"/);
  assert.doesNotMatch(html, /data-rating="NVDA"/);
  assert.match(html, /<option value="UW" selected>/);
  assert.match(panel(p, {ratingFilter: 'UW', ratingAsset: 'crypto'}), /No rating matches these filters/);
});

test('the drawer holds thesis, bear case, catalysts, the banks and numbered facts, escaped', () => {
  const p = payload();
  p.ratings[0].thesis = '<img src=x onerror=1> margin';
  const html = panel(p, {ratingOpen: 'NVDA'});
  const d = html.match(/<div class="rt-drawer"[\s\S]*?<\/div>/)[0];
  assert.match(d, /data-rating-drawer="NVDA"/);
  assert.match(d, /Model view, not advice; paper only\./);
  assert.doesNotMatch(d, /<img/);
  for (const w of ['Thesis', 'Bear case', 'Catalysts', 'Against the banks', 'Facts cited']) assert.match(d, new RegExp(w));
  assert.match(d, /<span class="rt-n">1<\/span><code>px\.ret_12m<\/code>[\s\S]*<span class="rt-n">2<\/span><code>street\.consensus<\/code>/);
  assert.match(d, /Quant Desk rating · .*prompt abc1234/);
  assert.doesNotMatch(panel(p), /rt-drawer/);
  assert.match(html, /aria-expanded="true"/);
});

test('stale ratings, copying the banks, no ratings and a failed read each look different', () => {
  assert.match(panel(payload({stale: 2})), /2 ratings are more than 8 days old/);
  const copy = panel(payload({street: {covered: 10, agree: 10, agreement: 1, copying: true}}));
  assert.match(copy, /the desk is copying the banks/);
  assert.match(copy, /is-warn/);
  assert.match(panel(payload({count: 0, ratings: []})), /No ratings yet: the owner PC pushes them nightly/);
  assert.match(panel(null, {}, {failed: true}), /Ratings read failed\..*data-retry="ratings"/);
  assert.match(panel(null), /Loading/);
});

test('the table drops low-priority columns on a phone and says what is not served', () => {
  const html = panel(payload());
  assert.match(html, /<td class="p1 n"><span class="up">\+18%<\/span>/);
  assert.match(html, /<span class="down">−12%<\/span>/);
  assert.match(html, /<th class="p3"[^>]*>[\s\S]*?Newest bank change/);
  assert.match(html, /not served yet/);
  const open = html.match(/<button[^>]*data-rating-open="NVDA"[^>]*>/)[0];
  assert.match(open, /aria-label="NVDA: thesis and sources"/);
});

test('Research carries the section, #research/ratings opens it, and the command bar knows RTG', () => {
  const src = readFileSync(new URL('./v2-research.js', import.meta.url), 'utf8');
  assert.match(src, /fold\('research-ratings', 'Quant Desk ratings'/);
  assert.deepEqual(parseHash('#research/ratings'), {page: 'research', id: 'section:ratings'});
  assert.match(readFileSync(new URL('./workspace.js', import.meta.url), 'utf8'), /\['RTG', 'Ratings'[^\]]*'#research\/ratings'\]/);
  assert.match(readFileSync(new URL('./v2.js', import.meta.url), 'utf8'), /load\('ratings', '\/api\/ratings'/);
});

test('a stale ratings feed says how old the newest rating is (#3056)', () => {
  assert.doesNotMatch(panel(payload({feed: {status: 'fresh', updatedAt: at, staleAfterHours: 48}})), /data-ratings-feed-stale/);
  const html = panel(payload({feed: {status: 'stale', updatedAt: '2026-11-13T02:00:00Z', staleAfterHours: 48}}));
  assert.match(html, /data-ratings-feed-stale/);
  assert.match(html, /Newest rating \d+d ago \(.+\): the nightly push from the owner PC has not arrived for over 48 h\./);
});
