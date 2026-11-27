import test from 'node:test';
import assert from 'node:assert/strict';
import {kalshiTickerName, kalshiDate} from './names.js';

// ------------------------------------------------------------------ names

test('Kalshi names from the ticker grammar: crypto thresholds and ranges, macro, Fed; unknown series fall back', () => {
  assert.equal(kalshiTickerName('KXBTCD-26SEP2508-T85499.99'), 'Bitcoin above $85,500 at 8am ET, Sep 25');
  assert.equal(kalshiTickerName('KXETHD-26SEP2517-T2699.99'), 'Ethereum above $2,700 at 5pm ET, Sep 25');
  assert.equal(kalshiTickerName('KXBTC-26SEP2513-B85250'), 'Bitcoin in the $85,250 range at 1pm ET, Sep 25');
  assert.equal(kalshiTickerName('KXCPI-26SEP-T0.5'), 'CPI m/m above 0.5%, Sep 2026');
  assert.equal(kalshiTickerName('KXPAYROLLS-26SEP-T100000'), 'Nonfarm payrolls above 100,000, Sep 2026');
  assert.equal(kalshiTickerName('KXFEDDECISION-26OCT-H25'), 'Fed decision: hike 25bp, Oct 2026');
  assert.equal(kalshiTickerName('KXFEDDECISION-26OCT-H0'), 'Fed decision: hold, Oct 2026');
  assert.equal(kalshiTickerName('KXAAAGASM-26SEP30-4.50'), 'US gas price (AAA) above $4.50, Sep 30');
  assert.equal(kalshiTickerName('KXBTCD-26SEP2512-T84000'), 'Bitcoin above $84,000 at 12pm ET, Sep 25');
  assert.equal(kalshiTickerName('KXUNKNOWN-26SEP-T1'), null);
  assert.equal(kalshiTickerName(''), null);
  assert.deepEqual(kalshiDate('26SEP2500'), {date: 'Sep 25', time: '12am ET'});
  assert.equal(kalshiDate('nonsense'), null);
});
