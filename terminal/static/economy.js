// The economy half of Markets (docs/product/ui-spec.md "Markets"): only the economy data a decision uses. The series a live
// sleeve trades on (/api/macro drivers), the release calendar the analyst's veto rule and the held-exposure tags read,
// and the macro odds the forecaster trades (/api/fed, /api/nowcasts, desk.forecasts). Every figure carries its source
// and observation date; a field the backend does not serve yet is left out or named, never invented.
import * as M from './v2-model.js';
import {panel, muted, treasuryPanel, button} from './v2-views.js';
import {olderThanWindow, sessionsBehind} from './v2-ui.js';

const {esc, finite} = M;
// The economy reads: key -> endpoint. v2.js loads them while Markets is open and keeps them in data.econ.
export const ECON_SOURCES = {macro: '/api/macro', nowcasts: '/api/nowcasts', fed: '/api/fed'};
// A failed read (`econ[key] === null`, its reason in `econ.errors[key]`) says what failed and why, and offers the one retry.
const FAILED = {macro: 'Economic signals', nowcasts: 'Inflation nowcast', fed: 'Fed odds'};
export function econFailure(econ = {}, keys = Object.keys(FAILED)) {
  const failed = keys.filter(k => econ[k] === null);
  return failed.length ? `Unavailable: ${failed.map(k => `${FAILED[k]} (${esc(econ.errors?.[k] || 'no response')})`).join(', ')}. ${button('Retry now', {size: 'sm', attrs: 'data-retry="econ"'})}` : '';
}
export const ECON_REFRESH_MS = 10 * 60e3;  // the reads are cached for 3 hours server side; ten minutes is plenty

const records = v => Array.isArray(v) ? v.filter(x => x && typeof x === 'object' && !Array.isArray(x)) : [];
const text = v => typeof v === 'string' ? v : '';
const ok = r => r && typeof r === 'object' && !r.error;
const minus = s => s.replace('-', '−');
const fixed = (v, dp) => minus(Number(v).toFixed(dp));
const pctText = (v, dp = 2) => finite(v) ? `${fixed(v, dp)}%` : '—';
// "2026-10-21" -> "21 Oct"; a week or month keeps its own words ("Sep 2026").
const dayText = d => /^\d{4}-\d{2}-\d{2}/.test(text(d)) ? new Date(`${d.slice(0, 10)}T12:00:00Z`).toLocaleDateString('en-GB', {day: 'numeric', month: 'short', timeZone: 'UTC'}) : text(d) || 'date unavailable';
const httpsLink = (url, label) => {
  try { const u = new URL(url); if (u.protocol === 'https:' && !u.username && !u.password) return `<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`; } catch {}
  return esc(label);
};
const monthText = m => /^\d{4}-\d{2}$/.test(text(m)) ? new Date(`${m}-15T12:00:00Z`).toLocaleDateString('en-GB', {month: 'short', year: 'numeric', timeZone: 'UTC'}) : text(m);
const nyDate = at => new Date(at).toLocaleDateString('en-CA', {timeZone: 'America/New_York'});
const ilDate = at => new Date(at).toLocaleDateString('en-CA', {timeZone: 'Asia/Jerusalem'});
const method = (key, body) => `<details class="market-method" data-market-disclosure="econ-method:${esc(key)}"><summary>Method</summary>${body}</details>`;

