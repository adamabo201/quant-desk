import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as W from './workspace.js';
import * as M from './v2-model.js';
import {posId} from './desk-model.js';

const at = '2026-09-26T12:00:00Z';

test('order since is Israel midnight across summer, winter, rollover and daylight-saving transitions', () => {
  for (const [now, since] of [
    ['2026-10-08T16:00:00Z', '2026-10-07T21:00:00.000Z'],
    ['2026-01-08T16:00:00Z', '2026-01-07T22:00:00.000Z'],
    ['2026-10-08T21:00:00Z', '2026-10-08T21:00:00.000Z'],
    ['2026-03-27T12:00:00Z', '2026-03-26T22:00:00.000Z'],
    ['2026-10-25T12:00:00Z', '2026-10-24T21:00:00.000Z'],
  ]) assert.equal(W.startOfILDay(Date.parse(now)), since);
  assert.equal(W.startOfILDay(NaN), null);
});

test('unsupported since uses the existing bound, while auth and service errors never fall back', async () => {
  const calls = [];
  const get = async url => { calls.push(url); if (calls.length === 1) throw Object.assign(Error('old API'), {status: 400, code: 'bad_query'}); return {items: []}; };
  assert.deepEqual(await W.deskOrderList(get, 'kalshi_orders', 200, Date.parse(at)), {items: []});
  assert.equal(calls.length, 2); assert.match(calls[0], /&since=/);
  assert.equal(calls[1], '/api/list?kind=kalshi_orders&offset=0&limit=200');
  for (const [status, code] of [[401, 'unauthorized'], [500, 'failed'], [400, 'bad_symbol']]) {
    let requests = 0;
    await assert.rejects(W.deskOrderList(async () => { requests++; throw Object.assign(Error('read failed'), {status, code}); }, 'orders', 100, Date.parse(at)));
    assert.equal(requests, 1);
  }
});

test('x/X cycle visible Attention citations in citation order, deduplicated, without walking other exceptions', () => {
  const row = (id, positionKey, hidden = false) => ({id, dataset: {positionKey}, hidden, getClientRects: () => [1]});
  const first = row('first', 'alpaca|BTCUSD'), second = row('second', 'alpaca|ETHUSD'), hidden = row('hidden', 'alpaca|BCHUSD', true);
  first.dataset.pos = first.dataset.positionKey; second.dataset.pos = second.dataset.positionKey;
  const okx = row('okx', 'okx|BTC-USDT-SWAP'), bybit = row('bybit', 'bybit|ETHUSDT');
  const unrelated = row('unrelated', 'alpaca|SPY');
  const citations = ['alpaca|ETHUSD', 'okx|BTC-USDT-SWAP', 'alpaca|BTCUSD', 'bybit|ETHUSDT', 'alpaca|ETHUSD', 'alpaca|BCHUSD', 'missing'];
  const root = {querySelectorAll: selector => selector === 'tr[data-position-key]' ? [first, second, hidden, unrelated, okx, bybit]
    : citations.map(pos => ({dataset: {attentionPosition: pos}}))};
  const rows = W.attentionRows(root);
  assert.deepEqual(rows, [second, okx, first, bybit]);
  assert.equal(W.cycleAttention(rows, null), second);
  assert.equal(W.cycleAttention(rows, 'second'), okx);
  assert.equal(W.cycleAttention(rows, 'okx'), first);
  assert.equal(W.cycleAttention(rows, 'first'), bybit);
  assert.equal(W.cycleAttention(rows, 'bybit'), second);
  assert.equal(W.cycleAttention(rows, null, true), bybit);
  assert.equal(W.cycleAttention(rows, 'second', true), bybit);
  assert.equal(okx.dataset.pos, undefined); assert.equal(bybit.dataset.pos, undefined);
  assert.equal(W.cycleAttention([], null), null);
  assert.deepEqual(W.EXCEPTION_HELP.map(([key]) => key), ['x', 'X']);
});
const sample = () => ({desk: {at, accounts: {alpaca_strategy: {asOf: at, status: 'current'},
  positions_index: [{symbol: 'SPY', qty: 1, owners: ['etf-sma-trend'], asset_class: 'us_equity'}],
  kalshi_demo: {at, positions: [{ticker: 'KXTEST-X', name: 'Event question', contracts: 2, side: 'yes'}]}},
  alphas: [{id: 'etf-sma-trend', name: 'ETF trend', state: 'PASS', experiment: 'etf-sma-trend',
    hypothesis: 'Slow trend persists', forward: {basis: 'model'}}],
  cross_venue: {at, rows: [{symbol: 'BTC', ref_mid: 90000}]},
  venues: [{id: 'alpaca', name: 'Alpaca', env: 'paper', at}]},
  research: {leaderboard: {generated_at: at, experiments: [{experiment: 'etf-sma-trend', hypothesis: 'Slow trend persists', verdict: 'PASS'}]}}});

