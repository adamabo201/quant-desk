import test from 'node:test';
import assert from 'node:assert/strict';
import { render, joinRows, windowRows, readout, tableHtml, firstLine, signed, verifyLine, coneRows, liveMark } from './site-record.js';

const dates = Array.from({ length: 40 }, (_, i) => new Date(Date.UTC(2026, 9, 1 + i)).toISOString().slice(0, 10));
const ok = {
  status: 'ok', label: 'paper', basis: 'equal-weighted', sessions: 40, total_return_pct: 3.21, max_drawdown_pct: -1.5, up_days: 25, down_days: 15,
  best_day_pct: 0.9, worst_day_pct: -0.8, as_of: dates[39], freshness: { record: { state: 'live', as_of: dates[39], age_h: 5, limit_h: 96 } },
  series: dates.map((d, i) => [d, i % 3 ? 0.3 : -0.2]), curve: dates.map((d, i) => [d, i * 0.08]), drawdown: dates.map((d, i) => [d, i % 3 ? 0 : -0.5]),
};

test('the first line says paper, the return, the sessions, the drawdown and the update date', () => {
  const html = render(ok);
  assert.match(html, /Paper, equal-weighted: <b class="up">\+3\.21%<\/b> over <b>40<\/b> sessions, worst drawdown <b class="down">−1\.50%<\/b>\. Updated 2026-11-09\./);
  assert.match(html, /Best day<\/dt><dd class="up">\+0\.90%/);
  assert.match(html, /Worst day<\/dt><dd class="down">−0\.80%/);
  assert.match(html, /Show as table/);
  assert.match(html, /data-range="1M"[^>]*aria-pressed="false"/);
  assert.match(html, /data-range="All"[^>]*aria-pressed="true"/);
  assert.doesNotMatch(html, /\$/);
});

test('the readout for a date joins the served curve, day return and drawdown', () => {
  const rows = joinRows(ok);
  assert.equal(rows.length, 40);
  const html = readout(rows[4]);
  assert.match(html, /2026-10-05/);
  assert.match(html, /Paper since start<\/span> <b class="up">\+0\.32%/);
  assert.match(html, /Day<\/span> <b class="up">\+0\.30%/);
  assert.match(html, /Below peak<\/span> <b class="">0\.00%/);
  assert.equal(readout(null), '');
});

test('a range keeps the newest rows by calendar days and All keeps everything', () => {
  const rows = joinRows(ok);
  assert.equal(windowRows(rows, 31).length, 32);
  assert.equal(windowRows(rows, Infinity).length, 40);
  assert.equal(windowRows([], 31).length, 0);
});

test('the table lists every row newest first with signed percents', () => {
  const html = tableHtml(joinRows(ok));
  assert.equal((html.match(/<tr><th scope="row">/g) || []).length, 40);
  assert.ok(html.indexOf(dates[39]) < html.indexOf(dates[0]));
  assert.match(html, /−0\.50%/);
});

test('fewer than 20 sessions says too early and draws no chart', () => {
  const html = render({ status: 'early', sessions: 7 });
  assert.match(html, /Too early/);
  assert.match(html, /7 \/ 20/);
  assert.doesNotMatch(html, /id="chart"/);
  assert.doesNotMatch(html, /Show as table/);
});

test('an unavailable or malformed record says so and shows no number', () => {
  for (const bad of [null, {}, { status: 'unavailable' }, { status: 'ok' }]) {
    const html = render(bad);
    assert.match(html, /unavailable/);
    assert.doesNotMatch(html, /id="chart"|%/);
  }
  assert.equal(signed(0), '0.00%');
  assert.match(firstLine(ok), /Paper/);
});

import { monthsGrid, monthReadout, step } from './site-record.js';
const months = [['2025-12', -2.4, 21], ['2026-01', 0.4, 20], ['2026-02', 3.1, 19], ['2026-03', 9.8, 22]];

test('the months grid has one button per served month, red and green for the sign, one step per 1%', () => {
  const html = monthsGrid(months);
  assert.equal((html.match(/<button/g) || []).length, 4);
  assert.match(html, /class="cell neg s2" data-ym="2025-12"[^>]*><span class="mn">Dec<\/span>−2\.4%/);
  assert.match(html, /class="cell pos s0" data-ym="2026-01"/);
  assert.match(html, /class="cell pos s3" data-ym="2026-02"/);
  assert.match(html, /class="cell pos s5" data-ym="2026-03"/);  // capped at five steps
  assert.ok(html.indexOf('<th scope="row">2026') < html.indexOf('<th scope="row">2025'));  // newest year first
  assert.equal(step(0.99), 0);
  assert.equal(step(-4.2), 4);
  assert.equal(monthsGrid([]), '');
  assert.equal(monthsGrid(null), '');
});

