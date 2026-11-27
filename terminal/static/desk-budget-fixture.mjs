// Hand-written test fixtures for the pages' layout budgets (desk-budget-test.mjs, docs/product/ui-spec.md "Tidy rules"). Invented
// values only: a full book of twelve positions, two planned sessions and a kill that needs attention, plus the empty
// account a fresh dev service serves. Not served by the terminal.
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import * as E from './economy.js';
import * as J from './journal.js';
export const NOW = '2026-11-02T10:00:00Z';
const HELD = [
  ['SPY', 'SPDR S&P 500 ETF Trust', 42, 512.4, 21520, 310, 'etf-sma-trend'], ['BIL', 'SPDR 1-3 Month T-Bill ETF', 180, 91.6, 16488, 12, 'etf-sma-trend'],
  ['QQQ', 'Invesco QQQ Trust', 24, 448.2, 10756, -96, 'etf-sma-trend'], ['IEF', 'iShares 7-10 Year Treasury Bond ETF', 96, 94.8, 9100, 41, 'etf-sma-trend'],
  ['GLD', 'SPDR Gold Shares', 26, 240.1, 6242, 188, 'etf-sma-trend'], ['DBC', 'Invesco DB Commodity Index Tracking Fund', 180, 22.3, 4014, -38, 'etf-sma-trend'],
  ['BTC/USD', 'Bitcoin', 0.031, 92000, 2852, 77, 'crypto-trend-basket'], ['ETH/USD', 'Ether', 0.62, 3100, 1922, -61, 'crypto-trend-basket'],
  ['SOL/USD', 'Solana', 7.4, 168, 1243, -5, 'crypto-trend-basket'], ['BMY', 'Bristol-Myers Squibb', 18, 55.2, 994, 23, 'ai-ideas'],
  ['XLE', 'Energy Select Sector SPDR', 9, 88.3, 795, 8, 'ai-ideas'], ['AVAX/USD', 'Avalanche', 12, 34.5, 414, -14, 'crypto-trend-basket'],
];
const position = ([symbol, name, qty, price, value, pnl, owner]) => ({symbol, name, asset_class: symbol.includes('/') ? 'crypto' : 'us_equity', side: 'long', qty, avg_entry_price: (value - pnl) / qty,
  current_price: price, market_value: value, cost_basis: value - pnl, unrealized_pl: pnl, unrealized_intraday_pl: Math.round(pnl / 4), owners: [owner]});
const series = (start, moves) => moves.map((m, i) => [`2026-11-02T0${i}:00:00Z`, start + m]);