test('navigator preserves every original route and adds position to strategy to evidence paths', () => {
  const data = sample(), items = W.recordItems(data);
  for (const original of M.commandItems(data.desk, data.research)) assert.ok(items.some(i => i.href === original.href), original.href);
  const position = items.find(i => i.scope === 'position' && i.label === 'SPY');
  assert.equal(position.href, typeof M.routeFor === 'function' ? M.routeFor('position', 'SPY') : '#desk/' + posId('alpaca', 'SPY'));
  assert.deepEqual(position.related.map(r => r.href), ['#research/sleeve%3Aetf-sma-trend', '#research/etf-sma-trend']);
  const strategy = items.find(i => i.scope === 'alpha');
  assert.equal(strategy.related[0].href, '#desk/positions');
  assert.match(strategy.basis, /Model/);
  assert.ok(strategy.related.some(r => r.href === '#research/etf-sma-trend'));
  assert.equal(items.find(i => i.scope === 'evidence').related[0].href, '#research/sleeve%3Aetf-sma-trend');
});

test('search is scoped, matches multiple terms and names, and does not fabricate records', () => {
  const items = W.recordItems(sample());
  assert.deepEqual(W.searchRecords(items, 'SPY', 'position').map(i => i.label), ['SPY']);
  assert.equal(W.searchRecords(items, 'slow trend', 'evidence')[0].href, '#research/etf-sma-trend');
  assert.equal(W.searchRecords(items, 'portfolio', 'page')[0].href, '#desk');
  assert.deepEqual(W.searchRecords(items, 'nonexistent'), []);
  assert.equal(W.searchRecords(items, '', 'all', 2).length, 2);
  assert.equal(W.recordItems({}).length, M.PAGES.flatMap(p => p.segments).length);
});

test('source failure removes old account holdings from the navigator, preserving other accounts', () => {
  const data = sample();
  data.desk.accounts.alpaca_strategy = {error: 'timeout', status: 'failed', failed_at: at};
  assert.ok(!W.recordItems(data).some(i => i.scope === 'position' && i.label === 'SPY'));
  assert.ok(W.recordItems(data).some(i => i.scope === 'position' && i.label === 'Event question'));
  data.pulse = {totals: {kalshi_demo: {error: 'timeout', failed_at: at}}};
  assert.equal(W.recordItems(data).filter(i => i.scope === 'position').length, 0);
});

test('transport failure labels retained records without deleting data or making it current', () => {
  const items = W.recordItems(sample(), {desk: {failedAt: at}});
  const position = items.find(i => i.scope === 'position');
  assert.ok(position.failure);
  assert.match(W.previewHtml(position), /Latest read failed.*previously loaded record/);
  assert.equal(position.at, at);
});

test('a newer Alpaca account read supersedes an older pulse failure', () => {
  const data = sample();
  data.pulse = {totals: {alpaca: {error: 'timeout', failed_at: '2026-09-26T11:00:00Z'}}};
  assert.ok(W.recordItems(data).some(i => i.scope === 'position' && i.label === 'SPY'));
  data.pulse.totals.alpaca.failed_at = '2026-09-26T13:00:00Z';
  assert.ok(!W.recordItems(data).some(i => i.scope === 'position' && i.label === 'SPY'));
});

