// Trader room v2: page 4, Execution (venue readiness, the decision entry, fills, probes).
// Split out of v2-views.js (ADR 0024); v2-views.js re-exports everything here.
import * as M from './v2-model.js';
import {evidenceRoute, evidenceUrl} from './workspace.js';
import {FX, nevLead, panel, muted, failLine, nsLine, vcode, table, answer, statStrip, segmented} from './v2-ui.js';
import {marketTime} from './v2-markets.js';
import {tradesLens} from './ai-lens.js';

const {esc, finite} = M;

// ---------------------------------------------------------------- 4 Execution
const STEP = {data_parity: 'Data parity', fill_record: 'Fill record', kill_switch: 'Loss limit switch', limits: 'Limits', prod_keys: 'Production keys'};
export function bookImbalanceSvg(bidDepth, askDepth) {
  if (!finite(bidDepth) && !finite(askDepth)) return '';
  const b = Math.max(0, finite(bidDepth) ? bidDepth : 0);
  const a = Math.max(0, finite(askDepth) ? askDepth : 0);
  const tot = b + a;
  if (tot <= 0) return '';
  const ratio = b / tot;
  const bidW = Math.max(1, Math.min(33, Math.round(ratio * 34)));
  const askW = Math.max(1, 34 - bidW);
  const askX = bidW + 1;
  const pctBid = Math.round(ratio * 100);
  return `<svg class="book-imbalance" viewBox="0 0 36 6" width="36" height="6" role="img" aria-label="Book imbalance: ${pctBid}% bid, ${100 - pctBid}% ask"><rect class="imb-bid" x="0" y="0" width="${bidW}" height="6" rx="1"/><rect class="imb-ask" x="${askX}" y="0" width="${askW}" height="6" rx="1"/></svg>`;
}

export function orderDepthLadderSvg(order, quote) {
  if (!order) return '';
  let pegX = 24;
  if (finite(order.limit) && finite(quote?.bid) && finite(quote?.ask) && quote.ask > quote.bid) {
    const ratio = Math.max(0, Math.min(1, (order.limit - quote.bid) / (quote.ask - quote.bid)));
    pegX = Math.round(6 + ratio * 36);
  } else if (order.side === 'buy' || String(order.action || '').toLowerCase().includes('buy')) {
    pegX = 12;
  } else if (order.side === 'sell' || String(order.action || '').toLowerCase().includes('sell')) {
    pegX = 36;
  }
  return `<span class="order-depth-ladder" title="${esc(order.action || 'order')} depth positioning"><svg viewBox="0 0 48 10" width="48" height="10" aria-hidden="true"><line x1="6" y1="5" x2="42" y2="5" class="ladder-track" stroke-width="2" stroke-linecap="round"/><circle cx="6" cy="5" r="2.5" class="ladder-bid"/><circle cx="42" cy="5" r="2.5" class="ladder-ask"/><circle cx="${pegX}" cy="5" r="3.5" class="ladder-peg"/></svg></span>`;
}

export function fillTimelineRibbon(orders) {
  if (!Array.isArray(orders) || !orders.length) return '';
  const n = orders.length;
  const w = 480, h = 32, midY = 16;
  const nodes = orders.map((o, i) => {
    const x = n > 1 ? Math.round(16 + (i / (n - 1)) * (w - 32)) : 240;
    const isLong = M.sideLong(o.side);
    const slip = finite(o.slip_bps) ? o.slip_bps : 0;
    const y = Math.max(5, Math.min(27, midY + Math.round(slip * 0.75)));
    const qty = Math.abs(o.qty || 1);
    const r = Math.min(6, Math.max(2.5, +(2.5 + Math.log10(qty) * 0.8).toFixed(1)));
    const cls = isLong ? 'ribbon-fill-buy' : 'ribbon-fill-sell';
    const slipText = finite(o.slip_bps) ? ` · ${M.sBp(o.slip_bps)} bp vs mid` : '';
    const title = `${esc(o.symbol)} ${esc(o.side || '')} ${M.qty(o.qty)} @ ${M.price(o.price)}${slipText}`;
    return `<circle cx="${x}" cy="${y}" r="${r}" class="${cls}"><title>${title}</title></circle>`;
  }).join('');

  return `<div class="fill-timeline-ribbon" role="region" aria-label="Fill execution timeline"><svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" role="img"><line x1="8" y1="${midY}" x2="${w - 8}" y2="${midY}" class="ribbon-baseline"/><text x="12" y="8" class="ribbon-axis-lbl">better</text><text x="12" y="30" class="ribbon-axis-lbl">worse</text>${nodes}</svg></div>`;
}

export function slippageRibbonSvg(slipDist) {
  if (!slipDist || typeof slipDist !== 'object') return '';
  const p10 = slipDist.p10, p25 = slipDist.p25, p50 = slipDist.p50 ?? slipDist.median, p75 = slipDist.p75, p90 = slipDist.p90, p99 = slipDist.p99;
  if (!finite(p50) && !finite(p10) && !finite(p90)) return '';

  const minVal = finite(slipDist.min) ? slipDist.min : finite(p10) ? p10 : -2;
  const maxVal = finite(slipDist.max) ? slipDist.max : finite(p99) ? p99 : finite(p90) ? p90 : 5;
  const plotMin = Math.min(-1, minVal - 0.5);
  const plotMax = Math.max(1, maxVal + 0.5);
  const span = plotMax > plotMin ? plotMax - plotMin : 2;

  const w = 480, h = 48;
  const padL = 20, padR = 20;
  const plotW = w - padL - padR;

  const getX = v => Math.round(padL + ((v - plotMin) / span) * plotW);

  const x0 = getX(0);
  const xP10 = finite(p10) ? getX(p10) : null;
  const xP25 = finite(p25) ? getX(p25) : null;
  const xP50 = finite(p50) ? getX(p50) : null;
  const xP75 = finite(p75) ? getX(p75) : null;
  const xP90 = finite(p90) ? getX(p90) : null;
  const xP99 = finite(p99) ? getX(p99) : null;

  const trackY = 16, trackH = 14;
  const bgImprove = `<rect x="${padL}" y="${trackY}" width="${Math.max(0, x0 - padL)}" height="${trackH}" class="slip-bg-improve"/>`;
  const bgDrag = `<rect x="${x0}" y="${trackY}" width="${Math.max(0, w - padR - x0)}" height="${trackH}" class="slip-bg-drag"/>`;

  let iqrBox = '';
  if (xP25 !== null && xP75 !== null && xP75 >= xP25) {
    iqrBox = `<rect x="${xP25}" y="${trackY}" width="${Math.max(2, xP75 - xP25)}" height="${trackH}" class="slip-iqr" rx="2"><title>IQR (P25 to P75): ${M.sBp(p25)} to ${M.sBp(p75)} bp</title></rect>`;
  }

  let whisker = '';
  const wL = xP10 ?? xP25;
  const wR = xP99 ?? xP90 ?? xP75;
  if (wL !== null && wR !== null && wR >= wL) {
    whisker = `<line x1="${wL}" y1="${trackY + Math.round(trackH / 2)}" x2="${wR}" y2="${trackY + Math.round(trackH / 2)}" class="slip-whisker"/>`;
  }

  let markers = '';
  if (xP10 !== null) {
    markers += `<line x1="${xP10}" y1="${trackY}" x2="${xP10}" y2="${trackY + trackH}" class="slip-tick slip-p10"/>`;
  }
  if (xP90 !== null) {
    markers += `<line x1="${xP90}" y1="${trackY}" x2="${xP90}" y2="${trackY + trackH}" class="slip-tick slip-p90"/>`;
  }

  let medianMarker = '';
  if (xP50 !== null) {
    medianMarker = `<line x1="${xP50}" y1="${trackY - 3}" x2="${xP50}" y2="${trackY + trackH + 3}" class="slip-p50-line"/>`
      + `<polygon points="${xP50 - 4},${trackY - 4} ${xP50 + 4},${trackY - 4} ${xP50},${trackY + 1}" class="slip-p50-marker"/>`
      + `<text x="${xP50}" y="9" text-anchor="middle" class="slip-p50-lbl">P50 ${M.sBp(p50)}</text>`;
  }

  const zeroLine = `<line x1="${x0}" y1="${trackY - 4}" x2="${x0}" y2="${trackY + trackH + 4}" class="slip-zero-line"/>`
    + `<text x="${x0}" y="${h - 4}" text-anchor="middle" class="slip-zero-lbl">0 bp (Mid)</text>`;

  const zoneLabels = `<text x="${padL + 4}" y="${h - 4}" class="slip-zone-lbl slip-zone-improve">← Better than mid</text>`
    + `<text x="${w - padR - 4}" y="${h - 4}" text-anchor="end" class="slip-zone-lbl slip-zone-drag">Worse than mid (cost) →</text>`;

  return `<div class="slippage-ribbon-svg"><svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" role="img" aria-label="Price vs mid percentiles: P10 ${M.sBp(p10)}, P50 ${M.sBp(p50)}, P90 ${M.sBp(p90)}">${bgImprove}${bgDrag}${whisker}${iqrBox}${markers}${zeroLine}${medianMarker}${zoneLabels}</svg></div>`;
}

