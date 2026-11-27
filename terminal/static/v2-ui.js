// Trader room v2: the shared markup primitives every page module builds with (ADR 0024).
//
// DESIGN SYSTEM v3 (owner, 2026-11-09; docs/product/ui-spec.md "Design system v3"; CSS in theme.css). Every function returns an
// HTML string. Plain `text` and `label` arguments are escaped here; arguments named `html` or `value` are not.
//
//   answer({headline, asof, asofTitle, stale, takeaways, sources, follow, lens})   the page's TL;DR block, first on the page; lens: aiLens.
//       headline: one sentence carrying the key number (text). asof: "as of 12:00 IL" (text), asofTitle in the hover,
//       stale turns it amber. takeaways: at most 3 {text, tone: 'warn'|'up'|'down'|'', href, cites: [1, 2], title}.
//       sources: [{label, href, asof}] numbered 1.. in order. follow: [{label, href}], at most 3 (see followUps).
//   statStrip(items, {label})   a row of "label / value / delta / basis" cells. item: {key, label, value (html), tone,
//       delta: {text, tone, basis}, basis, asof, src, href, spark (html), meter: {value 0..1, tone, label}, warn, why, title}.
//       A cell without a value shows a dash and says why in its tip. Its label, basis, as-of and source show in one floating tip
//       on hover or focus (data-tip, motion.js mountTips); its value is data-tick, so a changed number rolls (motion.js
//       tickNumbers). delta(value, text, basis) sets the tone from the sign. cls 'stat-compact' is the drawer's tighter strip.
//   panel(title, body, {mn, asof, stale, tag, tools, id, cls})   a data zone; header strip = mnemonic, title, tag, own
//       as-of, tools. `mn` must be a code in workspace.js FUNCTIONS: typing it in the command bar opens the page.
//   button(label, {variant: primary|secondary|ghost|danger, size: sm|md, icon, kbd, href, attrs, title, disabled, loading,
//       pressed, iconOnly, cls})   the one button; labels are one to three words, never a sentence. icon(name), kbd(...keys).
//   segmented(name, options, current, {label, links, size})   range or view switch (aria-pressed buttons, or page links).
//   sourceChips(sources, {only})   numbered chips that open the source. followUps(items)   up to three deep-link pills.
//   commandRow(item, {i, selected})   one row of the command bar list; the matching (FUNCTIONS, fuzzyScore, matchCommands)
//       is in workspace.js and the dialog in v2.js paintPalette.
//   Older helpers (table, skeleton, spark, fold, muted, failLine, nsLine, nev, vcode) are unchanged.
import * as M from './v2-model.js';
import {getSort, sortRows, ariaSort} from './motion.js';
import {verdictWord} from './terms.js';

const {esc} = M;

// The one provenance line under any text a model wrote: apart from computed facts, never restating a number.
export const provenanceHtml = args => `<p class="provenance" title="Who wrote this text and from which prompt; opinion, not data.">${esc(M.provenance(args))}</p>`;
export const FX = '<i class="fx" title="Fixture data: the backend does not serve this field yet">FIXTURE</i>';
// Demo perps P&L is demo fills, not evidence of an edge (AGENTS.md, UI_SPEC "Perps (OKX demo)"): the tag sits on the
// same line as that money, with the payload's own label in its title.
export const nev = (x, text = M.NOT_EVIDENCE) => `<i class="nev" title="${esc(M.evidenceTitle(x))}">${esc(text)}</i>`;
// Leading and never truncated (a fill's venue column hides below 1024 px): the full label, "DEMO" on a phone.
export const nevLead = x => `<i class="nev lead" title="${esc(M.evidenceTitle(x))}"><span class="nev-l">${esc(M.NOT_EVIDENCE)}</span><span class="nev-s">demo</span></i>`;
export const fx = (...xs) => M.isFixture(...xs) ? FX : '';