test('research generation time never becomes an evaluation timestamp or a pinned source', () => {
  const data = sample(), item = W.recordItems(data).find(i => i.scope === 'evidence');
  assert.equal(item.timeLabel, 'Leaderboard generated');
  assert.match(item.basis, /experiment run time unavailable/);
  assert.doesNotMatch(W.previewHtml(item), /pinned|evaluation commit|github\.com/);
  data.research.leaderboard.experiments[0].stale = true;
  const stale = W.recordItems(data).find(i => i.scope === 'evidence');
  assert.match(stale.basis, /Stale/);
  assert.doesNotMatch(stale.basis, /contaminated/);
});

test('actual coins snapshot and expanded rows each produce one market route', () => {
  const data = sample();
  data.desk.cross_venue.coins = {BTC: {index: 90000}, ETH: {index: 3000}};
  assert.deepEqual(W.recordItems(data).filter(i => i.scope === 'market').map(i => i.href), ['#markets/BTC', '#markets/ETH']);
  delete data.desk.cross_venue.rows;
  assert.deepEqual(W.recordItems(data).filter(i => i.scope === 'market').map(i => i.href), ['#markets/BTC', '#markets/ETH']);
});

test('missing account times are unavailable, and fixture records stay labelled', () => {
  const data = sample();
  delete data.desk.accounts.alpaca_strategy.asOf;
  const position = W.recordItems(data).find(i => i.scope === 'position' && i.label === 'SPY');
  assert.match(W.previewHtml(position), /Account read<\/dt><dd>Unavailable/);
  data.desk._fixture_detail = {};
  assert.match(W.recordItems(data).find(i => i.scope === 'position').basis, /^FIXTURE/);
});

test('sources separate last received time, snapshot, failure time and unknown timestamps', () => {
  const received = '2026-09-26T12:05:00Z', failedAt = '2026-09-26T12:10:00Z';
  const rows = W.sourceRows('research', sample(), {research: {failedAt}}, {research: received});
  assert.deepEqual(rows[0], {key: 'research', name: 'Research', endpoint: '/api/research', state: 'Read failed', snapshot: at, received, failedAt});
  assert.equal(W.sourceRows('research')[0].state, 'Not loaded');
  assert.match(W.sourceHtml(rows), /Response times do not establish source freshness/);
  assert.match(W.sourceHtml(rows), /data-retry="research"/);
  assert.match(W.sourceHtml(rows), new RegExp(`<dd>[^<]* · ${M.age(at, Date.parse(received))} old</dd>`));
  const execution = W.sourceRows('execution', {desk: {at}, fills: []}, {fills: {failedAt}});
  assert.equal(execution.find(r => r.name === 'Fill record').state, 'Read failed');
  assert.ok(W.sourceRows('system').some(r => r.name === 'Activity'));
  assert.ok(W.sourceRows('desk').some(r => r.name === 'Account pulse'));
});

test('record text is escaped, canonical IDs round-trip, and malformed bookmarks are safe', () => {
  const data = sample();
  data.desk.alphas[0].hypothesis = '<img src=x onerror=bad()>';
  assert.doesNotMatch(W.previewHtml(W.recordItems(data).find(i => i.scope === 'alpha')), /<img/);
  assert.match(W.previewHtml(W.recordItems(data).find(i => i.scope === 'alpha')), /&lt;img/);
  for (const hash of ['#desk/pos-alpaca-spy', '#research/sleeve%3Aetf-sma-trend', '#markets/events', '#research/etf-sma-trend', '#execution/okx']) {
    assert.deepEqual(W.parseRoute(hash), M.parseHash(hash));
  }
  assert.deepEqual(W.parseRoute('#book'), {page: 'desk', id: null});
  assert.deepEqual(W.parseRoute('#research/%E0%A4%A'), {page: 'research', id: null});
});

