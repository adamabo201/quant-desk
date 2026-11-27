// #3316: the Desk view: search records, the typed-ticker item, one open path, and the drawer block for each action code.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as W from './workspace.js';
import * as S from './subject.js';
import {chartFactsMarkup} from './charts.js';

const rating = (symbol, over = {}) => ({symbol, asset: 'stock', rating: 'OW', conviction: 0.8, target_pct: 18, thesis: 'Cash machine.', bear_case: 'Multiple compresses.', catalysts: ['Q4 report'], at: '2026-11-20T10:00:00Z', age_days: 3, stale: false, ...over});
const ratings = {ratings: [rating('MSFT'), rating('BTC/USD', {asset: 'crypto'}), rating('BRK.B', {rating: 'UW'})]};
const src = {source: 'src', as_of: '2026-11-23T02:00:00Z'};
const lookup = (over = {}) => ({label: 'Model view, not advice; paper only.', symbol: 'MSFT', in_universe: true, name: 'Microsoft', sector: 'Technology', rating: rating('MSFT'),
  rating_source: src, action: {code: 'beyond_top', text: 'Not bought: Overweight, ranked 31 of 44, the sleeve holds the top 20.', rank: 31, of: 44, status: 'ok', ...src},
  position: {status: 'ok', owners: [], shares: {}, held: false, ...src}, decisions: {status: 'not recorded', records: [], reason: 'no sleeve holds or targets it', ...src}, ...over});
const ok = (l, earnings = {status: 'ok', days: 21, reports: {}, none_within_days: [l.symbol], at: '2026-11-23T02:00:00Z', source: 'Nasdaq'}) => ({state: 'ok', lookup: l, earnings});
const html = v => S.deskViewHtml(v);