export function panel(title, body, {tag = '', id = '', cls = '', tools = '', fixture = false, mn = '', asof = '', stale = false} = {}) {
  const code = mn ? `<span class="v-mn" title="Function ${esc(mn)}: type it in the command bar to open this page">${esc(mn)}</span>` : '';
  const time = asof ? `<span class="v-asof${stale ? ' warn' : ''}">${esc(asof)}</span>` : '';
  return `<section class="v-panel ${cls}"${id ? ` id="${esc(id)}"` : ''}><header class="v-bar">${code}<h2>${esc(title)}</h2>${tag ? `<span class="v-tag">${tag}</span>` : ''}${fixture ? FX : ''}${time}${tools ? `<div class="v-tools">${tools}</div>` : ''}</header><div class="v-body">${body}</div></section>`;
}
// One collapsed section: everything past a page's first screen (rule 4). A panel inside loses its own title; the summary says it once.
export const fold = (key, title, body, {note = '', open = false, kind = 'session'} = {}) => body ? `<details class="pg-fold" data-${kind}-disclosure="${esc(key)}"${open ? ' open' : ''}><summary><span class="pg-fold-t">${esc(title)}</span>${note ? `<span class="pg-fold-n">${note}</span>` : ''}</summary>${body}</details>` : '';
export const folds = (...items) => { const html = items.filter(Boolean).join(''); return html ? `<div class="pg-folds">${html}</div>` : ''; };
export const muted = t => `<p class="v-empty">${esc(t)}</p>`;
// A v2 field the backend does not serve yet: one muted line that names it (never fixture data in its place).
export const failLine = (field, error) => `<p class="v-empty ns warn-line">${esc(field)} failed: ${esc(M.clip(error || 'no reason given', 140))}</p>`;
export const nsLine = (...fields) => `<p class="v-empty ns">not served yet: ${fields.map(f => `<code>${esc(f)}</code>`).join(', ')}</p>`;
// Empty and stale rules every Markets panel shares (plan .claude/plans/2026-11-14-markets-page-rework.md step E, #2835). Nothing
// that carries a warning or a failure is dropped here: only what has no value, no time or no history yet.
const blankCell = html => /<svg|role="img"/.test(String(html)) ? false : ['', '—', '-'].includes(String(html ?? '').replace(/<[^>]+>/g, '').trim());
// A table without the columns whose every cell is empty (the first column always stays: it names the row).
export const liveCols = (cols, rows) => cols.filter((c, i) => i === 0 || !rows.length || rows.some(r => !blankCell(c.cell(r))));
// Weekdays after `day` (YYYY-MM-DD) up to the date of `now`: how many sessions old a daily reading is.
export function sessionsBehind(day, now = M.NOW()) {
  const from = Date.parse(`${String(day).slice(0, 10)}T00:00:00Z`), d = new Date(now), end = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
  let n = 0;
  if (Number.isFinite(from)) for (let t = from + 864e5; t <= end; t += 864e5) { const w = new Date(t).getUTCDay(); if (w && w < 6) n++; }
  return n;
}
// A reading older than its own window: more sessions behind today than its publication lag allows.
export const olderThanWindow = (day, lagSessions, now = M.NOW()) => /^\d{4}-\d{2}-\d{2}/.test(String(day || '')) && sessionsBehind(day, now) > lagSessions;
// Watched inputs with no value and no time: one line that counts and names them, not a row each.
export const notReportingLine = names => names.length ? `<p class="v-empty ns" data-not-reporting>${M.plural(names.length, 'input')} not reporting: ${names.map(esc).join(', ')}</p>` : '';
// Identical status lines become one: the largest group of two or more that share a key, and the rows that differ.
export function collapseSame(items, keyOf) {
  const groups = new Map();
  for (const it of items) { const k = keyOf(it); groups.set(k, [...(groups.get(k) || []), it]); }
  const common = [...groups.values()].sort((a, b) => b.length - a.length)[0];
  return common && common.length > 1 ? {common, rest: items.filter(it => !common.includes(it))} : {common: null, rest: items};
}
export const num = (v, text, extra = '') => `<span class="${M.tone(v)}${extra}">${text}</span>`;
export const badge = s => `<b class="st st-${esc(String(s || '').toLowerCase())}">${esc(verdictWord(s) || '—')}</b>`;
export function auditProofsHtml(title, items, {tag = 'method notes', open = false} = {}) {
  const content = Array.isArray(items) ? items.map(x => `<p>${x}</p>`).join('') : `<p>${items}</p>`;
  return `<details class="audit-proofs"${open ? ' open' : ''}><summary><span class="audit-proofs-title"><b>${esc(title)}</b></span><span class="audit-proofs-tag">${esc(tag)}</span></summary><div class="audit-proof-body">${content}</div></details>`;
}
// Venue colours come from classes (v2.css `.v-<venue>`): the Content-Security-Policy forbids style attributes.
export const vcls = id => M.VENUES[id] ? `v-${id}` : 'v-other';
export const key = (id, cls = '') => `<i class="${vcls(id)}${cls ? ' ' + cls : ''}"></i>`;
export const vcode = (id, role = 'execute') => `<i class="vc ${vcls(id)} ${role === 'reference' ? 'ref' : ''}" title="${esc(M.venueName(id))}${role === 'reference' ? ' · price reference only' : ' · executes'}">${esc(M.code(id))}</i>`;
// Segmented control (UI_SPEC "Segmented control"): a --fill-1 track with a sliding thumb (motion.js mountSegments moves
// it). options: [[value, label]] or, with `links`, [[value, label, href]]. Buttons carry data-<name>="<value>" and
// aria-pressed; links carry aria-current="page" and route like any link.
export function segmented(name, options, current, {label = name, links = false, cls = '', size = 'md'} = {}) {
  const item = ([v, l, href]) => links
    ? `<a href="${esc(href)}" data-seg="${esc(v)}"${v === current ? ' aria-current="page"' : ''}>${esc(l)}</a>`
    : `<button type="button" data-${esc(name)}="${esc(v)}" aria-pressed="${v === current}">${esc(l)}</button>`;
  return `<${links ? 'nav' : 'div'} class="seg-ctl${size === 'sm' ? ' seg-sm' : ''}${cls ? ' ' + cls : ''}"${links ? '' : ' role="group"'} aria-label="${esc(label)}">${options.map(item).join('')}<span class="seg-thumb" aria-hidden="true"></span></${links ? 'nav' : 'div'}>`;
}
// Skeleton of the final layout (UI_SPEC "Skeletons"): --fill-1 shapes, shown only after 300 ms, shimmer off under
// reduced motion. kind: 'rows' (a table), 'card' (a hero figure), 'lines' (text).
export function skeleton({kind = 'rows', rows = 4, label = 'Loading'} = {}) {
  const shapes = kind === 'card' ? '<i class="sk sk-title"></i><i class="sk sk-figure"></i><i class="sk sk-line"></i>'
    : kind === 'lines' ? Array.from({length: rows}, (_, i) => `<i class="sk sk-line${i === rows - 1 ? ' sk-short' : ''}"></i>`).join('')
      : Array.from({length: rows}, () => '<i class="sk sk-row"></i>').join('');
  return `<div class="skeleton sk-${esc(kind)}" role="status" aria-label="${esc(label)}">${shapes}</div>`;
}
export function spark(points, cls = '') {
  const d = M.sparkPath(points);
  return d ? `<svg class="spark ${cls}" viewBox="0 0 64 16" preserveAspectRatio="none" aria-hidden="true"><path d="${d}"/></svg>` : '';
}

