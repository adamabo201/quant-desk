// One home per fact on Desk, Trades, System and the asset drawer (consolidation of 2026-11-09). Each test fails if a
// removed duplicate comes back: the drawer reading its own P&L, a second "read failed" rule, a second sleeve-name map,
// a plan list on the Desk, a second blotter on Trades, a second health table on System, invented method notes.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import * as S from './settings.js';
import {chartFactsMarkup, drawerStats, positionIdeas, ideaLevels, chartPlanContext, accountEvidenceUnavailable} from './charts.js';
import {NOW, fullDesk, fullData, fullFills, fullSystem, fullErrors} from './desk-budget-fixture.mjs';

const now = Date.parse(NOW);
M.setNow(() => now);
const src = f => readFileSync(new URL(f, import.meta.url), 'utf8');

// ---------------------------------------------------------------- the drawer shows the row's figures
const shell = src('./v2.js');
function openSpy(desk, pulse) {
  const caller = shell.slice(shell.indexOf('function openPosition(key) {'), shell.indexOf('\nfunction openMarketRow('));
  let opened;
  const env = {data: {desk, pulse}, chartPositionKey: null, renderPositionContext() {}, positionIdeas, ideaLevels, chartPlanContext, accountEvidenceUnavailable, failures: {},
    chartSymbol: s => s, openChart: (target, context) => { opened = {target, context}; }, M};
  runInNewContext(caller + '\nopenPosition("alpaca|SPY");', env);
  return opened;
}
test('audit #5: the drawer and the Desk row show the same open and day P&L, mark and value from one position object', () => {
  const desk = {at: NOW, accounts: {alpaca_strategy: {status: 'current', equity: 100000, asOf: NOW},
    // The broker row and the compact index are older than the pulse: 90 and 100 against the pulse's 130.
    alpaca_positions: [{symbol: 'SPY', qty: 2, avg_entry_price: 480, current_price: 501, market_value: 1002, unrealized_pl: 90, unrealized_intraday_pl: 5, asset_class: 'us_equity', owners: ['etf-sma-trend']}],
    positions_index: [{symbol: 'SPY', qty: 2, side: 'long', current_price: 502, market_value: 1004, unrealized_pl: 100, unrealized_intraday_pl: 8, asset_class: 'us_equity', owners: ['etf-sma-trend']}]},
    alphas: [{id: 'etf-sma-trend', name: 'ETF trend'}]};
  const pulse = {at: NOW, positions: [{venue: 'alpaca', symbol: 'SPY', open_pl: 130, day_pl: 20}]};
  const row = M.allPositions(desk, pulse).find(p => p.symbol === 'SPY');
  assert.equal(row.pnl, 130); assert.equal(row.day, 20);
  const opened = openSpy(desk, pulse), p = opened.context.position;
  assert.equal(p.unrealized_pl, row.pnl); assert.equal(p.unrealized_intraday_pl, row.day);
  assert.equal(p.current_price, row.mark); assert.equal(p.market_value, row.value);
  const desked = DV.positionsPanel(D.blotter(desk, pulse), {desk});
  assert.match(desked, /\+\$130/);
  const html = drawerStats(opened.target, opened.context);
  assert.match(html, /\+\$130\.00/); assert.match(html, /\+\$20\.00/);
  assert.doesNotMatch(html, /\+\$100\.00|\+\$90\.00|\+\$8\.00|\+\$5\.00/, 'no older figure from the index or the broker row');
  assert.match(M.drawerPosition(row, {unrealized_plpc: 9}).unrealized_plpc.toFixed(3), /^0\.135$/, 'the percent follows the P&L it is shown beside');
  assert.equal(M.drawerPosition(row, null), null);
});

