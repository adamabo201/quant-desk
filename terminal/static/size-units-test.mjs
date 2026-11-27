import test from 'node:test';
import assert from 'node:assert/strict';
import {sizeText, orderQtyUnit} from './v2-model.js';

test('crypto size shows its unit: usd, coins, contracts', () => {
  assert.equal(sizeText(67900, 'usd', 'BTC/USD'), '$67.9k');
  assert.equal(sizeText(0.52, 'coins', 'BTC/USD'), '0.52 BTC');
  assert.equal(sizeText(12, 'contracts', 'BTC-USDT-SWAP'), '12 contracts');
  assert.equal(sizeText(1, 'contracts'), '1 contract');
});

test('unknown unit or quantity never prints a bare number beside a ticker', () => {
  assert.equal(sizeText(67900, undefined, 'BTC/USD'), 'size unknown');
  assert.equal(sizeText(67900, null, 'BTC/USD'), 'size unknown');
  assert.equal(sizeText(null, 'coins', 'BTC/USD'), 'size unknown');
  assert.doesNotMatch(sizeText(67900, 'lots', 'BTC/USD'), /\d/);
});

test('order qty unit: explicit, pair means coins, else shares', () => {
  assert.equal(orderQtyUnit({symbol: 'BTC/USD'}), 'coins');
  assert.equal(orderQtyUnit({symbol: 'SPY'}), 'shares');
  assert.equal(orderQtyUnit({symbol: 'BTC/USD', qty_unit: 'contracts'}), 'contracts');
});
