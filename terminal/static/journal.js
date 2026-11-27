// Journal (docs/product/ui-spec.md "Journal"): the month's realized P&L on a calendar (one cell per Israel day), then what
// closed: closed positions (round trips, with what each cost), fills (single executions) and the costs against the
// stressed model the research assumed. Tapping a day narrows the list to it and opens its pack. Markup from
// GET /api/journal (lab/desk/pnl_calendar.py, lab/desk/journal_positions.py); nothing invented.
// Routes: #pnl (this month), #pnl/YYYY-MM (a month), #pnl/YYYY-MM-DD (a day, inside its month).
import * as M from './v2-model.js';
import {answerBlock, button, nsLine, segmented} from './v2-ui.js';
import {mountSegments} from './motion.js';
import {plain} from './terms.js';

const {esc, finite} = M;
export const JOURNAL_TZ = 'Asia/Jerusalem';
export const JOURNAL_REFRESH_MS = 60e3;
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const DAY = /^\d{4}-\d{2}-\d{2}$/, MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

const localDay = (now = M.NOW()) => new Date(now).toLocaleDateString('en-CA', {timeZone: JOURNAL_TZ});
// The route's month and day: a day route opens that day inside its month; a bad id is this month.
export function journalRoute(id, now = M.NOW()) {
  const s = typeof id === 'string' ? id : '';
  if (DAY.test(s) && MONTH.test(s.slice(0, 7))) return {month: s.slice(0, 7), day: s};
  if (MONTH.test(s)) return {month: s, day: null};
  return {month: localDay(now).slice(0, 7), day: null};
}
export const monthUrl = (month, tz = JOURNAL_TZ) => `/api/journal?month=${encodeURIComponent(month)}&tz=${encodeURIComponent(tz)}`;
export const dayUrl = (day, tz = JOURNAL_TZ) => `/api/journal?day=${encodeURIComponent(day)}&tz=${encodeURIComponent(tz)}`;