test('search: one Desk view record per rated stock, none for crypto, each opening through a subject', () => {
  const items = W.ratingItems(ratings);
  assert.deepEqual(items.map(i => i.label), ['MSFT', 'BRK.B']);
  assert.equal(items[0].subject, 'asset:alpaca|MSFT'); assert.equal(items[0].scope, 'market'); assert.equal(items[0].hint, 'Desk view');
  assert.ok(W.recordItems({ratings}).some(i => i.subject === 'asset:alpaca|MSFT'));
  assert.deepEqual(W.commandResults(W.ratingItems(ratings), 'msft').map(i => i.label), ['MSFT']);
});
test('a typed ticker no record answers offers "Look up <TICKER>"; a known record or a non-ticker does not', () => {
  const items = W.ratingItems(ratings);
  const t = W.lookupItem('nvda', items);
  assert.equal(t.label, 'Look up NVDA'); assert.equal(t.subject, 'asset:alpaca|NVDA'); assert.equal(t.first, false);
  assert.equal(W.lookupItem('NVDA', items).first, true);
  assert.equal(W.lookupItem('MSFT', items), null);
  assert.equal(W.lookupItem('BRK.B', items), null);
  for (const q of ['', 'the desk', 'toolong', 'BTC/USD', '12']) assert.equal(W.lookupItem(q, items), null, q);
  assert.equal(W.lookupItem('DESK', [{code: 'DESK', label: 'Desk'}]).first, false);
});
test('the preview opens a subject through data-subject, not a hash', () => {
  const p = W.previewHtml(W.lookupItem('NVDA', []));
  assert.match(p, /data-subject="asset:alpaca\|NVDA"/); assert.doesNotMatch(p, /data-navigate/);
});
test('the block names its label first, then the action, with source and as-of; an unheld name reads Not bought', () => {
  const h = html(ok(lookup()));
  assert.ok(h.indexOf('Model view, not advice; paper only.') < h.indexOf('What the sleeve does'));
  assert.match(h, /Not bought: Overweight, ranked 31 of 44, the sleeve holds the top 20/);
  assert.match(h, /Overweight/); assert.match(h, /18%/); assert.match(h, /0\.80/); assert.match(h, /3 d/);
  assert.match(h, /Cash machine/); assert.match(h, /Multiple compresses/); assert.match(h, /Q4 report/);
  assert.match(h, /None within 21 days/); assert.match(h, /No sleeve holds it/); assert.match(h, /Not recorded: no sleeve holds or targets it/);
  assert.match(h, /as of/); assert.doesNotMatch(h, /<button[^>]*>(?!Retry)/);
});
test('each action code renders its own sentence; a parked sleeve says so first and shows what it would do', () => {
  const codes = {no_rating: 'No rating stored: the sleeve cannot buy it.', out_of_universe: 'Outside the ratings universe: shown for reading only, the sleeve never trades it.',
    underweight: 'Underweight: scored only, no short.', neutral: 'Neutral: the sleeve buys only Overweights.', stale_rating: 'Not bought: rating older than 30 days.',
    stopped: 'Not bought: stopped out this week.', buys_next_rebalance: 'Picked at the next weekly rebalance: Overweight, ranked 3 of 44.', held: 'Held: Overweight, ranked 3 of 44.',
    sells_next_session: 'Sells at the next open session: rating cut.', killed_or_paused: 'The sleeve plans nothing: killed.'};
  for (const [code, text] of Object.entries(codes)) { const h = html(ok(lookup({action: {code, text, status: 'ok', ...src}}))); assert.ok(h.includes(`data-action="${code}"`), code); assert.ok(h.includes(text.replace(/&/g, '&amp;')), code); }
  const parked = html(ok(lookup({action: {code: 'switch_off', text: 'Parked: the sleeve is switched off (AI_RATINGS_TRADE is not 1), so it buys nothing.', status: 'ok', ...src,
    would: {code: 'beyond_top', text: 'Not bought: Overweight, ranked 31 of 44.'}}})));
  assert.match(parked, /Parked: the sleeve is switched off/); assert.match(parked, /Would do<\/b> Not bought: Overweight, ranked 31 of 44/);
  assert.ok(parked.indexOf('Parked') < parked.indexOf('Thesis'));
});
test('a held name shows its sleeves and its newest decision records, linked to the decision evidence', () => {
  const h = html(ok(lookup({position: {status: 'ok', owners: ['ai-ratings'], shares: {'ai-ratings': 12}, held: true, ...src},
    decisions: {status: 'recorded', day: '2026-11-22', records: [{trace_id: 'dt-abc123', decided_at: '2026-11-22T14:30:00Z', sleeve: 'ai-ratings', reason_code: 'rebalance_keep', status: 'ok'}], ...src}})));
  assert.match(h, /ai-ratings <span class="num">12 sh<\/span>/); assert.match(h, /href="#[^"]*dt-abc123[^"]*" data-subject-close/); assert.match(h, /rebalance_keep/);
});
test('every unserved part is a dash with its reason', () => {
  const gone = {status: 'unavailable', reason: 'the trader\'s state file: not_read_yet', source: 's', as_of: null};
  const h = html(ok(lookup({rating: null, rating_source: {source: 'r', as_of: null}, action: gone, position: gone, decisions: {status: 'unavailable', reason: 'the decision trace could not be read', records: []}}),
    {error: 'HTTP 502'}));
  assert.match(h, /not rated yet/); assert.match(h, /the trader&#39;s state could not be read \(the trader&#39;s state file: not_read_yet\)|the trader's state could not be read/);
  assert.match(h, /the decision trace could not be read/); assert.match(h, /the earnings calendar could not be read \(HTTP 502\)/);
  assert.match(html(ok(lookup({in_universe: false, rating: null}))), /not in the rated universe/);
  assert.match(html(ok(lookup({rating: rating('MSFT', {stale: true, age_days: 41})}))), /41 d<small>stale<\/small>/);
});
test('loading and a failed read say so; the failure names what failed and offers Retry now', () => {
  assert.match(html({state: 'loading'}), /Loading the desk&#39;s view|Loading the desk's view/);
  const f = html({state: 'failed', error: 'HTTP 500'});
  assert.match(f, /could not be read: HTTP 500/); assert.match(f, /data-lookup-retry[^>]*>Retry now/);
  assert.equal(html(null), '');
});
test('the drawer puts the Desk view first for a stock, and not for a crypto pair, Kalshi or a drawer without one', () => {
  const facts = (target, ctx) => chartFactsMarkup(target, ctx);
  assert.match(facts({kind: 'alpaca', symbol: 'MSFT'}, {deskView: ok(lookup())}), /data-desk-view="ok"/);
  assert.doesNotMatch(facts({kind: 'alpaca', symbol: 'MSFT'}, {}), /data-desk-view/);
  assert.equal(S.lookupApplies('MSFT', 'us_equity'), true); assert.equal(S.lookupApplies('BTC/USD', 'crypto'), false); assert.equal(S.lookupApplies('BRK.B'), true);
});
test('v2.js has one open path: the palette item reaches openSubject, and the retry button reaches retryDeskView', () => {
  const v2 = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(v2, /function choose\(item\)[\s\S]*openSubject\(item\.subject\)/);
  assert.match(v2, /data-lookup-retry[\s\S]*retryDeskView\(\)/); assert.match(v2, /load\('ratings', '\/api\/ratings', paintPalette\)/);
  assert.doesNotMatch(readFileSync(new URL('./subject.js', import.meta.url), 'utf8'), /\b(order|approve|submit)\b.*<button/i);
});
// #2941 step D: "Rate this now". The owner alone gets the button, only for an eligible name; an on-demand rating is
// its own labelled block, never the book's rating or the sleeve's action.
const odLabel = 'On-demand rating: display only, outside the ratings book; the sleeve never trades it.';
const od = (over = {}) => ({label: odLabel, rating: null, eligible: true, reason: null, cap: 5, used: 1, left: 4, day: '2026-11-23', source: 'odsrc', as_of: null, ...over});
const outside = (over = {}) => lookup({symbol: 'ZZZT', in_universe: false, name: null, sector: null, rating: null, on_demand: od(over)});
const okAs = (l, role, rate) => ({...ok(l), role, ...(rate ? {rate} : {})});
test('the owner sees Rate this now for a name outside the book, with today\'s count; viewers and guests do not', () => {
  const h = html(okAs(outside(), 'owner'));
  assert.match(h, /data-rate-now="ZZZT"[^>]*><span class="btn-t">Rate this now/); assert.match(h, /4 of 5 left today \(UTC\)/); assert.match(h, /never traded/);
  for (const role of ['viewer', 'guest', null]) assert.doesNotMatch(html(okAs(outside(), role)), /data-rate-now|On-demand rating/, String(role));
});
test('an ineligible name says why instead of a button; a book name shows no on-demand block', () => {
  const h = html(okAs(outside({eligible: false, left: 0, used: 5, reason: "all 5 of today's on-demand ratings are used"}), 'owner'));
  assert.doesNotMatch(h, /data-rate-now/); assert.match(h, /Rate this now: all 5 of today&#39;s on-demand ratings are used|Rate this now: all 5 of today's on-demand ratings are used/);
  assert.doesNotMatch(html(okAs(lookup({on_demand: od({eligible: false, reason: 'in the ratings book: the daily batch rates it'})}), 'owner')), /On-demand rating/);
});
test('a stored on-demand rating is labelled as one for every reader, apart from the book rating and the action', () => {
  const r = rating('ZZZT', {rating: 'OW', conviction: 0.9, target_pct: 30, thesis: 'Asked for.', bear_case: 'Thin data.', age_days: 0.2});
  for (const role of ['owner', 'viewer']) {
    const h = html(okAs(outside({rating: r, as_of: r.at}), role));
    assert.ok(h.indexOf('On-demand rating') > h.indexOf('What the sleeve does'), role);
    assert.match(h, new RegExp(odLabel.replace(/[.;]/g, '.'))); assert.match(h, /\+30%/); assert.match(h, /Asked for\./); assert.match(h, /not in the rated universe/);
  }
  assert.match(html(okAs(outside({rating: r}), 'owner')), /Rate again now/);
});
test('a running request disables the button; a refusal shows its plain reason', () => {
  const run = html(okAs(outside(), 'owner', {state: 'running'}));
  assert.match(run, /disabled/); assert.match(run, /Rating…/); assert.doesNotMatch(run, /data-rate-now/);
  assert.match(html(okAs(outside(), 'owner', {state: 'failed', reason: 'Not called: daily LLM budget'})), /Not rated: Not called: daily LLM budget/);
});
test('v2.js posts the rate as the owner and re-reads the Desk view', () => {
  const v2 = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(v2, /data-rate-now[\s\S]*rateNow\(rate\.dataset\.rateNow\)/);
  assert.match(v2, /postAsOwner\('\/api\/lookup\/rate', \{symbol\}\)/); assert.match(v2, /async function rateNow[\s\S]*retryDeskView\(\)/);
});
test('postAsOwner reads the session CSRF value, then sends one same-origin JSON POST; a refusal carries its reason', async () => {
  const {createSessionAccess, postAsOwner} = await import('./session-access.js');
  const seen = [];
  const reply = (status, body) => ({status, ok: status < 400, json: async () => body});
  const access = createSessionAccess({fetchImpl: async (url, opts) => { seen.push([url, opts]);
    return url === '/auth/session' ? reply(200, {csrf: 'c1'}) : reply(429, {error: 'daily_cap', reason: 'All 5 used'}); }});
  await assert.rejects(postAsOwner('/api/lookup/rate', {symbol: 'ZZZT'}, access), e => e.code === 'daily_cap' && e.reason === 'All 5 used');
  const [, post] = seen[1];
  assert.equal(post.method, 'POST'); assert.equal(post.credentials, 'same-origin'); assert.equal(post.headers['X-CSRF-Token'], 'c1');
  assert.equal(post.body, '{"symbol":"ZZZT"}');
});
