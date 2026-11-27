// The AI paper sleeves' own trades, under the strategy (#3008). The strategy detail of `ai-ideas` lists its open, waiting and
// closed ideas with one total, and the detail of `ai-ratings` its holdings and fill NAV. The analyst's work (what it said, ran
// and scored) stays in the AI analyst fold (`analyst-view.js`), which links here for trades and P&L. Pure functions over served
// fields: `ai_ideas` (`slim_ai_ideas`) and `alphas[].ai` (`lab.desk.alphas.ratings_alpha`).
import * as M from './v2-model.js';
import {aiBook} from './desk-model.js';
import {finite} from './units.js';

const {esc} = M;
const when = iso => Number.isFinite(Date.parse(iso)) ? `${M.dayIL(iso)} ${M.hmIL(iso)} IL` : 'time unknown';
// Why an idea ended, in the words the reader would use. The trader's own words for anything else.
const END_WORDS = {horizon: 'held to its horizon', stop: 'stop hit', target: 'target hit', 'analyst exit': 'analyst exit call'};
// A vetoed idea is traded at a quarter of its normal size (`AI_VETO_SIZE`, lab/trading/live.py), never skipped.
export const VETO_SIZE_TEXT = 'reduced to 25% size after the risk check vetoed it';
const price = v => finite(v) ? M.usd(v) : '—';
const sidePill = side => side ? `<b class="st st-ai">${esc(String(side).toUpperCase())}</b>` : '';
const sizeNote = idea => [finite(idea.shares) ? `${idea.shares} sh` : null, idea.vetoed ? VETO_SIZE_TEXT : null].filter(Boolean).join(' · ');

// The ideas under the strategy: the closed ones newest first, the open and waiting ones, and the total the closed ones make.
// `total` is `realized_before` plus every closed idea's P&L after costs, the figure `forward.usd.realized` carries; `complete`
// says the list holds every closed idea (`closed_total`), so the total is the whole record and not the newest part of it.
export function aiIdeaRows(desk) {
  const ai = aiBook(desk);
  if (!ai) return null;
  const closed = Array.isArray(ai.closed) ? ai.closed : [], rows = (xs, status) => (Array.isArray(xs) ? xs : []).map(i => ({...i, status: status || i.status}));
  const before = finite(ai.realized_before) ? ai.realized_before : 0;
  const total = Math.round((before + closed.reduce((s, c) => s + (finite(c.pnl) ? c.pnl : 0), 0)) * 100) / 100;
  const costs = Math.round(closed.reduce((s, c) => s + (finite(c.costs) ? c.costs : 0), 0) * 100) / 100;
  return {open: rows(ai.open), pending: rows(ai.pending, 'pending'), closed, before, total, costs,
    complete: !finite(ai.closed_total) || ai.closed_total <= closed.length, closedTotal: finite(ai.closed_total) ? ai.closed_total : closed.length,
    killed: ai.killed || null};
}

const closedRow = c => `<tr data-idea="${esc(c.id || c.symbol)}"><td><b class="sym">${esc(c.symbol)}</b> ${sidePill(c.side)}`
  + `<small class="av-thesis">${esc([END_WORDS[c.exit_reason] || c.exit_reason, sizeNote(c)].filter(Boolean).join(' · '))}</small></td>`
  + `<td class="num">${price(c.entry_price)} → ${price(c.exit_price)}<small class="av-thesis">${esc(M.dayIL(c.entered_at))} → ${esc(M.dayIL(c.exited_at))}</small></td>`
  + `<td class="num"><span class="${M.tone(c.pnl)}">${esc(M.sUsd(c.pnl))}</span><small class="av-thesis">${finite(c.return_pct) ? `${esc(M.sPctFromPercent(c.return_pct, 2))} · ` : ''}`
  + `${finite(c.gross_pnl) ? `before costs ${esc(M.sUsd(c.gross_pnl))}, costs ${esc(M.usd(c.costs))}` : ''}</small></td></tr>`;
