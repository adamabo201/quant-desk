import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {scopedFills, scopedOrders, loadPositionEvidence, positionIdeas, ideaLevels, chartFactsMarkup, referenceLines, tradeMarkers, kalshiFillMarkers, accountEvidenceUnavailable, chartPlanContext, plannedSession} from './charts.js';
import * as W from './workspace.js';
import * as RealM from './v2-model.js';
import {ideaDistances, ideaThesis} from './ai-position.js';

const now = Date.parse('2026-10-08T16:00:00Z');
const scope = {symbol: 'SPY', venue: 'alpaca', account: 'alpaca:strategy', since: '2025-10-08T16:00:00Z', now};
const fill = extra => ({symbol: 'SPY', venue: 'alpaca', account: 'alpaca:strategy', side: 'buy', qty: 2, price: 100, at: '2026-10-08T15:00:00Z', ...extra});
const source = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');

test('symbol fills require actual account and venue, validate execution fields, and preserve partial coverage', () => {
  const result = scopedFills({at: '2026-10-08T16:00:00Z', more: true, items: [fill({}), fill({side: 'sell_short', at: '2026-10-07T15:00:00Z'}),
    fill({account: 'alpaca:explore'}), fill({venue: 'bybit'}), fill({symbol: 'SPYG'}), fill({account: null}), fill({price: null}), fill({side: 'unknown'}), fill({at: 'bad'})]}, scope);
  assert.equal(result.fills.length, 2);
  assert.deepEqual(result.fills.map(f => f.side), ['sell', 'buy']);
  assert.equal(result.fillsState, 'partial');
  assert.equal(result.fillsUnknown, true);
  assert.equal(scopedFills({items: [fill({side: 'buy_to_cover'})]}, scope).fills[0].side, 'buy');
  for (const body of [null, {}, {items: [], stale: true}, {items: [], error: 'offline'}]) assert.throws(() => scopedFills(body, scope));
});

test('drawer requests bounded symbol history without overwriting a page list; failures and unknown accounts stay unknown', async () => {
  const urls = [];
  const loaded = await loadPositionEvidence(async url => { urls.push(url); if (url.includes('kind=fills')) throw Error('offline'); return {items: []}; }, scope);
  const query = new URL(urls[0], 'https://desk.test').searchParams;
  assert.equal(query.get('symbol'), 'SPY'); assert.equal(Date.parse(query.get('since')), Date.parse(scope.since)); assert.equal(query.get('limit'), '200');
  assert.equal(loaded.fillsState, 'failed'); assert.equal(loaded.ordersState, 'sample');
  assert.match(chartFactsMarkup({kind: 'alpaca'}, loaded), /Fills: read failed; evidence unknown/);
  assert.doesNotMatch(chartFactsMarkup({kind: 'alpaca'}, loaded), /No matching account fills/);
  const unknown = await loadPositionEvidence(() => { throw Error('must not fetch'); }, {...scope, accountFailed: true});
  assert.equal(unknown.fillsState, 'unknown'); assert.equal(unknown.ordersState, 'unknown');
  const empty = scopedFills({items: []}, scope);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, {...empty, ordersState: 'unknown'}), /No matching account fills in the returned sample/);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, {...empty, ordersState: 'unknown'}), /Source freshness unknown/);
});

test('strategy orders use endpoint provenance, reject foreign identity and never turn absent prices into zero lines', () => {
  const order = extra => ({symbol: 'SPY', side: 'sell', status: 'new', type: 'stop_limit', ...extra});
  const result = scopedOrders({items: [order({limit_price: '101', stop_price: 99}), order({limit_price: null, stop_price: ''}),
    order({account: 'alpaca:explore', limit_price: 40}), order({symbol: 'SPYG', stop_price: 40}), order({status: 'filled'}), order({side: 'unknown'})]}, scope);
  assert.equal(result.open.length, 2); assert.equal(result.orderPricesUnknown, true);
  assert.deepEqual(referenceLines({kind: 'alpaca'}, result).map(line => [line.price, line.title]), [[101, 'SELL LMT'], [99, 'SELL STOP']]);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, result), /complete open-order coverage unknown/);
  assert.throws(() => scopedOrders({items: []}, {...scope, account: 'alpaca:explore'}));
});

test('Kalshi ledger fills retain YES-book direction and price; side-relative resting limits flip only for the chart', () => {
  const result = scopedFills({items: [fill({venue: 'kalshi', account: 'kalshi:demo', price: .3, side: 'sell'})]}, {...scope, venue: 'kalshi', account: 'kalshi:demo'});
  assert.equal(result.fills[0].text, 'SELL YES'); assert.equal(result.fills[0].price, .3);
  assert.deepEqual(referenceLines({kind: 'kalshi'}, {open: [{side: 'YES', price: .3}, {side: 'NO', price: .4}, {side: 'YES', price: null}]}, 'no').map(line => line.price), [.7, .4]);
});

