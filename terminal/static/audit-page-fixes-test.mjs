// The 2026-11-19 sanity audit (#3063): pages that stated conflicting facts. Values are slices of the live payloads of that day.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import {regimeCell} from './v2-markets.js';
import {analystQuote} from './ai-lens.js';
import {holdingsHtml} from './subject.js';
import {sleevesPanel} from './v2-research.js';
import * as S from './settings.js';
import {econCalendar} from './economy.js';

const NOW = Date.parse('2026-11-19T18:05:00Z');
const WAIT = 'waiting for the bybit baseline: the next crypto session registers it when the desk is flat on bybit, then sizes the crypto sleeves on that equity; no crypto plan until then';

test('item 1: a crypto plan waiting for its baseline is one state, never "Alpaca preview read failed"', () => {
  const d = {plan: {error: null, value: {session_at: '2026-11-20T14:30:00Z', orders: [{symbol: 'EFA', side: 'buy', qty: '2'}],
    crypto: {status: 'waiting_baseline', error: WAIT, orders: [], sleeves: {}, session_at: '2026-11-20T00:10:00Z'}}}};
  const texts = M.executionAnswer(d, NOW).map(c => c.text);
  assert.ok(!texts.some(t => /Alpaca preview read failed/.test(t)), texts.join(' | '));
  assert.ok(texts.some(t => /Crypto is waiting for its Bybit baseline; the next crypto session registers it when the desk is flat/.test(t)));
  const html = V.executionPage(d, [], {});
  assert.doesNotMatch(html, /current crypto intent and blockers are unknown/);
  assert.match(html, /Crypto is waiting for its Bybit baseline/);
  // A real crypto read failure still says so.
  d.plan.value.crypto = {error: 'timeout', orders: []};
  assert.equal(M.executionAnswer(d, NOW).at(-1).text, 'Alpaca preview read failed');
});

test('item 2: an unreviewed error kind is named on the Desk and System, and the headline counts it', () => {
  const act = [{id: 'a1', at: '2026-11-19T15:00:00Z', kind: 'error', message: 'Preview failed: BaselineError: baseline missing: review then run: python -m lab.venues check bybit --register-baseline'},
    {id: 'a2', at: '2026-11-19T16:00:00Z', kind: 'error', message: 'Preview failed: BaselineError: baseline missing: review then run: python -m lab.venues check bybit --register-baseline'}];
  const errors = M.recentErrors([act], NOW);
  const f = V.systemFacts({at: '2026-11-19T18:00:00Z', sources: []}, [], errors, {bot: {heartbeat: '2026-11-19T18:04:30Z'}}, NOW);
  assert.equal(f.unreviewed, 1);
  const h = V.systemVerdict(f).headline;
  assert.match(h, /2 errors logged in 24 h, 1 kind unreviewed\. Nothing needs you/);
  assert.match(V.systemVerdict({...f, late: [{}]}).headline, /running late, 1 error kind unreviewed\./);
  const seen = {...f, unreviewed: 0};
  assert.doesNotMatch(V.systemVerdict(seen).headline, /unreviewed/);
  const desk = {accounts: {alpaca_positions: []}};
  const b = D.blotter(desk), br = D.briefing({desk, b, tl: [], next: [], system: {sources: [{job: 'x', status: 'fresh'}]}, activity: act, ordersComplete: true}, NOW);
  const item = br.attention.find(e => /Unreviewed error \(×2\)/.test(e.text));
  assert.ok(item, JSON.stringify(br.attention.map(e => e.text)));
  assert.equal(DV.attentionItems(br.attention, b.rows).watching.length, 1);
  assert.match(DV.deskSentence({equity: 97141, accountDay: -280, exceptionsComplete: true}, [], [item]), /Nothing needs you\. 1 to watch\./);
});

test('item 3: the AI call on the Desk is dated and marked as frozen text', () => {
  const q = analystQuote({session_summary: {analyst: {headline: 'DBC addition scheduled', model: 'vertex:google/gemini-3.5-flash', freshness: 'fresh', accepted_at: '2026-11-19T14:30:00Z'}}}, Date.parse('2026-11-19T18:30:00Z'));
  assert.match(q.by, /written \d\d:\d\d IL, 4h ago/);
  assert.match(q.by, /frozen text, may be out of date/);
});

