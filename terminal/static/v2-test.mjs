// Trader room v2 prototype (docs/product/ui-spec.md, "v2: trader room"): model and page markup.
import {marketInstrumentPanel} from './v2-markets.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, readdirSync, existsSync} from 'node:fs';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
const {patchPageSections} = V;
// The strategy list with one row open: the only place a sleeve's detail renders.
const sleeves = (d, ui = {}) => V.sleevesPanel(d, {...ui, open: ui.open ? M.sleeveKey(ui.open) : ui.open});

const at = '2026-09-25T12:08:30Z';
M.setNow(() => Date.parse(at));
// The Desk (page 1) with its lists loaded but empty.
const deskHtml = (d, pulse = null, ui = {}) => DV.deskPage(d, {pulse, activity: [], orders: [], korders: []}, ui);
const sum = xs => xs.reduce((s, x) => s + x, 0);
const alpha = (id, over = {}) => ({id, name: id, family: 'trend', edge: 'e', hypothesis: 'h', venues: [{id: 'alpaca', role: 'execute'}], structure: 'single',
  state: 'INCUBATE', allocation: 0.1, exposure_usd: 100, positions_n: 1, today_pl: 1, open_pl: 2, risk: {drawdown: -0.05, kill: -0.25, used: 0.2},
  forward: {n: 3, pnl: 2, t: 0.5, since: at, unit: 'USD', series: [[at, 0], ['2026-09-25T13:00:00Z', 2], ['2026-09-25T14:00:00Z', 2]]},
  backtest: {holdout_sharpe: 0.9, t: 2, dsr: 0.95, expected: null}, gate: [{label: 'forward months', value: 1, need: 6, ok: false}], next: {at: null, text: 'rebalance'}, ...over});
const desk = () => ({
  at, accounts: {
    alpaca_strategy: {status: 'current', asOf: at, equity: 99923.57, dayChangeUSD: -76.43},
    kalshi_demo: {at, balance: 917.88, positions: [{ticker: 'KXBTCD-X', name: 'Bitcoin above', side: 'YES', contracts: 12, avg_price: 0.41, mark: 0.47, value: 5.64, pnl: 0.57}]},
    alpaca_positions: [{symbol: 'BTCUSD', asset_class: 'crypto', side: 'long', qty: 0.07, avg_entry_price: 84000, current_price: 84655, market_value: 5777, unrealized_pl: 4.5, owners: ['crypto-trend']},
      {symbol: 'XYZ', asset_class: 'us_equity', side: 'long', qty: 3, current_price: 10, market_value: 30, unrealized_pl: -1, owners: []}],
    okx_demo: {fixture: true, env: 'demo', at, equity: 5012.37, day_pl: 12.41, open_pl: -3.08, keys: true, positions: [{symbol: 'BTC-USDT-SWAP', side: 'short', qty: 0.004, value: -395, pnl: 0.27, alpha: 'kalshi-hedge'}]},
    binance_testnet: {fixture: true, env: 'testnet', at, equity: null, baseline_pl: 8.24, day_pl: 1.32, open_pl: 0.61, keys: true},
    bybit_demo: {fixture: true, env: 'demo', at: null, equity: null, keys: false, error: 'no keys'},
  },
  paper: {equity: 1000, simulated: true},
  kalshi_trading: {sources: {'KXBTCD-X': 'crypto_fair'}, orders: [{at, ticker: 'KXBTC-Y', name: 'Bitcoin range', scanner: 'crypto_fair', side: 'NO', contracts: 10, limit: 0.83, status: 'resting'}]},
  plan: {value: {session_at: '2026-09-25T13:30:00Z', orders: [{symbol: 'SPY', qty: '17', side: 'buy', type: 'market', sleeves: [{name: 'etf-sma-trend'}]}],
    crypto: {session_at: '2026-09-26T00:10:00Z', orders: ['A', 'B', 'C', 'D', 'E'].map(s => ({symbol: `${s}/USD`, side: 'buy', type: 'market', notional: '100', sleeves: [{name: 'crypto-trend-basket'}]}))}}},
  alphas: [alpha('crypto-trend', {venues: [{id: 'alpaca', role: 'execute'}, {id: 'kalshi', role: 'execute'}]}), alpha('etf-sma-trend', {state: 'PASS', positions_n: 0, exposure_usd: 0, open_pl: 0}),
    alpha('crypto_fair', {family: 'event', state: 'DEMO', venues: [{id: 'kalshi', role: 'execute'}, {id: 'coinbase', role: 'reference'}], forward: {n: 13, pnl: -0.28, t: -0.18, series: []}}),
    alpha('kalshi-hedge', {family: 'overlay', state: 'OVERLAY', venues: [{id: 'kalshi', role: 'execute'}, {id: 'okx', role: 'execute'}]}),
    alpha('funding-carry', {family: 'carry', state: 'RESEARCH', exposure_usd: 0, positions_n: 0, open_pl: 0, venues: [{id: 'okx', role: 'execute'}, {id: 'binance', role: 'execute'}]})],
  book: {fixture: true, exposure: [{underlying: 'BTC', net_usd: 5794, legs: [{venue: 'alpaca', usd: 5777}, {venue: 'kalshi', usd: 412}, {venue: 'okx', usd: -395}]}, {underlying: 'US equity', net_usd: 0, legs: []}]},
  venues: [{fixture: true, id: 'alpaca', name: 'Alpaca', env: 'paper', keys: true, quality: {n: 212, median_slip_bps: 0.31, p90_slip_bps: 2.4, series: []}, readiness: {stage: 'measured', checks: []}},
    {fixture: true, id: 'kalshi', name: 'Kalshi', env: 'demo', keys: true, quality: {n: 41, median_slip_c: 0.4, p90_slip_c: 1.8, unit: 'c', series: []},
      readiness: {stage: 'demo', checks: [{id: 'data_parity', ok: true, detail: 'x'}, {id: 'fill_record', ok: false, n: 41, need: 50}, {id: 'prod_keys', ok: false, detail: 'the user decides'}]}}],
  cross_venue: {fixture: true, at, rows: [{symbol: 'SOL', ref_mid: 119.1, change_24h: -0.035, dislocation_bps: 10.9, quotes: {okx: {funding_ann: 0.119}, binance: {funding_ann: 0.08}},
    best: {kind: 'funding', long: 'binance', short: 'hyperliquid', gross_bps: 54, fees_bps: 40, net_bps: 14, tradeable: true, why: 'w'}, spark: []},
  {symbol: 'BTC', ref_mid: 84655, best: {kind: 'funding', long: 'binance', short: 'okx', net_bps: -36.6, tradeable: false}, quotes: {}}],
  events: [{question: 'Fed hikes', alpha: 'cross_venue', kalshi: {mid: 0.71}, polymarket: {mid: 0.735}, gap_c: 2.5, fee_c: 2, net_c: -0.5, tradeable: false, freshness: {state: 'live', as_of: at, age_min: 1, limit_min: 30}}]},
});

test('header: real accounts only, the testnet as P&L since its baseline, a venue without keys says so', () => {
  const chips = M.accountChips(desk());
  // Alpaca paper first, then accounts holding positions, then the rest, demo perps (not evidence) after them and a
  // failed read or missing keys last; the simulated paper book never appears.
  assert.deepEqual(chips.map(c => c.code), ['ALP', 'KAL', 'BIN', 'OKX', 'BYB']);
  const bin = chips.find(c => c.venue === 'binance');
  assert.equal(bin.value, null); assert.equal(bin.baseline, 8.24);
  assert.equal(chips.find(c => c.venue === 'bybit').error, 'no keys');
});

test('Kalshi demo read failure: no balance, "source failed", never the last good figure', () => {
  const d = desk(); d.accounts.kalshi_demo = {error: 'timeout', failed_at: at};
  const k = M.accountChips(d).find(c => c.venue === 'kalshi');
  assert.equal(k.value, null); assert.equal(k.error, 'source failed');
  assert.equal(M.allPositions(d).filter(p => p.venue === 'kalshi').length, 0);
});

test('a failed venue account read ({error, failed_at, last_ok_at}) shows "source failed" and never a read time', () => {
  const d = desk();
  d.accounts.okx_demo = {env: 'demo', keys: true, error: 'RequestTimeout: okx', failed_at: '2026-09-25T12:05:00Z', last_ok_at: '2026-09-25T11:59:00Z'};
  d.accounts.bybit_demo = {env: 'demo', keys: true, error: 'RequestTimeout: bybit', at: '2026-09-25T12:05:00Z', last_ok_at: null};  // the old shape
  const chips = M.accountChips(d);
  for (const venue of ['okx', 'bybit']) {
    const c = chips.find(x => x.venue === venue);
    assert.equal(c.value ?? null, null); assert.equal(c.error, 'source failed'); assert.equal(c.at ?? null, null);  // a failure time is never a read time
  }
});

test('positions carry their owning alpha; an unowned position is an orphan, flagged on the Desk and in attention', () => {
  const d = desk();
  assert.deepEqual(M.positionsFor(d, 'crypto-trend').map(p => p.symbol), ['BTCUSD']);
  assert.deepEqual(M.positionsFor(d, 'crypto_fair').map(p => p.symbol), ['KXBTCD-X']);
  assert.deepEqual(M.positionsFor(d, 'kalshi-hedge').map(p => p.symbol), ['BTC-USDT-SWAP']);
  assert.deepEqual(M.positionsFor(d, null).map(p => p.symbol), ['XYZ']);
  assert.equal(D.blotter(d).rows.find(r => r.symbol === 'XYZ').flag, 'ORPHAN');
});

test('answers: computed clauses that link to their evidence', () => {
  const d = desk();
  const ex = M.executionAnswer(d).map(c => c.text);
  assert.match(ex.join(' · '), /\d+ fills: median .*Kalshi demo bid.*Next .*1 planned/);
  for (const clauses of [ex]) assert.ok(clauses.length <= 4);
});

test('working orders: a sleeve rebalancing many symbols is one line, times per session', () => {
  const w = M.workingOrders(desk());
  assert.equal(w.length, 3);
  const equity=w.find(r=>r.planChannel==='equity'), crypto=w.find(r=>r.planChannel==='crypto'), kalshi=w.find(r=>r.venue==='kalshi');
  assert.equal(equity.symbol,'SPY');assert.equal(equity.when,'2026-09-25T13:30:00Z');
  assert.equal(crypto.symbol,'5 symbols');assert.equal(crypto.size,'≈ $500');assert.equal(crypto.when,'2026-09-26T00:10:00Z');assert.equal(crypto.name,'A/USD, B/USD, C/USD, D/USD, E/USD');assert.equal(crypto.venue,'alpaca');
  assert.equal(kalshi.size,'10 @ 83¢');assert.ok(w.every((r,i)=>!i || Date.parse(w[i-1].when)<=Date.parse(r.when)));
  const byb = desk(); byb.plan.value.crypto.venue = 'bybit';
  byb.plan.value.crypto.orders = [{symbol: 'ETH/USD', qty: '2', side: 'sell', type: 'market', sleeves: [{name: 'crypto-trend'}]}];
  byb.accounts.venue_positions = {venue: 'bybit', positions: [{symbol: 'ETHUSD', current_price: 2500}]};
  const cw = M.workingOrders(byb).find(r => r.planChannel === 'crypto');
  assert.equal(cw.venue, 'bybit'); assert.equal(cw.size, '≈ $5,000');
});

test('alphas: filters, family order, venue roles, gate text and the kill-rule meter', () => {
  const d = desk();
  assert.deepEqual(M.filterAlphas(d.alphas, {venue: 'okx'}).map(a => a.id), ['kalshi-hedge', 'funding-carry']);
  assert.equal(M.venueRole(d.alphas[2], 'coinbase'), 'reference');
  assert.equal(M.gateText({label: 'settled', value: 13, need: 50}), 'settled: 13 / 50');
  assert.equal(M.gateText({label: 'drawdown vs kill', value: -0.031, need: -0.25}), 'drawdown vs kill: −3.1% of −25%');
});

test('routing and the command bar', () => {
  assert.deepEqual(M.parseHash('#alpha/crypto_fair'), {page: 'research', id: 'sleeve:crypto_fair'});
  assert.deepEqual(M.parseHash('#nope'), {page: 'desk', id: null});
  // v2 is the terminal at /: bookmarks of the retired v1 screens land on the page that answers their question.
  assert.deepEqual(['#desk', '#book', '#positions', '#strategies', '#forecasts', '#markets', '#research', '#system'].map(h => M.parseHash(h).page),
    ['desk', 'desk', 'desk', 'research', 'research', 'markets', 'research', 'system']);
  assert.deepEqual(M.parseHash('#positions/SPY'), {page: 'desk', id: null});
  assert.deepEqual(M.parseHash('#constructor'), {page: 'desk', id: null});
  const items = M.commandItems(desk(), {leaderboard: {experiments: [{experiment: 'etf-sma-trend', verdict: 'PASS'}]}});
  assert.equal(items.find(i => i.href === '#desk').hint, '1');
  assert.deepEqual(M.parseHash('#economy/catalysts'), {page: 'markets', id: 'catalysts'});  // Economy joined Markets; old links land on its section
});