test('AI cards use the saved held record, reject proposed/wrong-side/wrong-venue ideas, and escape unsafe links', () => {
  const held = {symbol: 'SPY', venue: 'alpaca', side: 'long', status: 'open', entry_price: 100, stop_pct: 5, target_pct: 10,
    conviction: 'high', thesis: 'Saved thesis <script>', bear_case: 'Bear case', risk_check: {verdict: 'approve', reason: 'Bounded'},
    invalidation: 'Trend breaks', entered_at: '2026-10-08T15:00:00Z', horizon_days: 5,
    sources: ['https://example.com/report?a=1&b=2', 'javascript:alert(1)', 'https://user:password@example.com/', '//example.com']};
  const desk = {accounts: {ai_ideas: {ideas: {held, pending: {...held, status: 'pending'}, closed: {...held, status: 'closed'},
    short: {...held, side: 'short'}, unknown: {...held, venue: null}, crypto: {...held, venue: 'okx'}}}},
    analyst: {ideas: {items: [{...held, thesis: 'Latest unrelated proposal'}]}}};
  const ideas = positionIdeas(desk, 'SPY', ['ai-ideas', 'trend'], 'long');
  assert.deepEqual(ideas.map(i => i.id), ['held']); assert.deepEqual(positionIdeas(desk, 'SPY', ['trend'], 'long'), []);
  assert.deepEqual(ideaLevels(ideas[0]), {stop: 95, target: 110.00000000000001});
  const html = chartFactsMarkup({kind: 'alpaca'}, {ideas, ideasExpected: true});
  for (const text of ['AI · unproven · paper', 'Conviction', 'Stop', 'Target', 'Planned exit', '13 Oct, 18:00 IL', 'Bear case', 'AI self-check: approve', 'Invalidation', 'Saved thesis &lt;script&gt;']) assert.ok(html.includes(text), text);
  assert.doesNotMatch(html, /IL IL/);
  assert.match(html, /href="https:\/\/example.com\/report\?a=1&amp;b=2"/);
  assert.doesNotMatch(html, /javascript:|user:password|Latest unrelated|<script>/);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, {ideasExpected: true}), /Held idea details unknown/);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, {ideas: [{id: 'x', status: 'open'}]}), /Invalidation \(manual\)<\/b>Unknown/);
});

test('AI booked matching requires structured ownership and side, preserves book IDs and scopes symbol aliases', () => {
  const idea = {id: 'embedded-id', symbol: 'BTC/USD', venue: 'alpaca', side: 'long', status: 'open', entry_price: 100};
  const d = {accounts: {ai_ideas: {ideas: {first: idea, second: {...idea}}}}};
  assert.deepEqual(positionIdeas(d, 'BTCUSD', ['ai-ideas'], 'long', 'crypto').map(i => i.id), ['first', 'second']);
  for (const [symbol, owners, side, cls] of [['BTCUSD', ['ai-ideas'], 'long', 'us_equity'],
    ['BTC-USD', ['ai-ideas'], 'long', 'crypto'], ['BTCUSD', 'ai-ideas', 'long', 'crypto'],
    ['BTCUSD', ['ai-ideas'], null, 'crypto'], ['BTCUSD', ['ai-ideas'], 'buy', 'crypto']]) {
    assert.deepEqual(positionIdeas(d, symbol, owners, side, cls), []);
  }
  d.accounts.ai_ideas.ideas = [idea];
  assert.deepEqual(positionIdeas(d, 'BTCUSD', ['ai-ideas'], 'long', 'crypto'), []);
  for (const patch of [{entry_price: null}, {entry_price: Infinity}, {entry_price: 0}]) assert.deepEqual(ideaLevels({...idea, ...patch}), {});
  assert.deepEqual(ideaLevels({...idea, stop_pct: 200, target_pct: Infinity}), {stop: null, target: null});
});

test('markers stay within real candle intervals and do not infer an exit from today’s held side', () => {
  const markers = tradeMarkers([{t: 110, side: 'sell'}, {t: 170, side: 'buy'}, {t: 250, side: 'buy'}, {t: 280, side: 'buy'}], [100, 200], {labelExits: false, interval: 60});
  assert.deepEqual(markers.map(m => [m.time, m.text]), [[100, 'SELL'], [200, 'BUY']]);
});

test('Desk and System use independent source payloads; every activity page excludes scans and JSON revalidates', async () => {
  const calls = [], env = {ui: {page: 'desk', account: 'alpaca'}, data: {}, load: (key, url) => calls.push([key, url]),
    loadActivity() {}, loadList() {}, renderWhenIdle() {}, equityOf() {}, Date, pending: new Set(), M: {NOW: () => now}, lastOk: {}};
  runInNewContext(source.slice(source.indexOf('function feeds() {'), source.indexOf('\nfunction loadList(')) + '\nfeeds();', env);
  assert.deepEqual(calls, [['sources', '/api/system?view=sources']]);
  env.ui.page = 'system'; runInNewContext('feeds();', env);
  assert.deepEqual(calls.at(-1), ['system', '/api/system']);
  // An open page reads its payload again: a fresh read is kept, an old one is not (System froze on 2026-11-03).
  const reads = () => calls.filter(([key]) => key === 'system').length, before = reads();
  env.data.system = {}; env.lastOk.system = new Date().toISOString(); runInNewContext('pageFeeds();', env);
  assert.equal(reads(), before);
  env.lastOk.system = new Date(Date.now() - 60000).toISOString(); runInNewContext('pageFeeds();', env);
  assert.equal(reads(), before + 1);
  assert.match(source.slice(source.indexOf('deskPoll = setInterval'), source.indexOf('}, cadence);')), /pageFeeds\(\)/);
  const activityUrls = []; env.get = async url => { activityUrls.push(url); return {items: [{at: '2026-10-08T15:00:00Z'}], more: activityUrls.length < 2}; };
  runInNewContext(source.slice(source.indexOf('async function activityDay('), source.indexOf('\n// ---------------------------------------------------------------- command bar')) + '\nresult = activityDay();', env);
  await env.result; assert.equal(activityUrls.length, 2);
  for (const url of activityUrls) assert.equal(new URL(url, 'https://desk.test').searchParams.get('exclude'), 'scan');
  env.sessionAccess = {json: (url, opts) => { assert.equal(opts.cache, 'no-cache'); return {}; }};
  runInNewContext(source.slice(source.indexOf('async function get(url)'), source.indexOf('\nfunction renderSessionEnded')) + '\nresult = get("/api/desk");', env);
  await env.result;
});

