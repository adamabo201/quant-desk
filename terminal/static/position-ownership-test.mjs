import test from 'node:test';
import assert from 'node:assert/strict';
import {allPositions} from './v2-model.js';

const owner = 'etf-sma-trend';
function mixed() {
  const rows = [{symbol: 'KNOWN', owners: [owner]}, {symbol: 'UNKNOWN', owners: null}, {symbol: 'NONE', owners: []}];
  return {alphas: [{id: owner}], accounts: {
    positions_index: structuredClone(rows),
    kalshi_demo: {positions: rows.map(p => ({...p, ticker: p.symbol}))},
    okx_demo: {positions: rows.map(p => ({...p, alpha: owner, asset_class: 'perp'}))},
  }, kalshi_trading: {sources: {UNKNOWN: owner, NONE: owner}}};
}

test('mixed ownership stays per row on Alpaca, Kalshi and perps', () => {
  const rows = allPositions(mixed());
  for (const venue of ['alpaca', 'kalshi', 'okx']) {
    const get = symbol => rows.find(p => p.venue === venue && p.symbol === symbol);
    assert.deepEqual(get('KNOWN').owners, [owner]);
    assert.equal(get('KNOWN').ownershipMissing, false);
    assert.equal(get('KNOWN').orphan, false);
    assert.deepEqual(get('UNKNOWN').owners, []);
    assert.equal(get('UNKNOWN').ownershipMissing, true);
    assert.equal(get('UNKNOWN').orphan, false);
    assert.equal(get('UNKNOWN').shared, false);
    assert.deepEqual(get('NONE').owners, []);
    assert.equal(get('NONE').ownershipMissing, false);
    assert.equal(get('NONE').orphan, true);
  }
});

test('explicit null stays unknown locally; legacy absent perps retain their shared semantics', () => {
  const d = mixed();
  delete d.accounts.okx_demo.positions[0].owners;
  delete d.accounts.okx_demo.positions[0].alpha;
  const rows = allPositions(d);
  assert.equal(rows.find(p => p.venue === 'okx' && p.symbol === 'KNOWN').shared, true);
  assert.ok(rows.filter(p => p.symbol === 'UNKNOWN').every(p => p.ownershipMissing && !p.orphan && !p.shared));
});

test('shared ETF leg ownership matches the exact symbol and never the asset class', async () => {
  const {positionsFor}=await import('./v2-model.js');
  const d={alphas:[{id:'trend'},{id:'momentum'}],accounts:{positions_index:[{symbol:'VNQ',asset_class:'us_equity',qty:111,side:'long',market_value:9802.41,owners:['trend','momentum']}]},
    book:{exposure:[{underlying:'Real estate',legs:[{symbol:'VNQ',venue:'alpaca',alpha:'trend',usd:9007.62},{symbol:'VNQ',venue:'alpaca',alpha:'momentum',usd:794.79},
      {symbol:'IYR',venue:'alpaca',alpha:'trend',usd:1200}]}]}};
  assert.equal(positionsFor(d,'trend')[0].value,9007.62); assert.equal(positionsFor(d,'momentum')[0].value,794.79);
  delete d.book.exposure[0].legs[0].symbol;
  assert.equal(positionsFor(d,'trend')[0].value,null);
});
