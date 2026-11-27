// QA regression tests for the v2 trader room (PR #64, docs/product/ui-spec.md "v2: trader room", AGENTS.md "Execution
// safety"). The payload below is the shape the merged #61 backend builds from production on 2026-09-26: both OKX
// demo mirror perps are owned by the two crypto sleeves (`alpha: null`, `owners` both), and book.exposure has one leg
// per venue, alpha and instrument. Tests marked `todo` name a defect the owning role fixes; they pass once it is fixed.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';

// The coordinated browser replay writes these actual DOM measurements. Reusing its report keeps the
// viewport gate in the regression suite without a second browser/proxy or a synthetic CSS-only assertion.
test('round four browser geometry: visible body overflow, bounded page heads and panels on all five pages', {skip: !process.env.DESK_QA_GEOMETRY_REPORT}, () => {
  const report=JSON.parse(readFileSync(process.env.DESK_QA_GEOMETRY_REPORT,'utf8'));
  assert.ok(report.ref && report.frozen && report.evidence, 'Browser evidence must retain revision and fixture provenance');
  for (const width of [375,1024,1440]) for (const view of ['desk','markets','execution','research','system']) {
    const row=report.results.find(r=>r.width === width && r.view === view);
    assert.ok(row, `${view} at ${width} was measured`);
    const m=row.initial,label=`${view} at ${width}`;
    assert.equal(m.bodyOverflowX,'visible',`${label}: clipping must not mask document overflow`);
    assert.ok(m.scrollWidth<=width,`${label}: scrollWidth ${m.scrollWidth}`);
    assert.ok(m.edges.some(e=>e.cls === 'workspace-context'), `${label}: measured page head`);
    assert.ok(m.edges.some(e=>e.cls === 'workspace-context-tools'), `${label}: measured page controls`);
    for (const e of m.edges) assert.ok(e.right<=width+1,`${label}: ${e.cls} right edge ${e.right}`);
    assert.deepEqual(row.errors,[],`${label}: no page errors`);
    assert.deepEqual(row.blocked,[],`${label}: no external traffic`);
    if (row.state) assert.equal(row.state.survives,true,`${label}: disclosure choices survive refresh`);
    if (view === 'markets') {
      assert.ok(m.edges.some(e=>e.cls === 'mk-indexes'),`${label}: measured index strip`);
      assert.ok(m.screens<=(width === 375 ? 2.4 : 2),`${label}: ${m.screens} screens`);
      if (width === 1440) assert.ok(m.words<=450,`${label}: ${m.words} words`);
    }
    if (view === 'execution' && width === 1440) assert.ok(m.screens<=2.5,`${label}: ${m.screens} screens`);
  }
});

const at = '2026-09-26T06:28:22Z';
M.setNow(() => Date.parse(at));
const ui = {open: null, id: null, account: 'alpaca', expoAll: false, venue: 'all', state: 'all', board: 'crypto', stage: 'all'};
const alpha = (id, over = {}) => ({id, name: id, family: 'trend', edge: 'e', hypothesis: 'h', venues: [{id: 'alpaca', role: 'execute'}], structure: 'single',
  state: 'INCUBATE', allocation: 0.1, exposure_usd: 0, positions_n: 0, today_pl: null, open_pl: 0, risk: {drawdown: 0, kill: -0.25, used: 0},
  forward: {n: 1, pnl: 0, t: null, since: at, unit: 'return', series: []}, backtest: {holdout_sharpe: 0.6, t: 1.3, dsr: 0.99, expected: null},
  gate: [], next: {at: null, text: 'crypto session'}, ...over});
