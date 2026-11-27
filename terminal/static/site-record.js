// The public Record page (docs/product/public-site.md): the paper equity curve with a drawdown pane, a fixed readout
// line, ranges and "Show as table". One fetch of /api/public/record; every figure is served, this module only joins
// the served rows by date and windows them for display. Percent only, always "paper".
import { freshTag, freshWords, isLive } from './site-shell.js';

export const MIN = 20;
export const RANGES = [['1M', 31], ['3M', 92], ['All', Infinity]];
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
export const signed = (v, d = 2) => `${v < 0 ? '−' : v > 0 ? '+' : ''}${Math.abs(v).toFixed(d)}%`;
const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const pairs = (list) => (Array.isArray(list) ? list.filter((r) => Array.isArray(r) && typeof r[0] === 'string' && isNum(r[1])) : []);

// "Updated <date>." while the record is live; past its limit, its state and age and no "Updated" (#3349).
const tagIf = (f) => (f && typeof f === 'object' ? ` ${freshTag(f)}` : '');  // a sub-figure's tag only when served
const recordFresh = (rec) => (rec.freshness || {}).record;
export function dated(rec) {
  const day = escapeHtml(rec.as_of || '');
  return isLive(recordFresh(rec)) ? `Updated ${day}.` : `${escapeHtml(freshWords(recordFresh(rec)))}: last data ${day}.`;
}
const stamp = (rec) => `<dl class="stamp"><dt class="sr">Freshness</dt><dd>${freshTag(recordFresh(rec))}</dd><dt>${isLive(recordFresh(rec)) ? 'Updated' : 'Last data'}</dt><dd>${escapeHtml(rec.as_of || '')}</dd></dl>`;

export function firstLine(rec) {
  return `Paper, equal-weighted: <b class="${cls(rec.total_return_pct)}">${signed(rec.total_return_pct)}</b> over <b>${rec.sessions}</b> sessions, worst drawdown <b class="down">${signed(rec.max_drawdown_pct)}</b>. ${dated(rec)}`;
}

// The served expected band (#3262): [date, lo2, lo1, hi1, hi2] rows with every number present; none served is [].
export const coneRows = (list) => (Array.isArray(list) ? list.filter((r) => Array.isArray(r) && r.length === 5 && typeof r[0] === 'string' && r.slice(1).every(isNum)) : []);

// The served curve, day return, drawdown and band joined by date: [{date, cum, day, dd, ..., band}], oldest first;
// ``band`` is {lo2, lo1, hi1, hi2} or null.
export function joinRows(rec) {
  const day = new Map(pairs(rec.series)), dd = new Map(pairs(rec.drawdown)), cash = new Map(pairs(rec.cash));
  const paper = new Map(pairs(rec.per10k)), cashPaper = new Map(pairs(rec.cash_per10k));
  const band = new Map(coneRows(rec.cone).map(([d, lo2, lo1, hi1, hi2]) => [d, { lo2, lo1, hi1, hi2 }]));
  const get = (m, d) => (m.has(d) ? m.get(d) : null);
  return pairs(rec.curve).map(([date, cum]) => ({ date, cum, day: get(day, date), dd: get(dd, date), cash: get(cash, date), paper: get(paper, date), cashPaper: get(cashPaper, date), band: get(band, date) }));
}

// The first served curve date on or after the band's start: where the go-live marker sits; null without a band.
export function liveMark(rec, rows) {
  if (typeof rec.live_from !== 'string' || !coneRows(rec.cone).length) return null;
  const row = rows.find((r) => r.date >= rec.live_from);
  return row ? row.date : null;
}

// The newest rows within `days` calendar days of the last row (display only; no value is recomputed).
export function windowRows(rows, days) {
  if (!rows.length || !Number.isFinite(days)) return rows;
  const last = Date.parse(rows[rows.length - 1].date + 'T00:00:00Z');
  return rows.filter((r) => last - Date.parse(r.date + 'T00:00:00Z') <= days * 86400000);
}

// "Per $10,000 of paper": a served illustration of the percent curve (never the account's size), shown whole.
export const dollars = (v) => `$${Math.round(v).toLocaleString('en-US')}`;