test('only primary failures become page banners; named secondary failures remain source evidence', () => {
  const rows = W.sourceRows('desk', {}, {desk: {}, pulse: {}, sources: {}, fills: {}, activity: {}});
  assert.deepEqual(W.primarySourceFailures('desk', rows).map(row => row.key), ['desk', 'pulse']);
  assert.match(W.sourceHtml(rows), /System sources<\/b><span[^>]*>Read failed/);
  assert.match(W.sourceHtml(rows), /Fill record<\/b><span[^>]*>Read failed/);
  assert.equal(W.sourceRows('desk').find(row => row.key === 'sources').endpoint, '/api/system?view=sources');
  assert.equal(W.sourceRows('system').find(row => row.key === 'system').endpoint, '/api/system');
});


test('Kalshi end-period buckets preserve the first interval, exact boundary and gaps', () => {
  const markers = kalshiFillMarkers([{t: 70, side: 'buy'}, {t: 120, side: 'sell'}, {t: 150, side: 'buy'},
    {t: 250, side: 'buy'}, {t: 310, side: 'sell'}, {t: 360, side: 'buy'}], [120, 180, 360], 60);
  assert.deepEqual(markers.map(marker => marker.time), [120, 180, 180, 360]);
  assert.deepEqual(kalshiFillMarkers([{t: 150, side: 'buy'}], [180], NaN), []);
});

test('known newer account-job failure blocks retained orders until a newer good account read', async () => {
  const account = {asOf: '2026-10-08T15:00:00Z', status: 'current'};
  assert.equal(accountEvidenceUnavailable(account, {error: 'offline', failed_at: '2026-10-08T15:01:00Z'}), true);
  assert.equal(accountEvidenceUnavailable(account, {error: 'offline'}), true);
  assert.equal(accountEvidenceUnavailable(account, {error: 'offline', failed_at: account.asOf}), true);
  assert.equal(accountEvidenceUnavailable(account, {error: 'offline', failed_at: '2026-10-08T14:59:00Z'}), false);
  assert.equal(accountEvidenceUnavailable({status: 'current'}, {}), true);
  assert.equal(accountEvidenceUnavailable(null, {}), true);
  const result = await loadPositionEvidence(() => { throw Error('retained order endpoint must not be read'); },
    {...scope, accountFailed: accountEvidenceUnavailable(account, {error: 'offline'})});
  assert.equal(result.ordersState, 'unknown');
});

test('only explicitly scoped Alpaca crypto gets the broker slash alias, preserving account isolation', () => {
  const crypto = {...scope, symbol: 'BTCUSD', cls: 'crypto'};
  const result = scopedFills({items: [fill({symbol: 'BTC/USD'}), fill({symbol: 'BTC/USD', account: 'alpaca:explore'}),
    fill({symbol: 'BTC/USD', venue: 'bybit'}), fill({symbol: 'BTC-USD'})]}, crypto);
  assert.equal(result.fills.length, 1);
  assert.equal(scopedOrders({items: [{symbol: 'BTC/USD', status: 'new', side: 'buy'}]}, crypto).open.length, 1);
  assert.equal(scopedFills({items: [fill({symbol: 'BTC/USD'})]}, {...crypto, cls: 'us_equity'}).fills.length, 0);
  assert.equal(scopedFills({items: [fill({symbol: 'BTC/USD', venue: 'kalshi', account: 'kalshi:demo'})]},
    {...crypto, venue: 'kalshi', account: 'kalshi:demo'}).fills.length, 0);
});

test('malformed huge AI horizon stays unknown without preventing drawer evidence', () => {
  const html = chartFactsMarkup({kind: 'alpaca'}, {ideas: [{id: 'x', entered_at: '2026-10-08T15:00:00Z', horizon_days: 1e300}]});
  assert.match(html, /Saved planned exit<\/dt><dd class="">Unknown/);
  assert.match(html, /status unknown/);
  assert.doesNotMatch(html, /exiting idea/);
  assert.doesNotMatch(html, /<time datetime=/);
});

test('AI planned exit keeps the exact supplied deadline inspectable beside its local-time label', () => {
  const html = chartFactsMarkup({kind: 'alpaca'}, {ideas: [{id: 'held', flatten_by: '2026-10-08T19:50:00Z'}]});
  assert.match(html, /<time datetime="2026-10-08T19:50:00\.000Z" title="2026-10-08T19:50:00Z">08 Oct, 22:50 IL<\/time>/);
  assert.doesNotMatch(html, /IL IL/);
});

