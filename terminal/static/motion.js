// Shell motion and shared overlays (docs/product/ui-spec.md "Overhaul 2026-10-30": Motion, Components).
// Every animation here answers an action, except number ticks (a served value changed). Durations and easings are the
// theme.css tokens (--dur-*, --ease-*), which collapse to 1 ms under prefers-reduced-motion; JS checks the same query
// so nothing rolls, springs or shimmers then. The CSP forbids style attributes: positions go through the CSSOM.
// Pure helpers (no DOM) are exported for the page modules and the tests; DOM helpers no-op without a document.

const hasDom = () => typeof document !== 'undefined' && !!document.documentElement;
export const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private window: the choice lasts this page view */ } },
};

// ---------------------------------------------------------------- appearance and density (brand popover)
export const APPEARANCES = [['system', 'System'], ['light', 'Light'], ['dark', 'Dark']];
export const DENSITIES = [['comfortable', 'Comfortable'], ['compact', 'Compact']];
// The theme a mode resolves to; "system" follows prefers-color-scheme.
export const resolveAppearance = (mode, prefersDark = true) => mode === 'light' ? 'light' : mode === 'dark' ? 'dark' : prefersDark ? 'dark' : 'light';
export const appearance = () => { const v = store.get('desk.appearance'); return APPEARANCES.some(([k]) => k === v) ? v : 'dark'; };
// "standard" is the old Settings value for comfortable (until 2026-10-30).
export const density = () => store.get('desk.density') === 'compact' ? 'compact' : 'comfortable';
export function applyAppearance(mode = appearance()) {
  if (!hasDom()) return null;
  const dark = typeof matchMedia === 'function' ? matchMedia('(prefers-color-scheme: dark)').matches : true;
  const theme = resolveAppearance(mode, dark), root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'light' ? '#f5f5f7' : '#000000');
  return theme;
}
export function setAppearance(mode) { store.set('desk.appearance', mode); return applyAppearance(mode); }
export function applyDensity(value = density()) {
  if (!hasDom() || !document.body) return value;
  document.body.classList.toggle('compact-mode', value === 'compact');
  return value;
}
export function setDensity(value) { store.set('desk.density', value === 'compact' ? 'compact' : 'comfortable'); return applyDensity(value); }
if (hasDom()) {
  applyAppearance();
  if (typeof matchMedia === 'function') matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', () => { if (appearance() === 'system') applyAppearance('system'); });
}

// ---------------------------------------------------------------- sliding indicators (tab pill, segmented thumb)
// Moves `indicator` under `target` inside `track` (CSS transitions its transform and width with --ease-spring).
// First placement never animates: the indicator appears where it belongs.
export function slideIndicator(track, indicator, target) {
  if (!track || !indicator) return;
  if (!target) { indicator.classList.remove('on'); return; }
  const t = track.getBoundingClientRect(), r = target.getBoundingClientRect();
  if (!t.width && !r.width) return;
  const first = !indicator.classList.contains('on');
  if (first) indicator.classList.add('no-anim');
  indicator.style.setProperty('--ix', `${r.left - t.left + track.scrollLeft}px`);
  indicator.style.setProperty('--iy', `${r.top - t.top}px`);
  indicator.style.setProperty('--iw', `${r.width}px`);
  indicator.style.setProperty('--ih', `${r.height}px`);
  indicator.classList.add('on');
  if (first) requestAnimationFrame(() => requestAnimationFrame(() => indicator.classList.remove('no-anim')));
}
// Every `.seg-ctl` under root gets its thumb moved to the pressed or current option.
export function mountSegments(root = hasDom() ? document : null) {
  if (!root) return;
  for (const ctl of root.querySelectorAll('.seg-ctl')) {
    const thumb = ctl.querySelector(':scope > .seg-thumb');
    slideIndicator(ctl, thumb, ctl.querySelector(':scope > [aria-pressed="true"], :scope > [aria-current="page"]'));
  }
}

// ---------------------------------------------------------------- page transition
// One orchestrated transition on a tab or segment switch: the content cross-fades (120 ms); it never slides.
export function pageEnter(el) {
  if (!el || reducedMotion()) return;
  el.classList.remove('page-enter'); void el.offsetWidth; el.classList.add('page-enter');
  el.addEventListener('animationend', () => el.classList.remove('page-enter'), {once: true});
}