export function fullDesk() {
  const positions = HELD.map(position);
  return {at: NOW, source: 'budget-fixture', accounts: {
    alpaca_strategy: {status: 'current', asOf: NOW, equity: 98563, cash: 22303, dayChangeUSD: -156,
      invested: {gross_usd: 76340, gross_pct: 0.774525, ex_cash_usd: 59852, ex_cash_pct: 0.607238, cash_equivalent_usd: 16488, cash_equivalents: ['BIL'], equity_usd: 98563, as_of: NOW, source: 'Alpaca paper account read (account job)', basis: 'gross is long plus short value', reason: null}}, positions_index: positions, alpaca_positions: positions,
    kalshi_demo: {status: 'current', asOf: NOW, value: 1000, balance: 1000},
  }, alphas: [{id: 'etf-sma-trend', name: 'ETF SMA trend', state: 'PASS', allocation: 0.6, venue: 'alpaca', edge: 'US ETFs, trend', hypothesis: 'Faber GTAA: holding each asset class only above its long moving average keeps most of the return with much smaller drawdowns.', forward_fill: {status: 'reconciled', pnl: 0.021, since: '2026-08-01T00:00:00Z', n: 62, available_n: 62, meta: {status: 'ok'}}, vs_tbills: {fill_return: 0.021, cash_return: 0.009, excess: 0.012, days: 62, as_of: NOW, reason: null}, vs_benchmark: {benchmark: 'SPY', declared_in: 'lab/experiments/etf-sma-trend.toml', fill_return: 0.021, benchmark_return: 0.034, start: '2026-08-03', end: '2026-11-02', sessions: 62, state: 'complete', as_of: NOW, source: 'Alpaca · sip', basis: 'price return', label: null, note: null, reason: null}, today_pl: -82.4, risk: {kill: -0.12, kill_basis: 'rule', drawdown: -0.09, used: 0.75, as_of: NOW}},
    {id: 'crypto-trend-basket', name: 'Crypto trend basket', state: 'INCUBATE', allocation: 0.1, venue: 'alpaca', edge: 'Crypto, trend', hypothesis: 'Per-coin trend following across about thirty coins (Moskowitz, Ooi and Pedersen 2012, "Time Series Momentum"; Liu and Tsyvinski 2021): each coin is held only while it is above its own moving average, so the basket earns BTC-like returns with smaller drawdowns and positive alpha after costs.', forward: {unit: 'return', pnl: 0.006, n: 21, since: '2026-10-01T00:00:00Z'}, vs_tbills: {fill_return: 0.006, cash_return: 0.003, excess: 0.003, days: 21, as_of: NOW, reason: null}, vs_benchmark: {benchmark: 'BTC', declared_in: 'lab/experiments/crypto-trend-basket.toml', fill_return: 0.006, benchmark_return: -0.012, start: '2026-10-01', end: '2026-11-02', sessions: 21, state: 'complete', as_of: NOW, source: 'Alpaca · crypto', basis: 'price return', label: null, note: null, reason: null}, today_pl: 14.2, risk: {kill: -0.25, kill_basis: 'rule', drawdown: -0.15, used: 0.6, as_of: NOW}},
    {id: 'ai-ideas', name: 'AI ideas', state: 'INCUBATE', allocation: 0.1, venue: 'alpaca'},
    ...Array.from({length: 6}, (_, i) => ({id: `scanner-${i}`, name: `Scanner ${i}`, state: 'SHADOW', venue: 'kalshi', edge: 'Event gaps'}))],
  sleeve_dollars: {as_of: NOW, sleeves: {'etf-sma-trend': {allocation: 59000, realized: 120.4, unrealized: 310.22, fees: 1.1, nav_usd: 59429.52, identity_gap: null, fills: 40, held: 6, status: 'ok', unmarked: []},
    'crypto-trend-basket': {allocation: 9856, realized: 0, unrealized: 42.5, fees: 0.4, nav_usd: 9898.1, identity_gap: null, fills: 6, held: 4, status: 'ok', unmarked: []}}},
  agreement: {counts: {opposed: 1, split: 1, agree: 4, single: 2}, rows: [
    {venue: 'alpaca', symbol: 'XLE', held: 'long', status: 'opposed', watch: false, text: 'AI ideas long, ETF trend out.', votes: [{method: 'ai-ideas', kind: 'ai', stance: 'long', detail: 'open idea'}, {method: 'etf-sma-trend', kind: 'rule', stance: 'flat', detail: 'out'}, {method: 'Analyst', kind: 'ai', stance: 'short', detail: 'review: energy rolls over'}]},
    {venue: 'alpaca', symbol: 'QQQ', held: 'long', status: 'split', watch: false, text: 'ETF trend long, the AI out.', votes: [{method: 'etf-sma-trend', kind: 'rule', stance: 'long'}, {method: 'Analyst', kind: 'ai', stance: 'flat'}]},
    ...['SPY', 'GLD', 'IEF', 'BTC/USD'].map(symbol => ({venue: 'alpaca', symbol, held: 'long', status: 'agree', watch: false, text: 'Both long.', votes: [{method: 'etf-sma-trend', kind: 'rule', stance: 'long'}, {method: 'Analyst', kind: 'ai', stance: 'long'}]})),
    ...['NVDA', 'TLT'].map(symbol => ({venue: 'alpaca', symbol, held: null, status: 'single', watch: false, text: 'One view.', votes: [{method: 'Analyst', kind: 'ai', stance: 'watch'}]}))]},
  ai_ideas: {scorecard: {all: {n: 7, hit_rate: 0.571, alpha: {mean: 0.004}, return: {mean: 0.006}, excess_tbill: {mean: 0.005}}}},
  cross_venue: {rows: [{symbol: 'BTC', ref_mid: 92014.5, change_24h: 0.0113, spark: [91000, 91400, 91200, 92014]}]},
  plan: {at: NOW, value: {status: 'preview', computed_at: NOW, executed: false, session_at: '2026-11-02T14:30:00Z',
    orders: [{symbol: 'SPY', side: 'buy', notional: 760, why: 'rebalance', sleeves: [{name: 'etf-sma-trend'}]}, {symbol: 'BIL', side: 'sell', notional: 400, why: 'rebalance', sleeves: [{name: 'etf-sma-trend'}]}],
    crypto: {session_at: '2026-11-03T00:10:00Z', orders: [{symbol: 'ETH/USD', side: 'sell', notional: 120, why: 'trend exit', sleeves: [{name: 'crypto-trend-basket'}]}], bar: {complete: true}}}},
  book: {classes: [{asset_class: 'Equities', paper_usd: 49000, demo_usd: 0, children: []}, {asset_class: 'Crypto', paper_usd: 6431, demo_usd: 0, children: []}], demo_usd: 0, missing: []}};
}
export const fullData = () => ({pulse: {at: NOW, heartbeat: NOW}, read: null, fills: [], activity: [], orders: [], korders: [], trades: [],
  system: {at: NOW, sources: [{name: 'trader', status: 'ok', fresh: true}], reconciliation: {clean_weeks_in_a_row: 1, target: 4, recorded: 20}}, equity: {alpaca: {venue: 'alpaca', base_value: 98719, points: series(98719, [0, 40, -30, -90, -60, -156])},
    'alpaca:1M': {venue: 'alpaca', base_value: 96500, points: series(96500, [0, 400, 900, 1500, 2100, 2063]), first_at: '2026-10-03T00:00:00Z', change: 2063, change_return: 0.021378, change_return_reason: null, basis: 'recorded reads', at: NOW,
      benchmarks: {start: '2026-10-03', end: '2026-11-02', spy: {return: 0.034, start: '2026-10-03', end: '2026-11-02', source: 'forward benchmark job', basis: 'price return', reason: null}, tbills: {return: 0.0036, days: 30, source: 'FRED DTB3', basis: 'simple interest', reason: null}}}}});
