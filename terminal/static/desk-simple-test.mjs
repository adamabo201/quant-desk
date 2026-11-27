// Owner report 2026-10-14: positions were overloaded and closed positions said nothing useful. The Desk's default
// positions view shows ticker, side, shares, price, profit, strategy and exit plan (all details one tap away), and the
// Closed positions panel says what was bought or sold short, at what prices, and the profit after fees.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import {readFileSync} from 'node:fs';

const now = '2026-10-14T06:00:00Z';
M.setNow(() => Date.parse(now));
const desk = () => ({at: now, accounts: {
  alpaca_strategy: {status: 'current', asOf: now, equity: 100000, dayChangeUSD: 0},
  positions_index: [{symbol: 'DBC', name: 'Invesco DB Commodity Index Tracking Fund', asset_class: 'us_equity', side: 'long', qty: 300,
    avg_entry_price: 32.9, market_value: 10044, cost_basis: 9870, unrealized_pl: 174, unrealized_intraday_pl: 1, owners: ['etf-sma-trend'], current_price: 33.48}]},
  plan: {value: {orders: []}}});

test('the default Desk view is one compact table: position, size, P&L, strategy and an exit phrase, with a way to all details', () => {
  const html = DV.deskPage(desk());
  const head = html.match(/<table class="tbl dk-table" id="blotter"><thead><tr>(.*?)<\/tr><\/thead>/)[1];
  assert.deepEqual([...head.matchAll(/<th[^>]*>(?:<button[^>]*>)?([^<]+)/g)].map(m => m[1]), ['Position', 'Size', 'P&amp;L', 'Strategy', 'Exit plan']);
  assert.doesNotMatch(html, /Avg entry|% eq|desk-mobile-money|desk-position-help/);
  assert.match(html, /data-desk-view="full"><span class="btn-t">All details/);
  assert.match(html, /<td class="n dk-pnl" title="\+\$174\.00"><span class="up">\+\$174<\/span><small class="up">\+1\.8%<\/small><\/td>/);
  // The position names its logo tile (or a plain monogram), ticker, company, side, size and quantity.
  assert.match(html, /<span class="asset-mark asset-mark--issuer asset-mark--tile"[^>]*aria-label="Invesco issuer identity for DBC; not a fund-specific logo"/, 'DBC is an Invesco fund: the issuer tile, labelled as the issuer and not a fund logo');
  assert.match(html, /<a class="nm"[^>]*>DBC<\/a><\/span>[\s\S]*?<small class="dk-full">Invesco DB Commodity Index Tracking Fund<\/small>/);
  assert.match(html, /<td class="n dk-value"><span class="dk-size-v">\$10,044<\/span><small class="dk-size-q">300 shares<\/small><\/td>/);
  assert.match(DV.blotterPanel(D.blotter(desk()), D.blotter(desk()).groups, {desk: desk(), view: 'simple'}), /data-label="Shares"/);  // the older simple table stays whole
  const full = DV.deskPage(desk(), {}, {view: 'full'});
  assert.match(full, /Avg entry/); assert.match(full, /data-dview="full" aria-pressed="true"/);
});

test('the exit plan is plain words: the stop with its distance, else the next order, else the rule', () => {
  const r = {venue: 'alpaca', stops: [{level: 79379, distance: 0.049}], next: null, rules: []};
  assert.deepEqual(DV.exitPlan(r, null).map(l => l.text), ['Stop 79,379 · 4.9% away']);
  assert.deepEqual(DV.exitPlan({...r, stops: [], rules: [{sleeve: 'etf-sma-trend', text: '150d +6.1% · exit −2.0%', plain: 'Sells 2.0% below 150-day avg (now +6.1%)'}]}, null).map(l => l.text),
    ['Sells 2.0% below 150-day avg (now +6.1%)']);
  const next = DV.exitPlan({...r, stops: [], rules: [{sleeve: 'etf-sma-trend', text: 'trend OUT'}], next: {text: 'sells 93', side: 'sell'}}, null);
  assert.deepEqual(next.map(l => [l.text, !!l.act]), [['Sells 93', true]], 'a planned order replaces the rule line');
  assert.equal(DV.exitPlan({...r, stops: [], next: {text: 'planned buy 1', side: 'buy', at: '2026-10-26T13:00:00Z'}}, null)[0].text.replace(/ · .*/, ' · T'), 'Planned buy 1 · T');
});

