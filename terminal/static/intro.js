// The home page: one fetch of /api/public/record, rendered as a string, a sparkline of the served curve under the first
// line. Percent only, always "paper". The record's own page (/record) has the chart and every figure.
import { freshTag, isLive } from './site-shell.js';

const MIN = 20;
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const signed = (v, d = 2) => `${v < 0 ? '−' : v > 0 ? '+' : ''}${Math.abs(v).toFixed(d)}%`;
const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');

export function sparkline(curve) {
  const rows = (Array.isArray(curve) ? curve : []).filter((r) => Array.isArray(r) && isNum(r[1]));
  if (rows.length < 2) return '';
  const w = 600, h = 120, lo = Math.min(0, ...rows.map((r) => r[1])), hi = Math.max(0, ...rows.map((r) => r[1])), span = hi - lo || 1;
  const y = (v) => (h - 4 - ((v - lo) / span) * (h - 8)).toFixed(1);
  const d = rows.map((r, i) => `${i ? 'L' : 'M'}${((i / (rows.length - 1)) * w).toFixed(1)} ${y(r[1])}`).join('');
  const label = `Paper return since the first session, ${rows.length} sessions`;
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(label)}"><line class="zero" x1="0" x2="${w}" y1="${y(0)}" y2="${y(0)}"/><path d="${d}"/></svg>`;
}

const win = (stamp, body) => `<h2 id="record-title" class="sr">The paper record</h2><div class="win"><div class="win-bar"><span class="win-title">Paper record</span>${stamp}</div><div class="win-body">${body}</div></div>`;

export function render(r) {
  const rec = r && typeof r === 'object' ? r : {};
  if (rec.status === 'ok' && isNum(rec.total_return_pct) && isNum(rec.max_drawdown_pct) && isNum(rec.sessions) && Array.isArray(rec.curve)) {
    const answer = `Paper sleeves, equal-weighted: <b class="${cls(rec.total_return_pct)}">${signed(rec.total_return_pct)}</b> over <b>${rec.sessions}</b> sessions, worst drawdown <b class="down">${signed(rec.max_drawdown_pct)}</b>.`;
    const f = (rec.freshness || {}).record;  // #3349: the served state; past its limit, its age and no "Updated"
    const stamp = `<dl class="stamp"><dt class="sr">Freshness</dt><dd>${freshTag(f)}</dd><dt>${isLive(f) ? 'Updated' : 'Last data'}</dt><dd>${escapeHtml(rec.as_of || '')}</dd></dl>`;
    return win(stamp, `<p class="answer">${answer}</p>${sparkline(rec.curve)}
<p class="asof">Paper account, percent only. ${escapeHtml(String(rec.basis || '').replace(/^./, (c) => c.toUpperCase()))}. Not the broker account's equity, not a forecast.</p><a class="more" href="/record">Open the full record</a>`);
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
  return win(`<span class="stamp">${freshTag(null)}</span>`, '<p class="note">The live paper record is unavailable right now. The method page is how every idea is handled.</p>');
}

async function boot() {
  const el = document.getElementById('record');
  let rec = { status: 'unavailable' };
  try {
    const res = await fetch('/api/public/record', { headers: { Accept: 'application/json' } });
    if (res.ok) rec = await res.json();
  } catch (e) { /* the unavailable view says so */ }
  el.innerHTML = render(rec);
}

if (typeof document !== 'undefined') boot();
