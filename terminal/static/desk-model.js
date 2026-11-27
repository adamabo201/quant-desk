// Desk (the home page; its rules are in docs/product/ui-spec.md): pure data helpers, no DOM, so node tests cover them.
// Everything here is computed from the served payloads: /api/desk, /api/pulse, /api/market_read, /api/system and the
// lists (/api/list?kind=activity|orders|kalshi_orders|fills). Nothing is written by a model; the AI analyst's own
// text is kept apart (`aiAnalyst`) and never feeds a fact.
import * as M from './v2-model.js';
import {knownAssetName} from './asset-identities.js';
import {positionIdea, ideaLevels, ideaExitAt} from './ai-position.js';
import {verdictWord} from './terms.js';

const {finite} = M;
const abs = Math.abs;
const positive = n => finite(n) && n > 0;
const norm = s => String(s || '').replace('/', '').toUpperCase();
// Account day P&L and the UTC crypto session share one recap window, even after Israel midnight.
export function tradingWindow(desk, now = M.NOW()) {
  const d=new Date(now); d.setUTCHours(0,10,0,0);
  if (+d > now) d.setUTCDate(d.getUTCDate()-1);
  const since=Date.parse(desk?.accounts?.alpaca_strategy?.day_parts?.since);
  const start=Number.isFinite(since) && since <= now ? Math.min(since,+d) : +d;
  const iso=new Date(start).toISOString(), day=new Date(start).toLocaleDateString('en-US',{weekday:'short',timeZone:'Asia/Jerusalem'});
  return {start,label:`since ${day} ${M.hmIL(iso)} IL`,title:`since ${new Date(start).toLocaleDateString('en-US',{weekday:'short',timeZone:'America/New_York'})} ${M.hmET(iso)}`};
}
export function outsideUSHours(now = M.NOW()) {
  const parts=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',weekday:'short',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(now)).map(p=>[p.type,p.value]));
  const minutes=+parts.hour*60 + +parts.minute;
  return ['Sat','Sun'].includes(parts.weekday) || minutes < 570 || minutes >= 960;
}
// The backend's non-null session_close exists only outside the actual NYSE session,
// including early closes and holidays. mark_hours alone is not a market-open flag.
const servedUSClose = (row, now = M.NOW()) => {
  const close=row?.session_close, session=previewBarDate(close?.session);
  const today=new Date(now).toLocaleDateString('en-CA',{timeZone:'America/New_York'});
  return row?.asset_class !== 'crypto' && positive(close?.price) && ['sip','iex'].includes(close?.basis)
    && session && session <= today ? close : null;
};
export const usSessionClosed = (desk, now = M.NOW()) => (desk?.accounts?.positions_index || []).some(row=>servedUSClose(row,now)) || outsideUSHours(now);
const signedPositionQty = row => finite(row?.qty) && ['long','short'].includes(row?.side) ? abs(row.qty)*(row.side === 'short' ? -1 : 1) : null;
const inWindow = (at,start,now) => Number.isFinite(Date.parse(at)) && Date.parse(at) >= start && Date.parse(at) <= now;

const sum = xs => xs.reduce((s, x) => s + x, 0);
const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
// "Mon 17:00 IL (10:00 ET)" where US hours matter, else "Sun 03:10".
// A time more than 6 days away carries its date ("Oct 5 18:16"), so a weekday is never ambiguous.
export const shortDate = v => { const d = new Date(/^\d{4}-\d\d-\d\d$/.test(v || '') ? v + 'T12:00:00Z' : v); return Number.isFinite(+d) ? d.toLocaleDateString('en-US', {month:'short', day:'numeric', timeZone:'Asia/Jerusalem'}) : 'date unknown'; };
export const whenAt = (v, now = M.NOW()) => { const t=Date.parse(v); if (Number.isFinite(t) && Math.abs(t-now) > 6*86400e3) return `${shortDate(v)} ${M.hmIL(v)}`; return M.displayTime ? M.displayTime(v,'equity',now).text.replace(/ IL$/, '') : M.whenIL(v,now); };
export const whenFull = (v, et = false) => { const w = whenAt(v); return et && w !== '—' ? `${w} IL (${M.hmET(v)})` : w; };
export const actionTime = n => n?.crypto && Number.isFinite(Date.parse(n.at)) ? `${whenAt(n.at)} IL (${new Date(n.at).toISOString().slice(11,16)} UTC)` : `${whenAt(n?.at)} IL${n?.et ? ` (${M.hmET(n.at)})` : ''}`;
// "… (why)" at the end of an activity message: the text and its reason, parentheses balanced.
export function splitWhy(msg) {
  const s = String(msg || '');
  if (!s.endsWith(')')) return [s, ''];
  let depth = 0;
  for (let i = s.length - 1; i >= 0; i--) {
    if (s[i] === ')') depth++;
    else if (s[i] === '(' && --depth === 0) return i > 0 && s[i - 1] === ' ' ? [s.slice(0, i - 1), s.slice(i + 1, -1)] : [s, ''];
  }
  return [s, ''];
}
// An API error line without its request dump: "… failed: insufficient_balance".
export const cleanError = msg => String(msg || '').replace(/:\s*[^:]*? (GET|POST|PUT|DELETE) \S+ -> (\d+): .*?"code":"(\w+)".*$/s, ': $3 (HTTP $2)');
const slug = s => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
export const posId = (venue, symbol) => `pos-${venue}-${slug(symbol)}`;

// ---------------------------------------------------------------- the blotter
// One group per paper or demo account that holds something. Demo perps (OKX, Bybit) are their own group, tagged
// "demo, not evidence", and never counted in the paper/demo total.
export const IN_TOTAL = new Set(['alpaca', 'kalshi']);
export const GROUPS = [
  {venue: 'alpaca', label: 'Alpaca paper'}, {venue: 'kalshi', label: 'Kalshi demo'}, {venue: 'okx', label: 'OKX demo'},
  {venue: 'bybit', label: 'Bybit demo'}, {venue: 'binance', label: 'Binance testnet'},
];
function accountSize(desk, venue) {
  const a = desk?.accounts || {};
  if (venue === 'alpaca') return a.alpaca_strategy?.equity ?? null;
  // Kalshi's account value is `equity_usd` (cash + positions, #107), as the header chip shows; cash only before #107.
  if (venue === 'kalshi') return a.kalshi_demo?.error ? null : M.balanceOf(a.kalshi_demo?.balance);
  if (venue === 'okx') return a.okx_demo?.equity ?? null;  // the USDT equity, never the play-money total
  if (venue === 'bybit') return a.bybit_demo?.equity ?? null;
  return null;
}
// Where the desk trades (owner, 2026-10-24: presence on every venue, prediction markets first): one entry per venue
// with an order path (`desk.venues`, role execute), its account size, how many positions it holds in the blotter and
// its orders in the last 24 h. An account that was not read says so; reference-only venues are left out.
export function venuePresence(desk, b) {
  return (desk?.venues || []).filter(v => v?.role === 'execute').map(v => {
    const g = GROUPS.find(x => x.venue === v.id), size = accountSize(desk, v.id);
    const open = (b?.rows || []).filter(r => r.venue === v.id && !r.referenceOnly).length;
    return {id: v.id, label: g?.label || `${v.name || v.id} ${v.env || ''}`.trim(), size: finite(size) ? size : null, open,
      orders: finite(v.orders_24h) ? v.orders_24h : null, fills: finite(v.fills_n) ? v.fills_n : null, demo: !IN_TOTAL.has(v.id)};
  });
}
// No activity alone never establishes reference-only ownership. This legacy Binance spot
// contract explicitly says there is no order path; newer servers may mark it reference-only.
export function referenceOnlyBinance(desk) {
  const a = desk?.accounts?.binance_testnet, v = desk?.venues?.find(v => v.id === 'binance');
  const noPath = v?.role === 'reference' || v?.reference_only === true || a?.reference_only === true
    || v?.readiness?.checks?.some(c => c.id === 'kill_switch' && /no production order path/i.test(c.detail || ''));
  return a?.env === 'testnet' && v?.env === 'testnet' && v.orders_24h === 0 && v.fills_n === 0
    && v.instruments?.length === 1 && v.instruments[0] === 'spot' && noPath
    && Array.isArray(a.positions) && a.positions.every(p => Array.isArray(p.owners) && !p.owners.length && !p.alpha);
}
export function deskExposure(desk) {
  if (!referenceOnlyBinance(desk) || !Array.isArray(desk?.book?.exposure)) return desk;
  const exposure = desk.book.exposure.map(e => {
    if (!Array.isArray(e.legs) || !e.legs.some(l => l.venue === 'binance')) return e;
    const legs = e.legs.filter(l => l.venue !== 'binance');
    return legs.length ? {...e, legs, net_usd: legs.every(l => finite(l.usd)) ? sum(legs.map(l => l.usd)) : null} : null;
  }).filter(Boolean);
  return {...desk, book: {...desk.book, exposure}};
}
export function exposureTotals(rows, size = null) {
  const complete = rows.length > 0 && rows.every(r => finite(r.value));
  const gross = complete ? sum(rows.map(r => abs(r.value))) : null;
  const net = complete ? sum(rows.map(r => r.side === 'short' ? -abs(r.value) : r.value)) : null;
  return {gross, net, grossPct: finite(gross) && finite(size) && size > 0 ? gross / size : null,
    netPct: finite(net) && finite(size) && size > 0 ? net / size : null};
}
const exposurePct = v => M.pct(v, abs(v) > 0 && abs(v) < 0.01 ? 1 : 0);
// The Desk's one line: a single figure when gross and net are one figure.
export const exposureLine = g => M.kUsd(g.gross) === M.kUsd(g.net) ? `${M.kUsd(g.net)}${finite(g.netPct) ? ` (${exposurePct(g.netPct)})` : ''}, all long` : exposureText(g);
export const exposureText = g => `Gross ${M.kUsd(g.gross)}${finite(g.grossPct) ? ` (${exposurePct(g.grossPct)})` : ''} · Net ${M.kUsd(g.net)}${finite(g.netPct) ? ` (${exposurePct(g.netPct)})` : ''}`;
// Signed distance: positive is room left, zero/negative is at/through the stop.
export const stopDistance = r => finite(r.stop) && r.stop > 0 && finite(r.mark) && r.mark > 0 && ['long', 'short'].includes(r.side)
  ? (r.side === 'short' ? r.stop - r.mark : r.mark - r.stop) / r.mark : null;
// A stop protects its own sleeve leg, which may oppose the account's net position.
export const stopSide = (stop, row) => ['long','short'].includes(stop?.side) ? stop.side : ['long','short'].includes(row?.side) ? row.side : null;
export const sleeveStopDistance = (stop, row, mark = row.stopPrice ?? row.mark) => stopDistance({...row, side:stopSide(stop,row), mark, stop:stop.level});
export const rowStopDistance = row => Array.isArray(row.stops) ? row.stops.filter(s => !s.blocked && finite(s.distance)).reduce((distance,s) => distance == null ? s.distance : Math.min(distance,s.distance),null) : stopDistance(row);
export function bookRiskProvenance(value) {
  if (!value) return {status:'unavailable', current:false, displayable:false, at:null};
  const status = value.error || value.status === 'failed' ? 'failed' : ['current','restored'].includes(value.status) ? value.status : value.restored ? 'restored' : 'unknown';
  return {status, current:status === 'current', displayable:status !== 'failed', at:value.ok_at || value.restored?.ok_at || (status === 'current' ? value.as_of : null) || null};
}
export const quoteAge = r => r.quoteAt && Number.isFinite(Date.parse(r.quoteAt))
  ? `quote ${M.ago(r.quoteAt)}${r.quoteStale ? ' · stale' : ''}` : r.quoteStale ? `stale quote · ${r.quoteReason || 'age unknown'}` : 'quote age unknown';