test('a cash figure the account read lacks says so, and the Side header has room for its word and sort arrow', () => {
  const html = DV.systemHomes(desk());
  assert.match(html, /Not in this account read/);
  assert.match(DV.blotterPanel(D.blotter(desk()), D.blotter(desk()).groups, {desk: desk(), view: 'simple'}), /<th class="p1 c-side"/);
  const cashed = desk(); cashed.accounts.alpaca_strategy.cash = 41000;
  assert.doesNotMatch(DV.systemHomes(cashed), /Not in this account read/);
  assert.match(DV.deskPage(cashed), /data-stat="cash"[^>]*><dt>Cash<\/dt><dd class="stat-v " data-tick="cash">\$41,000<\/dd>/);
});

test('counts on the Desk use the singular for one: "1 account", "1 event"', async () => {
  const src = (await import('node:fs')).readFileSync(new URL('./desk-view.js', import.meta.url), 'utf8');
  assert.doesNotMatch(src, /\.length\} (accounts|holdings|events)\b/, 'every Desk count goes through plural()');
});

test('the T-bill sweep reads as a cash sweep wherever a sleeve is named', () => {
  assert.equal(M.shortName('treasury'), 'T-bill sweep');
  assert.equal(M.ownerText({owners: ['treasury', 'credit-spread-equity-filter']}), 'T-bill sweep + Credit filter');
});

test('Sleeve monitor: each gated sleeve says what it holds, its nearest flip, its result against T-bills and its record against 126 sessions', () => {
  const d = {at: now, alphas: [
    {id: 'etf-sma-trend', state: 'PASS', forward: {unit: 'return', pnl: 0.01, n: 22, since: '2026-09-28T14:00:00Z'},
      forward_fill: {status: 'reconciled', pnl: -0.0005, n: 22, available_n: 20, since: '2026-09-28T14:00:00Z'},
      vs_tbills: {fill_return: -0.0005, cash_return: 0.0018, excess: -0.0023, days: 15.666, as_of: '2026-10-13T20:00:00Z', reason: null},
      leanings: [{asset: 'SPY', distance_pct: 0.0282, held_side: 'long', held_qty: 12}, {asset: 'EFA', distance_pct: -0.006, held_side: 'long', held_qty: 88}, {asset: 'QQQ', distance_pct: 0.001, held_qty: 0}]},
    {id: 'etf-tsmom-ls', state: 'PASS', forward: {unit: 'return', pnl: -0.02, n: 20, since: '2026-09-28T14:00:00Z'},
      leanings: [{asset: 'IWM', momentum: 0.0017, held_side: 'long', held_qty: 2}, {asset: 'TLT', momentum: -0.04, held_side: 'short', held_qty: -11}]},
    {id: 'crypto-trend', state: 'INCUBATE', forward: {unit: 'return', pnl: -0.06, n: 28, since: '2026-09-27T00:10:00Z'}, leanings: [{asset: 'BTC/USD', held_qty: 0, stopped: true}]},
    {id: 'ai-ideas', state: 'AI', forward: {unit: 'USD'}}]};
  const read = {rates: {status: 'ok', observed_date: '2026-10-13', curve: [{tenor: '1M', yield_pct: 4.11}, {tenor: '3M', yield_pct: 4.22}]}};
  const cards = D.sleeveCards(d, read);
  assert.deepEqual(cards.map(c => c.id), ['etf-sma-trend', 'etf-tsmom-ls', 'crypto-trend']);  // the AI sleeve has its own panel
  const [trend, mom, crypto] = cards;
  assert.equal(trend.holds, 'Long SPY, EFA'); assert.equal(trend.flip, 'EFA −0.6% from its average');
  assert.equal(trend.basis, 'fill'); assert.equal(trend.result, -0.0005); assert.equal(trend.sessions, 20);
  assert.equal(trend.cash, 0.0018); assert.equal(trend.excess, -0.0023);  // the served accrual, not the latest yield times elapsed time
  assert.equal(mom.holds, 'Long IWM · short TLT'); assert.equal(mom.flip, 'IWM momentum +0.2%, flips at 0'); assert.equal(mom.basis, 'model');
  assert.equal(crypto.holds, 'Flat · stopped out'); assert.equal(crypto.flip, null);
  const html = V.roadHtml(trend);
  assert.match(html, /20 of 126 fill sessions/);
  assert.match(html, /−0\.23 pp[\s\S]*against T-bills \+0\.18% over 16 d, as of 13 Oct/);
  assert.match(html, /EFA −0\.6% from its average/);
  // Without a served accrual the row says why; nothing is guessed, and the latest yield never stands in for it.
  const bare = V.roadHtml(D.sleeveCards(d, null)[1]);
  assert.match(bare, /unavailable: no T-bill accrual served/); assert.doesNotMatch(bare, /against T-bills \+/);
  const why = V.roadHtml(D.sleeveCards({at: now, alphas: [{id: 'etf-sma-trend', state: 'PASS', forward: {unit: 'return', pnl: 0.01, n: 2}, vs_tbills: {fill_return: 0.01, cash_return: null, excess: null, days: null, reason: 'no T-bill rate for the window'}}]}, null)[0]);
  assert.match(why, /unavailable: no T-bill rate for the window/);
  assert.equal(V.roadHtml(null), '');
});

