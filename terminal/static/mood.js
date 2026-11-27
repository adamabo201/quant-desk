// Market mood (served as market_read.mood by the intelligence job): one plain-English line that glosses the regime score,
// and what it means for what we hold. It is not a second verdict: the one verdict is the regime score and label, and
// every input behind it, with the mood's own readings, is one table (v2-markets.js marketState).
import * as M from './v2-model.js';

const {esc, finite} = M;
const STANCE = {risk_on: 'Risk-on', neutral: 'Neutral', risk_off: 'Risk-off'};
const list = v => Array.isArray(v) ? v.filter(x => x && typeof x === 'object') : [];

// The headline can open by restating a stance ("Risk-off: rates up…"); the regime label is the verdict, so that lead drops.
const plainHeadline = h => { const t = h.replace(/^\s*(risk[- ]on|risk[- ]off|neutral)\s*[:—–-]\s*/i, ''); return t ? t[0].toUpperCase() + t.slice(1) : h; };
export function moodModel(read) {
  const m = read?.mood;
  if (!m || typeof m !== 'object') return null;
  const stance = STANCE[m.stance] ? m.stance : null;
  return {headline: typeof m.headline === 'string' ? plainHeadline(m.headline) : null, stance,
    drivers: list(m.drivers).slice(0, 5), forUs: list(m.for_us).slice(0, 3), at: m.at || null,
    sources: Array.isArray(m.sources) ? m.sources.map(s => typeof s === 'string' ? s : s?.name).filter(s => typeof s === 'string') : [], provenance: m.provenance || null,
    trend: read?.regime?.label || null};
}

// The mood as a gloss under the market state: its headline in one line and who wrote it. What it means for what we hold is the page's book line.
export function moodGloss(read) {
  const m = moodModel(read);
  if (!read) return {lead: '', src: ''};
  if (!m) return {lead: '<p class="v-empty">Mood not served yet: <code>market_read.mood</code></p>', src: ''};
  const stamp = m.at && Number.isFinite(Date.parse(m.at)) ? `${M.hmIL(m.at)} IL` : 'time unknown';
  const by = m.provenance ? `written by ${esc(m.provenance.model || m.provenance.routine || 'a model')}` : 'rules, not a model';
  return {
    lead: m.headline ? `<p class="mood-headline">${esc(m.headline)}</p>` : '',
    src: `Mood line computed ${esc(stamp)} · ${by}`};
}

// ---------------------------------------------------------------- the readings, one row per canonical reading
// `greed` is the share of the past year the reading was less greedy than now (0 = most fearful of the year, 1 = most
// greedy), drawn as a marker on a year-range bar (v2.js sets --at from data-at: the CSP refuses inline styles).
export function rangeBar(g) {
  if (!finite(g)) return '<span class="snt-bar snt-none" aria-hidden="true"></span>';
  const at = Math.max(0, Math.min(1, g));
  return `<span class="snt-bar" role="img" aria-label="${esc(`greedier than ${Math.round(at * 100)}% of the past year`)}"><i data-at="${(at * 100).toFixed(1)}"></i></span>`;
}
// One row per canonical reading id (a reading both pipelines carry shows once), the ones that pull the mood hardest first.
export function moodReadingRows(s) {
  const seen = new Map();
  const missing = r => r.status === 'missing' || r.state === 'missing';
  for (const [market, label] of [['stocks', 'Stocks'], ['crypto', 'Crypto']]) for (const r of list(s?.[market]?.readings)) {
    if (r.status === 'not_served') continue;
    const id = r.id || r.key;
    if (!id) continue;
    const cur = seen.get(id);
    if (!cur || (missing(cur.r) && !missing(r))) seen.set(id, {id, r, label});
  }
  const pull = ({r}) => finite(r.greed) ? Math.abs(r.greed - 0.5) : -1;
  return [...seen.values()].sort((a, b) => pull(b) - pull(a));
}
// A reading's own as-of: "6 Nov close" for a session date, day and time for a timestamp.
export function readingWhen(r) {
  if (!r?.as_of) return 'time unknown';
  const str = String(r.as_of).trim();
  const m = str.match(/^(\d{4}-\d{2}-\d{2})(?:\s+(close|intraday.*))?$/i);
  if (m) {
    const d = M.dayIL(m[1]);
    const suffix = m[2] ? (m[2].toLowerCase().includes('close') ? ' close' : ' (intraday)') : ' close';
    return d !== '—' ? `${d}${suffix}` : `${m[1]}${suffix}`;
  }
  return Number.isFinite(Date.parse(str)) ? `${M.dayIL(str)} ${M.hmIL(str)}` : 'time unknown';
}