const perp = (symbol, qty, avg, mark, value, pnl) => ({symbol, side: 'long', qty, avg, mark, value, pnl, alpha: null, owners: ['crypto-trend', 'crypto-trend-basket']});
function desk() {
  return {
    at,
    accounts: {
      alpaca_strategy: {status: 'current', asOf: at, equity: 99961.2, dayChangeUSD: -39.2},
      kalshi_demo: {at, balance: 861.93, positions: []},
      // Today's OKX account read (the hedge job): USDT equity next to the demo's play-money total.
      perps: {venue: 'okx_demo', env: 'demo', at, equity: 4999.61, equity_budget: 4999.61, total_equity: 103729.39, positions: []},
      okx_demo: {env: 'demo', at, equity: 4999.34, day_pl: null, open_pl: -0.52, baseline_pl: null, error: null, keys: true,
        positions: [perp('BTC-USDT-SWAP', 0.0035, 83919.9, 83882.03, 293.59, -0.13), perp('ETH-USDT-SWAP', 0.096, 2687.02, 2682.97, 257.57, -0.39)]},
      binance_testnet: {env: 'testnet', at, equity: null, day_pl: 1.1, open_pl: null, baseline_pl: 8.24, error: null, keys: true, positions: []},
      bybit_demo: null,
      alpaca_positions: [
        {symbol: 'BTCUSD', asset_class: 'crypto', side: 'long', qty: 0.0705, current_price: 83945, market_value: 5921.8, unrealized_pl: -44.3, owners: ['crypto-trend', 'crypto-trend-basket']},
        {symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 17, current_price: 771.35, market_value: 13113, unrealized_pl: 57.85, owners: ['etf-sma-trend']}],
    },
    // The simulated Kalshi paper book (lab/predmarkets/paper_book.py): never an account balance.
    paper: {equity: 1234.56, simulated: true},
    alphas: [alpha('crypto-trend', {venues: [{id: 'alpaca', role: 'execute'}, {id: 'okx', role: 'execute'}], positions_n: 3, exposure_usd: 5859.66, open_pl: -40.2}),
      alpha('crypto-trend-basket', {venues: [{id: 'alpaca', role: 'execute'}, {id: 'okx', role: 'execute'}], positions_n: 3, exposure_usd: 678.86, open_pl: -4.63}),
      alpha('etf-sma-trend', {state: 'PASS', positions_n: 1, exposure_usd: 13113, today_pl: 0, open_pl: 57.85, risk: {drawdown: 0, kill: null}})],
    book: {missing: [], exposure: [
      {underlying: 'BTC', net_usd: 6215.39, legs: [{venue: 'alpaca', alpha: 'crypto-trend', instrument: 'spot', usd: 5303.14}, {venue: 'alpaca', alpha: 'crypto-trend-basket', instrument: 'spot', usd: 618.66},
        {venue: 'okx', alpha: 'crypto-trend', instrument: 'perp', usd: 262.91}, {venue: 'okx', alpha: 'crypto-trend-basket', instrument: 'perp', usd: 30.68}]},
      {underlying: 'ETH', net_usd: 257.57, legs: [{venue: 'okx', alpha: 'crypto-trend', instrument: 'perp', usd: 228.94}, {venue: 'okx', alpha: 'crypto-trend-basket', instrument: 'perp', usd: 28.63}]},
      {underlying: 'US equity', net_usd: 13113, legs: [{venue: 'alpaca', alpha: 'etf-sma-trend', instrument: 'shares', usd: 13113}]}]},
  };
}
const pulse = {totals: {alpaca: {equity: 99961.2, day_pl: -39.2, open_pl: 13.55}, kalshi_demo: {balance: 861.93, open_pl: 0}, perps: {equity: 4999.61, open_pl: -0.52}}};

test('AGENTS: the account model shows real accounts only: no Kalshi paper book, no OKX play money, no Binance testnet balance', () => {
  const bin = M.accountChips(desk(), pulse).find(c => c.venue === 'binance');
  assert.equal(bin.value, null);                          // the testnet is pre-funded: never its balance
  // Before accounts.okx_demo is served, the chip reads accounts.perps and still never total_equity.
  const d = desk(); delete d.accounts.okx_demo;
  const okx = M.accountChips(d, pulse).find(c => c.venue === 'okx');
  assert.equal(okx.value, 4999.61);
});