test('T-bill comparison: the sign comes from the served same-period accrual, not the latest yield over elapsed time', () => {
  // Fill return 3%, cash actually accrued 2%: ahead by 1 pp. The latest 3-month yield (4% a year) over 360 d would have said
  // 3% - 4% = -1 pp.
  const d = {at: now, alphas: [{id: 'etf-sma-trend', state: 'PASS', forward: {unit: 'return', pnl: 0.03, n: 90, since: '2025-10-19T00:00:00Z'},
    forward_fill: {status: 'reconciled', pnl: 0.03, n: 90, available_n: 90, since: '2025-10-19T00:00:00Z'},
    vs_tbills: {fill_return: 0.03, cash_return: 0.02, excess: 0.01, days: 360, as_of: '2026-10-13T20:00:00Z', reason: null}}]};
  const read = {rates: {status: 'ok', observed_date: '2026-10-13', curve: [{tenor: '3M', yield_pct: 4}]}};
  const [c] = D.sleeveCards(d, read);
  assert.equal(c.excess, 0.01);
  assert.match(V.roadHtml(c), /\+1\.00 pp/);
  const src = readFileSync(new URL('./desk-model.js', import.meta.url), 'utf8');
  assert.doesNotMatch(src, /bill\.rate \* days/, 'no browser-side T-bill accrual');
});

test('Sleeve monitor: a sleeve below its backtest range above T-bills is flagged with the day it fell out; watch is named quietly', () => {
  const drift = (verdict, percentile, since = null) => ({verdict, percentile, since, excess: -0.031, days: 27, windows: 412, p50: 0.004, p5: -0.022, checked: '2026-10-24'});
  const d = {at: now, alphas: [
    {id: 'etf-sma-trend', state: 'PASS', forward: {unit: 'return', pnl: 0.01, n: 22}, drift: drift('below', 2, '2026-10-20'), leanings: []},
    {id: 'etf-tsmom-ls', state: 'PASS', forward: {unit: 'return', pnl: 0.01, n: 22}, drift: drift('watch', 14), leanings: []},
    {id: 'crypto-trend', state: 'INCUBATE', forward: {unit: 'return', pnl: 0.01, n: 22}, drift: drift('in_range', 55), leanings: []},
    {id: 'crypto-trend-basket', state: 'INCUBATE', forward: {unit: 'return', pnl: 0.01, n: 22}, drift: {verdict: 'unavailable', percentile: null}, leanings: []}]};
  const [below, watch, inside, none] = D.sleeveCards(d, null);
  assert.equal(below.drift.flag, true); assert.equal(below.drift.since, '2026-10-20');
  assert.match(below.drift.title, /2nd percentile of 412 same-length backtest windows/);
  assert.equal(watch.drift.flag, false); assert.equal(inside.drift, null); assert.equal(none.drift, null);
  const html = [below, watch, inside, none].map(V.roadHtml).join('');
  assert.match(html, /<b class="st st-drift" title="[^"]*Monitor only[^"]*">Behind backtest since 20 Oct<\/b>/);
  assert.equal((html.match(/st-drift/g) || []).length, 1);
  assert.match(html, /14th pct of backtest</);
});

