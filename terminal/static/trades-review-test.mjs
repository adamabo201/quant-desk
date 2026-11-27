// Trades page fixes from the live UI review (2026-11-12): one count per thing with its base and period, a flip row that says
// what happens, a status column that wraps, and the folds under the table on one line. Browser proof: qa/staging/render-trades.spec.js.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import {tradesFigures} from './v2-execution.js';
import {statStrip} from './v2-ui.js';
import {NOW, fullDesk, fullFills, emptyDesk} from './desk-budget-fixture.mjs';

const css = readFileSync(new URL('./v2.css', import.meta.url), 'utf8');
const at = Date.parse('2026-11-12T09:00:00Z');
const checks = {passed: 4, of: 5, ladder: []};
const flipDesk = () => ({at: '2026-11-12T09:14:00Z', accounts: {positions_index: [{symbol: 'NVDA', qty: 39, current_price: 172}], alpaca_orders: []}, plan: {value: {
  session: 'open', session_at: '2026-11-12T10:00:00-05:00', computed_at: '2026-11-12T09:14:00Z', sleeves: {},
  orders: [{symbol: 'NVDA', qty: '39', side: 'sell', type: 'market', note: 'closes the long first; the short opens at the next session', checks,
    drivers: [{sleeve: 'tokenized-gap', held: 28, planned: -30, delta: -58, unit: 'shares'}, {sleeve: 'ai-ideas', held: 11, planned: 11, delta: 0, unit: 'shares'}]},
  {symbol: 'SPY', qty: '1', side: 'sell', type: 'market', checks, drivers: [{sleeve: 'etf-sma-trend', held: 8, planned: 7, delta: -1, unit: 'shares'}]}],
  crypto: {session_at: '2026-11-13T00:10:00Z', orders: [{symbol: 'PEPE/USD', qty: '5', side: 'sell', type: 'market', checks}]}}}});

test('a flip row says what happens: sell the long to go flat, the short opens at the close auction, each target and the net', () => {
  const nvda = M.workingOrders(flipDesk(), at).find(r => r.symbol === 'NVDA');
  assert.equal(nvda.reason, "sell 39 at the open to go flat; the 19-share short opens at today's close auction");
  assert.match(nvda.reasonDetail, /−30, .* \+11; net −19 shares$/);
  assert.doesNotMatch(nvda.reason, /28/, "the sleeve's own 28→-30 is not what the order does");
  const html = V.executionPage(flipDesk(), [], {});
  assert.match(html, /go flat; the 19-share short opens/);
  assert.doesNotMatch(html, /tokenized-gap −58|tokenized-gap <\/a>?−58/, 'the strategy cell does not show the sleeve delta of a flip');
});
test('an ordinary planned row keeps its held to planned reason', () => {
  assert.equal(M.workingOrders(flipDesk(), at).find(r => r.symbol === 'SPY').reasonDetail, null);
  assert.match(M.workingOrders(flipDesk(), at).find(r => r.symbol === 'SPY').reason, /8→7/);
});

test('one planned count: the headline names the next session and the later ones, the figure and the filter count them all', () => {
  const d = flipDesk(), now = at;
  assert.match(M.executionAnswer(d, now).map(c => c.text).join('|'), /Next [^|]*IL: 2 planned, 1 later/);
  const figures = tradesFigures(d, null, now);
  assert.equal(figures.find(f => f.key === 'working').basis, '3 planned, not sent');
  const html = V.executionPage(d, [], {});
  assert.match(html, /Pending 3/);
  assert.doesNotMatch(html, /Working 3|more planned/);
});