const previewBarDate = value => {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(value)) return null;
  const at=Date.parse(value+'T00:00:00Z');
  return Number.isFinite(at) && new Date(at).toISOString().slice(0,10) === value ? value : null;
};
const previewStopEvaluation = (sleeve, symbol) => {
  const records=sleeve.stop_eval;
  const matches=records && typeof records === 'object' && !Array.isArray(records) ? Object.entries(records).filter(([key]) => norm(key) === norm(symbol)) : [];
  const raw=matches.length === 1 ? matches[0][1] : null;
  const ev=raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
  return {level:finite(ev.level) && ev.level > 0 ? ev.level : null, close:finite(ev.close) && ev.close > 0 ? ev.close : null,
    data_through:previewBarDate(ev.data_through), complete:typeof ev.complete === 'boolean' ? ev.complete : null};
};
export function stoppedBySymbol(desk) {
  const out = new Map();
  if (!usablePlan(desk)) return out;
  for (const session of [desk.plan.value, desk.plan.value.crypto]) {
    if (!usableSession(session)) continue;
    for (const [id, sleeve] of Object.entries(session.sleeves || {})) for (const symbol of sleeve.stopped || []) {
      const prev = out.get(norm(symbol));
      const evaluations={...prev?.evaluations,[id]:previewStopEvaluation(sleeve,symbol)}, bars={...prev?.bars,[id]:session.bar};
      out.set(norm(symbol), {at: session.session_at || null, sleeves: [...new Set([...(prev?.sleeves || []), id])], evaluations, bars,
        rulePrices: {...prev?.rulePrices, [id]: Object.entries(sleeve.explain || {}).find(([key]) => norm(key) === norm(symbol))?.[1]?.close ?? null}, bar: session.bar,
        provisional:Object.entries(evaluations).some(([owner,ev]) => ev.complete === false || ev.complete == null && bars[owner]?.complete === false)});
    }
  }
  return out;
}
// The plan's orders keyed by symbol ("BTCUSD"), with the session they go out in.
const usableSession = session => !!session && !session.error && Array.isArray(session.orders);
const usablePlan = desk => !!desk?.plan?.value && !desk.plan.error && !desk.plan.value.error;
export function planProvenance(desk) {
  const job = desk?.plan, value = job?.value;
  const restored = value?.restored || job?.restored || null;
  return {restored, planAt: restored ? restored.ok_at || null : value?.computed_at || value?.at || job?.at || null,
    cryptoPending: usablePlan(desk) && !value.crypto && !!restored
      && [value?.restored?.dropped, job?.restored?.dropped].some(xs => Array.isArray(xs) && xs.includes('crypto'))};
}
export const restoredPlanNote = p => p?.restored ? `Restored preview from ${p.planAt ? `${M.whenIL(p.planAt)} IL` : 'unknown time'}${p.restored.source ? ` (saved build ${p.restored.source})` : ''}; not submitted orders or fills` : '';
export function plannedBySymbol(desk) {
  if (!usablePlan(desk)) return new Map();
  const v = desk?.plan?.value || {}, out = new Map(), {restored, planAt} = planProvenance(desk);
  for (const o of usableSession(v) ? v.orders : []) out.set(norm(o.symbol), {...o, at: v.session_at, session: 'us', provisional: etfProvisional(o, v), restored, planAt});
  for (const o of usableSession(v.crypto) ? v.crypto.orders : []) out.set(norm(o.symbol), {...o, at: v.crypto?.session_at || null, session: 'crypto', provisional: v.crypto?.bar?.complete === false, restored, planAt});
  return out;
}
export const distanceText = d => !finite(d) ? 'distance unknown' : Math.abs(d) < 0.001 ? `${(Math.abs(d) * 10000).toFixed(1)} bp` : M.pct(Math.abs(d));
export const stopTrigger = s => s.trigger === 'intraday' ? 'minute' : s.trigger === 'daily_close' ? 'close' : s.trigger === 'trader_pass' ? 'trader pass' : 'trigger unknown';
const ETF_RULES = new Set(['etf-sma-trend','etf-sma-trend-volmanaged','etf-tsmom-ls']);
export const etfProvisional = (o, v) => v?.bar?.complete === false && (o.drivers?.length ? o.drivers.some(d => ETF_RULES.has(d.sleeve) && finite(d.delta) && d.delta !== 0) : o.sleeves?.some(s => ETF_RULES.has(s.name)) === true);
export const orderText = (o, side = null) => `${side === 'short' && o.side === 'buy' ? 'buys back' : o.side} ${o.qty != null ? M.qty(+o.qty) : o.notional != null ? M.usd(+o.notional) : ''}${side === 'short' && o.side === 'buy' ? ' to cover' : ''}`.trim();
export function heldAgainst(desk, row) {
  return (desk?.alphas || []).filter(a => row.owners?.includes(a.id)).flatMap(a => (a.leanings || []).filter(l => {
    if (norm(l.symbol || l.asset) !== norm(row.symbol) || !['exit', 'flip'].includes(l.pending)) return false;
    if (finite(l.held_qty) && finite(l.planned_qty) && l.held_qty !== 0 && (l.planned_qty === 0 || l.held_qty*l.planned_qty < 0)) return true;
    const held = l.held_side || row.side;
    return held === 'long' && ['out', 'flat', 'short'].includes(l.signal) || held === 'short' && ['out', 'flat', 'long'].includes(l.signal);
  }).map(l => ({...l, sleeve: a.id})));
}
export function pendingText(row) {
  const ls = row.against || [], dates = [...new Set(ls.map(l => l.next_rebalance).filter(Boolean))];
  return `${ls.length === row.owners?.length && ls.length > 1 ? 'both strategies’ signals' : ls.map(l => M.shortName(l.sleeve)).join(' + ') + ' signal'} against holding; ${dates.length ? `exits ~${dates.map(shortDate).join(' / ')}${ls.some(l => !l.next_rebalance) ? ' · other timing unknown' : ''}` : 'exit timing unknown'}`;
}
// Per-sleeve stops are authoritative, including an explicit empty list. Legacy prices have no inferred trigger.
export function positionStops(raw, row) {
  if (Array.isArray(raw?.stops)) return raw.stops.filter(s => finite(s.level) && s.level > 0).map(s => ({...s, side:stopSide(s,row), distance:row.stopReference && finite(s.distance_pct_ref) ? s.distance_pct_ref : sleeveStopDistance(s,row)}));
  return finite(row.stop) ? [{level: row.stop, side:stopSide(null,row), sleeve: null, trigger: null, share_usd: null, blocked: false, distance: stopDistance(row)}] : [];
}
export function previewExit(row) {
  const n = row.next, stopped = row.stopped;
  if (!stopped) return '';
  if (!n?.side) return 'stop in preview · no exit order shown';
  const details=stopped.sleeves.map(id => {
    const ev=stopped.evaluations?.[id], complete=ev?.complete;
    const bar=`${complete === false ? 'partial bar' : complete === true ? 'complete bar' : 'bar (completion unknown)'} ${ev?.data_through ? shortDate(ev.data_through) : 'date unknown'}`;
    const evaluated=`evaluated stop ${finite(ev?.level) ? M.price(ev.level) : 'unknown'} · bar price ${finite(ev?.close) ? M.price(ev.close) : 'unknown'} · ${bar}`;
    const levels=row.stops.filter(s => s.sleeve === id && !s.blocked).map(s => {
      const rulePrice=stopped.rulePrices?.[id], price=row.quoteStale && positive(rulePrice) ? rulePrice : row.mark;
      const distance=sleeveStopDistance(s,row,price);
      return `${M.price(s.level)} (${row.quoteStale && positive(rulePrice) ? `rule price ${M.price(rulePrice)}` : row.quoteStale ? 'stale mark' : 'mark'} ${distanceText(distance)} ${distance == null ? '' : distance <= 0 ? 'through' : stopSide(s,row) === 'short' ? 'below' : 'above'})`;
    }).join(' / ') || 'unknown';
    return `${M.shortName(id)} preview stopped ${row.name}; ${evaluated}; in-force stop ${levels}`;
  }).join('; ');
  return `${details}${row.cls === 'crypto' ? '; daily bar final at 00:00 UTC' : ''}; preview only, execution unconfirmed`;
}
export function ruleStops(desk, row) {
  return (row.owners || []).filter(id => ETF_RULES.has(id)).map(id => {
    const l = (desk?.alphas || []).find(a => a.id === id)?.leanings?.find(l => norm(l.asset || l.symbol) === norm(row.symbol));
    const x = usablePlan(desk) ? Object.entries(desk.plan.value.sleeves?.[id]?.explain || {}).find(([key]) => norm(key) === norm(row.symbol))?.[1] : null;
    // `plain` is the same rule in words for the simple positions view (owner, 2026-10-14).
    const momentum = l?.momentum ?? x?.momentum;
    if (id === 'etf-tsmom-ls') return {sleeve:id, text:finite(momentum) ? `mom ${M.sPct(momentum)} · flips at 0` : 'momentum rule · level unavailable',
      plain:finite(momentum) ? `Flips at 0 momentum (now ${M.sPct(momentum)})` : 'Momentum rule'};
    if (l?.signal === 'out') { const when = l.pending_at && String(l.pending_at).includes('T') ? whenFull(l.pending_at,true) : l.next_rebalance ? '~' + shortDate(l.next_rebalance) : 'timing unknown';
      return {sleeve:id, text:`trend OUT · exits ${when}`, plain:`Trend turned down · exits ${when}`}; }
    const distance = l?.distance_pct ?? (finite(x?.close) && finite(x?.sma) && x.sma > 0 ? (x.close/x.sma-1) : null);
    const band = l?.band ?? (finite(x?.exit_below) && finite(x?.sma) && x.sma > 0 ? 1-x.exit_below/x.sma : null);
    const days = x?.sma_window || 150;
    return {sleeve:id, text:finite(distance) ? `${days}d ${M.sPct(distance)} · exit ${finite(band) ? M.sPct(-Math.abs(band)) : 'unavailable'}` : 'trend rule · level unavailable',
      plain:finite(distance) ? `Sells ${finite(band) ? `${M.pct(Math.abs(band))} ` : ''}below ${days}-day avg (now ${M.sPct(distance)})` : 'Trend rule'};
  });
}
export function dayBridge(account) {
  const d = account?.status === 'current' && !account.error ? account.day_parts : null;
  if (!d || ![d.total,d.etf_open,d.crypto_open,d.unattributed].every(finite)) return null;
  const split=finite(d.etf_session) && finite(d.etf_after_hours);
  // Probe legs (lab/trading/probe.py round trips, `tag: probe`) are cost checks, not positions: one count, never a list (#850).
  const rows=Array.isArray(d.closed_since) ? d.closed_since : [], probes=rows.filter(f=>f.tag === 'probe').length;
  const closed=rows.filter(f=>f.tag !== 'probe').map(f=>`${String(f.symbol || '').replace('/USD','').replace(/USD$/,'')} ${f.side || 'closed'} ${M.kUsd(f.usd)} ${M.hmIL(f.at)} IL`).join('; ');
  const probeNote=probes ? `${plural(probes,'test-order leg')} not listed (cost checks)` : '';
  return {...d, probes, text: `${split ? `Stocks/ETFs session ${M.sUsd(d.etf_session)} · AH ${M.sUsd(d.etf_after_hours)}` : `Stocks/ETFs ${M.sUsd(d.etf_open)}`} · crypto ${M.sUsd(d.crypto_open)}${finite(d.closed_realized) && d.closed_realized ? ` · closed ${M.sUsd(d.closed_realized)}` : ''} · unattributed ${M.sUsd(d.unattributed)}${closed ? ` · closed/cut since close: ${closed} (sale amounts, not P&L attribution${probeNote ? '; ' + probeNote : ''})` : probeNote ? ` · closed/cut since close: none; ${probeNote}` : ''}`};
}
export const killUsed = r => finite(r?.used) && r.used >= 0 ? r.used : null;
export function killReading(r) {
  const rule=killUsed(r), live=finite(r?.live?.used_est) && r.live.used_est >= 0 ? r.live.used_est : null;
  const estimated=live != null && (rule == null || live > rule), used=estimated ? live : rule;
  const value=estimated ? r.live.drawdown_est : r?.drawdown;
  const drawdown=finite(value) && value <= 0 ? value : null;
  const margin=estimated && finite(r.live.pp_left) ? r.live.pp_left : finite(drawdown) && finite(r?.kill) && r.kill < 0 ? drawdown-r.kill : null;
  return {used,estimated,drawdown:finite(drawdown) ? drawdown : null,margin,at:estimated ? r.live.at : r?.as_of,rule,live};
}
// One definition of "closest to its kill" for the Desk and Research (#2360): the sleeves with a kill rule and a reading,
// the most of its kill used first. A paused sleeve (`alphas[].paused`, the owner's pause in lab/trading/live.py SLEEVE_PAUSES)
// trades nothing, so it is left out of the ranking and listed in `paused` for the page to name.
export const isPaused = M.isPaused;
export function killRanking(desk) {
  const rule = (desk?.alphas || []).filter(a => a.risk?.kill_basis === 'rule' || a.risk?.kill_basis == null && finite(a.risk?.kill) && a.risk.kill < 0);
  const read = rule.map(a => ({...a, reading: killReading(a.risk)})).filter(a => a.reading.used != null).map(a => ({...a, used: a.reading.used, margin: a.reading.margin}));
  return {ranked: read.filter(a => !isPaused(a, desk)).sort((a, b) => b.used - a.used), paused: read.filter(a => isPaused(a, desk)), rule};
}
export function killText(reading, risk, {compact=false}={}) {
  if (!reading || reading.used == null) return 'Loss-limit use unknown';
  const lead=`${reading.estimated ? '≈' : ''}${M.pct(reading.used,0)} of ${finite(risk?.kill) ? M.pct(risk.kill,0)+' ' : ''}loss limit`;
  return compact ? lead : `${lead} · ${reading.estimated ? 'est. ' : ''}${finite(reading.drawdown) ? M.pct(reading.drawdown,1)+' drawdown' : 'drawdown unknown'} · ${finite(reading.margin) ? (Math.abs(reading.margin)*100).toFixed(1)+' pp '+(reading.margin >= 0 ? 'left' : 'through') : 'headroom unknown'}`;
}
// A stop decision is judged on one explicitly labelled price. The account mark still owns valuation.
export function stopDecisions(row, now = M.NOW()) {
  const midnight=new Date(now); midnight.setUTCHours(24,0,0,0);
  const hours=(+midnight-now)/3600e3;
  return (row.stops || []).filter(s=>!s.blocked).map(s=>{
    const bar=row.stopped?.evaluations?.[s.sleeve]?.close;
    const date=row.stopped?.evaluations?.[s.sleeve]?.data_through || s.ruleAt;
    const today=new Date(now).toISOString().slice(0,10);
    const usableBar=!row.previewRestored && !row.next?.restored && !s.ruleRestored && date === today;
    const preview=usableBar ? positive(bar) ? bar : positive(s.rulePrice) ? s.rulePrice : null : null;
    const price=row.stopReference ? row.stopPrice : row.quoteStale ? preview : row.stopPrice ?? row.mark;
    const basis=row.stopReference ? 'quote mid' : row.quoteStale ? preview != null ? 'preview bar price' : 'stale mark; fresh reference unavailable' : 'mark';
    const distance=positive(price) ? sleeveStopDistance(s,row,price) : null;
    const atr=finite(distance) && positive(row.atr) ? distance/row.atr : null;
    const o=row.next?.order, driver=o?.drivers?.find(d=>d.sleeve===s.sleeve);
    const driverExit=driver && finite(driver.held) && finite(driver.planned) && driver.held !== 0 && (driver.planned === 0 || driver.held*driver.planned < 0);
    const planned=!row.next?.past && !!o && (driver ? driverExit : row.stopped?.sleeves?.includes(s.sleeve) && o.side === (stopSide(s,row)==='short' ? 'buy' : 'sell'));
    const close=s.trigger === 'daily_close';
    const wait=s.trigger === 'trader_pass' && (row.usSessionClosed ?? outsideUSHours(now)) ? (Date.parse(row.usOpenAt)-now)/3600e3 : close ? hours : 1/60;
    const decidingHours=Number.isFinite(wait) && wait > 0 ? wait : null;
    const actionable=finite(distance) && (distance <= 0 && !planned || ['intraday','trader_pass'].includes(s.trigger) && atr != null && atr <= 1 || close && hours <= 2 && atr != null && atr > 0 && atr <= .25 && !planned);
    const dollars=finite(s.share_usd) ? Math.abs(s.share_usd) : row.owners?.length === 1 && finite(row.value) ? Math.abs(row.value) : 0;
    return {r:row,s,d:distance,atr,basis,planned,close,actionable,hours:decidingHours,
      score:actionable && decidingHours != null ? dollars / Math.max(.1,atr ?? (distance == null ? 1 : distance/.01)) / Math.max(1/60,decidingHours) : 0};
  });
}
// A position worth under a dollar with no owner is dust: nothing to decide, so it is no exception (#850).
const dust = r => finite(r.value) && Math.abs(r.value) < 1;
const sourceProblem = s => ['failed','error','failing','stale'].includes(s.status) || !!s.error && !['disabled','restored','running'].includes(s.status);
// Saved allocation targets and the next preview are different reads. Only an actual
// future order that removes the material discrepancy moves this warning into Next.
function positionTargetGap(row, now = M.NOW()) {
  if (row.flag !== 'GAP') return null;
  const target=row.sizeTarget, held=row.targetHeld, crypto=row.cls === 'crypto';
  const material=delta=>crypto ? target === 0 || Math.abs(delta/target) >= .25 : Math.abs(delta) >= 1;
  const delta=finite(target) && finite(held) ? target-held : null;
  if (delta != null && !material(delta)) return null;
  const next=row.next, o=next?.order;
  if (delta != null && o && !next.restored && !next.past && Date.parse(next.at) >= now && ['buy','sell'].includes(o.side)) {
    const amountOf=v=>(typeof v === 'number' || typeof v === 'string' && v.trim() !== '') && positive(+v) ? +v : null;
    const qty=amountOf(o.qty), notional=amountOf(o.notional);
    const amount=crypto ? notional ?? (qty != null && !row.quoteStale && positive(row.brokerMark) ? qty*row.brokerMark : null) : qty;
    const effect=amount == null ? null : amount*(o.side === 'buy' ? 1 : -1);
    if (effect != null && effect*delta > 0 && !material(delta-effect)) return null;
  }
  // Keep the served discrepancy, not its speculative reconciler/next-session prose.
  return String(row.review).split(':')[0];
}
export function warmup(desk, read, system, activity = [], now = M.NOW()) {
  const {restored, planAt} = planProvenance(desk), sources = system?.sources || [];
  const key = s => s.job || s.name;
  const records = new Map(sources.filter(s => s.restored || s.status === 'restored').map(s => [key(s), {source:s, restored:s.restored}]));
  for (const [job, saved, error] of [['preview', restored, desk?.plan?.error || desk?.plan?.value?.error],
    ['market_read', read?.restored, read?.error], ['intel', desk?.intel?.restored, desk?.intel?.error], ['brief', desk?.brief?.restored, desk?.brief?.error]]) {
    if (saved) records.set(job, {source:sources.find(s => key(s) === job), restored:saved, error});
  }
  if (!records.size) return null; // A restart alone says nothing about the current source reads.
  const states = [...records.values()].map(r => r.error || r.source?.error ? 'error' : r.source?.status || 'unknown');
  const degraded = ['error','failed','stale','missing','disabled','unknown'].find(status => states.includes(status))
    || (states.some(status => !['fresh','manual','running','restored'].includes(status)) ? 'unknown' : null);
  const warming = !degraded && states.includes('restored');
  const restart = (activity || []).filter(a => a.kind === 'system' && /^Bot started/.test(a.message || '') && Date.parse(a.at) <= now && now - Date.parse(a.at) < 5 * 60e3).sort((a,b) => Date.parse(b.at)-Date.parse(a.at))[0];
  const at = restart?.at || desk?.plan?.restored?.at || [...records.values()].find(r => r.source?.restored?.at)?.source.restored.at;
  const source = restart?.message?.match(/source (\w+)/)?.[1];
  const lead = warming ? `${restart ? 'Warming up after deploy' : 'Restored display data; warming up'}${source ? ` ${source}` : ''}${at ? ` at ${M.hmIL(at)} IL` : ''}`
    : `Restored display data; ${degraded === 'error' || degraded === 'failed' ? 'refresh failed' : degraded === 'stale' ? 'refresh stale' : degraded ? 'source status unknown' : 'source jobs have refreshed'}`;
  const saved = restored ? ` · plan from ${planAt ? `${M.hmIL(planAt)} IL` : 'unknown time'}${restored.source ? ` (saved build ${restored.source})` : ''}` : '';
  return lead + saved;
}
// When each open position was first opened: the ledger's open lots (Alpaca, Kalshi), else the first fill in the list.
function openedAt(desk, fills) {
  const out = new Map();
  const put = (k, t) => { if (t && (!out.has(k) || t < out.get(k))) out.set(k, t); };
  for (const l of desk?.ledger?.open || []) put(`${l.venue}|${norm(l.symbol)}`, l.opened_at);
  for (const f of fills || []) put(`${f.venue}|${norm(f.symbol)}`, f.at);
  return out;
}
// How a Kalshi demo bet leaves: a bet from a scanner that may not trade (SHADOW, or an earn-first scanner that is not
// promising) always settles, since the bot sells only through
// scanners allowed to trade (#107, lab/predmarkets/kalshi_trader.py exits); any other bet is held to settlement unless the demo
// bid beats model value + fee + 1¢. Read from the served alpha states and `settings`, never a hard-coded list.
export function kalshiExitRule(desk, owners) {
  const s = (owners || [])[0], a = s ? M.alphaOf(desk, s) : null, set = desk?.settings || {};
  const shadow = a?.state === 'SHADOW' || (!a && Array.isArray(set.earn_first) && set.earn_first.includes(s));
  return shadow ? `${M.shortName(s)} is tracked-only: its bets always settle, with no model exit` : 'Held to settlement unless the demo bid beats model value + fee + 1¢';
}
// An Alpaca holding's human name ("Invesco DB Commodity Index Tracking Fund", "Pepe"): the server's positions_index
// `name`, else the bundled identity's, else null (never the ticker standing in for a name).
export const assetNameOf = p => (typeof p?.assetName === 'string' && p.assetName.trim()) || (p?.cls === 'crypto' ? null : knownAssetName(p?.symbol));
export function blotter(desk, pulse = null, fills = null) {
  const all = M.allPositions(desk, pulse), plan = plannedBySymbol(desk), opened = openedAt(desk, fills);
  const stopped = stoppedBySymbol(desk), referenceOnly = referenceOnlyBinance(desk), sessionClosed=usSessionClosed(desk);
  const idx = new Map((desk?.accounts?.positions_index || []).map(p => [norm(p.symbol), p]));
  const v = desk?.plan?.value || {}, provenance = planProvenance(desk);
  const rows = all.map(p => {
    const size = accountSize(desk, p.venue);
    const r = {...p, key: `${p.venue}|${p.symbol}`, id: posId(p.venue, p.symbol), name: p.venue === 'alpaca' && p.cls === 'crypto' ? M.coinOf(p) || p.symbol : M.displayName(p), full: [p.venue === 'alpaca' ? assetNameOf(p) : p.name, p.symbol].filter(Boolean).join(' · '),
      assetName: p.venue === 'alpaca' ? assetNameOf(p) : null,
      strategy: M.ownerText(p), pct: finite(p.value) && finite(size) && size ? abs(p.value) / size : null, target: null, next: null, age: null};
    const raw = p.venue === 'alpaca' ? idx.get(norm(p.symbol)) : null;
    if (raw) {
      r.previewRestored=!!provenance.restored; r.usSessionClosed=sessionClosed;
      r.sizeTarget = raw.target; r.targetHeld = p.cls === 'crypto' ? raw.market_value : signedPositionQty(p);
      r.review = raw.review || null; r.stopState = raw.stop_state || null;
      if (Array.isArray(raw.stops)) r.stop = raw.stops.find(s => !s.blocked && finite(s.level))?.level ?? null;
      r.quoteAt = raw.stale_quote?.last_trade_at || raw.quote_at || raw.last_trade_at || null;
      r.quoteStale = !!raw.stale_quote; r.quoteReason = raw.stale_quote?.reason || null;
      r.brokerMark=r.mark; r.brokerValue=r.value; r.stopPrice=r.mark;
      const ref=raw.stop_ref, refAt=Date.parse(ref?.at);
      if (p.cls === 'crypto' && ref?.basis === 'quote_mid' && [null,'near','through'].includes(ref.state) && positive(ref.price) && Number.isFinite(refAt) && M.NOW()-refAt >= 0 && M.NOW()-refAt <= 5*60e3) {
        r.stopReference=ref; r.stopPrice=ref.price; r.stopState=ref.state || null;
      }
      const close=servedUSClose(raw);
      if (p.cls !== 'crypto' && sessionClosed && close) {
        r.sessionClose=close; r.extChange=raw.ext_change_usd; r.mark=close.price;
        const signedQty=signedPositionQty(r);
        r.value=finite(signedQty) ? signedQty*r.mark : null;
        // % eq stays the broker value's share (set above), the same value the Value column shows.
        r.day=finite(r.day) && finite(raw.ext_change_usd) ? r.day-raw.ext_change_usd : null;
        r.markAt=raw.mark_at || null;
      }

    }
    r.referenceOnly = p.venue === 'binance' && referenceOnly;
    if (r.referenceOnly) { r.orphan = false; r.strategy = 'reference only'; }
    // Flags the blotter shows on the row (and the briefing's Attention cites): no owner, or a gap to target.
    r.flag = r.orphan && !p.demo ? 'ORPHAN' : typeof raw?.review === 'string' && /^held |^(above|below) target/.test(raw.review) ? 'GAP' : null;
    // AI ideas carry their own stop and target as a percent of the fill price.
    // One matching booked idea must own the position alone, just as in the drawer.
    const idea = p.venue === 'alpaca' ? positionIdea(desk, p.symbol, p.owners, p.side, p.cls) : null;
    r.ideaVetoed = idea?.vetoed === true && idea.status !== 'closed';
    if (idea?.status === 'open') {
      const levels = ideaLevels(idea), at = ideaExitAt(idea);
      if (!finite(r.stop) && !Array.isArray(raw?.stops)) r.stop = levels.stop ?? null;
      r.ideaStop = idea.status === 'open' && finite(levels.stop) ? {sleeve:'ai-ideas', side:idea.side, level:levels.stop, stop_pct:idea.stop_pct, rule:`AI ${idea.stop_pct}%`, trigger:'trader_pass', share_usd:finite(r.value) ? Math.abs(r.value) : null, blocked:false} : null;
      r.target = levels.target ?? null;
      if (at) r.next = {text: r.side === 'short' ? `buys back ${M.qty(abs(r.qty))} to cover` : 'exit', horizon: true, at, why: `${idea.flatten_by ? 'Scheduled flatten' : `${idea.horizon_days}-day horizon`}, unless the stop or target fills first`};
    } else if (idea?.status === 'exiting') {
      r.next = {text:'exit in progress', why:'Saved AI idea is exiting; confirm the broker execution evidence'};
    }
    const o = p.venue === 'alpaca' || p.venue === 'okx' ? plan.get(norm(p.symbol).replace(/-USDT-SWAP$/, 'USD')) : null;
    r.stopped = p.venue === 'alpaca' ? stopped.get(norm(p.symbol)) || null : null;
    r.stops = positionStops(raw, r);
    if (r.ideaStop && !r.stops.some(s => s.sleeve === 'ai-ideas') && (Array.isArray(raw?.stops) || !finite(raw?.sl))) {
      if (!Array.isArray(raw?.stops)) r.stops = r.stops.filter(s => s.sleeve);
      r.stops.push({...r.ideaStop, distance:sleeveStopDistance(r.ideaStop,r)});
      if (!finite(r.stop)) r.stop = r.ideaStop.level;
    }
    r.usOpenAt=desk?.book?.risk?.horizons?.to_us_open?.at || null;
    r.atr = bookRiskProvenance(desk?.book?.risk).current ? desk?.book?.risk?.positions?.find(p => norm(p.symbol) === norm(r.symbol))?.atr_pct ?? null : null;
    r.rules = p.venue === 'alpaca' ? ruleStops(desk,r) : [];
    for (const stop of r.stops) {
      const session=p.cls === 'crypto' ? v.crypto : v;
      const rulePrice = r.stopped?.rulePrices?.[stop.sleeve] ?? (usablePlan(desk) && usableSession(session) ? Object.entries(session.sleeves?.[stop.sleeve]?.explain || {}).find(([key])=>norm(key)===norm(r.symbol))?.[1]?.close : null);
      if (r.quoteStale && positive(rulePrice)) { stop.rulePrice=rulePrice; stop.ruleDistance=sleeveStopDistance(stop,r,rulePrice); stop.ruleAt=session?.bar?.data_through || null; stop.ruleRestored=!!provenance.restored; }
    }
    r.stopBasis = r.stops.length === 1 ? stopTrigger(r.stops[0]) : 'per-sleeve stops';
    r.against = p.venue === 'alpaca' ? heldAgainst(desk, r) : [];
    r.trendExit = p.venue === 'alpaca' && !p.ownershipMissing && p.owners?.length && p.owners.every(o => ['etf-sma-trend', 'etf-tsmom-ls', 'etf-sma-trend-volmanaged'].includes(o));
    if (p.venue === 'alpaca' && o) r.next = {text: `${o.restored ? 'restored plan' : 'planned'} ${orderText(o, r.side)}`, at: o.at, why: o.why || '', provisional:o.provisional, side: o.side, order: o, restored:o.restored, planAt:o.planAt};
    else if ((p.venue === 'alpaca' && p.cls === 'crypto' || p.demo) && !r.next && provenance.cryptoPending) {
      r.next = {text:'crypto plan pending', at:null, pending:true, planPending:true, why:'The prior crypto session was dropped on restore; awaiting a fresh preview', ...provenance};
    }
    else if (p.venue === 'alpaca' && !r.next && (!usablePlan(desk) || !usableSession(p.cls === 'crypto' ? v.crypto : v))) {
      r.next = {text: 'plan unavailable', at: null, why: 'No usable session preview; the next action is unknown'};
    } else if (p.venue === 'alpaca' && !r.next) {
      const crypto = p.cls === 'crypto', at = crypto ? v.crypto?.session_at : v.session_at;
      r.next = {text: 'no order planned', at, why: `No order for ${p.symbol} at the ${crypto ? 'crypto' : 'US open'} session${raw?.review ? ` (${raw.review})` : ''}`};
    } else if (p.venue === 'kalshi') r.next = {text: 'settles', at: p.close_at, why: kalshiExitRule(desk, p.owners)};
    else if (p.demo && (!usablePlan(desk) || !usableSession(v.crypto))) r.next = {text: 'plan unavailable', at: null, why: 'No usable crypto preview; the next mirror action is unknown'};
    else if (p.demo) r.next = {text: 'mirror', at: v.crypto?.session_at, why: 'Re-sized to the crypto strategies\' coin weights after their session'};
    r.age = opened.get(`${p.venue}|${norm(p.symbol)}`) || null;
    r.stopDistance = rowStopDistance(r);
    r.exception = false; // Set after the past-preview guard, from decisions rather than schedules.
    r.basketOnly = p.venue === 'alpaca' && p.owners?.length === 1 && p.owners[0] === 'crypto-trend-basket';
    if (r.next?.order && r.stopped) {
      const o = r.next.order, qty = finite(+o.qty) && o.qty != null ? Math.abs(+o.qty) : null;
      const partial = qty != null && finite(r.qty) && qty < Math.abs(r.qty) && Math.abs(r.qty) > 0;
      // This is the net account order. Sleeve targets do not allocate its fills or prove retained sleeve quantities.
      r.next.text = `${o.restored ? 'restored plan' : 'planned'} net ${orderText(o, r.side)}${partial ? ` (${M.pct(qty / Math.abs(r.qty), 0)} of holding)` : ''}`;
      r.next.condition = previewExit(r);
    }
    if (r.against?.length && !r.next?.side && !r.next?.horizon) r.next = {...r.next, text: `${pendingText(r)}${r.next?.planPending ? ' · crypto plan pending' : ''}`, at: null, pending: true, why: r.against.map(l => `${l.sleeve}: held ${l.held_side} ${l.held_qty ?? ''}, signal ${l.signal}; ${l.next_rebalance_note || ''}`).join('; ')};
    if ((p.venue === 'alpaca' || p.demo) && !r.next?.horizon && Date.parse(r.next?.at) < M.NOW()) {
      r.next = {...r.next, past: true, text: `past preview${r.next.restored ? ' (restored)' : ''} · outcome unknown`, condition: null, why: `${r.next.text}; ${r.next.condition || ''}; ${r.next.why || ''}; session is in the past; execution outcome unknown`};
    }
    r.exception = !r.referenceOnly && (r.flag === 'ORPHAN' && !dust(r) || !!positionTargetGap(r) || stopDecisions(r).some(s=>s.actionable) || !r.basketOnly && r.quoteStale && r.next?.side && !r.next.past && !['limit','stop_limit'].includes(r.next.order?.type));
    if (r.referenceOnly) r.next = {text: 'reference only', at: null, why: 'Binance spot testnet: no order path; balances are separate from strategy holdings'};
    return r;
  });
  const groups = GROUPS.map(g => {
    const rs = rows.filter(r => r.venue === g.venue);
    if (!rs.length) return null;
    const known = k => rs.every(r => finite(r[k])) ? sum(rs.map(r => r[k])) : null;
    return {...g, ...exposureTotals(rs, accountSize(desk, g.venue)), id: `grp-${g.venue}`, rows: rs, demo: rs.some(r => r.demo), referenceOnly: rs.every(r => r.referenceOnly), size: accountSize(desk, g.venue),
      value: known('value'), day: known('day'), pnl: known('pnl'), label2: rs.find(r => r.demo)?.label || null};
  }).filter(Boolean);
  // The total covers the paper and demo money accounts only (Alpaca paper, Kalshi demo). Demo perps and the
  // pre-funded Binance testnet are shown, each with its own group, and never added in.
  for (const g of groups) g.inTotal = IN_TOTAL.has(g.venue) && !g.demo;
  return {rows, groups};
}

