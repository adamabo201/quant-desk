// Trader room v2: page 5, Research (edges and sleeves, research decisions, evidence, saved experiments).
// Split out of v2-views.js (ADR 0024); v2-views.js re-exports everything here.
import * as M from './v2-model.js';
import {requestLink, REPO} from './request.js';
import * as D from './desk-model.js';
import {plain, verdictWord} from './terms.js';
import {FX, fx, provenanceHtml, panel, muted, nsLine, num, badge, key, vcode, spark, table, answerBlock, statStrip, delta, fold, folds, button} from './v2-ui.js';
import {marketRecords} from './v2-markets.js';
import {realMoneyLine, aprilTestBody, besideHtml} from './desk-view.js';
import {researchLens} from './ai-lens.js';
import {aiStrategyTrades, ratingsNone, NO_RATINGS} from './ai-strategy.js';

const {esc, finite, pp} = M;

// ---------------------------------------------------------------- 2 Alpha
export function matrix(a) {
  return `<span class="vm" aria-label="${esc((a.venues || []).map(v => `${M.venueName(v.id)} ${v.role}`).join(', '))}">${M.MATRIX.map(id => {
    const r = M.venueRole(a, id);
    return r ? vcode(id, r) : `<i class="vc off" aria-hidden="true">${esc(M.code(id))}</i>`;
  }).join('')}</span><span class="vm-compact">${(a.venues || []).map(v => vcode(v.id, v.role)).join('')}</span>`
    + `<span class="vm-tiny" title="${esc((a.venues || []).map(v => M.code(v.id)).join(' '))}">${(a.venues || []).slice(0, 1).map(v => vcode(v.id, v.role)).join('')}${(a.venues || []).length > 1 ? `<small>+${a.venues.length - 1}</small>` : ''}</span>`;
}

// What an alpha's empty gate means, by its state (audit #5: the PASS sleeves read "a risk overlay, not an edge").
export function gateNote(a) {
  if (a?.state === 'OVERLAY') return 'No gate: a risk overlay, not an edge.';
  if (a?.state === 'PASS') return 'Passed the research gate on its one-time unseen-data test; no forward gate applies.';
  if (a?.state === 'RESEARCH') return 'Not trading: no forward gate until it goes live.';
  return 'No gate served for this edge.';
}
// Only an explicit successful no-rule read proves absence; malformed values stay unavailable.
export const killText = a => finite(a?.risk?.kill) ? `${M.pct(a.risk.kill, 0)} drawdown`
  : a?.risk?.kill == null && a?.risk?.kill_basis === 'none' ? 'none' : 'loss limit unavailable';
