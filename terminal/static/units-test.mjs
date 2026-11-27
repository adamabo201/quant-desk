import test from 'node:test';
import assert from 'node:assert/strict';
import {roundHalfAway, num, usd, pnl, usdShort, pct, signedPct, fromPercent, points, ilTime, etTime, marketTime, ago, span} from './units.js';
import {tradeMarkers} from './charts.js';

// ------------------------------------------------------------------ money, signs and units

test('money: balances unsigned, P&L signed with a real minus, fees keep sub-cent precision, big numbers whole', () => {
  assert.equal(usd(99923.57), '$99,924'); assert.equal(usd(12.5), '$12.50'); assert.equal(usd(-0.0403), '−$0.0403'); assert.equal(usd(null), '—');
  assert.equal(pnl(31.17), '+$31.17'); assert.equal(pnl(-0.09), '−$0.09'); assert.equal(pnl(0.004), '+$0.0040'); assert.equal(pnl(-76.43), '−$76.43'); assert.equal(pnl(0), '$0.00'); assert.equal(pnl(-1234.5), '−$1,235');
  assert.equal(usdShort(99923), '$99.9k'); assert.equal(usdShort(123456), '$123k'); assert.equal(usdShort(2.5e6), '$2.50M'); assert.equal(usdShort(-0.52, {signed: true}), '−$0.52');
});

test('percent: fractions everywhere; percent-unit fields converted once; probability gaps in points', () => {
  assert.equal(pct(0.075), '7.5%'); assert.equal(signedPct(0.075), '+7.50%'); assert.equal(signedPct(-0.0008), '−0.08%');
  // The earlier bug: a +7.5% mover read as a fraction showed +750%. Percent-unit fields go through fromPercent.
  assert.equal(pct(fromPercent(7.5)), '7.5%'); assert.equal(pct(fromPercent(-1.59), 2, {signed: true}), '−1.59%'); assert.equal(fromPercent(null), null);
  assert.equal(points(0.62, 0.55), '+7 pts'); assert.equal(points(0.3, 0.54), '−24 pts');
});

// ------------------------------------------------------------------ times

test('times: Israel time everywhere, New York time added where US market hours matter', () => {
  assert.equal(ilTime('2026-09-25T13:31:00Z'), '25 Sept, 16:31 IL');
  assert.equal(ilTime('2026-09-25T13:31:00Z', {day: false}), '16:31 IL');
  assert.equal(etTime('2026-09-25T13:31:00Z'), '9:31am ET'); assert.equal(etTime('2026-09-25T20:00:00Z'), '4pm ET');
  assert.equal(etTime('2026-12-01T14:30:00Z'), '9:30am ET');  // winter: EST
  assert.equal(marketTime('2026-09-28T13:31:00Z'), 'Mon 28 Sept, 16:31 IL · 9:31am ET');
  assert.equal(ilTime('nope'), '—');
  const now = Date.parse('2026-09-25T15:00:00Z');
  assert.equal(ago('2026-09-25T14:57:00Z', now), '3m ago'); assert.equal(ago('2026-09-25T18:00:00Z', now), 'in 3h 0m'); assert.equal(span(26 * 3600000), '1d 2h');
});

// ------------------------------------------------------------------ charts

test('chart helpers: trade markers fold per bar and side and label exits; drawdown from the running peak; equity stats', () => {
  const bars = [100, 200, 300];
  const m = tradeMarkers([{t: 150, side: 'buy', qty: 2}, {t: 160, side: 'buy', qty: 1}, {t: 310, side: 'sell', qty: 3}, {t: 50, side: 'buy', qty: 1}], bars);
  assert.deepEqual(m.map(x => [x.time, x.shape, x.text]), [[100, 'arrowUp', 'BUY ×2'], [300, 'arrowDown', 'SELL 3 · EXIT']]);  // before the first bar: dropped
  assert.equal(tradeMarkers([{t: 200, side: 'buy', qty: 0.5}], bars, {held: 'short'})[0].text, 'BUY 0.5 · EXIT');  // buying back a short
  assert.deepEqual(tradeMarkers([{t: 1, side: 'buy'}], []), []);
  const dense = tradeMarkers([1, 2, 3, 4, 9].map(t => ({t, side: 'buy', qty: 1})), [1, 2, 3, 4, 5, 6, 7, 8, 9]);
  assert.deepEqual(dense.map(x => x.text), ['', '', '', 'BUY 1', 'BUY 1']);  // neighbouring labels fold into the newest
});


test('shared decimal rounding is half away from zero and displayed zero is unsigned', () => {
  for (const value of [1.005, 1.015, 2.675]) {
    assert.equal(roundHalfAway(-value, 2), -roundHalfAway(value, 2));
  }
  assert.equal(num(-1.005), '−1.01'); assert.equal(num(1.005), '1.01');
  assert.equal(pct(-.0035, 1), '−0.4%'); assert.equal(signedPct(-.01005, 2), '−1.01%');
  assert.equal(num(-.0001), '0.00'); assert.equal(num(.0001, 2, {signed: true}), '0.00');
  assert.equal(signedPct(-.000001), '0.00%'); assert.equal(signedPct(.000001), '0.00%');
  assert.equal(num(null), '—'); assert.equal(roundHalfAway(-0), 0);
});

// #692: every money, bp, cents and percent formatter rounds once, half away from zero, and a rounded zero is unsigned.
test('dollar formatters round half away from zero and never print a signed zero', () => {
  assert.equal(usd(-0.00001), '$0.0000'); assert.equal(usd(-0.001), '−$0.0010'); assert.equal(usd(-0.004, {whole: true}), '$0'); assert.equal(usd(-0.00004, {signed: true}), '$0.0000');
  assert.equal(usd(1.005), '$1.01'); assert.equal(usd(-1.005), '−$1.01'); assert.equal(usd(999.994), '$999.99'); assert.equal(usd(1234.5), '$1,235');
  assert.equal(pnl(-0.004), '−$0.0040');
  assert.equal(pnl(0.005), '+$0.01'); assert.equal(pnl(-0.005), '−$0.01'); assert.equal(pnl(-0.0000001), '$0.0000');
  assert.equal(usdShort(-0.001), '$0.00'); assert.equal(usdShort(-0.001, {signed: true}), '$0.00');
  assert.equal(usdShort(12.345), '$12.35'); assert.equal(usdShort(-12.345), '−$12.35'); assert.equal(usdShort(150.5), '$151'); assert.equal(usdShort(1.2345e6), '$1.23M');
});