test('deep links reveal filtered records, while section links do not request chart entities', () => {
  assert.deepEqual({...{venue: 'okx', state: 'SHADOW'}, ...W.revealFilters('alpha', 'etf-sma-trend')}, {venue: 'all', state: 'all'});
  assert.equal(W.revealFilters('research', 'etf-sma-trend').stage, 'all');
  assert.equal(W.revealFilters('desk', 'pos-alpaca-spy').dgroup, 'venue');
  assert.deepEqual(W.revealFilters('alpha', null), {});
  assert.equal(W.isSectionTarget('markets', 'catalysts'), true);
  assert.equal(W.isSectionTarget('markets', 'BTC'), false);
  assert.equal(W.isSectionTarget('execution', 'fills'), true);
});

test('keyboard selection clamps safely for empty and populated result lists', () => {
  assert.equal(W.moveIndex(0, 'ArrowUp', 4), 0);
  assert.equal(W.moveIndex(3, 'ArrowDown', 4), 3);
  assert.equal(W.moveIndex(0, 'End', 4), 3);
  assert.equal(W.moveIndex(3, 'Home', 4), 0);
  assert.equal(W.moveIndex(0, 'End', 0), 0);
});

test('all destinations are real accessible links and the server staging injection anchor survives', () => {
  const nav = W.navigationHtml();
  for (const page of M.PAGES) assert.ok(nav.includes(`href="#${page.id}"`));
  assert.equal((nav.match(/<a /g) || []).length, 5);
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.ok(html.includes('<body class="v2">'));
  assert.match(html, /id="palette-input"[^>]*aria-label="Search records"/);
  assert.match(html, /id="palette-preview"/);
});

test('market disclosures retain explicit closed state and summary focus across a refresh', () => {
  let focused = null;
  const node = (key, open) => {
    const summary = {focus: () => { focused = key; }};
    return {dataset: {marketDisclosure: key}, open, querySelector: () => summary};
  };
  const before = [node('brief', true), node('specialist', false)];
  const root = nodes => ({querySelectorAll: () => nodes});
  const saved = W.captureDisclosures(root(before), before[0].querySelector());
  const after = [node('brief', false), node('specialist', true), node('new-input', false)];
  W.restoreDisclosures(root(after), saved);
  assert.deepEqual(after.map(n => n.open), [true, false, false]);
  assert.equal(focused, 'brief');
  // Navigation passes no captured state, so a new explicit deep-link keeps its authored open state.
  const linked = node('specialist', true);
  W.restoreDisclosures(root([linked]), null);
  assert.equal(linked.open, true);
});

test('Research refresh preserves nested disclosure state and the focused summary only', () => {
  let focused = null;
  const node = (key, open) => {
    const summary = {focus: opts => { focused = {key, opts}; }};
    return {dataset: {researchDisclosure: key}, open, querySelector: () => summary};
  };
  const root = nodes => ({querySelectorAll: selector => {
    assert.equal(selector, 'details[data-research-disclosure]');
    return nodes;
  }});
  const before = [node('saved', true), node('missing', true)];
  const state = W.captureDisclosures(root(before), before[1].querySelector(), 'research');
  const after = [node('saved', false), node('missing', false)];
  W.restoreDisclosures(root(after), state);
  assert.deepEqual(after.map(n => n.open), [true, true]);
  assert.deepEqual(focused, {key: 'missing', opts: {preventScroll: true}});
  // Closing either disclosure is also a deliberate state, not a default to reopen.
  before[1].open = false;
  focused = null;
  W.restoreDisclosures(root(after), W.captureDisclosures(root(before), {}, 'research'));
  assert.deepEqual(after.map(n => n.open), [true, false]);
  assert.equal(focused, null, 'unrelated active controls do not move focus to a summary');
  // A missing-field list may disappear after a more complete read.
  assert.doesNotThrow(() => W.restoreDisclosures(root([node('saved', false)]), state));
});