// The AI sleeve's record of the analyst's exit calls (#80, #33): exit reviews the bot did not act on (they would close
// nothing it holds) and the ones the inbox rejected, with the alpha's benchmark basis. Null for other alphas.
export function aiReviewLine(a, desk) {
  if (a?.id !== 'ai-ideas') return null;
  const ai = D.aiBook(desk) || {}, ign = ai.exit_reviews_ignored, rej = desk?.analyst?.reviews?.rejected_total;
  const al = ai.alpha || {};
  const parts = [ign && finite(ign.n) ? `${ign.n} exit review${ign.n === 1 ? '' : 's'} ignored` : null, finite(rej) ? `${rej} rejected at the inbox` : null,
    al.basis ? `alpha vs SPY on the ${al.basis} basis${finite(al.n_all) ? ` (${al.n} of ${al.n_all} ideas)` : ''}${al.fallback_review ? ' · review the latest-trade fallback' : ''}` : null].filter(Boolean);
  const recent = (ign?.recent || []).slice(-3).map(r => [r.symbol, r.reason || r.why].filter(Boolean).join(': ')).join(' · ');
  return parts.length ? {text: parts.join(' · '), title: [recent && `Recent ignored: ${recent}`, ai.exit_reviews_ignored_error].filter(Boolean).join('\n')} : null;
}
// One muted line per served fact's `meta` (#160): its mode, source and time, or its failure in amber. Never inferred.
export function metaNote(label, meta, now = M.NOW()) {
  const m = M.metaLine(meta, now);
  return `<p class="v-empty${m.warn ? ' warn-line' : ''}"${m.title ? ` title="${esc(m.title)}"` : ''}>${esc(label)}: ${esc(m.text)}</p>`;
}
// The forward record of an Alpaca sleeve (#124/#137): the fill NAV's P&L only beside its status and its own date
// (#138 item 3), days live, the kill rule and the distance to it on the model NAV it reads, and each series' meta.
export function forwardRecordFacts(a, now = M.NOW(), {limit = true} = {}) {
  const r = M.forwardRecord(a, now);
  if (!r) return '';
  const chip = `<b class="st ${r.statusCls}" title="${esc(r.reason || '')}">${esc(r.statusLabel)}</b>`;
  const pnl = r.pnl == null ? '<span class="muted">no reconciled day yet</span>'
    : `${r.status === 'unavailable' ? 'last reconciled ' : ''}${num(r.pnl, M.sPct(r.pnl, 2))} <small>on ${esc(M.dayIL(r.pnlAt))}</small>`;
  const kill = r.kill == null ? esc(killText(a))
    : `${esc(M.pct(r.kill, 0))} drawdown${r.toKill == null ? '' : ` · <span class="${r.toKill <= 0.05 ? 'warn' : ''}">${esc(M.num(r.toKill * 100, 1))} pts away</span> <small>model ${esc(M.sPct(r.drawdown, 1))}</small>`}`;
  const gaps = r.gaps ? ` <small>${r.gaps} day${r.gaps === 1 ? '' : 's'} unavailable (gaps)</small>` : '';
  return `<h3>Forward record</h3><dl class="kv">
    <dt>Actual value</dt><dd>${chip} ${pnl}</dd>
    ${r.reason && r.status !== 'reconciled' ? `<dt>Why</dt><dd title="${esc(r.reason)}">${esc(M.clip(r.reason, 120))}</dd>` : ''}
    <dt>Planned value</dt><dd>${r.modelPnl == null ? '—' : num(r.modelPnl, M.sPct(r.modelPnl, 2))} <small>drives the loss limit</small></dd>
    <dt>Divergence</dt><dd>${r.divergence == null ? '—' : esc(M.sNum(r.divergence, 4))} <small>planned − actual</small></dd>
    <dt>Live</dt><dd>${r.daysLive == null ? '—' : `${r.daysLive} day${r.daysLive === 1 ? '' : 's'}`}${r.liveSince ? ` <small>since ${esc(M.dayIL(r.liveSince))}</small>` : ''}</dd>
    ${limit ? `<dt>Loss limit</dt><dd>${kill}</dd>` : ''}
    <dt>Records</dt><dd>${r.available} of ${r.n} reconciled${gaps}${r.fees != null ? ` <small>fees ${esc(M.usd(r.fees))}</small>` : ''}</dd></dl>
    ${metaNote('planned value', r.meta.model, now)}${metaNote('actual value', r.meta.fill, now)}${metaNote('divergence', r.meta.divergence, now)}`;
}
// The sleeve's dollar line (#3009, #3277): served `sleeve_dollars.sleeves.<id>`, never summed here. Alpaca strategy sleeves only;
// a sleeve with no line (crypto, scanners) shows nothing. `{error}` is a dash with its reason, `partial` names its unmarked symbols.
export function sleeveDollarsHtml(sd, id) {
  if (!sd || typeof sd !== 'object') return '';
  if (sd.error) return `<h3>Dollar line</h3><p class="v-empty warn-line" data-sleeve-dollars="${esc(id)}">— <small>${esc(M.clip(String(sd.error), 120))}</small></p>`;
  const l = sd.sleeves?.[id];
  if (!l || typeof l !== 'object') return '';
  const at = sd.as_of ? `as of ${M.dayIL(sd.as_of)} ${M.hmIL(sd.as_of)} IL` : 'time unknown';
  const usd2 = v => `$${Math.abs(v).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2})}`;  // a dollar line is exact to the cent
  const term = (op, name, v) => `${v < 0 ? '−' : op} ${name} ${usd2(v)}`;
  const whole = [l.allocation, l.realized, l.unrealized, l.fees].every(finite);
  const eq = whole ? `allocation ${usd2(l.allocation)} ${term('+', 'realized', l.realized)} ${term('+', 'unrealized', l.unrealized)} − fees ${usd2(l.fees)}` : 'dollar line incomplete';
  const nav = l.status === 'partial' || !finite(l.nav_usd) ? `· no NAV: ${(l.unmarked || []).join(', ') || 'a position'} unmarked` : `= NAV ${usd2(l.nav_usd)}`;
  const gap = finite(l.identity_gap) && l.identity_gap !== 0 ? ` <small class="warn" data-identity-gap>differs from the fill NAV by ${esc(usd2(l.identity_gap))}</small>` : '';
  return `<h3>Dollar line</h3><p data-sleeve-dollars="${esc(id)}">${esc(eq)} ${esc(nav)}${gap} <small class="muted">${finite(l.fills) ? `${l.fills} fill${l.fills === 1 ? '' : 's'} · ` : ''}${esc(at)}</small></p>`;
}
// BENCH311: context only, even if a future producer supplies a numeric difference or verified label.
export function forwardReferenceHtml(a, entry, {readFailed = false} = {}) {
  if (!M.hasForwardReference(a)) return '';
  const s = a.forward_benchmark || {}, status = M.forwardReferenceStatus(a, readFailed);
  const value = v => finite(v) ? esc(M.sPct(v, 2)) : 'unavailable';
  const count = v => finite(v) ? esc(String(v)) : 'unknown';
  const text = v => esc(v == null || v === '' ? 'unavailable' : String(v));
  const facts = pairs => `<dl class="kv">${pairs.map(([label,v]) => `<dt>${esc(label)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  const sources = r => facts([['Source',text([r?.provider,r?.feed,r?.quote_currency].filter(Boolean).join(' · '))],
    ['Basis',text([r?.basis,r?.adjustment,r?.cost_basis].filter(Boolean).join(' · '))],
    ['Read / retrieved',`${text(r?.read_at)} / ${text(r?.retrieved_at)}`],['Through / last',`${text(r?.through)} / ${text(r?.source_last)}`],
    ['Receipt',text([r?.receipt_status,r?.receipt,r?.provenance_reason].filter(Boolean).join(' · '))],
    ['Frame / file',`${text(r?.cache_sha256)} / ${text(r?.file_sha256)}`],
    ...(r?.error ? [['Source failure',text(r.error)]] : [])]);
  const leg = key => {
    const l = s[key] || {}, usable = status.usable && ['complete','partial','ended'].includes(l.state);
    return `<h4>Recorded ${key} return</h4>${facts([
      ['Return',`${value(usable ? l.sleeve_return : null)} · ${text(l.basis)}${l.basis_reason ? ` · ${text(l.basis_reason)}` : ''}`],
      ['Reference',`${text(s.declared?.symbol)} ${value(usable ? l.reference_return : null)} · same-date reference context`],
      ['Anchors',`${text(l.start)} → ${text(l.end)}`],
      ['Coverage',`${text(l.state)} · ${count(l.matched)} / ${count(l.expected)} sessions · ${count(l.gaps)} gaps · inception ${l.inception_covered === true ? 'covered' : l.inception_covered === false ? 'not covered' : 'unknown'}`],
      ['Maturity',text(l.maturity)],['Limitations',text(l.reason)],
    ])}`;
  };
  const cached = entry?.version === M.forwardReferenceVersion(a.forward_benchmark) ? entry : null;
  let detail = '<p class="v-empty">Open this disclosure to load dated records.</p>';
  if (cached?.status === 'loading') detail = '<p class="v-empty" role="status">Loading dated records…</p>';
  if (cached?.status === 'failed') detail = `<p class="v-empty warn-line" role="status">Dated records read failed: ${text(cached.error)} ${button('Retry dated records', {size: 'sm', attrs: 'id="forward-reference-retry" data-forward-reference-retry'})}</p>`;
  if (cached?.status === 'loaded') {
    const series = cached.detail.series;
    const columns = ['date','session','fill_nav','model_nav','reference_close','status','capital_flow'];
    const names = ['Valuation date','Session','Actual value','Planned value','Reference close','Status','Capital flow'];
    const rows = status.usable ? series.rows : [];
    detail = status.usable ? `<p class="cap">Dated records: ${rows.length} · undated ${count(series.undated_records)} · ${series.truncated === false ? 'full retained epoch' : series.truncated === true ? 'truncated' : 'truncation unknown'}.</p>`
      + (rows.length ? `<details data-research-disclosure="reference-rows:${esc(a.id)}"><summary>Valuation rows · ${rows.length}</summary><div class="tbl-wrap"><table class="tbl"><thead><tr>${names.map(n=>`<th>${n}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${columns.map(c=>`<td>${text(Array.isArray(row) ? row[series.columns.indexOf(c)] : null)}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details>` : '<p class="v-empty">No dated records served.</p>') : '<p class="v-empty">Dated records unavailable for this source state.</p>';
  }
  return `<details class="research-saved forward-reference" data-research-disclosure="reference:${esc(a.id)}" data-forward-reference="${esc(a.id)}"><summary>Reference context · ${cached?.status === 'failed' ? 'dated read failed · ' : ''}${esc(status.text)}</summary>
    <p class="v-empty${status.usable ? '' : ' warn-line'}" role="status">Job ${text(s.job ? s.job.status || 'unrun' : null)} · last successful read ${text(s.job?.ok_at)} · fact ${text(s.meta?.status)}${status.reason ? `: ${text(status.reason)}` : ''} · observed ${text(s.meta?.as_of)} · ${text(s.meta?.source)}</p>
    <p class="cap">Strategy mark basis unverified. Recorded model/fill returns use the trader’s marking path; dividends are not credited and ex-date drops are booked at the open run. Same-date reference context is not a matched-basis comparison. No promotion or order authority.</p>
    ${facts([['Declared',`${text(s.declared?.symbol)} · ${text(s.declared?.file)} · ${text(s.declared?.file_sha256)}${s.declared?.error ? ` · ${text(s.declared.error)}` : ''}`],['Epoch',`${text(s.epoch?.inception)} · config ${text(s.epoch?.config_hash)}`]])}
    ${leg('fill')}${leg('model')}<h4>Reference source</h4>${sources(s.reference)}
    ${s.secondary ? `<h4>Additional reference context</h4>${facts([['Return',`${text(s.declared?.symbol)} ${value(status.usable && !s.secondary.error && !['missing','failed','stale'].includes(s.secondary.status) ? s.secondary.return : null)} · fill anchors ${text(s.fill?.start)} → ${text(s.fill?.end)}`]])}${sources(s.secondary)}` : ''}
    ${detail}</details>`;
}
// Reciprocal of the Desk's owner links: each position this alpha holds, linked to its Positions row (`#desk/<symbol>`,
// SYNC-20260926-C12). The first POSITION_LINKS show; the rest are one link to the Desk.
export const POSITION_LINKS = 6;
export function positionLinks(pos) {
  const syms = [...new Map((pos || []).filter(p => p?.symbol).map(p => [p.symbol, p])).values()];
  if (!syms.length) return '';
  const more = syms.length - POSITION_LINKS;
  return syms.slice(0, POSITION_LINKS).map(p => `<a href="${esc(M.routeFor('position', p.symbol))}" title="${esc(`${p.symbol} on ${M.venueName(p.venue)}: its row on Desk`)}">${esc(M.displayName(p))} → Desk</a>`).join('')
    + (more > 0 ? `<a href="#desk/positions">+${more} more → Desk</a>` : '');
}
// The road to real money for one sleeve, from the same card the Desk reads (desk-model sleeveCards): its sessions against the
// 126-session bar, its return against T-bills, how it sits against its backtest and what would flip it.
export function roadHtml(c) {
  if (!c) return '';
  const days = finite(c.days) ? ` over ${Math.round(c.days)} d` : '';
  const rows = [
    ['Record', c.sessions != null ? `${c.sessions} of ${D.RECORD_BAR} ${esc(c.basis)} sessions` : 'no forward sessions yet'],
    ['Against T-bills', finite(c.excess) ? `${num(c.excess, pp(c.excess))} <small>${M.sPct(c.vsFill, 2)} against T-bills ${M.sPct(c.cash, 2)}${days}${c.vsAsOf ? `, as of ${esc(M.dayIL(c.vsAsOf))}` : ''}</small>` : `<span class="muted">unavailable: ${esc(c.vsWhy)}</span>`],
    ['Against its benchmark', c.beside?.bench != null ? `${num(c.beside.own, M.sPct(c.beside.own, 1))} <small>${esc(c.beside.name)} ${esc(M.sPct(c.beside.bench, 1))} over the same ${c.beside.sessions ?? ''} sessions${c.beside.start && c.beside.end ? `, ${esc(M.shortDay(c.beside.start))} to ${esc(M.shortDay(c.beside.end))}` : ''}</small>`
      : `<span class="muted">unavailable: ${esc(c.beside?.benchWhy || 'no benchmark is served for this strategy')}</span>`],
    c.drift && ['Against backtest', c.drift.flag ? `<b class="st st-drift" title="${esc(c.drift.title)}">Behind backtest${c.drift.since ? ` since ${esc(M.dayIL(c.drift.since))}` : ''}</b>` : `<span title="${esc(c.drift.title)}">${esc(c.drift.nth)} pct of backtest</span>`],
    c.cost && ['Costs', `<span${c.cost.bad ? ' class="down"' : ''} title="${esc(c.cost.title)}">${esc(c.cost.text)}${c.cost.flag ? ` · ${esc(c.cost.flag)}` : ''}</span>`],
    c.flip && ['Nearest flip', esc(c.flip)]].filter(Boolean);
  return `<h3>Road to real money</h3><dl class="kv" data-sleeve-road="${esc(c.id)}">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;
}
// A strategy's own orders and fills (#3007): the Journal's rows filtered to it (GET /api/journal?sleeve=<id>), read
// when the fold opens (v2.js loadSleeveOrders). Entries: {status: 'loading' | 'loaded' | 'failed', data, error}.
export const sleeveOrders = {};
const orderRef = id => id ? `<span class="mono" title="${esc(id)}">${esc(String(id).slice(0, 8))}</span>` : '<span class="muted">—</span>';
const when = t => `<span title="${esc(t || '')}">${esc(M.dayIL(t))} ${esc(M.hmIL(t))}</span>`;
const POSITION_COLS = [
  {h: 'Closed', p: 1, cell: p => when(p.closed_at)},
  {h: 'Position', p: 1, cell: p => `${esc(p.direction === 'short' ? 'Short' : 'Long')} ${esc(M.qty(p.qty))} ${esc(p.symbol || '—')}`},
  {h: 'Entry → exit', p: 2, n: 1, cell: p => `${esc(M.price(p.entry_price))} → ${esc(M.price(p.exit_price))}`},
  {h: 'Opened', p: 3, cell: p => when(p.opened_at)},
  {h: 'Fees', p: 2, n: 1, cell: p => esc(M.usd(p.fees))},
  {h: 'Realized', p: 1, n: 1, cell: p => finite(p.pnl) ? `<span class="${M.tone(p.pnl)}">${esc(M.sUsd(p.pnl))}</span>` : '—'},
  {h: 'Why closed', p: 2, cell: p => esc(p.reason_label || '—')},
  {h: 'Order', p: 3, title: 'The closing order id', cell: p => orderRef(p.exit_order)}];
const FILL_COLS = [
  {h: 'When', p: 1, cell: f => when(f.at)},
  {h: 'Side', p: 1, cell: f => esc(M.sideLabel(f.side))},
  {h: 'Fill', p: 1, n: 1, cell: f => `${esc(M.qty(f.qty))} ${esc(f.symbol || '—')} @ ${esc(M.price(f.price))}`},
  {h: 'Fee', p: 2, n: 1, cell: f => finite(f.fee) ? esc(M.usd(f.fee)) : '—'},
  {h: 'Role', p: 3, cell: f => esc(f.role === 'entry' ? 'opened' : f.role === 'exit' ? 'closed' : 'still open')},
  {h: 'Order', p: 2, cell: f => orderRef(f.order_id)}];
export function sleeveOrdersHtml(id, entry = sleeveOrders[id]) {
  const head = `<details class="research-saved sleeve-orders" data-research-disclosure="orders:${esc(id)}" data-sleeve-orders="${esc(id)}">`;
  const d = entry?.status === 'loaded' ? entry.data : null, t = d?.totals;
  const summary = t ? `Orders and fills · ${M.plural(t.positions, 'closed position')} · realized ${M.sUsd(t.realized)}` : 'Orders and fills';
  let body = '<p class="v-empty">Open to read this strategy\'s closed positions and fills from the Journal.</p>';
  if (entry?.status === 'loading') body = '<p class="v-empty" role="status">Loading orders and fills…</p>';
  if (entry?.status === 'failed') body = `<p class="v-empty warn-line" role="status">Orders and fills read failed: ${esc(entry.error || 'unavailable')} ${button('Retry', {size: 'sm', attrs: `data-sleeve-orders-retry="${esc(id)}"`})}</p>`;
  if (t) {
    const shown = d.positions || [], fills = d.fills || [];
    const failed = (d.sources || []).filter(s => s && s.status && s.status !== 'ok');
    body = `<p class="cap" data-sleeve-totals>${esc(M.plural(t.positions, 'closed position'))} · realized <b class="${M.tone(t.realized)}">${esc(M.sUsd(t.realized))}</b> after ${esc(M.usd(t.fees))} fees · ${esc(M.plural(t.fills, 'fill'))} · as of ${esc(M.dayIL(d.at))} ${esc(M.hmIL(d.at))} IL</p>`
      + (d.positions_total > shown.length ? `<p class="cap">Newest ${shown.length} of ${d.positions_total} positions shown; the totals cover all ${d.positions_total}.</p>` : '')
      + (failed.length ? `<p class="v-empty warn-line">Not read: ${esc(failed.map(s => `${s.name}${s.reason ? ` (${s.reason})` : ''}`).join('; '))}</p>` : '')
      + table(POSITION_COLS, shown, {empty: 'No closed position yet.'})
      + `<details data-research-disclosure="fills:${esc(id)}"><summary>Fills · ${fills.length}${d.fills_total > fills.length ? ` of ${d.fills_total}` : ''}</summary>${table(FILL_COLS, fills, {empty: 'No fill yet.'})}</details>`
      + '<p class="cap">One rule names a fill\'s strategy here, on Trades and in the Journal: the sleeve with the largest share of its order. Unattributed and reconcile fills are in no strategy\'s list.</p>';
  }
  return `${head}<summary>${esc(summary)}</summary>${body}</details>`;
}
// The strategy sheet (#3686): the opened row of a strategy with a fill record. Answer, then its two charts (against its backtest, against its
// loss limit), then what it costs and holds; the rest stays under "More". Served fields only (`D.sheetReading`); a dash says why.
function strategySheet(a, desk, chartContext, more) {
  const r = D.sheetReading(a), ff = a.forward_fill, dash = why => `<p class="v-empty" data-sheet-dash>— <small>${esc(why)}</small></p>`;
  const stopped = a.sleeve_state === 'killed' || a.state === 'FAILING', paused = M.isPaused(a, desk) ? pausedNote(a, desk) : '';
  const lead = paused || (stopped && a.next?.text ? plain(a.next.text).replace(/^./, c => c.toUpperCase()).replace(/\.$/, '') : '');
  const at = v => v ? `${M.dayIL(v)} ${M.hmIL(v)} IL` : '';
  const k = r.kill, rg = r.range, b = r.beside, limitOf = finite(a.risk?.kill) ? M.pct(a.risk.kill, 0) : '—';
  const cells = [
    {key: 'fill', label: 'Actual value', value: r.fill === null ? null : num(r.fill, M.sPct(r.fill, 2)), why: r.fillWhy, basis: 'return after fees since its record began', asof: at(r.fillAt), src: ff.meta?.source,
      delta: r.sessions === null ? null : {text: M.plural(r.sessions, 'session'), tone: '', basis: r.since ? `since ${M.dayIL(r.since)}` : ''}, title: r.estimated && `Estimated: ${r.estimated}`},
    {key: 'range', label: 'In its backtest range', value: rg ? D.nth(rg.percentile) : null, why: r.rangeWhy, basis: `percentile of ${rg?.windows ?? 'its'} same-length backtest windows`, asof: at(r.fillAt),
      delta: rg ? {text: M.plural(rg.days, 'day'), tone: '', basis: `5th ${finite(rg.p5) ? M.sPct(rg.p5, 1) : '—'} · median ${finite(rg.p50) ? M.sPct(rg.p50, 1) : '—'}`} : null, warn: rg?.verdict === 'below'},
    {key: 'limit', label: 'Loss limit used', value: k.used === null ? null : `${k.estimated ? '≈' : ''}${M.pct(k.used, 0)}`, why: r.killWhy, basis: 'planned value drawdown over its loss limit', asof: at(k.at),
      meter: k.used === null ? null : {value: k.used, tone: k.used >= .5 ? 'warn' : '', label: 'Share of the loss limit used'}, warn: k.used !== null && k.used >= .5,
      delta: k.drawdown === null ? null : {text: `${M.sPct(k.drawdown, 1)} of ${limitOf}`, tone: '', basis: ''}},
    {key: 'beside', label: b.name === 'benchmark' ? 'Benchmark' : b.name, value: b.bench === null ? null : num(b.bench, M.sPct(b.bench, 1)), why: b.benchWhy, basis: 'same sessions, as context', title: b.title,
      delta: b.bills === null ? null : {text: `T-bills ${M.sPct(b.bills, 1)}`, tone: '', basis: ''}},
  ];
  const noLine = dash(ff.reason || 'fewer than two reconciled days, so no line yet');
  const range = r.points < 2 ? noLine
    : `<div class="chart ch-range" data-chart="alpha-range" data-id="${esc(a.id)}"></div><p class="cap">Solid: actual value, after fees, since ${esc(M.dayIL(ff.since))}; a gap is a day that could not be reconciled, never 0.${rg ? ` Dots at the last day: the 5th percentile (lower) and the median of the ${rg.windows} backtest windows of ${M.plural(rg.days, 'day')}, after the backtest's costs, before T-bills.` : ` ${esc(r.rangeWhy)}.`}</p>`;
  const ref = M.modelKillReference(a, desk, chartContext);
  const boundary = ref.status === 'unsupported' ? '' : ref.status === 'available'
    ? `<p class="cap">Loss limit line: ${esc(ref.level < .001 ? ref.level.toPrecision(3) : ref.level.toFixed(3))} planned value, as of <span title="${esc(ref.at)}">${esc(at(ref.at))}</span>. The current level, not drawn back in time; not a broker stop.</p>`
    : `<p class="cap">Loss limit line unavailable: ${esc(ref.reason)}.</p>`;
  const live = a.risk?.live, sp = x => esc(M.sPct(x, 1));
  const limitFacts = `<dl class="kv"><dt>Rule</dt><dd>${esc(killText(a))}</dd>
    <dt>Drawdown</dt><dd>${finite(a.risk?.drawdown) ? sp(a.risk.drawdown) : '—'} <small>planned value${a.risk?.as_of ? `, as of ${esc(at(a.risk.as_of))}` : ''}</small></dd>
    <dt>Estimate now</dt><dd>${live && finite(live.drawdown_est) ? `${sp(live.drawdown_est)}${finite(live.pp_left) ? ` · ${esc(M.num(Math.abs(live.pp_left) * 100, 1))} pp ${live.pp_left >= 0 ? 'left' : 'through'}` : ''} <small>${esc(at(live.at))}</small>` : '—'}</dd></dl>`;
  const limit = (M.useFillChart(a) ? `<div class="chart ch-cross" data-chart="alpha" data-id="${esc(a.id)}"></div><p class="cap">Solid: actual value. Dashed: planned value, which the loss limit reads. Lower pane: planned minus actual.</p>`
    : (a.forward?.series || []).length > 2 ? `<div class="chart ch-alpha" data-chart="alpha" data-id="${esc(a.id)}"></div><p class="cap">Planned value, cumulative return since ${esc(M.dayIL(a.forward.since))}.</p>` : noLine)
    + boundary + limitFacts + '<p class="cap" data-sheet-reads>The limit reads planned value, not actual value.</p>';
  const cost = D.costLine(a.cost);
  const dollars = sleeveDollarsHtml(desk?.sleeve_dollars, a.id).replace('<h3>Dollar line</h3>', '') || dash('no dollar line is served for this strategy');
  const costs = `<dl class="kv"><dt>Dollar line</dt><dd>${dollars}</dd>
    <dt>Real cost</dt><dd>${cost ? `<span class="${cost.bad ? 'warn' : ''}" title="${esc(cost.title)}">${esc(cost.text)}${cost.flag ? ` · ${esc(cost.flag)}` : ''}</span>` : '<span class="muted">— no cost record is served</span>'}</dd>
    <dt>Allocation</dt><dd>${a.allocation != null ? esc(M.pct(a.allocation, 0)) : '—'}${a.cap ? ` <small title="${esc(a.cap.reason || '')}">${esc(M.capText(a.cap))}</small>` : ''}</dd>${paused ? `<dt>Paused</dt><dd>${esc(paused)}</dd>` : ''}</dl>`;
  return `<div class="strat-sheet" data-sheet="${esc(a.id)}"><p class="strat-sheet-answer" data-sheet-answer>${esc(D.sheetSentence(r, lead))}</p>${statStrip(cells, {label: `${M.shortName(a.id)} key figures`, cls: 'strat-sheet-stats'})}
    <div class="strat-sheet-charts"><section class="strat-sheet-block" data-sheet-block="backtest"><h3>Against its backtest</h3>${range}</section><section class="strat-sheet-block" data-sheet-block="limit"><h3>Against its loss limit</h3>${limit}</section></div>
    <section class="strat-sheet-block" data-sheet-block="costs"><h3>What it costs and holds</h3>${costs}</section>${fold(`sheet-more:${a.id}`, 'More', more)}</div>`;
}
function alphaDetail(a, desk, chartContext = {}, referenceEntry, card = null) {
  const pos = M.positionsFor(desk, a.id);
  const fwd = M.hasFillRecord(a), forward = M.forwardHeadline(a,desk);
  const scanner = ['USD per contract','USD per $1 set','return per $1 notional'].includes(a.forward?.unit);
  const gate = (a.gate || []).length ? `<ul class="gate">${a.gate.map(g => `<li class="${g.ok ? 'ok' : ''}"><i aria-hidden="true">${g.ok ? '✓' : '·'}</i>${esc(M.gateText(g))}</li>`).join('')}</ul>` : `<p class="muted">${esc(gateNote(a))}</p>`;
  const lean = (a.leanings || []).length ? `<h3>Leanings</h3><ul class="chips">${a.leanings.map(l => `<li class="${l.in ? 'in' : ''}" title="${esc(finite(l.distance_pct) ? `${M.sPct(l.distance_pct)} vs its SMA` : `momentum ${M.sPct(l.momentum)}`)}">${esc(l.asset.replace('/USD', ''))} <b>${l.in ? 'IN' : 'OUT'}</b></li>`).join('')}</ul>` : '';
  // A hedge whose state is unknown (a failed hedge run or Kalshi read) shows the failure, never last-good figures (#80).
  const unknown = a.hedge_state === 'unknown' ? `<p class="v-empty warn-line">Hedge unknown: ${a.failed_at ? `failed at ${esc(M.hmIL(a.failed_at))} IL` : 'the last run failed'}; nothing from the last good run is shown.</p>` : '';
  const ai = aiReviewLine(a, desk);
  const sheet = M.hasFillRecord(a) && !M.isAiSleeve(a);
  const allocation = `${a.allocation != null ? M.pct(a.allocation, 0) : '—'}${a.cap ? ` <small title="${esc(a.cap.reason || '')}">${esc(M.capText(a.cap))}</small>` : ''}`;
  const ask = requestLink({page: 'Alpha', row: `${a.name} (${a.id})`, values: [['state', a.state], ['forward', a.forward?.n ? `n ${a.forward.n}, ${M.fwdPnl(a.forward)}, t ${finite(a.forward.t) && (!scanner || a.forward.events >= 10) ? M.sNum(a.forward.t, 2) : '—'}` : 'none'],
    ['unseen-data Sharpe', finite(a.backtest?.holdout_sharpe) ? M.num(a.backtest.holdout_sharpe) : '—'], ['allocation', a.allocation != null ? M.pct(a.allocation, 0) : '—'], ['loss limit rule', killText(a)], ['next', a.next?.text]],
    at: desk?.at, release: desk?.source}, 'Ask about this edge →');
  const facts = `${unknown}<p class="hyp">${esc(plain(a.hypothesis))}</p>
    <dl class="kv"><dt>Venues</dt><dd>${matrix(a)}</dd><dt>Structure</dt><dd>${esc(M.structureText(a))}</dd>${sheet ? '' : `<dt>Allocation</dt><dd>${allocation}</dd>`}
    ${fwd ? '' : `<dt>Loss limit</dt><dd>${esc(killText(a))}</dd>`}<dt>Backtest</dt><dd>${finite(a.backtest?.holdout_sharpe) ? `unseen-data Sharpe ${M.num(a.backtest.holdout_sharpe)} · t ${M.num(a.backtest.t)} · luck-adjusted Sharpe ${M.num(a.backtest.dsr)}` : 'none'}</dd>
    ${a.forward?.n && !fwd ? `<dt>Forward</dt><dd>${esc(forward.text)} <small>${esc(forward.secondary || forward.title)}</small></dd>` : ''}
    ${ai ? `<dt>Exit calls</dt><dd title="${esc(ai.title)}">${esc(ai.text)}</dd>` : ''}
    ${tStat(a) ? `<dt>t-stat</dt><dd>${tStat(a)} <small>forward, not a probability of success</small></dd>` : ''}
    <dt>Next</dt><dd>${esc(plain(a.next?.text || '—'))}${a.next?.at ? ` <small>${M.hmIL(a.next.at)} IL · ${M.hmET(a.next.at)}</small>` : ''}</dd></dl>
    ${roadHtml(card)}${fwd ? forwardRecordFacts(a, M.NOW(), {limit: !sheet}) : ''}${sheet ? '' : sleeveDollarsHtml(desk?.sleeve_dollars, a.id)}${forwardReferenceHtml(a, referenceEntry, chartContext)}${sleeveOrdersHtml(a.id)}<h3>Gate</h3>${gate}${lean}
    <p class="links"><button type="button" class="link-btn" data-subject="strategy:${esc(a.id)}">What is this</button>${positionLinks(pos)}<a href="#execution">orders → Execution</a>${a.experiment ? `<a href="#research/${esc(a.experiment)}">${esc(a.experiment)} → Research</a>` : ''}${ask}</p>`;
  if (sheet) return strategySheet(a, desk, chartContext, facts);
  const hasFwd = (a.forward?.series || []).length > 2;
  const fr = fwd && M.forwardRecord(a);
  const chart = fwd && M.useFillChart(a) ? `<div class="chart ch-cross" data-chart="alpha" data-id="${esc(a.id)}"></div><p class="cap">Solid: broker fills, actual value net of fees | Dashed: risk model, planned value (drives the loss limit) | Lower pane: planned minus actual. Realized net of fees from ${esc(M.dayIL(fr.since))}; A gap is a day that could not be reconciled, never 0.</p>`
    : hasFwd ? `<div class="chart ch-alpha" data-chart="alpha" data-id="${esc(a.id)}"></div><p class="cap">Forward cumulative P&L (${esc(M.unitText(a.forward.unit))}) since ${M.dayIL(a.forward.since)}${a.backtest?.expected ? '; dashed: the unseen-data test\'s expected path' : ''}.</p>` : `<p class="v-empty">No forward record yet.</p>`;
  const reference=M.modelKillReference(a,desk,chartContext);
  const boundary=reference.status === 'unsupported' ? '' : reference.status === 'available'
    ? `<p class="cap">Current planned-value loss limit: ${esc(reference.level < .001 ? reference.level.toPrecision(3) : reference.level.toFixed(3))} value${M.useFillChart(a) ? '' : ` (${esc(M.sPct(reference.cumulative,1))} cumulative)`} · as of <span title="${esc(reference.at)}">${esc(Number.isFinite(Date.parse(reference.at)) ? `${M.dayIL(reference.at)} ${M.hmIL(reference.at)} IL` : reference.at)}</span>. Current level, not historical; neither a broker stop nor a actual-value trigger.</p>`
    : `<p class="cap">Model loss limit boundary unavailable: ${esc(reference.reason)}.</p>`;
  return `<div class="split"><div>${chart}${boundary}</div><div class="vfacts">${facts}</div></div>${aiStrategyTrades(a, desk)}`;
}

// The forward t-statistic, unless a scanner has too few events for one to mean anything.
const tStat = a => finite(a.forward?.t) && (!['USD per contract','USD per $1 set','return per $1 notional'].includes(a.forward?.unit) || a.forward.events >= 10) ? M.sNum(a.forward.t, 1) : null;


// ---------------------------------------------------------------- 5 Research
// Optional, reviewed record projection; never an approval or dispatch mechanism (#368).
// Keep this in the already-served module until the backend owns any new asset/API route.
// Presence needs non-whitespace content; return the original bytes for exact scope matching.
const decisionText = value => typeof value === 'string' && value.trim() ? value : '';
const decisionRows = value => Array.isArray(value) ? value.filter(row => row && typeof row === 'object' && !Array.isArray(row)) : [];
const decisionRevision = value => typeof value === 'string' && value.length === 40 && /^[0-9a-f]{40}$/.test(value);
const decisionTime = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/.test(value)
  && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 19) === value.slice(0, 19);
function decisionSourceUrl(value) {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    if (url.origin !== 'https://github.com' || url.username || url.password || url.search
      || !url.pathname.startsWith('/example-owner/polymarket-research-desk/')) return null;
    const path = url.pathname.slice('/example-owner/polymarket-research-desk/'.length);
    return /^(?:issues|pull)\/\d+$/.test(path) && (!url.hash || /^#(?:issuecomment|discussion_r|pullrequestreview)-\d+$/.test(url.hash))
      || /^blob\/[0-9a-f]{40}\/[A-Za-z0-9_./-]+$/.test(path) && !url.hash
      || /^actions\/runs\/\d+$/.test(path) && !url.hash ? url.href : null;
  } catch { return null; }
}
function decisionSource(value, label = 'Source record') {
  const url = decisionSourceUrl(value);
  return url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>` : '<span class="muted">Source unavailable</span>';
}
// These checks describe the supplied attestation; the browser cannot authenticate an owner message.
// A GitHub login alone is insufficient: both agents can post through the owner's account.
function decisionResponse(response, record) {
  const event = response.source_event || {}, attestation = response.attestation || {};
  const provenance = event.kind === 'direct_owner_message' && event.actor === 'owner'
    && decisionText(event.event_id) && decisionTime(event.at) && decisionSourceUrl(event.url)
    && decisionText(attestation.reviewer) && decisionTime(attestation.at) && decisionSourceUrl(attestation.url);
  const complete = provenance && decisionText(response.id) && decisionTime(response.at)
    && ['approve', 'reject', 'defer'].includes(response.response) && decisionText(response.reason)
    && Number.isInteger(response.reviewed_revision) && response.reviewed_revision > 0
    && decisionRevision(response.reviewed_source_revision) && decisionText(response.reviewed_scope);
  const current = complete && response.reviewed_revision === record.revision
    && response.reviewed_source_revision === record.source_revision && response.reviewed_scope === record.requested_scope;
  const verified = complete && record.projection?.owner_event_verification === 'verified';
  return {record: response, complete: !!complete, current: !!current, verified: !!verified};
}
export function researchDecisionState(record, now = M.NOW()) {
  if (!record || typeof record !== 'object' || Array.isArray(record)) return {status: 'Record unavailable', responses: []};
  const responses = Array.isArray(record.responses) ? record.responses.map(response => decisionResponse(
    response && typeof response === 'object' && !Array.isArray(response) ? response : {}, record)) : [];
  const provenance = record.schema_version === 1 && decisionText(record.id) && Number.isInteger(record.revision) && record.revision > 0
    && decisionRevision(record.source_revision) && decisionTime(record.as_of) && decisionTime(record.expires_at)
    && decisionSourceUrl(record.source_url) && decisionText(record.requested_scope);
  let status = 'Owner response absent';
  const latest = responses.at(-1);
  if (!provenance || !Array.isArray(record.responses)) status = 'Record provenance incomplete';
  else if (!Number.isFinite(now)) status = 'Expiry unavailable';
  else if (Date.parse(record.expires_at) <= now) status = 'Expired — revalidation needed';
  else if (latest && !latest.complete) status = 'Response provenance incomplete';
  else if (latest && !latest.verified) status = 'Response unverified';
  else if (latest && !latest.current) status = 'Revised — revalidation needed';
  else if (latest?.record.response === 'reject') status = 'Rejected';
  else if (latest?.record.response === 'defer') status = 'Deferred';
  else if (latest) status = 'Owner response recorded';
  return {status, responses};
}
export function researchDecisionsHtml(records, now = M.NOW(), researchId = null) {
  if (!Array.isArray(records)) return muted('Owner decision records are not supplied in this response.');
  if (!records.length) return muted('No owner decision records in this response.');
  const value = text => decisionText(text) ? esc(text) : '<span class="muted">Unavailable</span>';
  const pair = (label, text, prose = false) => `<div${prose ? ' class="research-decision-prose"' : ''}><dt>${label}</dt><dd>${value(text)}</dd></div>`;
  const evidence = (title, entries) => `<h3>${title}</h3>${decisionRows(entries).length ? `<ul class="research-reasons">${decisionRows(entries).map(item => `<li>${value(item.text)} · ${decisionSource(item.source_url)}</li>`).join('')}</ul>` : muted('Not recorded.')}`;
  return records.map(record => {
    if (!record || typeof record !== 'object' || Array.isArray(record)) return muted('Owner decision record unavailable.');
    if (record.schema_version !== 1) return muted('Owner decision schema unsupported; inspect the canonical source before interpreting it.');
    if (researchId !== null && record.research_id !== researchId) return muted('Owner decision belongs to a different Research record; projection unavailable.');
    const state = researchDecisionState(record, now);
    const prerequisites = decisionRows(record.prerequisites), alternatives = decisionRows(record.alternatives);
    const responses = state.responses.map(({record: response, current, verified}) => `<li>
      <b>${verified ? current ? 'Recorded owner response' : 'Prior response — revalidation needed' : 'Unverified response — not owner permission'}</b>
      <dl class="research-facts research-decision-facts">${pair('Claimed response', response.response)}${pair('Reason', response.reason, true)}${pair('Recorded at', response.at)}
        ${pair('Reviewed revision', Number.isInteger(response.reviewed_revision) ? String(response.reviewed_revision) : '')}
        ${pair('Reviewed source', response.reviewed_source_revision)}${pair('Reviewed scope', response.reviewed_scope, true)}
        ${pair('Source actor', response.source_event?.actor)}${pair('Source event', response.source_event?.event_id)}${pair('Event time', response.source_event?.at)}
        ${pair('Attested by', response.attestation?.reviewer)}${pair('Attested at', response.attestation?.at)}</dl>
      <p>${decisionSource(response.source_event?.url, 'Source event')} · ${decisionSource(response.attestation?.url, 'Provenance attestation')}</p>
      <p class="research-status">${verified ? 'Owner origin is attested by the source record, not authenticated by this browser.' : 'Independent owner-event verification is unavailable; an attestation shape, agent review or shared login is insufficient.'}</p></li>`).join('');
    return `<details class="research-saved" data-research-disclosure="owner:${esc(decisionText(record.id))}:${esc(String(record.revision ?? 'unknown'))}">
      <summary>Owner decision · ${value(record.action)} · ${esc(state.status)}${record.fixture === true ? ' · SYNTHETIC FIXTURE' : ''}</summary>
      <p class="research-status">Read-only record. No response shown here authorizes orders, acquisition or dispatch; each action keeps its separate authority checks.</p>
      ${record.projection?.source === 'checkout_canonical' ? '<p class="research-status">Repository proposal from this service checkout; not account or production replay evidence.</p>' : ''}
      <dl class="research-facts research-decision-facts">${pair('Record', record.id)}${pair('Revision', Number.isInteger(record.revision) ? String(record.revision) : '')}
        ${pair('Action class', ['research', 'infrastructure', 'trading'].includes(record.action_class) ? record.action_class : '')}
        ${pair('Evidence as of', record.as_of)}${pair('Source revision', record.source_revision)}${pair('Expires', record.expires_at)}</dl>
      <p>${decisionSource(record.source_url, 'Canonical source')}</p>
      ${evidence('Observed facts', record.facts)}${evidence('Interpretation', record.interpretation)}${evidence('Assumptions', record.assumptions)}
      ${evidence('Supporting evidence', record.supporting)}${evidence('Opposing evidence', record.opposing)}
      <h3>Alternatives</h3>${alternatives.length ? `<ul class="research-reasons">${alternatives.map(item => `<li><b>${item.kind === 'no_action' ? 'No action' : value(item.action)}</b> · ${value(item.reason)}</li>`).join('')}</ul>` : muted('Alternatives unavailable.')}
      ${alternatives.some(item => item.kind === 'no_action') ? '' : muted('No-action alternative unavailable.')}
      <dl class="research-facts research-decision-facts">${pair('Exposure', record.exposure, true)}${pair('Downside', record.downside, true)}${pair('Requested scope', record.requested_scope, true)}${pair('Invalidation', record.invalidation, true)}</dl>
      <h3>Prerequisites</h3>${prerequisites.length ? `<ul class="research-reasons">${prerequisites.map(item => `<li><b>${esc(['pending', 'satisfied', 'failed', 'unknown'].includes(item.status) ? item.status : 'unknown')}</b> · ${value(item.text)} · ${decisionSource(item.source_url)}</li>`).join('')}</ul>` : muted('Prerequisites unavailable.')}
      <h3>Response history</h3>${responses ? `<ol class="research-reasons">${responses}</ol>` : muted(Array.isArray(record.responses)
        ? 'No owner response is recorded for this proposal. This is not a statement about unrelated existing permissions.' : 'Response history unavailable.')}
      <p class="research-status">Responses retain their reviewed revision and scope. Rejections preserve the evidence; material changes require a new owner response.</p>
    </details>`;
  }).join('');
}

// Existing leaderboard evidence only: no inferred run dates, parameters or source paths.
function researchEvidence(e, generatedAt) {
  const missing = '<span class="muted">Unavailable</span>';
  const text = v => v === null || v === undefined || v === '' ? missing : esc(v);
  const metric = (v, percent = false) => finite(v) ? (percent ? M.pct(v) : M.num(v)) : missing;
  const fact = (label, value) => `<div><dt>${label}</dt><dd>${value}</dd></div>`;
  const study = e.kind === 'kalshi_study';
  const universe = Array.isArray(e.universe) && e.universe.length && e.universe.every(s => typeof s === 'string' && s.trim())
    ? e.universe.map(s => esc(s)).join(' · ') : missing;
  // The registry's live flag is permission, not proof of orders or forward performance.
  const eligibility = e.live === false ? 'Validation only'
    : e.live === true ? 'Paper eligible only when its research and risk gates permit'
      : 'Unavailable';
  const generated = generatedAt && Number.isFinite(Date.parse(generatedAt))
    ? `${M.dayIL(generatedAt)} ${M.hmIL(generatedAt)} IL` : 'unavailable';
  const stale = e.stale === true ? '<p class="research-warning">Stale or contaminated evidence — review the saved result before relying on this verdict.</p>'
    : e.stale === false ? '<p class="research-status">No stale flag reported. This is historical research, not a live-market assessment.</p>'
      : '<p class="research-status">Evidence freshness unavailable.</p>';
  const config = e.selected == null ? muted('Selected configuration unavailable.')
    : `<pre class="research-config"><code>${esc(JSON.stringify(e.selected, null, 2))}</code></pre>`;
  const reasons = Array.isArray(e.reasons) && e.reasons.length
    ? `<ol class="research-reasons">${e.reasons.map(r => `<li>${esc(typeof r === 'string' ? r : JSON.stringify(r))}</li>`).join('')}</ol>`
    : muted('Verdict reasons unavailable.');
  // Registry names are file stems; reject traversal/fixture ids. Studies use their served study stem.
  const stem = v => typeof v === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(v) && !v.startsWith('fx-');
  const link = (path, label) => `<a href="${REPO}/blob/main/${path}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`;
  const spec = stem(e.experiment) ? link(`lab/experiments/${e.experiment}.toml`, 'Specification') : '';
  const resultName = study ? e.study : e.experiment;
  const hasResult = !['NOT_RUN', 'ERROR', 'IDEA'].includes(String(e.verdict || '').toUpperCase())
    && (study ? !!e.study : !!e.strategy && e.selected != null);
  const result = hasResult && stem(resultName) ? link(`lab/results/${resultName}.json`, 'Saved result') : '';
  // project_evidence is a saved-file projection, not a new evaluation or a profitability assessment.
  const ev = e.evidence, sample = ev?.sample, costs = ev?.costs, provenance = ev?.provenance;
  const count = v => Number.isInteger(v) && v >= 0 ? esc(v) : missing;
  const nonnegative = (v, unit) => finite(v) && v >= 0 ? `${M.num(v)} ${esc(unit)}` : missing;
  const annualDrag = v => finite(v) && v >= 0 ? `${M.pct(v, 2)} / year` : missing;
  const window = v => Array.isArray(v) && v.length === 2 ? `${text(v[0])} → ${v[1] === null ? 'open end (data end)' : text(v[1])}` : missing;
  const savedTime = v => typeof v === 'string' && Number.isFinite(Date.parse(v)) ? `<time datetime="${esc(v)}" title="${esc(v)}">${esc(M.dayIL(v))} ${esc(new Date(v).toLocaleString('en-GB', {timeZone: 'Asia/Jerusalem', year: 'numeric'}))} ${esc(M.hmIL(v))} IL</time>` : missing;
  const revision = typeof provenance?.evaluation_revision === 'string' && /^[0-9a-f]{7,40}$/.test(provenance.evaluation_revision)
    ? `<code>${esc(provenance.evaluation_revision)}</code>` : missing;
  const verification = costs?.holdout_verified === true ? 'Verified in the saved unseen-data test record'
    : costs?.holdout_verified === false ? 'Not verified against the saved unseen-data test' : 'Verification unavailable';
  const saved = ev ? `<details class="research-saved" data-research-disclosure="saved"><summary>Saved evidence · ${esc(ev.status || 'status unavailable')}</summary>
    <p class="research-status">Field coverage only; not a new test or a confidence rating.${ev.reason ? ` ${esc(ev.reason)}.` : ''}</p>
    <dl class="research-facts">${fact('Sample unit', text(sample?.unit))}${fact('Requested dev window', window(sample?.dev?.window))}${fact('Requested unseen-data window', window(sample?.holdout?.window))}
      ${fact('Development observations', count(sample?.dev?.days))}${fact('Unseen-data observations', count(sample?.holdout?.days))}
    </dl><p class="research-status">Daily return observations may include crypto weekends; they are not independent samples.</p>
    <h3>Saved costs</h3><p class="research-status">${plain(text(costs?.basis))} · ${esc(verification)}</p>
    <dl class="research-facts">${fact('Base assumption', nonnegative(costs?.base, costs?.unit || 'unit unavailable'))}${fact('Stress assumption', nonnegative(costs?.stress, costs?.unit || 'unit unavailable'))}
      ${fact('Base cost drag', annualDrag(costs?.holdout_cost_drag_per_year?.base))}${fact('Stress cost drag', annualDrag(costs?.holdout_cost_drag_per_year?.stress))}
      ${fact('Stressed turnover', nonnegative(costs?.turnover_per_year, '/ year'))}
    </dl><p class="research-status">Cost drag: ${text(costs?.holdout_cost_drag_per_year?.basis)}; saved fractions per year displayed as percent per year, separate from per-side assumptions.</p>
    <h3>Run provenance</h3><dl class="research-facts">${fact('Developed at', savedTime(provenance?.developed_at))}${fact('Unseen-data evaluated', savedTime(provenance?.holdout_at))}
      ${fact('Data version', count(provenance?.data_version))}${fact('Unseen-data looks', count(provenance?.looks))}
      ${fact('Previous unseen-data tests', count(provenance?.previous_holdouts))}${fact('Evaluation revision', revision)}
    </dl>${Array.isArray(ev.missing) && ev.missing.length ? `<details data-research-disclosure="missing"><summary>${M.plural(ev.missing.length, 'saved field')} unavailable</summary><ul>${ev.missing.map(path => `<li>${esc(path)}</li>`).join('')}</ul></details>` : ''}
    </details>` : muted('Saved sample, costs and run provenance unavailable in this response.');
  return `<section class="research-evidence" aria-label="Research evidence">${stale}
    <div class="research-evidence-grid"><div><h3>Test record</h3><dl class="research-facts">
      ${fact('Tested universe', universe)}${fact('Paper eligibility', esc(eligibility))}
      ${fact('Unseen-data start', text(e.holdout_start))}${fact('Unseen-data end', text(e.holdout_end))}
      ${fact('Benchmark', text(e.benchmark))}${fact('Trials', finite(e.trials) ? esc(e.trials) : missing)}
      ${fact('Dev luck-adjusted Sharpe', metric(e.dev_dsr))}${fact('Unseen-data t', metric(e.holdout_t))}
      ${fact('Unseen-data Sharpe', metric(e.holdout_sharpe))}${fact('Unseen-data CAGR', metric(e.holdout_cagr, true))}
      ${fact('Max drawdown', metric(e.holdout_max_dd, true))}${fact('Annual alpha', metric(e.holdout_alpha, true))}
      ${fact('Beta', metric(e.holdout_beta))}${fact('Benchmark Sharpe', metric(e.benchmark_sharpe))}
    </dl><p class="research-status">Evaluation results describe the saved test. Paper eligibility does not establish current holdings, fills or forward profitability.</p><p class="research-status">${study ? 'Study-specific units and costs are recorded in the verdict reasons and saved result.' : 'Unseen-data metrics use the saved stressed-cost result. Cost assumptions are in the saved result.'}</p></div>
    <div><h3>Selected config</h3>${config}<h3>Verdict reasons</h3>${reasons}
      ${e.notes ? `<h3>Research notes</h3><p class="research-notes">${esc(e.notes)}</p>` : ''}</div></div>
    ${saved}<footer class="research-sources"><h3>Source evidence</h3><div class="links"><button type="button" class="link-btn" data-subject="strategy:${esc(e.experiment)}">What is this</button>${spec}${result}</div>
      ${!result ? muted('Saved result link unavailable.') : ''}
      <p class="research-status">Current repository files on main; not pinned to this evaluation. GitHub access may be required.</p>
      <p class="research-status">Leaderboard generated: ${esc(generated)} · not the experiment run time.</p>
    </footer></section>`;
}

// The desk-level reality check (#2797) on a PASS or INCUBATE row: its Sharpe over T-bills against the best Sharpe the
// looks at its window would show by luck. Report-only; empty on every other row.
function luckCell(e) {
  const l = e.luck_hurdle;
  if (!l || typeof l !== 'object') return '';
  if (!finite(l.hurdle) || !finite(l.sharpe_excess)) return `<span class="muted" title="${esc(l.reason || 'unavailable')}">—</span>`;
  const range = Array.isArray(l.hurdle_range) && l.hurdle_range.length === 2 && l.hurdle_range.every(finite)
    ? `; ${M.num(l.hurdle_range[0])} to ${M.num(l.hurdle_range[1])} for N from families to looks` : '';
  const p = finite(l.spa_p) ? `; window bootstrap p ${M.num(l.spa_p, 3)}` : '';
  const tip = `Sharpe over T-bills ${M.num(l.sharpe_excess)} vs ${M.num(l.hurdle)}, the best of ${l.looks} looks at ${l.window} by luck${range}${p}`;
  const wide = finite(l.desk_wide_hurdle)
    ? ` <small${l.clears_desk_wide === false ? ' class="warn"' : ' class="muted"'} data-desk-wide title="${esc(`Report-only: the best Sharpe by luck across all ${finite(l.desk_wide_looks) ? l.desk_wide_looks : 'the desk\'s'} looks the desk has made${l.source ? `; source ${l.source}` : ''}`)}">desk-wide ${M.num(l.desk_wide_hurdle)}</small>` : '';
  return `<span${l.clears ? '' : ' class="warn"'} title="${esc(tip)}">${M.num(l.sharpe_excess)} / ${M.num(l.hurdle)}</span>${wide}`;
}

// The leaderboard's own stale flag, from the System sources row (service.leaderboard_source): the page applies no second rule.
export const boardStaleFlag = row => row?.status === 'stale' ? ` <span class="warn" data-board-stale>Stale: no new board for over ${M.num(row.staleAfterHours, 0)} hours.</span>` : '';

// The rejected ideas (#3093): each FAIL with the gate that stopped it and its first served reason, under the funnel
// from registered ideas to trading. Not a balance and not a promise: a record of what did not work.
export function graveyardPanel(research) {
  const b = research?.leaderboard, rows = M.graveyard(b);
  if (!rows.length) return '';
  const steps = M.funnel(b).map(([label, n]) => `<li><b>${n}</b> ${esc(label.toLowerCase())}</li>`).join('');
  const cols = [{h: 'Idea', p: 1, cell: r => `<span class="nm" title="${esc(r.e.experiment)}">${esc(M.edgeLabel(r.e.experiment.replace(/^fx-/, '')))}</span>`},
    {h: 'Stopped at', p: 1, cell: r => esc(r.gate)},
    {h: 'Trials', p: 3, n: 1, cell: r => r.trials ?? '—'},
    {h: 'Why', p: 2, cell: r => esc(r.why || 'no reason recorded')}];
  return `<ul class="research-funnel" data-research-funnel>${steps}</ul>${table(cols, rows, {id: 'research-graveyard', empty: 'No failed ideas.'})}`;
}

export function researchPage(research, ui, curves) {
  const b = research?.leaderboard || {}, c = M.pipeline(b), served = M.boardServed(b);
  // Stage first (live, incubate, pass, … fail), then holdout t: what works reads first (audit #10).
  const stage = ui.stage || 'qualified', ex = M.filterExperiments(b.experiments, stage);
  const stages = [['qualified', `Qualified ${(b.experiments || []).filter(M.qualifiedExperiment).length}`], ['all', `All ${(b.experiments || []).length}`], ...['idea', 'develop', 'holdout', 'incubate', 'pass', 'live', 'fail'].filter(s => c[s]).map(s => [s, `${STAGE_WORDS[s] || s} ${c[s]}`])];
  const cols = [
    {h: 'Experiment', p: 1, cell: e => `<span class="nm" title="${esc(e.experiment)}">${esc(M.edgeLabel(e.experiment.replace(/^fx-/, '')))}</span>${e.experiment.startsWith('fx-') ? FX : ''}`},
    ...(served ? [{h: 'Venues', p: 3, cell: e => (e.venues || []).map(v => vcode(v)).join('') || '—'}] : []),
    {h: 'Hypothesis', p: 2, cell: e => `<span class="muted-2" title="${esc(e.hypothesis)}">${esc(plain(e.hypothesis))}</span>`},
    {h: 'Verdict', p: 1, cell: e => badge(e.verdict || String(e.stage || '').toUpperCase())},
    {h: 'Adjusted Sharpe evidence', p: 3, n: 1, title: 'Development Deflated Sharpe Ratio (luck-adjusted Sharpe): adjusts Sharpe evidence for selection across trials and non-normal returns. Not a profit forecast.', cell: e => M.num(e.dev_dsr)},
    {h: 'Sharpe', p: 1, n: 1, title: 'Unseen-data Sharpe: risk-adjusted return in the reserved historical test window; not a percentage return', cell: e => M.num(e.holdout_sharpe)},
    {h: 'Unseen-data t', p: 2, n: 1, title: 'Historical test-window t-statistic: estimated mean relative to its standard error. Not a win rate.', cell: e => M.num(e.holdout_t, 1)},
    {h: 'vs cash', p: 2, n: 1, title: 'Unseen-data CAGR minus the average 13-week T-bill yield over the same dates; report-only, not part of the verdict', cell: e => finite(e.holdout_excess_cash)
      ? `<span title="${esc(`CAGR ${M.pct(e.holdout_ann_return)} vs cash ${M.pct(e.cash_rate)}`)}">${M.sPct(e.holdout_excess_cash)}</span>` : `<span class="muted" title="${esc(e.cash_reason || 'unavailable')}">—</span>`},
    {h: 'vs luck', p: 3, n: 1, title: 'Report-only (desk-reality-check, #2797): unseen-data Sharpe over T-bills / the best Sharpe expected by luck from every look at the same window; amber when it does not clear. Not part of the verdict', cell: luckCell},
    {h: 'Trials', p: 3, n: 1, title: 'Recorded configurations tested; more attempts increase the chance of selecting a lucky result', cell: e => e.trials ?? '—'},
    {h: 'Live', p: 2, title: 'Trades on the strategy paper account', cell: e => M.trades(e) ? '<b class="st st-pass">LIVE</b>' : ''},
  ];
  const detail = e => {
    const cv = curves[e.experiment];
    const chart = !e.curves && !(e.equity || []).length ? '<p class="v-empty">Unseen-data curve unavailable.</p>' : cv === undefined ? '<p class="v-empty">Loading…</p>'
      : `<div class="chart ch-res" data-chart="research" data-id="${esc(e.experiment)}"></div><div class="legend"><span>${key('okx')}unseen-data</span><span>${key('coinbase', 'dash')}${esc(e.benchmark || 'benchmark')}</span></div>`;
    return `<div class="research-detail"><p class="research-verdict"><b>${esc(M.verdictLine(e))}</b></p><p class="research-hypothesis">${e.hypothesis ? esc(plain(e.hypothesis)) : 'Hypothesis unavailable.'}</p>${chart}${researchEvidence(e, b.generated_at)}${researchDecisionsHtml(e.owner_decisions, M.NOW(), e.experiment)}</div>`;
  };
  return panel(ui.embedded ? 'Saved experiments' : 'Leaderboard', (ui.embedded && (b.experiments || []).length ? `<p class="research-status">${ex.length} shown of ${experimentsCount(b.experiments).text} · qualified means PASS, on trial or live stage; not proof of execution. Generated: ${esc(Number.isFinite(Date.parse(b.generated_at)) ? `${M.dayIL(b.generated_at)} ${M.hmIL(b.generated_at)} IL, ${M.ago(b.generated_at)}` : 'unavailable')}.${boardStaleFlag(ui.boardSource)}</p>` : '') + (served ? '' : nsLine(M.NS.board)) + table(cols, ex, {id: 'research-table', empty: (b.experiments || []).length ? 'No experiments at this stage.' : 'No saved experiments in this read.', rowAttrs: e => `data-id="${esc(e.experiment)}"`, expand: {isOpen: e => ui.open === e.experiment, body: detail}}),
      {tag: finite(b.total_trials) ? `${b.total_trials} trials` : '', tools: (b.experiments || []).length ? filterMenu('research-stage', 'Stage', stages.map(([value, label]) => ({value, label})), stage) : '', cls: 'wide', id: ui.embedded ? 'section:experiments' : 'section:leaderboard', fixture: M.isFixture(b.experiments), ...(ui.embedded ? {mn: 'GATE'} : {})});
}

// A decision requiring attention cannot disappear when its experiment is outside the default filter.
export function waitingDecisions(research, now = M.NOW()) {
  return (research?.leaderboard?.experiments || []).flatMap(e => (Array.isArray(e.owner_decisions) ? e.owner_decisions : []).map(record => {
    const matches = record?.schema_version === 1 && record.research_id === e.experiment;
    const state = matches ? researchDecisionState(record, now).status : 'Decision record unavailable';
    return {experiment: e.experiment, record, state};
  })).filter(entry => !['Rejected', 'Owner response recorded'].includes(entry.state)
    && !(entry.record?.id === 'shortfall-feasibility' && entry.experiment === 'crypto-trend-basket' && entry.record?.fixture !== true));
}
export function researchDecisionAttention(research, now = M.NOW()) {
  const entries = waitingDecisions(research, now);
  if (!entries.length) return '';
  return panel('Owner decisions',`<ul class="research-attention">${entries.map(({experiment, record, state}) => `<li><a href="${esc(M.routeFor('experiment', experiment))}" title="${esc(record?.action || experiment)}">${esc(record?.action || experiment)}</a><span class="warn">${esc(state)}</span>${record?.fixture === true ? '<small>SYNTHETIC FIXTURE</small>' : ''}</li>`).join('')}</ul><p class="research-status">Open the saved record for scope, expiry, evidence and responses. These records do not authorize action.</p>`, {id: 'section:decisions', cls: 'wide', mn: 'GATE', tag: `${entries.length} waiting`});
}

export function researchAIRecord(desk) {
  const ideas=desk?.ai_ideas, record=ideas?.veto_record, alpha=marketRecords(desk?.alphas).find(a=>a.id === 'ai-ideas');
  if (!ideas && !alpha) return '';
  const readable=record?.status === 'ok', count=n=>finite(n) ? n : '—';
  const pending=Array.isArray(ideas?.pending) ? ideas.pending.length : null;
  const sc=ideas?.scorecard?.all, scored=finite(sc?.n) && sc.n > 0, when=Number.isFinite(Date.parse(desk?.at)) ? `${M.whenIL(desk.at)} IL` : '';
  const pct1=v=>`${M.sNum(v, 2)}%`, why='No closed idea has been scored yet', basis=scored ? `${sc.n} closed · paper` : 'paper';
  // Served fields only (ideas.scorecard.all): alpha is the ideas' return minus SPY over the same days; vs T-bills likewise.
  const strip=statStrip([
    {key:'ai-closed', label:'Closed ideas', value:scored ? String(sc.n) : null, why, asof:when, src:'ai ideas scorecard', basis:'ai_ideas.scorecard.all.n: the one count of closed ideas on this page'},
    {key:'ai-hit', label:'Hit rate', value:scored && finite(sc.hit_rate) ? M.pct(sc.hit_rate, 1) : null, why, asof:when, src:'ai ideas scorecard', basis},
    {key:'ai-return', label:'Mean return', value:scored && finite(sc.return?.mean) ? pct1(sc.return.mean) : null, tone:M.tone(sc?.return?.mean), why, asof:when, src:'ai ideas scorecard', basis},
    {key:'ai-alpha', label:'Alpha vs SPY', value:scored && finite(sc.alpha?.mean) ? pct1(sc.alpha.mean) : null, tone:M.tone(sc?.alpha?.mean), why, asof:when, src:'ai ideas scorecard', basis:`${basis} · mean per idea`},
    {key:'ai-bills', label:'vs T-bills', value:scored && finite(sc.excess_tbill?.mean) ? pct1(sc.excess_tbill.mean) : null, tone:M.tone(sc?.excess_tbill?.mean), why, asof:when, src:'ai ideas scorecard', basis:`${basis} · mean per idea`},
  ], {label:'AI ideas forward record against SPY and T-bills'});
  return panel('AI record', `<p>Vetoed ${readable ? `${count(record.analyst_vetoes)} of ${count(record.ideas)}` : 'unknown'} · approved but not traded ${readable ? count(record.rule_skips) : 'unknown'}${pending ? ` · ${pending} pending / unfilled` : ''}</p>${strip}<p class="cap">Paper · unproven · ${scored && sc.n >= 10 ? `${sc.n} closed ideas; no proof of edge` : 'insufficient closed sample'}. Closed ideas are counted once, from the ideas scorecard; the trades and P&amp;L are under the <a href="${esc(M.routeFor('alpha', 'ai-ideas'))}">AI ideas strategy</a>. Veto record ${esc(record?.status || 'unavailable')}${record?.reason ? `: ${esc(record.reason)}` : ''}${record?.recorded_since ? ` · since ${esc(M.dayIL(record.recorded_since))}` : ''}. Rule skips are approved ideas passed over by trading rules, not fills.</p>`, {id:'section:ai-record', mn:'AI', tag:'paper', asof:when ? `as of ${when}` : ''});
}

// One menu in place of the filter chips. Every option's value says what it filters, so the shell's one handler reads them all.
export const filterMenu = (id, label, options, current) => `<label class="pg-filter">${esc(label)}<select id="${esc(id)}">${options.map(o => o.group
  ? `<optgroup label="${esc(o.group)}">${o.options.map(x => `<option value="${esc(x.value)}"${x.value === current ? ' selected' : ''}>${esc(x.label)}</option>`).join('')}</optgroup>`
  : `<option value="${esc(o.value)}"${o.value === current ? ' selected' : ''}>${esc(o.label)}</option>`).join('')}</select></label>`;
const STAGE_WORDS = {incubate: 'on trial', holdout: 'unseen-data test'};
const STATE_LABELS = {
  PASS: 'Pass',
  INCUBATE: 'On trial',
  DEMO: 'Demo',
  PAUSED: 'Paused',
  EXPLORE: 'Explore',
  RESEARCH: 'Research',
  SHADOW: 'Tracked',
  IDEA: 'Idea',
  AI: 'AI paper sleeve',
  OVERLAY: 'Overlay',
  FAILING: 'Failing',
};

export function sleeveFilterOptions(alphas = []) {
  const servedStates = [...new Set([...M.STATES, ...(alphas || []).map(a => a.state).filter(Boolean)])];
  const states = servedStates.filter(s => alphas.some(a => a.state === s)).map(s => ({
    value: `state:${s}`,
    label: STATE_LABELS[s] || s
  }));
  const venues = M.MATRIX.filter(id => alphas.some(a => M.venueRole(a, id))).map(id => ({
    value: `venue:${id}`,
    label: `${M.venueName(id)}${alphas.some(a => M.venueRole(a, id) && M.TRADING.has(a.state)) ? '' : ' (not traded)'}`
  }));
  return [
    {value: 'all', label: 'All strategies'},
    ...(states.length ? [{group: 'Verdict', options: states}] : []),
    ...(venues.length ? [{group: 'Venue', options: venues}] : [])
  ];
}
// Applying a menu value: one filter at a time, so the menu always says what the table shows.
export function sleeveFilterValue(value) {
  const [kind, id] = String(value).split(':');
  return {state: kind === 'state' ? id : 'all', venue: kind === 'venue' ? id : 'all'};
}
// One count phrase for every view of the served experiments (#2360): one row per experiment file, those with a verdict
// apart (NOT_RUN has none; a file not on the board yet is a NOT_RUN row with board 'pending').
export function experimentsCount(experiments) {
  const rows = (Array.isArray(experiments) ? experiments : []).filter(e => e && typeof e === 'object');
  const verdict = rows.filter(e => e.verdict && e.verdict !== 'NOT_RUN').length, pending = rows.filter(e => e.board === 'pending').length;
  return {n: rows.length, verdict, pending, text: `${M.plural(rows.length, 'experiment')}, ${verdict} with a verdict${pending ? `, ${pending} not on the board yet` : ''}`};
}
// What the page's first screen says, computed once from served fields: the live sleeves against T-bills, the closest
// to its kill, the decisions waiting and the research volume. Nothing here is estimated.
export function researchModel(desk, research, read, now = M.NOW()) {
  const alphas = Array.isArray(desk?.alphas) ? desk.alphas : [], byId = new Map(alphas.map(a => [a.id, a]));
  const gated = D.sleeveCards(desk, read).map(c => ({c, a: byId.get(c.id), risk: D.killReading(byId.get(c.id)?.risk), kill: byId.get(c.id)?.risk?.kill}));
  // A paused sleeve trades nothing: it is named, never counted as live, averaged or ranked (#2360).
  const live = gated.filter(x => !D.isPaused(x.a, desk)), paused = gated.filter(x => D.isPaused(x.a, desk));
  const ranked = live.filter(x => finite(x.c.excess)).sort((x, y) => y.c.excess - x.c.excess);
  // The Desk's ranking (desk-model killRanking): one definition of "closest to its kill" on both pages.
  const top = D.killRanking(desk).ranked.find(a => finite(a.risk?.kill)), cards = new Map(D.sleeveCards(desk, read, {all: true}).map(c => [c.id, c]));
  const closest = top ? {c: cards.get(top.id) || {id: top.id, name: M.shortName(top.id) || top.name}, a: top, risk: top.reading, kill: top.risk.kill} : null;
  // The April 2027 test's sleeve (ADR 0025), read with the one rule the real-money line uses (D.candidateRecord).
  const april = gated.find(x => x.c.id === D.APRIL_SLEEVE) || null;
  return {live, paused, ranked, best: ranked[0] || null, worst: ranked.length > 1 ? ranked.at(-1) : null, closest, bill: live.find(x => x.c.bill)?.c.bill || null,
    april, account: desk?.accounts?.alpaca_strategy || null, waiting: waitingDecisions(research, now)};
}
const HOME = {sleeves: '#research/section%3Asleeves', experiments: '#research/section%3Aexperiments', decisions: '#research/section%3Adecisions', strategies: '#research/strategies'};
// The page's answer (UI_SPEC "Research"): what trades and how it sits against its backtest, then the best and worst sleeve
// against T-bills, the one closest to its kill and the decisions waiting. At most two takeaways, each with its source (the drawdown is a figure in the strip).
export function researchAnswerHtml(desk, research, read, now = M.NOW()) {
  const m = researchModel(desk, research, read, now), clauses = M.researchForwardAnswer(desk), at = Number.isFinite(Date.parse(desk?.at)) ? `as of ${M.whenIL(desk.at)} IL` : '';
  const name = x => x.c.name, take = [];
  if (m.best) take.push({text: m.worst ? `Best ${name(m.best)} ${pp(m.best.c.excess)} against T-bills, worst ${name(m.worst)} ${pp(m.worst.c.excess)}.` : `${name(m.best)} is ${pp(m.best.c.excess)} against T-bills.`,
    tone: m.worst ? (m.worst.c.excess < 0 ? 'warn' : 'up') : M.tone(m.best.c.excess) === 'down' ? 'warn' : 'up', href: M.routeFor('alpha', (m.worst && m.worst.c.excess < 0 ? m.worst : m.best).c.id), cites: [1, 2],
    title: 'Live return minus what the 3-month T-bill paid over the same days, per live strategy'});
  else take.push({text: m.live.length ? 'No live strategy has a return and a T-bill rate to compare yet.' : 'No strategy is live, so nothing is compared with T-bills.', cites: [1]});
  if (m.waiting.length) take.push({text: `${M.plural(m.waiting.length, 'owner decision')} waiting: ${String(m.waiting[0].record?.action || m.waiting[0].experiment).replace(/[.?!\s]+$/, '')}${m.waiting.length > 1 ? ' and more' : ''}.`, tone: 'warn', href: HOME.decisions, cites: [3]});
  return answerBlock({headline: M.researchSentence(clauses), asof: at || 'time unavailable', asofTitle: [desk?.at, ...clauses.map(c => c.title || c.text)].filter(Boolean).join('\n'), stale: !at,
    takeaways: take, lens: researchLens(desk), sources: [{label: 'Strategy records (desk)', href: HOME.sleeves, asof: at.replace('as of ', '')},
      {label: m.bill ? `3-month T-bill ${(m.bill.rate * 100).toFixed(2)}%` : '3-month T-bill (not served)', href: '#markets', asof: m.bill?.asOf || ''},
      {label: 'Owner decisions (research)', href: HOME.decisions}],
    // The strategies table and its real-money line sit right under this block, so the one pill is the folded experiments.
    follow: [{label: 'Saved experiments', href: HOME.experiments, title: 'The research gate\'s results'}]});
}
// The stat strip under the answer, quant first: how many are live, the live return against T-bills, the drawdown against
// its kill, the research volume and the decisions waiting. A cell the desk did not serve is a dash with its reason.
export function researchStats(desk, research, read, now = M.NOW(), equity = null) {
  const m = researchModel(desk, research, read, now), served = M.alphasServed(desk), when = Number.isFinite(Date.parse(desk?.at)) ? `${M.whenIL(desk.at)} IL` : '';
  const pass = m.live.filter(x => x.c.state === 'PASS').length, inc = m.live.filter(x => x.c.state === 'INCUBATE').length, c = m.closest, ap = m.april, rec = D.candidateRecord(desk), acct = m.account, acctOk = !!acct && !acct.error && acct.status === 'current';
  // The account's return since its first funded day: `/api/equity?period=ALL` `change_return`, served and never computed here.
  const rr = M.rangeReturn(equity), sinceFirst = rr ? {text: rr.own.value !== null ? `${M.sPct(rr.own.value, 1)} since ${M.shortDay(rr.since)}` : 'since first day —', title: `Return since the first day: ${rr.own.value !== null ? `${M.sPct(rr.own.value, 1)}${rr.since ? ` since ${M.shortDay(rr.since)}` : ''}` : `— (${rr.own.why})`}. Marked deposits and cash journals are left out.`}
    : {text: 'since first day —', title: `Return since the first day: — (${equity === null || equity === undefined ? 'still loading' : equity?.error ? 'the read failed' : 'not served'})`};
  const items = [
    {key: 'live', label: 'Live strategies', value: served ? String(m.live.length) : null, why: 'Strategy records are not served', asof: when, src: 'strategy records',
      basis: `${pass} PASS · ${inc} on trial${m.paused.length ? ` · ${m.paused.length} paused` : ''}`, href: HOME.sleeves,
      title: m.paused.length ? `Paused by the owner, trading nothing and not counted: ${m.paused.map(x => x.c.name).join(', ')}` : ''},
    {key: 'forward', label: 'April test return', value: finite(rec.result) ? M.sPct(rec.result, 2) : null, tone: M.tone(rec.result), asof: when, src: 'strategy records',
      why: ap ? `${ap.c.name} has no reconciled fill record yet` : `${M.shortName(D.APRIL_SLEEVE)} is not served`,
      basis: ap ? `${ap.c.name} · ${rec.sessions ?? 0} of ${D.RECORD_BAR} sessions` : '',
      delta: finite(ap?.c.excess) ? {text: pp(ap.c.excess), tone: M.tone(ap.c.excess), basis: 'vs T-bills'} : null,
      title: `The April 2027 test (ADR 0025): ${M.shortName(D.APRIL_SLEEVE)}'s return on actual fills since its first session; T-bills are the 3-month yield over the same days.`, href: ap ? M.routeFor('alpha', ap.c.id) : HOME.sleeves},
    {key: 'account', label: 'Account equity', value: acctOk && finite(acct.equity) ? M.usd(acct.equity) : null, why: acct?.error ? 'The account was not read' : 'The account is not served',
      basis: `Alpaca paper · ${sinceFirst.text}`, delta: acctOk && finite(acct.dayChangeUSD) ? {text: M.sUsd(acct.dayChangeUSD), tone: M.tone(acct.dayChangeUSD), basis: 'today'} : null,
      asof: acct?.asOf ? `${M.whenIL(acct.asOf)} IL` : '', src: 'Alpaca paper account', href: '#desk',
      title: ['The strategy account equity and its change since the prior close; the Desk is its home.', sinceFirst.title].filter(Boolean).join('\n')},
    {key: 'drawdown', label: 'Worst drawdown vs loss limit', value: c && finite(c.risk.drawdown) ? M.sPct(c.risk.drawdown, 1) : null, why: 'No live strategy serves a drawdown and a loss limit together', asof: when, src: 'strategy records',
      basis: c ? `${c.c.name} · limit ${M.pct(c.kill, 0)}${m.paused.length ? ` · ${m.paused.length} paused not counted` : ''}` : '', delta: c ? {text: `${c.risk.estimated ? '≈' : ''}${M.pct(c.risk.used, 0)} used`, tone: '', basis: ''} : null,
      meter: c ? {value: c.risk.used, tone: c.risk.used >= .5 ? 'warn' : '', label: 'Share of the loss limit used'} : null, warn: !!c && c.risk.used >= .5, href: c ? M.routeFor('alpha', c.c.id) : ''},
    {key: 'decisions', label: 'Decisions waiting', value: research ? String(m.waiting.length) : null, tone: m.waiting.length ? 'warn' : '', why: 'The research read is unavailable', basis: 'owner', asof: when, src: 'research records', warn: m.waiting.length > 0, href: HOME.decisions},
  ];
  return `<section class="rs-stats" data-block="figures" aria-label="Strategy figures">${statStrip(items, {label: 'Strategy figures'})}</section>`;
}
// What's next (#3612): the dated research calendar `/api/research` `whats_next` serves (lab/desk/research_dates.py), soonest first as served: the date
// each experiment's unseen-data window opens, closes, or its one look may be taken. Dates only, never a result. The first rows show, the rest fold.
export const NEXT_SHOWN = 6;
const NEXT_EVENTS = {'window opens': 'The unseen-data test window opens: the experiment starts collecting its forward record.', 'window closes': 'The unseen-data test window closes.', 'one look': 'The first day the result may be read, once.'};
export function whatsNextPanel(research) {
  const id = 'whats-next', open = '<section ';
  const w = research?.whats_next, why = !research ? 'the research read is unavailable' : !w ? 'the research calendar is not served' : w.error || null;
  if (why || !Array.isArray(w.rows)) return panel("What's next", `<p class="v-empty">— <small>${esc(why || 'the research calendar has no rows')}</small></p>`, {id});
  const row = r => `<li data-next="${esc(r.experiment)}"><time datetime="${esc(r.next?.date || '')}">${esc(M.shortDay(r.next?.date))}</time>`
    + `<a class="nm" href="#research/${esc(r.experiment)}" title="${esc(r.experiment)}">${esc(M.edgeLabel(String(r.experiment).replace(/^fx-/, '')))}</a>`
    + `<span${NEXT_EVENTS[r.next?.event] ? ` title="${esc(NEXT_EVENTS[r.next.event])}"` : ''}>${esc(r.next?.event || '—')}</span><span class="muted">${esc(r.phase || '—')}</span></li>`;
  const first = w.rows.slice(0, NEXT_SHOWN), rest = w.rows.slice(NEXT_SHOWN);
  const foot = [finite(w.decided) && w.decided > 0 ? `${w.decided} decided, left out` : '', Array.isArray(w.unreadable) && w.unreadable.length ? `${w.unreadable.length} unreadable: ${w.unreadable.join(', ')}` : ''].filter(Boolean).join(' · ');
  const body = w.rows.length ? `<ul class="lines rs-next" id="whats-next-list">${first.map(row).join('')}</ul>`
    + (rest.length ? `<details class="dk-more" data-session-disclosure="research-whats-next"><summary>${rest.length} more</summary><ul class="lines rs-next">${rest.map(row).join('')}</ul></details>` : '')
    : '<p class="v-empty">No experiment has a date ahead.</p>';
  return panel("What's next", `${body}${foot ? `<p class="cap">${esc(foot)}</p>` : ''}`, {id, tag: finite(w.count) ? `${w.count} dated` : '', asof: w.as_of ? `as of ${M.shortDay(w.as_of)}` : ''}).replace(open, `${open}data-block="next" `);
}
// A tap or keyboard focus opens the note (motion.js, data-tip); a title attribute needs a hover a phone does not have.
const tipAttr = t => t ? ` tabindex="0" data-tip="${esc(t)}"` : '';
// Unified Strategy Command Center: name, verdict, what it trades, why, record vs T-bills, next action, and inline expansion.
// A strategy's one-line thesis: its first clause, without citations in brackets, at most THESIS_MAX characters; the whole
// text opens under it. A hypothesis is a paragraph of references and a test; the row needs only what the strategy bets on.
const THESIS_MAX = 72;
export const thesis = text => {
  const t = String(text ?? '').replace(/\s*\([^)]*\)/g, '').replace(/\s+/g, ' ').trim();
  const clause = (t.match(/^.+?(?=[.;:]\s|[.;:]$)/) || [t])[0];
  const one = clause.length >= 24 ? clause : t;
  return one.length <= THESIS_MAX ? one : `${one.slice(0, THESIS_MAX).replace(/\s+\S*$/, '')}…`;  // whole words, never a word cut in half
};
// What a paused strategy's row says in place of "Trading": the served pause (`alphas[].paused`: decided, by, reason).
export const pausedNote = (a, desk) => !M.isPaused(a, desk) ? '' : `${M.pauseWhere(a, desk) || 'Paused'}${a.paused?.by === 'user' ? ' by the owner' : ''}${a.paused?.decided ? ` ${a.paused.decided}` : ''}${a.paused?.reason ? `: ${plain(String(a.paused.reason))}` : ''}`;
export function sleevesPanel(desk, ui = {}) {
  if (!M.alphasServed(desk)) return panel('Strategies', nsLine(M.NS.alphas), {cls: 'wide', id: 'section:sleeves'}).replace('<section ', '<section data-block="sleeves" ');
  const all = desk.alphas, cardsList = D.sleeveCards(desk, ui.read, {all: true});
  const cards = new Map(cardsList.map(c => [c.id, c]));
  const rows = M.filterAlphas(all, {venue: ui.venue, state: ui.state});
  const bill = cardsList.find(c => c.bill)?.bill;
  const entity = ui.open ? M.researchEntity(ui.open) : null;
  const openId = entity?.kind === 'sleeve' ? entity.id : (typeof ui.open === 'string' && ui.open.startsWith('sleeve:') ? ui.open.slice(7) : null);

  const riskCell = a => {
    if (!M.TRADING.has(a.state)) return `<span class="muted"${tipAttr('Not trading, so no drawdown or loss limit applies')}>—</span>`;
    // The same reading the Desk uses (desk-model killReading): the served `used`, or the live estimate when it is higher.
    const r = D.killReading(a.risk), kill = finite(a.risk?.kill) && a.risk.kill !== 0 ? a.risk.kill : null, dd = r.drawdown;
    if (!finite(dd) && !finite(kill)) return `<span class="muted"${tipAttr(`No drawdown served; ${killText(a)}`)}>—</span>`;
    if (!finite(dd) || !finite(kill) || r.used == null) return `<span${tipAttr(finite(dd) ? `Drawdown served, ${killText(a)}` : `Loss limit ${M.pct(kill, 0)}; no drawdown served`)}>${finite(dd) ? M.sPct(dd, 1) : '—'} <small>/ ${finite(kill) ? M.pct(kill, 0) : 'no loss limit'}</small></span>`;
    const hot = r.used >= .5, used = Math.min(1, r.used);
    return `<span class="${hot ? 'warn' : ''}"${tipAttr(`${D.killText(r, a.risk)}${r.at ? ` · as of ${M.dayIL(r.at)} ${M.hmIL(r.at)} IL` : ''}`)}>${esc(M.sPct(dd, 1))} <small>/ ${esc(M.pct(kill, 0))}</small></span>`
      + `<progress class="stat-meter${hot ? ' warn' : ''}" max="1" value="${used}" aria-label="${esc(`Share of the ${M.shortName(a.id)} loss limit used`)}"></progress>`;
  };
  // A long reason is three lines and a tap on a phone (details.rs-more); every width shows it whole once opened.
  const whyCell = t => { const one = thesis(t); return one.length < t.length ? `<details class="rs-more"><summary class="rs-cell">${esc(one)}</summary><p class="rs-rest">${esc(t)}</p></details>` : `<span class="rs-cell">${esc(t)}</span>`; };
  const row = a => {
    const c = cards.get(a.id);
    const what = a.edge || c?.holds || '—';
    const why = plain(a.hypothesis || a.thesis || a.reason || '—');
    // The return beside its benchmark and T-bills (D.returnBeside); its own session count is the benchmark's matched sessions, so the record's count shows only without one.
    const rec = besideHtml(c?.beside);
    const recDetail = c?.beside?.sessions != null ? '' : ratingsNone(a.id, ui.ratings) && !c?.sessions ? NO_RATINGS : c?.sessions != null ? `${c.sessions} ${c.countLabel}` : a.forward?.n != null ? `${a.forward.n} obs` : '';
    // The headline's own test (M.isPaused): a paused strategy's row says so, whatever the plan's next session reads (#3472).
    const pause = pausedNote(a, desk), split = M.isPaused(a, desk) ? '' : M.pauseWhere(a, desk);
    const next = pause || (split ? `${split}${a.next?.text ? ` · ${a.next.text}` : ''}` : a.next?.text) || (c?.flip ? `Flip: ${c.flip}` : M.TRADING.has(a.state) ? 'Trading' : 'Not trading');
    const key = M.sleeveKey(a.id);
    const isOpen = Boolean(openId && (openId === a.id || openId === key));
    // The forward curve the desk serves (model NAV P&L); no curve, no sparkline.
    const line = Array.isArray(a.forward?.series) && a.forward.series.length > 2 ? spark(a.forward.series, finite(c?.result) && c.result < 0 ? 'down' : 'up') : '';
    const curve = line ? `<span class="rs-spark"${tipAttr(`Forward curve since ${M.dayIL(a.forward.since)}: ${a.forward.series.length} points, ${M.unitText(a.forward.unit)}`)}>${line}</span>` : '';

    const mainRow = `<tr class="row${isOpen ? ' open' : ''}" data-sleeve="${esc(a.id)}"${isOpen ? ' aria-expanded="true"' : ''}>`
      + `<td class="dk-ticker rs-name" data-what="${esc(what)}"><a class="nm" href="${esc(M.routeFor('alpha', a.id))}" data-subject="strategy:${esc(a.id)}"${M.shortName(a.id) !== a.name ? ` data-tip="${esc(a.name)}"` : ''}>${esc(M.shortName(a.id))}</a> <a class="rs-record-link" href="${esc(isOpen ? '#research/section%3Asleeves' : M.routeFor('alpha', a.id))}" aria-label="${esc(`${isOpen ? 'Close' : 'Open'} the full record of ${a.name}`)}">${isOpen ? 'Close' : 'Record'}</a>${a.hedge_state === 'unknown' ? ` <b class="st st-warn"${tipAttr('Hedge state unknown')}>UNKNOWN</b>` : ''}</td>`
      + `<td data-subject="strategy:${esc(a.id)}" class="dk-pnl rs-verdict">${pause ? `<b class="st st-warn"${tipAttr(`${pause}. Verdict: ${verdictWord(a.state) || 'none'}; trading nothing and not counted as live`)}>PAUSED</b>` : badge(a.state)}</td>`
      + `<td data-subject="strategy:${esc(a.id)}" class="rs-what"><span class="rs-cell">${esc(what)}</span></td>`
      + `<td data-subject="strategy:${esc(a.id)}" class="rs-why">${whyCell(why)}</td>`
      + `<td data-subject="strategy:${esc(a.id)}" class="n dk-value rs-record" data-label="Record"><span class="rs-cell">${rec}${recDetail ? ` <small class="rs-sessions">· ${esc(recDetail)}</small>` : ''}${c?.drift?.flag ? ` <b class="st st-drift"${tipAttr(c.drift.title)}>Behind</b>` : ''}</span>${curve}</td>`
      + `<td data-subject="strategy:${esc(a.id)}" class="n rs-risk" data-label="Drawdown / loss limit">${riskCell(a)}</td>`
      + `<td data-subject="strategy:${esc(a.id)}" class="rs-next"><span class="rs-cell">${esc(next)}${a.next?.at && !pause ? ` <small>${M.hmIL(a.next.at)} IL</small>` : ''}</span></td>`
      + `</tr>`;

    const detailRow = isOpen ? `<tr class="exp rs-exp-row"><td colspan="7" class="rs-detail">${alphaDetail(a, desk, ui.chartContext, ui.forwardReferences?.[key], c)}</td></tr>` : '';

    return mainRow + detailRow;
  };

  const tbl = (list, id = 'sleeves-table') => `<div class="tbl-wrap" data-scroll-key="tbl:${id}"><table class="tbl dk-table rs-table" id="${id}"><thead><tr><th scope="col" class="rs-name">Name</th><th scope="col">Verdict</th><th scope="col" class="rs-what">What it trades</th><th scope="col" class="rs-why">Why</th><th scope="col" class="n" title="Live return minus what the 3-month T-bill paid over the same days">Record</th><th scope="col" class="n" title="Drawdown from the strategy's peak against its loss limit; the bar is the share of the loss limit used">Drawdown / loss limit</th><th scope="col" class="rs-next">Next action</th></tr></thead><tbody>${list.map(row).join('')}</tbody></table></div>`;
  const active = rows.filter(a => M.TRADING.has(a.state)), shadow = rows.filter(a => !M.TRADING.has(a.state));
  // Unfiltered, what trades leads and the shadow and research edges fold under one line; a filter shows its rows in place.
  const fold1 = (ui.state || 'all') === 'all' && (ui.venue || 'all') === 'all' && active.length && shadow.length;
  const shadowHasOpen = shadow.some(a => openId && (openId === a.id || openId === M.sleeveKey(a.id)));
  const tableContent = !rows.length ? muted('No strategy matches the filter.') : fold1
    ? `${tbl(active)}<details class="dk-more research-shadow" data-session-disclosure="research-sleeves-shadow"${shadowHasOpen ? ' open' : ''}><summary>${M.plural(shadow.length, 'tracked or research edge')} · not trading</summary>${tbl(shadow, 'sleeves-table-shadow')}</details>` : tbl(rows);

  const rm = ui.rm || D.realMoney({desk, system: ui.system});
  const rmHtml = realMoneyLine(rm, 'section:sleeves-real-money');
  // The road to real money opens with the April test, the one component the Desk shows too (desk-view aprilTestBody).
  const body = tableContent + `<div class="rs-real-money">${aprilTestBody(D.aprilTest({desk, system: ui.system}), {title: true})}${rmHtml}</div>`;

  const current = (ui.state || 'all') !== 'all' ? `state:${ui.state}` : (ui.venue || 'all') !== 'all' ? `venue:${ui.venue}` : 'all';
  const tag = bill ? `vs 3-month T-bill ${(bill.rate * 100).toFixed(2)}%/yr` : '';
  const asof = Number.isFinite(Date.parse(desk.at)) ? `as of ${M.whenIL(desk.at)} IL` : '';

  return panel('Strategies', body, {id: 'section:sleeves', mn: 'SLV', stale: !asof, cls: 'wide rs-sleeves', fixture: M.isFixture(all), tag: esc(tag), tools: filterMenu('research-filter', 'Show', sleeveFilterOptions(all), current)}).replace('<section ', '<section data-block="sleeves" ');
}

// ---------------------------------------------------------------- Quant Desk ratings (#2478, `/api/ratings`)
// The desk's own Overweight / Neutral / Underweight calls beside the banks', with the record of both. Served fields
// only: the payload has no company name, sector or price since the rating, so those are not shown (UI_SPEC "Research").
export const RATING_WORDS = {OW: 'Overweight', N: 'Neutral', UW: 'Underweight'};
const RATING_TONE = {OW: 'up', N: '', UW: 'down'};
const STANCE_WORDS = {agree: 'Agrees', disagree: 'Differs', 'no-coverage': 'No bank call'};
export const RATINGS_LABEL = 'Model view, not advice; paper only.';
export const ratingsFilterValue = v => ({ratingFilter: ['OW', 'N', 'UW'].includes(v) ? v : 'all'});
export const ratingsAssetValue = v => ({ratingAsset: ['stock', 'crypto'].includes(v) ? v : 'all'});
const streetText = s => {
  const c = s?.counts || {}, total = (c.Buy || 0) + (c.Hold || 0) + (c.Sell || 0);
  return total ? `${c.Buy || 0} Buy · ${c.Hold || 0} Hold · ${c.Sell || 0} Sell` : 'no calls seen';
};
const newestText = s => s?.newest ? `${s.newest.firm} to ${s.newest.to}, ${M.dayIL(s.newest.at)}` : '—';
// The record's headline: the longest horizon with a scored call, ours and the banks' hit rates, the OW-UW spread.
export function ratingsRecord(rec) {
  const hs = Array.isArray(rec?.horizons) ? rec.horizons : [];
  const tally = (book, h) => Object.values(book?.[h]?.by_rating || {}).reduce((a, g) => ({n: a.n + (g.n || 0), hits: a.hits + (g.hits || 0)}), {n: 0, hits: 0});
  const h = [...hs].reverse().find(k => tally(rec.ours, k).n > 0);
  const calls = {ours: rec?.ours?.calls ?? null, street: rec?.street?.calls ?? null};
  if (rec?.status !== 'ok' || !h) return {pending: true, status: rec?.status || 'missing', reason: rec?.reason || '', calls, horizons: hs};
  const ours = tally(rec.ours, h), street = tally(rec.street, h);
  return {pending: false, h, calls, ours, street, spread: rec.ours[h].ow_minus_uw_pct, asof: rec.as_of, pricesAsOf: rec.prices_as_of};
}
export function ratingsRows(payload, ui = {}) {
  const f = ui.ratingFilter || 'all', a = ui.ratingAsset || 'all';
  return (Array.isArray(payload?.ratings) ? payload.ratings : []).filter(r => (f === 'all' || r.rating === f) && (a === 'all' || r.asset === a));
}
const pctOf = g => g.n ? `${Math.round(100 * g.hits / g.n)}%` : '—';
function ratingsStrip(payload, rec) {
  const st = payload.street || {}, why = rec.pending ? (rec.status === 'error' ? `record unreadable: ${rec.reason}` : 'no call is old enough to score yet') : '';
  const cells = rec.pending ? [
    {key: 'ours', label: 'Our hit rate', value: null, why}, {key: 'banks', label: 'Banks’ hit rate', value: null, why},
    {key: 'spread', label: 'Overweight minus Underweight', value: null, why}]
    : [{key: 'ours', label: 'Our hit rate', value: pctOf(rec.ours), basis: `${rec.h} against ${rec.ours.n} scored calls`, asof: rec.pricesAsOf},
      {key: 'banks', label: 'Banks’ hit rate', value: pctOf(rec.street), basis: `${rec.h} against ${rec.street.n} scored calls`, asof: rec.pricesAsOf},
      {key: 'spread', label: 'Overweight minus Underweight', value: finite(rec.spread) ? num(rec.spread, `${rec.spread > 0 ? '+' : rec.spread < 0 ? '−' : ''}${M.num(Math.abs(rec.spread), 1)}%`) : null, basis: `${rec.h} excess return`, why: 'one side has no scored call yet'}];
  cells.push({key: 'agree', label: 'Agrees with the banks', value: finite(st.agreement) ? `${Math.round(st.agreement * 100)}%` : null, warn: !!st.copying,
    basis: `${st.agree ?? 0} of ${st.covered ?? 0} names the banks cover`, why: 'no bank call seen in a headline yet',
    title: st.copying ? 'Above 90%: the desk is copying the banks.' : 'Banks seen in news headlines only; coverage is partial.'});
  return statStrip(cells, {label: 'Record of the ratings', cls: 'rt-strip'});
}
function ratingsDrawer(r) {
  const refs = (r.refs || []).map((id, n) => `<li><span class="rt-n">${n + 1}</span><code>${esc(id)}</code></li>`).join('');
  return `<div class="rt-drawer" data-rating-drawer="${esc(r.symbol)}"><p class="rt-label">${esc(RATINGS_LABEL)}</p>
    <h3>Thesis</h3><p>${esc(r.thesis)}</p><h3>Bear case</h3><p>${esc(r.bear_case)}</p>
    ${(r.catalysts || []).length ? `<h3>Catalysts</h3><ul>${r.catalysts.map(c => `<li>${esc(c)}</li>`).join('')}</ul>` : ''}
    <h3>Against the banks</h3><p>${esc(STANCE_WORDS[r.street_stance] || r.street_stance)}${r.street_reason ? `: ${esc(r.street_reason)}` : ''} <small>${esc(streetText(r.street))}</small></p>
    <h3>Facts cited</h3><ol class="rt-refs">${refs}</ol>
    ${provenanceHtml({routine: 'Quant Desk rating', model: r.model, at: r.at, prompt: r.prompt_version})}</div>`;
}
export function ratingsPanel(payload, ui = {}, {failed = false} = {}) {
  const id = 'section:ratings', cls = 'wide rs-ratings';
  if (!payload) return panel('Quant Desk ratings', failed ? `<p class="v-empty warn-line" role="status">Ratings read failed. ${button('Retry read', {size: 'sm', attrs: 'data-retry="ratings"'})}</p>` : '<p class="v-empty">Loading…</p>', {id, cls, mn: 'RTG'});
  const all = Array.isArray(payload.ratings) ? payload.ratings : [], rows = ratingsRows(payload, ui), rec = ratingsRecord(payload.record);
  if (!all.length) return panel('Quant Desk ratings', `<p class="rt-label">${esc(RATINGS_LABEL)}</p>${muted('No ratings yet: the owner PC pushes them nightly and the first batch has not arrived.')}`, {id, cls, mn: 'RTG'});
  const by = payload.by_rating || {}, st = payload.street || {};
  const head = `Overweight ${by.OW ?? 0}, Neutral ${by.N ?? 0}, Underweight ${by.UW ?? 0} of ${payload.count} names`
    + (finite(st.agreement) ? `; agrees with the banks on ${Math.round(st.agreement * 100)}% of the ${st.covered} they cover` : '; no bank calls seen yet');
  const stale = payload.stale ? `<p class="warn-line" data-ratings-stale>${payload.stale} rating${payload.stale === 1 ? ' is' : 's are'} more than 8 days old.</p>` : '';
  // #3056: the feed's own row (service.ratings_source): two nights without a push is said, not hidden behind old ratings
  const feed = payload.feed?.status === 'stale' ? `<p class="warn-line" data-ratings-feed-stale>Newest rating ${esc(M.ago(payload.feed.updatedAt))} (${esc(M.dayIL(payload.feed.updatedAt))}): the nightly push from the owner PC has not arrived for over ${payload.feed.staleAfterHours} h.</p>` : '';
  const copy = st.copying ? '<p class="warn-line" data-ratings-copying>Agreement is above 90%: the desk is copying the banks.</p>' : '';
  const open = ui.ratingOpen || null;
  const cols = [
    {h: 'Name', key: 'name', sortValue: r => r.symbol, cell: r => `<button type="button" class="rt-open" data-rating-open="${esc(r.symbol)}" aria-expanded="${r.symbol === open}" aria-label="${esc(`${r.symbol}: thesis and sources`)}">${esc(r.symbol)}</button>${r.stale ? ' <small class="warn" title="Older than 8 days">stale</small>' : ''}`},
    {h: 'Our rating', key: 'rating', sortValue: r => ['UW', 'N', 'OW'].indexOf(r.rating), cell: r => `<b class="rt-r ${RATING_TONE[r.rating]}" title="${esc(`${RATING_WORDS[r.rating]}. ${RATINGS_LABEL}`)}">${esc(r.rating)}</b>`},
    {h: 'Conviction', title: 'The model’s confidence, 0 to 100', key: 'conviction', n: 1, p: 2, sortValue: r => r.conviction, cell: r => esc(M.num(r.conviction * 100, 0))},
    {h: 'Target', title: '12-month target return', key: 'target', n: 1, sortValue: r => r.target_pct, cell: r => num(r.target_pct, `${r.target_pct > 0 ? '+' : r.target_pct < 0 ? '−' : ''}${M.num(Math.abs(r.target_pct), 0)}%`)},
    {h: 'Banks', key: 'banks', p: 2, cell: r => esc(streetText(r.street))},
    {h: 'Newest bank change', key: 'newest', p: 3, cell: r => esc(newestText(r.street))},
    {h: 'Agrees', key: 'agree', p: 2, cell: r => `<span title="${esc(r.street_reason || '')}">${esc(STANCE_WORDS[r.street_stance] || '—')}</span>`}];
  const table_ = table(cols, rows, {id: 'ratings-table', sortTable: 'ratings', defaultSort: {key: 'conviction', dir: 'desc'}, rowAttrs: r => `data-rating="${esc(r.symbol)}"`,
    expand: {isOpen: r => r.symbol === open, body: ratingsDrawer}, empty: 'No rating matches these filters.'});
  const tools = filterMenu('ratings-rating', 'Rating', [{value: 'all', label: 'All'}, ...Object.entries(RATING_WORDS).map(([value, label]) => ({value, label}))], ui.ratingFilter || 'all')
    + filterMenu('ratings-asset', 'Asset', [{value: 'all', label: 'All'}, {value: 'stock', label: 'Stocks'}, {value: 'crypto', label: 'Crypto'}], ui.ratingAsset || 'all');
  const pend = rec.pending ? `<p class="v-empty" data-ratings-pending>${rec.status === 'error' ? `The record could not be read (${esc(rec.reason)}).` : `Record pending${finite(rec.calls.ours) ? `: ${rec.calls.ours} calls entered` : ''}. Each is scored 1, 3, 6 and 12 months after it is published, against SPY (BTC for coins), so the first scores arrive in about a month.`}</p>` : '';
  const body = `<p class="rt-answer">${esc(head)}</p><p class="rt-label">${esc(RATINGS_LABEL)}</p>${feed}${stale}${copy}${ratingsStrip(payload, rec)}${pend}
    <div class="rt-tools">${tools}</div>${table_}
    <p class="cap">Names, sectors and the return since each rating are not served yet. Banks are read from news headlines only, so coverage is partial. Source: ${esc(payload.as_of ? `ratings as of ${M.dayIL(payload.as_of)}` : 'no rating yet')}${rec.pricesAsOf ? `; prices as of ${esc(rec.pricesAsOf)}` : ''}.</p>`;
  return panel('Quant Desk ratings', body, {id, cls, mn: 'RTG', asof: payload.as_of ? `as of ${M.dayIL(payload.as_of)}` : '', stale: payload.stale === payload.count, tag: `${rows.length} of ${all.length}`, tools: ''});
}

export function researchWorkspacePage(desk, research, ui, curves = {}, placeholder = '') {
  const openId = typeof ui.open === 'string' ? ui.open : (ui.open?.research || ui.id);
  const entity = M.researchEntity(openId);
  const sleeveId = entity?.kind === 'sleeve' ? entity.id : null;
  const decisions = researchDecisionAttention(research), experiments = research?.leaderboard?.experiments;
  const waiting = waitingDecisions(research).length;
  return researchAnswerHtml(desk, research, ui.read) + researchStats(desk, research, ui.read, M.NOW(), ui.equity)
    + sleevesPanel(desk, {...ui, open: sleeveId ? M.sleeveKey(sleeveId) : ui.open}) + whatsNextPanel(research)
    + folds(fold('research-ratings', 'Quant Desk ratings', ratingsPanel(ui.ratings, ui, {failed: ui.ratingsFailed}), {note: ui.ratings?.count ? `${ui.ratings.count} names` : '', open: openId === 'section:ratings'}),
      fold('research-decisions', 'Owner decisions', decisions, {note: `<span class="warn">${waiting} waiting</span>`}),
      fold('research-graveyard', 'Rejected ideas', research ? graveyardPanel(research) : ''),
      fold('research-experiments', 'Saved experiments', research ? researchPage(research, {...ui, embedded: true, open: entity?.kind === 'experiment' ? entity.id : null}, curves)
        : panel('Saved experiments', placeholder || muted('Research read unavailable.'), {id: 'section:experiments', cls: 'wide'}), {note: Array.isArray(experiments) ? M.plural(experimentsCount(experiments).n, 'experiment') : '', open: entity?.kind === 'experiment'}), ui.homes);
}

