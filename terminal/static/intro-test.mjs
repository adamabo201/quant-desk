import test from 'node:test';
import assert from 'node:assert/strict';
import { render, sparkline } from './intro.js';

const curve = Array.from({ length: 30 }, (_, i) => [`2026-10-${String((i % 28) + 1).padStart(2, '0')}`, i * 0.1 - (i % 4 === 0 ? 0.3 : 0)]);
const ok = { status: 'ok', label: 'paper', basis: 'equal-weighted', sessions: 30, total_return_pct: 3.21, max_drawdown_pct: -1.5, as_of: '2026-11-20', curve,
  freshness: { record: { state: 'live', as_of: '2026-11-20', age_h: 4, limit_h: 96 } } };

test('an ok record shows paper, the return, the drawdown, the update date, a sparkline and the link to the record', () => {
  const html = render(ok);
  assert.match(html, /Paper sleeves, equal-weighted/);
  assert.match(html, /\+3\.21%/);
  assert.match(html, /−1\.50%/);
  assert.match(html, /Updated<\/dt><dd>2026-11-20</);
  assert.match(html, /<svg class="spark"/);
  assert.match(html, /href="\/record"/);
  assert.doesNotMatch(html, /\$|style=/);
});

test('the sparkline has one point per served session and none from a short or malformed list', () => {
  assert.equal((sparkline(curve).match(/[ML]\d/g) || []).length, 30);
  for (const bad of [null, [], [['2026-10-01', 1]], [['x', 'y'], ['z', 'w']]]) assert.equal(sparkline(bad), '');
});

test('fewer than 20 sessions says too early and draws no curve', () => {
  const html = render({ status: 'early', sessions: 7 });
  assert.match(html, /Too early/);
  assert.match(html, /7 \/ 20/);
  assert.match(html, /<rect class="fill" width="35\.0"/);
  assert.doesNotMatch(html, /<svg class="spark"/);
});

test('unavailable shows no numbers', () => {
  for (const rec of [{ status: 'unavailable' }, null, undefined, 'x']) {
    const html = render(rec);
    assert.match(html, /unavailable/);
    assert.doesNotMatch(html, /%|<svg/);
  }
});

test('an ok status with a malformed body falls back to unavailable, and text is escaped', () => {
  assert.match(render({ status: 'ok', sessions: 30 }), /unavailable/);
  const html = render({ ...ok, basis: '<img src=x>', as_of: '<u>' });
  assert.doesNotMatch(html, /<img|<u>/);
  assert.match(html, /&lt;img src=x&gt;/);
});

test('the home stamp shows the served freshness; past the limit the age and "Last data", never "Updated" (#3349)', () => {
  assert.match(render(ok), /<span class="fresh live"[^>]*>Live<\/span><\/dd><dt>Updated<\/dt>/);
  const late = render({ ...ok, freshness: { record: { state: 'delayed', as_of: '2026-11-20', age_h: 100, limit_h: 96 } } });
  assert.match(late, />Delayed, 4 days old<\/span><\/dd><dt>Last data<\/dt><dd>2026-11-20</);
  assert.doesNotMatch(late, /Updated/);
  assert.match(render({ status: 'unavailable' }), /class="fresh unavailable"/);
});