// A group header's figure from its rows: `value` is the sum when every row is known (else null); `partial` is the
// known rows' sum and count when only some are, so a header never hides figures its rows show, nor passes a part
// off as the whole.
export function rowsFigure(rows, k) {
  const known = rows.filter(r => finite(r[k]));
  const complete = rows.length > 0 && known.length === rows.length;
  return {value: complete ? sum(known.map(r => r[k])) : null,
    partial: !complete && known.length ? {value: sum(known.map(r => r[k])), known: known.length, n: rows.length} : null};
}
const rowsFigures = rows => {
  const value = rowsFigure(rows.map(r => ({value: portfolioValue(r)})), 'value'), day = rowsFigure(rows, 'day'), pnl = rowsFigure(rows, 'pnl');
  return {value: value.value, day: day.value, pnl: pnl.value, partial: {value: value.partial, day: day.partial, pnl: pnl.partial}};
};

// By strategy instead of venue: a position several strategies share shows under each with that strategy's part
// (M.positionsFor). Demo perps stay in their own group (never mixed into a strategy's money). A position whose owners
// are not served strategies (an orphan, e.g. owners ['unassigned']) is in the "No strategy" group, not a sleeve's.
export function blotterByStrategy(desk, pulse, b) {
  const byKey = new Map(b.rows.map(r => [r.key, r]));
  const ids = [...new Set(b.rows.filter(r => !r.demo && !r.referenceOnly && !r.orphan).flatMap(r => r.owners))];
  const groups = ids.map(id => {
    const rs = M.positionsFor(desk, id, pulse).filter(p => !p.demo).map(p => {
      const base=byKey.get(`${p.venue}|${p.symbol}`), signedQty=signedPositionQty(p), netQty=signedPositionQty(base);
      // positionsFor returns positive quantities with each sleeve's own side. Opposing legs
      // need a negative allocation of the net account's signed after-hours P&L.
      const share=finite(netQty) && netQty !== 0 && finite(signedQty) ? signedQty/netQty : null;
      return {...base,side:p.side,qty:p.qty,brokerValue:p.value,value:base?.sessionClose && finite(signedQty) ? signedQty*base.mark : p.value,pnl:p.pnl,
        day:base?.sessionClose ? finite(p.day) && finite(base.extChange) && finite(share) ? p.day-base.extChange*share : null : p.day,
        part:p.part,whole:p.whole,pct:p.part ? null : base?.pct};
    });
    const alpha = (desk?.alphas || []).find(a => a.id === id), money = alpha && Object.hasOwn(alpha, 'demo_usd') ? alpha : null;
    return {money, sleeve: !!alpha, killUsed:killReading(alpha?.risk).used, killReading:killReading(alpha?.risk), equity:accountSize(desk,'alpaca'), ...exposureTotals(rs), venue: null, id: `grp-${slug(id)}`, label: M.shortName(id), title: id, rows: rs, ...rowsFigures(rs)};
  });
  const orphans = b.rows.filter(r => !r.demo && !r.referenceOnly && !r.ownershipMissing && (r.orphan || !r.owners.length));
  if (orphans.length) groups.push({venue: null, id: 'grp-none', label: 'No strategy', rows: orphans, ...rowsFigures(orphans), orphan: true});
  const unknown = b.rows.filter(r => !r.demo && r.ownershipMissing);
  if (unknown.length) groups.push({venue: null, id: 'grp-unknown', label: 'Ownership unavailable', rows: unknown, ...rowsFigures(unknown)});
  return [...groups.sort((x, y) => abs(y.value || 0) - abs(x.value || 0)), ...b.groups.filter(g => g.demo || g.referenceOnly)];
}

// The portfolio table pairs the broker-served price/value with broker open P&L.
// Overnight session-close fields remain available for the separate day/risk context.
export const portfolioPrice = r => r.sessionClose ? r.brokerMark : r.mark;
export const portfolioValue = r => r.sessionClose ? r.brokerValue : r.value;
export const portfolioExposure = (rows, size = null) => exposureTotals(rows.map(r => ({...r, value:portfolioValue(r)})), size);

export const SORTS = {
  name: r => r.name, strategy: r => r.strategy, side: r => r.side, qty: r => r.qty, entry: r => r.avg, mark: portfolioPrice, value: r => finite(portfolioValue(r)) ? abs(portfolioValue(r)) : null,
  pct: r => r.pct, day: r => r.day, pnl: r => r.pnl, stop: rowStopDistance, target: r => r.target,
  age: r => r.age ? -Date.parse(r.age) : null, next: r => r.next?.at ? Date.parse(r.next.at) : null,
};
export function sortRows(rows, {key = 'value', dir = 'desc'} = {}) {
  const f = SORTS[key] || SORTS.value, s = dir === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) => {
    const x = f(a), y = f(b);
    if (x == null && y == null) return 0;
    if (x == null) return 1;
    if (y == null) return -1;
    return (typeof x === 'string' ? x.localeCompare(y) : x - y) * s;
  });
}

// Group order follows additive, comparable blotter metrics. Prices, quantities and
// percentages from different instruments/accounts are not summed into a broker score.
export function sortGroups(groups, {key = 'value', dir = 'desc'} = {}) {
  const metric = g => {
    if (key === 'name') return g.label;
    if (key === 'value') return portfolioExposure(g.rows).gross;
    if (key === 'pnl' || key === 'day') return finite(g[key]) ? g[key] : null;
    return null;
  };
  const sign = dir === 'asc' ? 1 : -1;
  return [...groups].sort((a, b) => {
    const x = metric(a), y = metric(b);
    if (x == null || y == null) return x == null && y == null ? a.label.localeCompare(b.label) : x == null ? 1 : -1;
    return (typeof x === 'string' ? x.localeCompare(y) : x - y) * sign || a.label.localeCompare(b.label);
  });
}