test('Sleeve monitor: one real cost figure per sleeve against its backtest, flagged when the edge is gone at real costs', () => {
  const d = {at: now, alphas: [
    {id: 'etf-sma-trend', state: 'PASS', forward: {unit: 'return', pnl: 0.01, n: 22, since: '2026-09-28T14:00:00Z'},
      cost: {cost_bp: 0.46, assumed_bp: 8, verdict: 'within', fills: 40, basis: 'fee + spread and impact vs the market mid at the fill'}},
    {id: 'crypto-trend', state: 'INCUBATE', forward: {unit: 'return', pnl: -0.06, n: 28, since: '2026-09-27T00:10:00Z'},
      cost: {cost_bp: 45.2, assumed_bp: 40, verdict: 'edge_gone', fills: 55, edge: {assumed: 0.11, real: -0.02}, verdict_text: 'edge gone at real costs'}},
    {id: 'etf-tsmom-ls', state: 'PASS', forward: {unit: 'return', pnl: 0, n: 2, since: '2026-09-28T14:00:00Z'}}]};
  const [trend, crypto, bare] = D.sleeveCards(d, null);
  assert.equal(trend.cost.text, 'costs 0.5 bp/side vs 8.0 assumed'); assert.equal(trend.cost.bad, false);
  assert.equal(crypto.cost.text, 'costs 45 bp/side vs 40 assumed'); assert.equal(crypto.cost.bad, true);
  assert.match(crypto.cost.title, /edge over T-bills at real costs −2\.0%\/yr \(backtest \+11\.0%\)/);
  assert.equal(bare.cost, null);
  const html = [trend, crypto, bare].map(V.roadHtml).join('');
  assert.match(html, /<span class="down" title="[^"]*">costs 45 bp\/side vs 40 assumed · edge gone<\/span>/);
  assert.match(html, /<span title="[^"]*">costs 0\.5 bp\/side vs 8\.0 assumed<\/span>/);
  assert.equal(D.costLine({cost_bp: null}), null);
});