test('each active sleeve has its own line; empty lists and blocked stops never restore legacy sl', () => {
  const position = {sl: 99999, target: 5711, review: 'on target', stop_state: 'through', asset_class: 'crypto',
    stops: [{sleeve: 'crypto-trend', level: 79379.4, trigger: 'intraday', share_usd: 5045.53},
      {sleeve: 'crypto-trend-basket', level: 81854.85, trigger: 'daily_close', share_usd: 665.29},
      {sleeve: 'killed', level: 99000, trigger: 'intraday', blocked: true}]};
  assert.deepEqual(referenceLines({kind: 'alpaca'}, {position}).map(line => [line.price, line.title]),
    [[79379.4, 'STOP BTC/ETH trend · 1m'], [81854.85, 'STOP basket · daily close']]);
  const html = chartFactsMarkup({kind: 'alpaca'}, {position});
  assert.match(html, /Target size<\/dt><dd class="">\$5,711\.00 \(on target\)/);
  assert.ok(html.indexOf('Stop state') < html.indexOf('Target size'));
  assert.match(html, /BTC\/ETH trend/); assert.match(html, /basket/);
  assert.doesNotMatch(html, /99,999|killed|>Check</);
  for (const stops of [[], [{sleeve: 'blocked', level: 99000, blocked: true}]]) {
    assert.deepEqual(referenceLines({kind: 'alpaca'}, {position: {...position, stops}}), []);
    assert.match(chartFactsMarkup({kind: 'alpaca'}, {position: {...position, stops}}), /No active strategy stop served/);
  }
  const unknown = {stops: [{sleeve: 'custom', level: 20, rule: 'a stop rule with no trigger'}]};
  assert.match(referenceLines({kind: 'alpaca'}, {position: unknown})[0].title, /trigger unknown/);
  assert.deepEqual(referenceLines({kind: 'alpaca'}, {position: {sl: 20}}).map(line => line.price), [20]);
});

test('AI status leads with directional distance and a manual invalidation gap, then discloses saved reasoning', () => {
  const idea = {id: 'short', symbol: 'BMY', side: 'short', status: 'open', entry_price: 100, stop_pct: 5, target_pct: 10,
    conviction: .2, thesis: 'One clear thesis. More supporting detail.', invalidation: 'A close above $101.',
    risk_check: {verdict: 'approve'}, entered_at: '2026-10-08T15:00:00Z', horizon_days: 5};
  const position = {symbol: 'BMY', owners: ['ai-ideas'], side: 'short', qty: 34, current_price: 100, unrealized_pl: 20};
  const html = chartFactsMarkup({kind: 'alpaca'}, {position, ideas: [idea]});
  assert.match(html, /data-idea-status>SHORT 34 sh · open · P&amp;L \+\$20\.00 · 5\.0% to stop · 10\.0% to target · invalidation distance unknown \(manual\) · exit/);
  assert.match(html, /low \(0.2 of 1\)/); assert.match(html, /AI self-check: approve/);
  assert.ok(html.indexOf('data-idea-status') < html.indexOf('One clear thesis.'));
  assert.ok(html.indexOf('One clear thesis.') < html.indexOf('<details data-idea-reasoning'));
  assert.ok(html.indexOf('<details data-idea-reasoning') < html.indexOf('More supporting detail.'));
  assert.ok(html.indexOf('</details>') < html.indexOf('not an execution approval'));
  assert.equal(ideaDistances({...idea, side: 'long'}, 100).stop, 5);
  assert.ok(ideaDistances(idea, 110).stop < 0); assert.ok(ideaDistances(idea, 80).target < 0);
  assert.deepEqual(ideaDistances(idea, null), {});
  assert.deepEqual(ideaThesis('U.S. forecasts improved. More here.'), {lead: 'U.S. forecasts improved.', rest: 'More here.'});
  for (const context of [{position: {...position, owners: ['ai-ideas', 'other']}, ideas: [idea]},
    {position, ideas: [idea, {...idea, id: 'second'}]}, {position, ideas: [{...idea, side: 'long'}]}]) {
    assert.match(chartFactsMarkup({kind: 'alpaca'}, context), /quantity unknown · open · P&amp;L unknown · stop distance unknown/);
  }
});

test('drawer caller keeps full broker price priority and index risk facts without choosing a first ambiguous idea', () => {
  const caller = source.slice(source.indexOf('function openPosition(key) {'), source.indexOf('\nfunction openMarketRow('));
  const idea = {symbol: 'SPY', venue: 'alpaca', side: 'long', status: 'open', entry_price: 100, stop_pct: 5};
  const desk = {accounts: {positions_index: [{symbol: 'SPY', sl: 80, stops: [], stop_state: null}],
    alpaca_positions: [{symbol: 'SPY', sl: 90, avg_entry_price: 100}], ai_ideas: {ideas: {one: idea, two: {...idea}}}}};
  let opened;
  const env = {data: {desk}, chartPositionKey: null, renderPositionContext() {}, positionIdeas, ideaLevels, chartPlanContext, accountEvidenceUnavailable, failures: {},
    chartSymbol: symbol => symbol, openChart: (target, context) => { opened = {target, context}; },
    M: {...RealM, allPositions: () => [{venue: 'alpaca', symbol: 'SPY', owners: ['ai-ideas'], side: 'long'}],
      analystReview: () => null, aiOnly: () => true}};
  runInNewContext(caller + '\nopenPosition("alpaca|SPY");', env);
  assert.equal(opened.context.position.sl, 90);
  assert.deepEqual(opened.context.position.stops, []);
  assert.equal(opened.context.ideas.length, 2);
  assert.deepEqual(referenceLines(opened.target, opened.context).map(line => line.title), ['ENTRY']);
  delete desk.accounts.positions_index[0].stops;
  runInNewContext(caller + '\nopenPosition("alpaca|SPY");', env);
  assert.equal(referenceLines(opened.target, opened.context).find(line => line.title === 'STOP').price, 90);
});