test('owners: the shared OKX mirror perps are never orphans', () => {
  const d = desk();
  const perps = M.allPositions(d, null).filter(p => p.venue === 'okx');
  assert.equal(perps.length, 2);
  assert.ok(perps.every(p => !p.orphan && !p.shared));
  assert.ok(!D.blotter(d).rows.some(r => r.flag === 'ORPHAN'));
  // Each owner lists both perps, with its own book.exposure part as the value.
  assert.deepEqual(M.positionsFor(d, 'crypto-trend').filter(p => p.venue === 'okx').map(p => p.share), [262.91, 228.94]);
  assert.deepEqual(M.positionsFor(d, 'crypto-trend-basket').filter(p => p.venue === 'okx').map(p => p.share), [30.68, 28.63]);
});

test('Desk blotter: no mixed account total, unknown group day stays unavailable, and each position counts once', () => {
  const d = desk();
  d.accounts.alpaca_positions[0].unrealized_intraday_pl = 1; // SPY is unknown: never show a partial group sum.
  const b = D.blotter(d, pulse), html = DV.blotterPanel(b, b.groups);
  assert.doesNotMatch(html, /<tfoot>|Total ·/);
  assert.deepEqual(b.groups.map(g => [g.venue, g.rows.length]), [['alpaca', 2], ['okx', 2]]);
  assert.equal(b.groups.find(g => g.venue === 'alpaca').day, null);
  for (const g of b.groups) {
    const subtotal = html.match(new RegExp(`<tr class="gsum[^\"]*" id="${g.id}">[\\s\\S]*?<\\/tr>`))[0];
    assert.match(subtotal, /<small class="g-n">2<\/small>/);
    assert.match(subtotal, /Open day <span class="muted"[^>]*>—<\/span>/);
  }
  const ids = [...html.matchAll(/<tr class="row pos[^\"]*" id="([^\"]+)"/g)].map(m => m[1]);
  assert.equal(ids.length, 4);
  assert.equal(new Set(ids).size, 4);
  assert.match(html, />4 on 2 accounts/);
});

test('Desk by strategy: a shared perp under one owner shows that owner\'s part (not the whole position\'s P&L under each)', () => {
  const d = desk(), b = D.blotter(d), groups = D.blotterByStrategy(d, null, b);
  const html = DV.blotterPanel(b, groups, {group: 'strategy'});
  const trend = html.match(/<tbody class="grp desk-group-rows" id="rows-grp-crypto-trend">[\s\S]*?<\/tbody>/)[0];
  assert.doesNotMatch(trend, /−\$44\.30</);  // the whole BTCUSD P&L is not shown under a part owner
  assert.match(trend, /class="part"/);
});

test('Net exposure groups paper legs by class and keeps demo apart in the legacy fallback', () => {
  const html=V.exposurePanel(desk(),ui);
  const crypto=html.match(/<li[^>]*id="x-crypto"[^>]*>([\s\S]*?)<\/li>/)[1];
  assert.match(crypto,/\+\$5,922/); // Only the two Alpaca legs, 5303.14 + 618.66.
  assert.doesNotMatch(crypto,/6,215/); // The mixed paper/demo legacy net is not the headline.
  const demo=html.match(/<li class="exposure-demo">([\s\S]*?)<\/li>/)[1];
  assert.match(demo,/not counted in results/);assert.match(demo,/\+\$551/);
  const open=V.exposurePanel(desk(),{...ui,expoOpen:'Crypto'});
  assert.match(open,/id="x-btc"/);assert.match(open,/id="x-eth"/);

});