// ---------------------------------------------------------------- what the bot did today
// One item per event, newest first: {id, at, venue, who, text, why, detail, level: ''|'warn'|'error', demo}.
// Alpaca sessions combine submission reports with broker-observed fills, Kalshi demo orders come from the
// Kalshi order list (one line per scanner and hour), everything else from the activity log.
export function alpacaSessions(orders, now = M.NOW(), start = tradingWindow(null,now).start, accounts = {}) {
  return M.executionSessions(accounts,orders,now,start).map(r => {
    const filled = r.orders.filter(o => o.status === 'filled' || +o.filled_qty > 0);
    const usd = o => +o.filled_qty * +o.filled_avg_price;
    const buys = filled.filter(o => o.side === 'buy'), sells = filled.filter(o => o.side === 'sell');
    const dead = r.orders.filter(o => ['canceled', 'expired', 'rejected'].includes(o.status) && !(+o.filled_qty > 0));
    const base = s => String(s).replace('/USD', '');
    return {...r, sent: r.orders.length, buyUsd: sum(buys.map(usd)), sellUsd: sum(sells.map(usd)), buys, sells, dead,
      fills: filled.map(o => ({side: o.side, symbol: base(o.symbol), status:o.status, qty: +o.filled_qty, price: +o.filled_avg_price, usd: usd(o)})), deadSymbols: dead.map(o => base(o.symbol))};
  });
}
export function kalshiRuns(korders, now = M.NOW(), start = tradingWindow(null,now).start) {
  const today = (korders || []).filter(o => inWindow(o.at,start,now));
  const by = new Map();
  for (const o of today) {
    const hour = new Date(Date.parse(o.at)).toISOString().slice(0, 13);
    const k = `${o.scanner}|${hour}|${o.kind}`;
    (by.get(k) || by.set(k, []).get(k)).push(o);
  }
  return [...by.values()].map(os => {
    os.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
    const filled = os.filter(o => +o.filled > 0);
    return {at: os[0].at, last: os[os.length - 1].at, scanner: os[0].scanner, kind: os[0].kind, orders: os, filled, contracts: sum(filled.map(o => +o.filled))};
  });
}
// What happened to the Kalshi orders that did not fill, read from each order's own status: "cancelled after 3 min,
// filled 0/10" is a timeout, "cancelled: <reason>, filled 0/10" a stated reason, "resting …" still working.
export function unfilledSummary(orders) {
  const left = (orders || []).filter(o => !(+o.filled > 0));
  const mins = [], reasons = new Map(), other = new Map();
  let resting = 0;
  for (const o of left) {
    const s = String(o.status || ''), t = s.match(/^cancell?ed after (\d+) min/i), why = s.match(/^cancell?ed:\s*(.*?)(?:,\s*filled [\d./]+)?$/i);
    if (t) mins.push(+t[1]);
    else if (why) reasons.set(why[1], (reasons.get(why[1]) || 0) + 1);
    else if (/resting|open|pending/i.test(s)) resting++;
    else { const k = s.replace(/,\s*filled [\d./]+$/, '') || 'no status'; other.set(k, (other.get(k) || 0) + 1); }
  }
  const lo = Math.min(...mins), hi = Math.max(...mins);
  const parts = [mins.length && `${mins.length} cancelled unfilled after ${lo === hi ? lo : `${lo}–${hi}`} min`,
    ...[...reasons].map(([r, n]) => `${n} cancelled because ${r}`), resting && `${resting} still resting`, ...[...other].map(([k, n]) => `${n} ${k}`)].filter(Boolean);
  return {n: left.length, text: parts.join(', ')};
}
const SESSION_WHY = {crypto: "move the crypto trend strategies to their targets from the completed UTC daily bar", us_equity: "move the ETF strategies to their targets"};
// "US session 2026-09-28T10:00: sell 80 DBC, …; crypto session: 9 orders" -> {us: [...], crypto: 9}
function planParts(m) {
  const us = (m.match(/US session [^ ]*: ([^;]*)/) || [])[1] || '', crypto = +((m.match(/crypto session:\s*(\d+) orders?/) || [])[1] ?? NaN);
  return {us: /no orders/.test(us) ? [] : us.split(/,\s*/).filter(Boolean), crypto};
}
function planChange(prev, cur) {
  const a = planParts(cur);
  if (prev == null) return `US session ${a.us.length ? plural(a.us.length, 'order') : 'no orders'}, crypto session ${Number.isFinite(a.crypto) ? plural(a.crypto, 'order') : '—'}`;
  const b = planParts(prev), out = [];
  if (b.us.join() !== a.us.join()) { const add = a.us.filter(x => !b.us.includes(x)), gone = b.us.filter(x => !a.us.includes(x)); out.push(`US session ${b.us.length} → ${a.us.length} orders${add.length ? ` (+ ${add.slice(0, 3).join(', ')}${add.length > 3 ? ', …' : ''})` : ''}${gone.length && !add.length ? ` (− ${gone.slice(0, 3).join(', ')})` : ''}`); }
  if (b.crypto !== a.crypto) out.push(`crypto session ${Number.isFinite(b.crypto) ? b.crypto : '—'} → ${Number.isFinite(a.crypto) ? a.crypto : '—'} orders`);
  return out.join('; ') || null;
}
// lab/desk/intel.py logs these news categories with the held symbols. An unclassified
// alert can instead be a missed session or a valuation guard; keep it visible.
const HOLDINGS_NEWS_CATEGORIES = new Set(['news', 'halt', 'bankruptcy', 'M&A', 'FDA', 'guidance', 'earnings', 'offering', 'analyst', 'legal', 'management', 'capital return']);
const holdingsNews = a => a.kind === 'alert' && HOLDINGS_NEWS_CATEGORIES.has(a.data?.category)
  && (a.data?.venue || a.venue) === 'alpaca' && Array.isArray(a.data?.symbols)
  && a.data.symbols.some(s => typeof s === 'string' && s.trim());
export function timeline({desk = null, activity = null, orders = null, korders = null, system = null} = {}, now = M.NOW()) {
  const out = [], reconcileRuns = new Map();
  const idx = new Map((desk?.accounts?.positions_index || []).map(p => [norm(p.symbol), p]));
  // Current job failures have one primary home in Attention; the timeline contains recorded activity only.
  // Alpaca sessions.
  for (const s of alpacaSessions(orders, now, tradingWindow(desk,now).start, desk?.accounts)) {
    const owners = [...new Set(s.fills.concat(s.dead.map(o => ({symbol: String(o.symbol).replace('/USD', '')}))).flatMap(f => idx.get(norm(f.symbol + (s.cls === 'crypto' ? 'USD' : '')))?.owners || []))];
    const parts = [s.buys.length && `bought ${plural(s.buys.length, s.cls === 'crypto' ? 'coin' : 'symbol')} for ${M.usd(s.buyUsd)}`,
      s.sells.length && `sold ${s.sells.map(o => String(o.symbol).replace('/USD', '')).join(', ')} for ${M.usd(s.sellUsd)}`].filter(Boolean);
    out.push({id: `tl-alp-${slug(s.id)}`, at: s.at, venue: 'alpaca', who: owners.map(M.shortName).join(' + ') || 'strategy trader',
      text: `${s.kind === 'stop' ? 'Minute stop' : s.kind === 'reconcile' ? 'Reconciliation' : s.kind === 'unknown' ? 'Broker orders' : s.cls === 'crypto' ? 'Crypto rebalance' : 'US session'}: ${M.sessionOutcomeText(s)}${parts.length ? `: ${parts.join('; ')}` : ''}`,
      why: s.kind === 'stop' ? 'recorded stop order; separate from the scheduled session' : s.kind === 'reconcile' ? s.report ? 'reconciler run toward the strategies\' targets; separate from the scheduled sessions' : 'account reconciliation order' : s.kind === 'unknown' ? 'Scheduled session identity unavailable' : SESSION_WHY[s.cls] || 'session rebalance',
      full:M.sessionOutcomeBasis(s),
      detail: [...M.sessionOutcomeDetails(s),...s.fills.map(f => `${f.side === 'buy' ? 'B' : 'S'} ${f.symbol} ${M.usd(f.usd)} @ ${M.price(f.price)}${f.status !== 'filled' ? ` (partial fill; broker ${f.status || 'status unknown'})` : ''}`)],
      level: s.refused.length || s.unknown.length ? 'warn' : '', session: s});
    if (s.kind === 'reconcile' && s.report) reconcileRuns.set(s.id, out.at(-1));
    if (s.dead.length && ['stop','reconcile'].includes(s.kind)) out.push({id:`tl-alp-incomplete-${slug(s.at)}`,at:s.at,venue:'alpaca',who:'strategy trader',text:`${s.kind === 'stop' ? 'Stop' : 'Reconciliation'} orders ended without fills: ${s.dead.map(o=>`${o.symbol} ${o.status}`).join(', ')}`,why:'Broker order statuses; cancellation cause unavailable',level:'warn'});
    if (s.dead.length && ['session','unknown'].includes(s.kind)) out.push({id: `tl-alp-dead-${slug(s.id)}`, at:s.at, venue: 'alpaca', who: 'strategy trader',
      text: `Orders ended without fills: ${s.dead.map(o=>`${o.symbol} ${o.status}`).join(', ')}`, why: 'Broker order statuses; cancellation cause unavailable', level: 'warn'});
  }
  // Kalshi demo orders.
  if (korders) for (const r of kalshiRuns(korders, now, tradingWindow(desk,now).start)) {
    const one = r.orders.length === 1 ? r.orders[0] : null;
    const label = o => M.kalshiLabel(o.ticker, o.name);
    const text = one ? `${+one.filled > 0 ? 'Bought' : 'Bid for'} ${one.contracts} ${String(one.side).toUpperCase()} ${label(one)} @ ${M.cents(one.limit_price)}: ${one.status}`
      : `${plural(r.orders.length, 'order')} sent, ${r.filled.length} filled (${plural(r.contracts, 'contract')})${r.filled.length ? `: ${r.filled.map(o => `${String(o.side).toUpperCase()} ${label(o)} @ ${M.cents(o.avg_price ?? o.limit_price)}`).join('; ')}` : ''}`;
    const edges = r.orders.map(o => o.edge).filter(finite).map(e => e * 100);
    const un = unfilledSummary(r.orders);
    const why = one ? one.reason : [edges.length && `edge ${Math.min(...edges).toFixed(1)}–${Math.max(...edges).toFixed(1)}¢ after fee at the order`, un.text].filter(Boolean).join('; ');
    out.push({id: `tl-kal-${slug(r.scanner)}-${slug(r.at)}`, at: r.at, venue: 'kalshi', who: M.shortName(r.scanner), text, why, level: '', kalshi: {sent: r.orders.length, filled: r.filled.length, contracts: r.contracts, orders: r.orders},
      // A batch lists its filled orders first and at most 4 lines; the rest are one count (every order is on Execution).
      detail: one ? null : (() => {
        const ordered = [...r.filled, ...r.orders.filter(o => !r.filled.includes(o))];
        const lines = ordered.slice(0, 4).map(o => `${String(o.side).toUpperCase()} ${label(o)} ${M.cents(o.limit_price)} · ${o.status}`);
        return ordered.length > 4 ? [...lines, `+${ordered.length - 4} more unfilled (Execution)`] : lines;
      })()});
  }
  // The activity log: errors, the trader's own notes, perps, learning, alerts, restarts and plan changes.
  const acts = (activity || []).filter(a => inWindow(a.at,tradingWindow(desk,now).start,now)).sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  let lastPlan = null;
  const restarts = [], analystRuns = [];
  for (const a of acts) {
    const msg = String(a.message || '');
    // The desk analyst writes three rows per run (brief, ideas, reviews); one Operations row per run (#850).
    if (a.kind === 'learning' && /^Desk analyst (wrote|posted|reviewed)/.test(msg)) {
      const run = analystRuns.at(-1);
      if (run && Date.parse(a.at) - Date.parse(run.at(-1).at) <= 30*60e3) run.push(a); else analystRuns.push([a]);
      continue;
    }
    if (a.kind === 'trader' && /^(?:Trader:\s*)?in_line\s*$/i.test(msg)) continue;
    if (a.kind === 'scan' || a.kind === 'sim' || a.kind === 'ledger') continue;  // scans are counted on Alpha; the simulation is not an account
    if (a.kind === 'system' && /^Bot started/.test(msg)) { restarts.push(a); continue; }
    if (a.kind === 'plan' && /^New plan\./.test(msg)) {
      const m = msg.replace(/^New plan\.\s*/, ''), change = m !== lastPlan ? planChange(lastPlan, m) : null;
      if (change) out.push({id: `tl-plan-${a.id}`, at: a.at, venue: null, who: 'planner', text: `${lastPlan == null ? 'Plan' : 'Plan changed'}: ${change}`, why: 'recomputed from the latest prices and positions', level: '', full: m});
      lastPlan = m; continue;
    }
    // Typed crypto deltas and legacy plan notes are self-contained, not whole-plan snapshots.
    if (a.kind === 'plan' || a.kind === 'crypto_plan') {
      out.push({id:`tl-plan-${a.id}`,at:a.at,venue:null,who:'planner',text:msg,full:msg,level:''});
      continue;
    }
    if (a.kind === 'trade' && orders && /^crypto session: submitted|^open session: submitted/.test(msg)) continue;  // built from the order list
    // A reconciler's log row joins its report's session only by the exact run id (`data.run`); its order list becomes
    // that session's first detail line, so one reconcile run has one home. Unmatched rows stay as written.
    const reconciled = a.kind === 'trade' && reconcileRuns.get(a.data?.run), sent = reconciled && splitWhy(msg)[0].match(/^reconcile session: submitted \d+ orders?: (.+)$/)?.[1];
    if (sent) { if (!reconciled.loggedOrders) { reconciled.loggedOrders = sent; reconciled.detail = [`Attempted: ${M.clip(sent, 220)}`, ...reconciled.detail]; } continue; }
    if (a.kind === 'trade' && korders && /^Kalshi demo orders:/.test(msg)) continue;  // built from the Kalshi order list
    if (a.kind === 'trader' && orders && /^Cancelled \d+ orders? unfilled/.test(msg)) continue;
    const demo = /perps|OKX demo|Bybit demo/i.test(msg);
    const venue = /^Kalshi/.test(msg) ? 'kalshi' : /OKX/.test(msg) ? 'okx' : /Bybit/.test(msg) ? 'bybit' : a.venue === 'alpaca' ? 'alpaca' : null;
    const [raw, why] = a.kind === 'trade' ? splitWhy(msg) : a.kind === 'error' ? [cleanError(msg), ''] : [msg, ''];
    // The venue code sits beside the line, so "Perps (OKX demo): " and "Kalshi demo: " prefixes go.
    const text = raw.replace(/^(Perps \((OKX|Bybit) demo\)|Kalshi demo(?: perps \([^)]*\))?):\s*/, '').replace(/^./, c => c.toUpperCase());
    const news = holdingsNews(a);
    out.push({id: `tl-act-${a.id}`, at: a.at, venue, who: {error: 'error', trader: 'trader', learning: 'research', alert: 'alert', trade: demo ? 'perps overlay' : 'trader'}[a.kind] || a.kind,
      text: M.clip(text, 220), why: M.clip(why, 160), level: a.kind === 'error' ? 'error' : a.kind === 'alert' && !news ? 'warn' : '', alert: a.kind === 'alert', news, demo, full: msg});
  }
  for (const run of analystRuns) {
    const last = run.at(-1), msgs = run.map(a => String(a.message || ''));
    if (run.length === 1) { out.push({id: `tl-act-${last.id}`, at: last.at, venue: null, who: 'research', text: M.clip(msgs[0], 220), why: '', level: '', full: msgs[0]}); continue; }
    const parts = msgs.map(m => /^Desk analyst wrote/.test(m) ? 'brief' : /^Desk analyst posted (\d+) ideas?/.test(m) ? plural(+m.match(/posted (\d+)/)[1], 'idea')
      : plural([...m.split(';')[0].matchAll(/(\d+) [a-z]+/g)].reduce((n, x) => n + +x[1], 0), 'review'));
    out.push({id: `tl-act-${run[0].id}`, at: last.at, venue: null, who: 'research', text: `Desk analyst run: ${parts.join(' + ')}`, why: '', level: '', detail: msgs, full: msgs.join('\n')});
  }
  if (restarts.length) {
    const last = restarts[restarts.length - 1];
    out.push({id: 'tl-restarts', at: last.at, venue: null, who: 'deploy', text: `Bot restarted ${plural(restarts.length, 'time')} in this window (deploys); running ${String(last.message).match(/source (\w+)/)?.[1] || '—'}`,
      why: restarts.map(r => `${M.hmIL(r.at)} ${String(r.message).match(/source (\w+)/)?.[1] || ''}`).join(' · '), level: ''});
  }
  return out.sort((a, b) => (b.now ? 1 : 0) - (a.now ? 1 : 0) || Date.parse(b.at) - Date.parse(a.at));
}

