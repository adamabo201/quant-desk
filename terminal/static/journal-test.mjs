// The Journal page (journal.js): the realized P&L calendar from GET /api/journal and the tapped day.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as J from './journal.js';
import * as M from './v2-model.js';

const NOW = Date.parse('2026-10-23T09:00:00Z');
const MONTH = {at: '2026-10-23T08:30:00Z', month: '2026-10', tz: 'Asia/Jerusalem', note: 'Realized P&L of closed trades.',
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
      sleeves: [], not_measured: ['Perps funding for 1 position: funding not read (PERPS_FUNDING_READ is off). Their net is price less trading fees only.'], basis: 'Per side, in bp of the notional.'}},
  sources: [{name: 'Alpaca paper', status: 'ok'}, {name: 'Kalshi demo', status: 'failed', reason: 'locked'}]};
const DAY = {day: '2026-10-01', totals: {pnl: 1234.5, trades: 2, wins: 1, losses: 1, fills: 3, fees: 1.2, by_account: {}},
  unmatched: [{symbol: 'QQQ'}], decisions: [{kind: 'kill', text: 'Sleeve <x> killed'}]};

test('routes: this month, a month, a day inside its month; anything else is this month', () => {
  assert.deepEqual(J.journalRoute(null, NOW), {month: '2026-10', day: null});
  assert.deepEqual(J.journalRoute('2026-09', NOW), {month: '2026-09', day: null});
  assert.deepEqual(J.journalRoute('2026-09-14', NOW), {month: '2026-09', day: '2026-09-14'});
  assert.deepEqual(J.journalRoute('2026-13-01', NOW), {month: '2026-10', day: null});
  assert.deepEqual(J.journalRoute('x', NOW), {month: '2026-10', day: null});
  assert.equal(J.monthUrl('2026-10'), '/api/journal?month=2026-10&tz=Asia%2FJerusalem');
  assert.equal(J.dayUrl('2026-10-01'), '/api/journal?day=2026-10-01&tz=Asia%2FJerusalem');
  assert.equal(J.shiftMonth('2026-01', -1), '2025-12');
  assert.equal(J.shiftMonth('2026-12', 1), '2027-01');
});

test('the grid starts on Monday and fills whole weeks', () => {
  const g = J.monthGrid('2026-10');  // 1 Oct 2026 is a Thursday
  assert.equal(g.length % 7, 0);
  assert.deepEqual(g.slice(0, 4), [null, null, null, '2026-10-01']);
  assert.equal(g.filter(Boolean).length, 31);
  assert.equal(J.monthGrid('2026-02').filter(Boolean).length, 28);
});

test('cell P&L is compact and signed with a real minus', () => {
  assert.equal(J.compactUsd(1234.5), '+$1.2k');
  assert.equal(J.compactUsd(-7), '−$7.00');
  assert.equal(J.compactUsd(25432), '+$25k');
  assert.equal(J.compactUsd(0), '$0.00');
  assert.equal(J.compactUsd(null), '');
});