// ---------------------------------------------------------------- the release calendar
// Two feeds name one release with different seconds, case or punctuation ("CPI m/m" and "CPI M/M."): the join key is the
// minute and the label's letters and digits. Rows that share it are one release, the first row's fields winning.
const releaseKey = (at, label) => `${Number.isFinite(Date.parse(at)) ? Math.round(Date.parse(at) / 60e3) : text(at)}|${text(label).toLowerCase().replace(/[^a-z0-9]+/g, '')}`;
const uniqueReleases = (rows, keyOf) => { const seen = new Map(); for (const r of rows) { const k = keyOf(r); seen.set(k, seen.has(k) ? {...r, ...seen.get(k)} : r); } return [...seen.values()]; };
// The next seven New York days of releases: the market read's catalysts (with our held exposure, ``hits``, and sessions
// near them) joined to the desk's calendar (official reference, Kalshi's central estimate) by time and label, plus
// calendar rows the catalysts left out. Today's remaining releases always show; at most 10 rows otherwise.
export function calendarRows(read, desk, now = M.NOW()) {
  const end = new Date(`${nyDate(now)}T12:00:00Z`); end.setUTCDate(end.getUTCDate() + 7);
  const soon = at => { const t = Date.parse(at); return !Number.isFinite(t) || (t >= now - 3600e3 && nyDate(t) <= end.toISOString().slice(0, 10)); };
  const calendar = records(desk?.intel?.calendar);
  const same = (c, x) => releaseKey(c.time, c.event) === releaseKey(x.at, x.label);
  const fromRead = uniqueReleases(records(read?.today?.catalysts).map(c => ({...calendar.find(x => same(c, x)), ...c})), c => releaseKey(c.time, c.event));
  const extra = uniqueReleases(calendar.filter(x => !fromRead.some(c => same(c, x))).map(x => ({...x, time: x.at, event: x.label})), c => releaseKey(c.time, c.event));
  const all = [...fromRead, ...extra].filter(c => soon(c.time)).sort((a, b) => (Date.parse(a.time) || Infinity) - (Date.parse(b.time) || Infinity));
  const today = all.filter(c => Date.parse(c.time) >= now && nyDate(c.time) === nyDate(now));
  return {rows: all.slice(0, Math.max(10, today.length)), today: today.length, total: all.length};
}
const pips = n => { const k = Math.max(1, Math.min(3, Number.isInteger(n) ? n : 1)); return `<span class="econ-imp" role="img" aria-label="importance ${k} of 3" title="Importance ${k} of 3: a classification, not predicted impact">${'●'.repeat(k)}${'○'.repeat(3 - k)}</span>`; };
const consensusOf = c => {
  if (text(c.consensus_text) || finite(c.consensus)) return {value: text(c.consensus_text) || String(c.consensus), source: text(c.consensus_source) || 'consensus'};
  const e = records(c.estimates)[0] || c;
  // A cumulative "Above X" ladder's likeliest rung is always its lowest strike; the served central is the market's estimate (#3063).
  const central = text(e.central) || text(c.central), centralP = finite(e.central_p) ? e.central_p : c.central_p;
  if (central && finite(centralP)) return {value: `${central}: ${fixed(centralP * 100, 0)}% chance`, source: 'Kalshi market'};
  const odds = records(e.odds).filter(o => finite(o.p)).sort((a, b) => b.p - a.p)[0];
  if (odds) return {value: `${text(odds.outcome)}: ${fixed(odds.p * 100, 0)}% chance`, source: 'Kalshi market'};
  return text(c.central) ? {value: text(c.central), source: 'Kalshi central strike'} : null;
};
// Kalshi and Polymarket price the same release (lab/predmarkets/polymacro.py). Their central estimates share Kalshi's units; the
// venues disagree when they sit at least one bucket apart (``VENUE_STEP``, the series' usual strike spacing), and agree
// otherwise. A gap is a disagreement between two markets, not an edge.
export const VENUE_STEP = {KXCPI: 0.1, KXU3: 0.1, KXGDP: 0.5, KXPAYROLLS: 50000};
const trim = v => minus(Number(v).toFixed(2).replace(/\.?0+$/, ''));
const centralText = (series, v) => !finite(v) ? '' : series === 'KXPAYROLLS' ? `${v > 0 ? '+' : ''}${minus(fixed(v / 1000, 0))}k` : `${trim(v)}%`;
export function venueCompare(c) {
  const e = records(c?.estimates)[0] || c || {}, pm = e.polymarket && typeof e.polymarket === 'object' ? e.polymarket : c?.polymarket;
  if (!pm || typeof pm !== 'object') return null;
  const series = text(e.series) || text(c?.series), step = VENUE_STEP[series];
  const k = finite(e.central_value) ? e.central_value : null, p = finite(pm.central) ? pm.central : null;
  const value = p !== null ? centralText(series, p) : text(pm.outcome) && finite(pm.p) ? `${text(pm.outcome)} ${fixed(pm.p * 100, 0)}%` : '—';
  const disagree = k !== null && p !== null && step ? Math.abs(k - p) >= step - 1e-9 : null;
  return {value, kalshi: centralText(series, k), disagree, url: pm.url, asOf: pm.as_of};
}
const venueMark = (disagree, short = false) => disagree === null ? '' : `<small class="econ-venues${disagree ? ' econ-venues-split' : ''}" data-venues="${disagree ? 'disagree' : 'agree'}">${short ? '' : 'venues '}${disagree ? 'disagree' : 'agree'}</small>`;
// A catalyst's hits are per sleeve, so a symbol two sleeves hold comes twice ("SPY $9,131, SPY $9,131"): one line per
// symbol, its sleeves' amounts summed, the sleeves in its title, largest first.
export function bookHits(c) {
  const by = new Map();
  for (const h of records(c?.hits)) {
    if (!h.symbol) continue;
    const row = by.get(h.symbol) || {symbol: h.symbol, usd: 0, priced: true, sleeves: []};
    if (Number.isFinite(h.usd)) row.usd += h.usd; else row.priced = false;
    row.sleeves.push(h.sleeve || 'strategy unavailable'); by.set(h.symbol, row);
  }
  return [...by.values()].map(r => ({...r, usd: r.priced ? r.usd : null})).sort((a, b) => Math.abs(b.usd ?? 0) - Math.abs(a.usd ?? 0));
}
const hitsHtml = c => bookHits(c).map(h => `<a class="catalyst-hit" href="#desk/${encodeURIComponent(h.symbol)}" title="${esc(h.sleeves.join(' · '))}">${esc(h.symbol)} ${M.kUsd(h.usd)}</a>`).join(' ');
const nearHtml = c => records(c.near_sessions).map(n => `<small class="catalyst-session" title="${esc(n.text || M.displayTime(n.at).title)}">${esc(n.sleeve || n.session || 'Session')} ${esc(M.displayTime(n.at).text)} · ${esc(n.what || '')} ${n.basis === 'estimated' ? '≈' : ''}${M.kUsd(n.usd)}${n.basis === 'planned' ? ' planned' : ''}</small>`).join('');
function calendarItem(c) {
  const cons = consensusOf(c), when = M.displayTime(c.time), pm = venueCompare(c);
  const basis = c.time_basis === 'official schedule' ? `${text(c.source) || 'Schedule'} · official` : c.time_basis === 'market close' ? `${text(c.source) || 'Kalshi'} · market close, release time unverified` : c.time_basis === 'expected listing day' ? `${text(c.source) || 'IPO calendar'} · listing day, time not published` : 'source unavailable';
  const book = hitsHtml(c) || (Array.isArray(c.symbols) && c.symbols.length ? `<small>${esc(c.symbols.join(' · '))}</small>` : '');
  return `<li class="econ-cal-row${(c.importance || 1) >= 3 ? ' econ-major' : ''}"><time datetime="${esc(text(c.time))}" title="${esc(c.when || when.title)}">${esc(Number.isFinite(Date.parse(c.time)) ? M.hmIL(c.time) : 'time unknown')}<small>${esc(Number.isFinite(Date.parse(c.time)) ? M.hmET(c.time) : '')}</small></time><div class="econ-cal-what"><b title="${esc(c.detail || c.reference || c.event)}">${esc(c.event)}</b>${pips(c.importance)}<small>${esc(text(c.reference) || basis)}</small>${text(c.reference) ? `<small>${c.source_url ? httpsLink(c.source_url, basis) : esc(basis)}</small>` : ''}</div><div class="econ-cal-cons">${cons ? `<span>Consensus</span><b>${esc(cons.value)}</b><small>${esc(cons.source)}${pm?.kalshi ? ` · median ${esc(pm.kalshi)}` : ''}</small>` : (pm ? '' : '<b class="muted" title="Consensus: no market prices it">—</b>')}${pm ? `<span>Polymarket</span><b>${esc(pm.value)}</b><small>${pm.url ? httpsLink(pm.url, 'Polymarket') : 'Polymarket'}</small>${venueMark(pm.disagree)}` : ''}</div><div class="econ-cal-book">${book}${nearHtml(c)}</div></li>`;
}
const CALENDAR_SHOWN = 3;
export function econCalendar(read, desk, now = M.NOW()) {
  const {rows, today} = calendarRows(read, desk, now);
  const unavailable = desk?.intel?.release_table?.status && desk.intel.release_table.status !== 'ok' ? '<p class="warn-line">Official release times unavailable: Kalshi market closes stand in.</p>' : '';
  const dayLabel = d => d === 'unknown' ? 'Time unknown' : d === ilDate(now) ? 'Today' : new Date(`${d}T12:00:00Z`).toLocaleDateString('en-GB', {weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC'});
  // The next three releases are the answer to "what is coming"; the rest of the week is one tap away.
  const dayOf = c => Number.isFinite(Date.parse(c.time)) ? ilDate(c.time) : 'unknown';
  const daysHtml = list => [...new Set(list.map(dayOf))].map(d => `<h3 class="econ-day">${esc(dayLabel(d))}</h3><ol class="econ-cal">${list.filter(c => dayOf(c) === d).map(calendarItem).join('')}</ol>`).join('');
  const rest = rows.slice(CALENDAR_SHOWN);
  const body = rows.length ? `<p class="cap">${today ? `${today} remaining today` : 'No remaining releases today in the served schedule'} · times Israel, ET below</p>${daysHtml(rows.slice(0, CALENDAR_SHOWN))}${rest.length ? `<details class="dk-more" data-market-disclosure="calendar-more"><summary>${rest.length} more this week</summary>${daysHtml(rest)}</details>` : ''}` : muted('No scheduled releases supplied for the next 7 days.');
  return panel('Release calendar', unavailable + body + method('calendar', '<p>Official schedules (BLS, BEA, Census, the Fed) when the release table is current; otherwise Kalshi market closes, marked unverified. Consensus is a paid-feed consensus when served, else Kalshi\'s odds, else the strike Kalshi prices nearest a coin flip: a market estimate, not a survey. The window runs to the end of the seventh New York day. Importance is a classification, not predicted impact. Our book shows the held exposure the market read tags to each release, and sessions planned near it.</p>'), {mn: 'CAL', tag: 'next 7 days', id: 'catalysts', fixture: M.isFixture(read)});
}

// ---------------------------------------------------------------- market-implied odds beside the forecaster
const MACRO_MARKETS = /^(KXFED|KXCPI|KXPCE|KXPAYROLLS|KXU3|KXJOBLESS|KXGDP|KXRECSS|KXAAAGAS)/;
// When a question ends, from its own words: a full date in the question ("on December 9, 2026") else the date in the
// Kalshi ticker ("KXGDP-26OCT30-T3.0"); a month-only ticker or no date is unknown, never a guess. End of that day, UTC.
const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
export function questionEnds(f) {
  const named = /\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2}), (\d{4})\b/i.exec(text(f.question));
  const ticker = /-(\d{2})([A-Z]{3})(\d{2})(?:-|$)/.exec(text(f.market));
  const [y, m, d] = named ? [+named[3], MONTHS.indexOf(named[1].toLowerCase()), +named[2]] : ticker ? [2000 + +ticker[1], MONTHS.indexOf(ticker[2].toLowerCase()), +ticker[3]] : [];
  return Number.isFinite(y) && m >= 0 ? Date.UTC(y, m, d + 1) : null;
}
const isOpen = (ends, now) => ends === null || ends > now;
const activeForecasts = desk => records(desk?.forecasts).filter(f => MACRO_MARKETS.test(text(f.market)) && (f.status || 'active') === 'active' && !f.outcome);
// Questions whose day has passed: not shown as live odds, only counted (a settled one leaves the list on its own).
export const oddsExpired = (desk, now = M.NOW()) => activeForecasts(desk).filter(f => !isOpen(questionEnds(f), now)).length;
export function oddsRows(desk, now = M.NOW()) {
  return activeForecasts(desk).filter(f => isOpen(questionEnds(f), now)).map(f => {
    const m = records(f.marks).at(-1) || {};
    const mid = finite(m.bid) && finite(m.ask) && m.bid > 0 && m.ask > 0 ? (m.bid + m.ask) / 2 : null;
    const p = finite(m.ai_p) ? m.ai_p : f.probability;
    return {id: f.id, question: text(f.question) || text(f.market), market: f.market, p, low: finite(m.low) ? m.low : f.low, high: finite(m.high) ? m.high : f.high,
      kalshi: mid, bid: m.bid, ask: m.ask, poly: finite(m.ext_p) ? m.ext_p : null, gap: finite(p) && finite(mid) ? (p - mid) * 100 : null, at: m.observed_at || m.at || null,
      updatedAt: f.updated_at || null, reviewBy: f.review_by || null};
  }).sort((a, b) => Math.abs(b.gap ?? 0) - Math.abs(a.gap ?? 0)).slice(0, 8);
}
// A forecast 30 points or more from every venue price it has is not a live disagreement until read with its age: the
// forecaster has not rewritten it (display only; the forecast itself is lab/forecasts').
const FAR_FROM_MARKET = 0.30;
export function farFromMarket(r, now = M.NOW()) {
  const venues = [r.kalshi, r.poly].filter(finite);
  if (!finite(r.p) || !venues.length || !venues.every(v => Math.abs(r.p - v) >= FAR_FROM_MARKET - 1e-9)) return '';
  const day = v => Number.isFinite(Date.parse(v)) ? M.dayIL(v).replace(/^0/, '') : '';
  const age = Number.isFinite(Date.parse(r.updatedAt)) ? `forecast written ${M.ago(r.updatedAt, now)}` : 'forecast age unknown';
  const due = Number.isFinite(Date.parse(r.reviewBy)) ? `review ${Date.parse(r.reviewBy) < now ? 'was due' : 'due'} ${day(r.reviewBy)}` : 'no review date';
  return `far from the market: ${age}, ${due}`;
}
const cents = v => finite(v) ? `${fixed(v * 100, 0)}¢` : '—';
// The Fed path: each open meeting's hold / cut / hike on Kalshi beside Polymarket's, nearest first. The venues disagree
// on a meeting when any side differs by 5 points or more (lab/macro/fed.py implied_path, lab/predmarkets/polymacro.py attach_fed).
const SIDES = ['cut', 'hold', 'hike'];
const sided = o => o && typeof o === 'object' && SIDES.some(k => finite(o[k]));
export function fedPath(fed, now = M.NOW()) {
  const path = records(fed?.implied_path).length ? records(fed.implied_path) : records([fed?.implied]);
  // A meeting whose market has closed is over, however fresh the last quote: it never sits under the open ones.
  return path.filter(m => sided(m) && !(Date.parse(m.close_at) <= now)).slice(0, 4).map(m => {
    const pm = sided(m.polymarket) ? m.polymarket : null;
    const gap = pm ? Math.max(...SIDES.map(k => finite(m[k]) && finite(pm[k]) ? Math.abs(m[k] - pm[k]) : 0)) : null;
    return {meeting: (text(m.meeting) || text(m.event) || 'Fed meeting').replace(/^Fed decision in\s+/i, '').replace(/\?$/, ''), closeAt: m.close_at, kalshi: m, poly: pm, gap, disagree: gap === null ? null : gap >= 0.05 - 1e-9, source: text(m.source), asOf: m.as_of};
  });
}
// The Kalshi contract a forecast prices ("...-H25" is "Hike 25bps": that outcome alone, not any hike), read from the Fed path.
export function contractWording(market, fed) {
  const m = /^(KXFEDDECISION-\w+?)-([HC])(\d+)$/.exec(text(market)); if (!m) return '';
  const meeting = records(fed?.implied_path).find(x => x.event === m[1]);
  const re = new RegExp('^' + (m[2] === 'H' ? 'Hike' : 'Cut') + '\\s*' + m[3] + '\\s*bps?$', 'i');
  return text(records(meeting?.outcomes).map(o => o.outcome).find(o => re.test(text(o))));
}
const sideCell = o => o ? SIDES.map(k => finite(o[k]) ? `<span title="${k}"><small>${k}</small>${fixed(o[k] * 100, 0)}</span>` : '').join('') : '<span>—</span>';
function fedOddsHtml(fed, now) {
  const rows = fedPath(fed, now);
  if (!rows.length) return '';
  const when = r => Number.isFinite(Date.parse(r.closeAt)) ? `market closes ${M.dayIL(r.closeAt).replace(/^0/, '')}` : '';
  return `<div class="tbl-wrap"><table class="tbl econ-fed-path"><thead><tr><th>Fed meeting</th><th class="n" title="Kalshi decision markets, mids scaled to sum to 100">Kalshi %</th><th class="n" title="Polymarket's matching event, mids scaled to sum to 100">Poly<span class="no-phone">market</span> %</th><th class="n">Venues</th></tr></thead><tbody>${rows.map(r => `<tr><td><b>${esc(M.clip(r.meeting, 48))}</b><small>${esc(when(r))}</small></td><td class="n econ-sides">${sideCell(r.kalshi)}</td><td class="n econ-sides">${r.poly ? sideCell(r.poly) : '<span>not listed</span>'}</td><td class="n">${venueMark(r.disagree, true) || '—'}</td></tr>`).join('')}</tbody></table></div><p class="cap">${esc(rows[0].source || 'Kalshi')} · ${esc(rows[0].asOf ? M.displayTime(rows[0].asOf).text : 'time unavailable')}. Venues disagree when any side differs by 5 points or more. "hike" adds every hike outcome (25bp and larger); the contract rows below price one outcome each, so the two are not the same number. Meeting rows give the market's close date, the statement time is the Fed's above.</p>`;
}
export function econOdds(desk, econ = {}, now = M.NOW()) {
  const rows = oddsRows(desk, now), expired = oddsExpired(desk, now), fed = ok(econ.fed) ? econ.fed : null, fomc = fed?.fomc;
  const clock = fomc?.statement_at ? `<p class="econ-fomc"><b>FOMC</b> ${esc(text(fomc.meeting) || 'next meeting')} · statement ${esc(M.displayTime(fomc.statement_at).text)}${finite(fomc.days_to_statement) ? ` · in ${fomc.days_to_statement} ${fomc.days_to_statement === 1 ? 'day' : 'days'}` : ''}${fomc.in_blackout ? ' · <span class="econ-flag">blackout</span>' : ''}</p>` : '';
  const fedOdds = fedOddsHtml(fed, now);
  const n = ok(econ.nowcasts) ? econ.nowcasts : null, pending = records(n?.inflation?.pending)[0];
  const anchors = [pending && finite(pending.cpi?.mom) ? `Cleveland Fed CPI ${monthText(pending.month)}: ${pctText(pending.cpi.mom)} m/m, ${pctText(pending.cpi.yoy)} y/y (as of ${dayText(pending.as_of)})` : '',
    n?.gdp?.status === 'ok' && finite(n.gdp.saar_pct) ? `Atlanta Fed GDPNow ${text(n.gdp.quarter)}: ${pctText(n.gdp.saar_pct, 1)} SAAR` : ''].filter(Boolean);
  // Columns that would hold only dashes go: a forecast not yet marked against Kalshi has no Kalshi, Polymarket or gap.
  const hasK = rows.some(r => finite(r.kalshi)), hasP = rows.some(r => finite(r.poly));
  const cols = [
    {h: '<th>Market</th>', cell: r => { const w = contractWording(r.market, fed), far = farFromMarket(r, now);
      return `<td><b title="${esc(r.market)}">${esc(M.clip(r.question, 160))}</b>${w ? `<small>Kalshi contract: "${esc(w)}" only</small>` : ''}<small>${esc([r.at ? `marked ${M.ago(r.at, now)}` : 'mark time unavailable', far ? '' : Number.isFinite(Date.parse(r.updatedAt)) ? `forecast written ${M.ago(r.updatedAt, now)}` : 'forecast age unknown'].filter(Boolean).join(' · '))}</small>${far ? `<small class="econ-flag" data-far-from-market>${esc(far)}</small>` : ''}</td>`; }},
    {h: '<th class="n" title="The AI forecaster\'s probability, with its band">AI</th>', cell: r => `<td class="n">${esc(cents(r.p))}<small>${finite(r.low) && finite(r.high) ? `${esc(cents(r.low))}–${esc(cents(r.high))}` : ''}</small></td>`},
    hasK && {h: '<th class="n" title="Kalshi mid of bid and ask">Kalshi</th>', cell: r => `<td class="n" title="${esc(`bid ${cents(r.bid)} · ask ${cents(r.ask)}`)}">${esc(cents(r.kalshi))}</td>`},
    hasP && {h: '<th class="n p2" title="Polymarket price for the matching contract">Polymarket</th>', cell: r => `<td class="n p2">${esc(cents(r.poly))}</td>`},
    hasK && {h: '<th class="n" title="Forecaster less the Kalshi mid, in points">Gap</th>', cell: r => `<td class="n">${finite(r.gap) ? `${r.gap > 0 ? '+' : ''}${esc(fixed(r.gap, 0))}` : '—'}</td>`},
  ].filter(Boolean);
  const table = rows.length ? `<div class="tbl-wrap"><table class="tbl econ-odds"><thead><tr>${cols.map(c => c.h).join('')}</tr></thead><tbody>${rows.map(r => `<tr>${cols.map(c => c.cell(r)).join('')}</tr>`).join('')}</tbody></table></div>${hasK ? '' : '<p class="cap">No market price on these forecasts yet: the Kalshi and gap columns appear once they are marked.</p>'}` : muted('No open macro forecasts are marked against Kalshi right now.');
  const failure = econFailure(econ, ['fed', 'nowcasts']);
  const gone = expired ? `<p class="v-empty ns" data-odds-expired>${expired} ended ${expired === 1 ? 'question is' : 'questions are'} hidden: ${expired === 1 ? 'its' : 'their'} day has passed and ${expired === 1 ? 'it is' : 'they are'} not settled yet.</p>` : '';
  return panel('Implied odds', (failure ? `<p class="v-empty warn-line read-fail" role="status">${failure}</p>` : '') + clock + fedOdds + table + gone + (anchors.length ? `<p class="cap econ-anchors">Model anchors · ${anchors.map(esc).join(' · ')}</p>` : '') + method('odds', `<p>Market-implied probabilities from Kalshi (mid of bid and ask) and Polymarket, beside the forecaster's own probability for the same contract (lab/forecasts, desk analyst). A gap is a disagreement, not an edge: across settled Kalshi macro markets the Kalshi price beat the public nowcasts on Brier in 7 of 8 tests (lab/results/kalshi_nowcast.md). Kalshi prices are in cents. The FOMC clock is the Fed's own calendar; the blackout runs from the second Saturday before a meeting to the day after it.</p>`), {id: 'econ-odds', tag: 'Kalshi · Polymarket'});
}