// ---------------------------------------------------------------- what it will do next
export function nextActions(desk, pulse, b, now = M.NOW()) {
  const v = usablePlan(desk) ? desk.plan.value : {}, out = [], provenance = planProvenance(desk);
  const add = x => { if (Date.parse(x.at) >= now - 60e3) out.push(x); };
  const sleeves = os => [...new Set(os.flatMap(o => (o.sleeves || []).map(s => s.name)))].map(M.shortName).join(' + ');
  const base = s => String(s).replace('/USD', '');
  const summary = (os, session) => {
    const buys = os.filter(o => o.side === 'buy'), sells = os.filter(o => o.side === 'sell');
    const leg = o => o.notional != null ? `${base(o.symbol)} ${M.usd(+o.notional)}` : M.orderQtyUnit(o) === 'coins' ? M.sizeText(+o.qty, 'coins', o.symbol) : `${base(o.symbol)} ${M.sizeText(+o.qty, M.orderQtyUnit(o), o.symbol)}`;
    const dollars = o => {
      if (o.notional != null && finite(+o.notional)) return Math.abs(+o.notional);
      const row = b.rows.find(r => r.venue === 'alpaca' && norm(r.symbol) === norm(o.symbol));
      const explain = Object.values(session.sleeves || {}).map(s => Object.entries(s.explain || {}).find(([symbol]) => norm(symbol) === norm(o.symbol))?.[1]?.close).find(positive);
      const tokCand = (session.tokenized_gap?.orders || session.tokenized_gap?.candidates || []).find(x => norm(x.symbol) === norm(o.symbol));
      const fallbackMark = positive(o.mark) ? +o.mark : positive(tokCand?.mark ?? tokCand?.mark_price) ? +(tokCand.mark ?? tokCand.mark_price) : null;
      const price = positive(row?.brokerMark ?? row?.mark) ? row.brokerMark ?? row.mark : positive(explain) ? explain : fallbackMark;
      return o.qty != null && finite(+o.qty) && positive(price) ? Math.abs(+o.qty * price) : null;
    };
    const total = rows => rows.every(o => finite(dollars(o))) ? sum(rows.map(dollars)) : null;
    const stopped = new Set(Object.values(session.sleeves || {}).flatMap(s => s.stopped || []).map(norm));
    // #840: the served `drift` row (what the broker holds against the sleeves' targets) is no sleeve: a sell it makes,
    // with no stop or signal exit, is a trim to target, never an "other sell"
    const sleeveDrivers = o => (o.drivers || []).filter(d => d.sleeve !== 'drift');
    const stopN = sells.filter(o => stopped.has(norm(o.symbol))).length;
    const signal = o => !stopped.has(norm(o.symbol)) && (sleeveDrivers(o).some(d => finite(d.held) && finite(d.planned) && d.held !== 0 && (d.planned === 0 || d.held*d.planned < 0)) || b.rows.some(r => norm(r.symbol) === norm(o.symbol) && r.against?.length));
    const signalN = sells.filter(signal).length;
    const trimN = sells.filter(o => !stopped.has(norm(o.symbol)) && !signal(o) && (o.drivers || []).some(d => d.sleeve === 'drift' && finite(d.delta) && d.delta < 0)).length;
    const otherN = sells.length-stopN-signalN-trimN;
    const reason = [stopN && plural(stopN,'stop exit'), signalN && plural(signalN,'signal exit'), trimN && plural(trimN,'trim to target','trims to target'), otherN > 0 && plural(otherN,'other sell')].filter(Boolean).join(', ');
    const sellUsd=total(sells), buyUsd=total(buys);
    const covers=buys.filter(o=>o.position_effect === 'buy_to_cover' || o.drivers?.some(d=>d.held < 0 && d.delta > 0 && d.planned <= 0));
    const dollarsText = [sells.length && `sell ${finite(sellUsd) ? '≈' + M.kUsd(sellUsd) : 'value unknown'}${reason ? ` (${reason})` : ''}`, buys.length && `${covers.length === buys.length ? 'cover' : 'buy'} ${finite(buyUsd) ? (buys.some(o => o.qty != null) ? '≈' : '') + M.kUsd(buyUsd) : 'value unknown'}`].filter(Boolean).join(' · ');
    const one = os.length === 1 ? os[0] : os.find(o=>sleeveDrivers(o).some(d=>finite(d.held) && finite(d.planned) && d.held*d.planned < 0)) || null;
    const flip = one ? sleeveDrivers(one).find(d => finite(d.held) && finite(d.planned) && d.held*d.planned < 0) : null;
    const cover=one?.position_effect === 'buy_to_cover' || one?.side === 'buy' && one.drivers?.some(d=>d.held < 0 && d.delta > 0 && d.planned <= 0);
    const single = one ? `${base(one.symbol)} ${one.qty != null ? (one.side === 'sell' ? '−' : '+') + M.sizeText(+one.qty, M.orderQtyUnit(one), one.symbol) : ''} ${finite(dollars(one)) ? '≈' + M.kUsd(dollars(one)) : 'value unknown'}${cover ? ' to cover' : ''}${flip ? ` (${flip.sleeve === 'etf-tsmom-ls' ? 'momentum' : M.shortName(flip.sleeve)} flip)` : ''}` : null;
    const stale=os.some(o=>b.rows.some(r=>norm(r.symbol)===norm(o.symbol) && r.quoteStale));
    // Each order with the reason behind it, from its sleeve drivers: which sleeve moves and from what to what.
    const legReason = o => M.orderReason(o, {stopExit: stopped.has(norm(o.symbol))});
    const legs = os.map(o => ({side: o.side, symbol: base(o.symbol), amount: finite(dollars(o)) ? `≈${M.kUsd(dollars(o))}` : o.qty != null ? M.sizeText(+o.qty, M.orderQtyUnit(o), o.symbol) : null, reason: legReason(o), rejected: !!o.last_submit_error}));
    return {legs,buys,sells,sellUsd,buyUsd,dollarsText:dollarsText+(stale ? ' · stale broker marks included' : ''),single,text:[buys.length && `buy ${buys.map(leg).join(', ')}`, sells.length && `sell ${sells.map(leg).join(', ')}`].filter(Boolean).join('; ')};
  };
  const co = v.crypto?.orders || [];
  if (v.crypto?.session_at && usableSession(v.crypto)) {
    const s = summary(co, v.crypto), usdBuy = sum(s.buys.map(o => +o.notional || 0));
    add({id: 'nx-crypto', crypto:true, at: v.crypto.session_at, venue: 'alpaca', who: sleeves(co) || 'crypto strategies', kind: 'bot', plan: true, orderCount: co.length, provisional: v.crypto.bar?.complete === false, ...provenance,
      text: `Crypto rebalance${provenance.restored ? ' (restored)' : ''}: ${co.length ? `${plural(co.length, 'order')}${s.buys.length ? `, buys ${M.usd(usdBuy)}` : ''}` : 'no orders planned'}`, detail: s.dollarsText, quantities:s.text, sellUsd:s.sellUsd, buyUsd:s.buyUsd, single:s.single, legs:s.legs,
      brief: co.length ? `the crypto preview plans ${plural(co.length, 'order')} (${plural(s.buys.length, 'buy')} for ${M.usd(usdBuy)}, ${plural(s.sells.length, 'sell')})` : 'the crypto session has no orders planned',
      why: co.map(o => `${base(o.symbol)}: ${o.why || ''}`).join('\n')});
  }
  const uo = v.orders || [];
  if (v.session_at && usableSession(v)) {
    const s = summary(uo, v);
    add({id: 'nx-us', at: v.session_at, et: true, venue: 'alpaca', who: sleeves(uo) || 'ETF strategies', kind: 'bot', plan: true, orderCount: uo.length, provisional:uo.some(o => etfProvisional(o,v)), ...provenance,
      text: `US open session${provenance.restored ? ' (restored)' : ''}: ${uo.length ? `${plural(uo.length, 'order')} (${s.buys.length} buy, ${s.sells.length} sell)` : 'no orders planned'}`, detail: s.dollarsText, quantities:s.text, sellUsd:s.sellUsd, buyUsd:s.buyUsd, single:s.single, legs:s.legs,
      brief: uo.length ? `the US preview plans ${plural(uo.length, 'ETF order')} (${plural(s.buys.length, 'buy')}, ${plural(s.sells.length, 'sell')})` : 'the US open session has no orders planned',
      why: uo.map(o => `${o.symbol}: ${o.why || ''}`).join('\n')});
  }
  // Perps mirror follows the crypto session (demo, not evidence).
  if (b.groups.some(g => g.venue === 'okx') && usableSession(v.crypto) && v.crypto?.session_at) add({id: 'nx-okx', at: new Date(Date.parse(v.crypto.session_at) + 60e3).toISOString(), venue: 'okx', who: 'perps overlay', kind: 'bot', demo: true, ...provenance,
    text: `OKX demo perps mirror crypto strategy weights${provenance.restored ? ' (restored preview)' : ''}`, why: 'labelled second venue for the live crypto strategies'});
  if (provenance.cryptoPending) out.push({id:'nx-crypto-pending', at:null, venue:'alpaca', who:'crypto strategies', kind:'bot', plan:true, pending:true, orderCount:null, ...provenance,
    text:'Crypto plan pending', brief:'the crypto plan is pending a fresh preview', detail:'Prior crypto session dropped on restore; awaiting a fresh preview'});
  for (const r of b.rows) {
    if (r.venue === 'kalshi' && r.close_at) add({id: `nx-${r.id}`, at: r.close_at, venue: 'kalshi', who: r.strategy, kind: 'bot', text: `Settles: ${r.qty} ${String(r.side).toUpperCase()} ${r.name}`, why: r.next?.why || 'held to settlement', ref: r.id});
    if (r.next?.horizon) add({id: `nx-${r.id}`, at: r.next.at, venue: 'alpaca', who: r.strategy, kind: 'bot', text: `${r.symbol} idea reaches its horizon: ${r.side === 'short' ? 'buys back to cover' : 'sells'} unless the stop ${M.price(r.stop)} or target ${M.price(r.target)} fills first`, why: r.next.why, ref: r.id});
  }
  for (const n of pulse?.now?.next || []) {
    if (n.kind !== 'macro') continue;  // built above from the plan
    add({id: `nx-${slug(n.what)}`, at: n.at, venue: null, who: n.kind === 'macro' ? 'macro' : 'bot', kind: n.kind, text: n.what, why: ''});
  }
  // Keep the complete schedule for KPI selection; calendar rows must never conceal a session with orders.
  return out.sort((a, b) => (a.pending ? Infinity : Date.parse(a.at)) - (b.pending ? Infinity : Date.parse(b.at)));
}

// The equity the user's allocation caps leave uninvested (``plan.value.limits.cash_share``), or null below 0.5%.
export function capCash(desk) {
  const c = desk?.plan?.value?.limits?.cash_share;
  return c && Number.isFinite(+c.share) && +c.share >= 0.005 ? {share: +c.share, reason: c.reason || null} : null;
}

