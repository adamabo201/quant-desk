// Terminal improvements batch 1 (the 2026-09-26 design audit on #108; issue #80's UI items): misleading
// answers, the Settings page, Request links, Execution's cost checks and fills per order, and no stale or
// misattributed figure after a failed read. Fixture shapes and numbers are production's /api/desk of 2026-09-26.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as S from './settings.js';
import {requestUrl, requestLink, REPO} from './request.js';
import {positionIdeas, ideaLevels, referenceLines, chartPlanContext, accountEvidenceUnavailable} from './charts.js';
import {chartSymbol} from './market.js';
// The strategy list with one row open: the only place a sleeve's detail renders.
const sleeves = (d, ui = {}) => V.sleevesPanel(d, {...ui, open: ui.open ? M.sleeveKey(ui.open) : ui.open});

const at = '2026-09-26T12:41:23Z';
M.setNow(() => Date.parse(at));
const read = f => readFileSync(new URL('./' + f, import.meta.url), 'utf8');
const alpha = (id, over = {}) => ({id, name: id, family: 'trend', edge: 'e', hypothesis: 'h', venues: [{id: 'alpaca', role: 'execute'}], structure: 'single', state: 'PASS',
  allocation: 0.56, cap: null, risk: {drawdown: 0, kill: null}, forward: {n: 1, pnl: 0, t: null, since: at, unit: 'return', series: []}, backtest: {holdout_sharpe: 0.97, t: 3.06, dsr: 0.97},
  gate: [], next: {at: null, text: 'rebalance'}, experiment: id, ...over});
const desk = () => ({
  at, source: '3134702abcdef',
  bot: {execute: true, heartbeat: at},
  accounts: {
    alpaca_strategy: {status: 'current', asOf: at, equity: 100040.36, dayChangeUSD: 9.39},
    positions_index: [{symbol: 'BTCUSD', asset_class: 'crypto', side: 'long', qty: 0.07, current_price: 84133, market_value: 5889, unrealized_pl: 4.5, owners: ['crypto-trend', 'crypto-trend-basket']},
      {symbol: 'MSFT', asset_class: 'us_equity', side: 'long', qty: 3, current_price: 520, market_value: 1560, unrealized_pl: 10.68, owners: ['ai-ideas']}],
    kalshi_demo: {at, balance: {total_usd: 861.928, portfolio_value_usd: 17.55, equity_usd: 880.603},
      positions: [{ticker: 'KXPAYROLLS-26SEP-T100000', side: 'YES', contracts: 45, avg_price: 0.39, mark: 0.415, value: 18.68, pnl: 1.13}]},
    perps: {venue: 'okx_demo', env: 'demo', label: 'OKX demo: demo fills, not evidence of an edge', mode: 'trading', at, equity_budget: 5000, budget_setting: 5000, equity: 5000.12, leverage: 2, positions: []},
    okx_demo: {env: 'demo', at, equity: 5000.12, day_pl: null, open_pl: 0.28, baseline_pl: null, error: null, keys: true,
      positions: [{symbol: 'BTC-USDT-SWAP', side: 'long', qty: 0.01, value: 841, pnl: 0.28, owners: ['crypto-trend']}]},
    binance_testnet: {env: 'testnet', at, equity: null, day_pl: null, open_pl: null, baseline_pl: 0.0, error: null, keys: true, positions: []},
    bybit_demo: {env: 'demo', at, equity: 50000.0, day_pl: null, open_pl: 0.0, baseline_pl: null, error: null, keys: true, positions: []},
    ai_ideas: {ideas: {msft: {symbol: 'MSFT', venue: 'alpaca', side: 'long', entry_price: 516.44, stop_pct: 4, target_pct: 7, status: 'open'},
      btc: {symbol: 'BTCUSD', venue: 'alpaca', side: 'long', entry_price: 80000, stop_pct: 5, target_pct: 10, status: 'open'}},
      exit_reviews_ignored: {n: 2, recent: [{at, symbol: 'MSFT', why: 'no sleeve/idea_id', open_ids: ['msft']}]}, limits: {allocation: 0.05, max_idea_share: 0.4, kill_drawdown: -0.15},
      alpha: {n: 0, mean_pct: null, t: null, basis: 'fill-minute bar', n_all: 0, fallback_share: null, fallback_review: false}},
  },
  analyst: {reviews: {at, items: [], summary: 's', rejected_total: 1}},
  ai_ideas: {limits: {allocation: 0.05, max_idea_share: 0.4, kill_drawdown: -0.15},
    exit_reviews_ignored: {n: 2, recent: [{at, symbol: 'MSFT', why: 'no sleeve/idea_id', open_ids: ['msft']}]},
    alpha: {n: 0, mean_pct: null, t: null, basis: 'fill-minute bar', n_all: 0, fallback_share: null, fallback_review: false}},
  hedge: {venue: 'okx_demo', coins: [], limits: {band: 0.3, min_notional: 100, stop_before_settle_min: 15, equity_cap: 1}},
  kalshi_trading: {mode: 'demo', limits: {per_order: 0.02, per_event: 0.06, open: 0.5, kelly: 0.25}, rules: 'quarter-Kelly', orders: [], sources: {'KXPAYROLLS-26SEP-T100000': 'cross_venue'}},
  plan: {value: {limits: {incubation: {allocation: 0.1, kill_drawdown: -0.25}, max_sleeve_share: 0.7,
    allocation_caps: {'etf-tsmom-ls': {max: 0.1, decided: '2026-09-26', by: 'user', reason: 'PBO 0.89', freed_to: ['etf-sma-trend'], kill: -0.25}},
    cash_share: {share: 0.14, reason: '70% single-sleeve cap binds; freed by the etf-tsmom-ls cap'}}}},
  settings: {env: {LAB_LIVE_EXECUTE: {value: true, default: false}, KALSHI_DEMO_TRADING: {value: true, default: true}, OKX_PERPS_TRADE: {value: true, default: false},
    BYBIT_PERPS_TRADE: {value: false, default: false}, KALSHI_PERPS_TRADE: {value: false, default: false}, PERPS_VENUE: {value: 'okx', default: 'okx'},
    PERPS_MIRROR: {value: true, default: true}, PERPS_BUDGET_USD: {value: 5000, default: 1000}, PERPS_LEVERAGE: {value: 2, default: 2}, DAILY_LOSS_LIMIT_PCT: {value: 3, default: 3}, MAX_ORDER_NOTIONAL_USD: {value: 25000, default: 25000}},
  earn_first: ['event_consensus', 'weather_fair', 'crypto_fair'],
    llm_spend: {month: '2026-10', usd: 3.2, credit_usd: 200, jobs: [{job: 'forecaster', usd: 3.2}]}},
  alphas: [alpha('etf-sma-trend'), alpha('crypto-trend', {state: 'INCUBATE', allocation: 0.1, risk: {drawdown: 0, kill: -0.25, used: 0}, gate: [{label: 'forward months', value: 0, need: 6, ok: false}]}),
    alpha('crypto_fair', {family: 'event', state: 'SHADOW', allocation: null, forward: {n: 699, pnl: -3.1548, t: -0.31, unit: 'USD per contract', series: []}}),
    alpha('asset_fair', {family: 'event', state: 'DEMO', allocation: null, forward: {n: 157, pnl: -11.93, t: -2.57, unit: 'USD per contract', series: []}}),
    alpha('cross_venue', {family: 'cross', state: 'DEMO', allocation: null, forward: {n: 0, pnl: 0, t: null, unit: 'USD per contract', series: []}}),
    alpha('event_consensus', {family: 'cross', state: 'SHADOW', allocation: null}),
    alpha('news_drift', {family: 'ai', state: 'SHADOW', allocation: null, forward: {n: 31, pnl: -0.0782, t: -3.41, unit: 'return per $1 notional', series: []}}),
    alpha('ai-ideas', {family: 'ai', state: 'AI', allocation: 0.05, risk: {drawdown: -0.0008, kill: -0.15, used: 0.0053}, forward: {n: 0, noun: 'closed ideas', pnl: 0, t: null, unit: 'return', series: []}}),
    alpha('kalshi-hedge', {family: 'overlay', state: 'OVERLAY', allocation: null})],
  venues: [{id: 'alpaca', name: 'Alpaca', env: 'paper', keys: true, orders_24h: 27, fills_n: 4, quality: {n: 4, unit: 'bps', median_slip_bps: 0.15, since: '2026-09-26T12:00:21Z', series: []}, readiness: {stage: 'demo', checks: []}},
    {id: 'kalshi', name: 'Kalshi', env: 'demo', keys: true, orders_24h: 235, fills_n: 0, quality: {n: 0, unit: 'c', series: []}, readiness: {stage: 'demo', checks: []}},
    {id: 'binance', name: 'Binance', env: 'testnet', keys: true, orders_24h: 0, fills_n: 0, quality: {n: 0, series: []}, readiness: {stage: 'data', checks: []}},
    {id: 'bybit', name: 'Bybit', env: 'demo', keys: true, orders_24h: 0, fills_n: 0, quality: {n: 0, series: []}, readiness: {stage: 'data', checks: []}}],
  ledger: {fills_by_venue: {alpaca: 23, kalshi: 166}},
  cross_venue: {at, rows: [{symbol: 'BTC', ref_mid: 84133, best: {kind: 'funding', long: 'bybit', short: 'hyperliquid', gross_bps: 28.63, fees_bps: 40, net_bps: -11.5, tradeable: false}, quotes: {}}],
    events: [{question: 'Orioles vs Yankees', alpha: 'event_consensus', kalshi: {mid: 0.615}, polymarket: {mid: 0.485}, gap_c: -13, fee_c: 1.67, net_c: 10.83, tradeable: true, at: '2026-09-25T20:42:26Z', freshness: {state: 'delayed', as_of: '2026-09-25T20:42:26Z', age_min: 957.6, limit_min: 30}},
      {question: 'Payrolls above 100k', alpha: 'cross_venue', kalshi: {mid: 0.42}, polymarket: {mid: 0.522}, gap_c: 10.2, fee_c: 1.72, net_c: 7.48, tradeable: true, at: '2026-09-26T12:38:18Z', freshness: {state: 'live', as_of: '2026-09-26T12:38:18Z', age_min: 1.7, limit_min: 30}},
      {question: 'Canucks win', alpha: 'event_consensus', kalshi: {mid: 0.425}, polymarket: {mid: 0.5}, gap_c: 7.5, fee_c: 1.72, net_c: 5.28, tradeable: true, at: '2026-09-26T12:30:00Z', freshness: {state: 'live', as_of: '2026-09-26T12:30:00Z', age_min: 10, limit_min: 30}},
      {question: 'Fed cut', alpha: 'cross_venue', kalshi: {mid: 0.635}, polymarket: {mid: 0.645}, gap_c: 1, fee_c: 1.62, net_c: -1.12, tradeable: false, at: '2026-09-26T12:38:18Z', freshness: {state: 'live', as_of: '2026-09-26T12:38:18Z', age_min: 1.7, limit_min: 30}}]},
  probes: {value: {crypto: {probes: 3, last_at: '2026-09-26T12:00:19Z', avg_actual_cost_bps: 54.3993, model_cost_bps: 60, avg_slippage_vs_mid_bps: 1.516, avg_latency_ms: 457.5, last: {symbol: 'BTC/USD'}},
    equity: {probes: 1, last_at: '2026-09-25T15:30:10Z', avg_actual_cost_bps: 4.2889, model_cost_bps: 6, avg_slippage_vs_mid_bps: 1.98, avg_latency_ms: 2241, last: {symbol: 'SPY'}},
    kalshi: {probes: 1, last_at: '2026-09-25T07:54:52Z', fee_model_matches: true, cash_reconciles: true, avg_round_trip_cost_usd: 0.0403, last: {ticker: 'KXUFC', legs: [{latency_ms: 74}, {latency_ms: 41}]}},
    last_error: null, schedule_ny: {crypto: '08:00', kalshi: '09:00', equity: '11:30'}}, at, error: null},
});
const pulse = {totals: {alpaca: {equity: 100040.36, day_pl: 9.39, open_pl: 83.18}, kalshi_demo: {balance: 880.603, open_pl: 1.13}, perps: {venue: 'okx_demo', equity: 5000.12, open_pl: 0.28}}};

