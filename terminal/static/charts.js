// Charts: the instrument drawer (Alpaca candles, Kalshi probability) and the equity curves.
// Uses TradingView Lightweight Charts (vendored, global `LightweightCharts`). Pure helpers are
// exported for tests; everything touching the DOM runs only when called from the browser.
import {esc, finite, pct} from './units.js';
import {when} from './lab-view.js';
import {num as unitNum} from './units.js';
import {chartTime, fmtPrice, priceFormat, signedPct, cents, countdown} from './market.js';
import {sideBadge, positionSide} from './lists.js';
import {provenanceHtml} from './v2-views.js';
import {segmented, statStrip, delta} from './v2-ui.js';
import {mountSegments} from './motion.js';
import {shortName, tone as moveTone, accountReadFailed} from './v2-model.js';
import {whatIsHtml, holdersHtml, newsHtml, strategyFacts, deskViewHtml} from './subject.js';
// Strategy ids read as their desk names ("ETF trend"), the same names the positions table uses.
const ownerNames = owners => (owners || []).map(shortName).join(' + ');
import {sessionAccess} from './session-access.js';
import {aiOnly, ideaLevels, ideaExitAt, ideaDistances, ideaConviction, ideaThesis} from './ai-position.js';
export {positionIdeas, ideaLevels} from './ai-position.js';

export const ALPACA_TIMEFRAMES = [['5Min', '5m', 300], ['15Min', '15m', 300], ['1Hour', '1H', 300], ['4Hour', '4H', 300], ['1Day', '1D', 365]];
export const KALSHI_RANGES = [['1', '1D'], ['7', '7D'], ['30', '30D'], ['365', 'All']];
// Canvas marks are neutral; signed numerical values retain their up/down CSS colors.
// The desk's chart palette (theme.css): TradingView's green and red for price change and P&L only; amber for stops
// (attention), cyan for targets and our own fills, violet for models; grey ink for everything else.
// The colours are chart-theme.js's, read from the page's tokens when a chart is drawn; this module holds none of its own.
import {chartTheme as C, tint} from './chart-theme.js';

// ------------------------------------------------------------------ pure helpers

const numeric = value => (typeof value === 'number' || typeof value === 'string' && value.trim() !== '') && Number.isFinite(Number(value)) ? Number(value) : null;
const positivePrice = value => numeric(value) > 0 ? numeric(value) : null;
const direction = side => ({buy: 'buy', buy_to_cover: 'buy', sell: 'sell', sell_short: 'sell'})[String(side).toLowerCase()] || null;
const sameSymbol = (a, b, {venue, cls} = {}) => {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const normalize = symbol => venue === 'alpaca' && cls === 'crypto' ? symbol.toUpperCase().replaceAll('/', '') : symbol.toUpperCase();
  return normalize(a) === normalize(b);
};
const WORKING = new Set(['new', 'accepted', 'pending_new', 'partially_filled', 'held', 'pending_cancel', 'pending_replace', 'accepted_for_bidding']);

// Ledger rows carry account identity. Never substitute strategy tags or a similar symbol.
export function scopedFills(body, {symbol, venue, account, cls, since, now}) {
  if (!body || body.error || body.stale || !Array.isArray(body.items)) throw new Error('Fill record unavailable');
  let unknown = false;
  const fills = [];
  for (const row of body.items) {
    if (!row || !sameSymbol(row.symbol, symbol, {venue, cls})) continue;
    if (!row.venue) { unknown = true; continue; }
    if (row.venue !== venue) continue;
    if (!row.account) { unknown = true; continue; }
    if (row.account !== account) continue;
    const t = Date.parse(row.at) / 1000, side = direction(row.side), price = positivePrice(row.price), qty = positivePrice(row.qty);
    if (!Number.isFinite(t) || !side || price == null || qty == null) { unknown = true; continue; }
    if (t * 1000 < Date.parse(since) || t * 1000 > now) continue;
    fills.push({t, side, price, qtyText: String(qty), text: venue === 'kalshi' ? `${side.toUpperCase()} YES` : side.toUpperCase()});
  }
  return {fills: fills.sort((a, b) => a.t - b.t), fillsState: body.more || unknown ? 'partial' : 'sample',
    fillsAt: body.at || null, fillsSince: since, fillsUnknown: unknown};
}
// This endpoint is specifically the Alpaca strategy account; any explicit conflicting identity is excluded.
export function scopedOrders(body, {symbol, venue, account, cls}) {
  if (venue !== 'alpaca' || account !== 'alpaca:strategy' || !body || body.error || body.stale || !Array.isArray(body.items)) throw new Error('Order record unavailable');
  let unknown = false;
  const open = body.items.filter(row => {
    if (!row || !sameSymbol(row.symbol, symbol, {venue, cls}) || row.venue && row.venue !== venue || row.account && row.account !== account) return false;
    if (!row.status) { unknown = true; return false; }
    if (!WORKING.has(row.status)) return false;
    if (!direction(row.side)) { unknown = true; return false; }
    return true;
  }).map(row => ({...row, side: direction(row.side)}));
  return {open, ordersState: 'sample', ordersAt: body.at || null,
    orderPricesUnknown: unknown || open.some(row => positivePrice(row.limit_price) == null && positivePrice(row.stop_price) == null)};
}
// A successful pulse can still carry an account-job failure. Only a demonstrably
// newer good account snapshot supersedes that failure; missing times fail closed.
export function accountEvidenceUnavailable(account, pulseTotal) {
  if (!account || typeof account !== 'object' || !Number.isFinite(Date.parse(account.asOf))) return true;
  return accountReadFailed(account, pulseTotal);
}
export async function loadPositionEvidence(get, scope) {
  if (scope.accountFailed || !scope.account || !['alpaca:strategy', 'kalshi:demo'].includes(scope.account)) return {fills: [], open: [], fillsState: 'unknown', ordersState: 'unknown'};
  const since = new Date(scope.now - 365 * 86400000).toISOString();
  const fills = get(`/api/list?kind=fills&symbol=${encodeURIComponent(scope.symbol)}&since=${encodeURIComponent(since)}&offset=0&limit=200`)
    .then(body => scopedFills(body, {...scope, since})).catch(() => ({fills: [], fillsState: 'failed'}));
  const orders = scope.venue === 'alpaca'
    ? get('/api/list?kind=orders&offset=0&limit=200').then(body => scopedOrders(body, scope)).catch(() => ({open: [], ordersState: 'failed'}))
    : Promise.resolve(scope.orderContext || {open: [], ordersState: 'unknown'});
  return Object.assign({}, ...await Promise.all([fills, orders]));
}