// ---------------------------------------------------------------- number ticks (the one data-driven motion)
// Mark a served figure with data-tick="<stable key>". After each render, tickNumbers(root) compares every marked
// figure with the text it showed last time: the changed digits roll once (200 ms) and the cell tints up or down,
// fading over --dur-tick. Never on first paint (nothing to compare), never twice for the same value.
const lastTicks = new Map();
// Index of each character that differs, aligned from the right so "$9,999" → "$10,001" rolls the digits that moved.
export function changedDigits(prev, next) {
  if (prev == null || prev === next) return [];
  const a = String(prev), b = String(next), out = [];
  for (let i = 1; i <= b.length; i++) {
    const ch = b[b.length - i];
    if (/\d/.test(ch) && a[a.length - i] !== ch) out.push(b.length - i);
  }
  return out.reverse();
}
// +1 when the number went up, -1 when down, 0 when equal or not comparable ("—", text).
export function tickDirection(prev, next) {
  const n = s => { const m = String(s ?? '').replace(/[,\s$€£%+]/g, '').replace(/[−–]/g, '-').match(/-?\d+(?:\.\d+)?/); return m ? Number(m[0]) * (/\(\d/.test(String(s)) ? -1 : 1) : NaN; };
  const a = n(prev), b = n(next);
  return Number.isFinite(a) && Number.isFinite(b) && a !== b ? (b > a ? 1 : -1) : 0;
}
export function tickNumbers(root = hasDom() ? document : null, scope = '') {
  if (!root) return;
  const reduce = reducedMotion();
  for (const el of root.querySelectorAll('[data-tick]')) {
    const key = `${scope}:${el.dataset.tick}`, text = el.textContent, prev = lastTicks.get(key);
    lastTicks.set(key, text);
    if (prev == null || prev === text || reduce || el.children.length) continue;
    const dir = tickDirection(prev, text), idx = new Set(changedDigits(prev, text));
    if (!idx.size && !dir) continue;
    if (idx.size) el.replaceChildren(...[...text].map((ch, i) => {
      if (!idx.has(i)) return document.createTextNode(ch);
      const s = document.createElement('span'); s.className = 'tick-roll'; s.textContent = ch; return s;
    }));
    el.classList.remove('tick-up', 'tick-down'); void el.offsetWidth;
    if (dir) el.classList.add(dir > 0 ? 'tick-up' : 'tick-down');
  }
}

// ---------------------------------------------------------------- sortable tables
// Header click: a new column starts descending (largest first, like CoinMarketCap); the same column toggles.
export const nextSort = (current, key, first = 'desc') => current?.key === key ? {key, dir: current.dir === 'desc' ? 'asc' : 'desc'} : {key, dir: first};
// Stable sort; missing values (null, NaN, "—") always sink to the bottom in either direction.
export function sortRows(rows, {key, dir = 'desc'} = {}, value = (row, k) => row?.[k]) {
  if (!key) return [...rows];
  const sign = dir === 'asc' ? 1 : -1;
  const missing = v => v == null || v === '' || v === '—' || (typeof v === 'number' && !Number.isFinite(v));
  return rows.map((row, i) => ({row, i, v: value(row, key)})).sort((a, b) => {
    if (missing(a.v) || missing(b.v)) return missing(a.v) - missing(b.v) || a.i - b.i;
    const c = typeof a.v === 'number' && typeof b.v === 'number' ? a.v - b.v : String(a.v).localeCompare(String(b.v), 'en', {numeric: true, sensitivity: 'base'});
    return c ? c * sign : a.i - b.i;
  }).map(x => x.row);
}
export const ariaSort = (sort, key) => sort?.key === key ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none';
// Sort state by table name, shared by the page modules (read it while rendering) and the shell (a click on a
// `[data-sort-table][data-sort-key]` header toggles it and re-renders). Lives for the page view.
const sortState = new Map();
export const getSort = (table, fallback = {key: null, dir: 'desc'}) => sortState.get(table) || fallback;
export function toggleSort(table, key, first = 'desc') { const s = nextSort(sortState.get(table), key, first); sortState.set(table, s); return s; }

// ---------------------------------------------------------------- overlays: sheet, popover, toast
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea, summary, [tabindex]:not([tabindex="-1"])';
export function trapTab(e, box) {
  if (e.key !== 'Tab' || !box) return;
  const f = [...box.querySelectorAll(FOCUSABLE)].filter(el => !el.closest('[hidden]'));
  if (!f.length) return;
  const first = f[0], last = f.at(-1);
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}
// Phone detents for a bottom sheet, as fractions of the viewport height; the nearest one wins on release, and a drag
// below `dismissBelow` closes it.
export const SHEET_DETENTS = [0.5, 0.92];
export function settleDetent(fraction, detents = SHEET_DETENTS, dismissBelow = 0.3) {
  if (!(fraction >= dismissBelow)) return null;
  return detents.reduce((best, d) => Math.abs(d - fraction) < Math.abs(best - fraction) ? d : best, detents[0]);
}

const sheets = new Map();
// openSheet({title, subtitle, body, onClose, opener, id}): a bottom sheet with a grabber on phones and a 560 px right
// drawer from 1024 px. `body` is trusted HTML the caller built (escape served text with M.esc). Esc and the scrim
// close it; focus is trapped and returns to the opener. Returns {el, body, close}.
export function openSheet({title = '', subtitle = '', body = '', onClose = null, opener = hasDom() ? document.activeElement : null, id = 'sheet', wide = false} = {}) {
  if (!hasDom()) return null;
  closeSheet(id);
  const el = document.createElement('div');
  el.className = `sheet${wide ? ' sheet-wide' : ''}`; el.id = id;
  el.setAttribute('role', 'dialog'); el.setAttribute('aria-modal', 'true'); el.setAttribute('aria-labelledby', `${id}-title`);
  el.innerHTML = `<div class="sheet-scrim" data-sheet-close></div><section class="sheet-panel"><div class="sheet-grabber" aria-hidden="true"></div>`
    + `<header class="sheet-head"><div><h2 id="${id}-title"></h2><p class="sheet-sub"></p></div><button type="button" class="sheet-close" data-sheet-close aria-label="Close (Esc)">✕</button></header>`
    + `<div class="sheet-body"></div></section>`;
  el.querySelector('h2').textContent = title;
  el.querySelector('.sheet-sub').textContent = subtitle;
  el.querySelector('.sheet-sub').hidden = !subtitle;
  el.querySelector('.sheet-body').innerHTML = body;
  document.body.append(el);
  const panel = el.querySelector('.sheet-panel');
  const onKey = e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } else trapTab(e, panel); };
  const close = () => closeSheet(id);
  el.addEventListener('click', e => { if (e.target.closest('[data-sheet-close]')) close(); });
  el.addEventListener('keydown', onKey);
  dragToDismiss(el.querySelector('.sheet-grabber'), panel, close);
  sheets.set(id, {el, onClose, opener});
  requestAnimationFrame(() => el.classList.add('open'));
  panel.querySelector('.sheet-close').focus({preventScroll: true});
  return {el, body: el.querySelector('.sheet-body'), close};
}
export function closeSheet(id = 'sheet') {
  const s = sheets.get(id);
  if (!s) return;
  sheets.delete(id);
  s.el.classList.remove('open'); s.el.classList.add('closing');
  const done = () => s.el.remove();
  if (reducedMotion()) done(); else { s.el.querySelector('.sheet-panel').addEventListener('transitionend', done, {once: true}); setTimeout(done, 400); }
  s.onClose?.();
  if (s.opener?.isConnected) s.opener.focus({preventScroll: true});
}
export const sheetOpen = (id = 'sheet') => sheets.has(id);
function dragToDismiss(handle, panel, close) {
  if (!handle) return;
  let startY = null, startH = 0;
  handle.addEventListener('pointerdown', e => { startY = e.clientY; startH = panel.getBoundingClientRect().height; handle.setPointerCapture(e.pointerId); panel.classList.add('dragging'); });
  handle.addEventListener('pointermove', e => { if (startY != null) panel.style.setProperty('--drag', `${Math.max(0, e.clientY - startY)}px`); });
  const end = e => {
    if (startY == null) return;
    const h = startH - (e.clientY - startY), vh = window.innerHeight || 1;
    startY = null; panel.classList.remove('dragging'); panel.style.removeProperty('--drag');
    const detent = settleDetent(h / vh);
    if (detent == null) close(); else panel.style.setProperty('--sheet-h', `${Math.round(detent * 100)}dvh`);
  };
  handle.addEventListener('pointerup', end); handle.addEventListener('pointercancel', end);
}