// A one-line-per-row table. Columns: {h, p (priority 1-3), n (numeric), w (width), cell(row) -> html, title?}. A group is
// {title or html, rows, note?}: its header ends with `note`, by default the row count.
// Sorting (optional): pass `sortTable` (a name) and give sortable columns `key` and `sortValue(row)`; rows sort by
// motion.js getSort(sortTable, defaultSort) and those headers become buttons with aria-sort.
export function table(cols, rows, {id = '', rowAttrs = () => '', expand = null, empty = 'Nothing here.', groups = null, foot = '', sortTable = '', defaultSort = undefined, cls = ''} = {}) {
  const sort = sortTable ? getSort(sortTable, defaultSort) : null;
  if (sort?.key && !groups) rows = sortRows(rows, sort, (r, k) => cols.find(c => c.key === k)?.sortValue?.(r));
  const label = c => sortTable && c.key ? `<button type="button" class="sort-h" data-sort-table="${esc(sortTable)}" data-sort-key="${esc(c.key)}">${esc(c.h)}<span class="sort-arrow" aria-hidden="true">${sort?.key === c.key ? (sort.dir === 'asc' ? '↑' : '↓') : ''}</span></button>` : esc(c.h);
  // Widths sit on the header cells, so a column hidden by its priority takes its width with it.
  const head = `<thead><tr>${cols.map(c => `<th class="p${c.p || 1}${c.n ? ' n' : ''}${c.cls ? ' ' + c.cls : ''}"${c.w ? ` data-w="${esc(c.w)}"` : ''}${c.title ? ` title="${esc(c.title)}"` : ''}${sortTable && c.key ? ` aria-sort="${ariaSort(sort, c.key)}"` : ''}>${label(c)}</th>`).join('')}</tr></thead>`;
  let inner;
  const line = r => {
    const open = expand && expand.isOpen(r);
    return `<tr class="row${open ? ' open' : ''}" ${rowAttrs(r)}${expand ? ` aria-expanded="${open}"` : ''}>${cols.map(c => `<td class="p${c.p || 1}${c.n ? ' n' : ''}${c.cls ? ' ' + c.cls : ''}">${c.cell(r)}</td>`).join('')}</tr>`
      + (open && (inner = expand.body(r)) ? `<tr class="exp"><td colspan="${cols.length}"><div class="exp-body">${inner}</div></td></tr>` : '');
  };
  let body;
  if (groups) body = groups.map(g => `<tbody class="grp">${g.title || g.html ? `<tr class="grp-h"><th colspan="${cols.length}">${g.html || esc(g.title)} <span>${esc(g.note ?? g.rows.length)}</span></th></tr>` : ''}${g.rows.map(line).join('')}</tbody>`).join('');
  else body = `<tbody>${rows.map(line).join('')}</tbody>`;
  if (!rows.length && !(groups || []).length) return muted(empty);
  return `<div class="tbl-wrap"${id ? ` data-scroll-key="tbl:${esc(id)}"` : ''}><table class="tbl${cls ? ' ' + cls : ''}"${id ? ` id="${esc(id)}"` : ''}>${head}${body}${foot}</table></div>`;
}