// ---------------------------------------------------------------- what our strategies trade on
// The economic series a live sleeve trades on today (/api/macro ``drivers``, lab/macro/drivers.py), one line each. Markets
// shows them in the market state (DRV) under the regime's inputs. The rest of the macro board is the analyst's backdrop and
// stays off the page (owner, 2026-10-24: data on the site is used for decisions or cut).
// A driver in one line: 'Credit spread 1.46% (19 Oct), below 1.65%: Credit filter wants SPY; BIL at 1.65% or above.'
export function driverText(r) {
  const g = r?.reading || {}, who = M.shortName(text(r?.sleeve)) || 'The strategy', head = `${text(r?.label) || 'Signal'} ${finite(g.value) ? `${fixed(g.value, 2)}%` : 'unavailable'}${g.date ? ` (${dayText(g.date)})` : ''}`;
  if (g.state !== 'on' && g.state !== 'off') return `${head}: ${g.stale ? 'stale' : 'not usable'}, so ${who} holds ${text(r?.safe) || 'its safe leg'}.`;
  const flip = finite(g.flip_at) ? `${fixed(g.flip_at, 2)}%` : 'its flip level';
  return g.state === 'on' ? `${head}, below ${flip}: ${who} wants ${text(r.risky)}; ${text(r.safe)} at ${flip} or above.`
    : `${head}, at or above ${flip}: ${who} wants ${text(r.safe)}; ${text(r.risky)} again below ${flip}.`;
}
// A driver's daily series reaches the desk with its rule's publication lag (lab/macro/drivers.py serves it as
// reading.lag_sessions, #2842); one dated further back than that is amber with its age. A lag not served is said, never assumed.
const driverLine = (r, now) => {
  const lag = r?.reading?.lag_sessions, served = Number.isInteger(lag);
  const old = served && olderThanWindow(r?.reading?.date, lag, now);
  const note = old ? ` Dated ${sessionsBehind(r.reading.date, now)} sessions ago; usually ${lag}.` : served || !r?.reading?.date ? '' : ' Publication lag not served, so its age is not judged.';
  return {text: `${driverText(r)}${note}`, title: text(r.text),
    warn: old || !!note || (r.reading?.state !== 'on' && r.reading?.state !== 'off')};
};
export function driverLines(macro, now = M.NOW()) {
  if (macro === undefined) return [{text: 'Reading the credit spread…'}];
  if (!ok(macro)) return [{text: 'The economy read is unavailable.', warn: true}];
  if (!Array.isArray(macro.drivers)) return [{text: 'The live economic signals are not served.', warn: true}];
  const rows = records(macro.drivers);
  return rows.length ? rows.map(r => driverLine(r, now))
    : [{text: 'No live strategy trades on economic data today.'}];
}
export function econDriverLines(econ = {}, now = M.NOW()) {
  const drivers = econ.macro === null ? `<dd class="econ-driver warn" role="status">${econFailure(econ, ['macro'])}</dd>` : driverLines(econ.macro, now).map(d => `<dd class="econ-driver${d.warn ? ' warn' : ''}"${d.title ? ` title="${esc(d.title)}"` : ''}>${esc(d.text)}</dd>`).join('');
  return `<dl class="econ-lines"><div><dt>Trades on</dt>${drivers}</div></dl>`;
}

// The economy sections of Markets, as markup: v2.js builds them from data.econ and Markets places them. The Treasury
// curve (the analyst's rates read) sits inside Markets' lazy "More context".
// The answer block's third takeaway: the next three scheduled releases (Israel time); the whole calendar is under CAL.
export function econSoon(read, desk, now = M.NOW()) {
  const when = c => `${ilDate(c.time) === ilDate(now) ? '' : `${new Date(`${ilDate(c.time)}T12:00:00Z`).toLocaleDateString('en-GB', {weekday: 'short', timeZone: 'UTC'})} `}${M.hmIL(c.time)}`;
  return calendarRows(read, desk, now).rows.filter(c => Date.parse(c.time) >= now).slice(0, 3).map(c => ({event: c.event, when: when(c), time: c.time, detail: c.detail || c.reference || c.event}));
}
export function econSections(desk, read, econ = {}, now = M.NOW()) {
  return {drivers: econDriverLines(econ, now), calendar: econCalendar(read, desk, now), odds: econOdds(desk, econ, now), soon: econSoon(read, desk, now),
    detail: treasuryPanel(read)};
}
