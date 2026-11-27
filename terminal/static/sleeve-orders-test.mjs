// #3007: a strategy's "Orders and fills" on Research, and the one strategy label on Trades and the Journal. Synthetic rows.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as R from './v2-research.js';
import * as J from './journal.js';
import {fillStrategyCell} from './v2-execution.js';

const position = (pnl, fees, closed, exit_order) => ({symbol: 'SPY', venue: 'alpaca', account_label: 'Alpaca paper', direction: 'long', qty: 3,
  entry_price: 500, exit_price: 504, opened_at: '2026-10-30T13:30:00Z', closed_at: closed, hold_hours: 70, fees, pnl,
  reason: 'signal', reason_label: 'Signal exit', entry_order: 'o-in', exit_order, attribution: 'split'});
const payload = () => ({at: '2026-11-18T10:00:00Z', sleeve: 'etf-sma-trend', month: null,
  totals: {positions: 2, realized: 8.24, fees: 0.75, wins: 1, losses: 1, fills: 2, fill_fees: 0.5},
  positions: [position(12.35, 0.5, '2026-11-03T15:00:00Z', 'order-a-123456789'), position(-4.11, 0.25, '2026-10-20T15:00:00Z', 'order-b')],
  positions_total: 2, fills: [{id: 'a', order_id: 'order-a-123456789', venue: 'alpaca', symbol: 'SPY', side: 'sell', qty: 3, price: 504, fee: 0.25,
    at: '2026-11-03T15:00:00Z', role: 'exit', attribution: 'split'}], fills_total: 2, sources: [{name: 'Alpaca paper', status: 'ok'}]});

test('the fold is closed and names what it loads until it is opened', () => {
  const html = R.sleeveOrdersHtml('etf-sma-trend', undefined);
  assert.match(html, /<details class="research-saved sleeve-orders"[^>]*data-sleeve-orders="etf-sma-trend">/);
  assert.match(html, /<summary>Orders and fills<\/summary>/);
  assert.doesNotMatch(html, /<table/);
  assert.match(R.sleeveOrdersHtml('x', {status: 'loading'}), /Loading orders and fills/);
  const failed = R.sleeveOrdersHtml('x', {status: 'failed', error: 'HTTP 503'});
  assert.match(failed, /read failed: HTTP 503/);
  assert.match(failed, /data-sleeve-orders-retry="x"/);
});

test('the totals line is the sum of the rows, with each row\'s order id', () => {
  const d = payload(), html = R.sleeveOrdersHtml('etf-sma-trend', {status: 'loaded', data: d});
  const sum = Math.round(d.positions.reduce((s, p) => s + p.pnl, 0) * 100) / 100;
  assert.equal(sum, d.totals.realized);
  assert.match(html, new RegExp(`data-sleeve-totals>2 closed positions · realized <b class="[^"]*">${M.sUsd(sum).replace(/[$+]/g, '\\$&')}</b>`));
  assert.match(html, /<summary>Orders and fills · 2 closed positions · realized/);
  assert.match(html, /title="order-a-123456789">order-a-<\/span>/);
  assert.match(html, /Signal exit/);
  assert.match(html, /<summary>Fills · 1 of 2<\/summary>/);
  assert.doesNotMatch(html, /Newest/);  // every position is shown, so no cap line
  const capped = R.sleeveOrdersHtml('etf-sma-trend', {status: 'loaded', data: {...d, positions: d.positions.slice(0, 1)}});
  assert.match(capped, /Newest 1 of 2 positions shown; the totals cover all 2\./);
  const unread = R.sleeveOrdersHtml('etf-sma-trend', {status: 'loaded', data: {...d, sources: [{name: 'cost ledger', status: 'unavailable', reason: 'no file'}]}});
  assert.match(unread, /Not read: cost ledger \(no file\)/);
});

test('an unowned fill reads as its label on Trades and the Journal, never as a strategy', () => {
  assert.equal(M.sleeveText({sleeve: null, attribution: 'reconcile'}), 'Reconcile, no strategy');
  assert.equal(M.sleeveText({sleeve: null, attribution: 'unattributed'}), 'Unattributed');
  const cell = fillStrategyCell({sleeve: null, attribution: 'reconcile', alpha: 'reconcile'}, null);
  assert.match(cell, /Reconcile, no strategy/);
  assert.doesNotMatch(cell, /href/);
  const shared = fillStrategyCell({sleeve: 'etf-sma-trend', attribution: 'split', share: 0.6}, {alphas: [{id: 'etf-sma-trend'}]});
  assert.match(shared, /60% of the order/);
  assert.match(fillStrategyCell({alpha: 'strategy'}, null), /Not tagged/);  // a row served without the rule keeps the record's alpha
  const row = J.positionRow({...position(-30, 0, '2026-11-05T15:00:00Z', 'o'), symbol: 'AVGO', sleeve: null, tag: 'strategy', attribution: 'reconcile', cost: 0, basis: 'fee_only', gross: -30});
  assert.match(row, /Reconcile, no strategy/);
  assert.doesNotMatch(row, /Alpaca paper · strategy/i);
});
