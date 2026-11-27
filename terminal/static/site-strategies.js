// The public Strategies page: how many ideas were tested and how many survived. One fetch of /api/public/record,
// verdict counts only (no names, no rules). Every count is served; this module draws bars and reads them out.
import { freshTag, isLive } from './site-shell.js';

const isNum = (v) => Number.isFinite(v) && typeof v === 'number';
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// [key, label, kind]: the bars, in the order the funnel tells it.
export const ROWS = [['tested', 'Tested', ''], ['fail', 'Failed', 'lost'], ['incubate', 'Incubating', ''], ['pass', 'Passed', 'won'], ['developed', 'Developed', 'idle'], ['not_run', 'Not run', 'idle']];

export const firstLine = (f) => `${f.tested} ideas tested: ${f.fail} failed, ${f.incubate} incubating, ${f.pass} passed.`;

export function readout(f, key) {
  const row = ROWS.find((r) => r[0] === key);
  if (!row || !isNum(f[key])) return 'Tap a bar for its count.';
  const tail = key === 'tested' ? 'ideas reached their one look at unseen data' : ['developed', 'not_run'].includes(key) ? 'ideas not yet counted as tested' : `of ${f.tested} tested`;
  return `<span class="d">${row[1]}</span><span><b>${f[key]}</b> <span class="k">${tail}</span></span>`;
}

export function bars(f) {
  const top = Math.max(1, ...ROWS.map(([k]) => f[k]).filter(isNum));
  return ROWS.filter(([k]) => isNum(f[k])).map(([k, label, kind]) => `<li class="${kind}"><button type="button" class="bar-row" data-key="${k}" aria-label="${label}: ${f[k]}"><span class="lab">${label}</span><svg viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true"><rect x="0" y="0" width="${((f[k] / top) * 100).toFixed(1)}" height="10" rx="2"/></svg><span class="n">${f[k]}</span></button></li>`).join('');
}

const win = (body, stamp = '') => `<h1 id="page-title" class="sr">Strategies</h1><div class="win"><div class="win-bar"><span class="win-title">Ideas by verdict</span>${stamp}</div><div class="win-body">${body}</div></div>`;

// The leaderboard's freshness as served (#3349): the state, and the date the counts were built.
const escapeDay = (f) => (f && typeof f.as_of === 'string' ? escapeHtml(f.as_of) : '');
export const stamp = (f) => `<dl class="stamp"><dt class="sr">Freshness</dt><dd>${freshTag(f)}</dd>${escapeDay(f) ? `<dt>${isLive(f) ? 'Updated' : 'Last data'}</dt><dd>${escapeDay(f)}</dd>` : ''}</dl>`;

export function render(r) {
  const rec = r && typeof r === 'object' ? r : {};
  const f = rec.funnel;
  if (f && isNum(f.tested) && f.tested > 0 && isNum(f.fail) && isNum(f.incubate) && isNum(f.pass)) {
    return win(`<p class="answer">${firstLine(f)}</p>
<p class="readout" id="bar-readout" aria-live="polite">${readout(f, null)}</p>
<ul class="funnel-bars">${bars(f)}</ul>
<p class="asof">Why most fail: an idea has to beat its own written rules on data it has never seen, after costs, and most cannot. Counts of every idea that was written down; names and rules stay private.</p>`, stamp((rec.freshness || {}).funnel));
  }
  return win('<p class="note">The idea counts are unavailable right now. Try again in a minute.</p>', stamp(null));
}

// The AI's calls, scored (#3355): hit rates and the forecasts' calibration curve, every figure served with its count.
// Under the served minimum a block says "too few to judge" and how many; the page divides nothing and only places the
// served bins on a 0-100 square (stated % across, settled-yes % up).
const pct1 = (v) => `${v.toFixed(1)}%`;
const sentence = (s) => escapeHtml(String(s || '').replace(/^./, (c) => c.toUpperCase()));
const few = (n, min, what) => `<p class="note">Too few to judge: ${isNum(n) ? Math.max(0, n) : 0} of ${min} ${what}.</p>`;

// A served bin: [lo, hi, n, stated, rate]; a small bin comes with null percents (its count only) and draws no dot.
const binRows = (bins) => (Array.isArray(bins) ? bins : []).filter((b) => Array.isArray(b) && b.length === 5 && b.slice(0, 3).every(isNum) && b.slice(3).every((x) => x === null || isNum(x)));
const drawn = (bins) => binRows(bins).filter((b) => isNum(b[3]) && isNum(b[4]));

export function curveSvg(bins) {
  const rows = drawn(bins);
  if (!rows.length) return '';
  const dots = rows.map(([lo, hi, n, stated, rate]) => `<circle class="pt" cx="${stated.toFixed(1)}" cy="${(100 - rate).toFixed(1)}" r="2.6"><title>${lo}-${hi}% stated: ${n} forecasts, mean ${pct1(stated)}, settled yes ${pct1(rate)}</title></circle>`).join('');
  return `<svg class="calib-curve" viewBox="-20 -4 124 122" role="img" aria-label="Calibration: mean stated probability against how often it settled yes, ${rows.length} bins">
<rect class="frame" x="0" y="0" width="100" height="100"/><line class="diag" x1="0" y1="100" x2="100" y2="0"/>
<path class="line" d="${rows.map(([, , , stated, rate], i) => `${i ? 'L' : 'M'}${stated.toFixed(1)} ${(100 - rate).toFixed(1)}`).join('')}"/>${dots}
<text x="0" y="110">0%</text><text x="100" y="110" text-anchor="end">100%</text><text x="50" y="116" text-anchor="middle">stated</text><text x="3" y="8">settled yes</text><text x="-3" y="4" text-anchor="end">100%</text><text x="-3" y="100" text-anchor="end">0%</text></svg>`;
}