// ------------------------------------------------------------------ #9: misleading answers
test('Markets: no negative "best", and stale or shadow event quotes are out of the answer and off the board', () => {
  const d = desk();
  assert.equal(M.eventLive(d.cross_venue.events[0]), false); assert.equal(M.eventLive(d.cross_venue.events[1]), true);
  assert.equal(M.eventTraded(d.cross_venue.events[2], d), false); assert.equal(M.eventTraded(d.cross_venue.events[1], d), true);
  const board = V.eventsBoard(d.cross_venue, d);
  assert.doesNotMatch(board, /Orioles/);
  // #3350: the hidden quote's age and limit are the served ones (the page computes no age), and it gets no green net.
  assert.match(board, /1 quote hidden, not current prices: 1 past the 30 min limit \(oldest 16\.0 h old\)/); assert.doesNotMatch(board, /\+10\.8/);
  assert.match(board, /Payrolls above 100k · quote 2 min old/);
  const states = s => V.eventsBoard({events: d.cross_venue.events.slice(0, 1).map(e => ({...e, freshness: s}))}, d);
  assert.match(states({state: 'updating', as_of: 'x', age_min: 45, limit_min: 30}), /1 past the 30 min limit \(oldest 45 min old, 1 being updated now\)[\s\S]*No live quote\./);
  assert.match(states({state: 'unavailable', as_of: null, age_min: null, limit_min: 30}), /1 with no usable quote time/);
  assert.match(states(undefined), /1 with no usable quote time/);  // a payload without the field never reads as current
  assert.match(board, /Canucks[\s\S]*NOT TRADED/); assert.match(board, /title="Its edge trades nothing: tracked, not traded">\+5\.3/);
  assert.match(board, /<span class="up">\+7\.5<\/span>/);  // a traded quote above fees stays green
  // Venue evidence is deferred until More context opens. A served null snapshot
  // then reads as no market-data run yet, not a missing feature.
  const closed = V.marketsPage({cross_venue: null}, null, {board: 'crypto'});
  assert.match(closed, /<div data-market-more-context><\/div>/);
  assert.doesNotMatch(closed, /No market-data snapshot yet/);
  const opened = V.marketsPage({cross_venue: null}, null, {board: 'crypto', moreContext: true});
  assert.match(opened, /No market-data snapshot yet/);
  assert.doesNotMatch(opened, /not served yet: <code>cross_venue\.rows/);
});