export function latencyBarsSvg(venues) {
  if (!venues) return '';
  let list = [];
  if (Array.isArray(venues)) {
    list = venues.map(v => ({
      id: v.id,
      name: v.name || (v.id === 'alpaca' ? 'Alpaca' : v.id === 'bybit' ? 'Bybit Demo' : v.id === 'okx' ? 'OKX Demo' : (M.venueName(v.id) || v.id)),
      lat: finite(v.latency_p50) ? v.latency_p50 : finite(v.latency_ms) ? v.latency_ms : finite(v.quality?.latency_ms) ? v.quality.latency_ms : null,
    }));
  } else if (typeof venues === 'object') {
    list = Object.entries(venues).map(([k, v]) => ({
      id: k,
      name: k === 'alpaca' ? 'Alpaca' : k === 'bybit' ? 'Bybit Demo' : k === 'okx' ? 'OKX Demo' : (M.venueName(k) || k),
      lat: finite(v?.latency_p50) ? v.latency_p50 : finite(v?.latency_ms) ? v.latency_ms : finite(v?.p50) ? v.p50 : null,
    }));
  }
  const valid = list.filter(x => finite(x.lat) && x.lat > 0);
  if (!valid.length) return '';

  const maxLat = Math.max(...valid.map(x => x.lat), 50);
  const w = 320, rowH = 22, padT = 8, padB = 8;
  const h = padT + valid.length * rowH + padB;
  const barMaxW = 140;

  const rows = valid.map((item, i) => {
    const y = padT + i * rowH;
    const barW = Math.max(3, Math.min(barMaxW, Math.round((item.lat / maxLat) * barMaxW)));
    const cls = `lat-bar-${item.id}`;
    return `<g class="lat-row" data-venue="${esc(item.id)}">`
      + `<text x="75" y="${y + 13}" text-anchor="end" class="lat-venue-lbl">${esc(item.name)}</text>`
      + `<rect x="82" y="${y + 3}" width="${barMaxW}" height="12" rx="2" class="lat-bar-track"/>`
      + `<rect x="82" y="${y + 3}" width="${barW}" height="12" rx="2" class="lat-bar-fill ${cls}"/>`
      + `<text x="${82 + barW + 6}" y="${y + 13}" class="lat-val-lbl">${Math.round(item.lat)} ms</text>`
      + `</g>`;
  }).join('');

  return `<div class="latency-bars-svg"><svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" role="img" aria-label="Venue latency benchmarks">${rows}</svg></div>`;
}

function extractSlipDistFromDesk(desk) {
  const venues = desk?.venues || [];
  const alpaca = venues.find(v => v.id === 'alpaca');
  if (alpaca?.quality && (finite(alpaca.quality.median_slip_bps) || finite(alpaca.quality.p90_slip_bps))) {
    return {
      p50: alpaca.quality.median_slip_bps ?? null,
      p90: alpaca.quality.p90_slip_bps ?? null,
    };
  }
  return {};
}

function extractVenuesFromDesk(desk) {
  const out = {};
  for (const v of desk?.venues || []) {
    out[v.id] = {
      count: v.fills_n ?? 0,
      latency_p50: finite(v.quality?.latency_ms) ? v.quality.latency_ms : null,
      slippage_p50: finite(v.quality?.median_slip_bps) ? v.quality.median_slip_bps : null,
    };
  }
  const probeRows = M.probeRows(desk?.probes) || [];
  for (const p of probeRows) {
    if (p.venue && finite(p.latency_ms)) {
      if (!out[p.venue]) out[p.venue] = {count: 0};
      out[p.venue].latency_p50 = p.latency_ms;
    }
  }
  return out;
}