test('every figure names its base: the fill-cost clause its start day, the slippage figure its orders and start day', () => {
  const d = fullDesk(), fills = fullFills();
  const venues = [{id: 'alpaca', quality: {median_slip_bps: 2.3, since: '2026-10-25T00:00:00Z', n: 184, fills: 190, series: [['2026-11-11T15:00:00Z', 2.1]]}}];
  assert.ok(M.executionAnswer({...d, venues}).some(c => /^184 fills since 25 Oct: median/.test(c.text)));
  // #3010: the strip reads the same served median as the answer line (one figure of record), with its window and n,
  // never a mean of whichever fill rows the page holds.
  const slip = tradesFigures({...d, venues}, fills).find(f => f.key === 'slippage');
  assert.equal(slip.value, '+2.3 <small>bp</small>');
  assert.equal(slip.basis, 'Alpaca median since 25 Oct, n=184 of the latest 190 fills');
  assert.equal(tradesFigures({...d, venues: []}, fills).find(f => f.key === 'slippage').why, 'fill quality not served');
});

test('a figure with no value can show why in plain text, not only in the tip', () => {
  const html = statStrip([{key: 'a', label: 'Fill rate', value: null, why: 'no session has sent orders', showWhy: true}, {key: 'b', label: 'Other', value: null, why: 'hidden in the tip'}]);
  assert.match(html, /<dd class="stat-b">no session has sent orders<\/dd>/);
  assert.doesNotMatch(html, /<dd class="stat-b">hidden in the tip/);
  assert.equal(tradesFigures(emptyDesk(), null).find(f => f.key === 'fill-rate').showWhy, true);
});

test('the blotter header and the realized line name their base and period; the fold counts the rows it holds', () => {
  const d = fullDesk(), fills = fullFills();
  // #3010: realized is the ledger's served total with its start day and count, never the sum of the 200 rows loaded.
  const trades = [{pnl: -10, closed_at: '2026-10-24T10:00:00Z'}, {pnl: 5, closed_at: '2026-11-01T10:00:00Z'}];
  const ledger = {realized_pnl: -1176.31, since: '2026-09-25T00:00:00Z', closed_total: 412};
  const html = V.executionPage({...d, ledger}, fills, {trades});
  assert.match(html, /<p class="cap trd-realized"[^>]*><span class="down">−\$1,176<\/span> realized since 25 Sept?, n=412 round trips, Alpaca paper and Kalshi demo\.<\/p>/);
  assert.doesNotMatch(V.executionPage({...d, ledger: {error: 'x'}}, fills, {trades}), /trd-realized/);
  assert.match(html, /\d+ pending · \d+( latest of \d+)? filled<\/span>/);
  assert.match(html, /<summary>Show \d+ more<\/summary>/);
  assert.doesNotMatch(html, /Show all \d+|realized<\/span>|working rows?/);
  assert.match(html, /<div class="trd-folds">[\s\S]*Plan context[\s\S]*How fills are measured[\s\S]*<\/details><\/div>/);
  assert.doesNotMatch(html, /Every closed trade, by day/);
});

test('layout: a long strategy wraps in its column, the folds share one line, the status chips wrap, the ticker leads on a phone, the stat link is a 44 px tap', () => {
  assert.match(css, /#orders \.tbl td\.c-strategy \{ max-width: 18ch; white-space: normal; overflow-wrap: anywhere; \}/);
  assert.match(css, /#orders \.trd-folds \{ display: flex; flex-wrap: wrap;/);
  assert.match(css, /#orders \.trd-folds > \.dk-more\[open\] \{ flex-basis: 100%; \}/);
  assert.match(css, /#orders \.execution-status-visual \{ display: inline-flex; flex-wrap: wrap;/);
  assert.doesNotMatch(css, /#orders \.execution-row-status \{[^}]*overflow: hidden/);
  assert.match(css, /#orders td\.c-sym \{ order: 1; flex: 1 1 0; \} #orders td\.c-side \{ order: 2; \}/);
  assert.match(css, /#orders td\.c-status:has\(\.execution-status-visual\) \{ flex: 1 0 100%; margin-left: 0; \}/);
  assert.match(css, /\.v2 \.trd-stats \.stat-link \{ min-height: var\(--tap\); \}/);
});