test('Desk list caller applies bounded since requests to both order kinds and preserves generic fills loading', async () => {
  const calls = [], results = [];
  const env = {W, M: {NOW: () => now}, get: async url => { calls.push(url); return {items: []}; }, render() {}, renderWhenIdle() {},
    load: async (key, url, after, transform, request) => results.push([key, transform(await request(url))])};
  runInNewContext(source.slice(source.indexOf('function loadList('), source.indexOf('\nasync function loadActivity'))
    + '\nresult = Promise.all([loadList("orders", "orders", 100), loadList("korders", "kalshi_orders", 200), loadList("fills", "fills", 100)]);', env);
  await env.result;
  assert.equal(results.length, 3);
  for (const [index, kind, limit] of [[0, 'orders', '100'], [1, 'kalshi_orders', '200']]) {
    const q = new URL(calls[index], 'https://desk.test').searchParams;
    assert.equal(q.get('kind'), kind); assert.equal(q.get('limit'), limit); assert.equal(q.get('since'), '2026-10-07T21:00:00.000Z');
  }
  assert.equal(new URL(calls[2], 'https://desk.test').searchParams.has('since'), false);
});

test('selecting a cited demo position does not grant it a chart or open a same-symbol Alpaca chart', () => {
  const onKey = source.slice(source.indexOf('function onKey(e) {'), source.indexOf('\nfunction onClick(e)'));
  const chartable = {id: 'alpaca-btc', dataset: {id: 'BTC', pos: 'alpaca|BTC', positionKey: 'alpaca|BTC'}};
  const demo = {id: 'okx-btc', dataset: {id: 'BTC', positionKey: 'okx|BTC'}};
  const opened = [], toggled = [];
  const env = {sessionAccess: {ended: false}, notifications: null, chartIsOpen: () => false, Motion: {sheetOpen: () => false, popoverOpen: () => false},
    $: () => ({hidden: true, open: false}), M: {keyAction: () => ({type: 'open'})},
    ui: {page: 'desk', cursor: {desk: demo.id}, sel: {desk: 'BTC'}, open: {}},
    rows: () => [chartable, demo], cursorId: row => row.id, rowId: row => row.dataset.id,
    openPosition: key => opened.push(key), toggle: key => toggled.push(key)};
  runInNewContext(onKey + '\nonKey({key: "Enter", target: {closest: () => null}, preventDefault() {}});', env);
  assert.deepEqual(opened, []);
  assert.deepEqual(toggled, ['BTC']);
  env.ui.cursor.desk = chartable.id;
  runInNewContext(onKey + '\nonKey({key: "Enter", target: {closest: () => null}, preventDefault() {}});', env);
  assert.deepEqual(opened, ['alpaca|BTC']);
});

test('actual click dispatch preserves native position disclosures and controls, row charts and explicit destinations', () => {
  const onClick = source.slice(source.indexOf('function onClick(e) {'), source.indexOf('\nfunction tick()'));
  const element = (selectors, parent = null, extra = {}) => ({...extra,
    closest(selector) { return selector.split(',').some(part => selectors.includes(part.trim())) ? this : parent?.closest(selector) || null; }});
  const row = element(['[data-pos]', 'tr.row', 'tr.row[data-id]'], null, {dataset: {pos: 'alpaca|BTCUSD', id: 'BTCUSD'}});
  const details = element(['details'], row), summary = element(['summary'], details);
  const opened = [], destinations = [], instruments = [];
  const env = {sessionAccess: {ended: false}, $: () => ({open: false}), M: {PAGES: [], LEGACY_PAGES: {}},
    navigationRouteHref: () => true, openPosition: key => opened.push(key), go: href => destinations.push(href),
    openMarketInstrument: symbol => instruments.push(symbol)};
  const dispatch = target => {
    let prevented = 0;
    env.event = {target, preventDefault() { prevented++; }};
    runInNewContext(onClick + '\nonClick(event);', env);
    return prevented;
  };
  for (const target of [summary, element(['span'], summary), element(['p'], details),
    ...['button', 'input', 'select', 'textarea', 'label', '[contenteditable="true"]'].map(tag => element([tag], row))]) {
    assert.equal(dispatch(target), 0, 'native default is not cancelled');
    assert.deepEqual(opened, [], 'native interaction does not open a chart');
  }
  assert.equal(dispatch(element(['td'], row)), 1);
  assert.deepEqual(opened, ['alpaca|BTCUSD']);
  const link = element(['a', 'a[href]', 'a[href^="#"]'], details, {getAttribute: () => '#research/sleeve%3Acrypto-trend', hasAttribute: () => false});
  assert.equal(dispatch(link), 1);
  assert.deepEqual(destinations, ['#research/sleeve%3Acrypto-trend']);
  const instrument = element(['button', '[data-instrument-chart]'], details, {dataset: {instrumentChart: 'BTC/USD'}});
  assert.equal(dispatch(instrument), 1);
  assert.deepEqual(instruments, ['BTC/USD']);
  assert.deepEqual(opened, ['alpaca|BTCUSD']);
});