test('a tapped month reads its paper return and sessions', () => {
  const html = monthReadout(months[0]);
  assert.match(html, /Dec 2025/);
  assert.match(html, /−2\.40%/);
  assert.match(html, /Sessions<\/span> <b>21<\/b>/);
  assert.match(monthReadout(null), /Tap a month/);
});

test('with cash the legend, the readout and the table carry T-bills; without it they carry none', () => {
  const withCash = { ...ok, cash: dates.map((d, i) => [d, i * 0.01]), months };
  const html = render(withCash);
  assert.match(html, /3-month T-bills, source FRED/);
  assert.match(tableHtml(joinRows(withCash)), /<th scope="col">T-bills<\/th>/);
  assert.match(readout(joinRows(withCash)[10]), /T-bills<\/span> <b class="up">\+0\.10%/);
  assert.match(html, /Month by month/);
  for (const noCash of [ok, { ...ok, cash: null }]) {
    assert.doesNotMatch(render(noCash), /T-bills/);
    assert.doesNotMatch(readout(joinRows(noCash)[10]), /T-bills/);
    assert.doesNotMatch(tableHtml(joinRows(noCash)), /T-bills/);
  }
});

import { dollars } from './site-record.js';

test('per $10,000 of paper shows only from served rows, as whole dollars, in the readout and the table', () => {
  const withPaper = { ...ok, per10k: dates.map((d, i) => [d, 10000 + i * 8]), cash: dates.map((d, i) => [d, i * 0.01]), cash_per10k: dates.map((d, i) => [d, 10000 + i]) };
  const rows = joinRows(withPaper);
  const html = readout(rows[10]);
  assert.match(html, /\$10,000 of paper became<\/span> <b>\$10,080<\/b>/);
  assert.match(html, /in T-bills<\/span> <b>\$10,010<\/b>/);
  assert.match(tableHtml(rows), /<th scope="col">Per \$10,000<\/th>/);
  assert.match(tableHtml(rows), /<td data-k="Per \$10,000">\$10,312<\/td>/);
  assert.equal(dollars(9999.6), '$10,000');
  // nothing served, nothing shown: no dollar sign anywhere
  const bare = joinRows(ok);
  assert.doesNotMatch(readout(bare[10]) + tableHtml(bare) + render(ok), /\$/);
});

import { chartOptions } from './site-record.js';
import { readFileSync } from 'node:fs';

test('the chart pins its locale, so a browser with an invalid locale tag still paints it', () => {
  const o = chartOptions({ text: '#fff', line: '#111', font: 'monospace' });
  assert.equal(o.localization.locale, 'en-US');
  assert.equal(o.autoSize, true);
});

test('no public page or rendered view sets an inline style: the CSP is style-src self', () => {
  for (const f of ['record.html', 'strategies.html', 'method.html', 'about.html', 'intro.html']) {
    assert.doesNotMatch(readFileSync(new URL(f, import.meta.url), 'utf8'), /\sstyle=/, f);
  }
  assert.doesNotMatch(render(ok) + render({ ...ok, months }), /\sstyle=/);
});

import { drawdownsTable, sharpeHtml, stocksHtml, ratio } from './site-record.js';

test('the worst drawdowns list depth, peak, trough, recovery or "not yet" and sessions, as served', () => {
  const rows = [{ peak: '2026-10-05', trough: '2026-10-09', recovery: null, depth_pct: -6.25, sessions: 12 },
    { peak: '2026-09-01', trough: '2026-09-03', recovery: '2026-09-10', depth_pct: -2.5, sessions: 7 }];
  const html = drawdownsTable(rows);
  assert.equal((html.match(/<tr><td class="down c-depth"/g) || []).length, 2);
  assert.match(html, /−6\.25%<\/td><th scope="row" class="c-peak" data-k="Peak">2026-10-05<\/th><td class="c-trough" data-k="Trough">2026-10-09<\/td><td class="c-rec" data-k="Recovered"><span class="open">not yet<\/span><\/td><td class="c-len" data-k="Sessions">12<\/td>/);
  assert.match(html, />2026-09-10<\/td><td class="c-len" data-k="Sessions">7<\/td>/);
  assert.ok(html.indexOf('−6.25%') < html.indexOf('−2.50%'));  // served order kept: deepest first
  assert.equal(drawdownsTable([]), '');
  assert.equal(drawdownsTable(null), '');
  assert.match(render({ ...ok, drawdowns: rows }), /Worst drawdowns/);
});