test('the month: totals, green and red cells linking to their day, failed sources named, future days inert', () => {
  const html = J.journalPage({months: {'2026-10': MONTH}, days: {}}, null, NOW);
  assert.match(html, /<h2>October 2026<\/h2>/);
  assert.match(html, /<a class="jr-cell jr-up" href="#pnl\/2026-10-01" aria-label="Thursday 1 October: \+\$1,235 realized, 3 closed positions, 6 fills">/);
  assert.match(html, /jr-cell jr-down" href="#pnl\/2026-10-02"/);
  assert.match(html, /jr-cell jr-fills" href="#pnl\/2026-10-05"[^>]*>.*?4 fills/);
  assert.match(html, /<span class="jr-cell jr-future" aria-label="Saturday 24 October">/);
  assert.match(html, /jr-today/);
  assert.match(html, /Realized P&amp;L<\/span><b class="up">\+\$1,228<\/b>/);
  assert.match(html, /Win rate<\/span><b class="">50%<\/b>/);
  assert.match(html, /href="#pnl\/2026-10-01">\+\$1,235<\/a>/);
  assert.match(html, /OKX demo <b class="down">−\$12.50<\/b>/);
  assert.match(html, /Kalshi demo: locked/);
  assert.match(html, /aria-label="Previous month" href|href="#pnl\/2026-09" aria-label="Previous month"/);
  assert.doesNotMatch(html, /href="#pnl\/2026-11"/);  // no next month past today
  assert.match(html, /Tap a day/);
  assert.match(html, /<section class="answer"/);
  assert.doesNotMatch(html, /style=/);
});

test('loading and failed reads say so, with a retry', () => {
  assert.match(J.journalPage({months: {}, days: {}}, null, NOW), /Loading…/);
  const failed = J.journalPage({months: {'2026-10': {error: 'HTTP 503'}}, days: {}}, null, NOW);
  assert.match(failed, /Journal read failed: HTTP 503\. <button type="button" class="btn btn-secondary btn-sm" data-retry-journal>/);
  assert.match(J.journalPage({months: {'2026-10': MONTH}, days: {}}, '2026-10-01', NOW), /id="2026-10-01">.*Loading…/s);
});

test('a day narrows the list to it and opens its panel: totals, unmatched closes, decisions', () => {
  J.journalView.view = 'positions';
  const html = J.journalPage({months: {'2026-10': MONTH}, days: {'2026-10-01': DAY}}, '2026-10-01', NOW);
  assert.match(html, /aria-current="date"/);
  assert.match(html, /<h2>Thursday 1 October<\/h2>/);
  assert.match(html, /Showing Thursday 1 October\. <a href="#pnl\/2026-10">Show the whole month<\/a>/);
  assert.match(html, /<b>Long 10 SPY<\/b>/);
  assert.doesNotMatch(html, /KXBTCD-X/);  // closed on the 2nd
  assert.match(html, />Fills<\/span><b class="">3</);  // one execution is a fill, never a trade (Glossary)
  assert.doesNotMatch(html, /Closed trades/);
  assert.match(html, /1 close of positions opened before the records began/);
  assert.match(html, /Strategy &lt;x&gt; stopped/);
  const empty = J.journalPage({months: {'2026-10': MONTH}, days: {'2026-10-05': {...DAY, totals: {trades: 0, fills: 0}, unmatched: [], decisions: []}}}, '2026-10-05', NOW);
  assert.match(empty, /No closed position matches|No position closed in this period/);
});

test('the Journal is the Journal segment of Trades (key 3), and its old route redirects there', () => {
  assert.equal(M.PAGES[2].id, 'trades');
  assert.deepEqual(M.PAGES[2].segments.map(s => [s.id, s.title, s.view]), [['today', 'Today', 'execution'], ['journal', 'Journal', 'pnl'], ['costs', 'Costs', 'execution']]);
  assert.equal(M.keyAction({key: '3'}, 'desk').page, 'trades');
  assert.deepEqual(M.parseHash('#trades/journal'), {page: 'pnl', id: null});
  assert.equal(M.legacyRedirect('#pnl'), '#trades/journal');
});

test('position quality: one strip with profit factor, average win and loss, expectancy, and median MAE/MFE', () => {
  const html = J.journalPage({months: {'2026-10': MONTH}, days: {'2026-10-01': DAY}}, '2026-10-01', NOW);
  assert.match(html, /<dl class="jr-quality" aria-label="Position quality">/);
  assert.match(html, /<dt>Profit factor<\/dt><dd class="up">3\.00<\/dd>/);
  assert.match(html, /<span class="up">\+\$9\.00<\/span> \/ <span class="down">−\$3\.00<\/span>/);
  assert.match(html, /<dd class="up">\+\$3\.00<small> \/ position<\/small>/);
  assert.match(html, /<span class="down">−5\.0%<\/span> \/ <span class="up">\+8\.0%<\/span><small> median, 3 of 4 positions<\/small>/);
  assert.equal(J.qualityHtml({trades: 0}), '');
  const noBars = J.qualityHtml({trades: 2, profit_factor: null, avg_win: 5, avg_loss: null, expectancy: 5, excursions: 0});
  assert.match(noBars, /no losses/);
  assert.doesNotMatch(noBars, /MAE/);
});

test('the daily pack: the brief, the realized bridge, each recorded account against it, the reconciliation', () => {
  const pack = {brief: {at: '2026-10-01T11:30:00Z', headline: 'Risk-off <tape>', sentiment: 'Bearish', summary: 'Hold the book.'},
    bridge: {gross: 1235.6, fees: 1.1, realized: 1234.5, equity: [{account: 'OKX demo', start: 1000, end: 990, change: -10, realized: -12.5, other: 2.5, partial: true}]},
    reconciliation: {clean: false, status: 'unbalanced', unbalanced: ['BTC', 'ETH'], cash_residual: 3, cash_balanced: false}};
  const html = J.journalPage({months: {'2026-10': MONTH}, days: {'2026-10-01': {...DAY, pack}}}, '2026-10-01', NOW);
  assert.match(html, /Daily pack/);  // the pack is the day panel's
  assert.match(html, /Analyst 14:30<\/span><b>Risk-off &lt;tape&gt;<\/b> <small>Bearish<\/small><span>Hold the book\.<\/span>/);
  assert.match(html, /Gross <b class="up">\+\$1,236<\/b> − fees <b>\$1\.10<\/b> = realized <b class="up">\+\$1,235<\/b>/);
  assert.match(html, /OKX demo<\/span>\$1,000 → \$990\.00 <b class="down">−\$10\.00<\/b><small> = realized −\$12\.50 \+ open, funding, transfers \+\$2\.50 · so far/);
  assert.match(html, /2 symbols unbalanced: BTC, ETH<\/b> <small>cash residual \+\$3\.00/);
  assert.match(J.packHtml({bridge: {}, reconciliation: {clean: true}}), /No brief this day\..*<b class="up">clean<\/b>/s);
  assert.match(J.packHtml({bridge: {}}), /not recorded/);
  assert.equal(J.packHtml(null), '');
});

test('a closed position: prices, hold, net, gross, costs against the assumed model, sleeve and why it closed', () => {
  const p = MONTH.journal.positions[0];
  const html = J.positionRow(p);
  assert.match(html, /<b>Long 10 SPY<\/b><span>500\.00 → 623\.60 · held 2 days<\/span>/);
  assert.match(html, /Alpaca paper · .* · Stop hit · closed /);
  assert.match(html, /<b class="up">\+\$1,236<\/b><small>gross \+\$1,236<\/small>/);
  assert.match(html, /costs \$1\.10 · <span class="down">12\.0 bp<\/span> vs 10\.0 bp assumed/);
  assert.match(J.positionRow({...p, cost_bp: 4}), /<span class="">4\.0 bp<\/span>/);  // below the model is not coloured
  assert.match(J.positionRow(MONTH.journal.positions[1]), /costs \$0\.10 \(fee only\)/);
  assert.match(J.positionRow({...p, sleeve: null, tag: null, reason_label: 'Not recorded'}), /Alpaca paper · Not recorded/);
  assert.doesNotMatch(html, /funding/);  // only a perps position carries funding
  assert.match(J.positionRow({...p, funding: 0.42, funding_basis: 'read'}), /<small>funding <span class="up">\+\$0\.42<\/span><\/small>/);
  assert.match(J.positionRow({...p, funding: null, funding_basis: 'funding not read since T1: TimeoutError'}), /<small>funding not read<\/small>/);
  assert.equal(J.holdText(0.5), '30 min');
  assert.equal(J.holdText(5), '5.0 h');
  assert.equal(J.holdText(30), '30 h');
  assert.equal(J.holdText(100), '4 days');
});

test('a closed trade is one fill: its fee, its slippage against the decision price (else the mid), and what it did to a position', () => {
  const [perps, spy] = MONTH.journal.trades;
  const html = J.tradeRow(spy);
  assert.match(html, /class="jr-side up">Buy</);
  assert.match(html, /<b>10 SPY @ 500\.00<\/b>/);
  assert.match(html, /opened a position/);
  assert.match(html, /<span class="down">\+5.0 bp<\/span> vs decision price/);
  assert.match(J.tradeRow({...spy, shortfall: null}), /\+2.0 bp<\/span> vs market mid/);
  assert.match(J.tradeRow(perps), /position still open.*slippage not measured/s);
  assert.match(J.tradeRow({...spy, shortfall: -5, role: 'exit'}), /<span class="">-10\.0 bp<\/span> vs decision price/);
});

test('the list: views, filters by sleeve, account and reason, and every filter clears', () => {
  const all = MONTH.journal.positions;
  assert.equal(J.filterPositions(all, {sleeve: '', account: '', reason: ''}).length, 2);
  assert.equal(J.filterPositions(all, {sleeve: 'etf-sma-trend'}).length, 1);
  assert.equal(J.filterPositions(all, {sleeve: 'crypto_fair'}).length, 1);  // a position without a sleeve filters by its tag
  assert.equal(J.filterPositions(all, {account: 'Kalshi demo'})[0].symbol, 'KXBTCD-X');
  assert.equal(J.filterPositions(all, {reason: 'stop'}).length, 1);
  assert.equal(J.filterPositions(all, {reason: 'stop', account: 'Kalshi demo'}).length, 0);
  assert.equal(J.filterPositions(all, {}, '2026-10-02').length, 1);
  const html = J.ledgerHtml(MONTH.journal, null, {view: 'positions', sleeve: '', account: '', reason: ''});
  assert.match(html, /data-jr-view="positions" aria-pressed="true"/);
  assert.match(html, /<select data-jr-filter="reason" aria-label="Why it closed"><option value="">All<\/option><option value="settled">Settled at expiry<\/option><option value="stop">Stop hit<\/option>/);
  const none = J.ledgerHtml(MONTH.journal, null, {view: 'positions', sleeve: 'etf-sma-trend', account: 'Kalshi demo', reason: ''});
  assert.match(none, /No closed position matches\. Clear a filter\./);
  const trades = J.ledgerHtml(MONTH.journal, null, {view: 'trades'});
  assert.match(trades, /data-jr-view="trades" aria-pressed="true"/);
  assert.match(trades, /BTC-USDT-SWAP/);
  assert.match(J.ledgerHtml({...MONTH.journal, trades_total: 900}, null, {view: 'trades'}), /Newest 2 of 900 fills\./);
});

test('costs: paid, the live cost per side against the assumed one, and what is not measured', () => {
  const html = J.ledgerHtml(MONTH.journal, null, {view: 'costs'});
  assert.match(html, /<b>Costs ran 2\.0 bp per side above what the backtests assume\.<\/b>/);
  assert.match(html, /Fees <b>\$0\.10<\/b> \+ slippage or spread <b>\$1\.00<\/b> = paid <b>\$1\.20<\/b> · 2\.3 bp per side on \$5,200 traded/);
  assert.match(html, /<th scope="row">Alpaca paper stocks and ETFs<small>1 position<\/small><\/th><td>\$1\.10<\/td><td>12\.0<\/td><td>10\.0<\/td><td><span class="down">\+2\.0<\/span><\/td>/);
  assert.match(html, /Kalshi event contracts<small>1 position · 1 without slippage<\/small><\/th><td>\$0\.10<\/td><td>—<\/td><td>—<\/td><td>—<\/td>/);
  assert.match(html, /Perps funding for 1 position: funding not read/);
  assert.match(html, /<summary>How costs are measured<\/summary>/);
  assert.equal(J.verdictText({verdict: 'below', gap_bp: -3.2}), 'Costs ran 3.2 bp per side below what the backtests assume.');
  assert.equal(J.verdictText({verdict: 'about', gap_bp: 0.2}), 'Costs ran about what the backtests assume.');
  assert.match(J.verdictText({verdict: 'too_few', gap_bp: 5}), /Too few/);
  assert.equal(J.verdictText({verdict: null}), '');
  assert.match(J.costsHtml(null), /not served yet/);
});

test('the first line says what closed, what it cost and whether that beats the backtests', () => {
  const html = J.answerLine(MONTH, '2026-10');
  assert.match(html, /October 2026: 4 positions closed, \+\$1,228 after fees and \$1\.20 of costs\. Costs ran 2\.0 bp per side above what the backtests assume\./);
  assert.match(html, /as of \d\d:\d\d IL/);
  assert.match(J.answerLine({...MONTH, totals: {trades: 0}, journal: null}, '2026-10'), /no position closed yet\./);
  assert.equal(J.answerLine(undefined, '2026-10'), '');
  assert.equal(J.answerLine({error: 'x'}, '2026-10'), '');
});

test('an older server without the positions block says so instead of showing an empty list', () => {
  const {journal, ...old} = MONTH;
  assert.match(J.journalPage({months: {'2026-10': old}, days: {}}, null, NOW), /not served yet: <code>journal\.positions<\/code>/);
});