test('keyboard Enter on a position summary remains native instead of opening the selected chart', () => {
  const onKey = source.slice(source.indexOf('function onKey(e) {'), source.indexOf('\nfunction onClick(e)'));
  let prevented = 0, opened = 0;
  const env = {sessionAccess: {ended: false}, notifications: null, chartIsOpen: () => false, Motion: {sheetOpen: () => false, popoverOpen: () => false},
    $: () => ({hidden: true, open: false}), M: {keyAction: () => ({type: 'open'})},
    ui: {page: 'desk', sel: {desk: 'BTCUSD'}, open: {}}, openPosition() { opened++; },
    event: {key: 'Enter', target: {closest: selector => selector.split(',').some(part => part.trim() === 'summary') ? {} : null},
      preventDefault() { prevented++; }}};
  runInNewContext(onKey + '\nonKey(event);', env);
  assert.equal(prevented, 0); assert.equal(opened, 0);
});

test('AI stop draws once with trader-pass timing, with a narrow legacy fallback and no retired stops', () => {
  const position = {symbol: 'BMY', owners: ['ai-ideas'], side: 'short', stops: [], sl: 999};
  const idea = {symbol: 'BMY', venue: 'alpaca', side: 'short', status: 'open', entry_price: 58.58, stop_pct: 6};
  const ctx = {position, ideas: [idea], aiStopFallbackAllowed: true};
  assert.deepEqual(referenceLines({kind: 'alpaca'}, ctx).map(l => [l.price, l.title]), [[62.0948, 'STOP AI · 6%']]);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, ctx), /STOP AI · 6%.*trader pass · US hours/s);
  assert.doesNotMatch(chartFactsMarkup({kind: 'alpaca'}, ctx), /No active strategy stop served/);
  position.stops = [{sleeve: 'ai-ideas', level: 62.1, trigger: 'trader_pass', rule: 'AI idea stop 6%, checked each trader pass in US hours'}];
  assert.deepEqual(referenceLines({kind: 'alpaca'}, ctx).map(l => l.price), [62.1]);
  position.stops[0].blocked = true;
  assert.deepEqual(referenceLines({kind: 'alpaca'}, ctx), []);
  position.stops = [];
  for (const bad of [{...ctx, aiStopFallbackAllowed: false}, {...ctx, accountFailed: true}, {...ctx, ideas: [idea, idea]},
    {...ctx, position: {...position, owners: ['ai-ideas', 'other']}}, {...ctx, ideas: [{...idea, side: 'long'}]},
    {...ctx, ideas: [{...idea, venue: 'okx'}]}, ...['exiting', 'pending', 'closed', undefined].map(status => ({...ctx, ideas:[{...idea, status}]})), {...ctx, ideas: [{...idea, symbol: 'SPY'}]}]) {
    assert.deepEqual(referenceLines({kind: 'alpaca'}, bad), []);
  }
  const exiting = chartFactsMarkup({kind:'alpaca'}, {...ctx, ideas:[{...idea, status:'exiting'}]});
  assert.match(exiting, /No active strategy stop served/);
  assert.doesNotMatch(exiting, /STOP AI/);
  assert.match(exiting, /Saved stop.*62\.09/s);
  assert.match(exiting, /record does not establish active protection/);
});

test('ETF rule levels use owned sleeve inputs and the served future session; incomplete bars stay provisional', () => {
  const desk = {plan: {ok_at: '2026-10-08T14:00:00Z', value: {session_at: '2026-10-09T10:00:00-04:00', bar: {complete: false, closes_at: '2026-10-08T20:00:00Z'},
    orders: [{symbol: 'VNQ', side: 'sell', qty: '18', sleeves: [{name: 'etf-tsmom-ls'}]}, {symbol: 'SPY', side: 'buy', qty: '3'}], sleeves: {
      'etf-sma-trend': {explain: {VNQ: {sma: 94.0593, sma_window: 150, exit_below: 92.1781}}},
      'etf-tsmom-ls': {explain: {VNQ: {close: 88.36, momentum: -.02, lookback: 126}}}}}},
    alphas: [{id: 'etf-sma-trend', leanings: [{asset: 'VNQ', next_rebalance: '2026-10-14'}]}]};
  const ctx = chartPlanContext(desk, {kind: 'alpaca', symbol: 'VNQ', cls: 'us_equity'}, ['etf-sma-trend', 'etf-tsmom-ls']);
  assert.deepEqual(ctx.rules.map(r => r.title), ['150d SMA', 'Sell level · 2% below 150d avg', '0 momentum · 126d (derived ≈)']);
  assert.equal(ctx.rules[2].price, 88.36 / .98);
  assert.equal(ctx.nextSession.label, 'SELL 18'); assert.equal(ctx.nextSession.state, 'provisional');
  assert.match(chartFactsMarkup({kind: 'alpaca'}, ctx, now), /SELL 18 · provisional · 09 Oct, 17:00 IL/);
  assert.equal(plannedSession(ctx, Date.parse('2026-10-09T14:00:00Z')), null);
  assert.deepEqual(chartPlanContext(desk, {symbol: 'VNQ'}, []).rules, []);
  desk.plan.error = 'failed'; assert.equal(chartPlanContext(desk, {symbol: 'VNQ'}, ['etf-sma-trend']).planUnavailable, true);
  assert.deepEqual(chartPlanContext({}, {symbol: 'VNQ'}), {planUnavailable: true});
});