test('the rolling Sharpe says too early with N of 126 until the window is full, then its latest, chart and table', () => {
  const early = sharpeHtml({ status: 'early', window: 126, sessions: 40, per_year: null, latest: null, series: null });
  assert.match(early, /Too early: 40 of 126 sessions\./);
  assert.doesNotMatch(early, /sharpe-chart|Show as table/);
  assert.match(sharpeHtml(undefined), /Too early: 0 of 126 sessions/);
  const full = sharpeHtml({ status: 'ok', window: 126, sessions: 130, per_year: 252, latest: -0.42, series: [['2026-11-19', 0.31], ['2026-11-20', -0.42]] });
  assert.match(full, /Latest<\/span> <b>−0\.42<\/b>/);
  assert.match(full, /id="sharpe-chart"/);
  assert.match(full, /<th scope="row">2026-11-20<\/th><td data-k="Sharpe">−0\.42<\/td>/);
  assert.ok(full.indexOf('2026-11-20</th>') < full.indexOf('2026-11-19</th>'));  // table newest first
  assert.match(full, /square root of 252/);
  assert.equal(ratio(0.5), '0.50');
  assert.equal(ratio(null), '–');
});

test('beta and correlation to US stocks show under the generic label, or say too early or unavailable', () => {
  const vs = { status: 'ok', label: 'US stocks', basis: 'daily paper return against a US large-cap stock index fund', sessions: 33, beta: 0.47, correlation: -0.12, as_of: '2026-11-20' };
  const html = stocksHtml(vs);
  assert.match(html, /Against US stocks/);
  assert.match(html, /Beta<\/dt><dd>0\.47<\/dd>/);
  assert.match(html, /Correlation<\/dt><dd>−0\.12<\/dd>/);
  assert.match(html, /Sessions<\/dt><dd>33<\/dd>/);
  assert.match(html, /Daily paper return against/);
  assert.doesNotMatch(html, /SPY|%/);
  assert.match(stocksHtml({ ...vs, status: 'early', sessions: 9, beta: null, correlation: null }), /Too early: 9 of 20 shared sessions/);
  for (const bad of [{ status: 'unavailable' }, null, { status: 'ok', beta: null }]) assert.match(stocksHtml(bad), /unavailable right now/);
  assert.doesNotMatch(render({ ...ok, vs_stocks: vs, rolling_sharpe: { status: 'early', sessions: 40 } }), /\sstyle=/);
});