test('disclosure context isolates Research experiment/page navigation while preserving Markets identity', () => {
  const ui = {page: 'research', id: 'stale-route-id', open: {research: 'alpha'}, board: 'crypto'};
  const key = W.disclosureContext(ui).key;
  assert.equal(W.disclosureContext({...ui, id: 'changed-but-same-open-record'}).key, key);
  assert.notEqual(W.disclosureContext({...ui, open: {research: 'beta'}}).key, key);
  assert.notEqual(W.disclosureContext({...ui, open: {research: null}}).key, key);
  assert.equal(W.disclosureContext({...ui, page: 'desk'}), null);
  const market = {...ui, page: 'markets', id: 'BTC', open: {markets: 'BTC'}};
  assert.deepEqual(W.disclosureContext(market), {kind: 'market', key: JSON.stringify(['markets', 'BTC', 'crypto', 'BTC'])});
  assert.notEqual(W.disclosureContext(market).key, key);
  // Render passes null for new context; authored closed states remain untouched.
  const closed = {open: false};
  W.restoreDisclosures({querySelectorAll: () => [closed]}, null);
  assert.equal(closed.open, false);
});

test('Execution disclosures keep page-level choices across venue and evidence routes', () => {
  const ui = {page:'execution',id:null,open:{execution:null}};
  const context = W.disclosureContext(ui);
  assert.equal(context.kind,'execution');
  assert.deepEqual(W.disclosureContext({...ui,id:'decision-evidence',open:{execution:'kalshi'}}),context);
  let focused = null;
  const node = (key,open) => ({dataset:{executionDisclosure:key},open,querySelector:()=>({focus:()=>{focused=key;}})});
  const nodes = [node('decision-evidence',true),node('served-orders',false),node('plan-rationale',true)];
  const root = entries => ({querySelectorAll:selector=>selector==='details[data-execution-disclosure]'?entries:[]});
  const state = W.captureDisclosures(root(nodes),null,'execution');
  const after = [node('decision-evidence',false),node('served-orders',true),node('plan-rationale',false)];
  W.restoreDisclosures(root(after),state);
  assert.deepEqual(after.map(n=>n.open),[true,false,true]);
  assert.equal(focused,null);
  for (const id of ['working','fills','probes','decision-evidence']) assert.equal(W.isSectionTarget('execution',id),true);
  for (const [kind,id] of [['decision','dt-inspect'],['order','o-served-e1']]) {
    assert.deepEqual(W.parseEvidenceRoute('execution',`${kind}:${id}`),{kind,id});
  }
});


test('keyboard rows skip hidden groups and closed details while the disclosure summary stays reachable', () => {
  const row = parentElement => ({parentElement, getClientRects: () => [1]});
  assert.equal(W.visibleRow(row(null)), true);
  assert.equal(W.visibleRow(row({hidden: true})), false);
  assert.equal(W.visibleRow(row({getAttribute: () => 'true'})), false);
  const detail = {tagName: 'DETAILS', open: false, querySelector: () => ({contains: node => node === summary})};
  const child = row(detail), summary = row(detail);
  assert.equal(W.visibleRow(child), false); assert.equal(W.visibleRow(summary), true);
  detail.open = true; assert.equal(W.visibleRow(child), true);
  assert.equal(W.visibleRow({...row(null), getClientRects: () => []}), false);
});

test('a position whose owners have no served strategy record still names them, like the Desk', () => {
  const data = sample(); data.desk.alphas = [];
  data.desk.accounts.positions_index[0].owners = ['etf-sma-trend', 'etf-tsmom-ls'];
  const position = W.recordItems(data).find(i => i.scope === 'position' && i.label === 'SPY');
  assert.match(position.description, /(^|\. )Owned by ETF trend, ETF momentum L\/S; strategy records not loaded\.$/);
  assert.equal(W.searchRecords(W.recordItems(data), 'momentum', 'position')[0]?.label, 'SPY');
  data.desk.accounts.positions_index[0].owners = [];
  assert.match(W.recordItems(data).find(i => i.label === 'SPY').description, /(^|\. )Strategy ownership unavailable in this record\.$/);
});

test('a position record leads with the holding: side, size, last price and open profit', () => {
  const data = sample(); Object.assign(data.desk.accounts.positions_index[0], {qty: 12, side: 'long', current_price: 773.99, unrealized_pl: 54.71});
  const position = W.recordItems(data).find(i => i.scope === 'position' && i.label === 'SPY');
  assert.match(position.description, /^Long 12 at 773\.99 · open \+\$54\.71\. /);
});