function safeSource(url) {
  if (typeof url !== 'string') return null;
  try { const parsed = new URL(url); return parsed.protocol === 'https:' && !parsed.username && !parsed.password ? parsed.href : null; }
  catch { return null; }
}
function ideaMarkup(idea, position) {
  const levels = ideaLevels(idea), exitAt = ideaExitAt(idea), thesis = ideaThesis(idea.thesis);
  const saved = idea.status !== 'open';
  const exit = exitAt ? when(exitAt) : null;
  const distances = ideaDistances(idea, position?.current_price);
  const distance = (value, label) => finite(value) ? `${unitNum(Math.abs(value), 1)}% ${value < 0 ? 'through' : 'to'} ${saved ? 'saved ' : ''}${label}` : `${label} distance unknown`;
  const qty = numeric(position?.qty);
  const status = `${String(idea.side || 'Side unknown').toUpperCase()} ${qty == null ? 'quantity unknown' : Math.abs(qty) + (position.asset_class === 'crypto' ? ' units' : ' sh')} · ${idea.status || 'status unknown'} · P&L ${finite(position?.unrealized_pl) ? pnl2(position.unrealized_pl) : 'unknown'} · ${distance(distances.stop, 'stop')} · ${distance(distances.target, 'target')} · invalidation distance unknown (manual) · exit ${exit || 'unknown'}`;
  const links = (Array.isArray(idea.sources) ? idea.sources.slice(0, 6) : []).map(safeSource).filter(Boolean);
  const text = value => typeof value === 'string' && value.trim() ? esc(value) : 'Unknown';
  return `<h3>AI · unproven · paper</h3><p class="facts-rule" data-idea-status>${esc(status)}</p>
    <dl class="facts">${fact('Conviction', esc(ideaConviction(idea.conviction)))}
    ${fact(saved ? 'Saved stop' : 'Stop', levels.stop > 0 ? fmtPrice(levels.stop) : 'Unknown')}${fact(saved ? 'Saved target' : 'Target', levels.target > 0 ? fmtPrice(levels.target) : 'Unknown')}
    ${fact(saved ? 'Saved planned exit' : 'Planned exit', exitAt ? `<time datetime="${esc(exitAt)}" title="${esc(idea.flatten_by || exitAt)}">${text(exit)}</time>` : 'Unknown')}</dl>${saved ? '<p class="facts-note">Saved levels only; this record does not establish active protection.</p>' : ''}<p class="facts-note">AI self-check: ${text(idea.risk_check?.verdict)}</p>
    <p class="facts-rule"><b>Thesis</b>${text(thesis.lead)}</p>
    <details data-idea-reasoning="${esc(idea.id || '')}"><summary>Idea reasoning</summary>${thesis.rest ? `<p class="facts-rule"><b>Thesis continued</b>${text(thesis.rest)}</p>` : ''}
    ${[['Bear case', idea.bear_case], ['Risk reason', idea.risk_check?.reason], ['Invalidation (manual)', idea.invalidation]].map(([label, value]) => `<p class="facts-rule"><b>${label}</b>${text(value)}</p>`).join('')}
    <p class="facts-rule"><b>Sources</b>${links.length ? links.map((url, i) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">Source ${i + 1} · ${esc(new URL(url).hostname)}</a>`).join(' · ') : 'Unknown'}</p></details>
    <p class="facts-note">Saved idea ${esc(idea.id)} · ${esc(idea.status)}. Saved reasoning may span updates; this is not an execution approval. Invalidation is prose for manual review; no numeric threshold is served.</p>`;
}

const stopName = stop => ({'crypto-trend': 'BTC/ETH trend', 'crypto-trend-basket': 'basket', 'ai-ideas': 'AI'})[stop.sleeve] || stop.sleeve || 'strategy unknown';
const stopTrigger = stop => ({intraday: '1m', daily_close: 'daily close', trader_pass: 'trader pass · US hours'})[stop.trigger] || 'trigger unknown';
const stopPercent = stop => positivePrice(stop.stop_pct) ?? positivePrice(/^AI idea stop ([\d.]+)%/.exec(stop.rule || '')?.[1]);
const stopLabel = stop => `STOP ${stopName(stop)} · ${stop.sleeve === 'ai-ideas' && stopPercent(stop) != null ? stopPercent(stop) + '%' : stopTrigger(stop)}`;
function activeStops(p, ctx = {}) {
  const served = Array.isArray(p?.stops) ? p.stops : null;
  const active = served?.filter(stop => stop && !stop.blocked && positivePrice(stop.level) != null) ?? [];
  // Only a single matched, booked AI idea may bridge an older server's missing AI
  // stop. Any served AI record (including blocked) is authoritative; ordinary [] stays empty.
  const idea = ctx.ideas?.length === 1 ? ctx.ideas[0] : null;
  if (!served?.some(stop => stop?.sleeve === 'ai-ideas') && aiOnly(p?.owners) && idea
      && idea.venue === 'alpaca' && idea.status === 'open'
      && idea.side === positionSide(p) && sameSymbol(idea.symbol, p.symbol, {venue: 'alpaca', cls: p.asset_class})
      && positivePrice(ideaLevels(idea).stop) != null && ctx.aiStopFallbackAllowed && !ctx.accountFailed) {
    active.push({sleeve: 'ai-ideas', level: ideaLevels(idea).stop, stop_pct: idea.stop_pct, trigger: 'trader_pass'});
  }
  return served !== null || active.length ? active : null;
}
function stopFacts(p, ctx) {
  const stops = activeStops(p, ctx);
  const last = positivePrice(p?.current_price), gap = level => last ? ` · ${signedPct((level - last) / last, 1)} from last` : '';
  if (stops !== null) return stops.length ? stops.map(stop => fact(esc(stopLabel(stop)), `${fmtPrice(Number(stop.level))}<small>${esc(stopTrigger(stop))}${finite(stop.share_usd) ? ' · ' + usd2(stop.share_usd) : ''}${gap(Number(stop.level))}</small>`)).join('') : fact('Stops', 'No active strategy stop served');
  return positivePrice(p.sl) != null ? fact('Stop', `${fmtPrice(Number(p.sl))}<small>trigger unknown</small>`) : '';
}

// "Sell level · 2% below 150d avg": what the exit line is, in the words of the Desk's exit plan ("Sells 2.0% below 150-day avg").
export function exitTitle(sma, exitBelow, window) {
  const gap = positivePrice(sma) && positivePrice(exitBelow) ? 1 - exitBelow / sma : null;
  const avg = `${window ?? '?'}d avg`;
  return !finite(gap) ? 'Sell level' : gap > 0.0005 ? `Sell level · ${Number((gap * 100).toFixed(1))}% below ${avg}` : `Sell level · at ${avg}`;
}

// Slim preview facts are independent of the bounded broker fills/orders read.
export function chartPlanContext(desk, target, owners = []) {
  const job = desk?.plan, value = job?.value, crypto = target.cls === 'crypto', plan = crypto ? value?.crypto : value;
  if (!value || job.error || value.error || plan?.error) return {planUnavailable: true};
  const restored = value.restored || job.restored || null;
  const provenance = {planRestored: restored, planAt: restored ? restored.ok_at || null : plan?.computed_at || plan?.at || job.ok_at || job.at || null};
  if (!plan) return crypto && restored && [value.restored?.dropped, job.restored?.dropped].some(xs => Array.isArray(xs) && xs.includes('crypto'))
    ? {...provenance, planPending: true} : {planUnavailable: true};
  const rules = [];
  for (const sleeve of crypto ? ['crypto-trend-basket', 'crypto-trend'] : ['etf-sma-trend', 'etf-tsmom-ls']) {
    if (!owners.includes(sleeve)) continue;
    const ex = Object.entries(plan.sleeves?.[sleeve]?.explain || {}).find(([symbol]) => sameSymbol(symbol, target.symbol, {venue: 'alpaca', cls: target.cls}))?.[1];
    if (!ex) continue;
    if (sleeve === 'etf-sma-trend' || sleeve === 'crypto-trend-basket') {
      const window = Number.isInteger(ex.sma_window) && ex.sma_window > 0 ? ex.sma_window : null;
      rules.push({price: positivePrice(ex.sma), title: `${window ?? '?'}d SMA`, kind: 'sma', window});
      // The basket's zero band is the SMA itself, not a second flat SMA line.
      // The trend sell level is the average less the sleeve's band (live.py: exit_below = sma * (1 - band)): the bot sells
      // at its next check when a close is below it. It is neither a stop order nor a price the market must reach.
      if (!crypto) rules.push({price: positivePrice(ex.exit_below), title: exitTitle(ex.sma, ex.exit_below, window), kind: 'exit'});
    } else {
      // These registered sleeves use skip=0. Rounded preview inputs make this
      // historical reference approximate; it is not a stop or an order price.
      const price = positivePrice(ex.close) && finite(ex.momentum) && ex.momentum > -1 && ex.lookback > 0 ? ex.close / (1 + ex.momentum) : null;
      rules.push({price: positivePrice(price), title: `0 momentum · ${ex.lookback > 0 ? ex.lookback : '?'}d (derived ≈)`});
    }
  }
  const orders = (plan.orders || []).filter(o => sameSymbol(o.symbol, target.symbol, {venue: 'alpaca', cls: target.cls}) && ['buy', 'sell'].includes(o.side));
  // The US bar describes the ETF rule inputs. An AI/orphan exit must not
  // inherit that bar merely because it shares a session with a rule order.
  const usesRuleBar = order => crypto || (Array.isArray(order.drivers)
    ? order.drivers.some(d => d?.sleeve !== 'ai-ideas' && plan.sleeves?.[d?.sleeve] && finite(d.delta) && d.delta !== 0)
    : (order.sleeves || []).some(s => s?.name !== 'ai-ideas' && plan.sleeves?.[s?.name]));
  const stateFor = order => !usesRuleBar(order) ? 'planned' : plan.bar?.complete === false ? 'provisional'
    : plan.bar?.complete === true ? 'planned' : 'bar completion unknown';
  const states = [...new Set(orders.map(stateFor))];
  const sessionState = states.length === 1 ? states[0] : states.join(' / ');
  const at = plan.session_at, time = Date.parse(at);
  const nextSession = orders.length && Number.isFinite(time) ? {at, time: chartTime(time / 1000),
    label: orders.map(o => `${o.side.toUpperCase()} ${positivePrice(o.qty) ?? (positivePrice(o.notional) ? '$' + o.notional : 'size unknown')}`).join(' · '),
    state: `${restored ? 'restored · ' : ''}${sessionState}`, provisional: states.includes('provisional'),
    closesAt: states.includes('provisional') ? plan.bar?.closes_at || null : null} : null;
  const closeAt = plan.bar?.closes_at, closeTime = Date.parse(closeAt);
  const closeDecision = crypto && rules.length && plan.bar?.complete === false && Number.isFinite(closeTime)
    ? {at: closeAt, time: chartTime(closeTime / 1000), label: '00:00 UTC close decides', state: 'Intraday marks are provisional'} : null;
  return {rules, nextSession, closeDecision, ...provenance};
}

export function plannedSession(ctx, now = Date.now()) {
  return ctx?.nextSession && Date.parse(ctx.nextSession.at) > now ? ctx.nextSession : null;
}

function evidenceMarkup(target, ctx) {
  if (!ctx.fillsState && !ctx.ordersState) return '';
  const label = target.kind === 'kalshi' ? 'Kalshi demo · YES-book fills' : 'Alpaca strategy paper';
  const stateText = (state, kind) => state === 'loading' ? `${kind}: loading…` : state === 'failed' ? `${kind}: read failed; evidence unknown.`
    : state === 'unknown' || !state ? `${kind}: unknown; source or account context unavailable.` : '';
  const fills = (ctx.fills || []).slice(-6).reverse();
  let out = `<h3>Execution evidence</h3><p class="facts-note">${label}</p>`;
  out += `<p class="facts-note">${stateText(ctx.fillsState, 'Fills') || `${ctx.fillsState === 'partial' ? 'Partial' : 'Bounded'} ledger sample since ${esc(ctx.fillsSince?.slice(0, 10) || 'unknown')}; at most 200 symbol records across accounts. ${fills.length ? '' : 'No matching account fills in the returned sample. '}${ctx.fillsUnknown ? 'Some rows lack usable identity or execution data. ' : ''}Source freshness unknown; response ${esc(when(ctx.fillsAt))}.`}</p>`;
  if (fills.length) out += `<ul class="facts-fills">${fills.map(f => `<li><b>${esc(f.text || f.side.toUpperCase())}</b> ${esc(f.qtyText)} @ ${target.kind === 'kalshi' ? cents(f.price) : fmtPrice(f.price)}<small>${esc(when(new Date(f.t * 1000).toISOString()))}</small></li>`).join('')}</ul>`;
  out += `<p class="facts-note">${stateText(ctx.ordersState, 'Open orders') || `Open orders: ${(ctx.open || []).length} matching records in a bounded account snapshot; complete open-order coverage unknown. Response ${esc(when(ctx.ordersAt))}.${ctx.orderPricesUnknown ? ' Limit/stop prices unknown for some records.' : ''}`}</p>`;
  return out;
}

// Kalshi candles in terms of the side we look at (NO price = 1 − YES price).
export function kalshiSeries(candles, side = 'yes') {
  const flip = side === 'no', f = v => finite(v) ? (flip ? 1 - v : v) : null;
  return (candles || []).filter(c => finite(c?.t) && finite(c?.c)).map(c => ({t: c.t, c: f(c.c), bid: flip ? f(c.ask) : f(c.bid), ask: flip ? f(c.bid) : f(c.ask), v: c.v || 0, traded: c.traded !== false}));
}

// Buy/sell arrows at the bar that contains each fill.
export function fillMarkers(fills, barTimes, interval = Infinity) {
  const times = [...(barTimes || [])].sort((a, b) => a - b);
  if (!times.length) return [];
  const snap = t => { let lo = 0, hi = times.length - 1; if (t < times[0]) return null; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (times[m] <= t) lo = m; else hi = m - 1; } return times[lo]; };
  return (fills || []).map(f => { const t = snap(f.t); if (t == null || !Number.isFinite(f.t) || f.t >= t + interval || !['buy', 'sell'].includes(f.side)) return null;
    const buy = f.side === 'buy';
    return {time: t, position: buy ? 'belowBar' : 'aboveBar', shape: buy ? 'arrowUp' : 'arrowDown', color: C.fill, text: f.text || (buy ? 'BUY' : 'SELL')}; })
    .filter(Boolean).sort((a, b) => a.time - b.time);
}

export function kalshiFillMarkers(fills, barEnds, interval) {
  if (!Number.isFinite(interval) || interval <= 0) return [];
  const ends = [...(barEnds || [])].sort((a, b) => a - b);
  return (fills || []).flatMap(fill => {
    if (!Number.isFinite(fill?.t) || !['buy', 'sell'].includes(fill.side)) return [];
    let lo = 0, hi = ends.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (ends[mid] <= fill.t) lo = mid + 1; else hi = mid; }
    const end = ends[lo];
    if (end == null || fill.t < end - interval) return [];
    return fillMarkers([{...fill, t: end}], [end]);
  }).sort((a, b) => a.time - b.time);
}

// The bot's trades on a candle chart: one marker per bar and side (several fills in a bar fold into "×n"),
// buys as light up-arrows below the bar, sells as gray down-arrows above it; labels and shape retain direction.
// A trade against the held side (a sell of a long, a buy back of a short) is labelled EXIT.
export function tradeMarkers(fills, barTimes, {held = 'long', labelExits = true, interval = Infinity, gap = 3, collapse = false} = {}) {
  const times = [...(barTimes || [])].sort((a, b) => a - b);
  if (!times.length) return [];
  const snap = t => { if (!(t >= times[0])) return null; let lo = 0, hi = times.length - 1; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (times[m] <= t) lo = m; else hi = m - 1; } return times[lo]; };
  const groups = new Map();
  for (const f of fills || []) {
    const t = snap(f?.t);
    if (t == null || f.t >= t + interval || !['buy', 'sell'].includes(f.side)) continue;
    const buy = f.side === 'buy', k = `${t}|${buy}`, g = groups.get(k) || {time: t, buy, n: 0, qty: 0, known: true};
    g.n += 1; if (finite(f.qty)) g.qty += f.qty; else g.known = false;
    groups.set(k, g);
  }
  const index0 = t => { let lo = 0, hi = times.length - 1; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (times[m] <= t) lo = m; else hi = m - 1; } return lo; };
  const qty = q => Number.isInteger(q) ? String(q) : Number(q.toPrecision(3)).toString();
  // collapse: a run of same-side bars within `gap` bars is ONE arrow on the newest bar, "BUY ×n" for its n fills (a daily chart with a probe
  // trade every day otherwise piles a row of arrows at its right edge).
  if (collapse) {
    const runs = [], open = {};
    for (const g of [...groups.values()].sort((a, b) => a.time - b.time)) {
      const run = open[g.buy], at = index0(g.time);
      if (run && at - run.at <= gap) { run.n += g.n; run.time = g.time; run.at = at; } else { open[g.buy] = {buy: g.buy, n: g.n, time: g.time, at}; runs.push(open[g.buy]); }
    }
    return runs.sort((a, b) => a.time - b.time || a.buy - b.buy).map(r => ({time: r.time, position: r.buy ? 'belowBar' : 'aboveBar', shape: r.buy ? 'arrowUp' : 'arrowDown', color: C.fill, text: `${r.buy ? 'BUY' : 'SELL'}${r.n > 1 ? ' ×' + r.n : ''}`}));
  }
  // Labels on neighbouring bars overlap, so a side keeps text (and full size) only on the newest marker of each run within `gap` bars.
  const index = new Map(times.map((t, i) => [t, i])), last = {};
  const out = [...groups.values()].sort((a, b) => a.time - b.time || a.buy - b.buy).map(g => {
    const exit = held === 'short' ? g.buy : !g.buy;
    return {time: g.time, position: g.buy ? 'belowBar' : 'aboveBar', shape: g.buy ? 'arrowUp' : 'arrowDown', color: C.fill,
      text: `${g.buy ? 'BUY' : 'SELL'}${g.n > 1 ? ' ×' + g.n : g.known && g.qty ? ' ' + qty(g.qty) : ''}${labelExits && exit ? ' · EXIT' : ''}`};
  });
  for (let i = out.length - 1; i >= 0; i--) {
    const m = out[i], at = index.get(m.time), prev = last[m.position];
    if (prev != null && prev - at <= gap) Object.assign(m, {text: '', size: 0.5}); else last[m.position] = at;
  }
  return out;
}

// Horizontal reference lines for a chart, in the chart's price units.
export function referenceLines(target, ctx = {}, side = 'yes') {
  // Stops are bright long dashes; targets are medium-gray solid lines. The wider
  // stroke separates protection from fine entry, mark, model and order references.
  const lines = [], add = (price, title, color, style = 2, width = 1) => { if (finite(price) && (target.kind === 'kalshi' || price > 0)) lines.push({price, title, color, style, width}); };
  if (target.kind === 'kalshi') {
    const pos = ctx.position, ours = pos?.side?.toLowerCase(), conv = v => finite(v) ? (ours && ours !== side ? 1 - v : v) : null;
    add(conv(pos?.avg_price), 'FILL', C.entry);
    add(conv(pos?.mark), 'MARK', C.ink, 1);
    add(conv(pos?.fair), 'FAIR', C.model, 0);
    add(conv(pos?.tp), 'TP', C.target, 0, 2);
    add(conv(pos?.sl), 'SL', C.stop, 3, 2);
    for (const order of ctx.open || []) {
      const price = numeric(order.price), orderSide = String(order.side).toLowerCase();
      if (price != null && price >= 0 && price <= 1 && ['yes', 'no'].includes(orderSide)) add(orderSide === side ? price : 1 - price, `${orderSide.toUpperCase()} LMT`, C.text, 1);
    }
    const f = ctx.forecast;
    if (f && finite(f.probability)) { const y = v => side === 'no' ? 1 - v : v; add(y(f.probability), 'AI', C.model, 0); add(y(f.low), 'AI LOW', C.text, 1); add(y(f.high), 'AI HIGH', C.text, 1); }
    const s = ctx.signal;
    if (s && !pos && finite(s.price)) { const sConv = v => s.side === side ? v : 1 - v; add(sConv(s.price), 'SIGNAL', C.text); if (finite(s.model_p)) add(side === 'no' ? 1 - s.model_p : s.model_p, 'MODEL', C.model, 0); }
  } else {
    const p = ctx.position;
    add(p?.avg_entry_price, 'ENTRY', C.entry);
    add(p?.tp ?? p?.take_profit, 'TARGET', C.target, 0, 2);
    const stops = activeStops(p, ctx);
    if (stops !== null) for (const stop of stops) add(Number(stop.level), stopLabel(stop), C.stop, 3, 2);
    else add(p?.sl ?? p?.stop_loss, 'STOP', C.stop, 3, 2);
    for (const rule of ctx.rules || []) if (rule.kind !== 'sma' && positivePrice(rule.price)) add(rule.price, rule.title, C.text, 1);
    for (const o of ctx.open || []) {
      if (positivePrice(o.limit_price) != null) add(Number(o.limit_price), `${o.side === 'sell' ? 'SELL' : 'BUY'} LMT`, C.text, 1);
      if (positivePrice(o.stop_price) != null) add(Number(o.stop_price), `${o.side === 'sell' ? 'SELL' : 'BUY'} STOP`, C.stop, 3, 2);
    }
  }
  return lines;
}

const fact = (k, v, cls = '') => `<div><dt>${k}</dt><dd class="${cls}">${v}</dd></div>`;
const tone = v => finite(v) ? (v > 0 ? 'positive' : v < 0 ? 'negative' : '') : '';
const usd2 = v => finite(v) ? `${v < 0 ? '−' : ''}$${Math.abs(v).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2})}` : '—';
const pnl2 = v => finite(v) ? (v > 0 ? '+' : '') + usd2(v) : '—';  // P&L always carries its sign

const analystBlock = a => `<h3>Analyst review</h3><p class="facts-rule"><b>${esc(String(a.verdict).toUpperCase())}${a.at ? ` · ${esc(when(a.at))}` : ''}</b>${esc(a.why || '')}</p>`;

// The side panel of the drawer: what we hold, why (the thesis and the desk analyst's review), and how it exits.
// The drawer's subtitle names who holds the position; its size and P&L are the strip below the header (drawerStats).
export const heldBy = p => p ? `Held by ${ownerNames(p.owners) || 'no recorded strategy'}` : '';

// The security page's key figures, above the chart: what we hold and how it is doing, from the position the Desk already
// loaded (Bloomberg's top strip). Empty for a strategy, an asset we do not hold and a simulated Kalshi position.
export function drawerStats(target, ctx = {}) {
  const p = ctx.position;
  if (!p || target.kind === 'strategy' || p.simulated) return '';
  const missing = 'not in this position read';
  // Every cell names its account and the time of the desk read the position came from.
  const read = (cells, src) => cells.map(c => ({...c, src, asof: stamp(ctx.at, Date.now()) || ''}));
  if (target.kind === 'kalshi') {
    return statStrip(read([
      {key: 'size', label: 'Position', value: finite(p.contracts) ? `${esc(String(p.side || '').toUpperCase())} ${esc(p.contracts)}` : null, basis: 'contracts', why: missing},
      {key: 'fill', label: 'Fill', value: finite(p.avg_price) ? cents(p.avg_price) : null, basis: 'average', why: missing},
      {key: 'mark', label: 'Mark', value: finite(p.mark) ? cents(p.mark) : null, basis: 'market mid', why: missing},
      {key: 'value', label: 'Value', value: finite(p.value) ? usd2(p.value) : null, basis: 'demo account', why: missing},
      {key: 'open', label: 'Open P&L', value: finite(p.pnl) ? pnl2(p.pnl) : null, tone: moveTone(p.pnl), basis: 'unrealized', why: missing},
    ], 'Kalshi demo account'), {label: 'Position', cls: 'stat-compact'});
  }
  const qty = Math.abs(Number(p.qty));
  return statStrip(read([
    {key: 'size', label: 'Position', value: finite(qty) && qty ? `${esc(positionSide(p).toUpperCase())} ${esc(qty)}` : null, basis: p.asset_class === 'crypto' || String(p.symbol || '').includes('/') ? 'coins' : 'shares', why: missing},
    {key: 'entry', label: 'Entry', value: finite(p.avg_entry_price) ? fmtPrice(p.avg_entry_price) : null, basis: 'average cost', why: missing,
      delta: finite(p.current_price) ? {text: `last ${fmtPrice(p.current_price)}`, tone: ''} : null},
    {key: 'value', label: 'Value', value: finite(p.market_value) ? usd2(p.market_value) : null, basis: finite(p.current_price) ? `at the broker mark ${fmtPrice(p.current_price)}${stamp(p.mark_at, Date.now()) ? ` · ${stamp(p.mark_at, Date.now())}` : ''}` : 'at the broker mark', why: missing},
    {key: 'open', label: 'Open P&L', value: finite(p.unrealized_pl) ? pnl2(p.unrealized_pl) : null, tone: moveTone(p.unrealized_pl), basis: 'unrealized, after entry', why: missing,
      delta: finite(p.unrealized_plpc) ? delta(p.unrealized_plpc, signedPct(p.unrealized_plpc), '') : null},
    {key: 'today', label: 'Today', value: finite(p.unrealized_intraday_pl) ? pnl2(p.unrealized_intraday_pl) : null, tone: moveTone(p.unrealized_intraday_pl), basis: 'since the prior close', why: missing},
  ], 'Alpaca paper account'), {label: 'Position', cls: 'stat-compact'});
}

export function chartFactsMarkup(target, ctx = {}, now = Date.now()) {
  if (target.kind === 'strategy') return strategyFacts(ctx);
  const out = [];
  if (ctx.deskView) out.push(deskViewHtml(ctx.deskView));  // the desk's own view of a stock leads (#3316)
  if (ctx.what) out.push(whatIsHtml(ctx.what));  // the same top block for a strategy and an asset (#1648 C7)
  if (target.kind === 'kalshi') {
    const p = ctx.position, m = ctx.market || {};
    if (ctx.name && ctx.name !== target.ticker) out.push(`<p class="facts-title">${esc(ctx.name)}<small>${esc(target.ticker)}</small></p>`);
    else if (m.title) out.push(`<p class="facts-title">${esc(m.title)}${m.subtitle ? `<small>${esc(m.subtitle)}</small>` : ''}</p>`);
    const block = (x, title) => `<h3>${title}</h3><dl class="facts">${fact('Side', sideBadge(x.side))}${fact('Contracts', esc(x.contracts))}${fact('Fill', cents(x.avg_price))}${fact('Mark', cents(x.mark))}
        ${fact('Value', usd2(x.value))}${fact('Open P&amp;L', pnl2(x.pnl), tone(x.pnl))}${finite(x.fair) ? fact('Model fair', cents(x.fair)) : ''}${finite(x.tp) ? fact('Take profit', cents(x.tp)) : ''}
        ${x.close_at ? fact('Settles', `${esc(when(x.close_at))}<small>in ${esc(countdown(Date.parse(x.close_at) - now))}</small>`) : ''}${x.owner ? fact('Source', esc(x.owner)) : ''}</dl>
        ${x.exit_rule ? `<p class="facts-rule"><b>Exit rule</b>${esc(x.exit_rule)}</p>` : ''}`;
    if (p && !p.simulated) out.push(block(p, 'Kalshi demo account position') + (p.state && p.state !== 'open' ? `<p class="facts-note">Market closed: ${esc(p.state)}.</p>` : ''));
    if ((ctx.thesis || []).length) out.push(`<h3>Why we hold it</h3>${ctx.thesis.map(t => `<p class="facts-note">${esc(t)}</p>`).join('')}`);
    if (ctx.analyst) out.push(analystBlock(ctx.analyst));
    const sim = p?.simulated ? p : ctx.simPosition;
    if (sim) out.push(block(sim, 'Research simulation <small>simulated money at real Kalshi prices · not an account</small>'));
    const attempts = (ctx.demoOrders || []).slice(0, 5);
    if (attempts.length) out.push(`<h3>Bot orders on the demo account</h3><ul class="facts-fills">${attempts.map(o => `<li><b class="side-${esc(String(o.side).toLowerCase())}">${esc(String(o.side).toUpperCase())}</b> ${esc(o.contracts ?? '')} @ ${cents(o.limit)} · ${esc(o.status || '')}<small>${esc(o.scanner || '')} · ${esc(when(o.at))}${o.reason ? ' · ' + esc(o.reason) : ''}</small></li>`).join('')}</ul>`);
    if (ctx.forecast) { const f = ctx.forecast; out.push(`<h3>AI forecast</h3><dl class="facts">${fact('AI (YES)', `${pct(f.probability, 0)}<small>${pct(f.low, 0)}–${pct(f.high, 0)}</small>`)}${fact('Review by', esc(f.review_by || '—'))}</dl><p class="facts-note">${esc(f.thesis || '')}</p>${provenanceHtml({routine: 'Forecaster routine', model: f.model, at: f.updated_at, prompt: f.prompt_version ?? f.prompt_commit})}`); }
    if (ctx.signal) { const s = ctx.signal; out.push(`<h3>Latest signal</h3><dl class="facts">${fact('Side', sideBadge(s.side))}${fact('Price', cents(s.price))}${fact('Model P(YES)', pct(s.model_p, 1))}${fact('Edge after fees', finite(s.edge) ? unitNum(s.edge, 1, {scale: 100}) + '¢' : '—')}${fact('Seen', esc(when(s.created_at)))}</dl>`); }
    if (m.status) out.push(`<dl class="facts">${fact('Market', esc(m.status) + (m.result ? ` · result ${esc(m.result)}` : ''))}${fact('YES bid / ask', `${cents(m.bid)} / ${cents(m.ask)}`)}${fact('Closes', esc(when(m.close_time)))}</dl>`);
    if (!p && !sim && !ctx.forecast && !ctx.signal && !attempts.length) out.push('<p class="facts-note">Not held and no recent signal: shown for reference.</p>');
  } else {
    const p = ctx.position;
    // Side, size, entry, last, value and P&L live in the strip above the chart (drawerStats); this block holds what is left.
    const rules = p && `${stopFacts(p, ctx)}${['through', 'near'].includes(p.stop_state) ? fact('Stop state', esc(p.stop_state)) : ''}${finite(p.target) ? fact('Target size', esc(`${p.asset_class === 'crypto' ? usd2(p.target) : `${p.target} sh`}${p.review ? ` (${p.review})` : ''}`)) : p.review ? fact('Size', esc(p.review)) : ''}${finite(p.tp) ? fact('Target', fmtPrice(p.tp)) : ''}`;
    if (p) out.push(`${rules.trim() ? `<h3>Stops and size</h3><dl class="facts">${rules}</dl>` : ''}${p.exit_rule ? `<p class="facts-rule"><b>Exit rule</b>${esc(p.exit_rule)}</p>` : ''}
      ${(p.thesis || ctx.thesis || []).length ? `<h3>Why we hold it</h3>${(p.thesis || ctx.thesis).map(t => `<p class="facts-note">${esc(t)}</p>`).join('')}` : ''}${ctx.analyst ? analystBlock(ctx.analyst) : ''}`);
    else out.push('<p class="facts-note">Not held by the strategy account.</p>');
    if (ctx.what?.holders?.length) out.push(holdersHtml(ctx.what.holders));
    if (ctx.news !== undefined) out.push(newsHtml(ctx.news));
    if (ctx.planRestored) out.push(`<p class="facts-note">Restored preview from ${esc(ctx.planAt ? when(ctx.planAt) : 'unknown time')}${ctx.planRestored.source ? ` (saved build ${esc(ctx.planRestored.source)})` : ''}; saved intent, not submitted orders or fills.</p>`);
    if (ctx.planPending) out.push('<p class="facts-note">Crypto preview pending after restart; the saved preview omitted crypto. Rule levels and next session unknown.</p>');
    // Each level carries how far it sits from the last price, so the room before a rule acts is read, not worked out.
    const last = positivePrice(p?.current_price), gap = v => last ? `<small>${signedPct((v - last) / last, 1)} from last</small>` : '';
    if (ctx.rules?.length) out.push(`<h3>Rule levels</h3><dl class="facts">${ctx.rules.map(r => fact(esc(r.title), positivePrice(r.price) ? fmtPrice(r.price) + gap(positivePrice(r.price)) : 'level unavailable')).join('')}</dl><p class="facts-note">Preview ${esc(when(ctx.planAt))}. ${ctx.rules.some(r => r.kind === 'sma') ? 'SMA curve uses loaded daily bars; its history may differ from the preview feed. ' : ''}${ctx.rules.some(r => r.title.includes('derived')) ? 'Derived momentum reference uses the rounded preview inputs.' : ''}</p>`);
    if (plannedSession({nextSession: ctx.closeDecision}, now)) out.push(`<p class="facts-note">00:00 UTC close decides · ${esc(when(ctx.closeDecision.at))}. Intraday marks are provisional.</p>`);
    const session = plannedSession(ctx, now);
    if (session) out.push(`<h3>Next session</h3><p class="facts-rule">${esc(session.label)} · ${esc(session.state)} · ${esc(when(session.at))}${session.provisional ? ` · bar closes ${esc(when(session.closesAt))}` : ''}</p><p class="facts-note">Preview ${esc(when(ctx.planAt))}; an intended order, not a submission or fill.</p>`);
    if (ctx.planUnavailable) out.push('<p class="facts-note">Preview unavailable; rule levels and next session unknown.</p>');
    const fills = (ctx.fills || []).slice(-6).reverse();
    if (fills.length && !ctx.fillsState) out.push(`<h3>Recent fills</h3><ul class="facts-fills">${fills.map(f => `<li><b class="side-${esc(f.side)}">${esc(String(f.side).toUpperCase())}</b> ${esc(f.qtyText)} @ ${fmtPrice(f.price)}<small>${esc(when(new Date(f.t * 1000).toISOString()))}</small></li>`).join('')}</ul>`);
  }
  if (ctx.ideasExpected && !(ctx.ideas || []).length) out.push('<h3>AI · unproven · paper</h3><p class="facts-note">Held idea details unknown: no matching saved open idea with confirmed venue and side.</p>');
  const ideaPosition = aiOnly(ctx.position?.owners) && ctx.ideas?.length === 1
    && ctx.ideas[0].side === positionSide(ctx.position) ? ctx.position : null;
  out.push(...(ctx.ideas || []).map(idea => ideaMarkup(idea, ideaPosition)), evidenceMarkup(target, ctx));
  return out.join('') || '<p class="facts-note">No position data.</p>';
}

// ------------------------------------------------------------------ DOM

const LWC = () => globalThis.LightweightCharts;
const reduced = () => globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const getJSON = url => sessionAccess.json(url, {cache: 'no-cache'});

function baseOptions(extra = {}) {
  return {autoSize: true,
    layout: {background: {type: 'solid', color: 'transparent'}, textColor: C.text, fontSize: 11, attributionLogo: false,
      fontFamily: '"Inter Desk", Inter, system-ui, sans-serif'},
    grid: {vertLines: {color: C.grid}, horzLines: {color: C.grid}},
    rightPriceScale: {borderColor: C.border}, timeScale: {borderColor: C.border, timeVisible: true, secondsVisible: false, rightOffset: 4},
    crosshair: {mode: 0, vertLine: {color: C.rule, labelBackgroundColor: C.label}, horzLine: {color: C.rule, labelBackgroundColor: C.label}},
    ...extra, localization: {locale: 'en-US', ...extra.localization}};
}

// ---- instrument drawer

const state = {open: false, target: null, ctx: null, tf: null, range: '7', side: 'yes', chart: null, series: {}, bars: [], timer: null, opener: null, token: 0, lastPrice: null, getContext: null,
  historyCaption: '', quoteCaption: '', quoteRequest: 0, contextRequest: 0, markerSeries: null, priceLines: [], barInterval: null, ruleLabels: []};
const $ = id => document.getElementById(id);
sessionAccess.onEnd(() => { closeChart(); });

function destroyChart() {
  if (state.chart) { state.chart.remove(); state.chart = null; }
  state.series = {}; state.markerSeries = null; state.priceLines = []; state.ruleLabels = [];
  clearInterval(state.timer); state.timer = null;
}

function setStatus(text, kind = '') {
  const el = $('chart-status');
  el.className = 'chart-status ' + kind;
  el.innerHTML = text;
  el.hidden = !text;
}

// The timeframe, range and side controls are the shared segmented control (v2-ui.js); its buttons keep the data-tf, data-range and data-side hooks initDrawer reads.
function toolbar() {
  const t = state.target;
  if (t.kind === 'kalshi') return segmented('range', KALSHI_RANGES, state.range, {label: 'Range', size: 'sm'}) + segmented('side', [['yes', 'YES'], ['no', 'NO']], state.side, {label: 'Side', size: 'sm'});
  return segmented('tf', ALPACA_TIMEFRAMES, state.tf, {label: 'Timeframe', size: 'sm'});
}

// A bar's change is measured from the previous bar's close, as TradingView does, never from its own open; the first bar has none.
export function barChange(bars, bar) {
  const i = (bars || []).findIndex(b => b.time === bar?.time), before = i > 0 ? bars[i - 1].close : null;
  return finite(before) && before && finite(bar.close) ? bar.close / before - 1 : null;
}

function legendText(bar, isKalshi) {
  if (!bar) return '';
  if (isKalshi) return `<span>${state.side.toUpperCase()} <b>${cents(bar.value ?? bar.close)}</b></span>`;
  const chg = barChange(state.bars, bar);
  return `<span>O <b>${fmtPrice(bar.open)}</b></span><span>H <b>${fmtPrice(bar.high)}</b></span><span>L <b>${fmtPrice(bar.low)}</b></span><span>C <b class="${tone(chg)}">${fmtPrice(bar.close)}</b></span>${finite(chg) ? `<span class="${tone(chg)}" title="Change from the previous bar's close">${signedPct(chg)} vs prior bar</span>` : ''}`;
}

const FRESH_QUOTE_MS = 15 * 60e3;
const sessionDay = iso => /^\d{4}-\d\d-\d\d$/.test(iso || '') ? new Date(iso + 'T12:00:00Z').toLocaleDateString('en-GB', {timeZone: 'UTC', day: 'numeric', month: 'short'}) : null;
// "11:28 IL" for a time on the current Israel day, "11 Nov 23:13 IL" for an earlier one; null when the time is unknown.
function stamp(value, now) {
  const ms = typeof value === 'string' ? Date.parse(value) : NaN;
  if (!Number.isFinite(ms)) return null;
  const opts = {timeZone: 'Asia/Jerusalem'}, day = t => new Date(t).toLocaleDateString('en-GB', opts);
  const hm = new Date(ms).toLocaleTimeString('en-GB', {...opts, hour: '2-digit', minute: '2-digit', hour12: false});
  return day(ms) === day(now) ? `${hm} IL` : `${new Date(ms).toLocaleDateString('en-GB', {...opts, day: 'numeric', month: 'short'})} ${hm} IL`;
}

// The drawer header's price and change. One mark and one prior-close basis per screen (#2355): outside regular hours a held
// US position shows the broker's mark, the figure Value and Today use, against the close of the last finished session
// (`change_today`); the last IEX trade (often hours old) is not the price then. Without a position the quote shows, with
// its time once it is older than 15 minutes, never coloured when stale. `q` is null before the first quote arrives.
export function headerQuote({q = null, stale = false, position = null, now = Date.now(), crypto = false} = {}) {
  const mark = positivePrice(position?.current_price);
  if (!crypto && mark && (!q || q.market_open === false)) {
    const day = sessionDay(position?.session_close?.session || q?.prev_close_session);
    const pct = finite(position.change_today) ? position.change_today : positivePrice(q?.prev_close) ? mark / q.prev_close - 1 : null;
    const at = stamp(position.mark_at, now);
    return {price: mark, pct, live: finite(pct), source: 'broker',
      text: `Broker mark${finite(pct) ? ` · ${signedPct(pct)} vs ${day ? day + ' ' : 'prior '}close` : ''}`,
      caption: `header price is the broker mark${at ? ' as of ' + at : ''}, the figure Value and Today use`};
  }
  if (!q) return null;
  const observed = Date.parse(q.at), known = Number.isFinite(observed), aged = known && now - observed > FRESH_QUOTE_MS;
  const day = sessionDay(q.prev_close_session);
  const basis = crypto ? 'since 00:00 UTC' : `vs ${day ? day + ' ' : 'prior '}close`;
  // A held US position in regular hours: the header is the live IEX quote and says so, while Value and Today stay at the
  // broker mark, which the caption names with its price and time (#2360: one mark per screen, or each one labelled).
  const held = !crypto && mark, word = held ? 'IEX quote' : 'Quote';
  const label = stale ? `${word} · stale` : !known ? `${word} · time unknown` : aged && !crypto ? `Last trade ${stamp(q.at, now)}` : word;
  const live = !stale && known && !(aged && !crypto), at = held ? stamp(position.mark_at, now) : null;
  return {price: q.price, pct: q.change_pct, live, source: 'quote', text: label + (finite(q.change_pct) ? ` · ${signedPct(q.change_pct)} ${basis}` : ''),
    caption: held ? `header price is the IEX quote; Value and Today use the broker mark ${fmtPrice(mark)}${at ? ' as of ' + at : ''}` : ''};
}

function setQuote(price, change, animate = true) {
  const el = $('chart-price'), prev = state.lastPrice;
  el.textContent = state.target.kind === 'kalshi' ? cents(price) : fmtPrice(price);
  if (!animate) el.classList.remove('flash-up', 'flash-down');
  else if (finite(prev) && finite(price) && prev !== price && !reduced()) { el.classList.remove('flash-up', 'flash-down'); void el.offsetWidth; el.classList.add(price > prev ? 'flash-up' : 'flash-down'); }
  state.lastPrice = price;
  const ch = $('chart-change');
  ch.textContent = change ?? '';
  ch.className = 'drawer-change';
}

function observationTime(value) {
  const ms = typeof value === 'number' && Number.isFinite(value) ? value * 1000
    : typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(value) ? Date.parse(value) : NaN;
  if (!Number.isFinite(ms) || !Number.isFinite(new Date(ms).getTime())) return 'unavailable';
  // "09 Oct 07:00:00 IL": the day and month in words, no year, so the phone footer stays two lines.
  return new Date(ms).toLocaleString('en-GB', {timeZone: 'Asia/Jerusalem', month: 'short', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false}).replace(',', '') + ' IL';
}

function quoteUnavailable(reason) {
  $('chart-price').classList.remove('flash-up', 'flash-down');
  $('chart-change').textContent = 'Quote unavailable';
  $('chart-change').className = 'drawer-change';
  $('chart-feed').textContent = `${state.historyCaption} · ${state.quoteCaption ? 'Previously loaded ' + state.quoteCaption : 'Showing history bar close'} · ${reason}`;
}

function drawLines(series, lines) {
  // Keep every reference line on screen: widen the autoscale range to include them.
  const prices = lines.map(l => l.price);
  if (prices.length) series.applyOptions({autoscaleInfoProvider: original => { const r = original(); if (!r?.priceRange) return r;
    return {...r, priceRange: {minValue: Math.min(r.priceRange.minValue, ...prices), maxValue: Math.max(r.priceRange.maxValue, ...prices)}}; }});
  // On a phone the full names sit in the legend below; the axis keeps only the lead word ("EXIT", "150d SMA") so the
  // labels stop covering the candles.
  const narrow = typeof matchMedia === 'function' && matchMedia('(max-width: 639px)').matches;
  state.priceLines = lines.map(l => series.createPriceLine({price: l.price, color: l.color, lineWidth: l.width, lineStyle: l.style, axisLabelVisible: true, title: narrow ? String(l.title || '').split(' · ')[0] : l.title}));
  const lineSwatch = (color, width, dash) => `<svg aria-hidden="true" focusable="false" width="28" height="8" viewBox="0 0 28 8"><line x1="0" y1="4" x2="24" y2="4" stroke="${esc(color)}" stroke-width="${width}" stroke-dasharray="${dash}"/></svg>`;
  $('chart-lines').innerHTML = lines.map(l => {
    // Mirror Lightweight Charts' dash lengths (multiples of stroke width). SVG
    // presentation attributes work with the strict CSP and avoid old color-only CSS.
    const dash = [[], [1, 1], [2, 2], [6, 6], [1, 4]][l.style].map(n => n * l.width).join(' ');
    return `<span class="line-key">${lineSwatch(l.color, l.width, dash)}${esc(l.title)} ${state.target.kind === 'kalshi' ? cents(l.price) : fmtPrice(l.price)}</span>`;
  }).join('') + state.ruleLabels.map(label => `<span class="line-key">${label.color ? lineSwatch(label.color, 1, '2 2') : ''}${esc(label.text ?? label)}</span>`).join('');
}

export function sessionMarkerPrimitive(chart, session) {
  return {paneViews: () => [{zOrder: () => 'top', renderer: () => ({draw(target) {
    const x = chart.timeScale().timeToCoordinate(session.time);
    if (x == null) return;
    target.useMediaCoordinateSpace(({context: c, mediaSize}) => {
      c.save(); c.strokeStyle = C.text; c.lineWidth = 1; c.setLineDash([4, 4]);
      c.beginPath(); c.moveTo(x, 0); c.lineTo(x, mediaSize.height); c.stroke(); c.setLineDash([]);
      c.font = '11px sans-serif';
      const lines = [session.label, session.state];
      const width = Math.min(mediaSize.width - 8, Math.max(...lines.map(line => c.measureText(line).width)) + 12);
      const left = Math.max(4, Math.min(x - width - 6, mediaSize.width - width - 4));
      const top = session.labelY ?? 8;
      c.fillStyle = C.pane; c.fillRect(left, top, width, 34); c.fillStyle = C.text;
      lines.forEach((line, i) => c.fillText(line, left + 6, top + 13 + i * 13, width - 12)); c.restore();
    });
  }})}]};
}
function drawSessionMarker(chart, candles, session, lastTime) {
  if (!session || session.time <= lastTime) return;
  const timeline = chart.addSeries(LWC().LineSeries, {color: 'transparent', priceLineVisible: false,
    lastValueVisible: false, crosshairMarkerVisible: false, priceScaleId: ''});
  timeline.setData([{time: session.time}]);
  candles.attachPrimitive(sessionMarkerPrimitive(chart, session));
}

// Keep the SMA a time series, with a complete window of positive source closes.
// Missing closes break the window; a rounded preview level never fills a gap.
export function dailySMA(bars, window) {
  if (!Number.isInteger(window) || window <= 0) return [];
  const out = [], closes = [];
  for (const bar of bars || []) {
    if (!finite(bar.t) || !positivePrice(bar.c)) { closes.length = 0; continue; }
    closes.push(bar.c);
    if (closes.length > window) closes.shift();
    if (closes.length === window) out.push({time: chartTime(bar.t), raw: bar.t, value: closes.reduce((a, b) => a + b, 0) / window});
  }
  return out;
}
const nyParts = new Intl.DateTimeFormat('en-CA', {timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
function barDate(raw, crypto) {
  if (crypto) return new Date(raw * 1000).toISOString().slice(0, 10);
  const p = Object.fromEntries(nyParts.formatToParts(new Date(raw * 1000)).map(p => [p.type, p.value]));
  return `${p.year}-${p.month}-${p.day}`;
}
export function intradaySMA(points, bars, crypto) {
  let index = -1;
  return bars.flatMap(bar => {
    const day = barDate(bar.raw, crypto);
    // Prior calendar days only: the daily snapshot's final close cannot leak
    // into earlier intraday candles. Extended hours retain the same prior day.
    while (index + 1 < points.length && barDate(points[index + 1].raw, crypto) < day) index++;
    return index < 0 ? [] : [{time: bar.time, value: points[index].value}];
  });
}
export function isExtendedHours(raw) {
  if (!finite(raw)) return false;
  const p = Object.fromEntries(nyParts.formatToParts(new Date(raw * 1000)).map(p => [p.type, p.value]));
  const minute = Number(p.hour) * 60 + Number(p.minute);
  return minute >= 240 && minute < 570 || minute >= 960 && minute < 1200;
}
export function extendedHoursPrimitive(chart, bars) {
  return {paneViews: () => [{zOrder: () => 'bottom', renderer: () => ({draw(target) {
    const scale = chart.timeScale(), width = scale.options().barSpacing;
    target.useMediaCoordinateSpace(({context: c, mediaSize}) => {
      c.save(); c.fillStyle = tint(C.text, 0.12);
      for (const bar of bars) if (isExtendedHours(bar.raw)) {
        const x = scale.timeToCoordinate(bar.time);
        if (x != null) c.fillRect(x - width / 2, 0, width + 1, mediaSize.height);
      }
      c.restore();
    });
  }})}]};
}
function volumeLabelPrimitive(label) {
  return {paneViews: () => [{zOrder: () => 'top', renderer: () => ({draw(target) {
    target.useMediaCoordinateSpace(({context: c, mediaSize}) => {
      c.save(); c.font = '11px sans-serif'; c.fillStyle = C.text;
      c.fillText(label, 8, mediaSize.height * 0.82 + 12, Math.max(1, mediaSize.width - 16)); c.restore();
    });
  }})}]};
}
function drawSMA(chart, ctx, body, bars, tf) {
  for (const rule of (ctx.rules || []).filter(r => r.kind === 'sma')) {
    const points = positivePrice(rule.price) ? dailySMA(body?.bars, rule.window) : [];
    const data = tf === '1Day' ? points.map(({time, value}) => ({time, value})) : intradaySMA(points, bars, state.target.cls === 'crypto');
    if (!data.length) { state.ruleLabels.push(`${rule.title} · level unavailable${positivePrice(rule.price) && !body ? ' (daily history unavailable)' : ''}`); continue; }
    const sma = chart.addSeries(LWC().LineSeries, {color: C.text, lineWidth: 1, lineStyle: 2, title: rule.title,
      priceLineVisible: false, lastValueVisible: true, priceFormat: priceFormat(bars.at(-1).close), crosshairMarkerVisible: false});
    sma.setData(data);
    state.ruleLabels.push({color: C.text, text: `${rule.title} · ${tf === '1Day' ? 'daily bars' : 'prior-day daily bars'}${body.stale ? ' · STALE history' : ''}`});
  }
}

function paintEvidence() {
  const series = state.series.candles || state.series.line;
  if (!series) return;
  for (const line of state.priceLines) series.removePriceLine?.(line);
  state.priceLines = [];
  drawLines(series, referenceLines(state.target, state.ctx, state.side));
  const times = state.bars.map(bar => bar.time), ctx = state.ctx;
  const fills = (ctx.fills || []).map(fill => ({...fill, t: chartTime(fill.t), qty: Number(fill.qtyText)}));
  // At the fitted zoom a label is ~48 px wide; neighbouring bars inside that keep only a small arrow.
  const perBar = ($('chart-canvas')?.clientWidth || 800) / Math.max(1, times.length);
  const markers = state.target.kind === 'alpaca'
    ? tradeMarkers(fills, times, {labelExits: false, interval: state.barInterval, gap: Math.max(3, Math.ceil(48 / perBar))})
    : kalshiFillMarkers(fills, times, state.barInterval);
  if (state.markerSeries) state.markerSeries.setMarkers(markers);
  else if (LWC().createSeriesMarkers) state.markerSeries = LWC().createSeriesMarkers(series, markers);
}
// Redraw the facts column, keeping an open reasoning disclosure open and the focused one focused.
function repaintFacts() {
  const facts = $('chart-facts'), disclosures = [...(facts.querySelectorAll?.('[data-idea-reasoning]') || [])];
  const open = new Set(disclosures.filter(node => node.open).map(node => node.dataset.ideaReasoning));
  const focused = disclosures.find(node => node.querySelector('summary') === document.activeElement)?.dataset.ideaReasoning;
  facts.innerHTML = chartFactsMarkup(state.target, state.ctx);
  for (const node of facts.querySelectorAll?.('[data-idea-reasoning]') || []) {
    node.open = open.has(node.dataset.ideaReasoning);
    if (focused === node.dataset.ideaReasoning) node.querySelector('summary')?.focus({preventScroll: true});
  }
}
export async function hydrateChartEvidence(ctx, request) {
  let result;
  try { result = await ctx.loadEvidence(); }
  catch { result = {fills: [], open: [], fillsState: 'failed', ordersState: 'failed'}; }
  if (!state.open || request !== state.contextRequest || state.ctx !== ctx) return;
  Object.assign(ctx, result);
  repaintFacts();
  paintEvidence();
}
// The Desk view (#3316) loads beside the evidence; a late answer for a closed or replaced drawer is dropped.
export async function hydrateDeskView(ctx, request) {
  let view;
  try { view = await ctx.loadDeskView(); }
  catch (e) { view = {state: 'failed', error: String(e?.message || e).slice(0, 120)}; }
  if (!state.open || request !== state.contextRequest || state.ctx !== ctx) return;
  ctx.deskView = view;
  repaintFacts();
}
// "Rate this now" (#2941 step D): the click's state on the open Desk view (running, failed), repainted in place.
export function setDeskViewRate(rate) {
  const view = state.ctx?.deskView;
  if (!state.open || view?.state !== 'ok') return;
  view.rate = rate;
  repaintFacts();
}
export function retryDeskView() {
  const ctx = state.ctx;
  if (!state.open || !ctx?.loadDeskView) return;
  ctx.deskView = {state: 'loading'};
  repaintFacts();
  hydrateDeskView(ctx, state.contextRequest);
}

async function loadAlpaca(token) {
  const t = state.target, ctx = state.ctx, [, , limit] = ALPACA_TIMEFRAMES.find(([v]) => v === state.tf);
  const tf = state.tf, needsDaily = tf !== '1Day' && ctx.rules?.some(r => r.kind === 'sma' && positivePrice(r.price) && r.window);
  setStatus('<span class="skeleton-chart"></span>', 'loading');
  let body, daily;
  try {
    [body, daily] = await Promise.all([
      getJSON(`/api/bars?symbol=${encodeURIComponent(t.symbol)}&tf=${tf}&limit=${limit}`),
      needsDaily ? getJSON(`/api/bars?symbol=${encodeURIComponent(t.symbol)}&tf=1Day&limit=365`).catch(() => null) : null,
    ]);
  }
  catch (e) {
    if (token !== state.token) return;
    return setStatus(e.code === 'not_configured' ? '<b>Market data not configured here.</b> Candles need the Alpaca data keys (set in production; locally export them from .env.local).'
      : `<b>No chart data.</b> ${esc(e.message)}`, 'error');
  }
  if (token !== state.token) return;
  const bars = (body.bars || []).map(b => ({time: chartTime(b.t), open: b.o, high: b.h, low: b.l, close: b.c, volume: b.v, raw: b.t}));
  if (!bars.length) return setStatus('<b>No bars returned</b> for this symbol and timeframe.', 'error');
  setStatus('');
  destroyChart();
  const close = tf !== '1Day' ? plannedSession({nextSession: ctx.closeDecision}) : null;
  const session = plannedSession(ctx);
  const chart = state.chart = LWC().createChart($('chart-canvas'), baseOptions({localization: {priceFormatter: fmtPrice}}));
  const candles = chart.addSeries(LWC().CandlestickSeries, {upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down,
    priceFormat: priceFormat(bars.at(-1).close)});
  const volume = chart.addSeries(LWC().HistogramSeries, {priceScaleId: '', priceFormat: {type: 'volume'}, lastValueVisible: false, priceLineVisible: false});
  chart.priceScale('').applyOptions({scaleMargins: {top: 0.82, bottom: 0}});
  // Keep both marker labels above price/reference titles, including tiny-price
  // entry lines near the top of the scale on the narrow drawer.
  candles.priceScale().applyOptions({scaleMargins: {top: close && session ? 0.32 : close || session ? 0.18 : 0.08, bottom: 0.22}});
  candles.setData(bars);
  volume.setData(bars.map(b => ({time: b.time, value: b.volume, color: tint(b.close >= b.open ? C.up : C.down, 0.35)})));
  state.series = {candles, volume}; state.bars = bars;
  state.barInterval = {'5Min': 300, '15Min': 900, '1Hour': 3600, '4Hour': 14400, '1Day': 86400}[state.tf];
  drawSMA(chart, ctx, tf === '1Day' ? body : daily, bars, tf);
  const usIntraday = tf !== '1Day' && t.cls !== 'crypto';
  const iex = usIntraday && (body.feed_id === 'iex' || /\bIEX\b/i.test(body.feed || ''));
  if (usIntraday) candles.attachPrimitive(extendedHoursPrimitive(chart, bars));
  if (iex) volume.attachPrimitive(volumeLabelPrimitive('IEX volume (subset of the tape)'));
  paintEvidence();
  drawSessionMarker(chart, candles, close, bars.at(-1).time);
  drawSessionMarker(chart, candles, session && {...session, labelY: close ? 48 : 8}, bars.at(-1).time);
  chart.timeScale().fitContent();
  const last = bars[bars.length - 1];
  $('chart-legend').innerHTML = legendText(last);
  chart.subscribeCrosshairMove(p => { const b = p?.seriesData?.get(candles); $('chart-legend').innerHTML = legendText(b || state.bars[state.bars.length - 1]); });
  const held = headerQuote({position: ctx.position, now: Date.now(), crypto: t.symbol.includes('/')});
  if (held) {  // a held position's header starts on the broker mark; the first quote may keep it or replace it
    setQuote(held.price, held.text, false); $('chart-change').className = 'drawer-change ' + tone(held.pct);
  } else setQuote(last.close, 'Bar close');
  state.quoteCaption = held?.caption || '';
  state.historyCaption = `${body.feed || 'Feed unavailable'} · ${ALPACA_TIMEFRAMES.find(([v]) => v === tf)[1]} history snapshot (the last bar may be partial) · last bar starts ${observationTime(last.raw)} · history fetched ${observationTime(body.at)}${body.stale ? ' · STALE history (upstream error)' : ''}${iex ? ' · IEX volume (subset of the tape)' : ''}${usIntraday ? ' · shaded: pre/post-market bars (04:00–09:30 / 16:00–20:00 ET)' : ''}${needsDaily ? ` · SMA daily history: ${daily?.feed || 'feed unavailable'} · fetched ${observationTime(daily?.at)}${daily?.stale ? ' · STALE daily history' : ''}` : ''}`;
  $('chart-feed').textContent = [state.historyCaption, state.quoteCaption].filter(Boolean).join(' · ');
  state.timer = setInterval(() => { if (!document.hidden) liveTick(token); }, 5000);
}

async function liveTick(token) {
  const t = state.target;
  if (!state.open || token !== state.token || t?.kind !== 'alpaca' || !state.series.candles) return;
  const request = ++state.quoteRequest;
  const current = () => state.open && token === state.token && request === state.quoteRequest;
  let body;
  try { body = await getJSON(`/api/quotes?symbols=${encodeURIComponent(t.symbol)}`); }
  catch { if (current()) quoteUnavailable('Quote request failed'); return; }
  if (!current()) return;
  const q = body?.quotes?.[t.symbol];
  if (!finite(q?.price)) return quoteUnavailable('No usable quote returned');
  // A quote (or crypto midpoint) is not a traded OHLC bar. Keep the source
  // candles and volume unchanged, including across session/timeframe boundaries.
  const at = observationTime(q.at), stale = !!body.stale;
  const view = headerQuote({q, stale, position: state.ctx?.position, now: Date.now(), crypto: t.symbol.includes('/')});
  setQuote(view.price, view.text, view.live);
  $('chart-change').className = 'drawer-change' + (view.live ? ' ' + tone(view.pct) : '');
  state.quoteCaption = `quote observed ${at} · quote fetched ${observationTime(body.at)}${stale ? ' · STALE quote (upstream error)' : ''}${view.caption ? ` · ${view.caption}` : ''}`;
  $('chart-feed').textContent = `${state.historyCaption} · ${state.quoteCaption}`;
}

async function loadKalshi(token, refresh = false) {
  const t = state.target, ctx = state.ctx;
  if (!refresh) setStatus('<span class="skeleton-chart"></span>', 'loading');
  let body;
  try { body = await getJSON(`/api/kalshi/candles?ticker=${encodeURIComponent(t.ticker)}&days=${state.range}`); }
  catch (e) { if (token === state.token && !refresh) setStatus(`<b>No Kalshi data.</b> ${esc(e.message)}`, 'error'); return; }
  if (token !== state.token) return;
  ctx.market = body;
  $('chart-subtitle').textContent = [t.ticker, ctx.name ? null : body.title, ctx.name ? null : body.subtitle].filter(Boolean).join(' · ');
  $('chart-facts').innerHTML = chartFactsMarkup(t, ctx);
  const rows = kalshiSeries(body.candles, state.side);
  if (!rows.length) return refresh ? undefined : setStatus('<b>No trades or quotes yet</b> in this range.', 'error');
  if (refresh && state.series.line) {  // minute refresh: new data, same zoom
    const pts = rows.map(r => ({...r, time: chartTime(r.t)}));
    state.series.line.setData(pts.map(r => ({time: r.time, value: r.c})));
    state.series.bid.setData(pts.filter(r => finite(r.bid)).map(r => ({time: r.time, value: r.bid})));
    state.series.ask.setData(pts.filter(r => finite(r.ask)).map(r => ({time: r.time, value: r.ask})));
    state.series.volume.setData(pts.map(r => ({time: r.time, value: r.v})));
    state.bars = pts; state.barInterval = body.interval * 60;
    if (ctx.fillsState) paintEvidence();
    setQuote(pts[pts.length - 1].c, `${state.side.toUpperCase()} price = implied probability`);
    return;
  }
  setStatus('');
  destroyChart();
  const chart = state.chart = LWC().createChart($('chart-canvas'), baseOptions({localization: {priceFormatter: v => cents(v)}}));
  const fmt = {type: 'custom', formatter: v => cents(v), minMove: 0.001};
  const band = chart.addSeries(LWC().LineSeries, {color: tint(C.text, 0.35), lineWidth: 1, lineStyle: 2, priceFormat: fmt, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false});
  const bandHi = chart.addSeries(LWC().LineSeries, {color: tint(C.text, 0.35), lineWidth: 1, lineStyle: 2, priceFormat: fmt, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false});
  const line = chart.addSeries(LWC().AreaSeries, {lineColor: C.entry, topColor: tint(C.entry, 0.18), bottomColor: tint(C.entry, 0), lineWidth: 2, priceFormat: fmt, lineType: 1});
  const volume = chart.addSeries(LWC().HistogramSeries, {priceScaleId: '', priceFormat: {type: 'volume'}, color: tint(C.text, 0.25), lastValueVisible: false, priceLineVisible: false});
  chart.priceScale('').applyOptions({scaleMargins: {top: 0.85, bottom: 0}});
  line.priceScale().applyOptions({scaleMargins: {top: 0.08, bottom: 0.18}});
  const pts = rows.map(r => ({...r, time: chartTime(r.t)}));
  line.setData(pts.map(r => ({time: r.time, value: r.c})));
  band.setData(pts.filter(r => finite(r.bid)).map(r => ({time: r.time, value: r.bid})));
  bandHi.setData(pts.filter(r => finite(r.ask)).map(r => ({time: r.time, value: r.ask})));
  volume.setData(pts.map(r => ({time: r.time, value: r.v})));
  drawLines(line, referenceLines(t, ctx, state.side));
  // Our fills on this market: real demo fills first, simulated book fills marked "SIM".
  const fills = [...(ctx.fills || []).map(f => ({...f, t: chartTime(f.t)})), ...(ctx.demoFills || []).map(f => ({t: chartTime(Math.floor(Date.parse(f.at) / 1000)), side: f.action === 'sell' ? 'sell' : 'buy', text: `${String(f.side).toUpperCase()} ${f.count}@${cents(f.price)}`})),
    ...(ctx.bookOrders || []).filter(o => o.contracts > 0).map(o => ({t: chartTime(Math.floor(Date.parse(o.created_at) / 1000)), side: 'buy', text: `SIM ${String(o.side).toUpperCase()} ${o.contracts}@${cents(o.avg_price)}`}))]
    .filter(f => Number.isFinite(f.t));
  const markers = kalshiFillMarkers(fills, pts.map(r => r.time), body.interval * 60);
  if (LWC().createSeriesMarkers) state.markerSeries = LWC().createSeriesMarkers(line, markers);
  chart.timeScale().fitContent();
  state.series = {line, bid: band, ask: bandHi, volume}; state.bars = pts; state.barInterval = body.interval * 60;
  const last = pts[pts.length - 1];
  $('chart-legend').innerHTML = legendText({value: last.c}, true) + `<span>bid <b>${cents(last.bid)}</b></span><span>ask <b>${cents(last.ask)}</b></span>`;
  chart.subscribeCrosshairMove(p => { const v = p?.seriesData?.get(line); $('chart-legend').innerHTML = legendText(v || {value: last.c}, true); });
  setQuote(last.c, `${state.side.toUpperCase()} price = implied probability`);
  $('chart-feed').textContent = `Kalshi production market data, ${body.interval === 1 ? '1-minute' : body.interval === 60 ? 'hourly' : 'daily'} candles (mid when no trade) · times in Israel time${body.stale ? ' · STALE' : ''}`;
  state.timer = setInterval(() => { if (!document.hidden && token === state.token) loadKalshi(token, true); }, 60000);
}

function load() {
  if (sessionAccess.ended) return;
  const token = ++state.token;
  if (state.target.kind === 'strategy') { $('chart-toolbar').innerHTML = ''; return setStatus('', ''); }
  $('chart-toolbar').innerHTML = toolbar() + '<div class="chart-lines" id="chart-lines"></div>';
  mountSegments($('chart-toolbar'));
  if (!LWC()) return setStatus('<b>Chart library failed to load.</b> Reload the page.', 'error');
  clearInterval(state.timer);
  return state.target.kind === 'kalshi' ? loadKalshi(token) : loadAlpaca(token);
}

export function openChart(target, ctx = {}) {
  if (sessionAccess.ended || !target) return;
  const d = $('chart-drawer');
  state.opener = state.open ? state.opener : document.activeElement;
  if (ctx.loadDeskView) ctx.deskView = {state: 'loading'};
  state.target = target; state.ctx = ctx; state.lastPrice = null;
  const contextRequest = ++state.contextRequest;
  d.classList.toggle('drawer-info', target.kind === 'strategy');
  state.tf = target.kind === 'alpaca' ? (target.cls === 'crypto' || target.symbol.includes('/') ? '1Hour' : '1Day') : null;
  state.side = target.kind === 'kalshi' ? (ctx.position?.side || ctx.signal?.side || 'yes').toLowerCase() : 'yes';
  state.range = ctx.position?.close_at && Date.parse(ctx.position.close_at) - Date.now() < 2 * 86400000 ? '1' : '7';
  $('chart-venue').textContent = target.kind === 'strategy' ? 'Strategy' : target.kind === 'kalshi' ? 'Kalshi' : target.symbol.includes('/') ? 'Alpaca · crypto' : 'Alpaca · US equity';
  $('chart-title').textContent = target.kind === 'strategy' ? (ctx.what?.title || target.id) : target.kind === 'kalshi' ? (ctx.name || target.ticker) : target.symbol;
  $('chart-title').classList.toggle('is-name', target.kind === 'kalshi' && !!ctx.name && ctx.name !== target.ticker);
  $('chart-subtitle').textContent = target.kind === 'strategy' ? (ctx.subtitle || '') : target.kind === 'kalshi' ? target.ticker : heldBy(ctx.position);
  $('chart-price').textContent = '—'; $('chart-change').textContent = ''; $('chart-legend').innerHTML = ''; $('chart-feed').textContent = '';
  $('chart-facts').innerHTML = chartFactsMarkup(target, ctx);
  const stats = drawerStats(target, ctx);
  $('chart-stats').innerHTML = stats; $('chart-stats').hidden = !stats;
  destroyChart();
  d.hidden = false;
  void d.offsetWidth;  // commit the closed state so the slide-in transition runs
  d.classList.add('open');
  document.body.classList.add('drawer-open');
  state.open = true;
  $('chart-close').focus({preventScroll: true});
  load();
  if (ctx.loadEvidence) hydrateChartEvidence(ctx, contextRequest);
  if (ctx.loadDeskView) hydrateDeskView(ctx, contextRequest);
}

export function closeChart() {
  if (!state.open) return;
  const d = $('chart-drawer');
  state.open = false; state.token++; state.contextRequest++;
  destroyChart();
  d.classList.remove('open');
  document.body.classList.remove('drawer-open');
  const done = () => { if (!state.open) d.hidden = true; };
  if (reduced()) done(); else setTimeout(done, 200);
  state.opener?.focus?.({preventScroll: true});
}

export function initDrawer() {
  const d = $('chart-drawer');
  if (!d) return;
  d.addEventListener('click', e => {
    if (e.target.closest('[data-close]')) return closeChart();
    const b = e.target.closest('button[data-tf], button[data-range], button[data-side]');
    if (!b) return;
    if (b.dataset.tf) state.tf = b.dataset.tf;
    if (b.dataset.range) state.range = b.dataset.range;
    if (b.dataset.side) state.side = b.dataset.side;
    load();
  });
  document.addEventListener('keydown', e => {
    if (!state.open) return;
    if (e.key === 'Escape') { e.preventDefault(); closeChart(); }
    if (e.key === 'Tab') {  // keep focus inside the dialog
      const f = [...d.querySelectorAll('button, a[href]')].filter(x => !x.disabled && x.offsetParent);
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    }
  });
}

export const chartIsOpen = () => state.open;