// openPopover(anchor, pop): shows `pop` (an element with class "popover", hidden) next to `anchor`, scaling from .96
// at the anchor. Outside click and Esc close it and return focus. Returns a close function.
let popState = null;
export function openPopover(anchor, pop, {onClose = null} = {}) {
  if (!hasDom() || !anchor || !pop) return () => {};
  closePopover();
  const r = anchor.getBoundingClientRect(), vw = document.documentElement.clientWidth;
  pop.hidden = false;
  const w = pop.offsetWidth || 260;
  pop.style.setProperty('--px', `${Math.max(8, Math.min(r.left, vw - w - 8))}px`);
  pop.style.setProperty('--py', `${r.bottom + 8}px`);
  anchor.setAttribute('aria-expanded', 'true');
  requestAnimationFrame(() => pop.classList.add('open'));
  const outside = e => { if (!pop.contains(e.target) && !anchor.contains(e.target)) closePopover(false); };
  const key = e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closePopover(); } };
  document.addEventListener('pointerdown', outside, true);
  document.addEventListener('keydown', key, true);
  popState = {anchor, pop, outside, key, onClose};
  (pop.querySelector('[aria-pressed="true"]') || pop.querySelector(FOCUSABLE))?.focus({preventScroll: true});
  return closePopover;
}
export function closePopover(restore = true) {
  if (!popState) return;
  const {anchor, pop, outside, key, onClose} = popState;
  popState = null;
  document.removeEventListener('pointerdown', outside, true);
  document.removeEventListener('keydown', key, true);
  pop.classList.remove('open'); pop.hidden = true;
  anchor.setAttribute('aria-expanded', 'false');
  onClose?.();
  if (restore) anchor.focus({preventScroll: true});
}
export const popoverOpen = () => !!popState;