test('item 4: a vetoed AI idea that was bought carries its reduced-size marker', () => {
  const idea = {id: 'ai-abt-long', symbol: 'ABT', venue: 'alpaca', side: 'long', status: 'open', vetoed: true, stop_pct: 3, target_pct: 5, horizon_days: 5, entry_price: 105.04, shares: 3, booked_at: '2026-11-19T15:00:41Z'};
  const pos = {symbol: 'ABT', asset_class: 'us_equity', side: 'long', qty: 3, avg_entry_price: 105.04, current_price: 104.5, market_value: 313.5, cost_basis: 315.12, unrealized_pl: -1.6, owners: ['ai-ideas']};
  const mk = vetoed => D.blotter({accounts: {alpaca_positions: [pos], positions_index: [pos], alpaca_strategy: {status: 'current', equity: 97000, cash: 60000}, ai_ideas: {ideas: {abt: {...idea, vetoed}}}}, alphas: [{id: 'ai-ideas', name: 'AI ideas', state: 'INCUBATE'}]}).rows.find(r => r.symbol === 'ABT');
  assert.match(DV.ownerLinks(mk(true)), /vetoed · 25% size/);
  assert.match(DV.ownerLinks(mk(true)), /on purpose, to measure the veto/);
  assert.doesNotMatch(DV.ownerLinks(mk(false)), /vetoed/);
});

test('item 5: a score past the risk-off line is "past" it, never "10 pts from" it', () => {
  const td = {risk_on: {threshold: 25, pts: 60}, risk_off: {threshold: -25, pts: 10}};
  assert.equal(regimeCell({regime: {score: -35, label: 'risk-off', threshold_distance: td}}).basis, '10 pts past the risk-off line (−25)');
  assert.equal(regimeCell({regime: {score: 0, label: 'neutral', threshold_distance: {risk_on: {threshold: 25, pts: 25}, risk_off: {threshold: -25, pts: 25}}}}).basis, '25 pts from risk-off');
});

test('item 6: an empty AI ratings sleeve says no ratings were received', () => {
  const alpha = {id: 'ai-ratings', name: 'AI ratings', state: 'AI', allocation: 0.1, forward: {n: 0, noun: 'sessions'}, risk: {kill: -0.15}, ai: {kind: 'ratings', holdings: []}};
  const desk = {at: '2026-11-19T18:00:00Z', alphas: [alpha], accounts: {}};
  assert.match(sleevesPanel(desk, {ratings: {count: 0, ratings: [], as_of: null}}), /no ratings received/);
  assert.doesNotMatch(sleevesPanel(desk, {ratings: {count: 3, ratings: [{}]}}), /no ratings received/);
  assert.match(holdingsHtml([], 'No ratings received yet, so the sleeve holds nothing.'), /No ratings received yet/);
  assert.match(holdingsHtml([]), /No open position\./);
});

test('item 7: the drawdown tile names the strategy and says it is not the account', () => {
  const k = {equity: 97141, accountDay: -280, risk: {id: 'credit-spread-equity-filter', risk: {kill: -0.25}, reading: {drawdown: -0.061, used: 0.25, estimated: true}}};
  const html = DV.deskStats(k);
  assert.match(html, /Credit filter drawdown/);
  assert.match(html, /of its −25% loss limit · not the account/);
  assert.doesNotMatch(html, /Drawdown vs loss limit/);
});

test('item 8: a Kalshi demo row carries a demo chip and Invested says it is Alpaca only', () => {
  const kal = {symbol: 'KXFED-DEC', name: 'Fed hike 25bp', venue: 'kalshi', side: 'no', qty: 299, avg_entry_price: 0.1, current_price: 0.08, market_value: 25, unrealized_pl: -26, owners: ['ai-forecast']};
  const desk = {accounts: {alpaca_positions: [], alpaca_strategy: {status: 'current', equity: 97000, cash: 60000}, kalshi_demo: {status: 'current', balance: 1000, positions: [kal]}}};
  const b = D.blotter(desk);
  const html = DV.positionsPanel({...b, rows: b.rows.length ? b.rows : [{...kal, key: 'kalshi|KXFED', id: 'p1', name: 'KAL', venue: 'kalshi', owners: [], strategy: 'AI forecasts', side: 'no', value: 25, pnl: -26, stops: [], exception: false, full: 'x'}]}, {desk});
  assert.match(html, /<i class="nev"[^>]*>Kalshi demo<\/i>/);
  assert.match(DV.deskStats({equity: 97000, portfolioExposure: {gross: 33330}}), /Alpaca paper positions only/);
});