// What the Costs segment's first line and strip both read: the median fill against the mid, the fills it rests on, and the
// equity test orders' real round-trip cost beside the cost the research gate assumed (all served: /api/execution, probes).
export function costFacts(desk, execData = null) {
  const data = execData || desk?.execution, slip = data?.slippage_bp || data?.slippage || extractSlipDistFromDesk(desk);
  return {data, med: finite(slip?.p50) ? slip.p50 : null, measured: finite(data?.measured) ? data.measured : null, count: finite(data?.count) ? data.count : null,
    probe: M.probeRows(desk?.probes).find(r => r.venue === 'alpaca' && finite(r.avg_actual_cost_bps) && finite(r.model_cost_bps)) || null};
}
// The Costs segment's own first line (not the Today headline the Orders segment opens with).
export function costsAnswer(desk, execData = null) {
  const f = costFacts(desk, execData), at = f.data?.as_of, ok = Number.isFinite(Date.parse(at));
  const fills = f.med === null ? 'No fill has a recorded mid yet, so what fills cost is unknown'
    : `Fills cost a median ${M.sBp(f.med)} bp against the mid${f.measured !== null ? ` over ${M.plural(f.measured, 'measured fill')}` : ''}`;
  const tests = f.probe ? `test orders paid ${M.num(f.probe.avg_actual_cost_bps, 1)} bp a round trip against ${M.num(f.probe.model_cost_bps, 1)} bp assumed` : 'no test order has a measured cost yet';
  return answer({headline: `${fills}; ${tests}.`, asof: ok ? `as of ${M.hmIL(at)} IL` : '', asofTitle: ok ? `Fill window as of ${M.dayIL(at)} ${M.hmIL(at)} IL` : '', stale: !ok,
    sources: [{label: 'Fill quality against the market mid', href: '#trades/costs'}, {label: 'Test orders', href: '#trades/costs'}], follow: [{label: 'Orders', href: '#trades'}, {label: 'Journal', href: '#trades/journal'}]});
}
export function executionCockpitPanel(desk, execData = null) {
  const data = execData || desk?.execution;
  const slipDist = data?.slippage_bp || data?.slippage || extractSlipDistFromDesk(desk);
  const latDist = data?.latency_ms || data?.latency || {};
  const pi = data?.price_improvement;
  const rawVenues = (data?.venues && Object.keys(data.venues).length) ? data.venues : extractVenuesFromDesk(desk);

  const hasSlip = finite(slipDist?.p50) || finite(slipDist?.p10) || finite(slipDist?.p90);
  const hasVenues = Object.values(rawVenues).some(v => finite(v?.latency_p50) || finite(v?.latency_ms));

  // No measured fill is not 0%: the badge says nothing was measured instead of a zero (data.measured, lab/marketdata/execution.py).
  const piBadge = pi && finite(pi.volume_pct) && data?.measured !== 0
    ? `<span class="price-improvement-badge${pi.volume_pct > 0 ? ' gain' : ''}" title="${esc(pi.count ? `${pi.count} fills price improved` : 'Fills executed inside mid')}">${esc(M.num(pi.volume_pct, 0))}% of volume filled better than mid${finite(pi.avg_improvement_bp) ? `, avg +${esc(M.num(pi.avg_improvement_bp, 1))} bp` : ''}</span>`
    : `<span class="price-improvement-badge neutral">Filled better than mid: no fill measured against a mid yet</span>`;

  // The numbers a trader reads, not the distribution's tails: the median fill against the mid, how many fills it rests on, and the
  // cost the research gate assumed beside what the test orders really paid (probes: one round trip, both in bp).
  const {med, measured: measuredN, probe} = costFacts(desk, execData);
  const stat = (lbl, val, cls = '', title = '') => `<div class="cockpit-stat${cls ? ' ' + cls : ''}"${title ? ` title="${esc(title)}"` : ''}><span class="cockpit-stat-lbl">${esc(lbl)}</span><span class="cockpit-stat-val${finite(med) && lbl === 'Median price vs mid' ? (med < 0 ? ' gain' : med > 0 ? ' drag' : '') : ''}">${val}</span></div>`;
  const dash = reason => `<span class="muted" title="${esc(reason)}">—</span>`;
  const statPills = stat('Median price vs mid', finite(med) ? `${M.sBp(med)} <small>bp</small>` : dash('No fill has a recorded mid yet'), 'stat-primary', 'Median fill price against the market mid; positive is a cost to us')
    + stat('Fills measured', measuredN !== null ? `${M.num(measuredN, 0)}${finite(data?.count) ? ` <small>of ${M.num(data.count, 0)}</small>` : ''}` : dash('The count of measured fills is not served'))
    + stat('Test orders vs assumed', probe ? `${M.num(probe.avg_actual_cost_bps, 1)} <small>bp vs ${M.num(probe.model_cost_bps, 1)} bp assumed</small>` : dash('No test order has a cost and an assumed cost yet'), '', 'Average real round-trip cost of the equity test orders against the stressed cost the research gate assumes');
  const ribbon = hasSlip ? slippageRibbonSvg(slipDist) : '<p class="v-empty">Price vs mid: awaiting fills with recorded mid.</p>';
  const latSvg = hasVenues ? latencyBarsSvg(rawVenues) : '<p class="v-empty">Latency benchmarks: awaiting test orders.</p>';

  const latSummary = finite(latDist?.p50)
    ? `<span class="cockpit-lat-summary">Median ${Math.round(latDist.p50)} ms${finite(latDist.p90) ? ` · P90 ${Math.round(latDist.p90)} ms` : ''}${finite(latDist.p99) ? ` · P99 ${Math.round(latDist.p99)} ms` : ''}</span>`
    : '';

  // What a venue's figure measures when it is not a market order's (`venues[v].basis`, #2981: Kalshi's resting limits).
  const basisNotes = Object.entries(rawVenues).filter(([, v]) => v?.basis?.latency)
    .map(([k, v]) => `<p class="cap lat-basis" data-venue="${esc(k)}">${esc(M.venueName(k) || k)}: ${esc(v.basis.latency)}.</p>`).join('');

  // The window this panel measures (`/api/execution`: the latest `limit` recorded fills, all venues), never a bare count.
  const since = Number.isFinite(Date.parse(data?.since)) ? M.dayIL(data.since) : '';
  const tag = data?.count ? `all venues${since ? ` since ${since}` : ''}, n=${data.count}${finite(data.limit) && data.count >= data.limit ? ` (latest ${data.limit})` : ''} fills, ${finite(data.measured) ? data.measured : '—'} with a mid` : 'no fills recorded yet';
  return `<section class="panel execution-cockpit wide" id="cockpit"><header class="cockpit-header"><div class="cockpit-heading"><span class="v-mn" title="Function COST: type it in the command bar to open this page">COST</span><h3>Execution quality</h3><span class="panel-tag">${esc(tag)}</span></div></header>`
    + `<div class="cockpit-hero">`
    + `<div class="cockpit-top-bar"><div class="cockpit-badges">${piBadge}</div><div class="cockpit-stats-strip">${statPills}</div></div>`
    + `<div class="cockpit-grid">`
    + `<div class="cockpit-col cockpit-slip"><h3>Price vs mid</h3><p class="cap">Fill price against the market mid, in basis points (1 bp = 0.01%). Positive = cost to us; negative = filled better than mid.</p>${ribbon}</div>`
    + `<div class="cockpit-col cockpit-latency"><h3>Venue latency benchmarks ${latSummary}</h3><p class="cap">Order-to-fill turnaround by execution venue.</p>${latSvg}${basisNotes}</div>`
    + `</div>`
    + `</div></section>`;
}

export function ladder(v) {
  const c = v?.readiness?.checks || [];
  return `<span class="ladder" aria-label="${esc(c.map(x => `${STEP[x.id] || x.id} ${x.ok ? 'done' : 'open'}`).join(', '))}">${c.map(x => `<i class="${x.ok ? 'ok' : ''}${x.id === 'prod_keys' ? ' user' : ''}" title="${esc(STEP[x.id] || x.id)}: ${esc(x.detail || '')}"></i>`).join('')}</span>`;
}
function venueDetail(v) {
  const steps = (v.readiness?.checks || []).map(c => `<li class="${c.ok ? 'ok' : ''}"><i aria-hidden="true">${c.ok ? '✓' : c.id === 'prod_keys' ? '◇' : '·'}</i><b>${esc(STEP[c.id] || c.id)}</b>${finite(c.n) ? `<span class="n">${c.n} / ${c.need}</span>` : ''}<span class="muted-2">${esc(c.detail || '')}</span></li>`).join('');
  const s = M.slipOf(v);
  const chart = (v.quality?.series || []).length ? `<div class="chart ch-slip1" data-chart="slip-venue" data-id="${esc(v.id)}"></div><p class="cap">Rolling median price vs the market mid, ${s.unit === '¢' ? 'cents per contract' : 'bp'}; positive = cost to us.</p>` : '<p class="v-empty">No fills recorded yet.</p>';
  const failed = v.readiness?.error ? failLine('readiness', v.readiness.error) : '';
  const keys = v.keys === true ? 'present' : v.keys === false ? 'not configured' : 'unknown';
  const connection = v.connected === true ? 'connected' : v.connected === false ? 'disconnected' : 'unknown';
  return `<div class="split"><div><h3>Readiness detail</h3><p class="cap">Keys: ${keys} · Account: ${connection} · Stage: ${esc(v.readiness?.stage || 'unknown')}</p>${ladder(v)}${failed}<ol class="steps">${steps}</ol><p class="cap">Going live is one switch per venue, after the user decides (AGENTS.md). The terminal never offers it.</p></div><div>${chart}</div></div>`;
}
export function decisionEntryPanel(desk) {
  const orders = (desk?.accounts?.alpaca_orders || []).filter(o => evidenceUrl('order', o.ref));
  const links = orders.map(o => `<li><a href="${esc(evidenceRoute('order', o.ref))}" data-evidence-kind="order" data-evidence-id="${esc(o.ref)}"><b>${esc(o.symbol || 'Order')}</b><span>${esc([o.side, o.status || 'status unknown'].filter(Boolean).join(' · '))}<br>${esc(o.ref)}</span><small>Inspect →</small></a></li>`).join('');
  const refs = orders.length ? `<details class="ev-order-picker" data-execution-disclosure="served-orders"><summary>${M.plural(orders.length, `served order reference`)}</summary><ul>${links}</ul></details>` : muted(`No order references in this account response. A known decision ID can still be inspected.`);
  const scope = 'Alpaca paper account';
  return `<details class="execution-evidence" data-execution-disclosure="decision-evidence"><summary>Why the bot traded <span>${orders.length ? `${M.plural(orders.length, 'served order reference')} · ` : ''}${esc(scope)}</span></summary><div id="decision-evidence"><p class="v-empty">Inspect a recorded order, then follow its decision. No-action and blocked evaluations require their recorded trace ID.</p>
    <form id="evidence-lookup" class="ev-lookup"><label>Record type<select name="kind"><option value="order">Order</option><option value="decision">Decision</option></select></label><label class="ev-id-field">Reference or trace ID<input name="id" type="text" autocomplete="off" spellcheck="false" required maxlength="100" placeholder="Served order ref or dt-…"></label><button name="inspect" type="submit">Inspect record <span aria-hidden="true">↗</span></button><p role="status" aria-live="polite"></p></form>${refs}</div></details>`;
}