test('Real money: seven preconditions counted from what the desk serves; the owner\'s three marked his, nothing met without evidence', () => {
  const desk = {alphas: [{id: 'etf-sma-trend', forward_fill: {status: 'reconciled', pnl: -0.0005, n: 22, available_n: 20}}, {id: 'etf-tsmom-ls', forward_fill: {status: 'reconciled', pnl: 0.01, n: 40, available_n: 40}}], probes: {value: {crypto: {avg_actual_cost_bps: 21.8, model_cost_bps: 25}, equity: {avg_actual_cost_bps: 3, model_cost_bps: 2}, bybit_spot: {probes: 0}, kalshi: {avg_actual_cost_bps: 9, model_cost_bps: 1}}},
    settings: {switches: {window_days: 30, switches: {LAB_LIVE_EXECUTE: {kill: true, exercised: {at: '2026-10-24T05:53:16Z', within_days: true}},
      OKX_PERPS_TRADE: {kill: true, exercised: {at: null, within_days: false}}, PERPS_VENUE: {value: 'okx'}}}}};
  const system = {reconciliation: {clean_weeks_in_a_row: 1, target: 4, recorded: 9}, sources: [{job: 'alerts', status: 'disabled'}]};
  const rm = D.realMoney({desk, system});
  assert.deepEqual(rm.items.map(i => [i.key, i.met, i.detail]), [['books', false, '1/4 clean weeks'], ['record', false, '20/126 fill sessions'],
    ['costs', false, '1/3 inside the stress'], ['drills', false, 'paging off · 1/2 drilled'], ['venue', false, 'owner'], ['size', false, 'owner'], ['adr', false, 'owner']]);
  assert.equal(rm.items[1].href, M.routeFor('alpha', 'etf-sma-trend'));  // the named candidate's record, not the longest of any sleeve
  assert.match(rm.items[2].title, /not measured yet: Crypto · Bybit/);
  const html = DV.realMoneyLine(rm);
  assert.match(html, /Real money: 0 of 7 met/);
  assert.match(html, /<a class="rm-chip" href="#system"[^>]*><b>Books<\/b> 1\/4 clean weeks<\/a>/);
  assert.match(html, /<span class="rm-chip muted"[^>]*><b>Owner<\/b> venue, size, ADR<\/span>/);  // the owner's three, one chip
  // Met only on evidence: four clean weeks are met; an unread record is not.
  const done = D.realMoney({desk, system: {reconciliation: {clean_weeks_in_a_row: 4, target: 4}}});
  assert.equal(done.items[0].met, true); assert.equal(done.met, 1); assert.match(DV.realMoneyLine(done), /rm-chip up/);
  const none = D.realMoney({});
  assert.deepEqual(none.items.slice(0, 4).map(i => [i.met, i.detail]), [[false, 'unread'], [false, '0/126 fill sessions'], [false, 'unread'], [false, 'unread']]);
  assert.match(html, /id="real-money"/);
});

test('Venues: one line per venue with an order path, its account, what it holds and its orders today; reference venues left out', () => {
  const desk = {venues: [{id: 'alpaca', name: 'Alpaca', env: 'paper', role: 'execute', orders_24h: 3, fills_n: 359}, {id: 'kalshi', name: 'Kalshi', env: 'demo', role: 'execute', orders_24h: 0, fills_n: 45},
    {id: 'okx', name: 'OKX', env: 'demo', role: 'execute', orders_24h: 4, fills_n: 3}, {id: 'bybit', name: 'Bybit', env: 'demo', role: 'execute', orders_24h: 0, fills_n: 0}, {id: 'binance', role: 'reference'}],
    accounts: {alpaca_strategy: {equity: 98838.28}, kalshi_demo: {balance: {equity_usd: 878.91, total_usd: 878.91}}, okx_demo: {equity: 4965.88}}};
  const vs = D.venuePresence(desk, {rows: [{venue: 'alpaca'}, {venue: 'alpaca'}, {venue: 'binance', referenceOnly: true}]});
  assert.deepEqual(vs.map(v => [v.id, v.open, v.orders, v.size != null]), [['alpaca', 2, 3, true], ['kalshi', 0, 0, true], ['okx', 0, 4, true], ['bybit', 0, 0, false]]);
  const html = DV.venueLine(vs);
  assert.match(html, /<b>Alpaca paper<\/b> [^<]* · 2 open · 3 orders 24 h<\/span>/);
  assert.match(html, /vp-chip muted"[^>]*>.*<b>Kalshi demo<\/b> [^<]* · flat<\/span>/);
  assert.match(html, /<b>Bybit demo<\/b> not read · flat/);
  assert.match(html, /OKX demo: [^"]*demo, not evidence of an edge/);
  assert.equal(DV.venueLine([]), '');
});

test('the OKX account size is its USDT equity, never the perps budget (#3026)', () => {
  const venues = [{id: 'okx', role: 'execute', name: 'OKX', env: 'demo'}];
  const size = accounts => D.venuePresence({venues, accounts}, {rows: []})[0].size;
  assert.equal(size({okx_demo: {}, perps: {equity_budget: 4938.66}}), null);
  assert.equal(size({okx_demo: {equity: 120}, perps: {equity_budget: 4938.66}}), 120);
});
