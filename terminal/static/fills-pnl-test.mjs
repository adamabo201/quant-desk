// Each order on Trades shows what it realized; Our instruments lives on Desk (owner, 2026-11-03).
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';

test('an order realizes the round trips its fills closed; an opening order realizes nothing', () => {
  const fills = [{id: 'a', order_id: 'o1', venue: 'alpaca', symbol: 'UPS', side: 'sell', qty: 10, price: 110, fee: 0, at: '2026-11-02T15:03:00Z'},
    {id: 'b', order_id: 'o1', venue: 'alpaca', symbol: 'UPS', side: 'sell', qty: 8, price: 110, fee: 0, at: '2026-11-02T15:03:10Z'},
    {id: 'c', order_id: 'o2', venue: 'alpaca', symbol: 'SPY', side: 'buy', qty: 1, price: 760, fee: 0, at: '2026-11-02T15:04:00Z'}];
  const trips = [{exit_fill: 'a', pnl: 40}, {exit_fill: 'b', pnl: 37.58}, {exit_fill: 'zz', pnl: 5}];
  const orders = M.fillOrders(fills), ups = orders.find(o => o.symbol === 'UPS'), spy = orders.find(o => o.symbol === 'SPY');
  assert.equal(M.orderPnl(ups, trips), 77.58);
  assert.equal(M.orderPnl(spy, trips), null);
  assert.equal(M.orderPnl(ups, null), null);
});