export function shiftMonth(month, delta) {
  const [y, m] = month.split('-').map(Number);
  const t = new Date(Date.UTC(y, m - 1 + delta, 1));
  return `${t.getUTCFullYear()}-${String(t.getUTCMonth() + 1).padStart(2, '0')}`;
}
const monthName = month => new Date(`${month}-15T12:00:00Z`).toLocaleDateString('en-GB', {month: 'long', year: 'numeric', timeZone: 'UTC'});
const dayName = day => new Date(`${day}T12:00:00Z`).toLocaleDateString('en-GB', {weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC'});

// A cell's P&L in a few characters: "+$12", "−$1.2k". The exact figure is in the cell's label.
export function compactUsd(v) {
  if (!finite(v)) return '';
  const a = Math.abs(v), sign = v < 0 ? '−' : v > 0 ? '+' : '';
  const body = a >= 1e6 ? `${+(a / 1e6).toFixed(1)}M` : a >= 1e4 ? `${Math.round(a / 1e3)}k` : a >= 1e3 ? `${+(a / 1e3).toFixed(1)}k` : a >= 10 ? Math.round(a) : a.toFixed(2);
  return `${sign}$${body}`;
}
const tone = v => !finite(v) || Math.abs(v) < 0.005 ? '' : v > 0 ? 'up' : 'down';

// Monday-first weeks covering the month: [{day, inMonth}] in rows of seven.
export function monthGrid(month) {
  const [y, m] = month.split('-').map(Number);
  const first = new Date(Date.UTC(y, m - 1, 1)), days = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const lead = (first.getUTCDay() + 6) % 7, cells = [];
  for (let i = 0; i < lead; i++) cells.push(null);
  for (let d = 1; d <= days; d++) cells.push(`${month}-${String(d).padStart(2, '0')}`);
  while (cells.length % 7) cells.push(null);
  return cells;
}

function cellHtml(day, cell, {today, selected}) {
  if (!day) return '<span class="jr-cell jr-pad" aria-hidden="true"></span>';
  const n = +day.slice(8), traded = cell && cell.trades > 0, future = day > today;
  const cls = ['jr-cell', traded ? `jr-${tone(cell.pnl) || 'flat'}` : cell?.fills ? 'jr-fills' : '', day === today ? 'jr-today' : '', day === selected ? 'jr-sel' : '', future ? 'jr-future' : ''].filter(Boolean).join(' ');
  const label = `${dayName(day)}: ${traded ? `${M.sUsd(cell.pnl)} realized, ${M.plural(cell.trades, 'closed position')}` : 'no closed positions'}${cell?.fills ? `, ${M.plural(cell.fills, 'fill')}` : ''}`;
  const body = `<b class="jr-n">${n}</b>${traded ? `<span class="jr-pnl ${tone(cell.pnl)}">${compactUsd(cell.pnl)}</span><span class="jr-k">${cell.trades}${cell.trades === 1 ? ' position' : ' positions'}</span>` : cell?.fills ? `<span class="jr-k">${M.plural(cell.fills, 'fill')}</span>` : ''}`;
  return future ? `<span class="${cls}" aria-label="${esc(dayName(day))}">${body}</span>`
    : `<a class="${cls}" href="#pnl/${day}" aria-label="${esc(label)}"${day === selected ? ' aria-current="date"' : ''}>${body}</a>`;
}

function stat(label, value, cls = '') {
  return `<div class="jr-stat"><span>${esc(label)}</span><b class="${cls}">${value}</b></div>`;
}

function totalsHtml(t) {
  const decided = (t.wins || 0) + (t.losses || 0), none = !t.trades;  // nothing closed: the P&L and the day counts are unknown, not zero
  return `<div class="jr-stats">${stat('Realized P&L', none ? '—' : M.sUsd(t.pnl), none ? '' : tone(t.pnl))}${stat('Closed positions', String(t.trades || 0))}`
    + `${stat('Win rate', decided ? `${Math.round(t.wins / decided * 100)}%` : '—')}${stat('Green / red days', none ? '—' : `<span class="up">${t.green_days || 0}</span> / <span class="down">${t.red_days || 0}</span>`)}`
    + `${stat('Best day', t.best ? `<a href="#pnl/${esc(t.best.day)}">${M.sUsd(t.best.pnl)}</a>` : '—', 'up')}${stat('Worst day', t.worst ? `<a href="#pnl/${esc(t.worst.day)}">${M.sUsd(t.worst.pnl)}</a>` : '—', 'down')}</div>`;
}

function accountsLine(by) {
  const rows = Object.entries(by || {}).filter(([, v]) => finite(v));
  return rows.length ? `<p class="jr-accounts">${rows.map(([k, v]) => `<span>${esc(k)} <b class="${tone(v)}">${M.sUsd(v)}</b></span>`).join('')}</p>` : '';
}

// The month's position quality in one strip: profit factor, average win against average loss, expectancy per trade, and
// the median MAE / MFE (how far positions went against and for us before they closed, from daily bars where we have them).
export function qualityHtml(q) {
  if (!q || !q.trades) return '';
  const pf = finite(q.profit_factor) ? q.profit_factor.toFixed(2) : q.avg_win != null ? 'no losses' : '—';
  const items = [['Profit factor', esc(pf), finite(q.profit_factor) ? (q.profit_factor >= 1 ? 'up' : 'down') : ''],
    ['Avg win / loss', `<span class="up">${finite(q.avg_win) ? M.sUsd(q.avg_win) : '—'}</span> / <span class="down">${finite(q.avg_loss) ? M.sUsd(q.avg_loss) : '—'}</span>`, ''],
    ['Expectancy', `${M.sUsd(q.expectancy)}<small> / position</small>`, tone(q.expectancy)]];
  if (q.excursions) items.push(['MAE / MFE', `<span class="${q.mae < 0 ? 'down' : ''}">${M.sPct(q.mae)}</span> / <span class="${q.mfe > 0 ? 'up' : ''}">${M.sPct(q.mfe)}</span><small> median, ${q.excursions} of ${q.trades} positions</small>`, '']);
  return `<dl class="jr-quality" aria-label="Position quality">${items.map(([k, v, c]) => `<div><dt>${k}</dt><dd class="${c}">${v}</dd></div>`).join('')}</dl>`;
}

const failedSources = sources => (Array.isArray(sources) ? sources : []).filter(s => s && s.status !== 'ok');
// A source's reason as served can name a file ("fill_splits.jsonl not found, ..."): the page says it in plain words and keeps the
// served text in the hover.
const FILE_WORD = /[\w.-]+\.(?:jsonl?|csv|db|sqlite)(?![\w])/i;
export function sourceReason(s) {
  const raw = String(s?.reason || s?.status || '').trim();
  if (!FILE_WORD.test(raw)) return {text: raw, raw: ''};
  return {text: /not found|missing|no such file|does not exist/i.test(raw) ? 'no record yet' : 'could not be read', raw};
}
const failedLine = failed => `<p class="v-empty warn-line">${failed.map(s => { const r = sourceReason(s); return `<span${r.raw ? ` tabindex="0" data-tip="${esc(r.raw)}"` : ''}>${esc(s.name)}: ${esc(r.text)}</span>`; }).join(' · ')}</p>`;

function calendarHtml(cal, {month, day, today}) {
  const nav = `<nav class="jr-nav" aria-label="Month"><a href="#pnl/${shiftMonth(month, -1)}" aria-label="Previous month">‹</a><h2>${esc(monthName(month))}</h2>`
    + `${month < today.slice(0, 7) ? `<a href="#pnl/${shiftMonth(month, 1)}" aria-label="Next month">›</a>` : '<span class="jr-nav-off" aria-hidden="true">›</span>'}`
    + `${month !== today.slice(0, 7) ? `<a class="jr-now" href="#pnl">Today</a>` : ''}</nav>`;
  if (cal === undefined) return `<section class="v-panel jr-cal" id="${month}">${nav}<p class="v-empty">Loading…</p></section>`;
  if (!cal || cal.error) return `<section class="v-panel jr-cal" id="${month}">${nav}<p class="v-empty warn-line" role="status">Journal read failed${cal?.error ? `: ${esc(cal.error)}` : ''}. ${button('Retry read', {size: 'sm', attrs: 'data-retry-journal'})}</p></section>`;
  const days = cal.days || {};
  const grid = monthGrid(month).map(d => cellHtml(d, d ? days[d] : null, {today, selected: day})).join('');
  const failed = failedSources(cal.sources);
  return `<section class="v-panel jr-cal" id="${month}">${nav}${totalsHtml(cal.totals || {})}${qualityHtml(cal.quality)}${accountsLine(cal.totals?.by_account)}`
    + `<div class="jr-grid" role="group" aria-label="${esc(monthName(month))} by day">${WEEKDAYS.map(w => `<span class="jr-wd" aria-hidden="true">${w}</span>`).join('')}${grid}</div>`
    + `${failed.length ? failedLine(failed) : ''}`
    + `<p class="jr-note">${esc(cal.note || '')} Days are Israel time.</p></section>`;
}

const hm = at => M.hmIL(at);
const side = t => t.direction === 'short' ? 'Short' : 'Long';
const bpn = v => finite(v) ? v.toFixed(1) : '—';
const bp = v => finite(v) ? `${v.toFixed(1)} bp` : '—';
const localDayOf = at => { const t = Date.parse(at); return Number.isFinite(t) ? new Date(t).toLocaleDateString('en-CA', {timeZone: JOURNAL_TZ}) : ''; };
export function holdText(h) {
  if (!finite(h)) return '';
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} min`;
  return h < 48 ? `${h.toFixed(h < 10 ? 1 : 0)} h` : `${Math.round(h / 24)} days`;
}

// What the position or trade was for: the sleeve that opened it, else its labelled state (M.sleeveText, #3007); a
// row served before the label existed keeps its tag.
const purpose = r => r.sleeve || r.attribution ? M.sleeveText(r) : r.tag ? M.shortName(r.tag) : '';
const strategyKey = p => p.sleeve || p.attribution || p.tag;

// The list's state lives here, not in the router: which view, and the three filters. A re-render keeps them.
export const journalView = {view: 'positions', sleeve: '', account: '', reason: ''};
export const VIEWS = [['positions', 'Closed positions'], ['trades', 'Fills'], ['costs', 'Costs']];
let last = null;  // the data the page rendered last, so a tap re-renders the list without a round trip

// One closed position: what it was, the prices and how long it was held, the net result, and what it cost against the model.
export function positionRow(p) {
  const what = `${side(p)} ${M.qty(p.qty)} ${esc(p.symbol || '—')}`;
  const hold = holdText(p.hold_hours);
  const over = finite(p.cost_bp) && finite(p.model_bp) && p.cost_bp > p.model_bp;
  const cost = p.basis === 'fee_only' || !finite(p.cost_bp) ? `costs ${M.usd(p.cost)} (fee only)`
    : `costs ${M.usd(p.cost)} · <span class="${over ? 'down' : ''}">${bp(p.cost_bp)}</span>${finite(p.model_bp) ? ` vs ${bp(p.model_bp)} assumed` : ''}`;
  // A perps position's funding (positive = received, already in the net); not read is said, never shown as zero.
  const funding = !('funding_basis' in p) ? '' : finite(p.funding) ? `<small>funding <span class="${tone(p.funding)}">${M.sUsd(p.funding)}</span></small>`
    : '<small>funding not read</small>';
  return `<li class="jr-trade jr-pos"><div class="jr-l"><b>${what}</b><span>${M.price(p.entry_price)} → ${M.price(p.exit_price)}${hold ? ` · held ${hold}` : ''}</span>`
    + `<small>${esc([p.account_label || p.venue || '', purpose(p), p.reason_label, `closed ${M.dayIL(p.closed_at)} ${hm(p.closed_at)}`].filter(Boolean).join(' · '))}</small></div>`
    + `<div class="jr-r"><b class="${tone(p.pnl)}">${M.sUsd(p.pnl)}</b><small>gross ${M.sUsd(p.gross)}</small><small>${cost}</small>${funding}</div></li>`;
}

const ROLE = {entry: 'opened a position', exit: 'closed a position'};
// One fill (Glossary: a trade is a round trip, one execution a fill) with its own fee and its slippage against the decision price (else the market mid).
export function tradeRow(f) {
  const buy = f.side === 'buy';
  const n = finite(f.notional) && f.notional > 0 ? f.notional : null;
  const slip = n && finite(f.shortfall) ? [f.shortfall / n * 1e4, 'vs decision price'] : n && finite(f.impact) ? [f.impact / n * 1e4, 'vs market mid'] : null;
  return `<li class="jr-fill jr-tr"><span class="jr-side ${buy ? 'up' : 'down'}">${buy ? 'Buy' : f.side === 'sell_short' ? 'Short' : 'Sell'}</span>`
    + `<span class="jr-l"><b>${M.qty(f.qty)} ${esc(f.symbol || '—')} @ ${M.price(f.price)}</b>`
    + `<small>${esc([f.account_label || f.venue || '', purpose(f), ROLE[f.role] || 'position still open', `${M.dayIL(f.at)} ${hm(f.at)}`].filter(Boolean).join(' · '))}</small></span>`
    + `<span class="jr-r"><b>${finite(f.fee) ? M.usd(f.fee) : '—'}</b><small>fee</small><small>${slip ? `<span class="${slip[0] > 0 ? 'down' : ''}">${slip[0] > 0 ? '+' : ''}${bp(slip[0])}</span> ${slip[1]}` : 'slippage not measured'}</small></span></li>`;
}

const optionList = (label, key, values, current) => `<label class="jr-filter"><span>${label}</span><select data-jr-filter="${key}" aria-label="${label}">`
  + `<option value="">All</option>${values.map(([v, l]) => `<option value="${esc(v)}"${v === current ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select></label>`;
const uniq = (rows, f) => [...new Map(rows.map(f).filter(([v]) => v)).entries()].sort((a, b) => a[1].localeCompare(b[1]));

// The positions that pass the filters (and the tapped day, when there is one).
export function filterPositions(rows, f, day = null) {
  return rows.filter(p => (!day || localDayOf(p.closed_at) === day) && (!f.sleeve || strategyKey(p) === f.sleeve)
    && (!f.account || p.account_label === f.account) && (!f.reason || p.reason === f.reason));
}

const VERDICT = {above: n => `Costs ran ${bp(n)} per side above what the backtests assume.`, below: n => `Costs ran ${bp(Math.abs(n))} per side below what the backtests assume.`,
  about: () => 'Costs ran about what the backtests assume.', too_few: () => 'Too few positions with a modelled cost to judge yet.'};
export const verdictText = r => r && r.verdict && VERDICT[r.verdict] ? VERDICT[r.verdict](r.gap_bp) : '';

// One row of the cost table: what was paid, the live cost per side and the modelled one.
function costRow(r) {
  const gap = finite(r.gap_bp) ? `<span class="${r.gap_bp > 1 ? 'down' : r.gap_bp < -1 ? 'up' : ''}">${r.gap_bp > 0 ? '+' : r.gap_bp < 0 ? '−' : ''}${Math.abs(r.gap_bp).toFixed(1)}</span>` : '—';
  return `<tr><th scope="row">${esc(r.label)}<small>${M.plural(r.positions, 'position')}${r.unmeasured ? ` · ${r.unmeasured} without slippage` : ''}</small></th>`
    + `<td>${M.usd(r.cost)}</td><td>${bpn(r.compared_bp ?? r.cost_bp)}</td><td>${bpn(r.model_bp)}</td><td>${gap}</td></tr>`;
}
function costTable(title, first, rows) {
  return rows.length ? `<h3 class="jr-h">${title}<small> · Live, Model and Gap in bp per side</small></h3><div class="jr-scroll"><table class="jr-costs"><thead><tr><th scope="col">${first}</th><th scope="col">Paid</th>`
    + `<th scope="col" title="Fee plus slippage or spread, per side, on positions that have a modelled cost">Live</th><th scope="col" title="The stressed cost the research gate assumed">Model</th>`
    + `<th scope="col" title="Live less assumed, in bp per side; positive is worse than assumed">Gap</th></tr></thead><tbody>${rows.map(costRow).join('')}</tbody></table></div>` : '';
}

export function costsHtml(c) {
  if (!c || !c.total) return nsLine('journal.costs');
  const t = c.total;
  const parts = `<p class="jr-bridge">Fees <b>${M.usd(t.fees)}</b> + slippage or spread <b>${M.usd(t.slippage)}</b> = paid <b>${M.usd(t.cost)}</b>`
    + `${finite(t.cost_bp) ? ` · ${bp(t.cost_bp)} per side on ${M.usd(t.notional)} traded` : ''}</p>`;
  const verdict = verdictText(t);
  return `${verdict ? `<p class="jr-verdict"><b>${esc(verdict)}</b></p>` : ''}${parts}${costTable('By market', 'Market', c.groups || [])}${costTable('By strategy', 'Strategy', c.sleeves || [])}`
    + `${(c.not_measured || []).map(x => `<p class="v-empty">${esc(x)}</p>`).join('')}`
    + `<details class="jr-more"><summary>How costs are measured</summary><p class="jr-note jr-flat">${esc(c.basis || '')} Positions without a modelled cost are in the paid column and left out of the comparison. `
    + `Alpaca stock commission is zero; Kalshi fees are the venue's own; perps funding is in each position's net where the venue's funding was read, never in the costs.</p></details>`;
}

// The list under the calendar: the view switch, the filters, and the rows. ``day`` narrows positions and trades to it.
export function ledgerHtml(j, day = null, f = journalView) {
  if (!j || !Array.isArray(j.positions)) return `<section class="v-panel jr-ledger"><div class="v-body">${nsLine('journal.positions', 'journal.costs')}</div></section>`;
  const failed = failedSources(j.sources);
  const head = `<header class="v-bar jr-bar">${segmented('jr-view', VIEWS, f.view, {label: 'Journal view', size: 'sm'})}</header>`;
  let body;
  if (f.view === 'costs') body = costsHtml(j.costs);
  else if (f.view === 'trades') {
    const rows = (j.trades || []).filter(t => !day || localDayOf(t.at) === day);
    body = `${day ? dayNote(day) : ''}${rows.length ? `<ul class="jr-list">${rows.map(tradeRow).join('')}</ul>` : '<p class="v-empty">No fills in this period.</p>'}`
      + `${j.trades_total > (j.trades || []).length ? `<p class="jr-note jr-flat">Newest ${(j.trades || []).length} of ${j.trades_total} fills.</p>` : ''}`;
  } else {
    const all = j.positions, rows = filterPositions(all, f, day);
    const filters = `<div class="jr-filters">${optionList('Strategy', 'sleeve', uniq(all, p => [strategyKey(p), purpose(p)]), f.sleeve)}`
      + `${optionList('Account', 'account', uniq(all, p => [p.account_label, p.account_label]), f.account)}${optionList('Why it closed', 'reason', uniq(all, p => [p.reason, p.reason_label]), f.reason)}</div>`;
    body = `${day ? dayNote(day) : ''}${filters}${rows.length ? `<ul class="jr-list">${rows.map(positionRow).join('')}</ul>` : `<p class="v-empty">${all.length ? 'No closed position matches. Clear a filter.' : 'No position closed in this period.'}</p>`}`
      + `${j.positions_total > all.length ? `<p class="jr-note jr-flat">Newest ${all.length} of ${j.positions_total} positions.</p>` : ''}`;
  }
  return `<section class="v-panel jr-ledger" aria-label="What closed">${head}<div class="v-body">${body}`
    + `${failed.length ? failedLine(failed) : ''}</div></section>`;
}
const dayNote = day => `<p class="jr-note jr-flat">Showing ${esc(dayName(day))}. <a href="#pnl/${esc(day.slice(0, 7))}">Show the whole month</a></p>`;

// Tapping a view or a filter re-renders only the list, in place: no route, no round trip.
function rerenderLedger() {
  const el = typeof document !== 'undefined' && document.querySelector('.jr-ledger');
  if (!el || !last) return;
  const focus = document.activeElement?.dataset?.jrFilter, tmp = document.createElement('div');
  tmp.innerHTML = ledgerHtml(last.cal?.journal, last.day);
  el.replaceWith(tmp.firstElementChild);
  mountSegments();
  if (focus) document.querySelector(`[data-jr-filter="${focus}"]`)?.focus();
}
if (typeof document !== 'undefined') {
  document.addEventListener('click', e => {
    const b = e.target.closest?.('[data-jr-view]');
    if (b) { journalView.view = b.dataset.jrView; rerenderLedger(); }
  });
  document.addEventListener('change', e => {
    const s = e.target.closest?.('[data-jr-filter]');
    if (s) { journalView[s.dataset.jrFilter] = s.value; rerenderLedger(); }
  });
}

// The day's pack: the analyst's brief, the P&L bridge (gross less fees is the realized net; each recorded account's
// value change against it, the rest being open positions, funding and transfers) and the settled-day reconciliation.
export function packHtml(p) {
  if (!p || typeof p !== 'object') return '';
  const b = p.brief, br = p.bridge || {}, eq = Array.isArray(br.equity) ? br.equity : [], r = p.reconciliation;
  const brief = b && b.headline ? `<p class="jr-brief"><span class="jr-kind">Analyst ${hm(b.at)}</span><b>${esc(b.headline)}</b>${b.sentiment ? ` <small>${esc(b.sentiment)}</small>` : ''}`
    + `${b.summary ? `<span>${esc(b.summary)}</span>` : ''}</p>` : '<p class="jr-brief"><span class="jr-kind">Analyst</span><small>No brief this day.</small></p>';
  const net = `<p class="jr-bridge">Gross <b class="${tone(br.gross)}">${M.sUsd(br.gross || 0)}</b> − fees <b>${M.usd(br.fees || 0)}</b> = realized <b class="${tone(br.realized)}">${M.sUsd(br.realized || 0)}</b></p>`;
  const accounts = eq.length ? `<ul class="jr-notes jr-eq">${eq.map(a => `<li><span class="jr-kind">${esc(a.account)}</span>${M.usd(a.start)} → ${M.usd(a.end)} `
    + `<b class="${tone(a.change)}">${M.sUsd(a.change)}</b><small> = realized ${M.sUsd(a.realized)} + open, funding, transfers ${M.sUsd(a.other)}${a.partial ? ' · so far' : ''}</small></li>`).join('')}</ul>` : '';
  const unbalanced = r && Array.isArray(r.unbalanced) ? r.unbalanced : [];
  const recon = !r ? '<small>not recorded</small>' : r.clean ? '<b class="up">clean</b>'
    : `<b class="down">${unbalanced.length ? `${M.plural(unbalanced.length, 'symbol')} unbalanced: ${esc(unbalanced.slice(0, 4).join(', '))}` : esc(r.status || 'not clean')}</b>`
      + `${finite(r.cash_residual) && r.cash_balanced === false ? ` <small>cash residual ${M.sUsd(r.cash_residual)}</small>` : ''}`;
  return `<h3 class="jr-h">Daily pack</h3><div class="jr-pack">${brief}${net}${accounts}<p class="jr-recon"><span class="jr-kind">Reconciled</span>${recon}<small> · UTC day</small></p></div>`;
}

// The day's own panel: its totals, the pack and the decisions. Its positions and trades are in the list above.
function dayHtml(body, day) {
  const head = `<header class="v-bar"><h2>${esc(dayName(day))}</h2></header>`;
  if (body === undefined) return `<section class="v-panel jr-day" id="${day}">${head}<p class="v-empty">Loading…</p></section>`;
  if (!body || body.error) return `<section class="v-panel jr-day" id="${day}">${head}<p class="v-empty warn-line" role="status">Day read failed${body?.error ? `: ${esc(body.error)}` : ''}. ${button('Retry read', {size: 'sm', attrs: 'data-retry-journal'})}</p></section>`;
  const t = body.totals || {};
  const decided = (t.wins || 0) + (t.losses || 0);
  const summary = `<div class="jr-stats jr-stats-day">${stat('Realized P&L', M.sUsd(t.pnl), tone(t.pnl))}${stat('Closed positions', String(t.trades || 0))}${stat('Won / lost', decided ? `<span class="up">${t.wins}</span> / <span class="down">${t.losses}</span>` : '—')}${stat('Fees', M.usd(t.fees))}${stat('Fills', String(t.fills || 0))}</div>`;
  const unmatched = Array.isArray(body.unmatched) && body.unmatched.length ? `<p class="v-empty">${M.plural(body.unmatched.length, 'close')} of positions opened before the records began: no P&L shown for ${body.unmatched.length === 1 ? 'it' : 'them'}.</p>` : '';
  const notes = Array.isArray(body.decisions) && body.decisions.length ? `<h3 class="jr-h">Decisions and events</h3><ul class="jr-notes">${body.decisions.map(d => `<li><span class="jr-kind">${esc(plain(d.kind || ''))}</span>${esc(plain(d.text || ''))}</li>`).join('')}</ul>` : '';
  return `<section class="v-panel jr-day" id="${day}">${head}<div class="v-body">${summary}${accountsLine(t.by_account)}${packHtml(body.pack)}${unmatched}${notes}</div></section>`;
}

// The first line: what closed this month, what it cost, and whether that is better or worse than the backtests assumed.
export function answerLine(cal, month) {
  if (!cal || cal.error) return '';
  const t = cal.totals || {}, c = cal.journal?.costs?.total;
  const n = t.trades || 0;
  const head = n ? `${monthName(month)}: ${M.plural(n, 'position')} closed, ${M.sUsd(t.pnl)} after fees${c && c.cost > 0 ? ` and ${M.usd(c.cost)} of costs` : ''}.`
    : `${monthName(month)}: no position closed yet.`;
  return answerBlock({headline: `${head} ${verdictText(c)}`.trim(), asof: cal.at ? `as of ${hm(cal.at)} IL` : '', asofTitle: 'Realized records, Israel time; the page re-reads every minute'});
}

// The page: the answer, the month's calendar, the list of what closed, then the tapped day (if any). ``cal`` / ``body``:
// undefined while loading, null or {error} on a failed read.
export function journalPage(state, id, now = M.NOW()) {
  const {month, day} = journalRoute(id, now), today = localDay(now);
  const cal = state?.months?.[month], body = day ? state?.days?.[day] : undefined;
  last = {cal, day};
  const ledger = cal && !cal.error ? ledgerHtml(cal.journal, day) : '';
  return `<div class="journal">${answerLine(cal, month)}<p class="jr-eq"><a href="#desk/equity" data-eq="total.ALL">Account equity since the first recorded day, by broker →</a></p>${calendarHtml(cal, {month, day, today})}${ledger}`
    + `${day ? dayHtml(body, day) : '<p class="jr-hint">Tap a day to narrow the list to it and see its pack.</p>'}</div>`;
}