// One canonical exception record per position, sleeve target gap, kill, or failed source.
// Routine schedules, stale marks without market orders, and restored/running jobs stay outside this set.
export function riskEntries(desk, b, system, tl = [], now = M.NOW()) {
  const entries=[], closeGroups=new Map(), gapSymbols=new Set();
  const agedTargets=Object.values(desk?.accounts?.sleeves || {}).flatMap(s=>Array.isArray(s?.unfilled) ? s.unfilled : []).filter(x=>finite(x.sessions_unfilled) && x.sessions_unfilled > 1);
  const staleOrder=r=>r.quoteStale && r.next?.side && !r.next.past && !['limit','stop_limit'].includes(r.next.order?.type);
  for (const r of b.rows.filter(r=>!r.referenceOnly && !r.demo)) {
    const decisions=stopDecisions(r,now), reasons=[], facts=[];
    for (const x of decisions.filter(x=>x.close && x.s.sleeve)) {
      const group=closeGroups.get(x.s.sleeve) || closeGroups.set(x.s.sleeve,[]).get(x.s.sleeve); group.push(x);
    }
    const best=decisions.filter(x=>!x.close && x.actionable).sort((a,b)=>b.score-a.score)[0];
    if (best) facts.push({kind:'stop',sleeve:best.s.sleeve ? M.shortName(best.s.sleeve) : null,distance:best.d,atr:best.atr,trigger:best.s.trigger,level:best.s.level,price:M.price(best.s.level),basis:best.basis});
    if (best) reasons.push(`${best.s.sleeve ? M.shortName(best.s.sleeve) : 'unattributed'} ${best.atr != null ? Math.abs(best.atr).toFixed(1)+' daily ranges' : distanceText(best.d)} ${best.d <= 0 ? 'through' : 'to'} ${stopTrigger(best.s)} stop · ${best.basis}`);
    if (staleOrder(r) && !decisions.some(x=>x.close && x.s.sleeve)) { reasons.push('stale mark behind planned market order'); facts.push({kind:'stale'}); }
    if (r.flag === 'ORPHAN' && !dust(r)) { reasons.push('no strategy owner'); facts.push({kind:'orphan'}); }
    const gap=positionTargetGap(r,now);
    if (gap) {
      const ages=agedTargets.filter(x=>norm(x.symbol)===norm(r.symbol)).map(x=>x.sessions_unfilled);
      // The gap row answers whether an order comes: the next planned order either leaves the gap or there is none (#850).
      const order=r.next?.side && !r.next.past && Number.isFinite(Date.parse(r.next.at)) && Date.parse(r.next.at) >= now ? `planned ${r.next.side} ${actionTime({at:r.next.at,crypto:r.cls === 'crypto',et:r.cls !== 'crypto'})} leaves the gap` : 'no order planned';
      reasons.push(`${gap} · ${ages.length ? `target unfilled for ${Math.max(...ages)} sessions` : 'gap age unknown'} · ${order}`);
      facts.push({kind:'gap',gap,sessions:ages.length ? Math.max(...ages) : null,planned:order.startsWith('planned') ? order.replace(' leaves the gap','') : null});
      gapSymbols.add(norm(r.symbol));
    }
    if (reasons.length) entries.push({key:'position:'+r.key,id:r.id,position:r.key,name:r.name,facts,short:`${r.name}: ${reasons[0]}`,score:best?.score || 0,text:`${r.name}: ${reasons.join(' · ')}`});
  }
  for (const [id,rows] of closeGroups) {
    const actionable=rows.filter(x=>x.actionable), stale=rows.filter(x=>staleOrder(x.r));
    if (!actionable.length && !stale.length) continue;
    const through=rows.filter(x=>x.d != null && x.d <= 0), planned=rows.filter(x=>x.planned), missing=rows.filter(x=>x.r.quoteStale && !x.r.stopReference && x.d == null);
    const unplanned=through.filter(x=>!x.planned), at=planned.find(x=>x.r.next?.at)?.r.next.at;
    const amount=through.every(x=>finite(x.s.share_usd)) ? sum(through.map(x=>abs(x.s.share_usd))) : null;
    const freshBasis=rows.some(x=>x.r.stopReference) ? 'quote mid where served' : rows.some(x=>x.r.quoteStale && x.d != null) ? 'preview bar prices for stale marks' : null;
    const parts=[`${through.length} of ${rows.length} through close stops${finite(amount) ? ' ('+M.kUsd(amount)+')' : ''}`,
      planned.length && `${planned.length} exits ${at ? actionTime({at,crypto:rows[0].r.cls==='crypto'}) : 'timing unknown'}`,
      unplanned.length && `${unplanned.map(x=>x.r.name).join(', ')} no planned exit`,
      actionable.some(x=>x.d > 0) && `${actionable.filter(x=>x.d > 0).map(x=>x.r.name).join(', ')} within 0.25 daily ranges of the close stop`,
      stale.length && `${stale.length} stale marks behind market orders`, missing.length && `${missing.map(x=>x.r.name).join(', ')} fresh reference unavailable`,rows.some(x=>x.r.quoteStale && !x.planned) && rows.filter(x=>x.r.quoteStale && !x.planned).map(x=>`${x.r.name} stale ${x.r.quoteAt ? M.age(x.r.quoteAt) : 'age unknown'}`).join(', '),freshBasis].filter(Boolean);
    const nearNames=actionable.filter(x=>x.d > 0).map(x=>x.r.name), noExit=unplanned.map(x=>x.r.name);
    entries.push({key:'close:'+id,id:M.routeFor('alpha',id),score:sum(actionable.map(x=>x.score)),name:M.shortName(id),facts:[{kind:'close',through:through.length,total:rows.length,planned:planned.length,at:at ? actionTime({at,crypto:rows[0].r.cls==='crypto'}) : null,nearNames,noExit,stale:stale.length}],text:`${M.shortName(id)}: ${parts.join(' · ')}`});
  }
  for (const a of desk?.alphas || []) {
    if (a.risk?.kill_basis !== 'rule' && !(a.risk?.kill_basis == null && finite(a.risk?.kill) && a.risk.kill < 0)) continue;
    const reading=killReading(a.risk);
    if (!(reading.used >= .5)) continue;
    entries.push({key:'kill:'+a.id,id:M.routeFor('alpha',a.id),score:Math.abs(a.gross_usd || a.exposure_usd || 0)*reading.used,name:M.shortName(a.id),facts:[{kind:'kill',used:reading.used,margin:reading.margin,kill:a.risk.kill,estimated:reading.estimated}],text:`${M.shortName(a.id)}: ${killText(reading,a.risk)}`});
  }
  for (const [id,s] of Object.entries(desk?.accounts?.sleeves || {})) if (Array.isArray(s?.unfilled)) {
    // A present target gap alone is routine; require a recorded age greater than one session.
    const old=s.unfilled.filter(x=>finite(x.sessions_unfilled) && x.sessions_unfilled > 1 && !gapSymbols.has(norm(x.symbol)));
    if (!old.length) continue;
    const amount=old.every(x=>finite(x.target)) ? sum(old.map(x=>abs(x.target))) : null;
    entries.push({key:'unfilled:'+id,id:M.routeFor('alpha',id),score:0,name:M.shortName(id),facts:[{kind:'unfilled',symbols:old.map(x=>String(x.symbol).replace('/USD','')),n:old.length}],text:`${M.shortName(id)}: ${plural(old.length,'target')} unfilled for more than one session (${s.unit === 'usd' ? M.usd(amount) : 'dollar value unavailable'}): ${old.map(x=>String(x.symbol).replace('/USD','')).join(', ')}`});
  }
  for (const job of system?.sources || []) if (sourceProblem(job)) entries.push({key:'job:'+(job.job || job.name),id:'#system',score:0,name:job.name || job.job,facts:[{kind:'job',error:cleanError(job.error || 'job '+job.status)}],text:`${job.name || job.job}: ${cleanError(job.error || 'job '+job.status)}`});
  for (const [id,account] of Object.entries(desk?.accounts || {})) if ((account?.error || account?.status === 'failed') && !entries.some(e=>e.key.startsWith('job:') && e.text.includes(id))) entries.push({key:'account:'+id,id:'#system',score:0,name:id,facts:[{kind:'account',error:cleanError(account.error || 'failed')}],text:`${id}: account read failed (${cleanError(account.error || 'failed')})`});
  return entries.sort((a,b)=>b.score-a.score || a.key.localeCompare(b.key));
}
// The crisis replays (lab/desk/risk.py replay: four real crisis days on today's positions): the one that costs the most.
// A replay with a missing bar has no total; its covered part reads "on N% covered". Null when none is served.
export function worstReplay(replays) {
  const rows = (Array.isArray(replays) ? replays : []).map(r => ({r, v: finite(r?.pnl_usd) ? r.pnl_usd : finite(r?.covered_pnl_usd) ? r.covered_pnl_usd : null})).filter(x => x.v != null);
  if (!rows.length) return null;
  const {r, v} = rows.reduce((a, b) => b.v < a.v ? b : a);
  const partial = !finite(r.pnl_usd);
  const text = `Worst replay: ${r.name} ${M.kUsd(Math.round(v))}${partial ? ` on ${finite(r.covered_share) ? M.pct(r.covered_share, 0) : 'part'} covered` : ''}`;
  // Whole signed dollars in the breakdown: a gain reads "+$86", never "$86.00" beside "−$1,886".
  const signed = x => finite(x) ? `${Math.round(x) > 0 ? '+' : ''}${M.kUsd(Math.round(x)).replace(/\.00$/, '')}` : 'unavailable';
  const title = [`${r.name} (${r.date}) on today's positions`, ...(r.by_class || []).map(c => `${c.asset_class}: ${signed(c.pnl_usd)}`),
    ...(r.uncovered?.length ? [`no bar that day: ${r.uncovered.join(', ')}`] : [])].join('\n');
  return {text, title, partial};
}
export const KILL_NEWS = 0.25;
export const NO_ANSWER = 'Execution preview and risk estimates unavailable';
// Each next session says what it trades: one order with its reason ("PEPE −64.7M ≈$291 (no sleeve owns it)"), more as
// their symbols and values ("buy BIL ≈$22.4k, SPY ≈$760").
export function nextWhat(n) {
  const legs = n.legs || [], one = legs.length === 1 ? legs[0] : null;
  if (n.single) return one && !/\(/.test(n.single) && !['rebalance'].includes(one.reason) ? `${n.single} (${one.reason})` : n.single;
  if (legs.length) {
    const side = legs.every(l => l.side === legs[0].side) ? `${legs[0].side} ` : '';
    return side + legs.slice(0, 2).map(l => `${side ? '' : l.side + ' '}${l.symbol}${l.amount ? ' ' + l.amount : ''}`).join(', ') + (legs.length > 2 ? ` +${legs.length - 2} more` : '');
  }
  return finite(n.sellUsd) && n.sellUsd > 0 ? 'sell ≈'+M.kUsd(n.sellUsd) : n.orderCount+' planned';
}
export function deskAnswer(k, attention = []) {
  const clauses=[];
  // Portfolio daily P&L has one primary card; this line summarizes actions and risk only.
  // "BTC/ETH trend: 30% of −25% kill used · Next Sat 03:10 IL: PEPE −13.8M ≈$68 (provisional)" (≈ marks an estimate)
  // The kill leads only once it is news: a quarter of it used, or unknown; below that the line opens on the next action.
  if (k?.risk && !(finite(k.risk.reading.used) && k.risk.reading.used < KILL_NEWS)) clauses.push(`${M.shortName(k.risk.id)}: ${killText(k.risk.reading,k.risk.risk,{compact:true})}${k.risk.reading.used == null ? '' : ' used'}`);
  for (const [i, n] of [k?.next,...(k?.following || [])].filter(Boolean).slice(0,2).entries()) clauses.push(`${i ? 'then' : 'Next'} ${whenAt(n.at)} IL: ${nextWhat(n)}${n.provisional ? ' (provisional)' : ''}${n.restored ? ' (restored)' : ''}`);
  return clauses.join(' · ') || NO_ANSWER;
}

// A recorded failure in words: "Brief failed: TypeError: unsupported format string …" reads "Brief failed (TypeError)";
// the full message stays on the timeline row the sentence cites.
export const errorGist = text => {
  const t = String(text ?? '').replace(/\s*\(repeated \d+× since last reported\)$/, '');
  const m = t.match(/^(.*? failed): ([A-Z]\w*(?:Error|Exception)): /);
  return m ? `${m[1]} (${m[2]})` : t;
};

// ---------------------------------------------------------------- the briefing
// 4–7 sentences, each built from the payload with its numbers and citations. A citation is {n, id, label}: `id` is
// the element that proves the sentence (a blotter group or row, a timeline item, a next item).
export function briefing({desk, pulse, read, b, tl, next, system, activity = [], ordersComplete = false}, now = M.NOW()) {
  const cites = [], S = [];
  const cite = (id, label) => { let c = cites.find(x => x.id === id); if (!c) cites.push(c = {n: cites.length + 1, id, label, position: b.rows.find(r => r.id === id)?.key || null}); return c.n; };
  const alp = b.groups.find(x => x.venue === 'alpaca');
  // What the bot did today, and why.
  const window=tradingWindow(desk,now);
  const ses = tl.filter(x => x.session), kalT = tl.filter(x => x.venue === 'kalshi' && x.id.startsWith('tl-kal-'));
  const did = [], dc = [];
  for (const x of ses) { const s=x.session;
    // A stop whose orders all filled reads as what it did ("a stop sold BTC/USD $5.16k"); any other outcome keeps its count.
    const brief = M.sessionOutcomeBrief(s), stopDone = s.kind === 'stop' && s.fills.length && !/;/.test(brief) && /filled$/.test(brief);
    did.push(`${M.hmIL(x.at)} IL ${stopDone ? `a stop ${s.sellUsd ? 'sold' : 'bought'} ${s.fills.map(f=>f.symbol).join(', ')} ${M.kUsd(s.sellUsd || s.buyUsd)}`
      : `${s.kind === 'stop' ? 'minute stop' : s.kind === 'reconcile' ? 'reconciliation' : s.kind === 'unknown' ? 'broker orders' : s.cls === 'crypto' ? 'crypto session' : 'US session'} ${brief}${s.kind === 'stop' ? ` (${s.fills.map(f=>f.symbol).join(', ')} ${M.kUsd(s.sellUsd || s.buyUsd)})` : ''}`}`);
    dc.push(cite(x.id,`Timeline · ${M.hmIL(x.at)} ${s.kind || 'session'}`));
  }
  if (kalT.length) {
    const sent = sum(kalT.map(x => x.kalshi.sent)), filled = sum(kalT.map(x => x.kalshi.filled)), ctr = sum(kalT.map(x => x.kalshi.contracts));
    const un = unfilledSummary(kalT.flatMap(x => x.kalshi.orders || []));
    const label = typeof desk?.kalshi_trading?.fill_rate_label === 'string' && desk.kalshi_trading.fill_rate_label ? `, ${desk.kalshi_trading.fill_rate_label}` : '';
    const fillText = filled ? `of which ${filled} filled (${plural(ctr, 'contract')}${label})` : `none filled${label ? ` (${label.slice(2)})` : ''}`;
    did.push(`on Kalshi demo it sent ${plural(sent, 'order')}, ${fillText}${un.text ? `; ${un.text}` : ''}`);
    dc.push(cite(kalT[0].id, 'Timeline · Kalshi demo'));
  }
  if (did.length) S.push({k: 'Bot did', parts: [`${window.label}: ${did.join(' · ')}`], cites: dc});
  else S.push({k: 'Bot did', parts: [ordersComplete ? `No orders recorded ${window.label}` : `Order records unavailable or still loading; activity ${window.label} is unknown`], cites: []});
  // Historical failures remain visible; they do not imply the source is still failing now.
  const errors=tl.filter(x => x.level === 'error');
  // Once the sources report nothing failed or stale, the past failures are history and stop being coloured as a warning.
  const healthy=Array.isArray(system?.sources) && !system.sources.some(sourceProblem);
  if (errors.length) S.push({k:'Recorded failures',parts:[`${plural(errors.length,'error')} in this window, the latest at ${M.hmIL(errors[0].at)}: ${M.clip(errorGist(errors[0].text),90)}; ${healthy ? 'no source is failing now' : 'current source state below'}`],cites:[cite(errors[0].id,'Timeline · recorded error')],warn:!healthy});
  // What it will do next, and when.
  const bots = next.filter(n => n.plan).slice(0, 2);
  if (bots.length) { const t = bots.map(n => `${n.pending ? '' : `at ${whenFull(n.at, n.et)} `}${n.brief}${n.restored ? ' (restored preview)' : ''}`).join('; '); S.push({k: 'Next', parts: [`${t.charAt(0).toUpperCase()}${t.slice(1)}`], cites: bots.map(n => cite(n.id, `Next · ${n.pending ? 'pending' : M.whenIL(n.at)}`))}); }
  else S.push({k: 'Next', parts: [usablePlan(desk) ? 'No upcoming session in the served preview' : 'Execution preview unavailable; next orders are unknown'], cites: [cite('#execution', 'Execution · working and next')], warn: !usablePlan(desk)});
  // Ranked risks and the KPI share exactly the same cited set.
  const jobs = (system?.sources || []).filter(sourceProblem);
  const pagingOff=(system?.sources || []).some(s=>s.status === 'disabled' && /production alerts|^alerts$|ops\/alerts|paging/i.test(s.name || s.job || ''));
  const {ranked: risks, paused: pausedRisks, rule: ruleAlphas} = killRanking(desk);
  // An error kind of the last 24 h nobody has reviewed is named here as something to watch, so the Desk and System agree (#3063).
  const unreviewed = M.recentErrors([activity || []], now, {limit: 3}).lines.filter(l => !l.reviewed)
    .map(l => ({key: `error:${l.text.slice(0, 60)}`, id: '#system/errors', score: 0, name: 'Error', facts: [], text: `Unreviewed error${l.count > 1 ? ` (×${l.count})` : ''}: ${M.clip(M.sentenceCase(M.errText(l.text)), 90)}`}));
  const attention = [...riskEntries(desk,b,system,tl,now), ...unreviewed].map(e => ({...e,cites:[cite(e.id,e.text)]}));
  S.push({k:'Attention',parts:[attention.map(e => e.text).join('; ') || 'No material exceptions in the loaded records'],cites:attention.flatMap(e => e.cites),warn:attention.length > 0});
  const cash = capCash(desk);
  const acct = desk?.accounts?.alpaca_strategy, acctOk = acct && !acct.error && acct.status === 'current';
  const accountAt = acct?.asOf || null, worst = risks[0], upcoming = next.find(n => n.plan && n.orderCount > 0);
  const warming = warmup(desk, read, system, activity, now), provenance = planProvenance(desk);
  const pulseDaySymbols = new Set((pulse?.positions || []).filter(p => p.venue === 'alpaca' && finite(p.day_pl)).map(p => p.symbol));
  const pulseDays = alp?.rows.filter(r => pulseDaySymbols.has(r.symbol)).length || 0;
  const mixedDayReads = pulseDays > 0 && pulseDays < alp.rows.length;
  const exceptions = attention.length;
  const health = jobs.length ? `${plural(jobs.length, 'job')} not fresh (${jobs.map(j => `${j.name}: ${j.status === 'disabled' ? 'disabled' : j.error ? 'error' : j.status || 'unknown'}`).join(', ')})` : warming ? null : system?.sources?.length ? 'No failed or stale jobs' : 'Job status unavailable';
  const dayParts=dayBridge(acct), overnight=usSessionClosed(desk,now);
  const sessionDay=acctOk && overnight && finite(dayParts?.etf_after_hours) && finite(acct.dayChangeUSD) ? acct.dayChangeUSD-dayParts.etf_after_hours : acctOk ? acct.dayChangeUSD : null;
  if (worst) {
    const sleeve=bookRiskProvenance(desk?.book?.risk).displayable ? desk.book.risk.sleeves?.find(s=>s.sleeve===worst.id || s.id===worst.id) : null;
    worst.var95=sleeve?.var95_1d_usd;
    worst.headroomVar=finite(worst.margin) && positive(sleeve?.capital_usd) && positive(worst.var95) ? worst.margin*sleeve.capital_usd/worst.var95 : null;
    worst.nextCheck=next.find(n=>n.plan && (worst.id.startsWith('crypto-') ? n.crypto : n.et))?.at || null;
  }
  const accountExposure=acctOk && alp ? portfolioExposure(alp.rows,acct.equity) : exposureTotals([]);
  // A successfully read, explicitly empty account is zero invested. Missing rows are not an empty read.
  if (acctOk && Array.isArray(desk?.accounts?.positions_index) && desk.accounts.positions_index.length === 0) {
    Object.assign(accountExposure,{gross:0,net:0,grossPct:positive(acct.equity) ? 0 : null,netPct:positive(acct.equity) ? 0 : null});
  }
  const kpis = {accountDay:acctOk ? acct.dayChangeUSD : null, accountStatus:acct?.error ? 'failed' : acct?.status || 'unavailable', portfolioExposure:accountExposure, invested: acctOk ? investedReading(acct.invested) : {value: null, why: 'the account read is not current'}, overnight,sessionDay:overnight && finite(dayParts?.etf_after_hours),afterHoursUnknown:overnight && !finite(dayParts?.etf_after_hours),equity: acctOk ? acct.equity : null, cash: acctOk ? acct.cash : null, capCashShare: cash?.share ?? null, cashParts:acctOk ? acct.cash_parts || null : null, bookRisk:desk?.book?.risk || null, day: sessionDay, accountAt,
    // /api/pulse.at is response generation over cached values, not their source read.
    openDay: alp?.day ?? null, openDayAt: pulseDays ? null : accountAt,
    openDayFromPulse: pulseDays > 0, openDayPulseAt: pulseDays ? pulse?.at || null : null, openDayMixed: mixedDayReads,
    risk: worst || null, riskKnown: risks.length, riskTotal: ruleAlphas.filter(a => !isPaused(a, desk)).length, riskPaused: pausedRisks.map(a => M.shortName(a.id) || a.name), dayParts,
    next: upcoming || null, following:next.filter(n => n.plan && n.orderCount > 0 && n !== upcoming), planUsable: usablePlan(desk) && usableSession(desk.plan.value) && usableSession(desk.plan.value.crypto), noOrderSessions: next.filter(n => n.plan && n.orderCount === 0), ...provenance,
    exceptions, stale:b.rows.filter(r => r.quoteStale && !r.referenceOnly).length, scheduled:next.filter(n => n.plan && n.orderCount > 0).reduce((n,s) => n+s.orderCount,0), exceptionsComplete: ordersComplete && !!system?.sources?.length && !M.alpacaMissing(desk)};
  return {sentences: S, cites, kpis, attention, answer:deskAnswer(kpis,attention), watch:desk?.brief?.watch || [], watchAt:desk?.brief?.watch?.length ? desk.brief.at || null : null, watchModel:desk?.brief?.watch?.length && desk.brief.source === 'analyst' ? desk.brief.model || null : null, watchPrompt:M.promptOf(desk?.brief), warming, health, pagingOff, healthWarn: jobs.length > 0 || !system?.sources?.length};
}

// ---------------------------------------------------------------- the AI analyst (labelled, never blended)
// A reviewed position's readable name: the Kalshi question, a perp by its coin, a coin without "USD".
export function reviewName(i) {
  const s = String(i?.symbol || ''), perp = s.match(/^KX([A-Z]+?)PERP\d*$/);
  if (perp) return `${perp[1]} perp (Kalshi demo${/perps/.test(i?.venue || '') ? ', retired' : ''})`;
  if (/^KX/.test(s) || /kalshi/.test(i?.venue || '')) return i?.name || M.kalshiLabel(s, null);
  return s.replace(/USD$/, '');
}
// The AI ideas the desk serves, from one key (#3008): `ai_ideas` (`slim_ai_ideas`: open, pending, closed, totals, scorecard).
// `accounts.ai_ideas` is the journal's raw book, kept for the position drawer (`ai-position.js`), never read for display.
export const aiBook = desk => desk?.ai_ideas || null;
// What became of the analyst's exit calls on AI ideas (#80, #33): `ignored` exit reviews closed nothing although an
// idea was open in the symbol (the bot's count, `accounts.ai_ideas.exit_reviews_ignored.n`); `rejected` ones the inbox
// refused (`analyst.reviews.rejected_total`). Null when neither is served.
export function exitCalls(desk) {
  const ign = aiBook(desk)?.exit_reviews_ignored, rej = desk?.analyst?.reviews?.rejected_total;
  if (!finite(ign?.n) && !finite(rej)) return null;
  return {ignored: finite(ign?.n) ? ign.n : null, rejected: finite(rej) ? rej : null, recent: ign?.recent || []};
}
export const reviewVenue = i => /kalshi/.test(i?.venue || '') || /^KX/.test(String(i?.symbol || '')) ? 'kalshi' : i?.venue === 'okx' ? 'okx' : 'alpaca';
// The desk analyst routine posts on weekdays only (its last run of the week is Friday evening UTC, the next Monday
// morning), so a post from Friday that ages past 12 hours over the weekend is not a failure: it reads "not scheduled".
// A weekday gap, or a weekend whose last post is older than Friday, still reads stale.
export function analystOffSchedule(latest, now = M.NOW()) {
  const t = Date.parse(latest);
  if (!Number.isFinite(t)) return false;
  const n = new Date(now), day = n.getUTCDay(), h = n.getUTCHours();
  const weekend = day === 6 || day === 0 || (day === 1 && h < 8) || (day === 5 && h >= 21);
  return weekend && new Date(t).getUTCDay() === 5 && now - t < 4 * 86400e3;
}
export function aiAnalyst(desk, now = M.NOW(), orders = [], read = null) {
  const br = desk?.brief?.source === 'analyst' ? desk.brief : null;
  const rev = desk?.analyst?.reviews, ideas = desk?.analyst?.ideas;
  const counts = {};
  for (const i of rev?.items || []) counts[i.verdict] = (counts[i.verdict] || 0) + 1;
  const flagged = (rev?.items || []).filter(i => i.verdict && i.verdict !== 'keep').map(i => ({...i, name: reviewName(i)}));
  const duplicates=new Map();
  for (const i of rev?.items || []) if (/USD$/.test(i.symbol || '') && /by rule|rule.only/i.test(i.why || '')) { const key=i.verdict+'|'+i.why; (duplicates.get(key) || duplicates.set(key,[]).get(key)).push(i); }
  const folded=[...duplicates.values()].filter(xs=>xs.length > 1).map(xs=>({n:xs.length,verdict:xs[0].verdict,why:xs[0].why,symbols:xs.map(i=>reviewName(i))}));
  const foldedKeys=new Set(folded.map(g=>g.verdict+'|'+g.why));
  const visibleFlagged=flagged.filter(i=>!foldedKeys.has(i.verdict+'|'+i.why));
  const later = (orders || []).filter(o => +o.filled_qty > 0 && Date.parse(o.filled_at || o.submitted_at) > Date.parse(rev?.at)).sort((a,b) => Date.parse(b.filled_at || b.submitted_at)-Date.parse(a.filled_at || a.submitted_at))[0];
  const planChange = read?.today?.analyst_superseded;
  const supersededPlan = planChange && typeof planChange === 'object' ? planChange : null;
  const held = M.allPositions(desk);
  const contradictions = later || supersededPlan ? flagged.filter(f => (f.verdict === 'exit' || /\balready sold\b|\bsells?\b[^.]*\bto zero\b|\bsold out\b/i.test(f.why || '')) && held.some(p => p.venue === reviewVenue(f) && norm(p.symbol) === norm(f.symbol) && Math.abs(p.qty || 0) > 0)).map(f => `${f.name} still held`) : [];
  const sources = [];
  // A link that does not parse, or is not https, is dropped on its own; it never blanks the Desk.
  const host = u => { try { const x = new URL(u); return x.protocol === 'https:' ? x.hostname.replace(/^www\./, '') : null; } catch { return null; } };
  for (const s of br?.sources || []) if (s.url && host(s.url)) sources.push({title: s.headline || s.url, url: s.url});
  const open = desk?.ai_ideas?.open || [];
  for (const i of [...(ideas?.items || []), ...open]) for (const u of i.sources || []) { const h = host(u); if (h && !sources.some(s => s.url === u)) sources.push({title: `${i.symbol || i.ticker || i.id}: ${h}`, url: u}); }
  if (!br && !rev && !ideas) return null;
  // The panel's provenance follows the brief; with no analyst brief it follows the newest ideas or reviews document.
  const lead = br || [rev, ideas].filter(d => d?.at).sort((a, b) => String(a.at).localeCompare(String(b.at))).pop() || null;
  return {model: lead?.model || null, prompt: M.promptOf(lead), at: br?.at || [rev?.at, ideas?.at].filter(Boolean).sort().pop() || null, headline: br?.headline || null, brief: br?.points || null,
    reviews: rev ? {at: rev.at, superseded: !!later || !!supersededPlan, planChange:supersededPlan, fillAt: later?.filled_at || later?.submitted_at || null, fillTimeBasis: later?.filled_at ? 'filled' : 'order submitted', contradictions, summary: rev.summary, counts, flagged, visibleFlagged, folded, exits: exitCalls(desk)} : null, ideas: ideas ? {at: ideas.at, model: ideas.model || null, summary: ideas.summary, n: (ideas.items || []).length, ...ideaDecisions(ideas)} : null, passes: passRecord(desk?.analyst?.learning), calls: callRecord(desk?.analyst?.learning),
    open: open.map(i => ({symbol: i.symbol, side: i.side, thesis: i.thesis})), sources: sources.slice(0, 8), ...analystFreshness([rev?.at, ideas?.at, br?.at].filter(Boolean), now)};
}
// What the latest ideas post decided, idea by idea: the ones it approved (the sleeve books them), the ones it drafted
// and vetoed (scored later as hypothetical trades, lab/analyst/vetoes.py), same-day ones included, and its review receipt's
// lesson and next step (what it learned from its own record).
const ideaName = i => i.symbol || i.question || i.ticker || i.id;
function ideaDecisions(doc) {
  const all = [...(doc.items || []), ...(doc.vetoed || []), ...(doc.intraday || []).map(i => ({...i, sameDay: true})), ...(doc.intraday_vetoed || []).map(i => ({...i, sameDay: true}))];
  const row = i => ({id: i.id, venue: i.venue, name: ideaName(i), side: i.side || (finite(i.probability) ? `${Math.round(i.probability * 100)}%` : null), sameDay: !!i.sameDay,
    stop: i.stop_pct, target: i.target_pct, thesis: i.thesis, reason: i.risk_check?.reason, conviction: i.conviction});
  const r = doc.receipt;
  return {approved: all.filter(i => i.risk_check?.verdict !== 'veto').map(row), passed: all.filter(i => i.risk_check?.verdict === 'veto').map(row),
    lesson: r?.lesson || null, next: r?.next ? {kind: r.next.kind, detail: r.next.detail || ''} : null};
}
// How the analyst's passes did (its vetoes, scored as if taken: lab/analyst/vetoes.py via analyst.learning.vetoes). The verdict
// reads the date-clustered interval when it is `ok` (the descriptive one treats ideas of one session as independent),
// else it says the sample is too small; hypothetical, never P&L.
export function passRecord(learning) {
  const v = learning?.vetoes, a = v?.analyst;
  if (!a || !finite(a.n)) return null;
  const pending = (v.recent || []).filter(r => r.reason_code === 'analyst_veto' && r.score_status === 'pending').length;
  const c = a.clustered?.status === 'ok' ? a.clustered.mean_return_ci95 : null;
  const verdict = !a.n ? 'none scored yet' : !c ? 'too few to judge' : c[0] > 0 ? 'passed ideas have been winners: it may be too cautious'
    : c[1] < 0 ? 'passing has been right: the passed ideas lost' : 'no clear sign either way yet';
  return {n: a.n, lost: a.lost, mean: a.mean_return_pct, ci: a.mean_return_ci95, pending, verdict};
}
// Its watch and exit calls on positions the rule sleeves hold, scored on what the held side did next (lab/analyst/review_calls.py).
export function callRecord(learning) {
  const c = learning?.position_calls, f = c?.flagged;
  if (!f || !finite(f.n)) return null;
  return {n: f.n, lost: f.held_lost, mean: f.mean_return_pct, pending: f.pending || 0, keepMean: c.keep?.n ? c.keep.mean_return_pct : null, verdict: c.verdict || ''};
}
function analystFreshness(ats, now) {
  const stale = ats.every(t => now - Date.parse(t) > 12 * 3600e3);
  const latest = ats.slice().sort().pop();
  return {stale, off_schedule: stale && analystOffSchedule(latest, now)};
}

// ---------------------------------------------------------------- invested, a return beside its benchmarks (#3612, batch 3)
// Read from what the API serves and never summed here: `accounts.alpaca_strategy.invested` (lab/desk/book.py `invested`) is the
// risk exposure without the treasury buffer, with its gross and its buffer; `alphas[].vs_benchmark` (lab/desk/alphas.py) is a
// strategy's own return beside its declared benchmark's over the same sessions, and `alphas[].vs_tbills` what the 3-month
// T-bill paid. No difference between them is served, so none is shown. An unavailable figure is null with its served reason.
export function investedReading(inv) {
  if (!inv || typeof inv !== 'object') return {value: null, why: 'invested is not served'};
  const symbols = Array.isArray(inv.cash_equivalents) ? inv.cash_equivalents.filter(Boolean).join(', ') : '';
  const base = {symbols, asOf: inv.as_of || null, source: inv.source || null, basis: inv.basis || null};
  if (!finite(inv.ex_cash_usd)) return {...base, value: null, why: inv.reason || 'no invested figure is served'};
  return {...base, value: inv.ex_cash_usd, pct: finite(inv.ex_cash_pct) ? inv.ex_cash_pct : null, gross: finite(inv.gross_usd) ? inv.gross_usd : null,
    bills: finite(inv.cash_equivalent_usd) ? inv.cash_equivalent_usd : null, why: ''};
}
const BENCH_NAMES = {EW: 'buy-and-hold universe'};
// One strategy's forward return beside its benchmark and the T-bills, as served: its own return, the declared benchmark's over
// the same sessions, what T-bills paid (their own window: it can differ), and how many sessions. A missing part is null with its
// reason; a strategy with no `vs_benchmark` still shows the return the T-bill record carries.
export function returnBeside(a) {
  const vb = a?.vs_benchmark, vt = a?.vs_tbills;
  const own = finite(vb?.fill_return) ? vb.fill_return : finite(vt?.fill_return) ? vt.fill_return : null;
  const bench = finite(vb?.benchmark_return) ? vb.benchmark_return : null;
  const name = vb?.benchmark ? (BENCH_NAMES[vb.benchmark] || vb.benchmark) : 'benchmark';
  const bills = finite(vt?.cash_return) ? vt.cash_return : null;
  const benchWhy = bench !== null ? '' : vb ? vb.reason || 'no benchmark pair is served' : 'no benchmark is served for this strategy';
  const billsWhy = bills !== null ? '' : vt?.reason || 'no T-bill accrual is served';
  const sessions = bench !== null && finite(vb?.sessions) ? vb.sessions : null;
  const start = bench !== null ? vb.start || null : null, end = bench !== null ? vb.end || null : null, span = start && end ? ` (${start} to ${end})` : '';
  const title = [bench !== null && `${name} over the same ${sessions === null ? '' : `${sessions} `}sessions${span}`, vb?.note,
    bills !== null && `T-bills over ${finite(vt?.days) ? `${Math.round(vt.days)} days` : 'their own window'}${vt?.as_of ? `, as of ${vt.as_of.slice(0, 10)}` : ''}`,
    finite(vt?.excess) && `${M.pp(vt.excess)} against T-bills`, benchWhy, billsWhy].filter(Boolean).join(' · ');
  return {own, name, bench, benchWhy, bills, billsWhy, sessions, start, end, title, any: own !== null || bench !== null || bills !== null};
}

// ---------------------------------------------------------------- the strategies at a glance
// One card per gated sleeve (PASS, INCUBATE): what it holds, which holding is closest to changing its mind, its forward
// result against T-bills over the same days, and its record against the 126-session bar before real money
// (docs/strategy/live-roadmap.md §4, precondition 2). Everything is read from the payload: the sleeve's leanings, its forward
// record and the Treasury's published 3-month bill (`read.rates`); a missing input drops its clause, never a guess.
export const RECORD_BAR = 126;
const shortAsset = s => String(s || '').replace('/USD', '');
export function tbillRate(read) {
  const r = read?.rates;
  const y = r?.status === 'ok' && Array.isArray(r.curve) ? r.curve.find(c => c?.tenor === '3M')?.yield_pct : null;
  return finite(y) ? {rate: y / 100, asOf: r.observed_date || r.as_of || null} : null;
}
// The daily backtest drift check (alphas[].drift, lab/research/drift.py): the fill record above T-bills against every same-length
// holdout window above its own T-bills. Only 'below' (under the 5th percentile) is a flag; 'watch' (20th) is named
// quietly; in range, too early or unavailable say nothing on the card.
export const nth = n => `${n}${[11, 12, 13].includes(n % 100) ? 'th' : ({1: 'st', 2: 'nd', 3: 'rd'})[n % 10] || 'th'}`;
export function driftOf(d) {
  if (!d || !['below', 'watch'].includes(d.verdict) || !finite(d.percentile)) return null;
  const title = `Actual value ${M.sPct(d.excess, 2)} above T-bills over ${d.days} d is the ${nth(d.percentile)} percentile of ${d.windows} same-length backtest windows `
    + `(median ${M.sPct(d.p50, 1)}, 5th ${M.sPct(d.p5, 1)}), checked ${d.checked}${d.since ? `; below since ${d.since}` : ''}. Monitor only: nothing trades on it.`;
  return {flag: d.verdict === 'below', percentile: d.percentile, nth: nth(d.percentile), since: d.since || null, title};
}
// One cost figure per sleeve (lab/accounting/costs.py via alphas[].cost): what a trade really costs per side against what its
// backtest charged, flagged when costs run above it or the edge is gone at real costs.
const COST_FLAGS = {edge_gone: 'edge gone'};  // the red tone alone marks costs above the backtest's (keep the phone line short)
export function costLine(c) {
  if (!c || !finite(c.cost_bp)) return null;
  const bp = v => `${Math.abs(v) < 10 ? v.toFixed(1) : Math.round(v)} bp`;
  const text = `costs ${bp(c.cost_bp)}/side${finite(c.assumed_bp) ? ` vs ${bp(c.assumed_bp).replace(' bp', '')} assumed` : ''}`;
  const flag = COST_FLAGS[c.verdict] || null;
  const title = [c.basis, finite(c.fills) && `${c.fills} fills`, c.edge && finite(c.edge.real) && `edge over T-bills at real costs ${M.sPct(c.edge.real, 1)}/yr (backtest ${M.sPct(c.edge.assumed, 1)})`,
    c.verdict_text].filter(Boolean).join('; ');
  return {text, flag, bad: c.verdict === 'edge_gone' || c.verdict === 'above_assumed', title};
}

// The strategy sheet's readings (#3686, the opened Research row): what `alphas[]` serves about one strategy's actual value, its place in
// its backtest's range and its distance to the loss limit. Every figure is read, none computed; null is a dash with `why`. The words for the range
// are the served `backtest.range.verdict`; no threshold is copied here.
const RANGE_WORDS = {in_range: 'inside its backtest range', watch: 'on the watch line of its backtest range', below: 'below its backtest range', too_early: 'too early to compare with its backtest'};
export function sheetReading(a) {
  const ff = a?.forward_fill;
  if (!ff || typeof ff !== 'object' || M.isAiSleeve(a)) return null;
  const reconciled = ff.status === 'reconciled' && finite(ff.pnl), range = a.backtest?.range, kill = killReading(a.risk);
  const rangeWhy = range ? (range.verdict === 'too_early' ? `too early to compare: the record is ${finite(range.days) ? `${range.days} days` : 'short'} (${finite(range.windows) ? `${range.windows} backtest windows` : 'few backtest windows'})` : '')
    : reconciled ? 'no backtest curve is served to compare with' : ff.reason || 'the actual value is not reconciled';
  const placed = range && finite(range.percentile) ? range : null;
  return {points: (ff.series || []).filter(p => p[1] !== null).length, fill: reconciled ? ff.pnl : null, fillWhy: reconciled ? '' : ff.reason || 'no reconciled day yet', fillAt: ff.pnl_at || ff.meta?.as_of || null,
    sessions: finite(ff.available_n) ? ff.available_n : null, since: ff.since || null, estimated: ff.estimated?.length ? ff.meta?.basis_reason || ff.estimated.join('; ') : '',
    range: placed, rangeWord: range ? RANGE_WORDS[range.verdict] || null : null, rangeWhy: placed ? '' : rangeWhy,
    kill, killWhy: kill.used === null ? 'no loss-limit reading is served' : '', beside: returnBeside(a)};
}
// The one sentence over the sheet: the number first, then where it stands (`sheetReading`). A paused or stopped strategy says that instead.
export function sheetSentence(r, lead = '') {
  if (!r) return '';
  const fill = r.fill === null ? `Actual value not read (${r.fillWhy})` : `Actual value ${M.sPct(r.fill, 2)}${r.sessions === null ? '' : ` after ${M.plural(r.sessions, 'session')}`}`;
  const where = r.rangeWord ? `, ${r.rangeWord}` : `; no backtest comparison (${r.rangeWhy})`;
  const used = r.kill.used === null ? `; loss limit use not served` : `; ${M.pct(r.kill.used, 0)} of its loss limit used`;
  return `${lead ? `${lead}. ` : ''}${fill}${where}${used}.`;
}

// Sleeves without per-asset leanings (the T-bill sweep, AI ideas) are read from the broker positions they own.
const owned = (desk, id) => (desk?.accounts?.alpaca_positions || []).filter(p => Array.isArray(p.owners) && p.owners.includes(id) && Math.abs(+p.market_value) >= 1).map(p => shortAsset(p.symbol));
export function sleeveCards(desk, read, {all = false} = {}) {
  const bill = tbillRate(read);
  return (desk?.alphas || []).filter(a => all || ['PASS', 'INCUBATE'].includes(a.state)).map(a => {
    const held = (a.leanings || []).filter(l => finite(l.held_qty) && l.held_qty !== 0);
    const longs = held.filter(l => (l.held_side || (l.held_qty > 0 ? 'long' : 'short')) === 'long').map(l => shortAsset(l.asset));
    const shorts = held.filter(l => !longs.includes(shortAsset(l.asset))).map(l => shortAsset(l.asset));
    const list = xs => xs.length > 3 ? `${xs.length}` : xs.join(', ');
    const holds = held.length ? [longs.length && `Long ${list(longs)}`, shorts.length && `short ${list(shorts)}`].filter(Boolean).join(' · ')
      : (a.leanings || []).some(l => l.stopped) ? 'Flat · stopped out' : owned(desk, a.id).length ? `Long ${list(owned(desk, a.id))}` : (a.leanings || []).length ? 'Flat' : 'No position';
    // What would change its mind: the held position nearest its rule's line (the moving average, or zero momentum).
    const gap = l => finite(l.distance_pct) ? Math.abs(l.distance_pct) : finite(l.momentum) ? Math.abs(l.momentum) : Infinity;
    const near = [...held].sort((x, y) => gap(x) - gap(y))[0];
    const flip = !near || gap(near) === Infinity ? null : finite(near.distance_pct)
      ? `${shortAsset(near.asset)} ${M.sPct(near.distance_pct)} from its average` : `${shortAsset(near.asset)} momentum ${M.sPct(near.momentum)}, flips at 0`;
    const ff = a.forward_fill, fill = ff?.status === 'reconciled' && finite(ff.pnl);
    const result = fill ? ff.pnl : a.forward?.unit === 'return' && finite(a.forward?.pnl) ? a.forward.pnl : null;
    // The T-bill side is the served same-period accrual (alphas[].vs_tbills, lab/research/drift.py), never recomputed here.
    const vs = a.vs_tbills, ok = finite(vs?.excess) && finite(vs?.cash_return) && finite(vs?.fill_return);
    // Sessions with an available valuation (a valuation the fill NAV could not value does not count).
    const sessions = fill ? ff.available_n : a.forward?.n;
    return {id: a.id, name: M.shortName(a.id), state: a.state, holds, flip, result, basis: fill ? 'fill' : 'model',
      cash: ok ? vs.cash_return : null, vsFill: ok ? vs.fill_return : null, excess: ok ? vs.excess : null, days: ok && finite(vs.days) ? vs.days : null,
      vsAsOf: vs?.as_of || null, vsWhy: ok ? null : vs?.reason || 'no T-bill accrual served', sessions: finite(sessions) ? sessions : null, bill,
      // What `sessions` counts: the AI ideas' record counts closed ideas (a.forward.noun), every other row's executed sessions.
      countLabel: a.forward?.noun === 'closed ideas' ? 'closed' : 'sess', ai: M.isAiSleeve(a),
      drift: driftOf(a.drift), cost: costLine(a.cost), beside: returnBeside(a)};
  });
}

// ---------------------------------------------------------------- the road to real money
// The seven preconditions of docs/strategy/live-roadmap.md §4, each counted from what the desk already serves: the clean-week
// streak of the reconciliation record (`system.reconciliation`, ?view=sources), the longest fill record of any gated
// sleeve against the 126-session bar, the execution probes against the stressed cost model, paging and the kill-switch
// drills (`settings.switches`), and the owner's three, which no payload can show. A condition is `met` only when its
// evidence says so; an unread input is `open` with "unread", never met.
export function realMoney({desk, system} = {}) {
  const item = (key, label, met, detail, href, title) => ({key, label, met: !!met, owner: false, detail, href, title});
  const rec = system?.reconciliation;
  const clean = finite(rec?.clean_weeks_in_a_row) && finite(rec?.target) ? rec : null;
  const books = item('books', 'Books', clean && clean.clean_weeks_in_a_row >= clean.target,
    clean ? `${clean.clean_weeks_in_a_row}/${clean.target} clean weeks` : 'unread', '#system',
    'Precondition 1: four consecutive weeks with no unexplained cash or position difference against the broker');
  // One rule with the April 2027 test: the named candidate's own record (candidateRecord), never the longest of any sleeve.
  const cand = candidateRecord(desk);
  const record = item('record', 'Record', cand.sessions !== null && cand.sessions >= RECORD_BAR && cand.result > 0,
    `${cand.sessions ?? 0}/${RECORD_BAR} fill sessions`, M.routeFor('alpha', APRIL_SLEEVE),
    `Precondition 2: ${M.shortName(APRIL_SLEEVE)} with ${RECORD_BAR} live sessions on actual value (sessions with an available valuation) and a positive forward result`);
  // Kalshi fees are checked against the formula, not a stressed bp figure, so it is not a cost row here.
  const probes = M.probeRows(desk?.probes).filter(r => r.venue !== 'kalshi'), measured = probes.filter(r => finite(r.gap_bps));
  const inside = measured.filter(r => r.gap_bps >= 0).length;
  const costs = item('costs', 'Costs', probes.length && measured.length === probes.length && inside === probes.length,
    probes.length ? `${inside}/${probes.length} inside the stress` : 'unread', '#execution',
    `Precondition 3: recorded costs per venue no higher than the backtest stress${probes.length > measured.length ? `; not measured yet: ${probes.filter(r => !finite(r.gap_bps)).map(r => r.label).join(', ')}` : ''}`);
  const sw = desk?.settings?.switches, kills = Object.entries(sw?.switches || {}).filter(([, r]) => r?.kill);
  const drilled = kills.filter(([, r]) => r.exercised?.within_days === true).length;
  const paging = (system?.sources || []).find(s => s.job === 'alerts');
  const pagingOn = paging ? !['disabled', 'missing'].includes(paging.status) : null;
  const drills = item('drills', 'Drills', pagingOn && kills.length && drilled === kills.length,
    [pagingOn === false && 'paging off', kills.length ? `${drilled}/${kills.length} drilled` : 'unread'].filter(Boolean).join(' · '), '#settings',
    'Precondition 4: alerts page the owner, and every loss limit switch was exercised on paper in the last month');
  const owner = (key, label, title) => ({key, label, met: false, owner: true, detail: 'owner', href: null, title});
  const items = [books, record, costs, drills, owner('venue', 'Venue', 'Precondition 5: live eligibility on the venue, tax treatment and no licence needed, confirmed in writing'),
    owner('size', 'Size', 'Precondition 6: the first live strategy sized to the edge with a stopping rule written before the first order'),
    owner('adr', 'ADR', 'Precondition 7: an ADR naming the strategy, venue, size, stop rule, expected outcome and review date')];
  return {met: items.filter(i => i.met).length, total: items.length, items};
}

// ---------------------------------------------------------------- the April 2027 test
// ADR 0025: the money goal is dropped in April 2027 unless etf-sma-trend's fill NAV is positive after RECORD_BAR live
// sessions AND the books reconcile clean `target` weeks in a row. Progress is read from what the desk serves: the sleeve's
// fill record (`desk.alphas[].forward_fill`) and `system.reconciliation` (?view=sources). The status word is mechanical, never a forecast:
//   met                    both conditions hold now;
//   cannot finish in time  fewer weekdays (upper bound on sessions) or Sundays (the clean weeks close on one) are left
//                          to the deadline than the test still needs;
//   behind                 the fill NAV is not positive (the test needs it positive);
//   on track               anything else; unread when an input is not served (no guess).
export const APRIL_SLEEVE = 'etf-sma-trend';
export const APRIL_DEADLINE = '2027-04-01';
const DAY = 86400e3;
// The candidate's fill record, as served: sessions are the valuations the fill NAV could price (`available_n`; `n` also counts
// the unavailable ones), the result only when the fill NAV is reconciled. realMoney's Record and aprilTest both read it.
export function candidateRecord(desk) {
  const a = (desk?.alphas || []).find(x => x.id === APRIL_SLEEVE), ff = a?.forward_fill;
  return {ff, sessions: finite(ff?.available_n) ? ff.available_n : null, result: ff?.status === 'reconciled' && finite(ff.pnl) ? ff.pnl : null,
    excess: finite(a?.vs_tbills?.excess) ? a.vs_tbills.excess : null, vsAsOf: a?.vs_tbills?.as_of || null};
}
export function aprilTest({desk = null, system = null, now = M.NOW(), deadline = APRIL_DEADLINE} = {}) {
  const {ff, sessions, result, excess, vsAsOf} = candidateRecord(desk);
  const rec = system?.reconciliation;
  const weeks = finite(rec?.clean_weeks_in_a_row) && finite(rec?.target) ? {done: rec.clean_weeks_in_a_row, of: rec.target} : null;
  const end = Date.parse(`${deadline}T00:00:00Z`), start = Math.floor(now / DAY) * DAY;
  const daysLeft = Math.max(0, Math.ceil((end - now) / DAY));
  let weekdays = 0, sundays = 0;
  for (let t = start; t < end; t += DAY) { const w = new Date(t).getUTCDay(); if (w > 0 && w < 6) weekdays++; if (w === 0) sundays++; }
  let status = 'unread';
  if (sessions !== null && weeks) {
    if (RECORD_BAR - sessions > weekdays || weeks.of - weeks.done > sundays) status = 'cannot finish in time';
    else if (result !== null) {
      if (sessions >= RECORD_BAR && result > 0 && weeks.done >= weeks.of) status = 'met';
      else status = result <= 0 ? 'behind' : 'on track';
    }
  }
  return {status, sessions, bar: RECORD_BAR, result, excess, since: ff?.since || null, weeks, daysLeft, deadline, href: M.routeFor('alpha', APRIL_SLEEVE), weeksAt: system?.at || null, asOf: ff?.meta?.as_of || ff?.pnl_at || vsAsOf};
}
// The one plain sentence over the April test's figures: its status word, then the reason, from the same fields (never a forecast).
// An input that is not served is named, never a zero.
export function aprilReading(t) {
  const more = [t.sessions !== null && t.bar - t.sessions > 0 && M.plural(t.bar - t.sessions, 'session'), t.weeks && t.weeks.of - t.weeks.done > 0 && `${t.weeks.of - t.weeks.done} clean ${t.weeks.of - t.weeks.done === 1 ? 'week' : 'weeks'}`].filter(Boolean).join(' and ');
  if (t.status === 'unread') {
    const why = [t.sessions === null && 'no fill record is served', t.sessions !== null && t.result === null && 'the actual value is not reconciled', !t.weeks && 'the books record is not served'].filter(Boolean);
    return {word: 'unread', tone: '', text: `${why.join(' and ') || 'an input is not served'}.`};
  }
  if (t.status === 'met') return {word: 'met', tone: 'up', text: `the actual value is up ${M.pct(t.result, 2)} after ${t.sessions} sessions and the books are clean ${t.weeks.of} weeks running.`};
  if (t.status === 'on track') return {word: 'on track', tone: '', text: `the actual value is ${M.sPct(t.result, 2)} after ${t.sessions} of ${t.bar} sessions${more ? `; ${more} to go` : ''}.`};
  if (t.status === 'behind') return {word: 'not yet', tone: 'warn', text: `the actual value is ${M.sPct(t.result, 2)}; the test needs it above zero after ${t.bar} sessions.`};
  return {word: 'cannot finish in time', tone: 'warn', text: `${more || 'what is left'} still needed, more than ${M.plural(t.daysLeft, 'day')} allow.`};
}

// The Desk's strategies table (docs/product/ui-spec.md "Desk"): one row per trading strategy from the served `alphas`, never summed:
// its value (`sleeve_dollars` NAV), the day's paper P&L (`today_pl`), drawdown used against its loss limit (`killReading`, the
// ranking's own reading) and one state word. Each missing cell carries its reason.
export function strategyRows(desk) {
  if (!M.alphasServed(desk)) return null;
  const sd = desk.sleeve_dollars;
  return desk.alphas.filter(a => M.TRADING.has(a.state)).map(a => {
    const line = sd?.sleeves?.[a.id];
    const value = finite(line?.nav_usd) ? line.nav_usd : null;
    const valueWhy = value !== null ? '' : sd?.error ? `dollar lines not read: ${sd.error}` : !line ? 'no dollar line is served for this strategy (Alpaca strategy sleeves only)' : `${(line.unmarked || []).join(', ') || 'a position'} unmarked`;
    const day = finite(a.today_pl) ? a.today_pl : null;
    const reading = killReading(a.risk), kill = finite(a.risk?.kill) && a.risk.kill < 0 ? a.risk.kill : null;
    const riskWhy = !finite(reading.drawdown) ? 'no drawdown is served' : kill === null ? 'no loss limit is served' : '';
    const split = M.pauseWhere(a, desk), stopped = String(a.sleeve_state || '').toLowerCase() === 'killed';
    const state = stopped ? {word: 'stopped', warn: true, why: 'its loss limit was hit'} : split ? {word: split, warn: false, why: split}
      : isPaused(a, desk) ? {word: 'paused', warn: true, why: 'paused by the owner'} : a.state === 'INCUBATE' ? {word: verdictWord(a.state).toLowerCase(), warn: false, why: 'on trial with a small share of the account'} : {word: 'trading', warn: false, why: ''};
    return {id: a.id, name: M.shortName(a.id) || a.name, href: M.routeFor('alpha', a.id), value, valueWhy, valueAt: sd?.as_of || null, day, dayWhy: day !== null ? '' : 'a held position has no day P&L served',
      drawdown: reading.drawdown, kill, used: kill === null ? null : reading.used, estimated: reading.estimated, riskWhy, riskAt: reading.at || null, state, beside: returnBeside(a)};
  });
}

// The desk is autonomous: it trades, stops, rebalances and retries by itself. The owner acts only on real money, his
// credentials, paid plans and removing a safety rule (AGENTS.md "Owner decisions"). So an exception is "watching" (the
// bot handles it, he may look) unless a rule below says only he can fix it; only those are "needs you", with the action.
const sentenceCase = t => `${t.charAt(0).toUpperCase()}${t.slice(1)}`;
const withDot = t => /[.!?]$/.test(t) ? t : `${t}.`;
const gist = e => String(e || '').replace(/\s+/g, ' ').trim();

// A source or account error that only the owner can clear. A job that merely failed is the bot's to retry (it raises its
// own alert issue), so it is never an owner action.
export const OWNER_RULES = [
  {re: /\b(401|403|unauthori[sz]ed|forbidden|invalid[ _-]?(api[ _-]?)?(key|token|credentials?)|credentials?|api[ _-]?key|token expired|expired (key|token))\b/i,
    action: 'Renew the credential', say: name => `Renew the ${name} credential`},
  {re: /\b(402|payment required|billing|quota exceeded|plan limit|subscription|credit balance|upgrade your plan)\b/i,
    action: 'Check the paid plan', say: name => `Check the paid plan for ${name}`},
];
export function ownerAction(entry) {
  const f = (entry.facts || []).find(x => x.kind === 'job' || x.kind === 'account');
  if (!f) return null;
  const rule = OWNER_RULES.find(r => r.re.test(f.error || ''));
  return rule ? {action: rule.action, say: rule.say(entry.name || 'source')} : null;
}

const TRIGGER_WHEN = {intraday: 'The bot checks it every minute.', trader_pass: 'The bot checks it during US market hours.', daily_close: 'The bot judges it at the daily close.'};
// ATR (average true range) is a typical day's move; "0.4 ATR" reads as "less than half a normal day's move".
const dayMove = atr => !finite(atr) ? '' : Math.abs(atr) < 0.1 ? ' (a tiny fraction of a normal day\'s move)' : ` (about ${Math.abs(atr).toFixed(1)}× a normal day's move)`;
function stopLine(name, f) {
  const who = f.sleeve ? `the ${f.sleeve} stop` : 'its stop', at = f.price ? ` at ${f.price}` : '';
  if (finite(f.distance) && f.distance <= 0) return {short: `${name} is through ${who}`, full: `${name} has fallen through ${who}${at}. The bot sells at its next check. ${TRIGGER_WHEN[f.trigger] || ''}`.trim()};
  const gap = finite(f.distance) ? `${M.pct(Math.abs(f.distance), Math.abs(f.distance) < 0.1 ? 1 : 0)} above` : 'close to';
  return {short: `${name} is ${gap} ${who}`, full: `${name} is ${gap} ${who}${at}${dayMove(f.atr)}. If it trades down to it, the bot sells. ${TRIGGER_WHEN[f.trigger] || ''} Nothing to do.`.replace(/\s+/g, ' ').trim()};
}
function closeLine(name, f) {
  const bits = [];
  if (f.through) bits.push(`${f.through} of ${M.plural(f.total, 'position')} ${f.through === 1 ? 'is' : 'are'} through the daily-close stop`);
  if (f.planned) bits.push(`${f.planned === 1 ? 'its exit is' : `${f.planned} exits are`} planned${f.at ? ` for ${f.at}` : ''}`);
  if (f.noExit.length) bits.push(`no exit planned yet for ${f.noExit.join(', ')}`);
  if (f.nearNames.length) bits.push(`${f.nearNames.join(', ')} ${f.nearNames.length === 1 ? 'is' : 'are'} close to the stop`);
  if (f.stale) bits.push(`${M.plural(f.stale, 'price')} out of date behind a market order`);
  return {short: `${name}: ${bits[0] || 'stops are close'}`, full: `${name}: ${bits.join('; ')}. The bot handles it.`};
}
const FACTS = {
  stale: (name) => ({short: `${name} has an out-of-date price and an order planned`, full: `${name}: the price is out of date while an order is planned. The bot checks the price before it buys.`}),
  orphan: (name) => ({short: `${name}: no strategy owns this position`, full: `${name}: no strategy owns this position, so no rule will size or exit it. It shows here so you know it exists.`}),
  gap: (name, f) => ({short: `${name} is ${f.gap}${f.planned ? `; ${f.planned}` : '; no order planned'}`, full: `${name} is ${f.gap}${f.sessions ? ` for ${M.plural(f.sessions, 'session')}` : ''}; ${f.planned || 'no order is planned yet'}.`}),
};
function killLine(name, f) {
  const left = finite(f.margin) ? `${(Math.abs(f.margin) * 100).toFixed(1)} pp of loss left` : 'headroom unknown';
  return {short: `${name} has used ${M.pct(f.used, 0)} of its loss limit`, full: `${name} has used ${f.estimated ? 'about ' : ''}${M.pct(f.used, 0)} of its ${M.pct(f.kill, 0)} loss limit (${left}). At the limit the bot closes it by itself.`};
}

// One entry (desk-model.js riskEntries) as {short, full, href, owner}: short fits a line, full is the hover and detail.
export function plainEntry(e, href) {
  const owner = ownerAction(e);
  if (owner) return {short: owner.say, full: `${owner.say}. ${e.name} reports: ${gist(e.facts[0].error)}. Only you can fix this.`, href, owner};
  const name = e.name || 'This position', parts = [];
  for (const f of e.facts || []) {
    if (f.kind === 'stop') parts.push(stopLine(name, f));
    else if (f.kind === 'close') parts.push(closeLine(name, f));
    else if (f.kind === 'kill') parts.push(killLine(name, f));
    else if (f.kind === 'unfilled') parts.push({short: `${name}: ${M.plural(f.n, 'target')} not filled for over a session`, full: `${name}: ${f.symbols.join(', ')} ${f.n === 1 ? 'has' : 'have'} not filled for more than one session. The bot keeps trying.`});
    else if (f.kind === 'job') parts.push({short: `${name} is failing: ${gist(f.error)}`, full: `${name} is failing: ${gist(f.error)}. The bot retries and raises an alert on its own.`});
    else if (f.kind === 'account') parts.push({short: `${name}: account could not be read`, full: `${name}: the account read failed (${gist(f.error)}). Figures for it are unknown, not zero.`});
    else if (FACTS[f.kind]) parts.push(FACTS[f.kind](name, f));
  }
  if (!parts.length) return {short: M.clip(String(e.text || '').split(' · ')[0], 76), full: e.text || '', href, owner: null};
  return {short: sentenceCase(parts[0].short), full: parts.map(p => withDot(sentenceCase(p.full))).join(' '), href, owner: null};
}

// Entries and held-name news split in two: what needs the owner, and what the bot is handling (watching).
export function splitAttention(entries = [], homeOf = () => '#system/health') {
  const needs = [], watching = [];
  for (const e of entries) {
    const item = e.news ? {short: M.clip(e.text, 76), full: e.text, href: e.id, owner: null} : plainEntry(e, homeOf(e));
    (item.owner ? needs : watching).push({...item, key: e.key});
  }
  return {needs, watching};
}