// A preview describes intent. Its reasons are served annotations, never a join to the fill ledger.
export function executionPlanContext(desk) {
  const job = desk?.plan, plan = job?.value;
  if (!plan) return muted('Plan unavailable; intended actions and blockers are unknown.')
    + (job?.error ? failLine('plan', job.error) : '');
  const at = plan.computed_at, restored = plan.restored || job.restored, cryptoWait = M.cryptoBaselineWait(plan.crypto);
  const stamp = at && Number.isFinite(Date.parse(at)) ? `${M.dayIL(at)} ${M.hmIL(at)} IL` : 'time unknown';
  const retained = (job.error ? failLine('plan refresh', job.error) : '')
    + (plan.error ? failLine('plan preview', plan.error) : '')
    + (job.error || plan.error ? muted('Previously loaded plan; current intent and blockers are unknown.') : '')
    + (cryptoWait ? muted(`${cryptoWait.text}. No crypto orders are planned until then.`)
      : plan.crypto?.error ? failLine('crypto preview', plan.crypto.error) + muted('Retained crypto preview; current crypto intent and blockers are unknown.') : '');
  const expired = [plan.session_at, plan.crypto?.session_at].some(t => M.planSessionState(t) === 'past');
  const context = [];
  for (const [label, part] of [['Equity', plan], ['Crypto', plan.crypto]]) {
    if (!part) continue;
    for (const o of part.orders || []) context.push(`<li><b>${esc(label)} · ${esc(o.symbol)} · ${esc(o.side)}</b>: ${esc(o.why || 'Rationale not served.')}</li>`);
    for (const [name, sleeve] of Object.entries(part.sleeves || {})) {
      if (sleeve?.skipped) context.push(`<li><a href="${esc(M.routeFor('alpha', name))}">${esc(name)}</a> · ${esc(label)} · recorded skip: ${esc(sleeve.skipped)}${sleeve.symbols?.length ? ` (${esc(sleeve.symbols.join(', '))})` : ''}</li>`);
      for (const [symbol, why] of Object.entries(sleeve?.shorts_skipped || {})) context.push(`<li>${esc(label)} · ${esc(name)} · ${esc(symbol)} · short skipped: ${esc(why)}</li>`);
    }
  }
  return retained + (restored ? muted(`Warming up after deploy · restored plan from ${marketTime(restored.ok_at)}${restored.dropped?.includes('crypto') || job.restored?.dropped?.includes('crypto') ? '; crypto plan pending' : ''}`) : '') + muted(`Alpaca paper preview · computed ${stamp}. Planned actions are not submitted orders or fills.`)
    + (expired ? muted('A planned session time has passed; execution outcome is unknown from this preview.') : '')
    + (plan.status && plan.status !== 'preview' ? muted(`Recorded plan status: ${plan.status}`) : '')
    + `<details class="execution-plan-context" data-execution-disclosure="plan-rationale"><summary>Plan rationale and recorded skips</summary><ul>${context.join('') || '<li>No rationale or skips served; this does not confirm that every check passed.</li>'}</ul></details>`;
}

// A preview row always leads with PLAN or PAST, so a planned market order never reads as a live broker order. The
// qualifiers a phone reader needs (outcome unknown, time unknown, provisional) are visible short text; the full
// sentence is real visually-hidden text for assistive technology and the hover title.
export function executionStatus(o) {
  if (!o.planState) return `<span class="execution-row-status" title="${esc(o.status)}">${esc(o.status)}</span>`;
  const chip=(text,title,warn=false,cls='')=>`<span class="execution-status-chip${warn ? ' warn' : ''}${cls}" title="${esc(title)}">${text}</span>`;
  const past=o.planState === 'past', unknownTime=o.planState === 'unknown';
  const full=[...new Set([past ? 'past plan' : unknownTime ? 'plan time unknown' : 'planned preview, not a submitted order',
    (past || unknownTime) && 'outcome unknown', o.sourceFailed && 'source failed', o.restored && 'restored preview',
    o.provisional && (o.provisionalText || 'provisional'), o.staleQuote && 'stale quote', (o.type === 'market order' || o.staleQuote) && 'market order'].filter(Boolean))].join(' · ');
  const note=past ? 'outcome unknown' : unknownTime ? 'time unknown' : o.provisional ? 'provisional' : '';
  const visual=[past ? chip('PAST','Past plan; execution outcome unknown') : chip('PLAN','Planned preview; not a submitted order'),
    o.type === 'market order' || o.staleQuote ? chip('MKT','Market order',false,' mkt') : '',
    note ? `<span class="execution-status-note${unknownTime ? ' warn' : ''}">${note}</span>` : '',
    o.sourceFailed ? chip('FAIL','Source failed; current intent and blockers unknown',true) : '',
    o.staleQuote ? chip('STALE','Stale quote; market order',true) : '',
    o.restored ? chip('RSTR','Restored preview') : ''].filter(Boolean).join('');
  return `<span class="execution-row-status muted-2" title="${esc(full)}"><span class="sr-only">${esc(full)}</span><span class="execution-status-visual" aria-hidden="true">${visual}</span></span>`;
}

// The order's receipt (`checks`, docs/operations/kill-switches.md "Order receipt (checks)"): one small line under the status, the ladder in its title.
export function checksLine(o) {
  const c = M.orderChecks(o?.checks);
  return c ? `<small class="exec-checks${c.tone ? ` ${c.tone}` : ''}" title="${esc(c.title)}">${esc(c.text)}</small>` : '';
}

