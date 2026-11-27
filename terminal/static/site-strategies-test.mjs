import test from 'node:test';
import assert from 'node:assert/strict';
import { render, firstLine, readout, bars, ROWS, curveSvg, calibrationHtml } from './site-strategies.js';

const funnel = { tested: 115, fail: 105, incubate: 5, pass: 5, developed: 25, not_run: 31 };

test('the first line counts the verdicts of the tested ideas', () => {
  assert.equal(firstLine(funnel), '115 ideas tested: 105 failed, 5 incubating, 5 passed.');
  assert.match(render({ funnel }), /115 ideas tested: 105 failed, 5 incubating, 5 passed\./);
});

test('one bar per served verdict, scaled to the largest count, with the count on it', () => {
  const html = bars(funnel);
  assert.equal((html.match(/<button/g) || []).length, ROWS.length);
  assert.match(html, /data-key="tested"[^>]*>.*?width="100\.0"/);
  assert.match(html, /data-key="fail"[^>]*><span class="lab">Failed<\/span><svg[^>]*><rect[^>]*width="91\.3"/);
  assert.match(html, /<span class="n">31<\/span>/);
});

test('a tapped bar reads its count against the tested ideas', () => {
  assert.match(readout(funnel, 'fail'), /<b>105<\/b> <span class="k">of 115 tested/);
  assert.match(readout(funnel, 'not_run'), /not yet counted as tested/);
  assert.match(readout(funnel, null), /Tap a bar/);
});

test('names, rules and dollars never appear; a missing funnel says unavailable', () => {
  assert.doesNotMatch(render({ funnel }), /\$|\sstyle=/);
  for (const bad of [null, {}, { funnel: { tested: 0 } }, { funnel: { tested: 4 } }]) assert.match(render(bad), /unavailable/);
  assert.equal((bars({ tested: 4, fail: 3, incubate: 1, pass: 0 }).match(/<button/g) || []).length, 4);
});

test('the counts carry the leaderboard\'s served freshness and its date; past the limit its age (#3349)', () => {
  const live = render({ funnel, freshness: { funnel: { state: 'live', as_of: '2026-11-21', age_h: 40, limit_h: 336 } } });
  assert.match(live, /<span class="fresh live"[^>]*>Live<\/span><\/dd><dt>Updated<\/dt><dd>2026-11-21<\/dd>/);
  const late = render({ funnel, freshness: { funnel: { state: 'delayed', as_of: '2026-10-01', age_h: 1270, limit_h: 336 } } });
  assert.match(late, />Delayed, 52 days old<\/span><\/dd><dt>Last data<\/dt><dd>2026-10-01<\/dd>/);
  assert.doesNotMatch(late, /Updated/);
  assert.match(render({ funnel }), /class="fresh unavailable"/);
  assert.match(render({ status: 'unavailable' }), /class="fresh unavailable"/);
});

// #3355: the AI's calls, scored. Every figure is served with its count; under the minimum, "too few to judge".
const fc = { status: 'ok', basis: 'settled AI forecasts', n: 34, calls: 31, hits: 27, hit_pct: 87.1, brier: 0.0832, as_of: '2026-11-18',
  bins: [[0, 20, 15, 10, 0], [60, 80, 4, 65, 50], [80, 100, 12, 90, 83.3]] };
const ideas = { status: 'ok', basis: 'approved shadow ideas', n: 32, hits: 20, hit_pct: 62.5, as_of: '2026-11-19' };
const live = { state: 'live', as_of: '2026-11-18', age_h: 50, limit_h: 336 };

test('the curve is drawn from the served bins only: one dot per bin at stated across and settled-yes up', () => {
  const svg = curveSvg(fc.bins);
  assert.equal((svg.match(/<circle/g) || []).length, 3);
  assert.match(svg, /cx="10\.0" cy="100\.0"/);
  assert.match(svg, /cx="65\.0" cy="50\.0"/);
  assert.match(svg, /cx="90\.0" cy="16\.7"/);
  assert.match(svg, /<title>80-100% stated: 12 forecasts, mean 90\.0%, settled yes 83\.3%<\/title>/);
  assert.equal(curveSvg([]), '');
  assert.equal(curveSvg([[0, 20, 'x', 10, 0], null, [1, 2, 3]]), '');  // malformed bins draw nothing
  const small = [[0, 20, 15, 10, 0], [40, 60, 3, null, null]];  // a small bin is served as its count only
  assert.equal((curveSvg(small).match(/<circle/g) || []).length, 1);
  assert.equal(curveSvg([[40, 60, 3, null, null]]), '');
  const html = calibrationHtml({ calibration: { min: 30, forecasts: { ...fc, bins: small }, ideas } });
  assert.match(html, /<th scope="row">40-60% stated<\/th><td data-k="Forecasts">3<\/td><td data-k="Mean stated">too few<\/td><td data-k="Settled yes">too few<\/td>/);
  assert.doesNotMatch(svg, /style=/);
});

test('an ok block shows the hit rate with its counts, the Brier, the curve and its table', () => {
  const html = calibrationHtml({ calibration: { min: 30, forecasts: fc, ideas }, freshness: { forecasts: live, ideas: live } });
  assert.match(html, /<b>87\.1%<\/b> of <b>31<\/b> calls came true \(34 settled\), Brier <b>0\.083<\/b>\./);
  assert.match(html, /<b>62\.5%<\/b> of <b>32<\/b> scored ideas ended with a positive return after costs \(20 of 32\)\./);
  assert.match(html, /<th scope="row">60-80% stated<\/th><td data-k="Forecasts">4<\/td><td data-k="Mean stated">65\.0%<\/td><td data-k="Settled yes">50\.0%<\/td>/);
  assert.equal((html.match(/class="fresh live"/g) || []).length, 2);
  assert.doesNotMatch(html, /\$|KX|style=/);
});

test('under the minimum each block is "too few to judge" with its count and no rate or curve; unread says so', () => {
  const html = calibrationHtml({ calibration: { min: 30, forecasts: { status: 'early', n: 3, basis: 'b' }, ideas: { status: 'early', n: 0 } } });
  assert.match(html, /Too few to judge: 3 of 30 settled forecasts\./);
  assert.match(html, /Too few to judge: 0 of 30 scored ideas\./);
  assert.doesNotMatch(html, /<svg|%<\/b>|Brier/);
  const down = calibrationHtml({ calibration: { min: 30, forecasts: { status: 'unavailable' }, ideas: null } });
  assert.match(down, /The forecast record is unavailable right now\./);
  assert.match(down, /The idea record is unavailable right now\./);
  assert.equal(calibrationHtml({ status: 'unavailable' }), '');
});