const openRow = i => `<tr data-idea="${esc(i.id || i.symbol)}"><td><b class="sym">${esc(i.symbol)}</b> ${sidePill(i.side)}`
  + `<small class="av-thesis">${esc([i.status === 'exiting' ? `exiting: ${END_WORDS[i.exit_reason] || i.exit_reason || 'exit sent'}` : i.status === 'pending' ? 'waiting for a fill' : 'open', sizeNote(i)].filter(Boolean).join(' · '))}</small></td>`
  + `<td class="num">${finite(i.entry_price) ? `${price(i.entry_price)} →<small class="av-thesis">${i.entered_at ? esc(M.dayIL(i.entered_at)) : ''}</small>` : '<small class="av-thesis">not filled yet</small>'}</td>`
  + `<td class="num"><small class="av-thesis">${[finite(i.stop_pct) ? `stop ${i.stop_pct}%` : null, finite(i.target_pct) ? `target ${i.target_pct}%` : null, finite(i.horizon_days) ? `${i.horizon_days} days` : null].filter(Boolean).map(esc).join(' · ') || '—'}</small></td></tr>`;

export function aiIdeasHtml(a, desk) {
  const v = aiIdeaRows(desk), u = a.forward?.usd;
  if (!v) return '<section class="ai-trades" data-ai-trades="ai-ideas"><h3>Ideas and trades</h3><p class="v-empty">The ideas record is not served.</p></section>';
  const live = [...v.open, ...v.pending], none = !live.length && !v.closed.length;
  const sum = v.complete ? '' : ` Newest ${v.closed.length} of ${v.closedTotal} closed ideas; the total is of those.`;
  const foot = v.closed.length ? `<tfoot><tr data-ai-total="${esc(String(v.total))}"><td>Closed ideas, after costs</td><td class="num">${esc(M.plural(v.closedTotal, 'idea'))}</td>`
    + `<td class="num"><b class="${M.tone(v.total)}">${esc(M.sUsd(v.total))}</b><small class="av-thesis">costs ${esc(M.usd(v.costs))}${v.before ? ` · ${esc(M.sUsd(v.before))} booked before the record` : ''}</small></td></tr></tfoot>` : '';
  const table = none ? '<p class="v-empty">No idea has been booked yet. The analyst posts ideas on weekdays; the bot books the approved ones at the next session.</p>'
    : `<div class="tbl-wrap"><table class="tbl av-table ai-ideas-table"><thead><tr><th scope="col">Idea</th><th scope="col" class="num">Entry → exit</th><th scope="col" class="num">After costs</th></tr></thead>`
      + `<tbody>${live.map(openRow).join('')}${v.closed.map(closedRow).join('')}</tbody>${foot}</table></div>`;
  const identity = u ? `<p class="av-meta" data-ai-identity>${esc(M.aiIdentity(u))}.${finite(a.forward?.pnl) ? ` Return ${esc(M.sPct(a.forward.pnl, 2))}: ${esc(a.forward.return_basis || '')}.` : ''}</p>` : '';
  return `<section class="ai-trades" data-ai-trades="ai-ideas"><h3>Ideas and trades</h3>${identity}${table}`
    + `<p class="cap">Paper, unproven. Priced from the bot’s own fills (volume-weighted), net of stressed costs. An idea the risk check vetoed trades ${esc(VETO_SIZE_TEXT.replace(/^reduced to/, 'at'))}.${esc(sum)} `
    + `What the analyst said and how it scored is in <a href="#research/ai-analyst">AI analyst</a>.</p></section>`;
}

const holdingRow = h => `<tr data-holding="${esc(h.symbol)}"><td><b class="sym">${esc(h.symbol)}</b>`
  + `<small class="av-thesis">${h.rating ? `${esc(h.rating)}${finite(h.conviction) ? `, conviction ${esc(M.pct(h.conviction, 0))}` : ''}${h.rated_at ? ` · rated ${esc(M.dayIL(h.rated_at))}` : ''}` : 'rating not recorded'}</small></td>`
  + `<td class="num">${esc(String(h.qty))} sh<small class="av-thesis">${price(h.entry_price)} → ${price(h.mark)}</small></td>`
  + `<td class="num">${finite(h.unrealized_usd) ? `<span class="${M.tone(h.unrealized_usd)}">${esc(M.sUsd(h.unrealized_usd))}</span>` : '<span class="muted">entry fill not booked</span>'}</td></tr>`;