// The venues table (readiness, orders, fills with a mid, price vs mid, fees): it lives on System.
export function venuesPanel(desk, ui = {}) {
  const venues = desk?.venues || [];
  const feedOf = v => (ui.feeds || []).find(f => f.venue === v.id || f.venue === v.name?.toLowerCase()) || (desk?.marketdata?.health || []).find(f => f.venue === v.id);
  const vcols = [
    {h: 'Venue', p: 1, cell: v => `${vcode(v.id,v.role)}<span class="nm" title="${esc(v.name)}${v.role === 'reference' ? ' · reference' : ''}">${esc(v.name)}${v.role === 'reference' ? ' · reference' : ''}</span>`},
    {h: 'Read', p: 1, title: 'Can we read it: account connection and feed quote', cell: v => {
      const f = feedOf(v);
      if (v.connected === false) return '<b class="st st-bad" title="Account disconnected">disconnected</b>';
      if (f?.blocked) return `<b class="st st-warn" title="${esc(f.blocked)}">blocked</b>`;
      if (v.readiness?.error) return `<b class="st st-warn" title="${esc(v.readiness.error)}">error</b>`;
      if (v.connected === true || f?.last_quote_at) return '<b class="st st-pass" title="Feed and account readable">read ok</b>';
      if (f?.expected === false) return '<span class="muted-2">not polled</span>';
      return '<span class="muted">—</span>';
    }},
    {h: 'Trade', p: 1, title: 'Can we trade it: execution role, keys, and readiness stage', cell: v => {
      if (v.role === 'reference') return '<span class="muted-2" title="Market data reference only; no order path">reference</span>';
      if (v.keys === false) return '<b class="st st-warn" title="API keys not configured">no keys</b>';
      const stage = v.readiness?.stage;
      const cls = stage === 'ready' || stage === 'demo' ? 'st-pass' : stage === 'blocked' ? 'st-bad' : 'st-warn';
      const label = stage ? esc(stage) : esc(v.env || 'tradeable');
      return `<b class="st ${cls}" title="Environment: ${esc(v.env || 'unknown')} · Stage: ${esc(stage || 'unknown')}">${label}</b>`;
    }},
    {h: 'Env', p: 2, cell: v => `<span class="muted-2">${esc(v.env)}</span>`},
    {h: 'Orders 24h', p: 3, n: 1, cell: v => v.orders_24h ?? '—'},
    // Fills that carry a market mid (the fill-quality record), of all the venue's fills where the ledger serves the
    // count (audit #6: "Fills 0" read as no fills next to 33 Kalshi fills).
    {h: 'Fills recorded', p: 2, n: 1, title: 'Fills in the fill-quality record (each looked up against a market mid), of all the venue fills in the ledger since it began',
      cell: v => { const all = desk?.ledger?.fills_by_venue?.[v.id]; return `${v.fills_n ?? '—'}${finite(all) ? ` <small>of ${all}</small>` : ''}`; }},
    {h: 'Median price vs mid (bps)', p: 1, n: 1, title: 'Median fill price against the market mid over the latest recorded fills of the venue (n = fills with a fresh mid). Positive = cost to us; negative = filled better than mid.', cell: v => { const s = M.slipOf(v); return finite(s.med) ? `${M.sBp(s.med)} <small>${s.unit}${finite(v.quality?.n) ? `, n=${v.quality.n}` : ''}</small>` : '<span class="muted">—</span>'; }},
    {h: 'p90', p: 3, n: 1, cell: v => { const s = M.slipOf(v); return finite(s.p90) ? `${M.sBp(s.p90)} <small>${s.unit}</small>` : '<span class="muted">—</span>'; }},
    {h: 'Fees', p: 3, n: 1, title: 'Model / broker-reported fee; asset classes kept separate', cell: v => v.id === 'alpaca' ? `<span title="${esc(M.executionFeeText(v.quality))}">Crypto 25 / ? · ETF 0 / ?</span>` : `<span title="${finite(v.quality?.fee_actual_bps) ? 'Broker-reported fee' : 'Broker fee not reported'}">${M.bp(v.quality?.fee_model_bps)} / ${finite(v.quality?.fee_actual_bps) ? M.bp(v.quality.fee_actual_bps) : '?'} <small>bp</small></span>`},
  ];
  const served = M.venuesServed(desk);
  // Venues with the same gaps share one line ("Kalshi demo, OKX demo: account state unknown"), not one line each.
  const gaps = new Map();
  for (const v of venues) {
    const issues = [v.connected === false ? 'account disconnected' : v.connected !== true ? 'account state unknown' : '',
      v.keys === false ? 'keys not configured' : '',
      v.readiness?.error ? `readiness failed: ${v.readiness.error}` : !v.readiness?.stage ? 'readiness unknown' : ''].filter(Boolean).join(' · ');
    if (issues) gaps.set(issues, [...(gaps.get(issues) || []), `${v.name || v.id} ${v.env || 'environment unknown'}`]);
  }
  const coverage = [...gaps].map(([issues, names]) => `<p class="v-empty warn-line">${esc(names.join(', '))}: ${esc(issues)}</p>`).join('');
  const venueFailure = desk?.venues_error || (M.has(desk, 'venues') && desk.venues === null)
    ? failLine('venues[]', desk.venues_error) + (served ? muted('Previously loaded venue rows; current coverage is unknown.') : '') : '';
  const vt = venueFailure + (served ? coverage + table(vcols, venues, {id: 'venue-table', rowAttrs: v => `data-id="${esc(v.id)}"`, empty: 'No venues.',
    expand: {isOpen: v => ui.open === v.id, body: venueDetail}}) : venueFailure ? '' : nsLine(M.NS.venues));
  return panel('Venues', vt, {tag: served ? M.plural(venues.length, 'venue') : '', fixture: M.isFixture(venues), cls: 'wide', id: 'venues'});
}

// ---------------------------------------------------------------- Trades first screen (UI_SPEC "Trades")
// The answer: the last session's outcome and what is next (headline), the fill cost and any unfilled Kalshi bid as
// takeaways. Fill cost is price against the market mid; the plan carries no price, so "against plan" is not served.
export function tradesAnswer(desk, clauses = M.executionAnswer(desk), now = M.NOW()) {
  const at = desk?.plan?.value?.computed_at || desk?.at, ok = Number.isFinite(Date.parse(at)), stamp = ok ? `${M.hmIL(at)} IL` : '';
  return answer({headline: M.tradesSentence(clauses), asof: stamp ? `as of ${stamp}` : '',
    asofTitle: [ok ? `Plan computed ${M.dayIL(at)} ${stamp} · ${M.hmET(at)}` : '', ...clauses.filter(c => c.quiet).map(c => c.text)].filter(Boolean).join('\n'), stale: ok && now - Date.parse(at) > 6 * 3600e3,
    lens: tradesLens(desk, now),
    takeaways: clauses.filter(c => !c.quiet).slice(1, -1).slice(0, 3).map(c => ({text: c.text, tone: c.tone || '', href: c.href, title: c.title, cites: [/^(Fills|\d[\d,]* fills)/.test(c.text) ? 2 : 1]})),
    sources: [{label: 'Alpaca paper orders and plan', href: '#trades', asof: stamp}, {label: 'Fill quality against the market mid', href: '#trades/costs'}],
    follow: [{label: 'Costs', href: '#trades/costs'}, {label: 'Journal', href: '#trades/journal'}]});
}