// ---------------------------------------------------------------- one "the Alpaca read failed" rule
test('audit: the failed-read rule is one helper that workspace, the drawer caller and the chart evidence all use', () => {
  for (const f of ['./v2.js', './workspace.js', './charts.js']) assert.doesNotMatch(src(f), /read_failed|'failed', 'error'/, `${f} has its own copy of the rule`);
  assert.match(src('./v2.js'), /M\.accountReadFailed\(/); assert.match(src('./workspace.js'), /M\.accountReadFailed\(/);
  assert.match(src('./charts.js'), /accountReadFailed\(account, pulseTotal\)/);
  const good = {asOf: '2026-11-02T12:00:00Z'};
  assert.equal(M.accountReadFailed(good), false);
  assert.equal(M.accountReadFailed({...good, error: 'x'}), true);
  for (const status of ['failed', 'error', 'read_failed']) assert.equal(M.accountReadFailed({...good, status}), true, status);
  assert.equal(M.accountReadFailed(good, {error: 'x', failed_at: '2026-11-02T12:05:00Z'}), true, 'a pulse failure after the snapshot');
  assert.equal(M.accountReadFailed(good, {error: 'x', failed_at: '2026-11-02T11:00:00Z'}), false, 'a newer good snapshot supersedes it');
  // The chart evidence adds only the fail-closed case: no snapshot time.
  assert.equal(accountEvidenceUnavailable({}, null), true);
  assert.equal(accountEvidenceUnavailable(good, null), false);
});

// ---------------------------------------------------------------- no account values in the chrome
test('UI_SPEC rule 1: headerAccounts is gone; accounts are one list on the Desk', () => {
  assert.equal(V.headerAccounts, undefined);
  assert.doesNotMatch(src('./v2-views.js'), /headerAccounts/);
  assert.match(DV.accountsList(fullDesk(), null), /dk-accounts/);
});

// ---------------------------------------------------------------- sleeve names come from the shared map
test('audit #7: the Desk takes its short sleeve names from M.SHORT, not a copy', () => {
  assert.doesNotMatch(src('./desk-view.js'), /'crypto-trend-basket':\s*'Basket'|const shortLabel = \{/);
  const desk = {alphas: [{id: 'crypto-trend-basket', name: 'Crypto basket trend', leanings: [{symbol: 'ETH', held_qty: 1, planned_qty: 2}]},
    {id: 'etf-sma-trend', name: 'ETF SMA trend', leanings: [{symbol: 'ETH', held_qty: 1, planned_qty: 1}]}]};
  const html = DV.positionSleevePlans({symbol: 'ETH'}, desk);
  assert.ok(html.includes(`${M.SHORT['crypto-trend-basket']}:`)); assert.ok(html.includes(`${M.SHORT['etf-sma-trend']}:`));
  assert.doesNotMatch(html, />Basket:|>Trend:/);
});

// ---------------------------------------------------------------- the plan's home is Trades
test('audit: the Desk shows the plan as one chip to Trades; it lists no planned orders', () => {
  const desk = fullDesk(), page = DV.deskPage(desk, fullData());
  const side = page.match(/id="desk-side"[\s\S]*?<\/section>/)[0];
  assert.match(side, /<p class="dk-next"><a href="#trades"[^>]*>Next [^<]* IL · \d+ orders? →<\/a><\/p>/);
  assert.doesNotMatch(side, /<h2>Next<\/h2>|dk-when/);
  assert.equal(DV.nextItems, undefined);
  // The orders themselves are on Trades, in the blotter, with their strategy.
  const trades = V.executionPage(desk, fullFills(), {open: null});
  assert.match(trades, /data-state="working"/);
});

// ---------------------------------------------------------------- Trades: one blotter
test('audit: Trades has one blotter of orders, fills and refusals with a status filter, and no activity or closed-trades panel', () => {
  const desk = fullDesk(), fills = fullFills();
  const all = V.blotterRows(desk, fills);
  assert.ok(all.some(r => r.state === 'working') && all.some(r => r.state === 'filled'));
  assert.deepEqual(V.blotterRows(desk, fills).map(r => r.state).join().replace(/(\w+)(,\1)+/g, '$1'), 'working,filled', 'what is still to happen first, then what happened');
  for (const [filter, state] of [['working', 'working'], ['filled', 'filled']]) {
    const html = V.executionPage(desk, fills, {open: null, filter});
    const states = [...html.matchAll(/<tr class="row" data-state="(\w+)"/g)].map(m => m[1]);
    assert.ok(states.length && states.every(s => s === state), `${filter}: ${states}`);
    assert.match(html, new RegExp(`data-tfilter="${filter}" aria-pressed="true"`));
  }
  // A refused or cancelled broker order is a rejected row, with the broker's word.
  const refused = {...desk, accounts: {...desk.accounts, alpaca_orders: [{symbol: 'PEPE', side: 'buy', qty: 5, status: 'rejected', submitted_at: NOW}]}};
  const rejected = V.blotterFilter(V.blotterRows(refused, fills), 'rejected');
  assert.equal(rejected.length, 1); assert.match(V.executionPage(refused, fills, {open: null, filter: 'rejected'}), /<b class="st st-warn">rejected<\/b>/);
  assert.equal(DV.tradesHomes, undefined); assert.equal(DV.timelinePanel, undefined); assert.equal(DV.closedPanel, undefined);
  assert.equal(((V.executionPage(desk, fills, {open: null})).match(/<table/g) || []).length >= 1, true);
  assert.equal((V.executionPage(desk, fills, {open: null}).match(/<h2>/g) || []).length, 1);
});

// ---------------------------------------------------------------- System: one health table
test('audit: System shows jobs, sources and feeds in one health table; the exceptions that need the owner are not repeated there', () => {
  const desk = fullDesk(), html = V.systemPage(fullSystem(), now, M.recentErrors([fullErrors()], now), {desk, homes: DV.systemHomes(desk, fullData())});
  assert.equal((html.match(/id="health"/g) || []).length, 1);
  assert.match(html.match(/id="mainnet"[\s\S]*?<\/table>/)[0], /OKX prices/, 'feeds are rows of the data-sources table');
  assert.doesNotMatch(html, /<h2>(Freshness|Market data)<\/h2>|desk-attention|data-risk-key|Attention/);
  const rows = M.freshnessRows(fullSystem(), now);
  assert.ok(rows.length > 0);
});

// ---------------------------------------------------------------- no invented method notes
test('audit #9: no hard-coded method notes or proofs claim what the code does not do', () => {
  const costs = V.executionPage(fullDesk(), fullFills(), {open: null, segment: 'costs'});
  for (const claim of [/STALE_ORDER|STALE_QUOTE|PRICE_MISMATCH_BP|SELL_BAND_BP/, /tick-to-fill|p50\/p90\/p99/i, /signed registry/i, /AUDIT PROOF/])
    for (const html of [costs, S.settingsPage(fullDesk(), {}), chartFactsMarkup({kind: 'alpaca', symbol: 'SPY'}, {position: {symbol: 'SPY', qty: 1, avg_entry_price: 1, current_price: 1}})])
      assert.doesNotMatch(html, claim);
  assert.equal(S.settingsAuditProofsHtml, undefined);
  assert.doesNotMatch(src('./v2.js'), /settingsAuditProofsHtml/);
});

// ---------------------------------------------------------------- news: Markets is the home, the Desk links to it
test('held-name news: marked on Markets; on the Desk a served importance-2 alert is a Watching item, else one chip, never the list', () => {
  const stories = [{headline: 'Fed holds rates', url: 'https://x.test/a', source: 'Wire', published_at: NOW, importance: 3, exposure_usd: 0},
    {headline: 'NVDA chief faces probe', url: 'https://x.test/b', source: 'Wire', published_at: NOW, importance: 3, held: true, exposure_usd: 5000},
    {headline: 'Oil slips', url: 'https://x.test/c', source: 'Wire', published_at: NOW, importance: 3}];
  const withNews = extra => ({...fullDesk(), intel: {news: stories, ...extra}});
  const markets = V.marketNews({}, withNews({}));
  assert.ok(markets.indexOf('Fed holds rates') < markets.indexOf('NVDA chief faces probe'), 'the order is the service\'s score, not a second client sort');
  assert.match(markets, /<b class="st st-warn" title="A name we hold">Held<\/b> <a[^>]*>NVDA chief/);
  assert.equal((markets.match(/>Held</g) || []).length, 1);
  // A served alert (held name, importance 2 or more) is a Watching item that links to the Markets news; no chip beside it.
  const alert = {at: NOW, symbol: 'NVDA', kind: 'legal', text: 'NVDA chief faces probe', source: 'Wire'};
  const withAlert = DV.deskPage(withNews({alerts: [alert]}), fullData());
  const side = withAlert.match(/id="desk-side"[\s\S]*?<\/section>/)[0];
  assert.match(side, /<a href="#markets\/market-news"[^>]*>NVDA: NVDA chief faces probe<\/a>/);
  assert.doesNotMatch(side, /on holdings →/);
  const base = Number(DV.deskPage(fullDesk(), fullData()).match(/(\d+) to watch/)[1]);
  assert.match(withAlert, new RegExp(`Nothing needs you\\. ${base + 1} to watch`), 'the alert is one more thing to watch, never something that needs you');
  assert.doesNotMatch(side, /<h2 class="dk-attn">/, 'news is information, so there is no Needs-you heading');
  assert.doesNotMatch(withAlert, /Fed holds rates|Oil slips/, 'the full story list is not on the Desk');
  // No alert: one compact chip with the count of held stories, linking to the same news.
  const chip = DV.deskPage(withNews({}), fullData());
  assert.match(chip, /<a href="#markets\/market-news"[^>]*>1 story on holdings →<\/a>/);
  assert.doesNotMatch(chip, /NVDA chief faces probe|Fed holds rates/);
  assert.equal((DV.deskPage(fullDesk(), fullData()).match(/on holdings →/g) || []).length, 0);
  assert.ok(M.heldStoryCount({}, withNews({})) === 1);
});

test('audit #7: a served alphas[].short wins over the local table; unlisted ids keep it', () => {
  try {
    M.setServedShort({alphas: [{id: 'crypto-trend-basket', short: 'Served basket'}]});
    assert.equal(M.shortName('crypto-trend-basket'), 'Served basket');
    assert.equal(M.shortName('etf-sma-trend'), M.SHORT['etf-sma-trend']);
    const desk = {alphas: [{id: 'crypto-trend-basket', short: 'Served basket', leanings: [{symbol: 'ETH', held_qty: 1, planned_qty: 2}]}]};
    assert.ok(DV.positionSleevePlans({symbol: 'ETH'}, desk).includes('Served basket:'));
  } finally { M.setServedShort(null); }
  assert.equal(M.shortName('crypto-trend-basket'), M.SHORT['crypto-trend-basket']);
});