export function curveTable(bins) {
  const cell = (v) => (isNum(v) ? pct1(v) : 'too few');
  const body = binRows(bins).map(([lo, hi, n, stated, rate]) => `<tr><th scope="row">${lo}-${hi}% stated</th><td data-k="Forecasts">${n}</td><td data-k="Mean stated">${cell(stated)}</td><td data-k="Settled yes">${cell(rate)}</td></tr>`).join('');
  return `<table><caption class="sr">Calibration bins</caption><thead><tr><th scope="col">Bin</th><th scope="col">Forecasts</th><th scope="col">Mean stated</th><th scope="col">Settled yes</th></tr></thead><tbody>${body}</tbody></table>`;
}

export function forecastsHtml(f, min, fresh) {
  const b = f && typeof f === 'object' ? f : {};
  const head = `<div class="fresh-head"><h2 id="fc-title">AI forecasts</h2>${freshTag(fresh)}</div>`;
  const foot = b.basis ? `<p class="asof">${sentence(b.basis)}. Aggregate only.</p>` : '';
  if (b.status === 'ok' && isNum(b.hit_pct) && isNum(b.calls) && isNum(b.n) && isNum(b.brier)) {
    return `<section class="stats calib" aria-labelledby="fc-title">${head}
<p class="answer small"><b>${pct1(b.hit_pct)}</b> of <b>${b.calls}</b> calls came true (${b.n} settled), Brier <b>${b.brier.toFixed(3)}</b>.</p>
${curveSvg(b.bins)}
<p class="asof">Dots on the dashed line mean a stated 70% came true about 70% of the time. Each dot is one bin; its count is in the table, and a bin with too few forecasts shows its count only.</p>
<details class="as-table"><summary>Show as table</summary><div class="table-wrap">${curveTable(b.bins)}</div></details>${foot}</section>`;
  }
  if (b.status === 'early') return `<section class="stats calib" aria-labelledby="fc-title">${head}${few(b.n, min, 'settled forecasts')}${foot}</section>`;
  return `<section class="stats calib" aria-labelledby="fc-title">${head}<p class="note">The forecast record is unavailable right now.</p></section>`;
}

export function ideasHtml(i, min, fresh) {
  const b = i && typeof i === 'object' ? i : {};
  const head = `<div class="fresh-head"><h2 id="id-title">AI trade ideas, in shadow</h2>${freshTag(fresh)}</div>`;
  const foot = b.basis ? `<p class="asof">${sentence(b.basis)}. Aggregate only.</p>` : '';
  if (b.status === 'ok' && isNum(b.hit_pct) && isNum(b.n) && isNum(b.hits)) {
    return `<section class="stats calib" aria-labelledby="id-title">${head}<p class="answer small"><b>${pct1(b.hit_pct)}</b> of <b>${b.n}</b> scored ideas ended with a positive return after costs (${b.hits} of ${b.n}).</p>${foot}</section>`;
  }
  if (b.status === 'early') return `<section class="stats calib" aria-labelledby="id-title">${head}${few(b.n, min, 'scored ideas')}${foot}</section>`;
  return `<section class="stats calib" aria-labelledby="id-title">${head}<p class="note">The idea record is unavailable right now.</p></section>`;
}

export function calibrationHtml(rec) {
  const cal = rec && typeof rec === 'object' && rec.calibration && typeof rec.calibration === 'object' ? rec.calibration : null;
  if (!cal) return '';
  const min = isNum(cal.min) ? cal.min : 30, fr = rec.freshness || {};
  return `<div class="win"><div class="win-bar"><span class="win-title">The AI's calls, scored</span></div><div class="win-body">${forecastsHtml(cal.forecasts, min, fr.forecasts)}${ideasHtml(cal.ideas, min, fr.ideas)}</div></div>`;
}

async function boot(doc = document) {
  const host = doc.getElementById('strategies');
  let rec = { status: 'unavailable' };
  try {
    const res = await fetch('/api/public/record', { headers: { Accept: 'application/json' } });
    if (res.ok) rec = await res.json();
  } catch (e) { /* the unavailable view says so */ }
  host.innerHTML = render(rec) + calibrationHtml(rec);
  const out = doc.getElementById('bar-readout');
  if (!out) return;
  doc.querySelectorAll('.bar-row').forEach((b) => ['mouseenter', 'focus', 'click'].forEach((ev) => b.addEventListener(ev, () => { out.innerHTML = readout(rec.funnel, b.dataset.key); })));
}

if (typeof document !== 'undefined' && document.getElementById('strategies')) boot();