const css = readFileSync(new URL('./v2.css', import.meta.url), 'utf8');
// Fixed in #64: the header carries PAPER · DEMO at every width (the spec's header), and the tab row's full label
// shows from 640 px. No rule hides the header label, and the phone rules make room for it.
const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');  // v2 is the terminal at / (#16)
test('honesty: PAPER · DEMO stays visible at every width (375 px included)', () => {
  assert.match(html, /<header class="v-head">[\s\S]*?<span class="envhead"[^>]*>Paper · Demo<\/span>[\s\S]*?<\/header>/);
  assert.doesNotMatch(css, /\.envhead\s*\{[^}]*display:\s*none/);
  assert.doesNotMatch(css, /[^-]\.envhead[^{]*\{[^}]*(visibility:\s*hidden|font-size:\s*0)/);
});

// QA re-review at 05918ca, with the branch's own backend: /api/markets/cross serves `series` from the marketdata
// history, which is empty until the job has run (the first minutes after a deploy, or a coin without history).
const crossDesk = () => ({...desk(), cross_venue: {at, reference: 'coinbase', venues: ['okx'], events: [], rows: [{symbol: 'SOL', ref_mid: 120.44, change_24h: null,
  dislocation_bps: 2.8, quotes: {}, best: {kind: 'funding', long: 'kraken', short: 'hyperliquid', gross_bps: 47, fees_bps: 38, net_bps: 6.6, tradeable: true, why: 'w'}, spark: []}]}});
const empty = {symbol: 'SOL', at, range: '1D', since: null, series: {ref: [], dev_bps: {}, funding_ann: {}}, brackets: null, brackets_note: 'not served yet: no model'};
test('Markets: an empty cross-venue history says so in one line instead of drawing empty chart frames', () => {
  const html = V.marketDetail(crossDesk(), 'SOL', empty, null);
  assert.doesNotMatch(html, /data-chart="cross"/);
  assert.match(html, /class="v-empty/);
});

test('Markets: the funding chart labelled 7D reads the 7D series (spec: funding by venue over 7 days)', () => {
  const js = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(js, /range=7D/);
});

// QA re-review at 2d131ad: System went from 1:1 to 3fr:2fr and Rate headroom from 110 to 124 px, so at 1024 px the
// Mainnet data panel (the 2fr column) leaves the Feed column about 66 px and cuts every name but OKX ("Bina…",
// "Hyper…", "Kals…"; CDP measure: 90/125 px for Hyperliquid). The Feed text column must fit "Hyperliquid" beside its
// code at 1024 px: about 130 px with the cell padding.
test('System at 1024 px: the Mainnet data Feed column fits a venue code and its full name', () => {
  const css2 = readFileSync(new URL('./v2.css', import.meta.url), 'utf8');
  const fr = (css2.match(/\.g-sys \{ grid-template-columns: minmax\(0, (\d+)fr\) minmax\(0, (\d+)fr\); \}/) || []).slice(1).map(Number);
  const share = fr.length ? fr[1] / (fr[0] + fr[1]) : 1;
  const panel = (1024 - 2 * 16 - 12) * share - 2 - 2 * 12;   // page padding, grid gap, panel border, body padding
  const html = V.systemPage({sources: [], marketdata: {health: [{venue: 'hyperliquid', last_quote_at: at, rate_headroom: 0.9, errors_1h: 0}]}});
  const feedHead = html.split('<thead>')[2] || html.split('<thead>')[1];
  const fixed = [...feedHead.matchAll(/<th class="(p\d)[^"]*" data-w="(\d+)px"/g)].filter(([, p]) => p !== 'p3').reduce((s, [, , w]) => s + +w, 0);
  assert.ok(panel - fixed >= 130, `Feed column ${Math.round(panel - fixed)} px at 1024 (fixed ${fixed} px of ${Math.round(panel)})`);
});

test('System: healthy feeds fold under one line; a stale, blocked or erroring feed leads', () => {
  const now = Date.parse(at), ago = s => new Date(now - s * 1000).toISOString();
  const health = [{venue: 'okx', last_quote_at: ago(20), errors_1h: 0}, {venue: 'binance', last_quote_at: ago(30), errors_1h: 1},
    {venue: 'kalshi', expected: false}, {venue: 'bybit', last_quote_at: ago(600), errors_1h: 0}];
  const html = V.systemPage({sources: [], marketdata: {health}}, now);
  const lead = html.match(/id="health"[\s\S]*?<\/section>/)[0];
  assert.match(lead, /Bybit prices/); assert.doesNotMatch(lead, /OKX prices|Binance prices|Kalshi prices/);
  assert.match(html.match(/id="mainnet"[\s\S]*?<\/table>/)[0], /OKX prices/, 'every feed stays one row in Data sources');
});

test('QA #79: after a failed read no header chip shows a figure or a read time; the next good read restores both', () => {
  const failedAt = '2026-09-26T06:27:00Z', lastOk = '2026-09-26T06:20:00Z';
  const d = desk();
  // the backend's failed shapes: accounts.kalshi_demo {error, failed_at, last_ok_at}; accounts.okx_demo and
  // binance_testnet {env, keys, error, failed_at, last_ok_at}; accounts.perps still carries its failure time as `at`
  d.accounts.kalshi_demo = {error: 'KalshiError: 503', failed_at: failedAt, last_ok_at: lastOk};
  d.accounts.binance_testnet = {env: 'testnet', keys: true, error: 'TimeoutError: read timed out', failed_at: failedAt, last_ok_at: lastOk};
  d.accounts.okx_demo = {env: 'demo', keys: true, error: 'NetworkError: okx 502', failed_at: failedAt, last_ok_at: lastOk};
  d.accounts.perps = {venue: 'okx_demo', env: 'demo', error: 'NetworkError: okx 502', at: failedAt, positions: []};
  const pulse = {totals: {kalshi_demo: {balance: null, open_pl: null, error: 'KalshiError: 503', failed_at: failedAt, last_ok_at: lastOk}}};
  const chips = Object.fromEntries(M.accountChips(d, pulse).map(c => [c.venue, c]));
  for (const venue of ['kalshi', 'okx', 'binance']) {
    const c = chips[venue];
    assert.equal(c.error, 'source failed', venue); assert.equal(c.value ?? null, null, venue); assert.equal(c.open ?? null, null, venue);
    assert.equal(c.at ?? null, null, venue);  // a failure time is never a read time
  }
  // before accounts.okx_demo is served the OKX chip comes from accounts.perps, whose failed `at` is the failure time
  delete d.accounts.okx_demo;
  const okx = M.accountChips(d, pulse).find(c => c.venue === 'okx');
  assert.equal(okx.error, 'source failed'); assert.equal(okx.value ?? null, null); assert.equal(okx.at ?? null, null);
  // recovery: the good shapes carry figures and their own read time again
  const good = Object.fromEntries(M.accountChips(desk()).map(c => [c.venue, c]));
  assert.equal(good.kalshi.error, null); assert.equal(good.kalshi.value, 861.93); assert.equal(good.kalshi.at, at);
  assert.equal(good.okx.error, null); assert.equal(good.okx.value, 4999.34); assert.equal(good.okx.at, at);
  assert.equal(good.binance.at, at);
});

test('#821 Markets: the Our instruments Rule column wraps two sleeve rules instead of fixing a width (#2142 c)', () => {
  const css2 = readFileSync(new URL('./v2.css', import.meta.url), 'utf8');
  // "150d +10.3% / mom +15.7%" and its intraday small line wrap inside a fluid column; no th carries a pixel width.
  assert.doesNotMatch(css2, /#market-instruments th[^{]*\{[^}]*\bwidth:\s*\d+px/);
  assert.match(css2, /#market-instruments \.market-rule \{ white-space:normal;/);
});