test('item 9: the equity chart markup changes when its curve arrives, so the page re-mounts it', () => {
  // An account with no caption line (Kalshi's 1D) painted the same HTML before and after the read; render() then skipped mountCharts and the tab stayed on "Loading…".
  const ui = {account: 'kalshi', range: '1D', equity: null};
  const before = V.equityPanel({accounts: {}}, null, ui);
  const after = V.equityPanel({accounts: {}}, null, {...ui, equity: {venue: 'kalshi', points: [['2026-11-19T14:30:00Z', 850], ['2026-11-19T14:35:00Z', 851]], base_value: 852.2}});
  assert.notEqual(before, after);
  assert.match(before, /data-state="loading"/);
  assert.match(after, /data-state="read"/);
  assert.match(V.equityPanel({accounts: {}}, null, {...ui, equity: {error: true}}), /data-state="error"/);
});

// Render follow-ups #3064 handed to #3063 (2026-11-19 19:01 UTC comment).
test('follow-up: Settings names the Bybit demo spot and AI sleeves it orders on, and a crypto pause says where it still trades', () => {
  const env = {LAB_LIVE_EXECUTE: true, KALSHI_DEMO_TRADING: true, PERPS_VENUE: 'okx', OKX_PERPS_TRADE: true, BYBIT_SPOT_TRADE: true, CRYPTO_VENUE: 'bybit',
    AI_IDEAS_TRADE: true, AI_RATINGS_TRADE: false};
  const d = {settings: {env: Object.fromEntries(Object.entries(env).map(([k, value]) => [k, {value}]))},
    plan: {value: {limits: {sleeve_pauses: {'crypto-trend': {reason: 'venue', decided: '2026-11-10'}}}}}};
  assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo, OKX demo perps, Bybit demo spot, AI ideas sleeve; off: AI ratings sleeve');
  assert.equal(S.settingsRows(d).find(r => r.id === 'pause.crypto-trend').value, 'paused on Alpaca; trades on Bybit demo');
  d.settings.env.LAB_LIVE_EXECUTE.value = false;  // the main switch off stops every venue but Kalshi demo
  assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Kalshi demo; off: Alpaca paper, OKX demo perps, Bybit demo spot, AI ideas sleeve, AI ratings sleeve');
});

test('follow-up: a fresh System feed row carries no "Last quote is late" reason', () => {
  const at = '2026-11-19T18:04:30Z';
  const f = V.systemFacts({at, sources: [], marketdata: {health: [{venue: 'okx', last_quote_at: at, errors_1h: 1}, {venue: 'bybit', last_quote_at: '2026-11-19T17:55:00Z', errors_1h: 0}]}},
    [], {n: 0, lines: []}, {}, NOW);
  const [fresh, late] = f.feedRows;
  assert.equal(fresh.status, 'fresh'); assert.equal(fresh.reason, '');
  assert.equal(late.status, 'feed'); assert.equal(late.reason, 'Last quote is late');
});

test('follow-up: release consensus is the served central, never the lowest rung of a cumulative ladder', () => {
  const html = econCalendar({today: {catalysts: [{event: 'Core PCE', time: '2026-11-19T20:00:00Z', time_basis: 'official schedule', source: 'BEA',
    central: 'Above 0.2%', central_p: 0.905, odds: [{outcome: 'Above 0.1%', p: 0.995}, {outcome: 'Above 0.2%', p: 0.905}, {outcome: 'Above 0.3%', p: 0.2}]}]}}, {}, NOW);
  assert.match(html, /<b>Above 0\.2%: 91% chance<\/b>/);
  assert.doesNotMatch(html, /Above 0\.1%: 100% chance/);
});