export const emptyDesk = () => ({at: NOW, source: 'budget-fixture', accounts: {}, alphas: [], plan: null, book: {}});
export const emptyData = () => ({pulse: {at: NOW}, read: null, fills: [], activity: [], orders: [], korders: [], trades: [], system: {sources: []}, equity: {}});

// ---------------------------------------------------------------- Markets, Trades, Research, System (a full day, invented)
const after = (now, hours) => new Date(Date.parse(now) + hours * 3600e3).toISOString();
export function fullRead(now = NOW) {
  const lean = (asset, symbol, name, today_pct) => ({asset, symbol, name, direction: 'up', confidence: 'medium', why: 'above its average', today_pct, today_basis: 'intraday', today_price: 100 * (1 + today_pct / 100), today_session: now.slice(0, 10), signal_session: now.slice(0, 10), metric: {status: 'ok'}, today_metric: {status: 'ok'}});
  return {at: now, regime: {label: 'neutral', score: -19, score_prev: -12, score_change: -7, score_prev_session: '2026-10-30', computed_at: now, metric: {status: 'ok', computed_at: now, scored_components: ['vix']}, conviction: 0.4,
    threshold_distance: {risk_on: {threshold: 25, pts: 44}, risk_off: {threshold: -25, pts: 6}}, components: [{key: 'vix', name: 'VIX level', value: 19.4, unit: 'pts', contribution_pts: -9, scored: true, source_info: {key: 'cboe', name: 'Cboe', url: 'https://www.cboe.com'}, metric: {status: 'ok', observed_at: now}}],
    score_history: [-4, -8, -12, -19].map((score, i) => ({score, at: after(now, i * 3 - 9)}))},
  gauges: {vix: {level: 19.4, change: 0.62, as_of: now}},
  mood: {stance: 'neutral', headline: 'Rates up and stocks soft, but no panic', at: now, drivers: [{name: 'Rates', text: 'The 10-year rose 6 bp', why: 'Higher yields press on stock valuations'}], for_us: [{symbol: 'SPY', text: 'SPY stays long; it would exit below its 200-day average'}], sources: ['Cboe']},
  session_summary: {facts: {status: 'ok', computed_at: now}, analyst: {headline: 'Rates lead, stocks follow', summary: 'Neutral regime at -12 as yields rose; credit and volatility stayed calm.', model: 'vertex:google/gemini-3.5-flash', freshness: 'fresh', accepted_at: after(now, -1), sources: [{n: 1, headline: 'ISM Report', url: 'https://www.ismworld.org', source: 'ISM', at: after(now, -3)}], points: [
    {title: 'Rates are the story', detail: 'The 10-year yield rose 6 basis points after a firm ISM print, and SPY fell with rate-sensitive sectors.', refs: [1]},
    {title: 'Crypto held up', detail: 'Bitcoin kept its range while stocks fell; the crypto basket stays long.', refs: []},
    {title: 'Volatility is calm', detail: 'VIX is under 20: nervous, not stressed. No sleeve changes on it alone.', refs: []},
    {title: 'What it means for us', detail: 'No exit is close. The trend sleeve rebalances at the next session as planned.', refs: []}]}},
  today: {analyst_superseded: {changes: ['+ buy 2 SPY', '− sell 5 BIL'], regime_then: -12, regime_now: -19, plan_at: now}, leanings: [lean('SPY', 'SPY', 'S&P 500', -0.42), lean('QQQ', 'QQQ', 'Nasdaq 100', -0.71), lean('BTC', 'BTC/USD', 'Bitcoin', 1.13)],
    catalysts: [{event: 'ISM services', time: after(now, 4), importance: 2, time_basis: 'official schedule', source: 'ISM'}, {event: 'Jobless claims', time: after(now, 26), importance: 2, time_basis: 'official schedule', source: 'DOL'},
      {event: 'CPI', time: after(now, 50), importance: 3, time_basis: 'official schedule', source: 'BLS'}, {event: 'FOMC minutes', time: after(now, 74), importance: 3, time_basis: 'official schedule', source: 'Fed'}]},
  answer: {clauses: [{text: 'SPY −0.4% intraday'}]}, rates: {status: 'ok', curve: [{tenor: '3M', yield_pct: 4.2}], observed_date: now.slice(0, 10)}, sources: []};
}
export const fullBars = (symbol, start = symbol === 'BTC/USD' ? 92000 : symbol === 'QQQ' ? 448 : 512) => ({symbol, tf: '1Day', feed: 'iex', bars: Array.from({length: 30}, (_, i) => {
  const c = start * (1 + Math.sin(i / 4) * 0.02 + i * 0.001);
  return {t: 1790000000 + i * 86400, o: c * 0.999, h: c * 1.004, l: c * 0.996, c, v: 1000};
})});
export function fullFills(now = NOW) {
  return Array.from({length: 12}, (_, i) => {
    const [symbol, venue] = i % 4 === 3 ? ['BTC/USD', 'alpaca'] : [['SPY', 'BIL', 'QQQ'][i % 4], 'alpaca'];
    return {id: `f${i}`, order_id: `o${i}`, at: after(now, -2 - i * 3), venue, symbol, side: i % 3 ? 'buy' : 'sell', qty: 4 + i, price: 100 + i, fee: 0.1, mainnet_mid: 100 + i, slip_bps: 1.5, alpha: i % 4 === 3 ? 'crypto-trend-basket' : 'etf-sma-trend', alpha_basis: 'order tag'};
  });
}
export function fullResearch(now = NOW) {
  const exp = (experiment, verdict, stage, holdout_t) => ({experiment, verdict, stage, holdout_t, holdout_sharpe: holdout_t / 2, dev_dsr: 0.6, trials: 12, venues: ['alpaca'], hypothesis: `${experiment} beats its benchmark after costs`, live: stage === 'live', family: 'trend',
    owner_decisions: experiment === 'etf-sma-trend' ? [{schema_version: 1, research_id: experiment, action: 'Raise the allocation?', expires_at: after(now, 72)}] : []});
  const day = (n) => after(now, 24 * n).slice(0, 10);
  const next = (experiment, n, event, phase) => ({experiment, window: {start: day(n), end: day(n + 60)}, look_after: day(n + 70), must_look_by: day(n + 130), next: {date: day(n), event}, phase});
  const whats_next = {as_of: now.slice(0, 10), count: 8, decided: 9, unreadable: [], source: 'lab/experiments/*.toml',
    rows: [next('perp-liquidation-reversion', 5, 'window opens', 'before window'), next('kalshi-maker-queue-forward', 18, 'window opens', 'before window'), next('crypto-trend-basket', 30, 'window closes', 'in window'),
      next('etf-sma-trend', 41, 'one look', 'awaiting look'), next('perp-funding-carry-hl1', 55, 'window closes', 'in window'), next('tokenized-gap', 66, 'window opens', 'before window'),
      next('fx-carry-g10', 80, 'one look', 'awaiting look'), next('credit-spread-filter', 95, 'window closes', 'in window')]};
  return {whats_next, leaderboard: {generated_at: now, total_trials: 240, experiments: [exp('etf-sma-trend', 'PASS', 'live', 3.1), exp('crypto-trend-basket', 'INCUBATE', 'incubate', 2.2), ...Array.from({length: 10}, (_, i) => exp(`failed-idea-${i}`, 'FAIL', 'fail', 0.2))]}};
}
const CRITICAL_JOBS = new Set(['trader', 'scanners']);
const job = (name, status, now, extra = {}) => ({name, job: name.toLowerCase().replaceAll(' ', '-'), critical: CRITICAL_JOBS.has(name.toLowerCase()), status, updatedAt: after(now, status === 'fresh' ? -0.2 : -9), cadence: 'every 1 h', cadenceSeconds: 3600, ...extra});
export function fullSystem(now = NOW) {
  return {at: now, sources: [job('Trader', 'fresh', now), job('Scanners', 'fresh', now), job('Backup', 'fresh', now), job('Options', 'fresh', now), job('Forecaster', 'stale', now), job('Desk analyst', 'error', now, {error: 'RuntimeError: quota exceeded'})],
    marketdata: {health: [{venue: 'okx', last_quote_at: after(now, -0.01), errors_1h: 0, rate_headroom: 0.8}, {venue: 'kalshi', expected: false}]},
    reconciliation: {status: 'partial', window: {start: after(now, -9), end: now}, cash: {status: 'partial', opening: 98000, closing: 98500, reason: 'fees:partial'}, orders: {total: 12, reconciled: 11}, sources: {fees: {status: 'partial', reason: 'fee record late'}}},
    journal: {items: [{at: now, kind: 'release', text: 'Release 2026-11-02', source: 'github'}]}};
}
const ERRORS = ['backup failed', 'scanner timed out', 'options read refused', 'forecast quota hit', 'alert sink down', 'ledger write late', 'probe missing'];
export const fullErrors = (now = NOW) => ERRORS.map((message, i) => ({id: `e${i}`, kind: 'error', at: after(now, -1 - i), message}));