// Five figures from fields the desk and the fills list already serve. A figure with no source shows a dash and why.
export function tradesFigures(desk, fills, now = M.NOW()) {
  const work = M.workingOrders(desk, now), planned = work.filter(o => o.planState).length, working = work.length - planned;
  const served = M.fillsServed(fills), orders = served ? M.fillOrders(fills) : [];
  const day = M.dayIL(new Date(now).toISOString()), today = orders.filter(f => M.dayIL(f.at) === day);
  // The rate is the latest session that sent orders: a session that placed none (the headline says so) has no rate.
  const sent = s => s.attempted ?? s.orders.length;
  const last = M.executionSessions(desk?.accounts, desk?.accounts?.alpaca_orders, now).find(s => s.kind === 'session' && sent(s) > 0);
  const denom = last ? sent(last) : 0, rate = denom > 0 ? last.filled / denom : null;
  // Slippage is the figure of record (terminal/figures.json `slippage_vs_mid`): the Alpaca venue's served median over its
  // latest recorded fills, with that window's start day and count, the same number the answer line quotes.
  const q = (desk?.venues || []).find(v => v.id === 'alpaca')?.quality, med = finite(q?.median_slip_bps) ? q.median_slip_bps : null;
  const qSince = Number.isFinite(Date.parse(q?.since)) ? M.dayIL(q.since) : '', slipAt = (q?.series || []).at(-1)?.[0];
  const readIL = Number.isFinite(Date.parse(desk?.at)) ? `${M.dayIL(desk.at)} ${M.hmIL(desk.at)} IL` : '';
  const feesKnown = today.every(f => finite(f.fee)), fees = today.reduce((n, f) => n + (finite(f.fee) ? f.fee : 0), 0);
  return [
    {key: 'working', label: 'Orders working', value: String(working), basis: planned ? `${planned} planned, not sent` : 'none planned', asof: readIL, src: 'orders'},
    {key: 'fills-today', label: 'Fills today', value: served ? String(today.length) : null, why: 'fills not served', basis: 'partials folded', asof: served ? `${day} IL` : '', src: 'fills'},
    {key: 'fill-rate', label: 'Fill rate', value: rate == null ? null : `${M.num(rate * 100, 0)}%`, why: 'no orders sent', showWhy: true, warn: rate != null && rate < 1,
      basis: last ? `${last.filled} of ${denom} orders, ${M.dayIL(last.at)} ${M.hmIL(last.at)} IL session` : '', asof: last ? `${M.dayIL(last.at)} ${M.hmIL(last.at)} IL` : '', src: 'orders'},
    {key: 'slippage', label: 'Slippage vs mid', value: med == null ? null : `${M.sBp(med)} <small>bp</small>`, why: q ? 'no Alpaca fill carries a market mid' : 'fill quality not served', tone: med > 0 ? 'down' : med < 0 ? 'up' : '',
      basis: med == null ? '' : `Alpaca median${qSince ? ` since ${qSince}` : ''}${finite(q.n) ? `, n=${q.n}` : ''}${finite(q.fills) ? ` of the latest ${M.plural(q.fills, 'fill')}` : ''}`, title: 'Positive is cost to us; negative is a fill better than the mid.', src: 'fills', asof: Number.isFinite(Date.parse(slipAt)) ? `${M.dayIL(slipAt)} ${M.hmIL(slipAt)} IL` : '', href: '#trades/costs'},
    {key: 'fees', label: 'Fees today', value: served && feesKnown ? M.usd(fees) : null, why: served ? 'a fill today has no fee recorded' : 'fills not served', basis: `${M.plural(today.length, 'order')} today`, asof: `${day} IL`, src: 'fills'},
  ];
}
const ilEt = at => Number.isFinite(Date.parse(at)) ? `${M.hmIL(at)} IL · ${M.hmET(at)}` : '';
const tradesStrip =(desk, fills) => `<section class="trd-stats" data-block="figures" aria-label="Execution figures">${statStrip(tradesFigures(desk, fills), {label: 'Execution figures'})}</section>`;
// Venues have one home, System (UI_SPEC "Trades"); Trades shows one line that links there.
export const venuesLink = () => `<p class="cap venues-link">Venue readiness, fill counts and fees: <a href="${esc(M.hashFor('system'))}">System, Venues</a>.</p>`;
// A fill names its sleeves in words; "strategy" is the account's tag on a fill no sleeve claimed.
const fillStrategy = alpha => String(alpha).split('+').map(a => a === 'strategy' ? 'Not tagged' : a === 'treasury' ? 'T-bill sweep' : M.shortName(a)).join(' + ');
// A filled order's strategy by the one rule the Journal and Research use (`sleeve`/`attribution`, ledger.fill_sleeve,
// #3007): its sleeve, linked, with its share when the order served several; else the labelled state. A row served
// without the rule (a saved fixture) keeps the fill record's alpha.
export function fillStrategyCell(r, desk) {
  if (!('attribution' in (r || {}))) return r?.alpha ? `<span title="${esc(r.alpha_basis || '')}">${esc(fillStrategy(r.alpha))}</span>` : '<span class="muted dash">—</span>';
  const share = finite(r.share) && r.share < 1 ? ` <small>${esc(M.pct(r.share, 0))} of the order</small>` : '';
  const title = [r.attribution, r.attribution_error].filter(Boolean).join(' · ');
  if (!r.sleeve) return `<span class="muted" title="${esc(title)}">${esc(M.sleeveText(r))}</span>`;
  return M.alphasServed(desk) ? `<a href="${esc(M.routeFor('alpha', r.sleeve))}" title="${esc(title)}">${esc(M.sleeveText(r))}</a>${share}`
    : `<span title="${esc(title)}">${esc(M.sleeveText(r))}</span>${share}`;
}
// ---------------------------------------------------------------- the blotter
// One table for everything the broker was asked to do: the plan and the orders still working, the orders that filled
// (partial fills folded) and the ones refused or cancelled, with one status filter. The bot-activity timeline that once
// sat beside it listed the same orders and fills again; errors live on System, closed trades on the Journal.
// Realized P&L as the ledger serves it (`/api/desk` ledger.realized_pnl, terminal/figures.json `realized_pnl`): every
// FIFO round trip on the Alpaca paper and Kalshi demo books since the ledger began, with its start day and count, never
// a sum of the rows this page happens to hold. A ledger that failed or never read shows nothing here; System says why.
export function realizedText(ledger) {
  if (!finite(ledger?.realized_pnl)) return '';
  const n = finite(ledger.closed_total) ? ledger.closed_total : null, since = Number.isFinite(Date.parse(ledger.since)) ? M.dayIL(ledger.since) : '';
  if (n === 0) return `<p class="cap trd-realized" title="Round trips matched first in, first out, after fees; the Journal shows each month's closed positions">Realized P&amp;L: <span class="muted">—</span> no round trip has closed${since ? ` since ${since}` : ''}.</p>`;
  return `<p class="cap trd-realized" title="Round trips matched first in, first out, after fees; the Journal shows each month's closed positions"><span class="${M.tone(ledger.realized_pnl)}">${M.sUsd(ledger.realized_pnl)}</span> realized${since ? ` since ${since}` : ''}${n == null ? '' : `, n=${M.plural(n, 'round trip')}`}, Alpaca paper and Kalshi demo.</p>`;
}
export const BLOTTER_SHOWN = 6, BLOTTER_FILLS = 25;
export const BLOTTER_FILTERS = [['all', 'All'], ['working', 'Pending'], ['filled', 'Filled'], ['rejected', 'Rejected']];
const REFUSED = /^(rejected|canceled|cancelled|expired)$/i;
export function blotterRows(desk, fills, now = M.NOW()) {
  const planned = M.workingOrders(desk, now).map(o => ({...o, state: o.rejected ? 'rejected' : 'working', at: o.when}));
  const refused = (desk?.accounts?.alpaca_orders || []).filter(o => REFUSED.test(String(o.status || ''))).map(o => ({state: 'rejected', venue: 'alpaca', symbol: o.symbol, side: o.side, size: o.qty ?? '—', status: String(o.status).toLowerCase(), at: o.submitted_at, broker: true}));
  const filled = M.fillOrders(fills).slice(0, BLOTTER_FILLS).map(f => ({...f, state: 'filled'}));
  // What is still to happen reads first, soonest at the top; what happened follows, newest first.
  return [...planned, ...[...refused, ...filled].sort((a, b) => Date.parse(b.at) - Date.parse(a.at))];
}
export const blotterFilter = (rows, filter) => filter === 'all' || !filter ? rows : rows.filter(r => r.state === filter);
// The 24/7 tokenized move of a planned stock or ETF order since the prior regular close (#2916, #3277): the served signed `bp`
// with its venue and time, muted and marked stale when `stale`; a null `bp` shows its reason, never 0. Display only.
export function overnightMove(o) {
  const n = o?.overnight;
  if (!n) return '';
  if (!finite(n.bp)) return `<small class="exec-why" data-overnight="none">24/7: ${esc(n.reason || 'no 24/7 move')}</small>`;
  const when = n.as_of ? `${M.hmIL(n.as_of)} IL` : 'time unknown', close = n.close_date ? ` vs the ${M.dayIL(n.close_date)} close` : '';
  const title = `Tokenized ${n.token || 'mark'} on ${n.venue || 'its venue'} against the prior regular close; positive is in the plan's favour. Not a trade signal.`;
  return `<small class="exec-why${n.stale ? ' warn' : ''}" data-overnight="${n.stale ? 'stale' : 'live'}" title="${esc(title)}">24/7 ${esc(M.sBp(n.bp, 0))} bp${esc(close)} (${esc(n.venue ? M.venueName(n.venue) : 'venue unknown')}, ${esc(when)}${n.stale ? ', stale' : ''})</small>`;
}
export function executionPage(desk, fills, ui, execData = null) {
  const costs = ui?.segment === 'costs' || ui?.open === 'probes';
  if (costs) return costsSegment(desk, execData);
  const venues = desk?.venues || [], fillsServed = M.fillsServed(fills), acctOrders = desk?.accounts?.alpaca_orders || [];
  const all = blotterRows(desk, fills), filter = BLOTTER_FILTERS.some(([k]) => k === ui?.filter) ? ui.filter : 'all';
  const rows = blotterFilter(all, filter), count = k => blotterFilter(all, k).length;
  const since = venues.map(v => v.quality?.since).filter(Boolean).sort()[0] || null;
  const noMid = f => `<span class="muted dash" title="${esc(f.mid_error || `No market mid recorded for this fill${since ? ` (recording began ${M.dayIL(since)} ${M.hmIL(since)} IL)` : ''}`)}">—</span>`;
  const dash = '<span class="muted dash">—</span>';
  const when = r => r.state === 'filled' || r.broker ? `<span title="${esc(M.dayIL(r.at))} · ${esc(M.hmET(r.at))}">${esc(M.whenIL(r.at))}</span><small class="trd-et">${esc(M.hmET(r.at))}</small>`
    : r.planState === 'unknown' ? '<span class="muted-2" title="Planned session time missing or invalid">Unknown</span>'
    : `<span title="${esc(M.displayTime(r.when, r.planChannel).title)}">${esc(M.displayTime(r.when, r.planChannel).text)}</span>${Number.isFinite(Date.parse(r.when)) && r.planChannel !== 'crypto' ? `<small class="trd-et">${esc(M.hmET(r.when))}</small>` : ''}`;
  // The side, and for a fill why the order went (stop, entry, exit) with a tap to the decision where the account serves its ref.
  const side = r => {
    if (r.state === 'filled') { const w = M.orderWhy(r, acctOrders), href = w?.ref && evidenceRoute('order', w.ref);
      const body = `<span class="side ${M.sideLong(r.side) ? 'long' : 'short'}" title="${esc(String(r.side ?? ''))}">${esc(M.sideLabel(r.side))}</span>${w?.kind ? `<small>${esc(w.label)}</small>` : ''}`;
      return href ? `<a class="why" href="${esc(href)}" data-evidence-kind="order" data-evidence-id="${esc(w.ref)}" title="Why: the decision behind this order">${body}</a>` : body; }
    if (r.broker) return `<span class="side ${M.sideLong(r.side) ? 'long' : 'short'}">${esc(M.sideLabel(r.side))}</span>`;
    const [lead, ...q] = String(r.action ?? '').split(' · '), [, act = lead, kind] = lead.match(/^(\S+) (limit|stop|market)$/) || [];
    if (kind) q.unshift(kind);
    return `<span class="act${r.side ? (M.sideLong(r.side) ? ' long' : ' short') : ''}" title="${esc([r.action, r.type].filter(Boolean).join(' · '))}">${esc(act)}${q.length ? `<small>${esc(q.join(' · '))}</small>` : ''}</span>${orderDepthLadderSvg(r)}`;
  };
  const symbol = r => r.state === 'filled'
    ? `<span class="nmb">${M.notEvidence(r) ? nevLead(r) : ''}<span class="nm" title="${esc(r.symbol)}${r.fills > 1 ? ` · ${r.fills} partial fills of one order` : ''}">${esc(r.venue === 'kalshi' ? M.kalshiLabel(r.symbol, r.name) : r.symbol)}</span>${r.fills > 1 ? `<small class="parts" title="${r.fills} partial fills of one order">${r.fills} fills</small>` : ''}${r.fixture ? FX : ''}</span>`
    : r.venue === 'kalshi' ? `<span title="${esc([r.symbol, r.name].filter(Boolean).join(' · '))}">${esc(M.kalshiLabel(r.symbol, r.name))}</span>`
    : `<span title="${esc(r.name || r.symbol)}">${esc(r.members ? r.symbol : r.name || r.symbol)}</span>${r.reason ? `<small class="exec-why${r.rejected ? ' warn' : ''}">${esc(r.reason)}</small>` : ''}${r.reasonDetail ? `<small class="exec-why">${esc(r.reasonDetail)}</small>` : ''}${overnightMove(r)}`;
  const status = r => r.state === 'filled' ? '<b class="st st-pass">filled</b>' : r.broker ? `<b class="st st-warn">${esc(r.status)}</b>` : executionStatus(r) + checksLine(r);
  const cols = [
    {h: 'When', p: 2, cls: 'c-when', title: 'Israel time; the New York time beneath', cell: when},
    {h: 'Venue', p: 2, cls: 'c-venue', cell: r => vcode(r.venue)},
    {h: 'Status', p: 1, cls: 'c-status', cell: status},
    {h: 'Side', p: 1, cls: 'c-side', cell: side},
    {h: 'Symbol', p: 1, cls: 'c-sym', cell: symbol},
    {h: 'Size', p: 2, n: 1, cls: 'c-size', title: 'Planned size (estimated) or filled quantity', cell: r => r.state === 'filled' ? `<span title="${esc(String(r.qty ?? ''))}">${M.qty(r.qty)}</span>` : `<span title="${esc(r.sizeTitle || r.size)}">${esc(r.size)}</span>`},
    {h: 'Price', p: 2, n: 1, cls: 'c-price', title: 'Fill price, volume-weighted over the order\'s fills', cell: r => r.state !== 'filled' ? dash : r.venue === 'kalshi' ? M.cents(r.price) : M.price(r.price)},
    ...(fillsServed ? [{h: 'Market mid', p: 2, n: 1, cls: 'c-mid', title: 'Market midpoint at the fill; — when none was recorded',
      cell: r => r.state !== 'filled' ? dash : r.mainnet_mid == null ? noMid(r) : r.venue === 'kalshi' ? M.cents(r.mainnet_mid, 1) : M.price(r.mainnet_mid)},
      {h: 'Vs mid, bp', p: 2, n: 1, cls: 'c-slip', title: 'Fill price against the market mid. Positive = cost to us; negative = filled better than mid.',
      cell: r => r.state !== 'filled' ? dash : finite(r.slip_bps) ? `${M.sBp(r.slip_bps)} <small>bp</small>` : finite(r.slip_c) ? `${M.sNum(r.slip_c, 1)} <small>¢</small>` : noMid(r)}] : []),
    {h: 'P&L', p: 2, n: 1, cls: 'c-pnl', title: 'What this order realized, after fees, on the positions it closed. An order that opened or added shows —. Every closed trade is on the Journal.', cell: r => {
      const pnl = r.state === 'filled' ? M.orderPnl(r, ui?.trades) : null; return pnl == null ? dash : `<span class="${M.tone(pnl)}">${M.sUsd(pnl)}</span>`; }},
    {h: 'Strategy', p: 3, cls: 'c-strategy', title: 'The strategy behind this order', cell: r => r.state === 'filled' ? fillStrategyCell(r, desk)
      : !r.alpha ? dash : M.alphasServed(desk) ? `<a href="${esc(M.routeFor('alpha', r.alpha))}">${esc(M.shortName(r.alpha))}${finite(r.driver?.delta) && !r.reasonDetail ? ` ${M.signedSize(r.driver.delta, r.driver.unit || M.orderQtyUnit(r), r.symbol, r.driver.unit === 'shares' ? 0 : 2)}` : ''}</a>` : `<span title="${esc(r.alpha)}">${esc(M.shortName(r.alpha))}</span>`},
    {h: 'Fee', p: 3, n: 1, cls: 'c-fee', cell: r => r.state === 'filled' ? M.usd(r.fee) : dash},
  ];
  // A fill row opens its asset's drawer (Enter on the keyboard row, a click); a Kalshi contract has no asset page.
  // Its id is the order's, so the keyboard cursor lights one row even when a symbol fills twice.
  const fillSubject = f => f.state === 'filled' && f.venue && f.venue !== 'kalshi' && f.symbol ? ` id="fill-${esc(f.order_id || f.id || `${f.symbol}-${f.at}`)}" data-row-subject="asset:${esc(f.venue)}|${esc(f.symbol)}"` : '';
  const tableOf = (xs, id) => table(cols, xs, {id, rowAttrs: r => `data-state="${esc(r.state)}"${fillSubject(r)}${r.planState ? ` data-plan-state="${esc(r.planState)}" data-plan-channel="${esc(r.planChannel)}"` : ''}`,
    empty: filter === 'all' ? 'No orders or fills yet.' : `No ${filter} orders.`});
  const rest = rows.slice(BLOTTER_SHOWN);
  const orders = all.filter(r => r.state === 'filled'), withMid = orders.filter(f => f.mainnet_mid != null).length;
  const midLine = fillsServed && orders.length ? `<p class="v-empty ns">${withMid} of ${M.plural(orders.length, 'filled order')} carry a market mid${since ? ` (recorded since ${esc(M.dayIL(since))} ${esc(M.hmIL(since))} IL)` : ''}; the others show —, never a guessed mid.</p>` : '';
  const planAt = desk?.plan?.value?.computed_at, latest = orders[0]?.at;
  // Counts: pending = planned previews plus orders still working at a venue; filled = the latest orders in the fills served
  // (of all the orders they hold). Realized is the ledger's figure of record (terminal/figures.json `realized_pnl`).
  const filledAll = M.fillOrders(fills).length;
  const tag = `${count('working')} pending · ${orders.length}${filledAll > orders.length ? ` latest of ${filledAll}` : ''} filled`;
  const realizedLine = realizedText(desk?.ledger);
  const body = (fills == null ? muted('Loading fills…') : (fills.length && !fillsServed ? nsLine(M.NS.fills) : ''))
    + realizedLine
    + segmented('tfilter', BLOTTER_FILTERS.map(([k, label]) => [k, k === 'all' ? label : `${label} ${count(k)}`]), filter, {size: 'sm', label: 'Order status', cls: 'trd-filter'})
    + tableOf(rows.slice(0, BLOTTER_SHOWN), 'orders-table')
    + '<div class="trd-folds">'
    + (rest.length ? `<details class="dk-more" data-execution-disclosure="orders-more"><summary>Show ${rest.length} more</summary>${tableOf(rest, 'orders-table-more')}</details>` : '')
    + `<details class="dk-more" data-execution-disclosure="plan-context"><summary>Plan context</summary>${executionPlanContext(desk)}</details>`
    + (orders.length ? `<details class="dk-more" data-execution-disclosure="fills-how"><summary>How fills are measured</summary>${midLine}${fillTimelineRibbon(orders)}</details>` : '')
    + '</div>';
  return tradesAnswer(desk)
    + tradesStrip(desk, fills)
    + panel('Orders and fills', body, {mn: 'TRD', asof: planAt ? `plan ${ilEt(planAt)}` : latest ? `latest fill ${ilEt(latest)}` : '', tag: `<span title="${esc(M.executionRowsBasis)}">${tag}</span>`,
      fixture: M.isFixture(fills), cls: 'wide', id: 'orders'}).replace('<section ', '<section data-block="orders" ')
    + decisionEntryPanel(desk)
    + venuesLink();
}