// toast(message): one pill at a time, 4 s, for the outcome of the viewer's own action (copied link, filter saved).
// Data alerts stay in notifications.
let toastTimer = null;
export function toast(message, {ms = 4000} = {}) {
  if (!hasDom()) return;
  let el = document.getElementById('toast');
  if (!el) { el = document.createElement('div'); el.id = 'toast'; el.className = 'toast'; el.setAttribute('role', 'status'); el.setAttribute('aria-live', 'polite'); document.body.append(el); }
  clearTimeout(toastTimer);
  el.textContent = String(message ?? '');
  el.hidden = false; el.classList.remove('open'); void el.offsetWidth; el.classList.add('open');
  toastTimer = setTimeout(() => { el.classList.remove('open'); setTimeout(() => { if (!el.classList.contains('open')) el.hidden = true; }, 300); }, ms);
}

// ---------------------------------------------------------------- hover detail (a stat cell's basis, as-of and source)
// A cell marked data-tip="Label\nbasis: ...\nas of ..." shows its lines in one floating tip on hover or keyboard focus,
// under the cell and clamped to the window. One element; no style attribute (the CSP), the CSSOM places it.
export const tipLines = text => String(text ?? '').split('\n').map(l => l.trim()).filter(Boolean);
const escTip = s => s.replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
let tipEl = null, tipFor = null, tipsMounted = false;
function hideTip() { tipEl?.remove(); tipEl = null; tipFor = null; }
function showTip(anchor) {
  const lines = tipLines(anchor.dataset.tip);
  if (!lines.length) return;
  hideTip();
  tipEl = document.createElement('div'); tipEl.className = 'tip'; tipEl.setAttribute('role', 'tooltip');
  tipEl.innerHTML = lines.map((l, i) => i ? `<span>${escTip(l)}</span>` : `<b>${escTip(l)}</b>`).join('');
  document.body.append(tipEl); tipFor = anchor;
  const a = anchor.getBoundingClientRect(), t = tipEl.getBoundingClientRect();
  const left = Math.max(8, Math.min(a.left, innerWidth - t.width - 8)), below = a.bottom + 6 + t.height < innerHeight;
  tipEl.style.left = `${left}px`; tipEl.style.top = `${below ? a.bottom + 6 : Math.max(8, a.top - t.height - 6)}px`;
}
export function mountTips() {
  if (!hasDom() || tipsMounted) return;
  tipsMounted = true;
  document.addEventListener('pointerover', e => { const el = e.target.closest?.('[data-tip]'); if (el === tipFor) return; hideTip(); if (el && e.pointerType !== 'touch') showTip(el); });
  document.addEventListener('focusin', e => { const el = e.target.closest?.('[data-tip]'); if (el) showTip(el); });
  document.addEventListener('focusout', hideTip);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') hideTip(); });
  document.addEventListener('scroll', hideTip, {passive: true, capture: true});
}

// ---------------------------------------------------------------- recent commands (the command bar's empty query)
export const RECENT_MAX = 5;
export function pushRecent(list, item, max = RECENT_MAX) {
  if (!item?.href || !item?.label) return list;
  const rec = {code: item.code || '', kind: item.kind || '', label: item.label, hint: item.hint || '', href: item.href, scope: item.scope || 'page'};
  return [rec, ...list.filter(r => r.href !== rec.href || r.label !== rec.label)].slice(0, max);
}
export function recentCommands() {
  try { const v = JSON.parse(store.get('desk.recent') || '[]'); return Array.isArray(v) ? v.filter(r => r?.href && r?.label).slice(0, RECENT_MAX) : []; } catch { return []; }
}
export const rememberCommand = item => store.set('desk.recent', JSON.stringify(pushRecent(recentCommands(), item)));