// The budget's counters, on rendered markup: what a reader sees before opening anything.
export function visibleHtml(html) {
  // A closed <details> shows its summary only, whatever it nests; a walk, so an open disclosure inside a closed one stays hidden.
  const stack = []; let hidden = 0, out = '', fresh = false;
  for (const part of html.split(/(<details\b[^>]*>|<\/details>)/)) {
    if (part.startsWith('<details')) {
      const open = /\bopen\b/.test(part);
      if (!hidden) out += part;
      stack.push(open);
      if (!open) { hidden++; fresh = hidden === 1; }
    } else if (part === '</details>') {
      if (!stack.pop()) hidden--;
      if (!hidden) out += part;
    } else if (!hidden) out += part;
    else if (fresh) { out += (part.match(/<summary[^>]*>.*?<\/summary>/s) || [''])[0]; fresh = false; }
  }
  return out.replace(/<(tbody|table|tr|div|section|p|ul|li)\b[^>]*\bhidden\b[^>]*>.*?<\/\1>/gs, '');
}
export const visibleWords = html => visibleHtml(html).replace(/<(script|style)\b.*?<\/\1>/gs, ' ').replace(/<[^>]+>/g, ' ').replace(/&[a-z]+;/g, ' ').split(/\s+/).filter(w => /[\p{L}\p{N}]/u.test(w));
export const blocks = html => (visibleHtml(html).match(/ data-block="/g) || []).length;  // a closed fold's blocks are not on the first screen

// The budgets live in one table, docs/product/ui-spec.md "Page budgets"; the node test and the browser test both read it here.
export const SPEC_PATH = new URL('../../docs/product/ui-spec.md', import.meta.url);
export function parseBudgets(text) {
  const lines = text.split(/\r?\n/), at = lines.findIndex(l => /^###\s+Page budgets\s*$/.test(l));
  if (at < 0) throw new Error('docs/product/ui-spec.md has no "Page budgets" heading');
  const out = {};
  for (let i = at + 1; i < lines.length && !/^#{1,3}\s/.test(lines[i]); i++) {
    if (!lines[i].startsWith('|') || /^\|[\s|:-]+\|?$/.test(lines[i]) || /^\|\s*Page\b/.test(lines[i])) continue;
    const cells = lines[i].split('|').slice(1, -1).map(c => c.trim()), blocks = Number(cells[1]), words = Number(cells[2]);
    if (cells.length < 4 || !Number.isInteger(blocks) || !Number.isInteger(words)) throw new Error(`ui-spec.md line ${i + 1}: a Page budgets row is | Page | blocks | words | first screen |, got "${lines[i]}"`);
    out[cells[0].toLowerCase()] = {blocks, words};
  }
  return out;
}
export const budgetOf = (page, text = readFileSync(SPEC_PATH, 'utf8')) => {
  const b = parseBudgets(text)[page];
  if (!b) throw new Error(`ui-spec.md "Page budgets" has no row for ${page}`);
  return b;
};

// ---------------------------------------------------------------- one copy of the page renderers (budget and plain-words tests)
const now = Date.parse(NOW);
const index = {SPY: fullBars('SPY'), QQQ: fullBars('QQQ'), BTC: fullBars('BTC/USD')};

export const pages = {
  markets: (d, full) => V.marketsPage(d, full ? fullRead() : null, {board: 'crypto', index: full ? index : {}, econ: E.econSections(d, full ? fullRead() : null, {}, now)}),
  trades: (d, full) => V.executionPage(d, full ? fullFills() : [], {open: null, trades: full ? [{symbol: 'SPY', venue: 'alpaca', side: 'sell', qty: 2, entry: 500, exit: 505, pnl: 10, pct: 0.01, closedAt: NOW, openedAt: NOW}] : []}),
  research: (d, full) => V.researchWorkspacePage(d, full ? fullResearch() : null, {venue: 'all', state: 'all', read: full ? fullRead() : null, homes: DV.researchHomes(d, full ? fullData() : emptyData())}),
  system: (d, full) => V.systemPage(full ? fullSystem() : {sources: []}, now, M.recentErrors(full ? [fullErrors()] : [[]], now), {desk: d, homes: DV.systemHomes(d, full ? fullData() : emptyData())}),
};

// The Journal's month and tapped day (the same invented records journal-test.mjs reads).
const JOURNAL_MONTH = {at: '2026-10-23T08:30:00Z', month: '2026-10', tz: 'Asia/Jerusalem', note: 'Realized P&L of closed trades.',
  days: {'2026-10-01': {pnl: 1234.5, trades: 3, wins: 2, losses: 1, fills: 6, fees: 1.2, by_account: {}},
    '2026-10-02': {pnl: -7, trades: 1, wins: 0, losses: 1, fills: 2, fees: 0, by_account: {}},
    '2026-10-05': {pnl: 0, trades: 0, wins: 0, losses: 0, fills: 4, fees: 0, by_account: {}}},
  totals: {pnl: 1227.5, trades: 4, wins: 2, losses: 2, green_days: 1, red_days: 1, best: {day: '2026-10-01', pnl: 1234.5},
    worst: {day: '2026-10-02', pnl: -7}, by_account: {'Alpaca paper': 1240, 'OKX demo': -12.5}},
  quality: {trades: 4, win_rate: 0.5, profit_factor: 3, avg_win: 9, avg_loss: -3, expectancy: 3, mae: -0.05, mfe: 0.08, excursions: 3},
  journal: {positions_total: 2, trades_total: 2, sources: [{name: 'cost ledger', status: 'ok'}],
    positions: [
      {account_label: 'Alpaca paper', venue: 'alpaca', symbol: 'SPY', direction: 'long', qty: 10, entry_price: 500, exit_price: 623.6, sleeve: 'etf-sma-trend',
        opened_at: '2026-09-29T14:00:00Z', closed_at: '2026-10-01T15:00:00Z', hold_hours: 49, gross: 1236, fees: 0, pnl: 1236, reason: 'stop',
        reason_label: 'Stop hit', cost: 1.1, cost_bp: 12, model_bp: 10, basis: 'measured'},
      {account_label: 'Kalshi demo', venue: 'kalshi', symbol: 'KXBTCD-X', direction: 'short', qty: 5, entry_price: 0.4, exit_price: 0.7, tag: 'crypto_fair',
        closed_at: '2026-10-02T18:00:00Z', hold_hours: 0.5, gross: -1.4, fees: 0.1, pnl: -1.5, reason: 'settled', reason_label: 'Settled at expiry',
        cost: 0.1, cost_bp: null, model_bp: null, basis: 'fee_only'}],
    trades: [{account_label: 'OKX demo', symbol: 'BTC-USDT-SWAP', side: 'sell', qty: 0.01, price: 65000, at: '2026-10-01T10:00:00Z', fee: 0.3, role: null},
      {account_label: 'Alpaca paper', symbol: 'SPY', side: 'buy', qty: 10, price: 500, at: '2026-09-29T14:00:00Z', fee: 0, notional: 5000, shortfall: 2.5, impact: 1, role: 'entry', sleeve: 'etf-sma-trend'}],
    costs: {total: {label: 'All positions', positions: 2, notional: 5200, fees: 0.1, slippage: 1, cost: 1.2, cost_bp: 2.3, model_bp: 10, compared_bp: 12, compared: 1, gap_bp: 2, unmeasured: 1, verdict: 'above'},
      groups: [{label: 'Alpaca paper stocks and ETFs', positions: 1, notional: 5000, fees: 0, slippage: 1, cost: 1.1, cost_bp: 12, model_bp: 10, compared_bp: 12, compared: 1, gap_bp: 2, unmeasured: 0, verdict: 'too_few'},
        {label: 'Kalshi event contracts', positions: 1, notional: 200, fees: 0.1, slippage: 0, cost: 0.1, cost_bp: null, model_bp: null, compared_bp: null, compared: 0, gap_bp: null, unmeasured: 1, verdict: null}],
      sleeves: [], not_measured: ['Perps funding payments are in no log the desk keeps, so perps costs are trading fees only.'], basis: 'Per side, in bp of the notional.'}},
  sources: [{name: 'Alpaca paper', status: 'ok'}, {name: 'Kalshi demo', status: 'failed', reason: 'locked'}]};
const JOURNAL_DAY = {day: '2026-10-01', totals: {pnl: 1234.5, trades: 2, wins: 1, losses: 1, fills: 3, fees: 1.2, by_account: {}},
  unmatched: [{symbol: 'QQQ'}], decisions: [{kind: 'kill', text: 'Sleeve <x> killed'}]};

const JOURNAL_AT = Date.parse('2026-10-23T09:00:00Z');
const journalPages = {
  full: () => J.journalPage({months: {'2026-10': JOURNAL_MONTH}, days: {'2026-10-01': JOURNAL_DAY}}, '2026-10-01', JOURNAL_AT),
  empty: () => J.journalPage({months: {}, days: {}}, null, JOURNAL_AT),
};
export const ALL_PAGES = ['desk', 'markets', 'trades', 'research', 'system', 'journal'];
// Every page in each state, with every <details> opened: [{page, state, html}]. The words a reader can reach anywhere.
export function renderPages() {
  const out = [];
  for (const page of ALL_PAGES) for (const [state, desk, data, full] of [['full', fullDesk(), fullData(), true], ['empty', emptyDesk(), emptyData(), false]]) {
    const html = page === 'desk' ? DV.deskPage(desk, data, {}) : page === 'journal' ? journalPages[state]() : pages[page](desk, full);
    out.push({page, state, html: html.replaceAll('<details', '<details open')});
  }
  return out;
}