function costsSegment(desk, execData) {
  return costsAnswer(desk, execData)
    + executionCockpitPanel(desk, execData)
    + probesPanel(desk?.probes)
    + venuesLink();
}

export const renderExecution = executionPage;

// The execution probes (audit #2, `probes.value`): actual round-trip cost against the cost model, slippage against the
// mid, latency, and Kalshi's fee formula and cash reconciliation. It replaces lab-view.js's unused probesMarkup.
export function probesPanel(probes, now = M.NOW()) {
  if (!probes) return '';
  const rows = M.probeRows(probes);
  const bpc = v => finite(v) ? `${M.num(v, 1)} <small>bp</small>` : '<span class="muted">—</span>';
  const usd4 = v => { const r = M.roundHalfAwayUnit(v, 4); return r === null ? '—' : `${r < 0 ? '−' : ''}$${Math.abs(r).toFixed(4)}`; };
  const ok = (v, yes, no) => v === true ? `<span title="${esc(yes)}">✓ ${esc(yes)}</span>` : v === false ? `<span class="warn">✗ ${esc(no)}</span>` : '<span class="muted">—</span>';
  const cols = [
    {h: 'Test order', p: 1, cls: 'c-probe', cell: r => `<span class="nmb">${vcode(r.venue)}<span class="nm" title="${esc([r.label, r.symbol].filter(Boolean).join(' · '))}">${esc(r.label)}</span>${r.symbol ? `<small class="parts">${esc(r.venue === 'kalshi' ? 'demo' : r.symbol)}</small>` : ''}</span>`},
    {h: 'Runs', p: 3, n: 1, cls: 'c-runs', cell: r => r.runs ?? '—'},
    // Kalshi's cost is the cash change over the round trip; when the cash does not reconcile with the fills (a stale
    // balance read), that change is not a cost, so it is not shown as one.
    {h: 'Actual', p: 1, n: 1, cls: 'c-actual', title: 'Average actual round-trip cost (Kalshi: dollars per round trip)', cell: r => r.venue === 'kalshi' && r.cash_reconciles === false
      ? `<span class="warn" tabindex="0" data-tip="${esc(`Unreconciled\nThe cash change (${finite(r.avg_round_trip_cost_usd) ? usd4(-r.avg_round_trip_cost_usd) : '—'} a round trip) does not reconcile with the fills, so it is not a cost`)}">unreconciled</span>`
      : finite(r.avg_round_trip_cost_usd) ? usd4(r.avg_round_trip_cost_usd) : bpc(r.avg_actual_cost_bps)},
    {h: 'Assumed', p: 1, n: 1, cls: 'c-assumed', title: 'Assumed cost: the stressed cost the research gate assumes', cell: r => r.venue === 'kalshi' ? '<span class="muted" title="Kalshi fees are checked against the formula instead">formula</span>' : bpc(r.model_cost_bps)},
    {h: 'Headroom', p: 2, n: 1, cls: 'c-headroom', title: 'Model minus actual: positive means the model is stressed above what trading cost', cell: r => finite(r.gap_bps) ? `<span class="${r.gap_bps < 0 ? 'warn' : ''}">${M.sBp(r.gap_bps)} <small>bp</small></span>` : '<span class="muted">—</span>'},
    {h: 'Price vs mid', p: 2, n: 1, cls: 'c-vsmid', title: 'Average price vs mid at the order; positive = cost to us', cell: r => bpc(r.avg_slippage_vs_mid_bps)},
    {h: 'Latency', p: 3, n: 1, cls: 'c-latency', title: 'Average order latency', cell: r => finite(r.latency_ms) ? `${Math.round(r.latency_ms)} <small>ms</small>` : '<span class="muted">—</span>'},
    {h: 'Checks', p: 2, cls: 'c-checks', cell: r => r.venue === 'kalshi' ? `<span class="nmb sw">${ok(r.fee_model_matches, 'fee formula exact', 'fee mismatch')}<span class="muted">&nbsp;·&nbsp;</span>${ok(r.cash_reconciles, 'cash reconciles', 'cash mismatch')}</span>` : '<span class="muted">—</span>'},
    {h: 'Last', p: 3, n: 1, cls: 'c-last', cell: r => r.last_at ? `<span title="${esc(M.dayIL(r.last_at))} ${esc(M.hmIL(r.last_at))} IL">${esc(M.ago(r.last_at, now))}</span>` : '—'},
  ];
  const v = probes.value || {}, errs = [probes.error && failLine('test orders', probes.error), v.last_error && failLine(`last test order (${v.last_error.kind || 'failed'})`, v.last_error.error)].filter(Boolean).join('');
  const sched = v.schedule_ny ? Object.entries(v.schedule_ny).map(([k, t]) => `${k} ${t} ET`).join(', ') : '';
  const body = errs + (rows.length ? table(cols, rows, {id: 'probe-table'}) : muted('No test orders yet.'));
  return panel('Measured costs vs model', body, {mn: 'COST', tag: `<span title="Small real round trips (buy then sell), compared with the cost the research gate assumes${sched ? `; daily at ${esc(sched)}` : ''}">real round trips vs assumed cost${sched ? ' · daily' : ''}</span>`, cls: 'wide', id: 'probes'});
}