// /api/ratings served and empty (count 0): the sleeve has nothing to buy because no rating arrived, not because it is broken (#3063).
export const ratingsNone = (alphaId, ratings) => alphaId === 'ai-ratings' && ratings && !ratings.error && ratings.count === 0;
export const NO_RATINGS = 'no ratings received';
export const NO_RATINGS_WHY = 'No ratings received yet, so the sleeve holds nothing. It buys the top Overweight ratings at the weekly rebalance once they arrive.';
// The sleeve's per-name stops and its newest weekly rebalance (#2766), as served; each says when it was read.
const stopRow = ([sym, st]) => `<li data-stop="${esc(sym)}"><b class="sym">${esc(sym)}</b> ${finite(st.stop) ? `stop ${price(st.stop)}` : 'no stop level'}${st.status ? `, ${esc(String(st.status).replace(/_/g, ' '))}` : ''}${st.as_of ? ` <small class="muted">as of ${esc(when(st.as_of))}</small>` : ''}</li>`;
const names = o => Object.entries(o || {}).map(([s, why]) => `${esc(s)} (${esc(String(why))})`).join('; ');
export function ratingsRebalanceHtml(ai) {
  const stops = Object.entries(ai?.stops || {}), r = ai?.rebalance;
  if (!stops.length && !r) return '';
  const rb = r ? `<p class="av-meta" data-ratings-rebalance>Weekly rebalance ${esc(r.week || '')}${r.as_of ? `, run ${esc(when(r.as_of))}` : ''}: ${(r.chosen || []).length ? `holds ${esc(r.chosen.join(', '))}` : 'holds no new name'}`
    + `${Object.keys(r.exits || {}).length ? `; exits ${names(r.exits)}` : ''}${Object.keys(r.held_back || {}).length ? `; held back ${names(r.held_back)}` : ''}`
    + `${r.beyond_top ? `; ${esc(String(r.beyond_top))} more Overweights beyond the top names` : ''}.</p>` : '';
  return `<h3>Stops and weekly rebalance</h3>${stops.length ? `<ul class="ai-stops" data-ratings-stops>${stops.map(stopRow).join('')}</ul>` : ''}${rb}`
    + `<p class="cap">${esc(r?.label || 'model view, not advice; paper only')}.</p>`;
}
export function aiRatingsHtml(a) {
  const ai = a.ai || {}, bk = ai.book || {}, hs = Array.isArray(ai.holdings) ? ai.holdings : [];
  const nav = finite(bk.nav) ? `Fill NAV ${M.num(bk.nav, 3)} (peak ${finite(bk.peak) ? M.num(bk.peak, 3) : '—'}), realized ${finite(bk.realized_usd) ? M.sUsd(bk.realized_usd) : '—'}, unrealized ${finite(bk.unrealized_usd) ? M.sUsd(bk.unrealized_usd) : '—'}`
    : `Fill NAV unavailable${bk.reason ? `: ${bk.reason}` : bk.status ? ` (${bk.status})` : ''}`;
  const meta = `<p class="av-meta" data-ai-book>${esc(nav)}${bk.as_of ? ` · as of ${esc(when(bk.as_of))}` : ''}${finite(ai.budget) ? ` · budget ${esc(M.usd(ai.budget))}` : ''}.</p>`;
  const table = hs.length ? `<div class="tbl-wrap"><table class="tbl av-table ai-ratings-table"><thead><tr><th scope="col">Holding</th><th scope="col" class="num">Shares, entry → mark</th><th scope="col" class="num">Open P&amp;L</th></tr></thead><tbody>${hs.map(holdingRow).join('')}</tbody></table></div>`
    : '<p class="v-empty">Holds nothing yet. It buys the desk’s top Overweight ratings at the weekly rebalance.</p>';
  return `<section class="ai-trades" data-ai-trades="ai-ratings"><h3>Holdings and fill NAV</h3>${meta}${table}${ratingsRebalanceHtml(ai)}`
    + `<p class="cap">Paper, unproven; a model view, not advice. Its orders are in Execution. The ratings themselves are in the <a href="#research/section%3Aratings">ratings</a> fold.</p></section>`;
}

// The one call `alphaDetail` makes: the AI sleeves' trades under the strategy, nothing for any other row.
export const aiStrategyTrades = (a, desk) => a?.id === 'ai-ideas' ? aiIdeasHtml(a, desk) : a?.id === 'ai-ratings' ? aiRatingsHtml(a) : '';
