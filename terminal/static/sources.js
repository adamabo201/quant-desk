// Sources everywhere (#1648 C6): one registry per page render. A figure that uses a source takes a small numbered mark,
// "(1)", and the page ends with one list that numbers each source once, in first-use order: name, tier, newest as_of,
// status (ok, stale, fallback with what it stands in for, served_from) and how many figures use it. The UI never
// infers a source: marks come from a reading's `source_info` `{key, name, tier, url}` (lab/data/readings.py), or from a
// named source string where a payload only has that.
import * as M from './v2-model.js';
import {plain} from './terms.js';

const {esc} = M;
const RANK = {ok: 0, fallback: 1, stale: 2, missing: 3};
const slug = s => String(s).toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
const stateOf = s => s === 'fresh' ? 'ok' : (s in RANK ? s : 'ok');

// `src` is a source_info object or a plain name; `meta` is the reading's as_of, state, served_from, fallback_for.
export function sourceRef(src, meta = {}) {
  const info = typeof src === 'string' ? {name: src} : src;
  if (!info || typeof info !== 'object') return null;
  const name = typeof info.name === 'string' && info.name.trim() ? info.name.trim() : null;
  const key = typeof info.key === 'string' && info.key ? info.key : name ? slug(name) : null;
  if (!key) return null;
  return {key, name: name || key, tier: info.tier ?? null, url: typeof info.url === 'string' ? info.url : null,
    as_of: meta.as_of ?? null, state: stateOf(meta.state), served_from: meta.served_from || null, fallback_for: meta.fallback_for || null};
}

const newer = (a, b) => !Number.isFinite(Date.parse(a)) ? b : !Number.isFinite(Date.parse(b)) ? a : Date.parse(b) > Date.parse(a) ? b : a;

export function createSources() {
  const items = new Map();
  function note(src, meta) {
    const r = sourceRef(src, meta);
    if (!r) return null;
    const cur = items.get(r.key);
    if (!cur) { const e = {...r, n: items.size + 1, uses: 1}; items.set(r.key, e); return e; }
    cur.uses += 1;
    cur.as_of = newer(cur.as_of, r.as_of);
    if ((RANK[r.state] ?? 0) > (RANK[cur.state] ?? 0)) { cur.state = r.state; cur.fallback_for = r.fallback_for; }
    if (r.served_from && r.served_from !== 'live') cur.served_from = r.served_from;
    cur.tier ??= r.tier; cur.url ??= r.url;
    return cur;
  }
  return {
    // The mark for a figure that uses `src`: "(n)" linking to the footer, or '' when nothing names a source.
    mark(src, meta = {}) {
      const e = note(src, meta);
      return e ? `<sup class="src-mark"><a href="#src-${e.n}" data-src="${e.n}" title="${esc(e.name)}">(${e.n})</a></sup>` : '';
    },
    // A reading that carries its own provenance (`source_info`, `as_of`, `state`, `served_from`, `fallback_for`).
    markReading(r) {
      return r && typeof r === 'object' ? this.mark(r.source_info || r.source, {as_of: r.as_of ?? r.at, state: r.state, served_from: r.served_from, fallback_for: r.fallback_for}) : '';
    },
    entries: () => [...items.values()],
    footer: opts => sourcesFooter([...items.values()], opts),
  };
}

const ageText = (at, now) => Number.isFinite(Date.parse(at)) ? `${M.age(at, now)} old` : 'time unknown';
export function sourceStatus(e) {
  const via = e.served_from && e.served_from !== 'live' ? ` · served from ${e.served_from}` : '';
  if (e.state === 'fallback') return `fallback${e.fallback_for ? ` for ${e.fallback_for}` : ''}${via}`;
  return `${e.state}${via}`;
}
export function sourcesFooter(entries, {now = M.NOW()} = {}) {
  const rows = entries.map(e => {
    const name = e.url ? `<a href="${esc(e.url)}" target="_blank" rel="noopener noreferrer">${esc(plain(e.name))}</a>` : esc(plain(e.name));
    const bad = e.state === 'stale' || e.state === 'missing';
    return `<li id="src-${e.n}" data-source="${esc(e.key)}"><span class="src-n">(${e.n})</span><b>${name}</b><span class="src-tier">${e.tier != null ? `tier ${esc(e.tier)}` : 'tier unknown'}</span><span class="src-when" title="${esc(e.as_of || '')}">${esc(ageText(e.as_of, now))}</span><span class="src-state${bad ? ' warn' : ''}">${esc(sourceStatus(e))}</span><span class="src-uses">${e.uses} figure${e.uses === 1 ? '' : 's'}</span></li>`;
  }).join('');
  // One quiet chip until opened (UI_SPEC "Tidy rules" 2); a figure's numbered mark opens it (v2.js openTargetAncestors).
  if (!rows) return '';
  return `<details class="sources" id="sources" data-sources-footer data-session-disclosure="page-sources"><summary>${entries.length} source${entries.length === 1 ? '' : 's'}</summary><ol>${rows}</ol></details>`;
}

// Pages whose renderers do not mark figures yet: the footer lists every distinct `source_info` found in their payloads.
export function collectSources(payloads, depth = 6) {
  const reg = createSources(), seen = new Set();
  const walk = (x, d) => {
    if (!x || typeof x !== 'object' || d < 0 || seen.has(x)) return;
    seen.add(x);
    if (!Array.isArray(x) && x.source_info && typeof x.source_info === 'object') reg.markReading(x);
    for (const v of Array.isArray(x) ? x : Object.values(x)) walk(v, d - 1);
  };
  for (const p of Array.isArray(payloads) ? payloads : [payloads]) walk(p, depth);
  return reg;
}
