import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import {marketPricePanel} from './v2-views.js';

const T0 = Date.parse('2026-10-13T14:00:00Z') / 1000;
const times = [T0, T0 + 300, T0 + 600];
const fill = (over = {}) => ({venue: 'alpaca', symbol: 'BTC/USD', side: 'buy', qty: 0.5, price: 100, at: '2026-10-13T14:06:00Z', tag: 'crypto-trend', ...over});

test('symbols normalise: BTC/USD, BTCUSD and btcusd are one instrument', () => {
  assert.equal(M.fillSymbolKey('BTC/USD'), 'BTCUSD');
  assert.equal(M.fillSymbolKey('BTC'), 'BTCUSD');
  assert.equal(M.fillSymbolKey('spy'), 'SPY');
  const view = M.marketFillView([fill({symbol: 'BTCUSD'}), fill({symbol: 'btc/usd', side: 'sell', at: '2026-10-13T14:01:00Z'}), fill({symbol: 'ETH/USD'})], 'BTC/USD', times, 300);
  assert.equal(view.shown, 2);
  assert.deepEqual([view.buys, view.sells], [1, 1]);
});

test('probe legs and other venues are never drawn; probes are counted but not announced', () => {
  const view = M.marketFillView([fill({tag: 'probe'}), fill({tag: 'probe', side: 'sell'}), fill({venue: 'kalshi'}), fill()], 'BTC/USD', times, 300);
  assert.equal(view.shown, 1);
  assert.equal(view.probes, 2);
  assert.match(M.marketFillCaption({}, view, 'BTC/USD'), /^1 paper fill shown \(1 buy · 0 sell, Alpaca paper\)\. Fills are executions/);
  assert.doesNotMatch(M.marketFillCaption({}, view, 'BTC/USD'), /test-order/);
});

test('fills outside the chart window, bad sides and bad times are dropped', () => {
  const view = M.marketFillView([fill({at: '2026-10-13T13:59:00Z'}), fill({at: '2026-10-13T14:15:00Z'}), fill({side: 'hold'}), fill({at: 'nope'}), fill({at: '2026-10-13T14:14:59Z'})], 'BTC/USD', times, 300);
  assert.equal(view.shown, 1);
  assert.equal(M.marketFillView([fill()], 'BTC/USD', [], 300).shown, 0);
  assert.equal(M.marketFillView(null, 'BTC/USD', times, 300).shown, 0);
});

test('a stamp without a zone is read as UTC; daily bars cover the whole day', () => {
  const day = Date.parse('2026-10-12T00:00:00Z') / 1000;
  const view = M.marketFillView([fill({symbol: 'SPY', at: '2026-10-12 19:30:00'})], 'SPY', [day], 86400);
  assert.equal(view.shown, 1);
  assert.equal(view.fills[0].t, Date.parse('2026-10-12T19:30:00Z') / 1000);
  assert.equal(M.marketFillInterval('SPY', '1D'), 86400);
  assert.equal(M.marketFillInterval('BTC/USD', '1D'), 300);
  assert.equal(M.marketFillInterval('BTC/USD', '7D'), 3600);
});

test('captions never read an empty chart as no trades', () => {
  const none = M.marketFillView([], 'BTC/USD', times, 300);
  assert.match(M.marketFillCaption({}, none, 'BTC/USD'), /No fills for BTC\/USD in this window/);
  assert.match(M.marketFillCaption(undefined, none, 'BTC/USD'), /Loading/);
  assert.match(M.marketFillCaption({loading: true}, none, 'BTC/USD'), /Loading/);
  assert.match(M.marketFillCaption({error: true}, none, 'BTC/USD'), /could not be loaded; the chart shows prices only/);
  const some = M.marketFillView([fill(), fill({side: 'sell'})], 'BTC/USD', times, 300);
  const text = M.marketFillCaption({}, some, 'BTC/USD');
  assert.match(text, /2 paper fills shown \(1 buy · 1 sell, Alpaca paper\)/);
  assert.match(text, /not evidence of an edge/);
});

test('price times follow the plotted series', () => {
  assert.deepEqual(M.marketPriceTimes([{time: 5}, {time: 2}], [], true), [2, 5]);
  assert.deepEqual(M.marketPriceTimes([], [['1970-01-01T00:00:10Z', 1], ['1970-01-01T00:00:10Z', 1]], false), [10]);
});

test('the price panel shows the paper-fill caption under the chart, and no fills do not break it', () => {
  const desk = {cross_venue: {rows: [{symbol: 'BTC/USD', ref_mid: 100}]}};
  const payload = {series: {ref: times.map((t, i) => [new Date(t * 1000).toISOString(), 100 + i])}};
  const ui = {priceSymbol: 'BTC', priceRange: '1D', priceMode: 'line'};
  const withFills = marketPricePanel(desk, {...ui, fills: {items: [fill()]}}, {payload});
  assert.match(withFills, /data-fills-caption[^>]*>1 paper fill shown/);
  const empty = marketPricePanel(desk, {...ui, fills: {items: []}}, {payload});
  assert.match(empty, /No fills for BTC in this window/);
  const none = marketPricePanel(desk, ui, {payload});
  assert.match(none, /data-chart="market-price"/);
  assert.match(none, /Loading the bot/);
});