function deskReader(request, now) {
  const env = {request, now};
  runInNewContext(source.slice(source.indexOf('function createDeskReader('), source.indexOf('// END desk-reader helpers.')) + '\nreader = createDeskReader(request, now);', env);
  return env.reader;
}
test('core polling falls back only for unsupported views and uses the same path for retry, initial and interval reads', async () => {
  const calls = [], reader = deskReader(async url => { calls.push(url); if (url.includes('?')) throw Object.assign(Error('old server'), {status: 400, code: 'bad_view'}); return {at: 'old'}; });
  await reader.core(); await reader.core();
  assert.deepEqual(calls, ['/api/desk?view=core', '/api/desk', '/api/desk']);
  for (const error of [Object.assign(Error('failed'), {status: 500}), Object.assign(Error('auth'), {status: 401}), Object.assign(Error('bad query'), {status: 400, code: 'invalid_payload'}), Error('offline')]) {
    const urls = [], failed = deskReader(async url => { urls.push(url); throw error; });
    await assert.rejects(() => failed.core()); assert.deepEqual(urls, ['/api/desk?view=core']);
  }
  assert.match(source, /deskRetry = setTimeout\(\(\) => \{ deskRetry = null; loadDesk\(\)/);
  assert.match(source, /Promise\.all\(\[loadDesk\(\(\) => \{\}\)/);
  assert.match(source, /else if \(key === 'desk'\) loadDesk\(\)/);
  assert.match(source, /deskPoll = setInterval\(\(\) => .*loadDesk\(renderWhenIdle\)/);
});
test('alpha lines are fetched once, survive core polls, and a late full response never replaces current account facts', async () => {
  const calls = []; let resolveFull;
  const reader = deskReader(async url => { calls.push(url); return url.includes('?') ? {at: 'core', accounts: {fresh: true}, intel: {news: 'current'}, alphas: [{id: 'a', forward: {series: [1], series_n: 3}}]}
    : new Promise(resolve => { resolveFull = resolve; }); });
  let body = await reader.core(); assert.equal(calls.length, 1);
  const full = reader.full(); assert.equal(reader.full(), full);
  body = await reader.core(); resolveFull({at: 'full', accounts: {fresh: false}, alphas: [{id: 'a', forward: {series: [1, 2, 3]}}]}); await full;
  body = reader.decorate(body);
  assert.equal(body.accounts.fresh, true); assert.deepEqual(body.alphas[0].forward.series, [1, 2, 3]); assert.equal(reader.context.at, 'full');
  assert.deepEqual((await reader.core()).alphas[0].forward.series, [1, 2, 3]); await reader.full();
  assert.equal(calls.filter(url => url === '/api/desk').length, 1);
  assert.doesNotMatch(source, /refreshMarketContext|loadMarketContext|big_names/);  // More context reads only the 30 s poll's body
});
test('a thinned core alpha takes back its full chart lines from a full read and keeps every core field', async () => {
  const thin = {id: 'crypto_fair', forward: {pnl: 9, series: [['t0', 0], ['t9', 9]], series_n: 10}, forward_fill: {status: 'reconciled', series: [['t0', 0]]}, divergence: {latest: 0.1}, backtest: {sharpe: 1}};
  const whole = {id: 'crypto_fair', forward: {pnl: 8, series: Array.from({length: 10}, (_, i) => [`t${i}`, i])}, forward_fill: {status: 'old', model_nav: [['t0', 1]]},
    divergence: {latest: 0.2, series: [['t0', 0.2]]}, backtest: {expected: [['t0', 0]]}};
  const urls = [];
  const reader = deskReader(async url => { urls.push(url); return url.includes('?') ? {at: 'core', intel: {at: 'i1'}, alphas: [thin, {id: 'other', forward: {series: []}}]}
    : {at: 'full', intel: {at: 'i1'}, alphas: [whole]}; }, () => 0);
  let body = await reader.core();
  assert.equal(body.alphas[0].forward.series.length, 2);
  await reader.full(); body = reader.decorate(body);
  const a = JSON.parse(JSON.stringify(body.alphas[0]));
  assert.equal(a.forward.series.length, 10); assert.equal(a.forward.pnl, 9);
  assert.equal(a.forward_fill.status, 'reconciled'); assert.deepEqual(a.forward_fill.model_nav, [['t0', 1]]);
  assert.equal(a.divergence.latest, 0.1); assert.deepEqual(a.divergence.series, [['t0', 0.2]]); assert.deepEqual(a.backtest.expected, [['t0', 0]]);
  assert.equal(body.alphas[1].forward.series.length, 0);
  assert.equal((await reader.core()).alphas[0].forward.series.length, 10);  // later polls keep the lines
  assert.match(source, /if \(a\?\.forward\?\.series_n != null\) loadAlphaLines\(\)/);
});
test('aged alpha lines are dropped and the next open of a chart reads them again', async () => {
  let clock = 0, fullN = 0; const calls = [];
  const reader = deskReader(async url => { calls.push(url); if (url.includes('?')) return {at: `core${clock}`, alphas: [{id: 'a', forward: {series: [0], series_n: 2}}]};
    fullN += 1; return {at: `full${fullN}`, alphas: [{id: 'a', forward: {series: [0, fullN]}}]}; }, () => clock);
  await reader.core(); await reader.full();
  assert.deepEqual((await reader.core()).alphas[0].forward.series, [0, 1]); assert.equal(reader.context.status, 'loaded');
  await reader.full(); assert.equal(fullN, 1);  // young cache: no refetch
  clock = 15 * 60 * 1000;  // bounded age
  assert.deepEqual((await reader.core()).alphas[0].forward.series, [0]); assert.equal(reader.context.status, 'idle');
  await reader.full(); assert.equal(fullN, 2);
  assert.deepEqual((await reader.core()).alphas[0].forward.series, [0, 2]); assert.equal(reader.context.at, 'full2');
});
test('a body without alphas still counts as read, while a failed read remains retryable', async () => {
  const absent = deskReader(async () => ({intel: {}})); await absent.full(); assert.equal(absent.context.status, 'loaded');
  let fail = true; const reader = deskReader(async () => { if (fail) throw Error('offline'); return {at: 'ok'}; });
  await assert.rejects(() => reader.full()); assert.equal(reader.context.status, 'failed');
  fail = false; await reader.full(); assert.equal(reader.context.status, 'loaded');
});

test('US unfinished bar applies only to changing rule drivers, with same-plan sleeve fallback', () => {
  const rule = {explain: {SPY: {sma: 90, sma_window: 150, exit_below: 88}}};
  const desk = {plan: {value: {session_at: '2026-10-09T14:00:00Z', bar: {complete: false, closes_at: '2026-10-08T20:00:00Z'},
    sleeves: {'etf-sma-trend': rule, 'ai-ideas': {}}, orders: [
      {symbol: 'SPY', side: 'sell', qty: '1', drivers: [{sleeve: 'etf-sma-trend', delta: -1}]},
      {symbol: 'BMY', side: 'buy', qty: '2', drivers: [{sleeve: 'ai-ideas', delta: 2}, {sleeve: 'etf-sma-trend', delta: 0}], sleeves: [{name: 'etf-sma-trend'}]},
      {symbol: 'OLD', side: 'sell', qty: '3', drivers: [], sleeves: []},
      {symbol: 'EFA', side: 'buy', qty: '4', sleeves: [{name: 'etf-sma-trend'}]},
      {symbol: 'GONE', side: 'sell', qty: '5', drivers: [{sleeve: 'retired', delta: -5}]},
    ]}}};
  for (const [symbol, expected] of [['SPY', 'provisional'], ['BMY', 'planned'], ['OLD', 'planned'], ['EFA', 'provisional'], ['GONE', 'planned']]) {
    const ctx = chartPlanContext(desk, {symbol, cls: 'us_equity'}, ['etf-sma-trend']);
    assert.equal(ctx.nextSession.state, expected, symbol);
    assert.equal(ctx.nextSession.closesAt, expected === 'provisional' ? '2026-10-08T20:00:00Z' : null);
  }
  desk.plan.value.crypto = {session_at: '2026-10-09T00:10:00Z', bar: {complete: true}, orders: [{symbol: 'BTC/USD', side: 'buy', notional: '50'}]};
  assert.equal(chartPlanContext(desk, {symbol: 'BTCUSD', cls: 'crypto'}).nextSession.state, 'planned');
  desk.plan.value.crypto.bar.complete = false;
  assert.equal(chartPlanContext(desk, {symbol: 'BTCUSD', cls: 'crypto'}).nextSession.state, 'provisional');
});

test('restored US rules and future intent retain saved provenance; dropped crypto stays pending and failures suppress both', () => {
  const restored = {ok_at: '2026-10-08T14:00:00Z', at: '2026-10-08T16:00:00Z', source: '<saved-build>', dropped: ['crypto']};
  const desk = {plan: {ok_at: '2026-10-08T16:00:00Z', restored, value: {session_at: '2026-10-09T14:00:00Z',
    bar: {complete: false, closes_at: '2026-10-08T20:00:00Z'}, orders: [{symbol: 'SPY', side: 'sell', qty: '1', sleeves: [{name: 'etf-sma-trend'}]}],
    sleeves: {'etf-sma-trend': {explain: {SPY: {sma: 90, sma_window: 150, exit_below: 88}}}}}},
    alphas: [{id: 'etf-sma-trend', leanings: [{asset: 'SPY', next_rebalance: '2026-10-20'}]}]};
  const ctx = chartPlanContext(desk, {symbol: 'SPY', cls: 'us_equity'}, ['etf-sma-trend']);
  assert.equal(ctx.rules.length, 2); assert.equal(ctx.rules[1].title, 'Sell level · 2.2% below 150d avg');
  assert.equal(ctx.planAt, restored.ok_at); assert.equal(ctx.nextSession.state, 'restored · provisional');
  const html = chartFactsMarkup({kind: 'alpaca'}, ctx, now);
  assert.match(html, /Restored preview from 08 Oct, 17:00 IL \(saved build &lt;saved-build&gt;\)/);
  assert.match(html, /SELL 1 · restored · provisional/); assert.doesNotMatch(html, /Preview unavailable/);
  const crypto = chartPlanContext(desk, {symbol: 'BTC/USD', cls: 'crypto'}, ['crypto-trend']);
  assert.equal(crypto.planPending, true); assert.equal(crypto.rules, undefined); assert.equal(crypto.nextSession, undefined);
  assert.match(chartFactsMarkup({kind: 'alpaca'}, crypto, now), /Crypto preview pending after restart/);
  // Either restored location is accepted, but its absent saved time cannot become today's read time.
  desk.plan.value.restored = {...restored, ok_at: null}; delete desk.plan.restored;
  assert.equal(chartPlanContext(desk, {symbol: 'SPY'}, ['etf-sma-trend']).planAt, null);
  desk.plan.error = 'failed';
  assert.deepEqual(chartPlanContext(desk, {symbol: 'SPY'}, ['etf-sma-trend']), {planUnavailable: true});
  assert.deepEqual(chartPlanContext(desk, {symbol: 'BTC/USD', cls: 'crypto'}), {planUnavailable: true});
});