// ---------------------------------------------------------------- Design system v3 components (header lists the API)
export const kbd = (...keys) => keys.filter(Boolean).map(k => `<kbd>${esc(k)}</kbd>`).join('');
const ICON_PATHS = {arrow: 'M5 12h14M13 6l6 6-6 6', external: 'M7 17 17 7M8 7h9v9', refresh: 'M20 11a8 8 0 1 0-2 6M20 5v6h-6', close: 'M6 6l12 12M18 6 6 18', search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5', chevron: 'M6 9l6 6 6-6'};
export const icon = name => ICON_PATHS[name] ? `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICON_PATHS[name]}"/></svg>` : '';

// The one button: a link when `href` is given and it is not disabled, else <button type="button">. `attrs` is raw,
// already escaped attribute text such as `data-desk-all aria-expanded="false"`. A disabled button never acts.
export function button(label, {variant = 'secondary', size = 'md', icon: ic = '', kbd: hint = '', href = '', attrs = '', title = '', disabled = false, loading = false, pressed = null, iconOnly = false, cls = ''} = {}) {
  const tag = href && !disabled ? 'a' : 'button';
  const attr = [tag === 'a' ? `href="${esc(href)}"` : 'type="button"',
    `class="btn btn-${esc(variant)} btn-${esc(size)}${iconOnly ? ' btn-icon' : ''}${loading ? ' is-loading' : ''}${cls ? ' ' + esc(cls) : ''}"`,
    title ? `title="${esc(title)}"` : '', iconOnly ? `aria-label="${esc(label)}"` : '', pressed == null ? '' : `aria-pressed="${!!pressed}"`,
    disabled ? 'disabled' : '', loading ? 'aria-busy="true"' : '', attrs].filter(Boolean).join(' ');
  return `<${tag} ${attr}>${ic ? icon(ic) : ''}${iconOnly ? '' : `<span class="btn-t">${esc(label)}</span>`}${hint ? `<span class="btn-k">${kbd(...[].concat(hint))}</span>` : ''}${loading ? '<span class="btn-spin" aria-hidden="true"></span>' : ''}</${tag}>`;
}

export const delta = (value, text, basis = '') => ({text, tone: M.tone(value), basis});

// A compact stat strip: label, value, delta, basis. The cell's hover holds label, basis, as-of and, for a missing value,
// the reason. `href` makes the value a link whose hit area is the whole cell (one click from a number to its home).
export function statStrip(items, {label = 'Key figures', cls = ''} = {}) {
  const cell = s => {
    const missing = s.value == null || s.value === '';
    const hover = [s.label, s.basis && `basis: ${s.basis}`, s.asof && `as of ${s.asof}`, s.src && `source: ${s.src}`, missing && (s.why || 'not served'), s.title].filter(Boolean).join('\n');
    const tick = missing ? '' : ` data-tick="${esc(s.key || s.label)}"`;
    const value = missing ? '<span class="stat-na">—</span>' : s.value;
    const d = s.delta && !missing ? `<dd class="stat-d ${esc(s.delta.tone || '')}">${esc(s.delta.text)}${s.delta.basis ? ` <small>${esc(s.delta.basis)}</small>` : ''}</dd>` : '';
    const m = s.meter && M.finite(s.meter.value) ? `<dd class="stat-m"><progress class="stat-meter ${esc(s.meter.tone || '')}" max="1" value="${Math.max(0, Math.min(1, s.meter.value))}" aria-label="${esc(s.meter.label || s.label)}"></progress></dd>` : '';
    return `<div class="stat${s.warn ? ' is-warn' : ''}${missing ? ' is-missing' : ''}"${s.key ? ` data-stat="${esc(s.key)}"` : ''} data-tip="${esc(hover)}"${s.href ? '' : ' tabindex="0"'}><dt>${esc(s.label)}</dt><dd class="stat-v ${missing ? '' : esc(s.tone || '')}"${s.href ? '' : tick}>${s.href ? `<a class="stat-link" href="${esc(s.href)}"${tick}>${value}</a>` : value}</dd>${d}${m}${s.basis && !missing ? `<dd class="stat-b">${esc(s.basis)}</dd>` : missing && s.showWhy && s.why ? `<dd class="stat-b">${esc(s.why)}</dd>` : ''}${s.spark && !missing ? `<dd class="stat-s">${s.spark}</dd>` : ''}</div>`;
  };
  return `<dl class="stat-strip${cls ? ' ' + esc(cls) : ''}" aria-label="${esc(label)}">${items.map(cell).join('')}</dl>`;
}

// Numbered source chips. `only` limits them to the numbers a sentence cites; a number is the source's 1-based position.
export function sourceChips(sources = [], {only = null} = {}) {
  const chips = sources.map((s, n) => ({s, n: n + 1})).filter(({n}) => !only || only.includes(n)).map(({s, n}) => {
    const ext = /^https?:/i.test(s.href || '');
    return `<a class="src-chip" href="${esc(s.href || '#system/health')}"${ext ? ' target="_blank" rel="noopener noreferrer"' : ''} title="${esc(`Source ${n}: ${s.label}${s.asof ? ` · as of ${s.asof}` : ''}`)}" aria-label="${esc(`Source ${n}: ${s.label}`)}">${n}</a>`;
  });
  return chips.length ? `<span class="src-chips">${chips.join('')}</span>` : '';
}

// Up to three deep-link pills: navigation, never chat.
export function followUps(items = []) {
  const pills = items.slice(0, 3).map(f => `<a class="pill" href="${esc(f.href)}"${f.title ? ` title="${esc(f.title)}"` : ''}><span>${esc(f.label)}</span>${icon('arrow')}</a>`);
  return pills.length ? `<nav class="follow" aria-label="Go deeper">${pills.join('')}</nav>` : '';
}

// The TL;DR block that opens a page: one headline with the key number, at most three takeaways with source chips, the
// as-of beside the headline and follow-up pills. A soft surface with calm prose; the data zones below it are the terminal.
// The AI lens (ai-lens.js): the analyst's quoted call (who, when; amber when old) and at most two checks, each one clause.
export function aiLens(lens) {
  if (!lens || !(lens.quote || lens.checks?.length)) return '';
  const quote = lens.quote ? `<p class="lens-q${lens.stale ? ' warn' : ''}"><a href="${esc(lens.href || '#markets')}"${lens.title ? ` title="${esc(lens.title)}"` : ''}>“${esc(lens.quote)}”</a>${lens.by ? ` <small>${esc(lens.by)}</small>` : ''}</p>` : '';
  const checks = (lens.checks || []).slice(0, 2).map(c => `<p class="lens-c${c.tone ? ' pt-' + esc(c.tone) : ''}">${c.href ? `<a href="${esc(c.href)}"${c.title ? ` title="${esc(c.title)}"` : ''}>${esc(c.text)}</a>` : esc(c.text)}</p>`).join('');
  return `<div class="answer-lens" aria-label="AI lens"><span class="lens-tag" title="Written by the desk's AI analyst; the checks are computed from served fields, no model call">AI</span><div class="lens-b">${quote}${checks}</div></div>`;
}
export function answerBlock({headline = '', asof = '', asofTitle = '', stale = false, takeaways = [], sources = [], follow = [], id = '', lens = null} = {}) {
  const pts = takeaways.slice(0, 3).map(t => {
    const text = t.href ? `<a href="${esc(t.href)}"${t.title ? ` title="${esc(t.title)}"` : ''}>${esc(t.text)}</a>` : `<span${t.title ? ` title="${esc(t.title)}"` : ''}>${esc(t.text)}</span>`;
    return `<li class="pt${t.tone ? ' pt-' + esc(t.tone) : ''}">${text}${t.cites?.length ? sourceChips(sources, {only: t.cites}) : ''}</li>`;
  });
  const time = asof ? `<span class="answer-asof${stale ? ' warn' : ''}"${asofTitle ? ` title="${esc(asofTitle)}"` : ''}>${esc(asof)}</span>` : '';
  return `<section class="answer"${id ? ` id="${esc(id)}"` : ''} aria-label="Summary"><p class="answer-h"><span class="answer-t">${esc(headline)}</span>${time}</p>${pts.length ? `<ul class="answer-pts">${pts.join('')}</ul>` : ''}${aiLens(lens)}${followUps(follow)}</section>`;
}
export const answer = answerBlock;

// One command-bar row: the function code or record kind, the label and a hint.
export const commandRow = (it, {i = 0, selected = false} = {}) => `<li id="palette-option-${i}" role="option" aria-selected="${selected}" data-palette-index="${i}" title="${esc([it.label, it.hint].filter(Boolean).join(' · '))}"><small${it.code ? ' class="cmd-code"' : ''}>${esc(it.code || it.kind)}</small><span>${esc(it.label)}</span><em>${esc(it.hint || '')}</em></li>`;

function getSectionKey(node, index) {
  if (!node) return String(index);
  if (node.id) return node.id;
  if (node.dataset?.section) return node.dataset.section;
  if (node.getAttribute) {
    const id = node.getAttribute('id');
    if (id) return id;
    const sec = node.getAttribute('data-section');
    if (sec) return sec;
    const cls = node.getAttribute('class');
    if (cls) return cls + ':' + index;
  }
  if (node.className) return node.className + ':' + index;
  return (node.tagName || '') + ':' + index;
}

function captureScrollPositions(root) {
  const map = new Map();
  if (!root) return map;
  if (root.querySelectorAll) {
    const list = root.querySelectorAll('[data-scroll-key]');
    for (let i = 0; i < list.length; i++) {
      const el = list[i];
      const key = el.dataset?.scrollKey || (el.getAttribute && el.getAttribute('data-scroll-key'));
      if (key && typeof el.scrollTop === 'number') {
        map.set(key, el.scrollTop);
      }
    }
  }
  const rootKey = root.dataset?.scrollKey || (root.getAttribute && root.getAttribute('data-scroll-key'));
  if (rootKey && typeof root.scrollTop === 'number') {
    map.set(rootKey, root.scrollTop);
  }
  return map;
}

function restoreScrollPositions(root, map) {
  if (!root || !map || map.size === 0) return;
  if (root.querySelectorAll) {
    const list = root.querySelectorAll('[data-scroll-key]');
    for (let i = 0; i < list.length; i++) {
      const el = list[i];
      const key = el.dataset?.scrollKey || (el.getAttribute && el.getAttribute('data-scroll-key'));
      if (key && map.has(key)) {
        el.scrollTop = map.get(key);
      }
    }
  }
  const rootKey = root.dataset?.scrollKey || (root.getAttribute && root.getAttribute('data-scroll-key'));
  if (rootKey && map.has(rootKey)) {
    root.scrollTop = map.get(rootKey);
  }
}

// Idempotent DOM update guard: skips innerHTML assignment when new HTML is identical to what was last rendered.
// Verifies children.length > 0 so externally cleared containers (el.innerHTML = '') still re-render properly.
// Preserves scrollTop across updates on any element with data-scroll-key.
export function setHtml(el, html) {
  if (!el) return false;
  const hasChildren = el.children ? el.children.length > 0 : el.childNodes ? el.childNodes.length > 0 : false;
  if (el._lastHtml === html && (hasChildren || html === '')) return false;
  const scrollMap = captureScrollPositions(el);
  el.innerHTML = html;
  el._lastHtml = html;
  restoreScrollPositions(el, scrollMap);
  return true;
}

// Section-level DOM diffing: updates only the <section> children whose HTML changed, preserving unchanged DOM nodes
// so active focus, hover states, selection, details/summary open states, and scrolling inside unchanged sections never flicker.
// Preserves scrollTop on [data-scroll-key] inside any replaced section, and falls back to full innerHTML assignment
// when views switch or top-level element structure differs.
export function patchPageSections(el, html) {
  if (!el) return false;
  const currentChildren = Array.from(el.children || (el.childNodes ? Array.from(el.childNodes).filter(n => n.nodeType === 1) : []));
  if (el._lastHtml === html && (currentChildren.length > 0 || html === '')) return false;
  if (!html) {
    el.innerHTML = '';
    el._lastHtml = '';
    return true;
  }

  // Parse incoming HTML template
  const doc = (typeof document !== 'undefined' ? document : null) || el.ownerDocument;
  let nextChildren = [];
  if (doc && typeof doc.createElement === 'function') {
    const tmpl = doc.createElement('template');
    if (tmpl.content) {
      tmpl.innerHTML = html;
      nextChildren = Array.from(tmpl.content.children || (tmpl.content.childNodes ? Array.from(tmpl.content.childNodes).filter(n => n.nodeType === 1) : []));
    } else {
      const div = doc.createElement('div');
      div.innerHTML = html;
      nextChildren = Array.from(div.children || (div.childNodes ? Array.from(div.childNodes).filter(n => n.nodeType === 1) : []));
    }
  }

  const canDiff = currentChildren.length > 0 &&
                  nextChildren.length > 0 &&
                  currentChildren.length === nextChildren.length &&
                  typeof el.replaceChild === 'function';

  let match = canDiff;
  if (match) {
    for (let i = 0; i < currentChildren.length; i++) {
      const c = currentChildren[i], n = nextChildren[i];
      const cTag = (c.tagName || '').toUpperCase();
      const nTag = (n.tagName || '').toUpperCase();
      if (cTag !== nTag || getSectionKey(c, i) !== getSectionKey(n, i)) {
        match = false;
        break;
      }
    }
  }

  if (match) {
    let anyChanged = false;
    for (let i = 0; i < currentChildren.length; i++) {
      const c = currentChildren[i], n = nextChildren[i];
      const cHtml = c._lastSectionHtml ?? c.outerHTML;
      const nHtml = n.outerHTML;
      if (cHtml !== nHtml) {
        anyChanged = true;
        const scrollMap = captureScrollPositions(c);
        if (typeof nHtml === 'string') n._lastSectionHtml = nHtml;
        el.replaceChild(n, c);
        restoreScrollPositions(n, scrollMap);
      }
    }
    el._lastHtml = html;
    return anyChanged;
  }

  // Fallback: full replacement with scroll preservation
  const scrollMap = captureScrollPositions(el);
  el.innerHTML = html;
  el._lastHtml = html;
  restoreScrollPositions(el, scrollMap);
  return true;
}