test('Alpha: scanner means carry cents per contract; totals never masquerade as means', () => {
  const d = desk(), f = id => M.fwdPnl(d.alphas.find(a => a.id === id).forward);
  assert.equal(f('etf-sma-trend'), '0.00%');
  assert.equal(f('crypto_fair'), 'mean unavailable'); assert.equal(f('asset_fair'), 'mean unavailable');
  // Explicit synthetic mean fields exercise the additive contract without deriving a mean from the legacy sum.
  d.alphas.find(a=>a.id === 'crypto_fair').forward.mean=-.0049;
  d.alphas.find(a=>a.id === 'asset_fair').forward.mean=-.0604;
  assert.equal(f('crypto_fair'),'−0.49¢/ct');assert.equal(f('asset_fair'),'−6.04¢/ct');
  assert.equal(f('news_drift'), 'mean unavailable');
  d.alphas.find(a=>a.id === 'news_drift').forward.mean=-.02;
  assert.equal(f('news_drift'), '−2.0%/$1');
  assert.equal(M.fwdPnl({pnl: 0.125, unit: 'return'}), '+12.50%');
  assert.equal(M.fwdPnl({pnl: 0.4, unit: 'USD per $1 set'}), 'mean unavailable');
  assert.equal(M.fwdPnl({pnl: 0.4, mean: 0.02, unit: 'USD per $1 set'}), '+$0.02/set');
  assert.equal(M.unitText('USD per contract'), 'mean net cents per contract over settled signals');
  const html = sleeves(d, {open: 'asset_fair', venue: 'all', state: 'all'});
  assert.match(html, /mean net cents per contract over settled signals · — events \/ 157 ct · insufficient events for t/);
  assert.match(html, /−6.04¢\/ct · — events \/ 157 ct/);assert.doesNotMatch(html, /−\$11\.93\/ct/);
  assert.doesNotMatch(html, /undefined|NaN|\[object/);

});

test('Alpha: a PASS sleeve is not "a risk overlay", and missing kill data stays unavailable; only the overlay says overlay', () => {
  const d = desk();
  const pass = sleeves(d, {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  assert.doesNotMatch(pass, /risk overlay, not an edge/);
  assert.match(pass, /Passed the research gate on its one-time unseen-data test; no forward gate applies\./);
  assert.match(pass, /<dt>Loss limit<\/dt><dd>loss limit unavailable<\/dd>/);
  assert.match(sleeves(d, {open: 'kalshi-hedge', venue: 'all', state: 'all'}), /No gate: a risk overlay, not an edge\./);
  assert.match(sleeves(d, {open: 'crypto-trend', venue: 'all', state: 'all'}), /<dt>Loss limit<\/dt><dd>−25% drawdown<\/dd>/);
});

test('a failed desk read says it failed, with the last good read and the retry, and retries sooner than the poll', () => {
  assert.equal(M.readFailure(null), null);
  assert.equal(M.readFailure({failedAt: '2026-09-26T12:40:00Z', status: 'HTTP 502', lastOkAt: '2026-09-26T12:39:00Z', retryAt: Date.parse(at) + 5000}),
    'The desk read failed at 15:40 IL (HTTP 502); showing the read from 15:39 IL; retrying in 5 s.');
  assert.match(M.readFailure({failedAt: at, status: 'no response', lastOkAt: null}), /failed at 15:41 IL \(no response\); nothing to show yet\.$/);
  const js = read('v2.js');
  assert.doesNotMatch(js, /The desk payload failed to load/);
  assert.match(js, /M\.readFailure\(failures\.desk\)/);
  assert.match(js, /Math\.min\(20000, prev\?\.wait \? prev\.wait \* 2 : 5000\)/);  // 5 s, 10 s, 20 s: sooner than the 30 s poll
  assert.match(js, /return note \+ otherNote \+ pageBody\(d, open\)/);  // last good data stays beneath desk and related-source failures
});

test('header: known idle venues fold into "N idle" while legacy Binance preserves its account state', () => {
  const chips = M.accountChips(desk(), pulse);
  assert.deepEqual(chips.map(c => [c.code, c.idle]), [['ALP', false], ['KAL', false], ['BIN', false], ['OKX', false], ['BYB', true]]);
  // Only explicit, readable reference-only provenance removes Binance's money chip.
  const ref = desk(); ref.accounts.binance_testnet.status = 'reference_only';
  assert.equal(M.accountChips(ref, pulse).some(c => c.code === 'BIN'), false);
  ref.accounts.binance_testnet.error = 'read failed';
  const failed = M.accountChips(ref, pulse).find(c => c.code === 'BIN');
  assert.equal(failed.error, 'source failed'); assert.equal(failed.idle, false);
  // Missing positions are unknown, never evidence that another venue is idle.
  const unknown = desk(); delete unknown.accounts.bybit_demo.positions;
  assert.equal(M.accountChips(unknown, pulse).find(c => c.code === 'BYB').idle, false);
  // A venue with positions, orders, or P&L since its baseline is not idle; nor is the perps venue.
  const d = desk(); d.accounts.binance_testnet.baseline_pl = 3.2; d.venues[3].orders_24h = 4;
  assert.deepEqual(M.accountChips(d, pulse).filter(c => c.idle).map(c => c.code), []);
  const b = desk(); b.hedge.venue = 'bybit_demo'; b.accounts.perps.venue = 'bybit_demo';
  assert.equal(M.accountChips(b, pulse).find(c => c.code === 'BYB').idle, false);
});

test('Execution: Fills recorded counts the fill-quality record, of all fills where the ledger serves the count', () => {
  const html = V.venuesPanel(desk(), {open: null});
  // #3010: the column counts every recorded fill (not only those with a mid); the median names its own n.
  assert.match(html, /<th class="p2 n"[^>]*title="Fills in the fill-quality record[^"]*">Fills recorded<\/th>/);
  assert.match(html, /<small>bp, n=4<\/small>/);
  assert.match(html, />4 <small>of 23<\/small></); assert.match(html, />0 <small>of 166<\/small></);
  const d = desk(); delete d.ledger;
  assert.match(V.venuesPanel(d, {open: null}), /<td class="p2 n">4<\/td>/);
});

// ------------------------------------------------------------------ #2: Execution
const fill = (over = {}) => ({venue: 'alpaca', symbol: 'SHIB/USD', side: 'buy', qty: 1e6, price: 0.0000121, fee: 0.01, at: '2026-09-26T00:10:40Z', order_id: 'o1', alpha: null,
  mainnet_mid: null, slip_bps: null, slip_c: null, ...over});
test('Execution: one line per order, partial fills folded with their count, the volume-weighted price and summed fee', () => {
  const fills = [fill({id: 'a', qty: 3e6, price: 0.00001}), fill({id: 'b', qty: 1e6, price: 0.00002, at: '2026-09-26T00:10:42Z'}), fill({id: 'c', qty: 1e6, price: 0.00001, fee: 0.02, at: '2026-09-26T00:10:41Z'}),
    fill({id: 'd', order_id: 'o2', symbol: 'BTC/USD', qty: 0.001, price: 84133.93, fee: 0.17, at: '2026-09-26T12:00:24Z', alpha: 'probe', mainnet_mid: 84161.6, slip_bps: 3.29}),
    fill({id: 'e', venue: 'kalshi', symbol: 'KXPAYROLLS-26SEP-T100000', order_id: 'k1', qty: 45, price: 0.39, fee: 0.3, at: '2026-09-25T19:00:00Z'})];
  const orders = M.fillOrders(fills);
  assert.equal(orders.length, 3);
  const shib = orders.find(o => o.order_id === 'o1');
  assert.equal(shib.fills, 3); assert.equal(shib.qty, 5e6); assert.ok(Math.abs(shib.fee - 0.04) < 1e-12);
  assert.ok(Math.abs(shib.price - (3e6 * 0.00001 + 1e6 * 0.00002 + 1e6 * 0.00001) / 5e6) < 1e-15);
  assert.equal(shib.at, '2026-09-26T00:10:42Z'); assert.equal(shib.first_at, '2026-09-26T00:10:40Z');
  assert.deepEqual(orders.map(o => o.order_id), ['o2', 'o1', 'k1']);  // newest first
  const html = V.executionPage(desk(), fills, {open: null, filter: 'filled'}), fillsPanel = html.slice(html.indexOf('id="orders"'), html.indexOf('</section>', html.indexOf('id="orders"')));
  assert.equal((fillsPanel.match(/<tr class="row"/g) || []).length, 3);  // 3 orders, never 5 fill lines
  assert.match(html, /title="3 partial fills of one order">3 fills</);
  assert.match(html, /3 filled orders/);
});

test('Execution: which fills have a market mid is said, and a fill without one shows "—" with the reason, never a guess', () => {
  const fills = [fill({id: 'a'}), fill({id: 'd', order_id: 'o2', symbol: 'BTC/USD', qty: 0.001, price: 84133.93, at: '2026-09-26T12:00:24Z', mainnet_mid: 84161.6, slip_bps: 3.29})];
  const html = V.executionPage(desk(), fills, {open: null});
  assert.match(html, /1 of 2 filled orders carry a market mid \(recorded since 26 Sept? 15:00 IL\); the others show —, never a guessed mid\./);
  assert.match(html, />Market mid<\/th>/);
  assert.match(html, /title="No market mid recorded for this fill \(recording began 26 Sept? 15:00 IL\)">—/);
  assert.match(html, />84,162</); assert.match(html, /\+3\.3 <small>bp<\/small>/);
});

test('Execution: the probes (actual cost vs the model, slippage, latency, Kalshi fee and cash checks) are rendered', () => {
  const rows = M.probeRows(desk().probes);
  assert.deepEqual(rows.map(r => r.id), ['crypto', 'equity', 'kalshi']);
  // The Bybit spot probe (#1398) sits beside Alpaca crypto once served; absent, no row.
  const withBybit = desk().probes; withBybit.value.bybit_spot = {probes: 1, last_at: '2026-10-25T12:15:00Z', avg_actual_cost_bps: 12.1, model_cost_bps: 20, last: {symbol: 'BTCUSDT', venue: 'bybit'}};
  assert.deepEqual(M.probeRows(withBybit).map(r => [r.id, r.label, r.venue, r.symbol]).slice(0, 2), [['crypto', 'Crypto', 'alpaca', 'BTC/USD'], ['bybit_spot', 'Crypto · Bybit', 'bybit', 'BTCUSDT']]);
  assert.match(V.probesPanel(withBybit), /Crypto · Bybit/);
  assert.ok(Math.abs(rows[0].gap_bps - (60 - 54.3993)) < 1e-9);
  assert.equal(rows[2].latency_ms, 57.5);  // Kalshi: the mean of its legs
  const html = V.probesPanel(desk().probes);
  assert.match(html, /<h2>Measured costs vs model<\/h2>/);
  assert.match(html, /54\.4 <small>bp<\/small>/); assert.match(html, /60\.0 <small>bp<\/small>/); assert.match(html, /\+5\.6 <small>bp<\/small>/);
  assert.match(html, /4\.3 <small>bp<\/small>/); assert.match(html, /458 <small>ms<\/small>/);
  assert.match(html, /\$0\.0403/); assert.match(html, /✓ fee formula exact/); assert.match(html, /✓ cash reconciles/);
  assert.match(html, /daily at crypto 08:00 ET, kalshi 09:00 ET, equity 11:30 ET/);
  const bad = desk().probes; bad.value.kalshi.cash_reconciles = false; bad.value.last_error = {kind: 'crypto', error: 'insufficient balance'};
  const b = V.probesPanel(bad);
  assert.match(b, /class="warn">✗ cash mismatch/); assert.match(b, /last test order \(crypto\) failed: insufficient balance/);
  // Production 13:01 UTC: a stale balance read made the cash change +$56.06 on a 1-contract round trip (average
  // −$28.0099 "cost"): unreconciled cash is never shown as a cost.
  bad.value.kalshi.avg_round_trip_cost_usd = -28.0099;
  const u = V.probesPanel(bad);
  assert.match(u, /tabindex="0" data-tip="Unreconciled\nThe cash change \(\$28\.0099 a round trip\) does not reconcile with the fills, so it is not a cost">unreconciled</);
  assert.doesNotMatch(u, /−\$28|\$−28/);
  assert.match(V.executionPage(desk(), [], {open: 'probes'}), /id="probes"/);  // the Costs segment (#trades/costs)
  assert.doesNotMatch(V.executionPage(desk(), [], {open: null}), /id="probes"/);  // Today has no cost panels
  assert.doesNotMatch(read('lab-view.js'), /probesMarkup/);  // the dead copy is gone
  assert.doesNotMatch(html, /undefined|NaN|\[object/);
});

// ------------------------------------------------------------------ #10: Research order
test('Research: the leaderboard sorts by stage (live, incubate, pass, … fail), then holdout t', () => {
  const ex = [{experiment: 'a-fail', stage: 'fail', holdout_t: 2.9}, {experiment: 'b-pass', stage: 'pass', holdout_t: 1.8}, {experiment: 'c-live', stage: 'live', holdout_t: 1.3},
    {experiment: 'd-live', stage: 'live', holdout_t: 3.06}, {experiment: 'e-pass', stage: 'pass', holdout_t: null}, {experiment: 'f-pass', stage: 'pass', holdout_t: 7.3}];
  assert.deepEqual(M.sortExperiments(ex).map(e => e.experiment), ['d-live', 'c-live', 'f-pass', 'b-pass', 'e-pass', 'a-fail']);
  const html = V.researchPage({leaderboard: {experiments: ex, total_trials: 9}}, {open: null, stage: 'all'}, {});
  assert.ok(html.indexOf('d-live') < html.indexOf('c-live') && html.indexOf('e-pass') < html.indexOf('a-fail'));
});

// ------------------------------------------------------------------ #4: Settings
test('Settings: every served switch and limit with its value, default, where it changes and a doc (one step away in the row); no inputs', () => {
  const d = desk(), rows = S.settingsRows(d), by = id => rows.find(r => r.id === id);
  for (const id of ['LAB_LIVE_EXECUTE', 'KALSHI_DEMO_TRADING', 'OKX_PERPS_TRADE', 'BYBIT_PERPS_TRADE', 'KALSHI_PERPS_TRADE', 'PERPS_VENUE', 'PERPS_MIRROR', 'PERPS_BUDGET_USD',
    'PERPS_LEVERAGE', 'MAX_ORDER_NOTIONAL_USD', 'incubation.allocation', 'incubation.kill', 'DAILY_LOSS_LIMIT_PCT', 'max_sleeve_share', 'cap.etf-tsmom-ls', 'cash_share', 'ai.allocation', 'ai.max_idea_share', 'ai.kill',
    'kalshi.per_order', 'kalshi.per_event', 'kalshi.open', 'kalshi.kelly', 'EARN_FIRST', 'hedge.band', 'hedge.min_notional', 'hedge.stop_before_settle_min',
    'hedge.equity_cap', 'alloc.etf-sma-trend', 'alloc.crypto-trend']) assert.ok(by(id), id);
  assert.deepEqual([by('OKX_PERPS_TRADE').value, by('OKX_PERPS_TRADE').def, by('OKX_PERPS_TRADE').kind], ['on', 'off', 'env']);
  assert.deepEqual([by('PERPS_BUDGET_USD').value, by('PERPS_BUDGET_USD').def, by('PERPS_BUDGET_USD').decided], ['$5,000', '$1,000', '2026-09-25']);
  assert.deepEqual([by('MAX_ORDER_NOTIONAL_USD').value, by('MAX_ORDER_NOTIONAL_USD').def, by('MAX_ORDER_NOTIONAL_USD').kind], ['$25,000', '$25,000', 'env']);
  assert.deepEqual([by('PERPS_VENUE').value, by('max_sleeve_share').value, by('max_sleeve_share').where], ['OKX', '70%', 'lab/trading/live.py MAX_SLEEVE_SHARE']);
  assert.deepEqual([by('cap.etf-tsmom-ls').value, by('cap.etf-tsmom-ls').kind, by('cap.etf-tsmom-ls').decided], ['10% of equity', 'decision', '2026-09-26']);
  assert.match(by('cap.etf-tsmom-ls').note, /PBO 0\.89; held to a −25% loss limit while capped; by user/);
  assert.equal(by('cash_share').value, '14%');
  assert.equal(by('EARN_FIRST').value, 'Event consensus, Weather, Crypto fair value');
  assert.equal(by('alloc.etf-sma-trend').value, '56% · loss limit unavailable'); assert.equal(by('alloc.etf-sma-trend').where, 'lab/experiments/etf-sma-trend.toml');
  assert.deepEqual([by('ai.kill').value, by('kalshi.per_event').value, by('hedge.equity_cap').value], ['−15% drawdown', '6% of the account', '1× the budget']);
  for (const r of rows) { assert.ok(['env', 'code', 'toml', 'decision'].includes(r.kind), r.id); assert.ok(r.doc?.[1], r.id); assert.ok(r.value != null, r.id); }
  const html = S.settingsPage(d, {open: 'OKX_PERPS_TRADE'});
  assert.doesNotMatch(html, /<input|<select|<textarea|<form|type="submit"|contenteditable/i);  // read-only by construction
  assert.match(html, /href="https:\/\/github\.com\/example-owner\/polymarket-research-desk\/blob\/main\/AGENTS\.md#execution-safety"/);
  assert.match(html, /<b class="st st-k-env"[^>]*>ENV<\/b>/); assert.match(S.settingsPage(d, {open: 'cap.etf-tsmom-ls'}), /DECISION/);
  assert.match(html, /Request a change →/);
  assert.deepEqual(S.settingsAnswer(d).map(c => c.text), [`${rows.length} settings`, 'orders on: Alpaca paper, Kalshi demo, OKX demo perps', '3 scanners tracked-only']);
  assert.doesNotMatch(html, /undefined|NaN|\[object|null/);
  // Settings is the second segment of System (key 5), UI_SPEC "Overhaul 2026-10-30".
  assert.equal(M.keyAction({key: '5'}, 'desk').page, 'system');
  assert.equal(M.keyAction({key: '7'}, 'desk'), null);
  assert.deepEqual(M.parseHash('#system/settings'), {page: 'settings', id: null});
});

test('Kill basis: Research and Settings distinguish proven absence from unreadable or malformed risk', () => {
  const cases = [
    ['missing risk', undefined], ['null risk', null], ['empty risk', {}], ['legacy null', {kill: null}],
    ['unavailable', {kill: null, kill_basis: 'unavailable'}], ['rule without value', {kill: null, kill_basis: 'rule'}],
    ...[null, false, 'unknown', 'NONE', ['none'], {value: 'none'}].map(basis => [`invalid basis ${JSON.stringify(basis)}`, {kill: null, kill_basis: basis}]),
    ...['-0.2', false, NaN, Infinity, {}, []].map((kill, i) => [`malformed kill ${i}`, {kill, kill_basis: 'none'}]),
    ['proven none', {kill: null, kill_basis: 'none'}, 'none', 'no loss limit'],
    ['proven none missing value', {kill_basis: 'none'}, 'none', 'no loss limit'],
    ['numeric rule', {kill: -0.2, kill_basis: 'rule'}, '−20% drawdown', 'loss limit −20%'],
    ['legacy numeric rule', {kill: -0.25}, '−25% drawdown', 'loss limit −25%'],
    ['zero rule', {kill: 0, kill_basis: 'rule'}, '0% drawdown', 'loss limit 0%'],
    ['numeric survives unavailable basis', {kill: -0.2, kill_basis: 'unavailable'}, '−20% drawdown', 'loss limit −20%'],
    ['numeric survives conflicting none', {kill: -0.2, kill_basis: 'none'}, '−20% drawdown', 'loss limit −20%'],
  ];
  for (const [name, risk, research = 'loss limit unavailable', settings = research] of cases) {
    for (const state of ['PASS', 'INCUBATE']) {
      const a = alpha('basis-check', {state, risk});
      assert.equal(V.killText(a), research, `${name}, ${state}: Research`);
      const d = {...desk(), alphas: [a]}, row = S.settingsRows(d).find(r => r.id === 'alloc.basis-check');
      assert.equal(row.value, `56% · ${settings}`, `${name}, ${state}: Settings`);
      assert.ok(sleeves(d, {open: a.id, venue: 'all', state: 'all'}).includes(`<dt>Loss limit</dt><dd>${research}</dd>`), `${name}, ${state}: rendered Research`);
      assert.ok(S.settingsPage(d, {open: row.id}).includes(`56% · ${settings}`), `${name}, ${state}: rendered Settings`);
    }
  }
});

test('Settings: no secret is ever shown, a missing field says "not served yet", a failed view says it failed', () => {
  const d = desk(); d.settings.env.OKX_DEMO_SECRET = {value: 'hunter2', default: null};  // even if a secret were served, the catalogue never reads it
  assert.doesNotMatch(S.settingsPage(d, {}), /hunter2|OKX_DEMO_SECRET/);
  // Before the backend serves `settings`, the switches fall back to what the jobs serve; the rest say "not served yet".
  const old = desk(); delete old.settings;
  const rows = S.settingsRows(old), by = id => rows.find(r => r.id === id);
  assert.equal(by('LAB_LIVE_EXECUTE').value, 'on'); assert.equal(by('LAB_LIVE_EXECUTE').def, null);
  assert.equal(by('OKX_PERPS_TRADE').value, 'on'); assert.equal(by('PERPS_BUDGET_USD').value, '$5,000');
  assert.equal(by('KALSHI_DEMO_TRADING').value, null); assert.equal(by('KALSHI_DEMO_TRADING').missing, 'settings.env.KALSHI_DEMO_TRADING');
  assert.equal(by('EARN_FIRST').missing, 'settings.earn_first');
  const html = S.settingsPage(old, {});
  assert.match(html, /not served yet: <code>settings<\/code>/); assert.match(html, /title="not served yet: settings\.env\.KALSHI_DEMO_TRADING">—/);
  const bad = desk(); bad.settings = {error: 'RuntimeError: boom'};
  assert.match(S.settingsPage(bad, {}), /settings failed: RuntimeError: boom/);
  // The hedge view unknown after a failure: the Hedge group says so, with no last-good figures invented.
  const h = desk(); h.hedge = {status: 'error', venue: 'okx_demo', state: 'unknown', failed_source: 'hedge', error: 'timeout', failed_at: '2026-09-26T12:30:00Z', at: null, coins: [], trades: [], limits: h.hedge.limits};
  assert.match(S.settingsPage(h, {}), /Hedge unknown: the hedge job failed at 15:30 IL \(08:30 ET\)/);
  assert.match(S.settingsPage(h, {open: S.FOLD_ID}), /Perps hedge <b class="st st-warn"[^>]*>UNKNOWN<\/b>/);  // the group sits in the fold; the line above stays on the page
});

// ------------------------------------------------------------------ #7: Request links
test('Request link: a pre-filled GitHub new-issue URL with the page, row and values; no token, no POST', () => {
  const u = new URL(requestUrl({page: 'Alpha', row: 'ETF trend (etf-sma-trend)', values: [['state', 'PASS'], ['kill rule', 'none']], at, release: '3134702abcdef99', kind: 'question'}));
  assert.equal(`${u.origin}${u.pathname}`, `${REPO}/issues/new`);
  assert.equal(u.searchParams.get('template'), 'task.yml'); assert.equal(u.searchParams.get('labels'), 'source:user');
  assert.equal(u.searchParams.get('title'), 'Question from the terminal: Alpha: ETF trend (etf-sma-trend)');
  const goal = u.searchParams.get('goal');
  assert.match(goal, /Page: Alpha\nRow: ETF trend \(etf-sma-trend\)\nValues shown:\n- state: PASS\n- kill rule: none\nRead: 2026-09-26T12:41:23Z · release 3134702abcde/);
  assert.equal(u.searchParams.get('source'), 'Terminal request link (Alpha)');
  assert.ok(requestUrl({page: 'x', values: Array.from({length: 200}, (_, i) => [`k${i}`, 'v'.repeat(300)])}).length < 8000);  // bounded
  const link = requestLink({page: 'Desk'});
  assert.match(link, /^<a class="req" data-req href="https:\/\/github\.com\/[^"]+" target="_blank" rel="noopener noreferrer"/);
  for (const f of ['request.js', 'settings.js', 'v2.js']) assert.doesNotMatch(read(f).replace(/\/\/.*$/gm, ''), /fetch\([^)]*github|method:\s*'POST'|Authorization|token/i, f);
});

test('Request links sit on positions, alphas, errors, settings and the footer, and never open the row under them', () => {
  const d = desk(), b = D.blotter(d, pulse);
  const blot = DV.blotterPanel(b, b.groups, {desk: d});
  assert.equal((blot.match(/<a class="req" data-req/g) || []).length, b.rows.length);
  assert.match(decodeURIComponent(blot.match(/data-req href="([^"]+)"/)[1].replace(/&amp;/g, '&').replace(/\+/g, ' ')), /Page: Desk\nRow: /);
  assert.match(sleeves(d, {open: 'asset_fair', venue: 'all', state: 'all'}), /data-req[^>]*>Ask about this edge →</);
  const sys = V.systemPage({sources: []}, Date.parse(at), {n: 1, lines: [{text: 'Kalshi demo: timeout', at, count: 3}], more: 0});
  assert.match(sys, /data-req[^>]*><span class="btn-t">Ask</); assert.match(decodeURIComponent(sys.match(/<a href="([^"]+)"[^>]*data-req/)[1].replace(/&amp;/g, '&').replace(/\+/g, ' ')), /message: Kalshi demo: timeout/);
  assert.match(read('index.html'), /<a id="req-foot" class="req-foot" href="https:\/\/github\.com\/example-owner\/polymarket-research-desk\/issues\/new\?[^"]*"[^>]*>Request a change<\/a>/);
  const js = read('v2.js');
  assert.match(js, /if \(t\.closest\('a\[data-req\]'\)\) return;/);  // before the position and row handlers
  assert.ok(js.indexOf("t.closest('a[data-req]')") < js.indexOf("t.closest('[data-pos]')"));
  assert.match(js, /\$\('req-foot'\)\.href = requestUrl\(/);
});

// ------------------------------------------------------------------ #80: no stale or misattributed figure after a failed read
test('#80: the Kalshi chip reads "source failed · last good HH:MM" from failed_at/last_ok_at, never a read time', () => {
  const d = desk(); d.accounts.kalshi_demo = {error: 'RequestTimeout', failed_at: '2026-09-26T12:40:00Z', last_ok_at: '2026-09-26T12:38:00Z'};
  const k = M.accountChips(d, null).find(c => c.venue === 'kalshi');
  assert.deepEqual([k.value, k.error, k.at, k.failedAt, k.lastOkAt], [null, 'source failed', null, '2026-09-26T12:40:00Z', '2026-09-26T12:38:00Z']);
});

test('#80: a newer pulse failure hides the Kalshi bets and value of an older desk payload; an older one does not', () => {
  const d = desk();
  const failed = {...pulse, totals: {...pulse.totals, kalshi_demo: {balance: null, open_pl: null, error: 'timeout', failed_at: '2026-09-26T12:42:00Z', last_ok_at: at}}};
  assert.equal(M.allPositions(d, failed).filter(p => p.venue === 'kalshi').length, 0);
  assert.equal(M.accountChips(d, failed).find(c => c.venue === 'kalshi').error, 'source failed');
  assert.equal(D.blotter(d, failed).groups.find(g => g.venue === 'kalshi'), undefined);
  const older = {...failed, totals: {...failed.totals, kalshi_demo: {...failed.totals.kalshi_demo, failed_at: '2026-09-26T12:00:00Z'}}};
  assert.equal(M.allPositions(d, older).filter(p => p.venue === 'kalshi').length, 1);  // the desk read after that failure is good
  assert.equal(M.kalshiFailure(d, pulse), null);
});

test('#80: the Binance chip shows only the P&L since its baseline, even when the payload carries an equity', () => {
  const d = desk(); d.accounts.binance_testnet = {env: 'testnet', at, equity: 10412.55, baseline_pl: 12.4, keys: true, positions: []};
  const bin = M.accountChips(d, pulse).find(c => c.venue === 'binance');
  assert.equal(bin.value, null); assert.equal(bin.baseline, 12.4);
});

test('#80: the AI stop and target apply only to a position the AI sleeve owns alone', () => {
  const d = desk();
  assert.deepEqual(M.aiLevels(d, 'BTCUSD', ['crypto-trend', 'crypto-trend-basket']), {});
  assert.deepEqual(M.aiLevels(d, 'BTCUSD', ['ai-ideas', 'crypto-trend']), {});
  assert.ok(Math.abs(M.aiLevels(d, 'MSFT', ['ai-ideas'], 'long', 'us_equity').stop - 495.7824) < 1e-9);
  const all = M.allPositions(d, pulse);
  assert.equal(all.find(p => p.symbol === 'BTCUSD').stop, null); assert.ok(all.find(p => p.symbol === 'MSFT').stop > 495);
  const b = D.blotter(d, pulse);
  assert.equal(b.rows.find(r => r.symbol === 'BTCUSD').target, null); assert.equal(b.rows.find(r => r.symbol === 'BTCUSD').next.horizon, undefined);
  assert.ok(b.rows.find(r => r.symbol === 'MSFT').target > 552);
  // Exercise the actual drawer caller: booked idea matching now replaces the older
  // symbol-only aiLevels call, while the sole-owner and unambiguous-record guards remain.
  const js = read('v2.js'), caller = js.slice(js.indexOf('function openPosition(key) {'), js.indexOf('\nfunction openMarketRow('));
  const position = d.accounts.positions_index.find(p => p.symbol === 'MSFT');
  const open = owners => {
    position.owners = owners;
    let opened = null;
    runInNewContext(caller + '\nopenPosition("alpaca|MSFT");', {
      M, data: {desk: d, pulse}, failures: {}, chartPositionKey: null, renderPositionContext() {},
      positionIdeas, ideaLevels, chartSymbol, chartPlanContext, accountEvidenceUnavailable,
      openChart(target, context) { opened = {target, context}; },
    });
    assert.ok(opened, 'the held position opens the existing chart drawer');
    return {context: opened.context, lines: referenceLines(opened.target, opened.context).filter(line => ['STOP', 'TARGET'].includes(line.title))};
  };
  const sole = open(['ai-ideas']);
  assert.ok(Math.abs(sole.context.position.sl - 495.7824) < 1e-9);
  assert.ok(Math.abs(sole.context.position.tp - 552.5908) < 1e-9);
  assert.deepEqual(sole.lines.map(line => line.title), ['TARGET', 'STOP']);
  const shared = open(['ai-ideas', 'etf-sma-trend']);
  assert.equal(shared.context.ideas.length, 1, 'the scoped idea card remains available on a shared position');
  assert.deepEqual(shared.lines, [], 'AI sleeve levels cannot label the whole shared position');
  assert.deepEqual(open(['etf-sma-trend']).lines, []);
  d.accounts.ai_ideas.ideas.msft.status = 'exiting';
  const exiting = open(['ai-ideas']);
  assert.deepEqual([exiting.context.position.sl, exiting.context.position.tp], [null, null]);
  assert.deepEqual(exiting.lines, [], 'an exiting idea retains saved reasoning without active chart levels');
  assert.equal(exiting.context.ideas[0].status, 'exiting');
  d.accounts.ai_ideas.ideas.msft.status = 'open';
  d.accounts.ai_ideas.ideas.second = {...d.accounts.ai_ideas.ideas.msft};
  assert.deepEqual(open(['ai-ideas']).lines, [], 'multiple matching booked ideas do not establish one position-wide stop');
});

test('#80: a 1W-fallback curve whose own read dropped points has a gap, and the line breaks there', () => {
  assert.deepEqual(M.equityNote({source: '1W-fallback', dropped_n: 30, fallback: {source: '1W', dropped_n: 0}}), {label: 'from the 1W history (15-min)', gap: null});
  const n = M.equityNote({source: '1W-fallback', dropped_n: 30, fallback: {source: '1W', dropped_n: 3}});
  assert.equal(n.label, 'from the 1W history (15-min)'); assert.equal(n.gap, "3 points of the 1W history dropped: Alpaca's history disagrees with the account");
  const pts = [[0, 1], [900, 1], [1800, 1], [5400, 1], [6300, 1]];
  assert.deepEqual(M.gapBreaks(pts, !!n.gap)[3], [2700, null]);
});

test('#80: the AI ideas row and the AI analyst panel show the exit calls ignored and rejected', () => {
  const d = desk();
  const html = sleeves(d, {open: 'ai-ideas', venue: 'all', state: 'all'});
  assert.match(html, /<dt>Exit calls<\/dt><dd title="Recent ignored: MSFT: no sleeve\/idea_id">2 exit reviews ignored · 1 rejected at the inbox · alpha vs SPY on the fill-minute bar basis \(0 of 0 ideas\)<\/dd>/);
  assert.equal(V.aiReviewLine(d.alphas[0], d), null);
  assert.deepEqual(D.exitCalls(d), {ignored: 2, rejected: 1, recent: d.ai_ideas.exit_reviews_ignored.recent});
  const panel = DV.aiPanel(D.aiAnalyst(d));
  assert.match(panel, /<p class="ai-counts warn"[^>]*>AI exit calls: 2 ignored · 1 rejected<\/p>/);
  delete d.ai_ideas.exit_reviews_ignored; delete d.analyst.reviews.rejected_total;
  assert.equal(D.exitCalls(d), null); assert.doesNotMatch(DV.aiPanel(D.aiAnalyst(d)), /AI exit calls/);
});

test('#80: an unknown hedge shows the failure on the overlay row, never last-good figures', () => {
  const d = desk(); Object.assign(d.alphas.find(a => a.id === 'kalshi-hedge'), {hedge_state: 'unknown', failed_at: '2026-09-26T12:30:00Z', next: {text: 'hedge state unknown: the hedge job failed'}});
  const html = sleeves(d, {open: 'kalshi-hedge', venue: 'all', state: 'all'});
  assert.match(html, /hedge state unknown: the hedge job failed/);
  assert.match(html, /Hedge unknown: failed at 15:30 IL; nothing from the last good run is shown\./);
});

test('#80: the Desk sizes Kalshi by equity_usd (cash + positions) when served, else the cash balance', () => {
  const d = desk();
  assert.equal(D.blotter(d, pulse).groups.find(g => g.venue === 'kalshi').size, 880.603);
  assert.equal(M.accountChips(d, null).find(c => c.venue === 'kalshi').value, 880.603);
  delete d.accounts.kalshi_demo.balance.equity_usd;
  assert.equal(D.blotter(d, pulse).groups.find(g => g.venue === 'kalshi').size, 861.928);  // before #107: cash
});

test('#107 follow-up: a shadow-only scanner\'s Kalshi bet always settles; a trading scanner\'s may exit on the demo bid', () => {
  const d = desk();
  assert.equal(D.kalshiExitRule(d, ['crypto_fair']), 'Crypto fair value is tracked-only: its bets always settle, with no model exit');
  assert.equal(D.kalshiExitRule(d, ['cross_venue']), 'Held to settlement unless the demo bid beats model value + fee + 1¢');
  const noAlphas = {...d, alphas: undefined};
  assert.match(D.kalshiExitRule(noAlphas, ['event_consensus']), /tracked-only/);  // from settings.earn_first
  // The blotter and Next use it: the payrolls bet (cross_venue, DEMO) keeps the exit rule; a crypto_fair bet settles.
  d.accounts.kalshi_demo.positions.push({ticker: 'KXBTCD-26SEP2617-T84000', side: 'NO', contracts: 10, avg_price: 0.8, mark: 0.83, value: 8.3, pnl: 0.3, close_time: '2026-09-26T21:00:00Z'});
  d.kalshi_trading.sources['KXBTCD-26SEP2617-T84000'] = 'crypto_fair';
  const b = D.blotter(d, pulse);
  assert.match(b.rows.find(r => r.symbol === 'KXBTCD-26SEP2617-T84000').next.why, /tracked-only: its bets always settle/);
  assert.match(b.rows.find(r => r.symbol === 'KXPAYROLLS-26SEP-T100000').next.why, /^Held to settlement unless/);
  assert.match(D.nextActions(d, pulse, b).find(n => n.ref === b.rows.find(r => r.symbol === 'KXBTCD-26SEP2617-T84000').id).why, /always settle/);
});

test('#107 follow-up: the Kalshi account reads equity_usd, falling back to total_usd (the stale-prone cash) only when absent', () => {
  const d = desk();
  assert.equal(M.balanceOf({total_usd: 917.99, equity_usd: 880.60}), 880.60);
  assert.equal(M.balanceOf({total_usd: 861.93}), 861.93); assert.equal(M.balanceOf(861.93), 861.93); assert.equal(M.balanceOf({equity_usd: null, total_usd: null}), null);
  assert.equal(M.accountChips(d, null).find(c => c.venue === 'kalshi').value, 880.603);  // chip: equity_usd, not total_usd 861.928
  assert.equal(D.blotter(d, null).groups.find(g => g.venue === 'kalshi').size, 880.603);  // accountSize: the same
  assert.equal(M.accountChips(d, pulse).find(c => c.venue === 'kalshi').value, 880.603);  // the pulse's balance (equity_usd since #107) first
});

test('a desk without the Alpaca account (its read failed) says "no read" and "positions unknown", never an empty account', () => {
  // Production 2026-09-26 13:01 UTC: the account job ran "fresh" but its Alpaca reads timed out, so /api/desk served
  // alpaca_strategy null and no positions; the Desk read as if Alpaca paper held nothing.
  const d = desk(); d.accounts.alpaca_strategy = null; d.accounts.positions_index = [];
  const alp = M.accountChips(d, null).find(c => c.venue === 'alpaca');
  assert.equal(alp.error, 'no read'); assert.equal(alp.value ?? null, null);
  const b = D.blotter(d, null), html = DV.blotterPanel(b, b.groups, {desk: d});
  assert.match(html, /Alpaca paper: no account read in this payload, so its positions are unknown \(not zero\)\./);
  const empty = {...d, accounts: {alpaca_strategy: null}}, eb = D.blotter(empty, null);
  assert.doesNotMatch(DV.blotterPanel(eb, eb.groups, {desk: empty}), /No open positions/);
  assert.equal(M.alpacaMissing(desk()), false); assert.equal(M.alpacaMissing(null), false);
});

test('#538: the Desk keeps account environments separate without a mixed total', () => {
  const d = desk(), b = D.blotter(d, pulse);
  const html = DV.blotterPanel(b, b.groups, {desk: d});
  assert.doesNotMatch(html, /<tfoot>|Total ·/);
  assert.match(html, /Alpaca paper/); assert.match(html, /Kalshi demo/);
  for (const f of ['desk-view.js', 'v2-views.js', 'v2-ui.js', 'v2-markets.js', 'v2-execution.js', 'v2-research.js', 'settings.js', 'index.html']) assert.doesNotMatch(read(f).replace(/\/\/.*$/gm, ''), /real account/i, f);
  assert.match(DV.blotterPanel({rows: [], groups: []}, []), /No open positions on any paper or demo account\./);
});


test('Settings: perps summary follows selected venue and matching switch', () => {
  const summary = (env = {}, perps = {}) => S.settingsAnswer({
    settings: {env: Object.fromEntries(Object.entries({LAB_LIVE_EXECUTE: true, ...env}).map(([k, value]) => [k, {value}]))},
    accounts: {perps},
  }).map(c => c.text).join(' ');
  assert.doesNotMatch(summary({OKX_PERPS_TRADE: true}), /orders on: [^;·]*demo perps/);  // no venue source: do not invent OKX routing
  assert.match(summary({PERPS_VENUE: 'okx', OKX_PERPS_TRADE: true}), /OKX demo perps/);
  assert.doesNotMatch(summary({PERPS_VENUE: 'bybit', OKX_PERPS_TRADE: true, BYBIT_PERPS_TRADE: false}), /orders on: [^;·]*demo perps/);
  assert.match(summary({PERPS_VENUE: 'bybit', OKX_PERPS_TRADE: false, BYBIT_PERPS_TRADE: true}), /Bybit demo perps/);
  assert.doesNotMatch(summary({PERPS_VENUE: 'unknown', OKX_PERPS_TRADE: true}), /orders on: [^;·]*demo perps/);
  assert.doesNotMatch(summary({LAB_LIVE_EXECUTE: false, BYBIT_PERPS_TRADE: true, PERPS_VENUE: 'bybit'}), /orders on: [^;·]*demo perps/);
  assert.match(summary({}, {venue: 'bybit_demo', mode: 'trading'}), /Bybit demo perps/);
  assert.doesNotMatch(summary({PERPS_VENUE: 'bybit'}, {venue: 'okx_demo', mode: 'trading'}), /orders on: [^;·]*demo perps/);
  assert.doesNotMatch(summary({PERPS_VENUE: 'bybit', BYBIT_PERPS_TRADE: false}, {venue: 'bybit_demo', mode: 'trading'}), /orders on: [^;·]*demo perps/);
});

test('no panel id equals a page route, so opening #settings does not jump the page to an anchor', () => {
  const pages = M.PAGES.map(p => p.id);
  for (const html of [S.settingsPage({}), V.systemPage({}), V.researchPage({}, {}, {})])
    for (const id of pages) assert.doesNotMatch(html, new RegExp(`id="${id}"`), id);
});

test('Execution blotter: the first six rows show, the rest fold under one disclosure, and the filter narrows by status', () => {
  const fills = Array.from({length: 13}, (_, i) => fill({id: `f${i}`, order_id: `o${i}`, at: new Date(Date.parse('2026-09-26T00:00:00Z') + i * 60e3).toISOString()}));
  const rowsIn = html => (html.match(/<tr class="row"/g) || []).length;
  const html = V.executionPage(desk(), fills, {open: null, filter: 'filled'}), panel = html.slice(html.indexOf('id="orders"'), html.indexOf('</section>', html.indexOf('id="orders"')));
  const [shown, folded] = panel.split('<details class="dk-more" data-execution-disclosure="orders-more"');
  assert.equal(rowsIn(shown), V.BLOTTER_SHOWN);
  assert.match(folded, /<summary>Show 7 more<\/summary>/);
  assert.equal(rowsIn(folded.split('</details>')[0]), 7);
  assert.match(html, /13 filled orders/);
  assert.match(html, /data-tfilter="filled" aria-pressed="true"/);
  const all = V.blotterRows(desk(), fills);
  assert.equal(V.blotterFilter(all, 'filled').length, 13);
  assert.ok(V.blotterFilter(all, 'working').every(r => r.state === 'working'));
  assert.equal(V.blotterFilter(all, 'all').length, all.length);
});

test('Settings names the last kill-switch drill from settings.switches', () => {
  assert.equal(S.drillLine(undefined), '');
  assert.equal(S.drillLine({switches: {FOO: {kill: false}}}), '');
  const never = {LAB_LIVE_EXECUTE: {kill: true, exercised: {at: null, within_days: false}}, OKX_PERPS_TRADE: {kill: true, exercised: {at: null, within_days: false}}};
  assert.match(S.drillLine({switches: never}), /class="v-empty warn-line set-drill"[^>]*>Emergency-stop drill: never run on paper/);
  const one = {...never, OKX_PERPS_TRADE: {kill: true, exercised: {at: '2026-10-20T09:00:00Z', within_days: true}}};
  const line = S.drillLine({switches: one, window_days: 30, drill: 'docs/operations/ops.md#kill-switch-drill'});
  assert.match(line, /class="v-empty set-drill"/);
  assert.match(line, /Last emergency stop drill: 20 Oct \(<span title="OKX_PERPS_TRADE">OKX demo perps orders<\/span>\), 1 of 2 switches drilled in the last 30 days/);
  assert.match(line, /docs\/operations\/ops\.md#kill-switch-drill/);
  assert.match(S.settingsPage({settings: {switches: {switches: one}}}, {}), /id="drill"/);
});

test('Settings lists the daily loss limit; a tripped session says adds were held', () => {
  const d = {settings: {env: {DAILY_LOSS_LIMIT_PCT: {value: 3, default: 3}}}};
  const row = S.settingsRows(d).find(r => r.id === 'DAILY_LOSS_LIMIT_PCT');
  assert.equal(row.value, '3% from prior close'); assert.equal(row.def, '3%'); assert.equal(row.missing, null);
  assert.equal(S.settingsRows({}).find(r => r.id === 'DAILY_LOSS_LIMIT_PCT').missing, 'settings.env.DAILY_LOSS_LIMIT_PCT');
  const s = {brokerAvailable: true, filled: 0, attempted: 1, accepted: 1, orders: [], refused: [], unknown: [], report: {daily_loss: {tripped: true}}};
  assert.match(M.sessionOutcomeText(s), /^Daily loss limit: adds held; 1 attempted/);
  assert.doesNotMatch(M.sessionOutcomeText({...s, report: {daily_loss: {tripped: false}}}), /Daily loss/);
});

test('Desk: a clean session reads "N orders, all filled"; anything else keeps the full outcome', () => {
  const s = {brokerAvailable: true, attempted: 6, accepted: 6, filled: 6, partial: 0, orders: [], refused: [], unknown: [], report: {}};
  assert.equal(M.sessionOutcomeBrief(s), '6 orders, all filled');
  assert.equal(M.sessionOutcomeBrief({...s, attempted: 1, accepted: 1, filled: 1}), '1 order, filled');
  assert.equal(M.sessionOutcomeBrief({...s, report: {daily_loss: {tripped: true}}}), 'Daily loss limit: adds held; 6 orders, all filled');
  for (const odd of [{filled: 5}, {accepted: 5}, {partial: 1}, {brokerAvailable: false}, {attempted: null}, {refused: [{symbol: 'SPY'}]},
    {orders: [{status: 'canceled', filled_qty: '0', symbol: 'SPY'}]}]) assert.equal(M.sessionOutcomeBrief({...s, ...odd}), M.sessionOutcomeText({...s, ...odd}));
});

test('Order receipt: one checks line, planned-not-sent under a withheld switch, a preview switch neutral', () => {
  const rung = (name, status, detail) => ({name, status, ...(detail ? {detail} : {})});
  const all = ['switch', 'sleeve_kill', 'restore_fence', 'daily_loss', 'ceiling', 'allocation_cap', 'stale_quote'].map(n => rung(n, 'passed'));
  assert.equal(M.orderChecks(null), null); assert.equal(M.orderChecks({passed: 1}), null);
  const ok = M.orderChecks({passed: 7, of: 7, ladder: all});
  assert.deepEqual([ok.text, ok.tone], ['checks: 7 of 7 passed', '']); assert.match(ok.title, /^switch: passed\nsleeve_kill: passed/);
  const off = M.orderChecks({passed: 0, of: 1, ladder: [rung('switch', 'withheld', 'LAB_LIVE_EXECUTE=0'), rung('sleeve_kill', 'n/a: not reached')]});
  assert.deepEqual([off.text, off.tone], ['planned, not sent (paper orders off)', 'muted']); assert.match(off.title, /switch: withheld · LAB_LIVE_EXECUTE=0/);
  const loss = M.orderChecks({passed: 3, of: 4, ladder: [rung('switch', 'passed'), rung('sleeve_kill', 'passed'), rung('restore_fence', 'passed'), rung('daily_loss', 'withheld')]});
  assert.deepEqual([loss.text, loss.tone], ['checks: 3 of 4 passed, daily_loss withheld', 'warn']);
  const preview = M.orderChecks({passed: 6, of: 7, ladder: [rung('switch', 'unchecked'), ...all.slice(1)]});
  assert.deepEqual([preview.text, preview.tone], ['checks: 6 of 7 passed, switch at send', '']);
  const breaker = M.orderChecks({passed: 6, of: 7, ladder: [...all.slice(0, 3), rung('daily_loss', 'unchecked', 'no prior close'), ...all.slice(4)]});
  assert.deepEqual([breaker.text, breaker.tone], ['checks: 6 of 7 passed, daily_loss unchecked', 'warn']);
});

test('System rows fit a phone: a source name keeps its parenthetical in a tap note, an unpolled feed reads "not polled"', () => {
  const html = V.systemPage({sources: [{name: 'Production alerts (ops/jobs/alerts.py, GitHub issues)', job: 'alerts', status: 'disabled', cadence: 'hourly', updatedAt: '2026-10-23T17:00:00Z'}],
    marketdata: {health: [{venue: 'kalshi', expected: false, note: 'priced by the Kalshi scanners, not the cross-venue snapshot'}]}});
  assert.match(html, /<span class="sys-nm">Alerts<\/span><small class="muted-2 sys-does">opens a GitHub issue when something breaks<\/small>/);
  assert.doesNotMatch(html, /ops\/alerts\.py/, 'the file name is jargon: the row says what the job is for');
  assert.match(html.match(/id="mainnet"[\s\S]*?<\/table>/)[0], /Kalshi prices[\s\S]*priced by the Kalshi scanners, not the cross-venue snapshot/);
});

test('the Desk one-liner says a quiet session placed no orders and an unreported one that all filled as N/N filled', () => {
  const s = {attempted: 0, accepted: 0, filled: 0, brokerAvailable: true, partial: 0, refused: [], unknown: [], orders: []};
  assert.equal(M.sessionOutcomeBrief(s), 'placed no orders');
  const legacy = {...s, attempted: null, accepted: null, filled: 2, orders: [{status: 'filled', filled_qty: '1'}, {status: 'filled', filled_qty: '2'}]};
  assert.equal(M.sessionOutcomeBrief(legacy), '2/2 filled');
  assert.match(M.sessionOutcomeText(legacy), /attempts unknown/);  // the timeline row keeps the full outcome
});

// ------------------------------------------------------------------ Trades: Today, Journal, Costs (#1648 C4)
test('Trades has three sub-views in one tab: Today, Journal and Costs, each routed under #trades', () => {
  assert.deepEqual(M.tabOf('trades').segments.map(s => s.id), ['today', 'journal', 'costs']);
  assert.deepEqual(M.tabFor('execution'), {tab: 'trades', segment: 'today'});
  assert.deepEqual(M.tabFor('pnl'), {tab: 'trades', segment: 'journal'});
  assert.deepEqual(M.tabFor('execution', 'probes'), {tab: 'trades', segment: 'costs'});
  assert.equal(M.hashFor('execution', 'probes'), '#trades/costs');
  assert.equal(M.hashFor('pnl'), '#trades/journal');
});

test('Trades Today: orders, fills and why the bot traded, in plain words; no cost or venue panels', () => {
  const html = V.executionPage(desk(), [fill({id: 'a', mainnet_mid: 1, slip_bps: 2, alpha: 'etf-sma-trend'})], {open: null});
  assert.deepEqual([...html.matchAll(/<h2>(.*?)<\/h2>/g)].map(m => m[1]), ['Orders and fills']);
  assert.match(html, /<summary>Why the bot traded/);
  assert.match(html, /<th[^>]*title="The strategy behind this order">Strategy<\/th>/);
  assert.match(html, /<th[^>]*title="Fill price against the market mid\. Positive = cost to us; negative = filled better than mid\.">Vs mid, bp<\/th>/);
  assert.doesNotMatch(html, /Working and next|Decision evidence|>Alpha<|>Slip<|Cost checks|Hero|id="venue-table"|id="probes"|id="cockpit"/);
  assert.match(html, /class="cap venues-link">[^<]*<a href="#system">System, Venues<\/a>/);
});

test('Trades Costs: price vs mid says what positive means, and the audit tag says what it is', () => {
  const html = V.executionPage(desk(), [], {open: 'probes'}, {slippage_bp: {p10: -1, p50: 0.5, p90: 3}, price_improvement: {volume_pct: 35, count: 3}});
  assert.match(html, /<h2>Measured costs vs model<\/h2>/);
  assert.match(html, /Positive = cost to us; negative = filled better than mid/);
  assert.match(html, /35% of volume filled better than mid/);
  assert.doesNotMatch(html, /How execution is measured|method notes|STALE_ORDER|tick-to-fill/);
  assert.doesNotMatch(html, /QUANT AUDIT|AI DIAGNOSTIC|Slippage|id="fills"|id="working"/);
  const venues = V.venuesPanel(desk(), {});
  assert.match(venues, /Median price vs mid \(bps\)/); assert.match(venues, /Positive = cost to us/);
});

test('System owns the venues table; the demo label reads "not counted in results"', () => {
  const sys = V.systemPage({sources: [], marketdata: {health: []}}, undefined, null, {desk: desk()});
  assert.match(sys, /id="venues"/); assert.match(sys, /id="venue-table"/);
  assert.equal(M.NOT_EVIDENCE, 'Demo account — not counted in results');
});