export function readout(row) {
  if (!row) return '';
  const part = (label, v) => `<span><span class="k">${label}</span> <b class="${cls(v)}">${isNum(v) ? signed(v) : '–'}</b></span>`;
  const per = (label, v) => (isNum(v) ? `<span><span class="k">${label}</span> <b>${dollars(v)}</b></span>` : '');
  const band = row.band ? `<span><span class="k">Expected</span> <b>${signed(row.band.lo1)} to ${signed(row.band.hi1)}</b></span>` : '';
  return `<span class="d">${escapeHtml(row.date)}</span>${part('Paper since start', row.cum)}${per('$10,000 of paper became', row.paper)}${band}${part('Day', row.day)}${part('Below peak', row.dd)}${isNum(row.cash) ? part('T-bills', row.cash) : ''}${per('in T-bills', row.cashPaper)}`;
}

export function tableHtml(rows) {
  const cell = (v, k) => `<td class="${cls(v)}" data-k="${k}">${isNum(v) ? signed(v) : '–'}</td>`;
  const cash = rows.some((r) => isNum(r.cash)), paper = rows.some((r) => isNum(r.paper)), band = rows.some((r) => r.band);
  const money = (v) => `<td data-k="Per $10,000">${isNum(v) ? dollars(v) : '–'}</td>`;
  const range = (b, lo, hi, k) => `<td data-k="${k}">${b ? `${signed(b[lo])} to ${signed(b[hi])}` : '–'}</td>`;
  const body = rows.slice().reverse().map((r) => `<tr><th scope="row">${escapeHtml(r.date)}</th>${cell(r.cum, 'Since start')}${paper ? money(r.paper) : ''}${band ? range(r.band, 'lo1', 'hi1', 'Expected, 1 sd') + range(r.band, 'lo2', 'hi2', 'Expected, 2 sd') : ''}${cell(r.day, 'Day')}${cell(r.dd, 'Below peak')}${cash ? cell(r.cash, 'T-bills') : ''}</tr>`).join('');
  return `<table><caption class="sr">Paper record by session, newest first, percent</caption><thead><tr><th scope="col">Date</th><th scope="col">Since start</th>${paper ? '<th scope="col">Per $10,000</th>' : ''}${band ? '<th scope="col">Expected, 1 sd</th><th scope="col">Expected, 2 sd</th>' : ''}<th scope="col">Day</th><th scope="col">Below peak</th>${cash ? '<th scope="col">T-bills</th>' : ''}</tr></thead><tbody>${body}</tbody></table>`;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const monthRows = (list) => (Array.isArray(list) ? list.filter((r) => Array.isArray(r) && /^\d{4}-(0[1-9]|1[0-2])$/.test(r[0]) && isNum(r[1])) : []);

// One step of colour intensity per 1% of the served monthly return, at most five.
export const step = (pct) => Math.min(5, Math.floor(Math.abs(pct)));

export function monthReadout(row) {
  if (!row) return 'Tap a month for its paper return.';
  const [ym, pct, n] = row;
  const [y, m] = ym.split('-');
  return `<span class="d">${MONTHS[+m - 1]} ${y}</span><span><span class="k">Paper</span> <b class="${cls(pct)}">${signed(pct)}</b></span><span><span class="k">Sessions</span> <b>${isNum(n) ? n : '–'}</b></span>`;
}

// Months by years, red and green for the sign only; a month with no row is an empty cell.
export function monthsGrid(months) {
  const rows = monthRows(months);
  if (!rows.length) return '';
  const by = new Map(rows.map((r) => [r[0], r]));
  const years = [...new Set(rows.map((r) => r[0].slice(0, 4)))].sort().reverse();
  const head = `<tr><th scope="col"><span class="sr">Year</span></th>${MONTHS.map((m) => `<th scope="col">${m}</th>`).join('')}</tr>`;
  const body = years.map((y) => `<tr><th scope="row">${y}</th>${MONTHS.map((_, i) => {
    const key = `${y}-${String(i + 1).padStart(2, '0')}`, r = by.get(key);
    if (!r) return '<td class="none"></td>';
    const label = `${MONTHS[i]} ${y}, paper ${signed(r[1])}, ${r[2]} sessions`;
    return `<td><button type="button" class="cell ${r[1] < 0 ? 'neg' : 'pos'} s${step(r[1])}" data-ym="${key}" aria-label="${escapeHtml(label)}"><span class="mn">${MONTHS[i]}</span>${signed(r[1], 1)}</button></td>`;
  }).join('')}</tr>`).join('');
  return `<section class="months" aria-labelledby="months-title"><h2 id="months-title">Month by month</h2><p class="readout" id="month-readout" aria-live="polite">${monthReadout(null)}</p><div class="grid-wrap"><table class="grid"><thead>${head}</thead><tbody>${body}</tbody></table></div><p class="asof">Compounded paper return per calendar month; colour deepens one step per 1%.</p></section>`;
}

// A served ratio (Sharpe, beta, correlation) to two places, with a true minus sign; none served is a dash.
export const ratio = (v) => (isNum(v) ? `${v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}` : '–');

// The five worst drawdowns as served, deepest first; an open one recovers "not yet".
export function drawdownsTable(rows) {
  const list = Array.isArray(rows) ? rows.filter((r) => r && typeof r.peak === 'string' && typeof r.trough === 'string' && isNum(r.depth_pct)) : [];
  if (!list.length) return '';
  const body = list.map((r) => `<tr><td class="down c-depth" data-k="Depth">${signed(r.depth_pct)}</td><th scope="row" class="c-peak" data-k="Peak">${escapeHtml(r.peak)}</th><td class="c-trough" data-k="Trough">${escapeHtml(r.trough)}</td><td class="c-rec" data-k="Recovered">${typeof r.recovery === 'string' ? escapeHtml(r.recovery) : '<span class="open">not yet</span>'}</td><td class="c-len" data-k="Sessions">${isNum(r.sessions) ? r.sessions : '–'}</td></tr>`).join('');
  return `<section class="stats" aria-labelledby="dd-title"><h2 id="dd-title">Worst drawdowns</h2><div class="table-wrap"><table class="dd"><caption class="sr">The five deepest paper drawdowns, deepest first</caption><thead><tr><th scope="col">Depth</th><th scope="col">Peak</th><th scope="col">Trough</th><th scope="col">Recovered</th><th scope="col">Sessions</th></tr></thead><tbody>${body}</tbody></table></div><p class="asof">Peak to trough on the paper curve; sessions run from the peak to the recovery, or to today while it is open.</p></section>`;
}

// The served rolling Sharpe: the latest value, its line and its table once the window is full, else "too early".
export function sharpeHtml(s) {
  const sh = s && typeof s === 'object' ? s : {};
  const window = isNum(sh.window) ? sh.window : 126;
  const head = `<h2 id="sharpe-title">Rolling ${window}-session Sharpe</h2>`;
  const rows = pairs(sh.series);
  if (sh.status !== 'ok' || !rows.length) {
    const n = isNum(sh.sessions) ? Math.max(0, sh.sessions) : 0;
    return `<section class="stats" aria-labelledby="sharpe-title">${head}<p class="note">Too early: ${n} of ${window} sessions.</p></section>`;
  }
  const table = `<table><caption class="sr">Rolling Sharpe by session, newest first</caption><thead><tr><th scope="col">Date</th><th scope="col">Sharpe</th></tr></thead><tbody>${rows.slice().reverse().map(([d, v]) => `<tr><th scope="row">${escapeHtml(d)}</th><td data-k="Sharpe">${ratio(v)}</td></tr>`).join('')}</tbody></table>`;
  return `<section class="stats" aria-labelledby="sharpe-title">${head}<p class="readout"><span><span class="k">Latest</span> <b>${ratio(sh.latest)}</b></span><span class="k">${escapeHtml(rows[rows.length - 1][0])}</span></p>
<div id="sharpe-chart" class="chart small" role="img" aria-label="Rolling ${window}-session Sharpe ratio of the paper record"></div>
<details class="as-table"><summary>Show as table</summary><div class="table-wrap">${table}</div></details>
<p class="asof">Mean over standard deviation of the last ${window} daily paper returns, annualised by the square root of ${isNum(sh.per_year) ? sh.per_year : 252}; no risk-free rate taken off.</p></section>`;
}

// Beta and correlation to US stocks as served; "too early" under 20 shared sessions, "unavailable" when unread.
export function stocksHtml(v, f) {
  const vs = v && typeof v === 'object' ? v : {};
  const head = '<h2 id="stocks-title">Against US stocks</h2>';
  if (vs.status === 'ok' && isNum(vs.beta) && isNum(vs.correlation)) {
    return `<section class="stats" aria-labelledby="stocks-title"><div class="fresh-head">${head}${tagIf(f)}</div><dl class="tiles"><div><dt>Beta</dt><dd>${ratio(vs.beta)}</dd></div><div><dt>Correlation</dt><dd>${ratio(vs.correlation)}</dd></div><div><dt>Sessions</dt><dd>${isNum(vs.sessions) ? vs.sessions : '–'}</dd></div><div><dt>Through</dt><dd class="date">${escapeHtml(vs.as_of || '')}</dd></div></dl>
<p class="asof">${escapeHtml(String(vs.basis || '').replace(/^./, (c) => c.toUpperCase()))}. Beta 1 moves with US stocks; 0 moves apart from them.</p></section>`;
  }
  if (vs.status === 'early') {
    return `<section class="stats" aria-labelledby="stocks-title">${head}<p class="note">Too early: ${isNum(vs.sessions) ? Math.max(0, vs.sessions) : 0} of ${MIN} shared sessions.</p></section>`;
  }
  return `<section class="stats" aria-labelledby="stocks-title">${head}<p class="note">The US stocks comparison is unavailable right now.</p></section>`;
}

// The verification line (#3263): always "Paper/demo", then the newest clean settled day of the broker reconciliation as
// served; none yet, or an unread record, says so. Never "verified" on its own. What the check covers is in the footnote.
export function verifyLine(v, f) {
  const r = v && typeof v === 'object' ? v : {};
  const tag = r.status === 'ok' && typeof r.last_clean_day === 'string' ? tagIf(f) : '';
  const text = r.status === 'ok' && typeof r.last_clean_day === 'string'
    ? `Stock paper account reconciled with the broker's paper record: last clean day <b>${escapeHtml(r.last_clean_day)}</b>.`
    : r.status === 'none' ? "Stock paper account not yet reconciled clean with the broker's paper record." : 'The reconciliation record is unavailable right now.';
  return `<p class="verify"><span class="tag">Paper/demo</span> ${text}${tag}</p>`;
}

// The chart's legend: paper, the T-bills line when served, the expected band and its go-live date when served; then,
// right under it, the band's one plain sentence with "not a forecast" (served, #3262).
function legend(rows, mark, basis, cashFresh) {
  const cash = rows.some((r) => isNum(r.cash));
  if (!cash && !mark) return '';
  const note = mark && typeof basis === 'string' ? `<p class="asof">${escapeHtml(basis.replace(/^./, (c) => c.toUpperCase()))}.</p>` : '';
  const items = `<span><span class="sw"></span> Paper</span>${cash ? `<span><span class="sw cash"></span> 3-month T-bills, source FRED, simple interest${tagIf(cashFresh)}</span>` : ''}${mark ? `<span><span class="sw band"></span> Expected band from ${escapeHtml(mark)}, 1 and 2 sd</span>` : ''}`;
  return `<p class="legend">${items}</p>${note}`;
}

const win = (stamp, body) => `<h1 id="page-title" class="sr">Record</h1><div class="win"><div class="win-bar"><span class="win-title">Paper record</span>${stamp}</div><div class="win-body">${body}</div></div>`;

export function render(r) {
  const rec = r && typeof r === 'object' ? r : {};
  if (rec.status === 'ok' && isNum(rec.total_return_pct) && isNum(rec.max_drawdown_pct) && isNum(rec.sessions) && joinRows(rec).length) {
    const rows = joinRows(rec);
    const ranges = RANGES.map(([label], i) => `<button type="button" class="range" data-range="${label}" aria-pressed="${i === RANGES.length - 1}">${label}</button>`).join('');
    const stat = (label, v) => `<div><dt>${label}</dt><dd class="${cls(v)}">${isNum(v) ? signed(v) : '–'}</dd></div>`;
    const fr = rec.freshness || {};
    return win(stamp(rec), `<p class="answer">${firstLine(rec)}</p>
${verifyLine(rec.reconciliation, fr.reconciliation)}
<div class="chart-head"><div class="ranges" role="group" aria-label="Range">${ranges}</div></div>
<p class="readout" id="readout" aria-live="off">${readout(rows[rows.length - 1])}</p>
<div id="chart" class="chart" role="img" aria-label="Paper equity curve in percent since the first session, with the drawdown below it"></div>
${legend(rows, liveMark(rec, rows), rec.cone_basis, fr.cash)}
<dl class="tiles">${stat('Best day', rec.best_day_pct)}${stat('Worst day', rec.worst_day_pct)}<div><dt>Up days</dt><dd class="up">${isNum(rec.up_days) ? rec.up_days : 0}</dd></div><div><dt>Down days</dt><dd class="down">${isNum(rec.down_days) ? rec.down_days : 0}</dd></div></dl>
<details class="as-table"><summary>Show as table</summary><div id="table" class="table-wrap"></div></details>
${monthsGrid(rec.months)}
${drawdownsTable(rec.drawdowns)}
${sharpeHtml(rec.rolling_sharpe)}
${stocksHtml(rec.vs_stocks, fr.vs_stocks)}
<p class="asof">Paper account, percent only. ${escapeHtml(String(rec.basis || '').replace(/^./, (c) => c.toUpperCase()))}. Not the broker account's equity, not a forecast.${typeof (rec.reconciliation || {}).basis === 'string' ? ` Reconciliation: ${escapeHtml(rec.reconciliation.basis)}.` : ''}</p>`);
  }
  if (rec.status === 'early') {
    const n = isNum(rec.sessions) ? Math.max(0, rec.sessions) : 0;
    const pct = Math.min(100, (n / MIN) * 100).toFixed(1);
    return win('<span class="stamp">Building</span>', `<p class="answer">Too early to show a record: ${n} paper sessions so far, ${MIN} needed.</p>
<div class="meter"><svg class="track" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" aria-label="${n} of ${MIN} paper sessions"><rect class="fill" width="${pct}" height="8"/></svg>
<p class="meter-n">${n} / ${MIN}<span> sessions</span></p></div>
<div class="ghost">The curve appears at ${MIN} sessions.</div>
<p class="asof">A short record says little, so none is shown. Paper account, percent only.</p>`);
  }
  return win(`<span class="stamp">${freshTag(null)}</span>`, '<p class="note">The live paper record is unavailable right now. Try again in a minute.</p>');
}

const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// The chart's options. The locale is pinned: Lightweight Charts otherwise formats its axis labels with the browser's
// own locale, and a browser whose locale is not a valid language tag (headless Chromium on a POSIX shell reports
// "en-US@posix") makes it throw while painting, so the plot and axes stay blank.
export function chartOptions(c) {
  return {
    autoSize: true,
    layout: { background: { type: 'solid', color: 'transparent' }, textColor: c.text, fontFamily: c.font, fontSize: 12, panes: { separatorColor: c.line } },
    grid: { vertLines: { visible: false }, horzLines: { color: c.line } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
    crosshair: { mode: 0 }, localization: { locale: 'en-US', priceFormatter: (v) => signed(v, 1) },
  };
}

function drawChart(el, rows, onMove) {
  const LW = globalThis.LightweightCharts;
  const up = token('--up'), down = token('--down');
  const chart = LW.createChart(el, chartOptions({ text: token('--text-2'), line: token('--line'), font: token('--num') || 'monospace' }));
  const curve = chart.addSeries(LW.AreaSeries, { lineColor: up, topColor: up + '55', bottomColor: up + '00', lineWidth: 2, priceLineVisible: false, lastValueVisible: false }, 0);
  const dd = chart.addSeries(LW.AreaSeries, { lineColor: down, topColor: down + '00', bottomColor: down + '55', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, invertFilledArea: false }, 1);
  const cash = chart.addSeries(LW.LineSeries, { color: token('--muted'), lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }, 0);
  const edge = (style) => chart.addSeries(LW.LineSeries, { color: token('--cyan'), lineWidth: 1, lineStyle: style, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }, 0);
  const band = { lo2: edge(1), lo1: edge(2), hi1: edge(2), hi2: edge(1) };  // 2 sd dotted, 1 sd dashed
  const panes = chart.panes();
  if (panes[1]) panes[1].setStretchFactor(0.3);
  chart.subscribeCrosshairMove((p) => onMove(p.time ? String(p.time) : null));
  return { chart, curve, dd, cash, band };
}

// The rolling Sharpe line (one pane, the same pinned options; the ratio carries a minus sign only, never a plus, like the table).
function drawSharpe(el, rows) {
  const LW = globalThis.LightweightCharts;
  const chart = LW.createChart(el, { ...chartOptions({ text: token('--text-2'), line: token('--line'), font: token('--num') || 'monospace' }), localization: { locale: 'en-US', priceFormatter: ratio } });
  const line = chart.addSeries(LW.LineSeries, { color: token('--cyan'), lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
  line.setData(rows.map(([time, value]) => ({ time, value })));
  line.createPriceLine({ price: 0, color: token('--line-2'), lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  chart.timeScale().fitContent();
}

export async function boot(doc = document) {
  const host = doc.getElementById('record');
  let rec = { status: 'unavailable' };
  try {
    const res = await fetch('/api/public/record', { headers: { Accept: 'application/json' } });
    if (res.ok) rec = await res.json();
  } catch (e) { /* the unavailable view says so */ }
  host.innerHTML = render(rec);
  const el = doc.getElementById('chart');
  if (!el) return;
  const all = joinRows(rec), byDate = new Map(all.map((r) => [r.date, r]));
  const out = doc.getElementById('readout'), tbl = doc.getElementById('table');
  const mark = liveMark(rec, all);
  let view = all, c = null, marks = null;
  const show = (row) => { out.innerHTML = readout(row || view[view.length - 1]); };
  const apply = (days) => {
    view = windowRows(all, days);
    c.curve.setData(view.map((r) => ({ time: r.date, value: r.cum })));
    c.cash.setData(view.filter((r) => isNum(r.cash)).map((r) => ({ time: r.date, value: r.cash })));
    c.dd.setData(view.filter((r) => isNum(r.dd)).map((r) => ({ time: r.date, value: r.dd })));
    for (const k of ['lo2', 'lo1', 'hi1', 'hi2']) c.band[k].setData(view.filter((r) => r.band).map((r) => ({ time: r.date, value: r.band[k] })));
    if (marks) marks.setMarkers(mark && view.some((r) => r.date === mark) ? [{ time: mark, position: 'belowBar', shape: 'arrowUp', color: token('--cyan'), text: 'Band starts' }] : []);
    c.chart.timeScale().fitContent();
    tbl.innerHTML = tableHtml(view);
    show();
  };
  const months = new Map(monthRows(rec.months).map((r) => [r[0], r]));
  const mout = doc.getElementById('month-readout');
  doc.querySelectorAll('.cell').forEach((b) => {
    const set = () => { mout.innerHTML = monthReadout(months.get(b.dataset.ym)); };
    ['mouseenter', 'focus', 'click'].forEach((ev) => b.addEventListener(ev, set));
  });
  const sharpeEl = doc.getElementById('sharpe-chart');
  if (sharpeEl && globalThis.LightweightCharts) drawSharpe(sharpeEl, pairs(rec.rolling_sharpe.series));
  else if (sharpeEl) sharpeEl.hidden = true;
  if (globalThis.LightweightCharts) {
    c = drawChart(el, all, (t) => show(t ? byDate.get(t) : null));
    if (globalThis.LightweightCharts.createSeriesMarkers) marks = globalThis.LightweightCharts.createSeriesMarkers(c.curve, []);
    el.addEventListener('mouseleave', () => show());
    apply(Infinity);
  } else {
    el.hidden = true;
    tbl.innerHTML = tableHtml(all);
    doc.querySelector('.as-table').open = true;
  }
  doc.querySelectorAll('.range').forEach((b) => b.addEventListener('click', () => {
    if (!c) return;
    doc.querySelectorAll('.range').forEach((o) => o.setAttribute('aria-pressed', String(o === b)));
    apply(RANGES.find(([l]) => l === b.dataset.range)[1]);
  }));
}

if (typeof document !== 'undefined' && document.getElementById('record')) boot();
