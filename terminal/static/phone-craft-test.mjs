// UI batch D (phone craft, #2385): time-axis ticks in one style, a run of probe-fill arrows folds into one marker, and the phone CSS keeps its rules.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {tickLabel, crosshairTime} from './v2-charts.js';
import {tradeMarkers} from './charts.js';

const css = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const at = iso => Date.parse(iso) / 1000;

test('time axis: a clock time inside a day, a dated label at a day boundary, never a bare day number', () => {
  const noon = at('2026-11-12T10:00:00Z');   // 12:00 in Israel (UTC+2)
  assert.equal(tickLabel(noon, 3), '12:00');
  assert.equal(tickLabel(at('2026-11-11T21:30:00Z'), 3), '23:30');
  assert.equal(tickLabel(at('2026-11-11T22:00:00Z'), 2), '12 Nov');   // midnight in Israel starts 12 Nov
  assert.equal(tickLabel(noon, 1), 'Nov');
  assert.equal(tickLabel(noon, 0), '2026');
  assert.match(crosshairTime(noon), /12 Nov.*12:00/);
});

test('trade markers: collapse folds a run of daily probe fills into one arrow per side on the newest bar', () => {
  const day = 86400, bars = Array.from({length: 30}, (_, i) => i * day);
  const fills = [24, 25, 26, 27, 28, 29].map(i => ({t: i * day + 100, side: 'buy', qty: 1})).concat([{t: 10 * day + 100, side: 'sell', qty: 1}]);
  const plain = tradeMarkers(fills, bars, {labelExits: false, interval: day});
  assert.equal(plain.length, 7);   // one arrow per bar: the pile
  const folded = tradeMarkers(fills, bars, {labelExits: false, interval: day, collapse: true});
  assert.deepEqual(folded.map(m => [m.time / day, m.shape, m.text]), [[10, 'arrowDown', 'SELL'], [29, 'arrowUp', 'BUY ×6']]);
  const apart = tradeMarkers([{t: 100, side: 'buy'}, {t: 20 * day + 100, side: 'buy'}], bars, {interval: day, collapse: true});
  assert.equal(apart.length, 2);   // far apart: two arrows
});

test('phone CSS: the shared hit-box rule and the wrapping Kalshi title are in the sheets', () => {
  const theme = css('theme.css'), desk = css('desk.css');
  assert.match(theme, /@media \(max-width: 767px\)[^{]*\{\s*\.v2 :is\(\.skip-link, \.foot-help[^}]*min-height: var\(--tap\); min-width: var\(--tap\)/);
  assert.match(theme, /\.v2 \.src-mark > a \{ padding-inline: 16px; margin-inline: -16px; \}/);
  assert.match(desk, /\.v2 \.tbl\.dk-table \.dk-ticker \{[^}]*white-space: normal; overflow: visible; \}/);
});