test('every page renders without style attributes (the CSP blocks them) and labels fixture data', () => {
  const d = desk();
  const research = {leaderboard: {total_trials: 9, experiments: [{experiment: 'fx-funding-carry-xex', hypothesis: 'h', stage: 'develop', venues: ['okx'], fixture: true},
    {experiment: 'etf-sma-trend', hypothesis: 'h', verdict: 'PASS', live: true, stage: 'live', curves: true}]}};
  const pages = [deskHtml(d), sleeves(d, {open: 'crypto_fair', venue: 'all', state: 'all'}),
    V.marketsPage(d, {regime: {label: 'risk-on', score: 0.4, components: []}, today: {headline: 'h', summary: 's', catalysts: []}}, {open: 'SOL', board: 'crypto'}, null),
    V.marketsPage(d, null, {open: null, board: 'events'}, null), V.executionPage(d, [], {open: 'kalshi'}),
    V.researchPage(research, {open: 'etf-sma-trend', stage: 'all'}, {}), V.systemPage({sources: [{name: 'x', status: 'fresh', updatedAt: at}], marketdata: {fixture: true, health: []}}, undefined, null, {desk: d, open: 'kalshi'})];
  for (const html of pages) {
    assert.doesNotMatch(html, /\sstyle=/);
    assert.doesNotMatch(html, /undefined|NaN|\[object/);
  }
  assert.match(pages[0], /id="positions"/); assert.match(pages[0], /pos-alpaca-btcusd/);  // the Desk lists every position
  assert.match(pages[1], /data-chart="alpha" data-id="crypto_fair"|No forward record yet/);
  assert.match(pages[6], /Production keys/); assert.doesNotMatch(pages[6], /<button[^>]*>\s*(Go live|Enable)/i);  // the last step is never a button
});

test('tables: one line per row, every row has the header\'s cell count', () => {
  const html = V.table([{h: 'A', cell: r => r.a}, {h: 'B', p: 3, n: 1, w: '60px', cell: r => r.b}], [{a: 'x', b: 1}, {a: 'y', b: 2}]);
  const heads = (html.match(/<th /g) || []).length, cells = (html.match(/<td /g) || []).length;
  assert.equal(heads, 2); assert.equal(cells, 4);
  assert.match(html, /<th class="p3 n" data-w="60px">B<\/th>/);
});

test('sparklines and fixture flags', () => {
  assert.equal(M.sparkPath([1]), '');
  assert.match(M.sparkPath([[0, 1], [1, 2], [2, 1.5]]), /^M0\.0,15\.0L32\.0,1\.0L64\.0,8\.0$/);
  assert.ok(M.isFixture({fixture: true})); assert.ok(M.isFixture([{fixture: true}])); assert.ok(!M.isFixture({}, null));
});

// ---------------------------------------------------------------- live payloads (issue #58)
// Production today: none of the v2 fields yet, the OKX demo as `accounts.perps`, every Alpaca position in
// `positions_index`, the Kalshi balance as an object, and cross_venue in its market-data shape (`coins`).
const prod = () => ({
  at, accounts: {
    alpaca_strategy: {status: 'current', asOf: at, equity: 99977.42, dayChangeUSD: -22.58},
    kalshi_demo: {env: 'demo', at, balance: {total_usd: 861.93, portfolio_value_usd: 0}, positions: [{ticker: 'KXPAYROLLS-T100000', name: 'Payrolls above 100k', side: 'YES', contracts: 45, avg_price: 0.39, mark: 0.06, value: 2.7, pnl: -14.85}]},
    perps: {venue: 'okx_demo', env: 'demo', at, equity_budget: 5000, equity: 5000.14, total_equity: 103852.77, positions: [
      {venue: 'okx_demo', symbol: 'BTC/USDT:USDT', ticker: 'BTC-USDT-SWAP', name: 'BTC perpetual (OKX demo)', side: 'LONG', contracts: 0.35, coins: 0.0035, entry_price: 83919.9, mark: 83967.46, notional: 293.83, pnl: 0.17, purpose: 'hedge of the Kalshi crypto bets'}]},
    alpaca_positions: [{symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 17, avg_entry_price: 767.95, current_price: 771.35, market_value: 13113, unrealized_pl: 57.85, owners: ['etf-sma-trend']}],
    positions_index: [{symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 17, market_value: 13113, cost_basis: 13055.15, unrealized_pl: 57.85, owners: ['etf-sma-trend'], current_price: 771.35},
      {symbol: 'AAVEUSD', asset_class: 'crypto', side: 'long', qty: 2.375, market_value: 366.5, cost_basis: 352.8, unrealized_pl: 13.69, owners: ['crypto-trend-basket'], sl: 134.09, current_price: 154.3},
      {symbol: 'XYZ', asset_class: 'us_equity', side: 'long', qty: 3, market_value: 30, cost_basis: 33, unrealized_pl: -3, owners: [], current_price: 10}],
  },
  paper: {equity: 1000, simulated: true},
  cross_venue: {at, stale_after_s: 120, coins: {BTC: {index: 83983.5, rows: []}}},
  kalshi_trading: {sources: {'KXPAYROLLS-T100000': 'cross_venue'}, orders: [{at, ticker: 'KXPAYROLLS-T100000', scanner: 'cross_venue', side: 'yes', contracts: 45, limit_price: 0.39, status: 'filled 45/45'}]},
  plan: {value: {status: 'preview', executed: false, session_at: '2026-09-28T10:00:00-04:00', orders: [{symbol: 'SPY', qty: '3', side: 'sell', type: 'market', sleeves: [{name: 'etf-sma-trend'}]}],
    crypto: {session_at: '2026-09-27T00:10:00+00:00', orders: [{symbol: 'HYPE/USD', side: 'buy', type: 'market', notional: '372.79', sleeves: [{name: 'crypto-trend-basket'}]}]}}},
});
const prodPulse = {totals: {alpaca: {equity: 99977.42, day_pl: -22.58, open_pl: 68.54}, kalshi_demo: {balance: 861.93, open_pl: -14.85}, perps: {venue: 'okx_demo', equity: 5000.14, open_pl: 0.24}},
  positions: [{venue: 'alpaca', symbol: 'SPY', day_pl: 4.1, open_pl: 60.0}, {venue: 'okx_demo', symbol: 'BTC-USDT-SWAP', day_pl: null, open_pl: 0.2}]};
const prodResearch = {leaderboard: {total_trials: 568, experiments: [
  {experiment: 'etf-sma-trend', hypothesis: 'Faber GTAA', verdict: 'PASS', live: true, curves: true, dev_dsr: 0.97, holdout_sharpe: 0.97, holdout_t: 3.1, trials: 18, reasons: ['dev DSR 0.97 vs 0.9']},
  {experiment: 'crypto-trend', hypothesis: 'BTC/ETH momentum', verdict: 'INCUBATE', live: true, curves: true, trials: 16},
  {experiment: 'perp-funding-carry', hypothesis: 'carry', verdict: 'PASS', live: false, curves: false, trials: 12},
  {experiment: 'halloween', hypothesis: 'Halloween effect', verdict: 'FAIL', live: true, curves: true, trials: 3}]}};
const prodSystem = {sources: [{name: 'Alpaca strategy account', updatedAt: at, cadence: 'every 1 min', status: 'fresh'}, {name: 'Research leaderboard', updatedAt: at, cadence: 'when research runs', status: 'manual'}],
  notes: [{item: 'Deploy config', status: 'later', detail: 'migrate'}]};
const prodFills = [{venue: 'kalshi', symbol: 'KXPAYROLLS-T100000', side: 'buy', qty: 45, price: 0.39, fee: 0.75, at}, {venue: 'alpaca', symbol: 'XTZ/USD', side: 'sell', qty: 228.7, price: 0.33, fee: 0.19, at}];
const baseUi = {open: null, venue: 'all', state: 'all', board: 'crypto', stage: 'all', account: 'alpaca'};

test('not served: each page names exactly the v2 fields production lacks', () => {
  const args = {desk: prod(), research: prodResearch, system: prodSystem, fills: prodFills};
  assert.deepEqual(M.notServed('desk', args), ['book.exposure', 'accounts.binance_testnet', 'accounts.bybit_demo']);
  assert.deepEqual(M.notServed('alpha', args), ['alphas[]']);
  assert.deepEqual(M.notServed('markets', args), ['cross_venue.rows', 'cross_venue.events']);
  assert.deepEqual(M.notServed('execution', args), ['venues[]', 'fill mainnet_mid, slip_bps, alpha']);
  assert.deepEqual(M.notServed('research', args), ['leaderboard.experiments[].venues, .family, .stage']);
  assert.deepEqual(M.notServed('system', args), ['marketdata.health']);
  for (const page of ['desk', 'alpha', 'markets', 'execution']) assert.deepEqual(M.notServed(page, {desk: desk()}), [], page);  // the fixture desk serves them
});

test('not served: every page renders one muted line per missing field and never fixture data', () => {
  const d = prod();
  const pages = {
    desk: deskHtml(d, prodPulse), alpha: sleeves(d, baseUi),
    markets: V.marketsPage(d, {regime: {label: 'neutral', score: 3, components: []}, today: {headline: 'h', catalysts: []}}, baseUi, undefined),
    events: V.marketsPage(d, null, {...baseUi, board: 'events'}, undefined), execution: V.executionPage(d, prodFills, baseUi),
    research: V.researchPage(prodResearch, baseUi, {}), system: V.systemPage(prodSystem, undefined, null, {desk: d}),
  };
  const ns = html => [...html.matchAll(/not served yet: (.*?)<\/p>/g)].map(m => m[1].replace(/<\/?code>/g, ''));
  assert.deepEqual(ns(pages.desk), ['book.exposure']);  // the accounts' own line is under Show more; the chart stays quiet
  assert.deepEqual(ns(pages.alpha), ['alphas[]']);
  assert.deepEqual(ns(pages.markets), ['market_read.mood']); // Venue diagnostics are created on More context open.
  assert.deepEqual(ns(V.marketsMoreContext(d,null,baseUi)), ['cross_venue.rows']);
  assert.deepEqual(ns(pages.events), ['cross_venue.events']);
  assert.deepEqual(ns(pages.execution), ['fill mainnet_mid, slip_bps, alpha']);  // Order flow precedes diagnostics.
  assert.deepEqual(ns(pages.research), ['leaderboard.experiments[].venues, .family, .stage']);
  assert.deepEqual(ns(pages.system), ['marketdata.health', 'venues[]', 'journal']);
  for (const [name, html] of Object.entries(pages)) {
    assert.doesNotMatch(html, /class="fx"|FIXTURE/, name);
    assert.doesNotMatch(html, /\sstyle=|undefined|NaN|\[object/, name);
  }
  // Columns that would hold only dashes go: no slippage columns on unserved fills, no venues on the leaderboard.
  assert.doesNotMatch(pages.execution, />Slip<\/th>|>Mid<\/th>/);
  assert.doesNotMatch(pages.research, />Venues<\/th>/);
  assert.doesNotMatch(pages.execution, />Slippage</);  // venues[].quality is named once, on the Venues panel
});

test('header on production: real accounts only, the OKX demo from accounts.perps at its USDT equity', () => {
  const chips = M.accountChips(prod(), prodPulse);
  assert.deepEqual(chips.map(c => [c.code, c.value]), [['ALP', 99977.42], ['KAL', 861.93], ['OKX', 5000.14]]);  // demo perps after the real accounts
  assert.equal(M.accountChips(prod()).find(c => c.venue === 'kalshi').value, 861.93);    // the balance object's USD total
  const d = prod(); d.accounts.perps = {venue: 'okx_demo', env: 'demo', error: 'timeout', failed_at: at};
  const okx = M.accountChips(d).find(c => c.venue === 'okx');
  assert.equal(okx.value, null); assert.equal(okx.error, 'source failed');
  assert.equal(M.allPositions(d).filter(p => p.venue === 'okx').length, 0);
  const e = desk(); e.accounts.perps = prod().accounts.perps;  // once accounts.okx_demo is served, accounts.perps is not read
  assert.equal(M.accountChips(e).find(c => c.venue === 'okx').value, 5012.37);
  assert.ok(!M.allPositions(e).some(p => p.symbol === 'BTC-USDT-SWAP' && p.purpose));
});

test('answers on production are computed from the served fields only', () => {
  const d = prod();
  assert.doesNotMatch(M.executionAnswer(d).map(c=>c.text).join(' · '), /evidence rows shown/);  // a filled Kalshi order is not working
});

test('positions on production: every Alpaca position, Kalshi and the OKX demo perps, with the pulse P&L', () => {
  const all = M.allPositions(prod(), prodPulse);
  assert.deepEqual(all.map(p => `${p.venue}:${p.symbol}`), ['alpaca:SPY', 'alpaca:AAVEUSD', 'alpaca:XYZ', 'kalshi:KXPAYROLLS-T100000', 'okx:BTC-USDT-SWAP']);
  const spy = all[0], okx = all[4];
  assert.equal(spy.avg, 767.95); assert.equal(spy.pnl, 60.0); assert.equal(spy.day, 4.1);  // the pulse is fresher
  assert.equal(all[1].avg.toFixed(2), (352.8 / 2.375).toFixed(2));                         // from the cost basis
  assert.equal(okx.side, 'long'); assert.equal(okx.qty, 0.0035); assert.equal(okx.value, 293.83); assert.equal(okx.pnl, 0.2);
  assert.deepEqual(all.filter(p => p.orphan).map(p => p.symbol), ['XYZ']);  // the perps job owns its hedge; Kalshi its scanner
  assert.equal(M.ownerText(okx), 'perps overlay');
  const b = D.blotter(prod(), prodPulse), html = DV.blotterPanel(b, b.groups);
  assert.match(html, /data-sort="strategy">Strategy</); assert.match(html, />5 on 3 accounts/);
  assert.ok(html.indexOf('>SPY<') < html.indexOf('>AAVE<'));  // largest first
});

test('equity and cross-venue series count only when the endpoint serves them', () => {
  const pts = {points: [[1, 1], [2, 2]]};
  assert.ok(M.equityServed(pts, 'alpaca'));
  assert.ok(!M.equityServed(pts, 'okx'));  // today's endpoint ignores ?venue= and answers with Alpaca's curve
  assert.ok(M.equityServed({...pts, venue: 'okx'}, 'okx'));
  assert.ok(!M.equityServed({error: 'bad_request'}, 'alpaca'));
  assert.ok(!M.crossSeriesServed({symbol: 'BTC', index: 1, rows: []}));  // today's /api/markets/cross: quotes only
  assert.ok(M.crossSeriesServed({symbol: 'BTC', series: {ref: []}}));
  const d = desk();
  const off = V.marketDetail(d, 'SOL', null, null);
  assert.match(off, /not served yet: <code>\/api\/markets\/cross series<\/code>/); assert.doesNotMatch(off, /data-chart/);
  assert.match(V.marketDetail(d, 'SOL', undefined, null), /data-chart="cross"/);
});

test('research: the verdict gives the stage until it is served; a FAIL that may trade does not trade', () => {
  const [pass, inc, notLive, fail] = prodResearch.leaderboard.experiments;
  assert.deepEqual([pass, inc, notLive, fail].map(M.stageOf), ['live', 'incubate', 'pass', 'fail']);
  assert.deepEqual([pass, inc, notLive, fail].map(M.trades), [true, true, false, false]);
  assert.equal(M.stageOf({experiment: 'x'}), null);
  assert.equal(M.stageOf({stage: 'holdout', verdict: 'PASS'}), 'holdout');
  assert.equal((V.researchPage(prodResearch, baseUi, {}).match(/>LIVE</g) || []).length, 2);
  const fails = V.researchPage(prodResearch, {...baseUi, stage: 'fail'}, {});
  assert.match(fails, /halloween/); assert.doesNotMatch(fails, /etf-sma-trend/);
});

test('keys: pages, rows, open and close, command bar, help and the page-only keys', () => {
  const k = (key, page = 'book', mods = {}) => M.keyAction({key, ...mods}, page);
  assert.deepEqual(['1', '2', '3', '4', '5'].map(x => k(x).page), ['desk', 'markets', 'trades', 'research', 'system']);
  assert.equal(k('6'), null); assert.equal(k('7'), null);  // UI_SPEC "Overhaul 2026-10-30": 6 and 7 do nothing
  assert.deepEqual([k('j'), k('ArrowDown'), k('k'), k('ArrowUp')].map(a => a.delta), [1, 1, -1, -1]);
  assert.equal(k('Enter').type, 'open'); assert.equal(k('Escape').type, 'close');
  assert.equal(k('/').type, 'palette'); assert.equal(k('k', 'book', {ctrlKey: true}).type, 'palette'); assert.equal(k('K', 'book', {metaKey: true}).type, 'palette');
  assert.equal(k('?').type, 'help');
  assert.equal(k('v', 'alpha').type, 'venue'); assert.equal(k('v', 'book'), null);
  assert.equal(k('b', 'markets').type, 'board'); assert.equal(k('b', 'alpha'), null);
  assert.equal(k('8'), null); assert.equal(k('9'), null); assert.equal(k('1', 'book', {altKey: true}), null); assert.equal(k('j', 'book', {ctrlKey: true}), null);
  assert.deepEqual(V.HELP.map(([key]) => key), ['1–5', 'j / k  ↑ / ↓', 'Enter', 'Esc', '/', 'v', 'b', '?']);  // the ? list matches the map
});

const css = readFileSync(new URL('./v2.css', import.meta.url), 'utf8');
test('venue codes and colours: one code and one colour per venue, the same in the model and the stylesheet', () => {
  assert.deepEqual(M.MATRIX.map(M.code), ['ALP', 'KAL', 'OKX', 'BIN', 'BYB', 'HL', 'CB', 'PM']);
  assert.equal(M.code('kraken'), 'KRA');
  for (const id of M.MATRIX) {
    const m = css.match(new RegExp(`\\.v-${id}\\b[^{]*\\{\\s*--vc:\\s*(#[0-9a-f]{6})`, 'i'));
    assert.ok(m, id); assert.equal(m[1].toLowerCase(), M.VENUES[id].color, id);
  }
  const executing = M.MATRIX.filter(id => !M.VENUES[id].ref).map(id => M.VENUES[id].color);
  assert.equal(new Set(executing).size, executing.length);  // executing venues never share a colour
  // Violet is for models and AI only, cyan for our own orders and fills: no venue and no risk read uses them.
  const hue = hex => { const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255), mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
    return d === 0 ? null : (60 * (mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4) + 360) % 360; };
  for (const id of M.MATRIX) { const h = hue(M.VENUES[id].color); assert.ok(h == null || h < 245 || h > 300, `${id} is violet (${h?.toFixed(0)}°)`); }
  assert.doesNotMatch(css, /rd-risk-on[^{]*\{[^}]*--cyan/);
  assert.match(V.matrix({venues: [{id: 'kalshi', role: 'execute'}, {id: 'coinbase', role: 'reference'}]}), /class="vc v-coinbase ref"/);
});

test('column priorities fit phones; Desk core holdings use contained scrolling instead of hiding', () => {
  const rule = w => (css.match(new RegExp(`@media \\(max-width: ${w}px\\) \\{([\\s\\S]*?)\\n\\}`)) || [])[1] || '';
  assert.match(rule(1439), /\.tbl \.p3 \{ display: none; \}/);
  assert.match(rule(1023), /\.tbl \.p2 \{ display: none; \}/);
  assert.match(css, /@media \(max-width: 767px\) \{ \.tbl \.no-phone \{ display: none; \} \}/);
  // Other tables fit the phone. Desk keeps its essential holding columns in a labelled scroll region.
  const d = desk(), p = prod();
  const html = [deskHtml(d, null, {view: 'full'}), deskHtml(p, prodPulse, {view: 'full'}), V.marketsPage(d, null, {...baseUi, open: 'SOL'}, undefined),
    V.marketsPage(d, null, {...baseUi, board: 'events'}, undefined), V.executionPage(d, prodFills, baseUi), V.executionPage(p, prodFills, baseUi),
    V.researchPage(prodResearch, baseUi, {}), V.systemPage({...prodSystem, marketdata: {health: []}})].join('');
  const headers=[...html.matchAll(/<thead><tr>(.*?)<\/tr><\/thead>/g)];
  const deskCss=readFileSync(new URL('./desk.css',import.meta.url),'utf8');
  assert.ok(headers.length>=8);  // the two empty sector tables are one muted line each now: no header row
  for (const header of headers) {
    const cols=[...header[1].matchAll(/<th class="([^"]*)"(?: data-w="([^"]+)")?[^>]*>/g)].map(m=>({cls:m[1],width:m[2]}));
    const p1=cols.filter(c=>/\bp1\b/.test(c.cls) && !/\bno-phone\b/.test(c.cls));  // no-phone: shown from 768 px
    const px=p1.reduce((sum,c)=>sum+(c.width?.endsWith('px')?parseFloat(c.width):0),0);
    const tableStart=html.lastIndexOf('<table',header.index);
    if (html.slice(tableStart,header.index).includes('tbl blot')) {
      const wrapper=html.slice(html.lastIndexOf('<div',tableStart),tableStart);
      assert.match(wrapper,/desk-position-scroll/);assert.match(wrapper,/tabindex="0"/);assert.match(wrapper,/role="region"/);
      assert.match(deskCss,/\.desk-position-scroll\s*\{[^}]*overflow-x:\s*auto/);
      // No column has a pixel width: the table lays itself out and lower-priority columns give way by container width (#2142).
      assert.ok(cols.every(c=>!c.width),'no inline column widths');
      assert.doesNotMatch(deskCss,/\.blot\s*\{\s*min-width:/);
      for(const key of ['side','qty','entry','mark','value','pnl']) assert.match(header[1],new RegExp(`<th class="p1[^>]*><button[^>]*data-sort="${key}"`));
    } else assert.ok(px<=375-40-90,`p1 columns take ${px}px`);
    assert.ok(p1.length>=2,'At least two primary columns remain');
  }

});

test('times in one-line rows carry the day unless it is today; regime scores keep their scale', () => {
  assert.equal(M.whenIL('2026-09-25T13:30:00Z'), '16:30');
  assert.equal(M.whenIL('2026-09-28T14:00:00Z'), 'Mon 17:00');
  assert.equal(M.whenIL(null), '—');
  assert.deepEqual(['buy', 'sell', 'sell_short', 'buy_to_cover'].map(M.sideLabel), ['BUY', 'SELL', 'SHORT', 'COVER']);
  assert.equal(M.isoTimes('no volume backup since 2026-10-21T06:34:40+00:00 (last error)'), 'no volume backup since 21 Oct 09:34 IL (last error)');
  assert.equal(M.isoTimes('plan changed for 2026-10-24T00:10Z: + sell PEPE'), 'plan changed for 24 Oct 03:10 IL: + sell PEPE');
  assert.equal(M.isoTimes('session 2026-10-22 only'), 'session 2026-10-22 only');  // a date alone stays a date
  assert.deepEqual(['buy', 'sell_short', 'buy_to_cover'].map(M.sideLong), [true, false, true]);
  assert.deepEqual(['at that review it retires', 'credit-spread-equity-filter trades', 'asset_fair:KXINX latched', 'a shadow', null].map(M.sentenceCase),
    ['At that review it retires', 'credit-spread-equity-filter trades', 'asset_fair:KXINX latched', 'A shadow', null]);
  assert.equal(M.regimeScore(3), '+3'); assert.equal(M.regimeScore(-12), '−12'); assert.equal(M.regimeScore(0.41), '+0.41');
  assert.equal(M.qty(63721450.2), '63.7M'); assert.equal(M.qty(10645), '10,645'); assert.equal(M.qty(0.0035), '0.0035'); assert.equal(M.qty(4e-9), '≈0'); assert.equal(M.qty(-4e-9), '≈0'); assert.equal(M.qty(0), '0');
});

// ---------------------------------------------------------------- the backend's Book and Alpha fields (PR #61)
// Its documented nulls: no day P&L before a full UTC day of history, the Binance testnet's equity and open P&L,
// alphas' today_pl when a leg has no day figure, a perp shared by the hedge and the mirror (alpha null), a forward t
// before 3 returns, a family it cannot name. A null renders as "—", never 0 or a partial sum.
const withBackend = () => {
  const d = prod();
  Object.assign(d.accounts, {
    okx_demo: {env: 'demo', at, equity: 5000.14, day_pl: null, open_pl: 0.24, baseline_pl: null, error: null, keys: true,
      positions: [{symbol: 'BTC-USDT-SWAP', side: 'long', qty: 0.0035, avg: 83919.9, mark: 83967.46, value: 293.89, pnl: 0.17, alpha: null},
        {symbol: 'ETH-USDT-SWAP', side: 'short', qty: 0.1, avg: 2690, mark: 2688, value: -268.8, pnl: 0.2, alpha: 'kalshi-hedge'}]},
    binance_testnet: {env: 'testnet', at, equity: null, day_pl: null, open_pl: null, baseline_pl: 8.24, error: null, keys: true, positions: []},
    bybit_demo: {env: 'demo', at: null, equity: null, day_pl: null, open_pl: null, baseline_pl: null, error: 'no keys', keys: false, positions: []},
  });
  d.book = {exposure: [{underlying: 'US equity', net_usd: 13113, legs: [{venue: 'alpaca', alpha: 'etf-sma-trend', instrument: 'spot', usd: 13113}]},
    {underlying: 'AAVE', net_usd: 366.5, legs: [{venue: 'alpaca', alpha: 'crypto-trend-basket', instrument: 'spot', usd: 366.5}]},
    {underlying: 'BTC', net_usd: null, legs: [{venue: 'okx', alpha: null, instrument: 'perp', usd: 293.89}, {venue: 'kalshi', alpha: 'crypto_fair', instrument: 'bets', usd: null}]},
    {underlying: 'Events', net_usd: 2.7, legs: [{venue: 'kalshi', alpha: 'cross_venue', instrument: 'bets', usd: 2.7}]}], missing: ['kalshi']};
  const a = (id, over) => ({id, name: id, family: 'trend', edge: null, hypothesis: null, venues: [{id: 'alpaca', role: 'execute'}], structure: 'single', state: 'PASS',
    allocation: 0.56, exposure_usd: 13113, positions_n: 1, today_pl: 4.1, open_pl: 60, risk: {drawdown: null, kill: null},
    forward: {n: 2, pnl: 0.0123, t: null, since: at, unit: 'return', series: [[at, 0], ['2026-09-26T00:10:00Z', 0.0123]]},
    backtest: {holdout_sharpe: 0.97, t: 3.1, dsr: 0.97, expected: null}, gate: [], next: {at: null, text: 'rebalance Monday'}, experiment: id, leanings: null, ...over});
  d.alphas = [a('etf-sma-trend'), a('crypto-trend-basket', {state: 'INCUBATE', exposure_usd: 366.5, today_pl: null, open_pl: 13.69, risk: {drawdown: -0.01, kill: -0.25, used: 0.04}}),
    a('kalshi-hedge', {family: null, venues: null, state: 'OVERLAY', structure: 'hedge', exposure_usd: -268.8, today_pl: null, open_pl: 0.2, risk: null,
      forward: {n: 0, pnl: null, t: null, since: null, unit: 'USD', series: []}, backtest: {holdout_sharpe: null, t: null, dsr: null, expected: null}}),
    a('cross_venue', {family: 'cross', state: 'DEMO', exposure_usd: 2.7, open_pl: -14.85, today_pl: null, forward: {n: 13, pnl: -0.28, t: -0.18, since: at, unit: 'USD per contract', series: []}})];
  return d;
};

test('backend fields: the served accounts replace accounts.perps, and their nulls stay unknown', () => {
  const d = withBackend();
  const chips = M.accountChips(d, prodPulse);
  assert.deepEqual(chips.map(c => [c.code, c.value ?? c.baseline ?? c.error]), [['ALP', 99977.42], ['KAL', 861.93], ['BIN', 8.24], ['OKX', 5000.14], ['BYB', 'no keys']]);
  assert.deepEqual(M.notServed('book', {desk: d}), []);
  // A venue's account before its first read is null: no chip, and OKX keeps reading accounts.perps meanwhile.
  const e = withBackend(); e.accounts.okx_demo = null; e.accounts.bybit_demo = null;
  assert.deepEqual(M.accountChips(e, prodPulse).map(c => c.code), ['ALP', 'KAL', 'BIN', 'OKX']);
  assert.deepEqual(M.missingAccounts(e), []);
});

test('backend fields: shared perps, the exposure order and the failed-read note', () => {
  const d = withBackend();
  const all = M.allPositions(d, prodPulse);
  const btc = all.find(p => p.symbol === 'BTC-USDT-SWAP');
  assert.ok(btc.shared); assert.ok(!btc.orphan); assert.equal(M.ownerText(btc), 'shared');  // hedge + mirror, not an orphan
  const html = V.exposurePanel(d, {id: null});
  assert.match(html, /incomplete: KAL read failed; affected exposure unavailable/);
  assert.match(html, /not counted in results/);
  assert.doesNotMatch(deskHtml(d, prodPulse), /undefined|NaN|\[object|\sstyle=/);
  const many = withBackend();
  many.book.classes = [{asset_class:'Crypto',paper_usd:30000,demo_usd:500,children:[{underlying:'BTC',paper_usd:10000},{underlying:'ETH',paper_usd:10000},{underlying:'ALTS',paper_usd:10000,lines_n:20}]}];
  many.book.demo_usd=500;
  const folded = V.exposurePanel(many, {});
  assert.match(folded,/x-crypto/); assert.doesNotMatch(folded,/id="x-btc"/);
  const open=V.exposurePanel(many,{expoOpen:'Crypto'});
  assert.match(open,/id="x-btc"/); assert.match(open,/Alts · 20/);
  assert.match(open,/\+\$30\.0k/); assert.match(open,/not counted in results/);

});

test('backend fields: the Alpha page with null families, venues, t and expectations', () => {
  const d = withBackend();
  const html = sleeves(d, {open: 'kalshi-hedge', venue: 'all', state: 'all'});
  assert.doesNotMatch(html, /undefined|NaN|\[object|\sstyle=|null/);
  assert.equal(M.fwdPnl(d.alphas[0].forward), '+1.23%');
  assert.equal(M.fwdPnl(d.alphas[3].forward), 'mean unavailable');  // the unit on the face (audit #4)
  assert.equal(M.fwdPnl(d.alphas[2].forward), '—');
  assert.ok(M.equityServed({venue: 'kalshi', series: 'balance', points: [[1, 900], [2, 861.9]], base_value: 900, day_change: -38.1}, 'kalshi'));
});

// ---------------------------------------------------------------- the venue fields (PR #62)
// Readiness today: Alpaca and Kalshi demo, OKX, Bybit and Binance data, 0 of 20 fills each; Binance and Bybit mainnet
// blocked from production's region; Coinbase/Kraken spot fees and Alpaca's actual fee unknown; no perp-implied brackets.
const withVenues = () => {
  const d = prod();
  const blocked = 'SourceError: api.binance.com in backoff: HTTP 451 (region block?)';
  const check = (id, ok, n) => ({id, ok, detail: `${id} detail`, ...(n != null ? {n, need: 20} : {})});
  const checks = () => [check('data_parity', false, 0), check('fill_record', false, 0), check('kill_switch', true), check('limits', true), check('prod_keys', false)];
  const venue = (id, name, env, stage, over = {}) => ({id, name, env, role: 'execute', keys: true, connected: true, at, instruments: ['spot'], orders_24h: 0, fills_n: 0,
    quality: {n: 0, fills: 0, unit: 'bps', median_slip_bps: null, p90_slip_bps: null, fee_model_bps: null, fee_actual_bps: null, since: null, series: []},
    readiness: {stage, checks: checks()}, ...over});
  d.venues = [venue('alpaca', 'Alpaca', 'paper', 'demo', {orders_24h: 15, fills_n: 4}), venue('kalshi', 'Kalshi', 'demo', 'demo',
    {quality: {n: 1, fills: 1, unit: 'c', median_slip_c: 0.4, p90_slip_c: 0.4, fee_model_bps: 190.5, fee_actual_bps: 192, since: at, series: [[at, 0.4]]}}),
    venue('okx', 'OKX', 'demo', 'data'), venue('bybit', 'Bybit', 'demo', 'data'), venue('binance', 'Binance', 'testnet', 'data', {readiness: {stage: null, checks: [], error: 'OperationalError: locked'}})];
  d.cross_venue = {...d.cross_venue, reference: 'coinbase', venues: ['coinbase', 'kraken', 'binance', 'okx'], rows: [{symbol: 'BTC', ref_mid: 83982.7, change_24h: null,
    quotes: {okx: {mid: 83999.9, perp_mid: 83967.4, funding_ann: 0.0228, basis_bps: -1.8, stale: false, error: null, blocked: false},
      binance: {mid: null, perp_mid: null, funding_ann: null, basis_bps: null, stale: true, error: blocked, blocked: true}},
    dislocation_bps: 2.05, best: {kind: 'price', long: 'kraken', short: 'okx', gross_bps: 1.2, fees_bps: 80, net_bps: -78.8, tradeable: false, why: 'fees exceed the spot price gap'}, spark: []}],
    events: [], events_error: 'OperationalError: no such table'};
  return d;
};
const venueFills = [{...prodFills[0], id: 'k1', alpha: 'cross_venue', mainnet_mid: 0.385, mainnet_venue: 'kalshi', slip_c: 0.5, slip_bps: null, fee_model: 0.74, latency_ms: 420},
  {...prodFills[1], id: 'a1', alpha: null, mainnet_mid: null, slip_bps: null, slip_c: null, mid_error: 'no quote within 5 s'}];
const venueSystem = {...prodSystem, marketdata: {health: [
  {venue: 'okx', last_quote_at: at, rate_headroom: 0.97, errors_1h: 0, blocked: null, error: null},
  {venue: 'binance', last_quote_at: null, rate_headroom: 1, errors_1h: 60, blocked: 'HTTP 451 (region block?)', error: 'HTTP 451'},
  {venue: 'bybit', last_quote_at: null, rate_headroom: 1, errors_1h: 60, blocked: 'HTTP 403 (region block?)', error: 'HTTP 403'},
  {venue: 'alpaca', last_quote_at: at, rate_headroom: null, errors_1h: null, blocked: null, error: null}]}};

test('venue fields: readiness, slippage in their units, failed builds and blocked feeds, with nulls as "—"', () => {
  const d = withVenues();
  assert.deepEqual(M.notServed('execution', {desk: d, fills: venueFills}), []);
  assert.deepEqual(M.notServed('markets', {desk: d}), []);
  assert.deepEqual(M.notServed('system', {system: venueSystem}), []);
  assert.doesNotMatch(M.executionAnswer(d).map(c=>c.text).join(' · '), /evidence rows shown/);
  const ex = V.venuesPanel(d, {open: 'binance'});
  assert.match(ex, /readiness failed: OperationalError: locked/);
  assert.match(ex, /Stage: unknown/); assert.doesNotMatch(ex, /<th[^>]*>(Keys|Readiness|Stage)</);
  assert.match(ex, /<th[^>]*>Read<\/th>/); assert.match(ex, /<th[^>]*>Trade<\/th>/); assert.doesNotMatch(ex, /<th[^>]*>Freshness<\/th>/);
  assert.match(V.venuesPanel(d, {open: 'kalshi'}), /Stage: demo/);
  const fh = V.executionPage(d, venueFills, {open: null}); assert.match(fh, /\+0\.5 <small>¢<\/small>/); assert.match(fh, /title="no quote within 5 s">—/);
  assert.match(ex, /190\.5 \/ 192\.0 <small>bp<\/small>/);  // fees in bp for every venue, Kalshi included
  assert.doesNotMatch(ex, /undefined|NaN|>null<|\[object|\sstyle=/);
  // A failed venues build is served as venues: null with the reason.
  const f = withVenues(); f.venues = null; f.venues_error = 'KeyError: okx';
  const fx = V.venuesPanel(f, {open: null});
  assert.match(fx, /venues\[\] failed: KeyError: okx/); assert.doesNotMatch(fx, /not served yet: <code>venues/);
  assert.deepEqual(M.notServed('execution', {desk: f}), []);
  // Markets: a blocked leg says so, the events board names its failure, a detail without brackets shows its note.
  const mk = V.marketsPage(d, null, {open: 'BTC', board: 'crypto'}, {symbol: 'BTC', series: {ref: []}, brackets: null, brackets_note: 'not served yet: no perp-implied probability model is built'});
  assert.match(mk, /title="SourceError: api.binance.com in backoff: HTTP 451 \(region block\?\)">blocked</);
  assert.doesNotMatch(mk, /Brackets vs perps|no perp-implied probability model is built/);
  assert.match(V.marketsPage(d, null, {open: null, board: 'events'}, undefined), /cross_venue\.events failed: OperationalError: no such table/);
  // System: blocked feeds are named; uncounted feeds show "—", never "null".
  const sys = V.systemPage(venueSystem);
  assert.equal((sys.match(/id="health"[\s\S]*?<\/section>/)[0].match(/>Blocked by the exchange</g) || []).length, 2);
  assert.doesNotMatch(sys, />null</);
});

test('owners: a perp several alphas share shows under each with its part, and is never an orphan', () => {
  const d = withBackend();
  // Today's shape after QA on PR #61: both OKX mirror perps belong to the two crypto sleeves (alpha null, owners both).
  d.accounts.okx_demo.positions = [
    {symbol: 'BTC-USDT-SWAP', side: 'long', qty: 0.0035, avg: 83919.9, mark: 83967.46, value: 293.89, pnl: 0.17, alpha: null, owners: ['crypto-trend', 'crypto-trend-basket']},
    {symbol: 'ETH-USDT-SWAP', side: 'long', qty: 0.096, avg: 2687, mark: 2687.8, value: 258.03, pnl: 0.08, alpha: null, owners: ['crypto-trend', 'crypto-trend-basket']},
    {symbol: 'SOL-USDT-SWAP', side: 'short', qty: 1, avg: 120, mark: 119, value: -119, pnl: 1, alpha: null, owners: []}];
  d.alphas.push({...d.alphas[1], id: 'crypto-trend', name: 'crypto-trend'});
  d.book.exposure.push({underlying: 'BTC', net_usd: 293.89, legs: [{venue: 'okx', alpha: 'crypto-trend', instrument: 'perp', usd: 158.7}, {venue: 'okx', alpha: 'crypto-trend-basket', instrument: 'perp', usd: 135.19}]});
  const all = M.allPositions(d, prodPulse);
  const btc = all.find(p => p.symbol === 'BTC-USDT-SWAP'), sol = all.find(p => p.symbol === 'SOL-USDT-SWAP');
  assert.ok(!btc.orphan && !btc.shared); assert.equal(M.ownerText(btc), 'BTC/ETH trend + Coin basket');
  assert.ok(sol.orphan);  // an empty owners list is an orphan
  const mine = M.positionsFor(d, 'crypto-trend').filter(p => p.venue === 'okx');
  assert.deepEqual(mine.map(p => [p.symbol, p.share]), [['BTC-USDT-SWAP', 158.7], ['ETH-USDT-SWAP', null]]);  // no ETH leg: the part is unknown
  assert.deepEqual(M.positionsFor(d, 'crypto-trend-basket').filter(p => p.venue === 'okx').map(p => p.share), [135.19, null]);
  // Its qty, value and P&L are this alpha's part by the same weight (158.7 / 293.89); an unknown part is "—".
  const [b, e] = mine;
  assert.equal(b.qty.toFixed(6), (0.0035 * 158.7 / 293.89).toFixed(6)); assert.equal(b.pnl.toFixed(4), (0.17 * 158.7 / 293.89).toFixed(4));
  assert.deepEqual([e.qty, e.value, e.pnl], [null, null, null]);
  // An older payload without `owners` falls back to `alpha`: its null-alpha perp goes to the Shared perps row.
  const old = withBackend();
  assert.ok(M.allPositions(old).find(p => p.symbol === 'BTC-USDT-SWAP').shared);
});

test('owners (PR #68): a perp that hedges bets and mirrors the sleeves splits into signed parts that sum to it', () => {
  const d = withBackend();
  d.accounts.okx_demo.positions = [{symbol: 'BTC-USDT-SWAP', side: 'long', qty: 0.0035, avg: 83919.9, mark: 83967.46, value: 293.89, pnl: 0.17, alpha: null,
    owners: ['crypto-trend', 'crypto-trend-basket', 'kalshi-hedge']}];
  d.alphas.push({...d.alphas[1], id: 'crypto-trend', name: 'crypto-trend'});
  d.book.exposure.push({underlying: 'BTC', net_usd: 293.89, legs: [{venue: 'okx', alpha: 'crypto-trend', instrument: 'perp', usd: 300},
    {venue: 'okx', alpha: 'crypto-trend-basket', instrument: 'perp', usd: null}, {venue: 'okx', alpha: 'kalshi-hedge', instrument: 'perp', usd: -6.11}]});
  const part = id => M.positionsFor(d, id).find(p => p.symbol === 'BTC-USDT-SWAP');
  const hedge = part('kalshi-hedge'), sleeve = part('crypto-trend'), basket = part('crypto-trend-basket');
  assert.equal(hedge.value, -6.11); assert.ok(hedge.qty > 0 && hedge.pnl < 0); assert.equal(hedge.side, 'short');  // the hedge's part is a short
  assert.equal(sleeve.value, 300); assert.equal((sleeve.qty - hedge.qty).toFixed(6), (0.0035 * 293.89 / 293.89).toFixed(6)); assert.equal(sleeve.side, 'long');
  assert.deepEqual([basket.value, basket.qty, basket.pnl], [null, null, null]);  // targets nearly cancel: "—", never a guess
  assert.equal(M.structureText({structure: 'pair'}), 'pair');
});

test('Markets detail: 1D prices beside 7D funding; an empty history is one line, never blank chart frames', () => {
  const d = desk(), s = (ref, dev, fund) => ({symbol: 'SOL', series: {ref, dev_bps: dev, funding_ann: fund}, brackets: null, brackets_note: 'not served yet: no model'});
  const day = s([[at, 120.4]], {okx: [[at, 1.2]]}, {okx: [[at, 0.1]]}), week = s([], {}, {okx: [[at, 0.1], ['2026-09-24T12:00:00Z', 0.08]]});
  const both = M.crossDetailOf(day, week);
  assert.ok(both.hasPrices && both.hasFunding); assert.equal(both.funding7d, week.series.funding_ann);  // funding from the 7D response
  const html = V.marketDetail(d, 'SOL', both, null);
  assert.match(html, /data-chart="cross"/); assert.match(html, /data-chart="funding"/);
  const empty = M.crossDetailOf(s([], {}, {}), s([], {}, {}));
  const none = V.marketDetail(d, 'SOL', empty, null);
  assert.doesNotMatch(none, /data-chart=/); assert.equal((none.match(/No SOL history recorded yet/g) || []).length, 1);
  const noWeek = V.marketDetail(d, 'SOL', M.crossDetailOf(day, {error: 'bad_request'}), null);  // 7D not served: named, never the 1D funding
  assert.match(noWeek, /data-chart="cross"/); assert.doesNotMatch(noWeek, /data-chart="funding"/); assert.match(noWeek, /not served yet: <code>\/api\/markets\/cross\?range=7D funding<\/code>/);
  assert.equal(M.crossDetailOf({error: 'bad_symbol'}, null), null);
  assert.equal(M.code('kraken'), 'KRA'); assert.equal(M.venueName('kraken'), 'Kraken');
});

test('Markets concentrates sleeve context and preserves source-safe evidence under disclosures', () => {
  const read = {at: '2026-09-26T12:00:00Z', regime: {label: 'neutral', score: null, components: [
    {key: 'vix_term', name: 'VIX term structure', value: 0.87, unit: 'ratio', why: 'Near-term stress', scored: true, z: null, read: 'neutral', z_metric: {status:'missing',source:'recorded volatility',reason:'standard deviation is zero'}},
    {key: 'breadth', name: 'RSP / SPY', value: -4.6, unit: '% 20d'}]},
    today: {source: 'analyst', analyst_at: '2026-09-25T12:00:00Z', headline: '<unsafe>', summary: 'Sourced context',
      top_news: [{headline: 'Unsafe URL', url: 'javascript:alert(1)'}], leanings: [
        {asset: 'SPY', name: 'S&P 500', today_pct: 1.2, direction: 'up', confidence: 'medium', why: 'Trend agrees', signals: {sma_window: 150, sma_distance_pct: 6, band_pct: 1, momentum_days: 126, momentum_pct: 9, traded_by: ['etf-sma-trend']}}]},
    sources: [{name: 'Quotes', url: 'https://example.com/quotes', as_of: '2026-09-25', error: 'timeout'}]};
  // The rule window is the sleeve's own served explain window (#756); the 150d reference counts only at that window.
  const d = desk(); d.plan.value.sleeves = {'etf-sma-trend': {explain: {SPY: {sma_window: 150}}}};
  const html = V.marketsPage(d, read, {open: null, board: 'crypto'}, undefined) + marketInstrumentPanel(d, read);  // Our instruments moved to Desk
  assert.match(html, /Our instruments/); assert.match(html, /SPY/); assert.match(html, /126d/);
  assert.doesNotMatch(html.match(/<tr class="row"[^]*?<\/tr>/)[0], /\+1\.2%/); // Missing return provenance remains unknown.
  assert.match(html, /\+6\.0%/); assert.match(html, /\+9\.0%/);
  assert.doesNotMatch(html, /\+120\.0%|\+600\.0%|\+900\.0%/);
  assert.match(html, /<p class="warn-line" title="timeout">Market source failed: market read\.<\/p>/);  // the failed source, once, above the strip
  assert.doesNotMatch(html, /href="javascript:/);
  assert.match(html, /href="#research\/sleeve%3Aetf-sma-trend"/);
  assert.doesNotMatch(html, /Venue comparison/);
  assert.match(V.marketsMoreContext(desk(),read,{board:'crypto'}), /Venue comparison/);
  assert.match(html, /<details class="dk-more mk-more market-more-context" data-market-disclosure="more-context"><summary>Show more<\/summary>/);
  assert.doesNotMatch(html, /Brackets vs perps/);
  const execution = V.executionPage(desk(), [], {open: null});
  assert.ok(execution.indexOf('id="working"') < execution.indexOf('id="decision-evidence"'));
});

test('Equity gaps (#70): a 1W fallback is a labelled real curve; a history gap is one line and a break in the line; older payloads say nothing', () => {
  assert.deepEqual(M.equityNote({points: [[1, 1], [2, 2]], source: '1W-fallback', dropped_n: 288, fallback: {dropped_n: 0}}), {label: 'from the 1W history (15-min)', gap: null});
  assert.deepEqual(M.equityNote({points: [[1, 1], [2, 2]], source: 'history', dropped_n: 285, fallback: {rejected: true, dropped_n: 90}}),
    {label: null, gap: "285 points dropped: Alpaca's history disagrees with the account"});
  assert.equal(M.equityNote({points: [], source: 'history', dropped_n: 1, fallback: {error: 'timeout'}}).gap, "1 point dropped: Alpaca's history disagrees with the account");
  assert.deepEqual(M.equityNote({points: [[1, 1], [2, 2]], source: 'history', dropped_n: 0}), {label: null, gap: null});
  assert.deepEqual(M.equityNote({points: [[1, 1], [2, 2]]}), {label: null, gap: null});  // an older payload
  // The chart breaks the line where points are missing instead of joining the neighbours.
  const pts = [[0, 1], [300, 1], [600, 1], [2400, 2], [2700, 2]];
  assert.deepEqual(M.gapBreaks(pts, true), [[0, 1], [300, 1], [600, 1], [900, null], [2400, 2], [2700, 2]]);
  assert.deepEqual(M.gapBreaks(pts, false), pts);
  const js = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(js, /else if \(note\.gap\) \{ el\.innerHTML = ''; el\.classList\.add\('ch-none'\); \}/);  // too few points: the line alone
});

test('Kalshi: one question label in Book, working orders and fills (the ticker in the title)', () => {
  const t = 'KXPAYROLLS-26SEP-T100000';
  assert.equal(M.kalshiLabel(t, 'Will above 100000 jobs be added?'), 'Nonfarm payrolls above 100,000, Sep 2026');
  const d = prod(); d.accounts.kalshi_demo.positions[0].ticker = t; d.kalshi_trading.orders = [{at, ticker: t, scanner: 'cross_venue', side: 'yes', contracts: 5, limit_price: 0.4, status: 'resting'}];
  const ex = V.executionPage(d, [{venue: 'kalshi', symbol: t, side: 'buy', qty: 45, price: 0.39, fee: 0.75, at}], {open: null});
  assert.equal((ex.match(/>Nonfarm payrolls above 100,000, Sep 2026</g) || []).length, 2);  // the working order and the fill
  assert.match(ex, new RegExp(`title="${t}`));
  assert.equal(M.displayName({venue: 'kalshi', symbol: t, name: 'x', cls: 'event'}), 'Nonfarm payrolls above 100,000, Sep 2026');
});

// #16: v2 is the terminal at `/` (index.html) and v1's screens are gone, not kept alongside.
test('the terminal at /: index.html is the trader room, everything it loads exists, and no v1 file or link remains', () => {
  const dir = new URL('./', import.meta.url);
  const html = readFileSync(new URL('./index.html', dir), 'utf8');
  assert.match(html, /<script src="\/v2\.js" type="module"><\/script>/); assert.match(html, /href="\/v2\.css"/); assert.match(html, /<body class="v2">/);
  // One terminal, one name: no "v2" in the text or tooltips a viewer sees (the dev-only fixture note names its script).
  assert.match(html, /<title>Trader room<\/title>/); assert.match(html, /<span>Read-only<\/span>/);
  const visible = html.replace(/<p id="fixture-note"[\s\S]*?<\/p>/, '').replace(/<(?:script|link)[^>]*>/g, '').replace(/class="[^"]*"/g, '');
  assert.ok(!/\bv2\b/i.test(visible.replace(/<\/?[a-z][^>]*?(?:title="([^"]*)")?[^>]*>/gi, ' $1 ')), 'v2 in visible text or a title');
  const served = {'/vendor/lightweight-charts.js': '/vendor/lightweight-charts.standalone.production.js', '/login': '/login.html'};
  for (const [, ref] of html.matchAll(/(?:src|href)="(\/[^"#]+)"/g)) assert.ok(existsSync(new URL('.' + (served[ref] || ref), dir)), ref);
  const V1 = ['desk', 'book', 'brief', 'intel', 'live', 'research-map', 'strategies-view', 'stream', 'svgchart'];
  const files = readdirSync(dir).filter(f => /\.(js|html)$/.test(f));
  for (const f of files) {
    const src = readFileSync(new URL('./' + f, dir), 'utf8');
    for (const [, dep] of src.matchAll(/(?:from\s+|import\s*\(\s*)'\.\/([\w.-]+)'/g)) assert.ok(existsSync(new URL('./' + dep, dir)), `${f} imports ${dep}`);
    for (const v of V1) assert.ok(!files.includes(`${v}.js`) && !new RegExp(`['"/]${v}\\.js`).test(src), `${f}: ${v}.js`);
    assert.ok(!/v2\.html/.test(src), `${f} links /v2.html (it redirects to /)`);
  }
  // The footer and the keys dialog name the same keys.
  const foot = html.match(/<footer class="v-foot">[\s\S]*?<\/footer>/)[0];
  for (const k of ['?']) { assert.ok(foot.includes(`<kbd>${k}</kbd>`), k); assert.ok(V.HELP.some(([key]) => key.startsWith(k)), k); }
});

// #10 / AGENTS.md: demo-perps P&L is "demo, not evidence" wherever it shows, and never in a total with paper money.
// Ported from the v1 perps tests (perps-test.mjs, perps-qa-test.mjs) removed with v1 in #16.
test('demo perps: labelled "demo, not evidence" on the header chip, the Desk blotter and Execution fills; kept out of the totals', () => {
  const LABEL = 'OKX demo: demo fills, not evidence of an edge';
  const tag = new RegExp(`<i class="nev" title="${LABEL}">Demo account — not counted in results</i>`);
  // Header chip, from today's accounts.perps (with the payload label) and from the served accounts.okx_demo.
  const d = prod(); d.accounts.perps.label = LABEL; d.accounts.perps.positions[0].label = LABEL;
  const chips = M.accountChips(d, prodPulse), okx = chips.find(c => c.venue === 'okx');
  assert.equal(okx.label, LABEL); assert.ok(M.notEvidence(okx));
  assert.ok(!M.notEvidence(chips.find(c => c.venue === 'alpaca')) && !M.notEvidence(chips.find(c => c.venue === 'kalshi')));
  // A failed OKX read: no figures, no tag, nothing apart.
  const f = prod(); f.accounts.perps = {venue: 'okx_demo', env: 'demo', error: 'timeout', failed_at: at, positions: []};
  // Desk blotter: the demo perps sit in their own group whose header carries the full label as a badge that never
  // truncates; paper and Kalshi rows are untagged, and the total leaves the demo perps out.
  const all = M.allPositions(d, prodPulse);
  assert.deepEqual(all.filter(p => p.demo).map(p => `${p.venue}:${p.symbol}`), ['okx:BTC-USDT-SWAP']);
  const b = D.blotter(d, prodPulse), rows = DV.blotterPanel(b, b.groups);
  // Groups follow the selected metric, so a smaller paper/demo account can follow OKX.
  // Inspect each broker's own header and rows instead of treating order as an isolation boundary.
  const bodies = rows.match(/<tbody\b[^>]*>[\s\S]*?<\/tbody>/g) || [];
  const broker = venue => ['grp-' + venue, 'rows-grp-' + venue].map(id => {
    const body = bodies.find(part => part.includes(`id="${id}"`));
    assert.ok(body, `broker section ${id} exists`);
    return body;
  }).join('');
  const alpaca = broker('alpaca'), kalshi = broker('kalshi'), demoGroup = broker('okx');
  assert.match(alpaca, /SPY/);
  assert.doesNotMatch(alpaca, /Nonfarm payrolls|BTC perp|class="nev/);
  assert.match(kalshi, /Nonfarm payrolls/);
  assert.doesNotMatch(kalshi, /SPY|BTC perp|class="nev/);
  assert.doesNotMatch(demoGroup, /SPY|Nonfarm payrolls/);
  assert.match(demoGroup, new RegExp(`OKX demo</span><small class="g-n">1</small><i class="nev lead" title="${LABEL}"><span class="nev-l">Demo account — not counted in results</span>`));
  assert.match(demoGroup, /BTC perp/); assert.match(demoGroup, new RegExp(`<span class="up" title="${LABEL}">\\+\\$0\\.20</span>`));
  assert.equal(sum(b.groups.filter(g => g.inTotal).map(g => g.value)), sum(all.filter(p => !p.demo).map(p => p.value)));
  // Execution fills: a demo-perps fill is tagged; Alpaca and Kalshi fills are not.
  const fills = [{venue: 'okx_demo', symbol: 'BTC-USDT-SWAP', side: 'buy', qty: 0.35, price: 83919.9, fee: 0.01, at, label: LABEL},
    {venue: 'alpaca', symbol: 'SPY', side: 'buy', qty: 1, price: 650, fee: 0, at}, {venue: 'kalshi', symbol: 'KXA-1', side: 'buy', qty: 2, price: 0.4, fee: 0.02, at}];
  const ex = V.executionPage(d, fills, {open: null});
  // A leading badge that never truncates: the full label from 1024 px, "demo" on a phone (the Venue column hides).
  const lead = new RegExp(`<span class="nmb"><i class="nev lead" title="${LABEL}"><span class="nev-l">Demo account — not counted in results</span><span class="nev-s">demo</span></i><span class="nm" title="BTC-USDT-SWAP">`);
  assert.match(ex, lead); assert.equal((ex.match(/class="nev[ "]/g) || []).length, 1);
});

// QA on #75 (4c26a23): what v1 showed and the spec gives a v2 home, restored before v1 goes.
test('System errors: the last 24 h from the pulse, the desk and the activity page, deduplicated, repeats folded, at most 8 lines', () => {
  const now = Date.parse(at), h = n => new Date(now - n * 3600000).toISOString();
  const shard = n => ({id: `s${n}`, at: h(n), kind: 'error', message: `Kalshi demo: transfer $${399 + n}.91 from shard 0 to 2 failed: insufficient`});
  const pulseEv = [shard(1), {id: 'x', at: h(0.5), kind: 'trade', message: 'bought SPY'}];
  const deskEv = [shard(1), shard(2), {id: 'h1', at: h(3), kind: 'error', message: 'hedge failed: KalshiError /margin/positions -> 500'}];
  const page = [shard(2), shard(5), {id: 'r', at: h(4), kind: 'error', message: 'order KXA-1 429 too_many_requests'}, {id: 'old', at: h(30), kind: 'error', message: 'yesterday'}];
  const e = M.recentErrors([pulseEv, deskEv, page], now);
  assert.equal(e.n, 5);  // s1, s2, s5, h1, r: deduplicated by id; the trade and the 30 h old error are out
  assert.deepEqual(e.lines.map(l => [l.count, l.at]), [[3, h(1)], [1, h(3)], [1, h(4)]]);  // the shard failures fold, newest time kept
  assert.match(e.lines[0].text, /shard 0 to 2 failed/);
  const many = M.recentErrors([Array.from({length: 12}, (_, i) => ({id: `k${i}`, at: h(i / 10), kind: 'error', message: `${'abcdefghijkl'[i]} failed`}))], now);
  assert.equal(many.lines.length, 8); assert.equal(many.more, 4);
  const rep = M.recentErrors([[{id: 'b1', at: h(1), kind: 'error', message: 'backup failed: PUT 403 (repeated 3× since last reported)'}, {id: 'b2', at: h(2), kind: 'error', message: 'backup failed: PUT 403'}]], now);
  assert.deepEqual(rep.lines.map(l => l.count), [2]); assert.equal(M.errBase(rep.lines[0].text), 'backup failed: PUT 403');
  // The answer says so, and the panel shows one line per kind with its count.
  const sys = {sources: [{name: 'Strategy trader', cadence: '1 min', updatedAt: at, status: 'fresh'}]};
  const html = V.systemPage(sys, now, e);
  assert.match(html, /<section data-block="errors" class="v-panel " id="errors">/); assert.match(html, /<b class="st st-warn">×3<\/b>/);
  assert.match(html, /<b class="st st-warn">unreviewed<\/b>/);
  assert.equal((html.match(/<li><span class="t"/g) || []).length, 3);

  const revErr = M.recentErrors([[{id: 'r1', at: h(1), kind: 'error', message: 'activity stream stalled', reviewed: true, issue: 1733}]], now);
  const revHtml = V.systemPage(sys, now, revErr);
  assert.match(revHtml, /<a class="st st-pass" href="https:\/\/github\.com\/example-owner\/polymarket-research-desk\/issues\/1733" target="_blank" rel="noopener">#1733 reviewed<\/a>/);

  assert.match(V.systemPage(sys, now, M.recentErrors([[]], now)), /No errors in the last 24 hours\./);
  assert.match(V.systemPage(sys, now, null), /id="errors">[^]*Loading…/);  // before the activity page arrives
});

test('Desk: a gap to target flags its row and is cited in the briefing Attention; analyst calls stay in the analyst panel', () => {
  const d = prod();
  Object.assign(d.accounts.positions_index[0],{qty:5,target:17,market_value:5*771.35});
  d.accounts.positions_index[0].review = 'held 5 vs target 17: the reconciler buys 12 at the open';
  d.accounts.positions_index[1].review = 'on target';
  d.accounts.kalshi_demo.perps = {venue: 'kalshi_demo_perps', positions: [{ticker: 'KXETHPERP1', pnl: -0.4}]};  // retired, still unwinding
  d.analyst = {reviews: {at, items: [{symbol: 'SPY', verdict: 'watch', why: 'Stretched above its 20-day band'}, {symbol: 'KXETHPERP1', verdict: 'exit', why: 'Retired venue: flatten'},
    {symbol: 'NVDA', verdict: 'exit', why: 'not held'}, {symbol: 'AAVE/USD', verdict: 'hold', why: 'fine'}]}};
  const b = D.blotter(d, prodPulse), tl = D.timeline({desk: d}), next = D.nextActions(d, prodPulse, b);
  assert.equal(b.rows.find(r => r.symbol === 'SPY').flag, 'GAP');
  const brAtt = D.briefing({desk: d, pulse: prodPulse, b, tl, next}).sentences.find(x => x.k === 'Attention');
  assert.match(brAtt.parts.join(''), /SPY: held 5 vs target 17 · gap age unknown/);
  assert.doesNotMatch(brAtt.parts.join(''), /analyst|Retired venue|reconciler buys/);
  assert.equal(b.rows.find(r=>r.symbol==='SPY').exception,true);
});

test('AI idea: its mandatory stop shows on the Desk and its stop, target and analyst review reach the chart drawer', () => {
  const d = prod();
  d.accounts.positions_index.push({symbol: 'MSFT', asset_class: 'us_equity', side: 'long', qty: 3, market_value: 1560, unrealized_pl: 10.68, owners: ['ai-ideas'], current_price: 520});
  d.accounts.ai_ideas = {ideas: {MSFT: {symbol: 'MSFT', venue: 'alpaca', status: 'open', side: 'long', entry_price: 516.44, stop_pct: 4, target_pct: 7}}};
  d.analyst = {reviews: {at, items: [{symbol: 'MSFT', verdict: 'hold', why: 'Thesis intact'}]}};
  const lv = M.aiLevels(d, 'MSFT', ['ai-ideas'], 'long', 'us_equity');
  assert.ok(Math.abs(lv.stop - 495.7824) < 1e-9 && Math.abs(lv.target - 552.5908) < 1e-9);
  assert.deepEqual(M.aiLevels(d, 'SPY', ['ai-ideas']), {});
  assert.equal(M.aiLevels({accounts: {ai_ideas: {ideas: {x: {symbol: 'TSLA', venue: 'alpaca', status: 'open', side: 'short', entry_price: 200, stop_pct: 5}}}}}, 'TSLA', ['ai-ideas'], 'short', 'us_equity').stop, 210);  // a short's stop is above
  const msft = M.allPositions(d, prodPulse).find(p => p.symbol === 'MSFT');
  assert.ok(Math.abs(msft.stop - 495.7824) < 1e-9);
  assert.equal(M.allPositions(d, prodPulse).find(p => p.symbol === 'AAVEUSD').stop, 134.09);  // a sleeve's own stop wins
  const b = D.blotter(d, prodPulse), row = DV.blotterPanel(b, b.groups).match(/<tr[^>]*id="pos-alpaca-msft"[\s\S]*?<\/tr>/)[0];
  const stopCell = row.match(/<td[^>]*\bc-stop\b[^>]*>([\s\S]*?)<\/td>/)[1];
  // The stop remains visible in its own cell alongside the distance from the $520 mark.
  assert.equal(stopCell.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim(), '495.78 · AI 4% · trader pass checked in US hours only 4.7% to stop · $1,560');
  assert.match(stopCell, /class="stop-distance">4\.7% to stop · \$1,560<\/small>/);
  assert.deepEqual(M.analystReview(d, 'MSFT'), {verdict: 'hold', why: 'Thesis intact', at});
  // The drawer context openPosition builds: entry, stop and target lines, and the review in the facts.
  const js = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(js, /sl: raw\.sl \?\? lv\.stop \?\? null, tp: raw\.tp \?\? lv\.target \?\? null/); assert.match(js, /M\.analystReview\(data\.desk, symbol\)/);
});

test('header order: Alpaca paper first, then accounts with positions; a demo-perps venue with nothing held never takes a top slot', () => {
  const d = prod();
  d.accounts.bybit_demo = {env: 'demo', at, equity: 50000, day_pl: null, open_pl: null, keys: true, positions: [], label: 'Bybit demo: demo fills, not evidence of an edge'};
  d.accounts.binance_testnet = {env: 'testnet', at, equity: null, baseline_pl: 0, keys: true, positions: []};
  const chips = M.accountChips(d, prodPulse);
  // Missing order metadata cannot establish idle; legacy Binance has no reference-only provenance.
  assert.deepEqual(chips.map(c => c.code), ['ALP', 'KAL', 'BIN', 'OKX', 'BYB']);
  assert.deepEqual(chips.filter(c => c.idle).map(c => c.code), []);
  d.venues=[{id:'bybit',orders_24h:0}]; d.accounts.binance_testnet.status='reference_only';
  const classified=M.accountChips(d,prodPulse);
  assert.deepEqual(classified.filter(c=>c.idle).map(c=>c.code),['BYB']);
  assert.ok(!classified.some(c=>c.code==='BIN'));
  const f = prod(); f.accounts.alpaca_strategy.status = 'stale'; f.accounts.kalshi_demo = {error: 'timeout', failed_at: at};
  assert.deepEqual(M.accountChips(f, prodPulse).map(c => c.code), ['OKX', 'ALP', 'KAL']);  // failed reads go last, even Alpaca's
});

test('alpha detail: a user allocation cap shows next to the allocation, with its reason and kill rule (#100)', () => {
  const cap = {max: 0.1, decided: '2026-09-26', by: 'user', reason: 'PASS, but CPCV gives PBO 0.89 and the holdout t is 1.36'};
  assert.equal(M.capText(cap), 'capped at 10% by the user (2026-09-26)');
  assert.equal(M.capText(null), '');
  const d = desk();
  d.alphas = [alpha('etf-tsmom-ls', {state: 'PASS', cap}), alpha('etf-sma-trend', {state: 'PASS', allocation: 0.56, risk: {drawdown: -0.01, kill: null}, cap: null})];
  const html = sleeves(d, {open: 'etf-tsmom-ls', venue: 'all', state: 'all'});
  assert.match(html, /<dt>Allocation<\/dt><dd>10% <small title="PASS, but CPCV gives PBO 0\.89 and the holdout t is 1\.36">capped at 10% by the user \(2026-09-26\)<\/small><\/dd>/);
  assert.match(html, /<dt>Loss limit<\/dt><dd>−25% drawdown<\/dd>/);
  const other = sleeves(d, {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  assert.match(other, /<dt>Allocation<\/dt><dd>56%<\/dd>/);
  assert.doesNotMatch(other, /undefined|NaN|capped at/);
});

test('alpha detail: the ETF trend sleeve shows its user kill rule (-20%) with no cap line', () => {
  const d = desk();
  d.alphas = [alpha('etf-sma-trend', {state: 'PASS', allocation: 0.56, risk: {drawdown: -0.01, kill: -0.2, used: 0.05}, cap: null})];
  const html = sleeves(d, {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  assert.match(html, /<dt>Loss limit<\/dt><dd>−20% drawdown<\/dd>/);
  assert.match(html, /<dt>Allocation<\/dt><dd>56%<\/dd>/);
});

test('Market prices shows recorded Coinbase history and gaps without invented prices', () => {
  const d = {cross_venue: {rows: [{symbol: 'BTC'}, {symbol: 'ETH'}]}};
  const payload = {series: {ref: [['2026-09-26T11:00:00Z', 60000], ['2026-09-26T11:05:00Z', 60100]]}};
  const html = V.marketPricePanel(d, {priceSymbol: 'BTC', priceRange: '1D'}, {payload});
  assert.match(html, /data-chart="market-price"/);
  assert.match(html, /Coinbase spot midpoint · USD · requested 1D · 5-minute/);
  assert.match(html, /2 recorded points/);
  assert.match(html, /<option value="ETH"/);
  assert.match(html, /data-price-range="7D"/);
  assert.match(V.marketPricePanel(d, {}, {payload, error: true}), /Previously loaded history retained; not current/);
  assert.doesNotMatch(V.marketPricePanel(d, {}, {payload: {series: {ref: []}}}), /data-chart="market-price"/);
  assert.match(V.marketPricePanel(d, {}, {payload: {series: {ref: [payload.series.ref[0]]}}}), /Only one recorded price/);
  assert.deepEqual(M.marketPricePoints({series: {ref: [['bad', 1], ['2026-09-26T11:00:00Z', null], ...payload.series.ref]}}), payload.series.ref);
});

test('Market price history sorts and deduplicates without mutating provider data', () => {
  const t1 = '2026-09-26T11:00:00Z', t2 = '2026-09-26T11:05:00Z', t3 = '2026-09-26T11:10:00Z';
  const points = [[t3, 3], [t1, 1], [t2, 2], [t1, 99]], original = JSON.stringify(points);
  assert.deepEqual(M.marketPricePoints({series: {ref: points}}), [[t1, 1], [t2, 2], [t3, 3]]);
  assert.equal(JSON.stringify(points), original);
  assert.match(V.marketPricePanel({cross_venue: {rows: [{symbol: 'BTC'}]}}, {}, undefined), /Loading recorded prices/);
});

test('Market candles validate actual OHLC and never manufacture bars from midpoints', () => {
  assert.deepEqual(M.marketCandleBars({bars: {bad: true}}), []);
  assert.deepEqual(M.marketCandleBars({bars: [null, {t: 1e99, o: 1, h: 1, l: 1, c: 1}]}), []);
  const good = {t: 1789990000, o: 100, h: 110, l: 90, c: 105};
  const later = {...good, t: good.t + 300};
  const source = {bars: [later, good, {...good, c: 999}, {...good, t: good.t + 600, l: 120}, {...good, t: good.t + 900, o: null}, good]};
  const before = JSON.stringify(source);
  assert.deepEqual(M.marketCandleBars(source), [good, later].map(b => ({time: b.t, open: b.o, high: b.h, low: b.l, close: b.c})));
  assert.equal(JSON.stringify(source), before);
  assert.deepEqual(M.marketCandleBars({series: {ref: [['2026-09-27T00:00:00Z', 100]]}}), []);
  assert.deepEqual(M.marketCandleRequest('BTC', '1D'), {symbol: 'BTC/USD', tf: '5Min', limit: 288});
});

test('Market candle source is explicit and unavailable OHLC never silently becomes a midpoint line', () => {
  const d = {cross_venue: {rows: [{symbol: 'BTC', ref_mid: 100, change_24h: .01}]}};
  const html = V.marketPricePanel(d, {priceMode: 'candles'}, {payload: {symbol: 'BTC/USD', tf: '5Min', feed: 'Alpaca crypto (US)', bars: []}});
  assert.match(html, /No valid OHLC bars supplied/);
  assert.match(html, /separate Alpaca OHLC source/);
  assert.match(html, /BTC\/USD · 5Min OHLC/);
  assert.match(html, /UTC chart axis/);
  assert.doesNotMatch(html, /data-chart="market-price"/);
  assert.match(html, /data-price-mode="line"/);
  assert.match(html, /\+1\.0%/);
});

test('Market candles remain available while the independent cross-venue quote board is cold', () => {
  for (const desk of [{}, {cross_venue: null}, {cross_venue: {rows: []}}]) {
    assert.deepEqual(M.marketSymbols(desk), ['BTC', 'ETH', 'SOL']);
    const html = V.marketPricePanel(desk, {priceMode: 'candles'}, {payload: {
      feed: 'Alpaca crypto (US)', tf: '5Min', bars: [{t: 1790400000, o: 100, h: 110, l: 90, c: 105}],
    }});
    assert.match(html, /data-chart="market-price"/);
    assert.match(html, /<option value="ETH"/);
    assert.match(html, /Quote unavailable/);
    assert.match(html, /24h unavailable/);
    assert.doesNotMatch(html, /No price instruments supplied/);
  }
});

test('Cross-asset charts default to served SPY and preserve actual equity versus crypto contracts', () => {
  const read = {today: {leanings: [{asset: 'SPY', symbol: 'SPY', name: 'S&P 500', today_pct: 1.1}, {asset: 'TLT', name: 'Treasuries', today_pct: -.3}]}, sectors: [{symbol: 'XLK', name: 'Technology'}]};
  assert.ok(!M.marketChartSymbols({cross_venue: {rows: [{symbol: 'UNKNOWNCOIN'}]}}, read).includes('UNKNOWNCOIN'));
  assert.deepEqual(M.marketCandleRequest('SPY', '1D'), {symbol: 'SPY', tf: '1Day', limit: 63});
  assert.deepEqual(M.marketCandleRequest('XLK', '7D'), {symbol: 'XLK', tf: '1Day', limit: 252});
  assert.deepEqual(M.marketCandleRequest('ETH', '7D'), {symbol: 'ETH/USD', tf: '1Hour', limit: 168});
  const payload = {feed: 'Alpaca IEX', tf: '1Day', bars: [{t: 1790371800, o: 100, h: 105, l: 99, c: 102}]};
  const html = V.marketPricePanel({}, {priceMode: 'candles'}, {payload}, read);
  assert.match(html, /SPY price/); assert.match(html, /SPY · 1Day OHLC/);
  assert.match(html, /63 daily bars/); assert.match(html, /<option value="XLK"/);
  assert.doesNotMatch(html, /SPY\/USD|Coinbase/);
  assert.match(html, /closed market is not a source failure/);
});


test('failed legacy perps chip uses failed_at, never a stale successful timestamp or equity', () => {
  const failedAt = '2026-09-27T15:00:00Z';
  const desk = {accounts: {perps: {venue: 'okx_demo', env: 'demo', error: 'timeout', failed_at: failedAt, at, equity: 5000}}};
  const chip = M.accountChips(desk, {totals: {perps: {open_pl: 12}}}).find(c => c.venue === 'okx');
  assert.equal(chip.failedAt, failedAt);
  assert.equal(chip.at, null);
  assert.equal(chip.value, null);
  assert.equal(chip.open, null);
  assert.equal(chip.error, 'source failed');
});


test('v2 numeric and percentage cells share half-away decimal ties and unsigned zero', () => {
  assert.equal(M.num(-1.005), '−1.01'); assert.equal(M.sNum(1.005), '+1.01');
  assert.equal(M.sPct(-.01005, 2), '−1.01%'); assert.equal(M.sPctFromPercent(-1.005, 2), '−1.01%');
  assert.equal(M.num(-.0001), '0.00'); assert.equal(M.sNum(.0001), '0.00');
});

test('System leads every degraded source by severity and folds current sources', () => {
  const system={sources:[{name:'Fresh data',status:'fresh'},{name:'Production alerts (ops/jobs/alerts.py)',job:'alerts',status:'disabled',error:'token unset'},
    {name:'Preview',status:'restored',restored:{ok_at:at,source:'saved-build'},updatedAt:null},{name:'Account',status:'failed',error:'read failed'}]};
  const html=V.systemPage(system);assert.ok(html.indexOf('>Alerts<')<html.indexOf('>Account<'),'jobs first, then the sources that are not on time');assert.ok(html.indexOf('Data sources and price feeds')<html.indexOf('>Account<'));
  assert.match(html,/<span class="pg-fold-n">\d+ of \d+ need attention<\/span>/);assert.match(html,/restored 0s ago/);
  assert.doesNotMatch(html,/no paging/);
});

test('exposure class paper and demo values stay separate and null demo never becomes zero', () => {
  const d={book:{classes:[{asset_class:'Crypto',paper_usd:17052.12,demo_usd:536,children:[{underlying:'BTC',paper_usd:5663.77},{underlying:'ETH',paper_usd:5461},{underlying:'ALTS',paper_usd:5927.34,lines_n:20}]}],demo_usd:536}};
  const html=V.exposurePanel(d,{});assert.match(html,/\+\$17\.1k/);assert.match(html,/not counted in results/);assert.doesNotMatch(html,/17\.6k/);
  d.book.demo_usd=null;assert.match(V.exposurePanel(d,{}),/exposure-demo[^]*?<b class="n">—<\/b>/);
});


test('failed demo venue with no class still renders unknown demo exposure and preserves paper scope', () => {
  const d={book:{classes:[],exposure:[],demo_usd:null,missing:['kalshi']}};
  const html=V.exposurePanel(d,{});
  assert.match(html,/incomplete: KAL read failed/);
  assert.match(html,/No paper exposure in served read/);
  assert.match(html,/exposure-demo[^]*?<b class="n">—<\/b>/);
  assert.doesNotMatch(html,/No open exposure|\$0/);
  d.book.missing.push('alpaca');
  assert.match(V.exposurePanel(d,{}),/Paper exposure unavailable/);
  assert.doesNotMatch(V.exposurePanel(d,{}),/No paper exposure/);
});

test('System ignores feeds explicitly outside snapshot coverage; unknown expectations still alert', () => {
  const system={sources:[],marketdata:{health:[{venue:'kalshi',expected:false,last_quote_at:null},{venue:'okx',last_quote_at:null}]}};
  const verdict=V.systemVerdict(V.systemFacts(system,[],null,null)).headline;
  assert.match(verdict,/1 price feed quiet/);  // OKX alone: Kalshi is outside the snapshot
});

test('Research answer remains four compact clauses even with a full scanner roster', () => {
  const d={alphas:[...Array.from({length:20},(_,i)=>({id:`scanner-${i}`,state:'DEMO',forward:{unit:'USD per contract',events:9,n:50,mean:.01,fills:i===0?{net_usd:-22.14,trades:8}:null}})),{id:'trend',state:'PASS'}]};
  const answer=M.researchForwardAnswer(d);
  assert.ok(answer.length<=4);assert.ok(answer.map(c=>c.text).join(' · ').length<=450);
  assert.match(answer.map(c=>c.text).join(' '),/Live: 1 PASS, 0 on trial.*comparison unavailable.*no scanner promising/);
});

test('#692 money, bp and cents formatters share the half-away rounding and never print a signed zero', () => {
  assert.equal(M.usd(-0.004), '$0.00'); assert.equal(M.sUsd(-0.004), '$0.00'); assert.equal(M.sUsd(0.005), '+$0.01'); assert.equal(M.usd(-1.005), '−$1.01'); assert.equal(M.usd(1234.5), '$1,235');
  assert.equal(M.bp(-0.04), '0.0'); assert.equal(M.sBp(-0.04), '0.0'); assert.equal(M.sBp(0.05), '+0.1'); assert.equal(M.bp(-0.05), '−0.1'); assert.equal(M.sBp(-2.345, 2), '−2.35');
  assert.equal(M.cents(0.585), '59¢'); assert.equal(M.cents(0.5849, 1), '58.5¢'); assert.equal(M.cents(null), '—'); assert.equal(M.cents(-0.0004), '0¢');
  assert.equal(M.roundHalfAwayUnit(-0.00004, 4), 0); assert.equal(M.roundHalfAwayUnit(-1.00005, 4), -1.0001);
});

test('provenance line: routine, model, run time UTC then IL, prompt; every missing part reads unknown', () => {
  assert.equal(M.provenance({routine: 'Desk analyst routine', model: 'Claude (desk analyst routine)', at: '2026-10-14T03:30:00Z'}),
    'Desk analyst routine · Claude (desk analyst routine) · run 14 Oct 03:30 UTC · 06:30 IL · prompt unknown');
  assert.equal(M.provenance({routine: 'Forecaster routine', model: 'm', at: '2026-10-14T03:30:00Z', prompt: 'a1b2c3d'}),
    'Forecaster routine · m · run 14 Oct 03:30 UTC · 06:30 IL · prompt a1b2c3d');
  assert.match(M.provenance({model: 'm', at: '2026-10-14T03:30:00Z'}), /^routine unknown · m · /);
  assert.match(M.provenance({routine: 'r', at: '2026-10-14T03:30:00Z'}), /^r · model unknown · /);
  assert.equal(M.provenance({}), 'routine unknown · model unknown · run time unknown · prompt unknown');
  for (const bad of ['2026-10-14', 'soon', '', null, undefined, 5]) assert.match(M.provenance({routine: 'r', model: 'm', at: bad}), /run time unknown/);
  // The IL day is shown only when it differs from the UTC day.
  assert.match(M.provenance({routine: 'r', model: 'm', at: '2026-10-14T22:30:00Z'}), /run 14 Oct 22:30 UTC · 15 Oct 01:30 IL/);
  assert.match(M.provenance({routine: 'r', model: 'm', at: '2026-10-14T10:00:00Z'}), /10:00 UTC · 13:00 IL/);
  assert.equal(M.promptOf({prompt_version: ' abc1234 '}), 'abc1234');
  assert.equal(M.promptOf({prompt_commit: 'def'}), 'def');
  assert.equal(M.promptOf({}), null);
});

test('provenanceHtml escapes the text and explains the line in its title', () => {
  const html = V.provenanceHtml({routine: '<b>x</b>', model: '"q"', at: '2026-10-14T03:30:00Z'});
  assert.match(html, /^<p class="provenance" title="Who wrote this text and from which prompt; opinion, not data\.">/);
  assert.doesNotMatch(html, /<b>x/);
});

test('an empty Saved experiments panel says so once, with no "— trials" tag or "0 of 0" line', () => {
  const html = V.researchPage({leaderboard: {experiments: []}}, {embedded: true}, {});
  assert.match(html, /No saved experiments in this read\./);
  assert.doesNotMatch(html, /— trials|0 of 0 saved|Nothing here/);
  assert.doesNotMatch(html, /Qualified 0|All 0/, 'no stage filter over an empty list');
  assert.match(V.researchPage({leaderboard: {experiments: [], total_trials: 12}}, {embedded: true}, {}), /12 trials/);
});

test('every key in the help list reads in sentence case', () => {
  for (const [, label] of V.HELP) assert.match(label, /^[A-Z]/, label);
});

test('a working order size under $100 is an estimate in whole dollars, like every other row', () => {
  const d = desk(); d.plan.value = {...d.plan.value, orders: [{symbol: 'IEF', side: 'buy', type: 'market', notional: 71.09}]};
  assert.equal(M.workingOrders(d).find(r => r.symbol === 'IEF').size, '≈ $71');
});

test('an empty System says "no jobs" and "no errors" once, with no 0 count tag beside it', () => {
  const html = V.systemPage({sources: [], marketdata: {health: []}}, undefined, {lines: [], n: 0});
  assert.match(html, /No jobs, sources or feeds reported yet\./);
  assert.match(html, /No errors in the last 24 hours\./);
  assert.doesNotMatch(html, /0 in 24 h|class="v-tag">0</);
});

test('keys guide: one chip per key, "/" between alternatives, a lone "/" is the command bar key', () => {
  assert.equal(V.helpKeys('j / k  ↑ / ↓'), '<kbd>j</kbd><span class="kbd-or">/</span><kbd>k</kbd><span class="kbd-gap"></span><kbd>↑</kbd><span class="kbd-or">/</span><kbd>↓</kbd>');
  assert.equal(V.helpKeys('/'), '<kbd>/</kbd>');
  assert.equal(V.helpKeys('1–6'), '<kbd>1–6</kbd>');
});

test('a research sleeve named by its experiment slug reads as words; a plain name and the slug title stay', () => {
  assert.equal(M.edgeLabel('etf-tsmom-ls-presample-replication'), 'ETF momentum L/S presample replication');
  assert.equal(M.edgeLabel('crypto-trend-atr-stop'), 'Crypto trend volatility stop');
  assert.equal(M.edgeLabel('Crypto trend'), 'Crypto trend');
  assert.equal(M.edgeLabel(null), null);
});

test('saved experiment slugs read in words with their acronyms; the slug stays in the hover', () => {
  assert.equal(M.edgeLabel('spy-putwrite-vrp'), 'SPY put-write VRP');
  assert.equal(M.edgeLabel('xsmom-crypto'), 'Cross-sectional momentum crypto');
  assert.equal(M.edgeLabel('rsi2-pullback'), 'RSI(2) pullback');
  assert.equal(M.edgeLabel('halloween'), 'halloween');
});

test('System reconciliation: one line per window, last settled day first; a residual only when the total is complete', () => {
  const block = over => ({status: 'partial', window: {start: '2026-10-22T00:00:57Z', end: '2026-10-23T00:00:07Z'},
    sources: {opening: {status: 'complete'}, fees: {status: 'partial', reason: 'ledger_fee_not_in_activity_stream:5'}, allocations: {status: 'unavailable', reason: 'not read'}},
    cash: {status: 'partial', reason: 'fees:partial', opening: 70639.29, closing: 70132.19, residual: null, balanced: null, lines: {trades: {n: 12}}},
    orders: {total: 263, reconciled: 175}, ...over});
  const day = V.reconciliationLine('Last settled day', block());
  assert.equal(day.text, 'cash $70,639 → $70,132 · 12 trades · 175 of 263 orders matched · no residual yet: fees incomplete');
  assert.equal(day.warn, false); assert.deepEqual(day.open.map(s => s.name), ['fees', 'strategy allocations']);
  const done = V.reconciliationLine('x', block({status: 'complete', cash: {status: 'complete', opening: 1, closing: 2, residual: 0, balanced: true}}));
  assert.match(done.text, /· balanced$/); assert.equal(done.ok, true);
  const off = V.reconciliationLine('x', block({status: 'complete', cash: {status: 'complete', opening: 1, closing: 2, residual: -3.5, balanced: false}}));
  assert.match(off.text, /residual −\$3\.50$/); assert.equal(off.warn, true);
  assert.equal(V.reconciliationLine('x', {error: 'boom'}).warn, true);
  const html = V.reconciliationPanel({reconciliation_day: block(), reconciliation: block({status: 'partial'})});
  assert.ok(html.indexOf('Last settled day') < html.indexOf('Today so far'));
  assert.match(html, /Why not complete[\s\S]*ledger_fee_not_in_activity_stream/);
  assert.match(html, /Reconciliation compares the bot's own record of trades and cash with what the broker reports; a gap means the desk's figures cannot be trusted/);
  assert.match(html, /<a href="https:\/\/github\.com\/example-owner\/polymarket-research-desk\/issues\/372"/);
  assert.match(html, /<p class="recon-status"><b class="st st-warn">PENDING<\/b> Gap: <b>pending complete sources<\/b><\/p>/);

  const passHtml = V.reconciliationPanel({reconciliation_day: block({status: 'complete', cash: {status: 'complete', opening: 100, closing: 100, residual: 0, balanced: true}})});
  assert.match(passHtml, /<b class="st st-pass">PASS<\/b> Gap: <b>\$0\.00<\/b>/);

  const failHtml = V.reconciliationPanel({reconciliation_day: block({status: 'complete', cash: {status: 'complete', opening: 100, closing: 96.5, residual: -3.5, balanced: false}})});
  assert.match(failHtml, /<b class="st st-bad">FAIL<\/b> Gap: <b>−\$3\.50<\/b>/);

  assert.equal(V.reconciliationPanel({}), '');
});

test('System links the CSV export under the sources table', () => {
  const html = V.systemPage({sources: [{name: 'Trader', status: 'fresh'}]});
  assert.match(html, /id="export">Download CSV: <a href="\/api\/export\?kind=fills" download>fills<\/a> · <a href="\/api\/export\?kind=orders" download>orders<\/a> · <a href="\/api\/export\?kind=positions" download>positions<\/a> · <a href="\/api\/export\?kind=trades" download>closed trades<\/a><\/p>/);
});

test('the top bar carries no account values, mood or clock (Tidy rule 1): they live on Desk, Markets and in the tooltip', () => {
  const shell = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  for (const gone of ['fitAccounts', "$('accounts')", "$('regime')", "$('clock')", "$('tape')", 'tapeHtml']) assert.ok(!shell.includes(gone), gone);
});

test('setHtml guards idempotent updates, preserves existing child DOM nodes, and re-renders when cleared or modified', () => {
  const child = {tagName: 'SPAN', textContent: 'Initial'};
  const container = {innerHTML: '', children: []};

  // Initial render sets innerHTML and _lastHtml
  assert.equal(V.setHtml(container, '<span>Initial</span>'), true);
  assert.equal(container.innerHTML, '<span>Initial</span>');
  assert.equal(container._lastHtml, '<span>Initial</span>');
  container.children = [child];

  // Idempotent re-render with identical HTML avoids tearing down child DOM
  assert.equal(V.setHtml(container, '<span>Initial</span>'), false);
  assert.equal(container.children[0], child);

  // Externally cleared container (container.innerHTML = '', container.children = []) must re-render
  container.innerHTML = '';
  container.children = [];
  assert.equal(V.setHtml(container, '<span>Initial</span>'), true);
  assert.equal(container.innerHTML, '<span>Initial</span>');
  assert.equal(container._lastHtml, '<span>Initial</span>');
  container.children = [{tagName: 'SPAN', textContent: 'Initial'}];

  // Mutated child state / new HTML string re-renders as expected
  assert.equal(V.setHtml(container, '<span>Updated</span>'), true);
  assert.equal(container.innerHTML, '<span>Updated</span>');
  assert.equal(container._lastHtml, '<span>Updated</span>');

  // Null container and empty string handling
  assert.equal(V.setHtml(null, '<div></div>'), false);
  const empty = {innerHTML: 'old', children: []};
  assert.equal(V.setHtml(empty, ''), true);
  assert.equal(empty.innerHTML, '');
  assert.equal(V.setHtml(empty, ''), false);

  // v2.js retains render guard and uses V.setHtml for container refreshes
  const shell = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(shell, /page\._lastHtml === html && \(page\.children \? page\.children\.length > 0 : page\.childNodes\?\.length > 0\)/);
  assert.match(shell, /V\.setHtml\(\$\('workspace-source-detail'\)/);
});

test('patchPageSections diffs sections at section level, preserves unchanged node identities and scroll positions, and falls back on structure change', () => {
  // Mock element builder for Node test environment
  function mockElement(tag, {id = '', cls = '', html = '', outer = '', scrollKey = '', scrollTop = 0} = {}) {
    const el = {
      tagName: tag.toUpperCase(),
      id,
      className: cls,
      innerHTML: html,
      dataset: scrollKey ? {scrollKey} : {},
      scrollTop,
      getAttribute(attr) {
        if (attr === 'id') return this.id || null;
        if (attr === 'class') return this.className || null;
        if (attr === 'data-scroll-key') return this.dataset.scrollKey || null;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '[data-scroll-key]') {
          const list = [];
          if (this.dataset?.scrollKey) list.push(this);
          for (const ch of this.children || []) {
            list.push(...ch.querySelectorAll(selector));
          }
          return list;
        }
        return [];
      },
      children: [],
      replaceChild(newChild, oldChild) {
        const idx = this.children.indexOf(oldChild);
        if (idx !== -1) {
          this.children[idx] = newChild;
          return oldChild;
        }
        return null;
      }
    };
    Object.defineProperty(el, 'outerHTML', {
      get() {
        if (outer) return outer;
        const idAttr = this.id ? ` id="${this.id}"` : '';
        const clsAttr = this.className ? ` class="${this.className}"` : '';
        return `<${tag.toLowerCase()}${clsAttr}${idAttr}>${this.innerHTML}</${tag.toLowerCase()}>`;
      }
    });
    return el;
  }

  // Set up mock DOM document
  const mockDoc = {
    createElement(tag) {
      if (tag === 'template') {
        const tmpl = {
          content: { children: [] },
          set innerHTML(markup) {
            const matches = [...markup.matchAll(/<section(?:\s+class="([^"]*)")?(?:\s+id="([^"]*)")?>([\s\S]*?)<\/section>/g)];
            if (matches.length) {
              this.content.children = matches.map(m => {
                const cls = m[1] || '', id = m[2] || '', inner = m[3] || '';
                const sec = mockElement('section', {id, cls, html: inner});
                const scrollMatch = inner.match(/data-scroll-key="([^"]+)"/);
                if (scrollMatch) {
                  const scrollChild = mockElement('div', {scrollKey: scrollMatch[1], scrollTop: 0});
                  sec.children.push(scrollChild);
                }
                return sec;
              });
            } else {
              const divMatch = markup.match(/<div(?:\s+class="([^"]*)")?>([\s\S]*?)<\/div>/);
              if (divMatch) {
                this.content.children = [mockElement('div', {cls: divMatch[1] || '', html: divMatch[2] || ''})];
              } else {
                this.content.children = [];
              }
            }
          }
        };
        return tmpl;
      }
      return mockElement(tag);
    }
  };

  const container = mockElement('div');
  container.ownerDocument = mockDoc;

  // Build initial sections
  const sec1 = mockElement('section', {id: 's1', cls: 'v-panel', html: '<p>A</p>'});
  const sec1Scroll = mockElement('div', {scrollKey: 'scroll-s1', scrollTop: 75});
  sec1.children.push(sec1Scroll);

  const sec2 = mockElement('section', {id: 's2', cls: 'v-panel', html: '<p>B static</p>'});
  container.children = [sec1, sec2];
  container._lastHtml = '<section class="v-panel" id="s1"><p>A</p><div data-scroll-key="scroll-s1"></div></section><section class="v-panel" id="s2"><p>B static</p></section>';

  // Incoming HTML where only section s1 changes, and section s2 is identical
  const nextHtml = '<section class="v-panel" id="s1"><p>A updated</p><div data-scroll-key="scroll-s1"></div></section><section class="v-panel" id="s2"><p>B static</p></section>';

  const changed = patchPageSections(container, nextHtml);
  assert.equal(changed, true);
  assert.equal(container.children.length, 2);

  // Section 2 was unchanged: exact DOM node identity must be preserved!
  assert.equal(container.children[1], sec2);

  // Section 1 was changed: new node was replaced in place
  assert.notEqual(container.children[0], sec1);
  assert.equal(container.children[0].id, 's1');
  assert.equal(container.children[0].innerHTML, '<p>A updated</p><div data-scroll-key="scroll-s1"></div>');

  // Scroll position inside replaced section s1 must be preserved
  const restoredScrollEl = container.children[0].querySelectorAll('[data-scroll-key]')[0];
  assert.equal(restoredScrollEl.scrollTop, 75);

  // Idempotent re-render with identical nextHtml returns false and touches nothing
  assert.equal(patchPageSections(container, nextHtml), false);
  assert.equal(container.children[1], sec2);

  // Fallback when switching view / structure changes (e.g. non-section top-level or differing section count)
  const viewSwitchHtml = '<div class="markets-concentrated"><p>Markets</p></div>';
  let innerHtmlCalled = false;
  Object.defineProperty(container, 'innerHTML', {
    set(val) {
      innerHtmlCalled = true;
      this._inner = val;
    },
    get() { return this._inner || ''; }
  });

  const switched = patchPageSections(container, viewSwitchHtml);
  assert.equal(switched, true);
  assert.equal(innerHtmlCalled, true);
  assert.equal(container._lastHtml, viewSwitchHtml);

  // v2.js calls patchPageSections for page
  const shell = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(shell, /patchPageSections\(page,\s*html\)/);
});


test('crypto market structure ribbon displays real-time mids, dislocation, and active venues', () => {
  const rows = [
    {symbol: 'BTC', ref_mid: 91234.5, change_24h: 0.024, dislocation_bps: 12.5, quotes: {okx: {funding_ann: 0.1}, bybit: {funding_ann: 0.08}}},
    {symbol: 'ETH', ref_mid: 2650.0, change_24h: -0.012, dislocation_bps: 18.2, quotes: {okx: {funding_ann: 0.05}}},
  ];
  const ribbonHtml = V.cryptoMarketRibbon(rows);
  assert.match(ribbonHtml, /class="market-ribbon"/);
  assert.match(ribbonHtml, /BTC/);
  assert.match(ribbonHtml, /91,235/);
  assert.match(ribbonHtml, /\+2\.4%/);
  assert.match(ribbonHtml, /ETH/);
  assert.match(ribbonHtml, /2,650/);
  assert.match(ribbonHtml, /[−-]1\.2%/);
  assert.match(ribbonHtml, /Max Disloc/);
  assert.match(ribbonHtml, /18\.2 bp/);
  assert.match(ribbonHtml, /Venues/);
  assert.match(ribbonHtml, /3 active/);

  assert.equal(V.cryptoMarketRibbon([]), '');
  assert.equal(V.cryptoMarketRibbon(null), '');

  const boardHtml = V.cryptoBoard({rows}, {open: null});
  assert.match(boardHtml, /^<div class="market-ribbon"/);
  assert.match(boardHtml, /id="cross-table"/);
});


test('visual suite: regime score chart and treasury yield curve SVGs render without style attributes', () => {

  // 2. Treasury Yield Curve
  const rates = {
    curve: [
      {tenor: '1M', yield_pct: 4.85},
      {tenor: '3M', yield_pct: 4.70},
      {tenor: '6M', yield_pct: 4.55},
      {tenor: '1Y', yield_pct: 4.30},
      {tenor: '2Y', yield_pct: 4.10},
      {tenor: '5Y', yield_pct: 3.95},
      {tenor: '10Y', yield_pct: 4.25},
      {tenor: '30Y', yield_pct: 4.50},
    ],
    spreads: {'2s10s_bp': 15.0, '3m10y_bp': -45.0}
  };
  const curveHtml = V.treasuryCurveSvg(rates);
  assert.match(curveHtml, /class="treasury-curve-svg"/);
  assert.match(curveHtml, /viewBox="0 0 280 64"/);
  assert.match(curveHtml, /class="curve-line"/);
  assert.match(curveHtml, /class="curve-pt"/);
  assert.match(curveHtml, /10Y/);
  assert.match(curveHtml, /INVERTED 3m10y/);
  assert.doesNotMatch(curveHtml, /\sstyle=/);

  // When 2s10s is inverted
  const invRates = {
    curve: rates.curve,
    spreads: {'2s10s_bp': -14.2, '3m10y_bp': -20.0}
  };
  const invHtml = V.treasuryCurveSvg(invRates);
  assert.match(invHtml, /INVERTED 2s10s [−-]14\.2 bp/);
  assert.doesNotMatch(invHtml, /\sstyle=/);

  assert.equal(V.treasuryCurveSvg(null), '');
  assert.equal(V.treasuryCurveSvg({curve: []}), '');
  assert.equal(V.treasuryCurveSvg({curve: [{tenor: '1M', yield_pct: 4.5}]}), '');
});

test('visual suite: book imbalance, order depth ladder, and fill timeline ribbon render without style attributes', () => {
  // 1. Book Imbalance Micro Bar
  const imbHtml = V.bookImbalanceSvg(650, 350);
  assert.match(imbHtml, /class="book-imbalance"/);
  assert.match(imbHtml, /viewBox="0 0 36 6"/);
  assert.match(imbHtml, /class="imb-bid"/);
  assert.match(imbHtml, /class="imb-ask"/);
  assert.match(imbHtml, /65% bid/);
  assert.doesNotMatch(imbHtml, /\sstyle=/);

  assert.equal(V.bookImbalanceSvg(0, 0), '');
  assert.equal(V.bookImbalanceSvg(null, null), '');

  // 2. Order Depth Ladder
  const ladderBuy = V.orderDepthLadderSvg({side: 'buy', action: 'buy limit'});
  assert.match(ladderBuy, /class="order-depth-ladder"/);
  assert.match(ladderBuy, /class="ladder-track"/);
  assert.match(ladderBuy, /class="ladder-peg"/);
  assert.doesNotMatch(ladderBuy, /\sstyle=/);

  const ladderLimit = V.orderDepthLadderSvg({limit: 101.5, action: 'sell limit'}, {bid: 100.0, ask: 102.0});
  assert.match(ladderLimit, /class="ladder-peg"/);
  assert.doesNotMatch(ladderLimit, /\sstyle=/);

  assert.equal(V.orderDepthLadderSvg(null), '');

  // 3. Fill Timeline Ribbon
  const fills = [
    {symbol: 'SPY', side: 'buy', qty: 50, price: 580.5, slip_bps: -1.2},
    {symbol: 'QQQ', side: 'sell', qty: 100, price: 490.2, slip_bps: 2.5},
    {symbol: 'BTC', side: 'buy', qty: 0.5, price: 91000, slip_bps: 0.0},
  ];
  const ribbonHtml = V.fillTimelineRibbon(fills);
  assert.match(ribbonHtml, /class="fill-timeline-ribbon"/);
  assert.match(ribbonHtml, /viewBox="0 0 480 32"/);
  assert.match(ribbonHtml, /class="ribbon-baseline"/);
  assert.match(ribbonHtml, /class="ribbon-fill-buy"/);
  assert.match(ribbonHtml, /class="ribbon-fill-sell"/);
  assert.match(ribbonHtml, /SPY/);
  assert.match(ribbonHtml, /QQQ/);
  assert.doesNotMatch(ribbonHtml, /\sstyle=/);

  assert.equal(V.fillTimelineRibbon([]), '');
  assert.equal(V.fillTimelineRibbon(null), '');
});
test('visual suite: hero execution cockpit, slippage ribbon, and latency bars render without style attributes', () => {
  // 1. Slippage Distribution Ribbon
  const slipDist = {
    p10: -1.2, p25: -0.4, p50: 0.5, p75: 1.8, p90: 3.2, p99: 6.5, min: -2.5, max: 8.0,
  };
  const slipSvg = V.slippageRibbonSvg(slipDist);
  assert.match(slipSvg, /class="slippage-ribbon-svg"/);
  assert.match(slipSvg, /viewBox="0 0 480 48"/);
  assert.match(slipSvg, /class="slip-zero-line"/);
  assert.match(slipSvg, /class="slip-bg-improve"/);
  assert.match(slipSvg, /class="slip-bg-drag"/);
  assert.match(slipSvg, /class="slip-iqr"/);
  assert.match(slipSvg, /class="slip-whisker"/);
  assert.match(slipSvg, /P50 \+0\.5/);
  assert.match(slipSvg, /0 bp \(Mid\)/);
  assert.doesNotMatch(slipSvg, /\sstyle=/);
  assert.equal(V.slippageRibbonSvg(null), '');
  assert.equal(V.slippageRibbonSvg({}), '');

  // 2. Venue Latency Benchmarks
  const venues = {
    alpaca: { latency_p50: 35.0, count: 50 },
    bybit: { latency_p50: 60.0, count: 40 },
    okx: { latency_p50: 55.0, count: 30 },
  };
  const latSvg = V.latencyBarsSvg(venues);
  assert.match(latSvg, /class="latency-bars-svg"/);
  assert.match(latSvg, /Alpaca/);
  assert.match(latSvg, /Bybit Demo/);
  assert.match(latSvg, /OKX Demo/);
  assert.match(latSvg, /35 ms/);
  assert.match(latSvg, /60 ms/);
  assert.match(latSvg, /55 ms/);
  assert.match(latSvg, /class="lat-bar-fill lat-bar-alpaca"/);
  assert.match(latSvg, /class="lat-bar-fill lat-bar-bybit"/);
  assert.match(latSvg, /class="lat-bar-fill lat-bar-okx"/);
  assert.doesNotMatch(latSvg, /\sstyle=/);
  assert.equal(V.latencyBarsSvg(null), '');
  assert.equal(V.latencyBarsSvg({}), '');

  // 3. Hero Execution Cockpit Panel
  const execData = {
    status: 'ok',
    count: 120,
    measured: 110,
    slippage_bp: slipDist,
    latency_ms: { p50: 42.0, p90: 85.0, p99: 140.0 },
    price_improvement: { count: 38, volume_pct: 34.5, avg_improvement_bp: 1.4 },
    venues,
  };
  const cockpit = V.executionCockpitPanel(desk(), execData);
  assert.match(cockpit, /id="cockpit"/);
  assert.match(cockpit, /Execution quality/);
  assert.match(cockpit, /35% of volume filled better than mid, avg \+1\.4 bp/);
  assert.match(cockpit, /class="price-improvement-badge gain"/);
  assert.match(cockpit, /Median price vs mid<\/span><span class="cockpit-stat-val drag">\+0\.5/, 'the median, not the percentile tails');
  assert.match(cockpit, /Fills measured<\/span><span class="cockpit-stat-val">110 <small>of 120/);
  assert.doesNotMatch(cockpit.match(/cockpit-stats-strip[\s\S]*?<div class="cockpit-grid"/)[0], /P10|P25|P75|P99|Median P50/, 'the strip has no percentile tails');
  assert.match(cockpit, /Price vs mid/);
  assert.match(cockpit, /Venue latency benchmarks/);
  assert.match(cockpit, /Median 42 ms/);
  assert.match(cockpit, /class="slippage-ribbon-svg"/);
  assert.match(cockpit, /class="latency-bars-svg"/);
  assert.doesNotMatch(cockpit, /\sstyle=/);
  assert.doesNotMatch(cockpit, /lat-basis/);
  // #2981: Kalshi's order-to-fill latency is mostly the resting window of its limit orders, and the page says so
  const kalshiExec = {...execData, venues: {...venues, kalshi: {count: 50, latency_p50: 405795, slippage_p50: 125.7,
    basis: {latency: 'order sent to fill: entries are limit orders resting up to 10 min'}}}};
  assert.match(V.executionCockpitPanel(desk(), kalshiExec),
    /<p class="cap lat-basis" data-venue="kalshi">Kalshi: order sent to fill: entries are limit orders resting up to 10 min\.<\/p>/);

  // 4. Integrated Execution Page prominent placement
  const pageHtml = V.executionPage(desk(), [], {open: "probes"}, execData);  // the Costs segment
  assert.match(pageHtml, /id="cockpit"/);
  assert.match(pageHtml, /35% of volume filled better than mid/);
  assert.doesNotMatch(pageHtml, /\sstyle=/);
});

test('visual suite: the strategy detail renders without style attributes', () => {
  // The strategy detail and its legend
  const deskData = {
    at: '2026-10-27T12:00:00Z',
    alphas: [
      {
        id: 'strat-1',
        name: 'Momentum Trend',
        state: 'PASS',
        hypothesis: 'Cross-asset momentum',
        venues: [{id: 'alpaca', role: 'execute'}],
        allocation: 0.20,
        risk: {drawdown: -0.044, kill: -0.20, used: 0.22},
        forward_fill: {since: '2026-09-01T00:00:00Z', status: 'reconciled', series: [['2026-09-01', 0], ['2026-09-02', 0.02], ['2026-09-03', 0.03]], fill_nav: [['2026-09-01', 1], ['2026-09-02', 1.02], ['2026-09-03', 1.03]]},
        forward: {series: [['2026-09-01', 0], ['2026-09-02', 0.02], ['2026-09-03', 0.03]], unit: 'return', n: 3, since: '2026-09-01T00:00:00Z'},
        backtest: {holdout_sharpe: 1.2, t: 2.1, dsr: 0.95},
        gate: [],
      }
    ],
    accounts: {},
  };
  const alphaPageHtml = V.sleevesPanel(deskData, {open: M.sleeveKey('strat-1'), venue: 'all', state: 'all'});
  // The drawdown against the kill has one home, the row's meter (UI_SPEC "Sleeves": the Desk's killReading, amber from
  // 50%); the detail draws no second gauge with its own colours and arithmetic.
  assert.doesNotMatch(alphaPageHtml, /kill-gauge|Buffer Remaining|DISTANCE TO KILL/);
  assert.doesNotMatch(alphaPageHtml, /#10b981|#f59e0b|#ef4444/);
  assert.match(alphaPageHtml, /Solid: actual value\. Dashed: planned value, which the loss limit reads\. Lower pane: planned minus actual/);
  assert.doesNotMatch(alphaPageHtml, /\sstyle=/);

  // 4. Research workspace page with audit-proofs at bottom
  const wsHtml = V.researchWorkspacePage(deskData, null, {open: null, venue: 'all', state: 'all', stage: 'all'});
  assert.doesNotMatch(wsHtml, /audit-proofs|How the numbers are tested|Deflated Sharpe Ratio \(DSR\) Formulation|MinTRL/, 'no method note states a formula the code does not compute');
  assert.doesNotMatch(wsHtml, /\sstyle=/);
});

test('Research sleeves table details each sleeve: what it trades, why, record and next action without cutoff (issue #1780)', () => {
  const d = desk();
  const html = V.sleevesPanel(d, {venue: 'all', state: 'all'});
  assert.match(html, /<th scope="col" class="rs-what">What it trades<\/th>/);
  assert.match(html, /<th scope="col" class="rs-why">Why<\/th>/);
  assert.match(html, /<th scope="col"[^>]*>Record<\/th>/);
  assert.match(html, /<th scope="col" class="rs-next">Next action<\/th>/);
  assert.match(html, /\brs-what\b/);
  assert.match(html, /\brs-why\b/);
  assert.match(html, /\brs-record\b/);
  assert.match(html, /\brs-next\b/);
  assert.doesNotMatch(html, /undefined|null|\[object Object\]/);
});

test('Research folds: Saved experiments and the AI analyst; the sleeve monitor replaces the Strategies fold and the proofs are gone (issue #1774)', () => {
  const d = desk(), r = {leaderboard: {total_trials: 10, generated_at: new Date().toISOString(), experiments: [{experiment: 'etf-sma-trend', hypothesis: 'Trend persists', verdict: 'PASS', live: true}]}};
  const ws = V.researchWorkspacePage(d, r, {open: null, venue: 'all', state: 'all', stage: 'all', homes: DV.researchHomes(d, {})});
  assert.match(ws, /data-session-disclosure="research-experiments"/);
  assert.match(ws, /data-session-disclosure="research-ai-analyst"/);
  assert.doesNotMatch(ws, /research-strategies|audit-proofs|How the numbers are tested|Strategies and the road to real money/);
  assert.match(ws, /Saved experiments/);
});