test('the verification line always says paper/demo and the last clean day as served, never "verified" alone (#3263)', () => {
  const basis = "the stock paper account's cash and every position against the broker's own paper record";
  const html = render({ ...ok, reconciliation: { status: 'ok', last_clean_day: '2026-11-20', basis } });
  assert.match(html, /<p class="verify"><span class="tag">Paper\/demo<\/span> Stock paper account reconciled with the broker's paper record: last clean day <b>2026-11-20<\/b>\.<\/p>/);
  assert.match(html, /Reconciliation: the stock paper account&#39;s cash/);
  assert.match(verifyLine({ status: 'none', last_clean_day: null }), /Paper\/demo<\/span> Stock paper account not yet reconciled clean/);
  for (const bad of [undefined, null, {}, { status: 'unavailable' }, { status: 'ok', last_clean_day: null }]) {
    const line = verifyLine(bad);
    assert.match(line, /Paper\/demo<\/span> The reconciliation record is unavailable right now\./);
    assert.doesNotMatch(line, /clean day/);
  }
  for (const v of [{ status: 'ok', last_clean_day: '2026-11-20' }, { status: 'none' }, {}]) {
    assert.doesNotMatch(verifyLine(v), /verified/i);
  }
  assert.match(render(ok), /The reconciliation record is unavailable right now/);  // a record served without the block
});

test('the expected band joins by date, shows in the readout, table and legend, and its marker sits on the first curve date from live_from (#3262)', () => {
  const cone = dates.slice(10).map((d, i) => [d, -i * 0.2, -i * 0.1, i * 0.1, i * 0.2]);
  const rec = { ...ok, live_from: dates[10], cone, cone_basis: "the band is what the live sleeves' holdouts said to expect; not a forecast" };
  const rows = joinRows(rec);
  assert.equal(rows[9].band, null);
  assert.deepEqual(rows[12].band, { lo2: -0.4, lo1: -0.2, hi1: 0.2, hi2: 0.4 });
  assert.equal(liveMark(rec, rows), dates[10]);
  assert.equal(liveMark({ ...rec, live_from: '2026-10-10' }, rows.slice(11)), dates[11]);  // a band start between curve dates
  assert.match(readout(rows[12]), /Expected<\/span> <b>−0\.20% to \+0\.20%<\/b>/);
  assert.doesNotMatch(readout(rows[9]), /Expected/);
  const table = tableHtml(rows);
  assert.match(table, /Expected, 1 sd<\/th><th scope="col">Expected, 2 sd/);
  assert.match(table, /<td data-k="Expected, 2 sd">−0\.40% to \+0\.40%<\/td>/);
  const html = render(rec);
  assert.match(html, new RegExp(`Expected band from ${dates[10]}, 1 and 2 sd`));
  assert.match(html, /1 and 2 sd<\/span><\/p><p class="asof">The band is what the live sleeves&#39; holdouts said to expect; not a forecast\.<\/p>/);  // right under the legend
});

test('a missing or malformed cone draws no band, marker, legend entry, column or sentence', () => {
  for (const bad of [{}, { cone: null, live_from: null }, { cone: [], live_from: dates[3] }, { cone: [[dates[3], 1, 'x', 2, 3]], live_from: dates[3] }, { cone: [[dates[3], 1, 1, 2, 3]] }]) {
    const rec = { ...ok, ...bad, cone_basis: 'the band is what the live sleeves said' };
    const rows = joinRows(rec);
    assert.equal(liveMark(rec, rows), null);
    const html = render(rec);
    assert.doesNotMatch(html, /Expected band|The band is/);
    assert.doesNotMatch(tableHtml(rows.filter((r) => !r.band)), /Expected/);
  }
  assert.deepEqual(coneRows([[dates[0], 1, 2, 3, 4], [dates[1], 1, 2, 3], 'x', null]), [[dates[0], 1, 2, 3, 4]]);
});

test('every cell of "Show as table" names its column, so the phone layout can label each figure', () => {
  const rec = { ...ok, cash: dates.map((d, i) => [d, i * 0.01]) };
  const html = tableHtml(joinRows(rec));
  const cells = html.match(/<td[^>]*>/g);
  assert.ok(cells.length > 0);
  for (const td of cells) assert.match(td, /data-k="[^"]+"/);
  const heads = [...html.matchAll(/<th scope="col">([^<]+)<\/th>/g)].map((m) => m[1]).slice(1);
  const keys = [...new Set([...html.matchAll(/data-k="([^"]+)"/g)].map((m) => m[1]))];
  assert.deepEqual(keys, heads);  // the labels are the column headers, in order
});

// #3349: every public figure carries its served freshness; past the limit it shows its age and no "Updated".
test('a live record says Updated and LIVE; a delayed or updating one shows its age and never "Updated"', () => {
  const live = render(ok);
  assert.match(live, /<span class="fresh live" title="Data freshness\. Limit 4 days\.">Live<\/span>/);
  assert.match(live, /<dt>Updated<\/dt><dd>2026-11-09<\/dd>/);
  for (const [state, words] of [['delayed', 'Delayed, 6 days old'], ['updating', 'Updating, 6 days old']]) {
    const html = render({ ...ok, freshness: { record: { state, as_of: dates[39], age_h: 150.4, limit_h: 96 } } });
    assert.match(html, new RegExp(`<span class="fresh ${state}"[^>]*>${words}</span>`));
    assert.match(html, new RegExp(`${words}: last data 2026-11-09\\.`));
    assert.match(html, /<dt>Last data<\/dt><dd>2026-11-09<\/dd>/);
    assert.doesNotMatch(html, /Updated/);
  }
  const hours = render({ ...ok, freshness: { record: { state: 'delayed', as_of: dates[39], age_h: 30.2, limit_h: 24 } } });
  assert.match(hours, />Delayed, 30 h old</);
});

test('a record with no served freshness, or an unknown state, is never called current', () => {
  for (const freshness of [undefined, {}, { record: { state: 'fresh' } }, { record: null }]) {
    const html = render({ ...ok, freshness });
    assert.match(html, /<span class="fresh unavailable"[^>]*>Unavailable<\/span>/);
    assert.doesNotMatch(html, /Updated/);
  }
  assert.match(render({ status: 'unavailable' }), /<span class="fresh unavailable"[^>]*>Unavailable<\/span>/);
});

test('the sub-figures carry their own served tags, and none when not served', () => {
  const tag = (state) => ({ state, as_of: '2026-11-20', age_h: state === 'live' ? 3 : 200, limit_h: 96 });
  const rec = { ...ok, cash: dates.map((d, i) => [d, i * 0.01]), reconciliation: { status: 'ok', last_clean_day: '2026-11-20', basis: 'b' },
    vs_stocks: { status: 'ok', label: 'US stocks', basis: 'b', sessions: 30, beta: 0.4, correlation: 0.5, as_of: '2026-11-20' },
    freshness: { ...ok.freshness, cash: tag('delayed'), reconciliation: tag('live'), vs_stocks: tag('updating') } };
  const html = render(rec);
  assert.match(html, /simple interest <span class="fresh delayed"[^>]*>Delayed, 8 days old<\/span>/);
  assert.match(html, /last clean day <b>2026-11-20<\/b>\. <span class="fresh live"/);
  assert.match(html, /Against US stocks<\/h2> <span class="fresh updating"[^>]*>Updating, 8 days old<\/span>/);
  const bare = render({ ...rec, freshness: ok.freshness });
  assert.equal((bare.match(/class="fresh /g) || []).length, 1);  // the record's own tag only
});
