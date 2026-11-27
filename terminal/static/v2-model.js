// Trader room v2 (docs/product/ui-spec.md, "v2: trader room"): pure data helpers. No DOM here, so node tests cover it.
// The UI reads the backend's fields as named in the spec and never invents money: a missing value is "—", and a
// field the backend does not serve yet is named in a muted "not served yet: <field>" line (`NS`, `notServed`).
import {esc, finite} from './units.js';
import * as U from './units.js';
import {kalshiTickerName} from './names.js';
import {plain, modelName} from './terms.js';
import {positionIdea, ideaLevels, ideaExitAt} from './ai-position.js';
export {aiOnly} from './ai-position.js';

export {esc, finite};

// ---- venues: a fixed order and a fixed colour per venue (validated for colour-vision deficiency on the dark
// panel; a venue keeps its colour on every chart, whatever else is plotted).
export const VENUES = {
  alpaca: {code: 'ALP', name: 'Alpaca', color: '#d95926'},
  kalshi: {code: 'KAL', name: 'Kalshi', color: '#d6c640'},
  okx: {code: 'OKX', name: 'OKX', color: '#3987e5'},
  binance: {code: 'BIN', name: 'Binance', color: '#d55181'},
  bybit: {code: 'BYB', name: 'Bybit', color: '#c98500'},
  hyperliquid: {code: 'HL', name: 'Hyperliquid', color: '#199e70'},
  coinbase: {code: 'CB', name: 'Coinbase', color: '#8b98a9', ref: true},
  kraken: {code: 'KRA', name: 'Kraken', color: '#8b98a9', ref: true},
  polymarket: {code: 'PM', name: 'Polymarket', color: '#8b98a9', ref: true},
};
export const MATRIX = ['alpaca', 'kalshi', 'okx', 'binance', 'bybit', 'hyperliquid', 'coinbase', 'polymarket'];
export const PERPS = ['okx', 'binance', 'bybit', 'hyperliquid'];
export const code = id => VENUES[id]?.code || String(id || '—').slice(0, 3).toUpperCase();
export const venueName = id => VENUES[id]?.name || id || '—';

// Five tabs (docs/product/ui-spec.md "Overhaul 2026-10-30"). A tab holds one or more segments; each segment renders one view.
// Views are the page bodies the app already renders (their ids stay the internal `ui.page`, so entity routes, sources
// and section targets keep working); routes are `#tab[/segment][/id]`. Costs shows the execution view at its probes
// until the Trades page is rebuilt (brief 6).
export const PAGES = [
  {id: 'desk', title: 'Desk', key: '1', q: 'Are we OK, and what happens next?', segments: [{id: '', title: 'Desk', view: 'desk'}]},
  {id: 'markets', title: 'Markets', key: '2', q: 'What is moving, and what does it mean for us?', segments: [{id: '', title: 'Markets', view: 'markets'}]},
  {id: 'trades', title: 'Trades', key: '3', q: 'What did the bot do, what did it cost, and what did it make?', segments: [
    {id: 'today', title: 'Today', view: 'execution'}, {id: 'journal', title: 'Journal', view: 'pnl'}, {id: 'costs', title: 'Costs', view: 'execution', target: 'probes'}]},
  {id: 'research', title: 'Research', key: '4', q: 'Which edges hold up, and what is next?', segments: [{id: '', title: 'Research', view: 'research'}]},
  {id: 'system', title: 'System', key: '5', q: 'Is everything healthy, and how is it set?', segments: [
    {id: 'health', title: 'Health', view: 'system'}, {id: 'settings', title: 'Settings', view: 'settings'}, {id: 'wiki', title: 'Wiki', view: 'wiki'}]},
];
export const VIEWS = [
  {id: 'desk', title: 'Desk', tab: 'desk', q: 'Are we OK, and what happens next?'},
  {id: 'markets', title: 'Markets', tab: 'markets', q: 'What is moving, and what does it mean for us?'},
  {id: 'execution', title: 'Trades', tab: 'trades', segment: 'today', q: 'What did the bot plan, what filled, and what did execution cost?'},
  {id: 'pnl', title: 'Trades', tab: 'trades', segment: 'journal', q: 'What did we make or lose each day, and on which trades?'},
  {id: 'research', title: 'Research', tab: 'research', q: 'Which edges hold up, and what is next?'},
  {id: 'system', title: 'System', tab: 'system', segment: 'health', q: 'Is everything healthy?'},
  {id: 'settings', title: 'System', tab: 'system', segment: 'settings', q: 'What is every switch and limit set to, and where is it changed?'},
  {id: 'wiki', title: 'System', tab: 'system', segment: 'wiki', q: 'Where is it explained?'},
];
export const viewOf = id => VIEWS.find(v => v.id === (id === 'alpha' ? 'research' : id)) || null;
export const tabOf = id => PAGES.find(p => p.id === id) || null;
// The tab and segment a view (plus an optional section target) is shown under.
export function tabFor(view, id = null) {
  const v = viewOf(view);
  if (!v) return {tab: 'desk', segment: ''};
  if (v.id === 'execution' && id === 'probes') return {tab: 'trades', segment: 'costs'};
  return {tab: v.tab, segment: v.segment || ''};
}
// Canonical hash for a view and id: execution → #trades, pnl → #trades/journal, settings → #system/settings. An id that
// collides with a segment name keeps its segment explicit (#trades/today/journal).
export function hashFor(view, id = null) {
  const v = viewOf(view) || VIEWS[0], tab = tabOf(v.tab);
  const segs = tab.segments.map(s => s.id).filter(Boolean);
  const enc = id == null || id === '' ? '' : v.id === 'wiki' ? id.split('/').map(encodeURIComponent).join('/') : encodeURIComponent(id);  // a wiki page name keeps its folder slash
  const first = segs[0];
  if (v.id === 'execution' && id === 'probes') return '#trades/costs';
  const seg = v.segment && (v.segment !== first || segs.includes(id)) ? `/${v.segment}` : '';
  return `#${v.tab}${seg}${enc ? '/' + enc : ''}`;
}

export const STATES = ['PASS', 'INCUBATE', 'AI', 'DEMO', 'SHADOW', 'OVERLAY', 'RESEARCH', 'FAILING'];
// Research sleeves arrive named by their experiment slug ("etf-tsmom-ls-presample-replication"); show them in the words the
// live sleeves use ("ETF momentum L/S presample replication"). The slug stays in the cell's title.
const SLUG_WORDS = {etf: 'ETF', sma: 'SMA', atr: 'volatility', ls: 'L/S', tsmom: 'momentum', ai: 'AI', btc: 'BTC', eth: 'ETH', volmanaged: 'vol-managed',
  cpcv: 'CPCV', hrp: 'HRP', ibs: 'IBS', nws: 'NWS', pfm: 'PFM', fomc: 'FOMC', rsi: 'RSI', rsi2: 'RSI(2)', spy: 'SPY', vrp: 'VRP', vix: 'VIX',
  rs: 'RS', xsmom: 'cross-sectional momentum', statarb: 'stat arb', lowvol: 'low-vol', '52w': '52-week', putwrite: 'put-write'};
export const edgeLabel = name => typeof name === 'string' && /^[a-z0-9]+(-[a-z0-9]+)+$/.test(name)
  ? name.split('-').map((w, i) => { const t = SLUG_WORDS[w] || w; return i ? t : t[0].toUpperCase() + t.slice(1); }).join(' ') : name;
// States that put money (paper or demo) at risk.
export const TRADING = new Set(['PASS', 'INCUBATE', 'AI', 'DEMO', 'OVERLAY']);

// ---- numbers: money and percents are the terminal's shared units (units.js), so v1 and v2 read the same
const abs = Math.abs;
// Money reads in cents, never four decimals (a sub-cent part of a shared position rounds to $0.00).
const money = (v, signed) => {
  if (!finite(v)) return '—';
  const r = U.roundHalfAway(v, abs(v) >= 1000 ? 0 : 2), a = abs(r);  // one rounding, half away from zero; a rounded zero is unsigned (#692)
  return `${r < 0 ? '−' : signed && r > 0 ? '+' : ''}$${a >= 1000 ? a.toLocaleString('en-US') : a.toFixed(2)}`;
};
export const usd = v => money(v, false);
export const sUsd = v => money(v, true);
// "1 venue", "2 venues": a count with its noun, singular for one.
export const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;
export const kUsd = v => U.usdShort(v);
// Every size carries its unit: "$67.9k", "0.52 BTC", "12 contracts", "12 shares"; an unknown unit is "size unknown",
// never a bare number beside a ticker. `symbol` names the coin for a coin quantity.
export function sizeText(quantity, unit, symbol) {
  if (!finite(quantity)) return 'size unknown';
  const q = abs(quantity);
  const coin = String(symbol || '').split('/')[0].replace(/USDT?$/, '');
  switch (unit) {
    case 'usd': return kUsd(q);
    case 'coins': return `${qty(q)}${coin ? ` ${coin}` : ' coins'}`;
    case 'contracts': return `${qty(q)} ${q === 1 ? 'contract' : 'contracts'}`;
    case 'shares': return qty(q); // a stock or ETF ticker's default unit; the old compact form
    default: return 'size unknown';
  }
}
// The unit beside a count, singular for one: "1 share", "12 shares", "0.5 BTC", "1 contract"; a coin is named by its symbol.
export function unitWord(count, unit, symbol) {
  const one = finite(count) && abs(count) === 1;
  if (unit === 'coins') return String(symbol || '').split(/[-/]/)[0].replace(/USDT?$/, '') || (one ? 'coin' : 'coins');
  if (unit === 'contracts') return one ? 'contract' : 'contracts';
  return one ? 'share' : 'shares';
}
// A signed count with its unit ("−419.02 PEPE", "+1 share"); never a bare number beside a strategy's name.
export const signedSize = (count, unit, symbol, dp = 2) => `${sNum(count, dp)} ${unitWord(count, unit, symbol)}`;
// Unit of an order's `qty` (the notional path is dollars): an explicit unit, else a pair symbol is coins, else shares.
export const orderQtyUnit = o => o?.qty_unit || (String(o?.symbol || '').includes('/') ? 'coins' : 'shares');
export const skUsd = v => U.usdShort(v, {signed: true});
// Round the served decimal once (half away from zero), before formatting or tone.
// Decimal shifting avoids binary ties such as 0.35 percent becoming 0.3 percent.
export function roundedMagnitude(v, dp = 1, scale = 100) {
  const rounded = U.roundHalfAway(v, dp, scale);
  return rounded === null ? null : Math.abs(rounded);
}
const percentage = (v, dp, signed, scale = 100) => {
  const rounded = roundedMagnitude(v,dp,scale);
  return rounded === null ? '—' : `${rounded && v < 0 ? '−' : rounded && signed && v > 0 ? '+' : ''}${rounded.toFixed(dp)}%`;
};
export const pct = (v, dp = 1) => percentage(v,dp,false);
export const sPct = (v, dp = 1) => percentage(v,dp,true);
export const sPctFromPercent = (v, dp = 1) => percentage(v,dp,true,1);
export const bp = (v, dp = 1) => U.num(v, dp);
export const sBp = (v, dp = 1) => U.num(v, dp, {signed: true});
export const cents = (p, dp = 0) => finite(p) ? `${U.num(p, dp, {scale: 100})}¢` : '—';
export const num = (v, dp = 2) => U.num(v, dp);
// Percentage points, signed: the unit of "ahead of T-bills" on Research and the April test.
export const pp = x => `${x * 100 >= 0 ? '+' : '−'}${num(Math.abs(x * 100), 2)} pp`;
export const roundHalfAwayUnit = (v, dp = 2) => U.roundHalfAway(v, dp);
export const sNum = (v, dp = 2) => U.num(v, dp, {signed: true});
export function price(v) {
  if (!finite(v)) return '—';
  const a = abs(v), dp = a >= 10000 ? 0 : a >= 10 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 5 : 8;
  return v.toLocaleString('en-US', {minimumFractionDigits: Math.min(dp, 2), maximumFractionDigits: dp});
}
// Quantities: millions of a meme coin read "63.7M" (the full figure in the cell's title), so a qty cell stays one line.
// Dust below a millionth reads "≈0" (the exact amount stays in the cell's title), never JavaScript's "4e-9"; it fits
// the narrowest shares column, where "<0.000001" clipped.
export const qty = v => !finite(v) ? '—' : abs(v) >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : abs(v) >= 1000 ? Math.round(v).toLocaleString('en-US') : abs(v) >= 1 ? String(+v.toFixed(3))
  : v !== 0 && abs(v) < 1e-6 ? '≈0' : String(+v.toPrecision(3));
// Default values are fractional percentages displayed to one decimal. Callers displaying
// raw units supply their precision and scale so a rounded zero never carries a sign color.
export const tone = (v, dp = 1, scale = 100) => !finite(v) ? 'na'
  : roundedMagnitude(v,dp,scale) === 0 ? '' : v > 0 ? 'up' : 'down';

// ---- time (Israel time, with ET where US hours matter)
// "Now" for ages and staleness. A dev replay of a saved snapshot measures ages from the snapshot's own time.
let nowFn = () => Date.now();
export const NOW = () => nowFn();
export const setNow = fn => { nowFn = fn || (() => Date.now()); };
const fmt = (t, tz, opts) => new Date(t).toLocaleString('en-GB', {timeZone: tz, ...opts});
export const hmIL = v => { const t = Date.parse(v); return Number.isFinite(t) ? fmt(t, 'Asia/Jerusalem', {hour: '2-digit', minute: '2-digit'}) : '—'; };
// Provenance of machine-written text (ADR 0014 rule 3): routine, model, run time (UTC then IL) and prompt version in
// one plain line. Anything not served reads "unknown"; nothing is inferred. Only a full ISO time counts as a run time.
const provUtcDay = new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', day: '2-digit', month: 'short'});
const provUtcHm = new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', hour: '2-digit', minute: '2-digit'});
export const promptOf = doc => { const v = doc?.prompt_version ?? doc?.prompt_commit; return typeof v === 'string' && v.trim() ? v.trim() : null; };
export function provenance({routine, model, at, prompt} = {}) {
  const text = v => typeof v === 'string' && v.trim() ? v.trim() : null;
  const t = typeof at === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(at) ? Date.parse(at) : NaN;
  const run = Number.isFinite(t) ? `run ${provUtcDay.format(t)} ${provUtcHm.format(t)} UTC · ${provUtcDay.format(t) === dayIL(at) ? '' : `${dayIL(at)} `}${hmIL(at)} IL` : 'run time unknown';
  return [text(routine) || 'routine unknown', modelName(text(model)) || 'model unknown', run, text(prompt) ? `prompt ${text(prompt)}` : 'prompt unknown'].join(' · ');
}
export const hmET = v => { const t = Date.parse(v); return Number.isFinite(t) ? fmt(t, 'America/New_York', {hour: '2-digit', minute: '2-digit'}) + ' ET' : '—'; };
export const dayIL = v => { const t = Date.parse(v); return Number.isFinite(t) ? fmt(t, 'Asia/Jerusalem', {day: '2-digit', month: 'short'}) : '—'; };
// A calendar day as served ("2026-12-07") as "7 Dec", with the year when it is not the current one; never moved by a time zone.
export const shortDay = v => {
  const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(v || ''), t = m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) : NaN;
  return Number.isFinite(t) ? fmt(t, 'UTC', {day: 'numeric', month: 'short', ...(+m[1] === new Date(NOW()).getUTCFullYear() ? {} : {year: 'numeric'})}) : '—';
};
// A time in a one-line row: "17:00" today (Israel), else "Mon 17:00", so a planned session is never read as today.
// A fill side as a trader reads it: Alpaca's sell_short is SHORT and buy_to_cover is COVER, never the raw enum.
const SIDES = {buy: 'BUY', sell: 'SELL', sell_short: 'SHORT', buy_to_cover: 'COVER'};
export const sideLabel = side => SIDES[String(side ?? '').toLowerCase()] || String(side ?? '—').toUpperCase();
export const sideLong = side => ['buy', 'buy_to_cover'].includes(String(side ?? '').toLowerCase());
// Served free text (an error, a plan note, a skip reason) can carry a raw zoned ISO time; the page reads it on its own
// clock ("since 21 Oct 09:34 IL") and the raw text stays in the element's title.
export const isoTimes = t => typeof t === 'string' ? t.replace(/\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)/g,
  iso => Number.isFinite(Date.parse(iso)) ? `${dayIL(iso)} ${hmIL(iso)} IL` : iso) : t;
export function whenIL(v, now = NOW()) {
  const t = Date.parse(v);
  if (!Number.isFinite(t)) return '—';
  const day = x => fmt(x, 'Asia/Jerusalem', {year: 'numeric', month: '2-digit', day: '2-digit'});
  const hm = fmt(t, 'Asia/Jerusalem', {hour: '2-digit', minute: '2-digit'});
  return day(t) === day(now) ? hm : `${fmt(t, 'Asia/Jerusalem', {weekday: 'short'})} ${hm}`;
}
export const age = (v, now = NOW()) => U.age(v, now);
export const ago = (v, now = NOW()) => U.ago(v, now);
export function until(v, now = NOW()) {
  const t = Date.parse(v);
  if (!Number.isFinite(t)) return '';
  const s = (t - now) / 1000;
  return s <= 0 ? 'due' : s < 5400 ? `in ${Math.round(s / 60)}m` : s < 172800 ? `in ${Math.round(s / 3600)}h` : `in ${Math.round(s / 86400)}d`;
}

// Visible times share IL; native venue time is retained for titles, never inferred for undated values.
export function displayTime(value, venue = 'equity', now = NOW()) {
  const t = Date.parse(value);
  if (!Number.isFinite(t)) return {text:'time unavailable', title:'Time unavailable'};
  if (/^\d{4}-\d{2}-\d{2}$/.test(String(value))) return {text:new Date(`${value}T12:00:00Z`).toLocaleDateString('en-US',{month:'short',day:'numeric',timeZone:'UTC'}), title:`${value} · estimated date`};
  const native = venue === 'crypto' ? `${fmt(t,'UTC',{weekday:'short',hour:'2-digit',minute:'2-digit'})} UTC`
    : `${fmt(t,'America/New_York',{weekday:'short',hour:'2-digit',minute:'2-digit'})} ET`;
  return {text:`${whenIL(value,now)} IL`, title:`${value} · ${native}`};
}

// ---- served or not: a key the payload lacks is "not served yet"; a key that is present but null is the backend
// saying it has no value (spec: "a field the backend cannot fill is null").
export const has = (o, k) => o != null && typeof o === 'object' && Object.prototype.hasOwnProperty.call(o, k);
export const NS = {
  alphas: 'alphas[]', exposure: 'book.exposure', venues: 'venues[]', cross: 'cross_venue.rows', events: 'cross_venue.events',
  crossSeries: '/api/markets/cross series', health: 'marketdata.health', fills: 'fill mainnet_mid, slip_bps, alpha',
  board: 'leaderboard.experiments[].venues, .family, .stage', equity: v => `/api/equity?venue=${v}`, account: k => `accounts.${k}`,
};
export const alphasServed = desk => Array.isArray(desk?.alphas);
export const exposureServed = desk => Array.isArray(desk?.book?.exposure);
export const venuesServed = desk => Array.isArray(desk?.venues);
export const crossServed = desk => Array.isArray(desk?.cross_venue?.rows);
export const eventsServed = desk => Array.isArray(desk?.cross_venue?.events);
export const healthServed = system => Array.isArray(system?.marketdata?.health);
// Fill rows carry the slippage fields once the backend records them (one row with a slippage key is enough).
export const fillsServed = fills => (fills || []).some(f => has(f, 'slip_bps') || has(f, 'slip_c') || has(f, 'mainnet_mid'));
export const boardServed = board => (board?.experiments || []).some(e => has(e, 'stage') || has(e, 'venues') || has(e, 'family'));
// A venue's equity curve. Today's endpoint ignores parameters it does not know and answers with Alpaca's curve, so
// another venue's curve counts only when the response names that venue.
export const equityServed = (e, venue) => Array.isArray(e?.points) && (venue === 'alpaca' ? !e.venue || e.venue === 'alpaca' : e.venue === venue);
// The cross-venue series of one symbol (the new `series` on /api/markets/cross; today's endpoint has quotes only).
export const crossSeriesServed = d => !!d && typeof d === 'object' && !!d.series && typeof d.series === 'object';
const points = xs => Array.isArray(xs) && xs.length > 0;
const anyPoints = m => Object.values(m || {}).some(points);
// One symbol's detail for the Markets charts: the 1D response (prices, deviations, brackets) with the 7D funding
// series beside it. `hasPrices`/`hasFunding` say whether any history is recorded yet (none in the first minutes
// after a deploy); null when the endpoint does not serve the series at all.
export function crossDetailOf(day, week) {
  if (!crossSeriesServed(day)) return null;
  const funding = crossSeriesServed(week) ? week.series.funding_ann || {} : null;
  return {...day, funding7d: funding, hasPrices: points(day.series.ref) || anyPoints(day.series.dev_bps), hasFunding: anyPoints(funding)};
}
// Every v2 field a page reads that the payloads do not carry yet: the page's not-served lines, and the tests.
export function notServed(page, {desk = null, research = null, system = null, fills = null} = {}) {
  const out = [];
  if (page === 'desk') {
    if (!exposureServed(desk)) out.push(NS.exposure);
    for (const k of missingAccounts(desk)) out.push(NS.account(k));
  } else if (page === 'alpha') { if (!alphasServed(desk)) out.push(NS.alphas); }
  else if (page === 'markets') { if (!crossServed(desk)) out.push(NS.cross); if (!eventsServed(desk)) out.push(NS.events); }
  else if (page === 'execution') { if (!has(desk, 'venues')) out.push(NS.venues); if (fills && fills.length && !fillsServed(fills)) out.push(NS.fills); }
  else if (page === 'research') { if (research && !boardServed(research.leaderboard)) out.push(NS.board); }
  else if (page === 'system') { if (system && !healthServed(system)) out.push(NS.health); }
  return out;
}

// Anything built from fixture data carries `fixture: true` (the synthetic QA desk); the UI labels it.
export const isFixture = (...xs) => xs.some(x => x && typeof x === 'object' && (x.fixture === true || (Array.isArray(x) && x.some(y => y?.fixture === true))));
export const SNAPSHOT_UNAVAILABLE = 'Unavailable in approved snapshot';

export const clip = (s, n) => { const t = String(s ?? ''); return t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t; };

// ---- header: real accounts only (never the simulated Kalshi paper book, never a demo's play-money total)
export const NEW_ACCOUNTS = [['okx_demo', 'okx'], ['binance_testnet', 'binance'], ['bybit_demo', 'bybit']];
// Until `accounts.okx_demo` is served, the OKX demo account is today's `accounts.perps` (venue okx_demo): its USDT
// `equity`, never `total_equity` (the demo's play money, AGENTS.md), and `totals.perps.open_pl` from the pulse.
function okxToday(a, t) {
  const p = a?.perps;
  if (!p || typeof p !== 'object' || (p.venue && p.venue !== 'okx_demo')) return null;
  const failed = !!p.error || !!(p.status && p.status !== 'ok');
  return {env: p.env || 'demo', at: failed ? null : p.at, failed_at: failed ? p.failed_at || null : null, equity: failed ? null : p.equity, open_pl: failed ? null : t?.perps?.open_pl ?? null, day_pl: null,
    error: failed ? 'source failed' : null, keys: true, label: p.label || t?.perps?.label || null};
}
// Demo perps (OKX demo, Bybit demo; AGENTS.md, UI_SPEC "Perps (OKX demo)"): their P&L is demo fills, not evidence of an
// edge. Every chip, position and fill on these venues carries the tag, with the payload's own `label` in its title,
// and their P&L is kept out of any total that would mix it with Alpaca paper or Kalshi demo money.
export const NOT_EVIDENCE = 'Demo account — not counted in results';
export const DEMO_PERPS = new Set(['okx', 'okx_demo', 'bybit', 'bybit_demo', 'kalshi_demo_perps']);
export const notEvidence = x => !!x && (DEMO_PERPS.has(x.venue) || /not evidence/i.test(String(x.label || '')));
export const evidenceTitle = x => x?.label && /not evidence/i.test(x.label) ? x.label : `${venueName(String(x?.venue || '').replace(/_demo$/, ''))} demo: demo fills, not evidence of an edge`;
export const missingAccounts = desk => NEW_ACCOUNTS.map(([k]) => k).filter(k => !has(desk?.accounts, k) && !(k === 'okx_demo' && okxToday(desk?.accounts, {})));
// Kalshi's account value: `equity_usd` (cash + positions at their marks, #107) where served, else the cash balance.
export const balanceOf = b => finite(b) ? b : finite(b?.equity_usd) ? b.equity_usd : finite(b?.total_usd) ? b.total_usd : null;
// The Kalshi demo read failed, in the desk or in a newer pulse (the pulse refreshes between desk reads): {error,
// failed_at, last_ok_at} or null. A pulse failure older than the desk's own good read is history, not the state.
export function kalshiFailure(desk, pulse = null) {
  const kal = desk?.accounts?.kalshi_demo, t = pulse?.totals?.kalshi_demo;
  if (kal?.error) return {error: kal.error, failed_at: kal.failed_at || null, last_ok_at: kal.last_ok_at || null};
  if (t?.error && !(Date.parse(kal?.at) > Date.parse(t.failed_at))) return {error: t.error, failed_at: t.failed_at || null, last_ok_at: t.last_ok_at || null};
  return null;
}
// The one rule for "this account's read failed": the account itself carries an error or a failed status, or the pulse
// reports a failure that no newer good account snapshot (`asOf`) supersedes. Pass the pulse total of the same venue.
const ACCOUNT_FAILED_STATUS = ['failed', 'error', 'read_failed'];
export function accountReadFailed(account, pulseTotal = null) {
  if (account?.error || ACCOUNT_FAILED_STATUS.includes(account?.status)) return true;
  return !!pulseTotal?.error && !(Date.parse(account?.asOf) > Date.parse(pulseTotal.failed_at));
}
// The Alpaca paper account is missing from a served desk: its read failed (lab/trading/live_view.py status() keeps only the error),
// so its positions are unknown, not zero.
export const alpacaMissing = desk => !!desk?.accounts && typeof desk.accounts === 'object' && desk.accounts.alpaca_strategy == null;
// The venue the perps job trades (`hedge.venue` / `accounts.perps.venue`, 'okx_demo' -> 'okx'), or null.
const perpsVenue = desk => String(desk?.hedge?.venue || desk?.accounts?.perps?.venue || '').replace(/_demo$/, '') || null;
export function accountChips(desk, pulse = null) {
  const a = desk?.accounts || {}, t = pulse?.totals || {};
  const alp = a.alpaca_strategy, kal = a.kalshi_demo, kf = kalshiFailure(desk, pulse);
  const chips = [
    {venue: 'alpaca', env: 'paper', value: t.alpaca?.equity ?? alp?.equity, day: t.alpaca?.day_pl ?? alp?.dayChangeUSD, open: t.alpaca?.open_pl ?? null,
      // No account in the payload (the account job's Alpaca read failed): "no read", never an empty account.
      error: alp?.status && alp.status !== 'current' ? alp.status : alpacaMissing(desk) ? 'no read' : null, at: alp?.asOf},
    // A failed read has no value and no read time: the chip says "source failed" with the last good read's time.
    kf ? {venue: 'kalshi', env: 'demo', value: null, day: null, open: null, error: 'source failed', at: null, failedAt: kf.failed_at, lastOkAt: kf.last_ok_at, why: kf.error}
      : {venue: 'kalshi', env: 'demo', value: balanceOf(t.kalshi_demo?.balance) ?? balanceOf(kal?.balance), day: null, open: t.kalshi_demo?.open_pl ?? null, error: null, at: kal?.at},
  ];
  for (const [key, venue] of NEW_ACCOUNTS) {
    const x = a[key] && typeof a[key] === 'object' ? a[key] : key === 'okx_demo' ? okxToday(a, t) : null;
    if (!x) continue;
    // Explicit book-truth provenance is required. Seed drift is not an account
    // return, and zero observed orders cannot establish a reference-only venue.
    if (venue === 'binance' && x.status === 'reference_only' && !x.error && x.keys !== false
      && Array.isArray(x.positions) && x.positions.length === 0) continue;
    // The Binance testnet is pre-funded: its chip is the P&L since the baseline, never a balance (UI_SPEC header).
    chips.push({venue, env: x.env, value: venue === 'binance' ? null : x.equity, baseline: x.baseline_pl, day: x.day_pl, open: x.open_pl,
      error: x.keys === false ? 'no keys' : x.error ? 'source failed' : null, at: x.error ? null : x.at, failedAt: x.error ? x.failed_at || null : null,
      lastOkAt: x.error ? x.last_ok_at || null : null, why: x.error && x.keys !== false ? x.error : null, fixture: x.fixture === true, label: x.label || null});
  }
  // Order (below 1280 px only the first two show): Alpaca paper, then the accounts that hold positions, then the
  // rest, then demo perps (demo, not evidence), and a failed read last; the larger account first within a group.
  const held = {alpaca: (a.positions_index || a.alpaca_positions || []).length, kalshi: kf ? 0 : (kal?.positions || []).length,
    okx: ((a.okx_demo && typeof a.okx_demo === 'object' ? a.okx_demo : a.perps)?.positions || []).length,
    binance: (a.binance_testnet?.positions || []).length, bybit: (a.bybit_demo?.positions || []).length};
  // An idle venue carries no information for a decision: no positions, no orders in 24 h, nothing since its baseline,
  // and not the venue the perps job trades. It folds into the "+N" button, after everything else (audit #8).
  const orders = new Map((desk?.venues || []).map(v => [v.id, v.orders_24h]));
  const idle = c => c.venue !== 'binance' && !['alpaca', 'kalshi'].includes(c.venue) && !c.error
    && Array.isArray(a[NEW_ACCOUNTS.find(([,venue]) => venue === c.venue)?.[0]]?.positions)
    && !held[c.venue] && orders.get(c.venue) === 0 && perpsVenue(desk) !== c.venue
    && !(finite(c.baseline) && c.baseline !== 0) && !(finite(c.open) && c.open !== 0);
  const group = c => c.idle ? 5 : c.error ? 4 : c.venue === 'alpaca' ? 0 : notEvidence(c) ? 3 : held[c.venue] ? 1 : 2;
  const size = c => finite(c.value) ? c.value : finite(c.baseline) ? 1 : 0;
  return chips.map((c, i) => ({...c, code: code(c.venue), rank: i, positions: held[c.venue] || 0})).map(c => ({...c, idle: idle(c)}))
    .sort((x, y) => group(x) - group(y) || y.positions - x.positions || size(y) - size(x) || x.rank - y.rank);
}

// The AI-ideas sleeve's mandatory stop and optional target for a symbol (from the idea's entry and percents). They
// apply only to a position the AI sleeve owns alone (owners exactly ['ai-ideas']): on a symbol a trend sleeve also
// holds, the AI stop would read as a stop on the whole position (#80, #75 risk review).
const normSym = s => String(s ?? '').toUpperCase().replace(/[/-]/g, '');
export function aiLevels(desk, symbol, owners, side, cls) {
  const idea = positionIdea(desk, symbol, owners, side, cls);
  return idea?.status === 'open' ? ideaLevels(idea) : {};
}
// The desk analyst's latest review of a symbol ({verdict, why, at}), else null.
export function analystReview(desk, symbol) {
  const r = desk?.analyst?.reviews, it = (r?.items || []).find(x => x && normSym(x.symbol) === normSym(symbol));
  return it ? {verdict: it.verdict, why: it.why || '', at: it.at || r.at || null} : null;
}

// ---- alphas
export function filterAlphas(alphas, {venue = 'all', state = 'all'} = {}) {
  return (alphas || []).filter(a => (venue === 'all' || (a.venues || []).some(v => v.id === venue)) && (state === 'all' || a.state === state));
}
// A forward record's P&L with its unit on the face (audit #4: one column held %, $/contract and return per $1 with no
// unit): a sleeve's cumulative return in %, a scanner's summed net per contract ("$/ct"), per $1
// set or per $1 of notional. `unitText` is the unit in words, for the cell's title.
export const FWD_UNITS = {return: ['%', 'cumulative return since go-live'], 'USD per contract': ['¢/ct', 'mean net cents per contract over settled signals'],
  'USD per $1 set': ['$/set', 'mean net US dollars per $1 set'], 'return per $1 notional': ['/$1', 'mean net return per $1 of notional']};
export const unitText = u => FWD_UNITS[u]?.[1] || u || 'unit not served';
export function fwdPnl(f) {
  if (f?.unit === 'USD per contract') return finite(f.mean) ? `${sNum(f.mean * 100, 2)}¢/ct` : 'mean unavailable';
  if (f?.unit === 'USD per $1 set') return finite(f.mean) ? `${sUsd(f.mean)}/set` : 'mean unavailable';
  if (f?.unit === 'return per $1 notional') return finite(f.mean) ? `${sPct(f.mean,1)}/$1` : 'mean unavailable';
  if (!finite(f?.pnl)) return '—';
  if (f.unit === 'return') return sPct(f.pnl, 2);
  if (f.unit === 'USD per contract' || f.unit === 'USD per $1 set') return `${sUsd(f.pnl)}${f.unit === 'USD per contract' ? '/ct' : '/set'}`;
  if (f.unit === 'return per $1 notional') return `${sPct(f.pnl, 1)}/$1`;
  return `${sNum(f.pnl)}${f.unit ? ` ${f.unit}` : ''}`;
}
// The AI-ideas dollars as one identity (#3008): closed gross less costs is the realized P&L, plus the open mark is the
// net, and the net over the budget is the return in the Record column. A missing open mark is said, never counted as 0.
export const aiIdentity = u => u ? `Closed ${sUsd(u.gross)} − costs ${usd(u.costs)} = ${sUsd(u.realized)} realized; open ${finite(u.open) ? sUsd(u.open) : 'unavailable'}; `
  + `net ${finite(u.net) ? sUsd(u.net) : 'unavailable'}${finite(u.budget) ? ` on a ${usd(u.budget)} budget` : ''}` : '';
// A reconciled fill return is the headline; a model fallback always names its basis.
export function forwardHeadline(a, desk = null) {
  const f = a?.forward || {}, ff = a?.forward_fill;
  if (a?.id === 'ai-ideas' && f.usd) {  // #3008: the return on its budget, and the dollars it is made of (one identity)
    return {text: `${finite(f.pnl) ? sPct(f.pnl, 2) : 'return unavailable'} · ${finite(f.usd.net) ? `${sUsd(f.usd.net)} net` : 'net unavailable'}`, value: finite(f.pnl) ? f.pnl : null,
      secondary: aiIdentity(f.usd), title: `${f.return_basis || 'net P&L over budget'}. ${aiIdentity(f.usd)}`};
  }
  if (f.unit === 'return') {
    const reconciled = ff?.status === 'reconciled' && finite(ff.pnl) && ff.meta?.status !== 'failed';
    // Reconciliation and source freshness are independent: an old reconciled value
    // remains a fill observation, but cannot carry a fresh/green presentation.
    const sourceStatus = ff?.meta?.status;
    const sourceWarning = ff && sourceStatus !== 'ok'
      ? ({stale:'STALE',failed:'SOURCE FAILED',missing:'SOURCE MISSING'}[sourceStatus] || 'FRESHNESS UNKNOWN') : null;
    const degraded = !!ff && (!!sourceWarning || ff.status === 'unavailable' || !ff.pnl_at || !FILL_STATUS[ff.status]);
    const provenance = ff ? [
      `Fill source ${sourceStatus || 'unknown'}${ff.meta?.reason ? `: ${ff.meta.reason}` : sourceStatus ? '' : ': no freshness status served'}`,
      ff.meta?.source, ff.meta?.basis, ff.meta?.basis_reason,
    ].filter(Boolean).join(' · ') : '';
    return {text: `${sPct(reconciled ? ff.pnl : f.pnl, 2)} ${reconciled ? 'fill' : 'model'}`, value: reconciled ? ff.pnl : f.pnl,
      fillStatus: ff ? FILL_STATUS[ff.status]?.[0] || 'UNKNOWN' : null, fillAt: ff?.pnl_at || null,
      fillClass: degraded ? 'st-warn' : FILL_STATUS[ff?.status]?.[1], sourceWarning, degraded,
      title: `Planned value ${sPct(f.pnl, 2)} drives loss limits. Actual value ${ff?.status || 'unavailable'}${ff?.pnl_at ? ` on ${ff.pnl_at}` : ''}${ff?.reason ? `: ${ff.reason}` : ''}.${provenance ? ` ${provenance}.` : ''}`};
  }
  if (['USD per contract','USD per $1 set','return per $1 notional'].includes(f.unit)) {
    const cards = desk?.scorecards;
    const card = Array.isArray(cards) ? cards.find(c => c.scanner === a.id || c.id === a.id) : cards?.[a.id];
    const signals = f.signals || f, mean = has(signals,'mean') ? signals.mean : card?.mean_pnl;
    const events = has(signals,'events') ? signals.events : card?.events, n = signals.n ?? card?.resolved;
    const sample = `${events ?? '—'} events / ${n ?? '—'} ct`;
    const signalText = `${fwdPnl({...f,mean})} · ${sample}`;
    const statistic = finite(events) && events >= 10 ? `t ${sNum(signals.t ?? card?.t_stat,2)}` : 'insufficient events for t';
    const fills = f.fills;
    return {text: fills ? `${finite(fills.net_usd) ? sUsd(fills.net_usd) : 'Net unavailable'} on ${finite(fills.trades) ? fills.trades : 'unknown'} demo trades` : signalText,
      secondary: fills ? `Signals: ${signalText}` : null, value: fills ? finite(fills.net_usd) ? fills.net_usd : null : finite(mean) ? mean : null,
      title:`${unitText(f.unit)} · ${sample} · ${statistic}. Signals and demo fills are separate records; summed signal P&L ${sUsd(f.pnl)}.`};
  }
  return {text:fwdPnl(f),value:f.pnl,title:unitText(f.unit)};
}
export const venueRole = (a, id) => (a?.venues || []).find(v => v.id === id)?.role || null;
export function structureText(a) {
  const ex = (a?.venues || []).filter(v => v.role === 'execute').length, ref = (a?.venues || []).filter(v => v.role === 'reference').length;
  return {single: 'single venue', pair: 'pair', arb: 'arbitrage', hedge: 'hedge'}[a?.structure] || (ex > 1 ? 'multi-venue' : ref ? 'pair' : 'single venue');
}
// A user allocation cap on an alpha (``alphas[].cap``), one line: "capped at 10% by the user (2026-09-26)".
export const capText = c => c && finite(c.max) ? `capped at ${pct(c.max, 0)} by the ${c.by || 'user'}${c.decided ? ` (${c.decided})` : ''}` : '';
export function gateText(g) {
  if (!g) return '';
  if (typeof g.value === 'string') return `${g.label}: ${g.value} → ${g.need}`;
  if (g.label.includes('drawdown')) return `${g.label}: ${pct(g.value)} of ${pct(g.need, 0)}`;
  if (g.label.startsWith('t')) return `${g.label}: t ${sNum(g.value)}`;
  if (g.label.startsWith('net')) return `${g.label}: ${sNum(g.value)}`;
  return `${g.label}: ${g.value} / ${g.need}`;
}
// A total of a column: null when any row's figure is unknown (never a partial sum).
export const total = (rows, k) => rows.length && rows.every(r => finite(r[k])) ? rows.reduce((s, r) => s + r[k], 0) : rows.length ? null : 0;
// Positions on every real account, in one shape. `alpha` is the owner the backend reports: Alpaca `owners`,
// the Kalshi ticker's source scanner (`kalshi_trading.sources`, else the bot's own demo order) and the new
// venues' `alpha`. `alphaId` null returns the positions no known alpha owns.
// Alpaca rows come from `positions_index` (every position; `alpaca_positions` holds only the largest few), and the
// pulse's `positions` refresh open and day P&L between desk reads. Until `alphas[]` is served, an orphan is a
// position its venue reports no owner for.
const PULSE_VENUE = {alpaca: 'alpaca', kalshi_demo: 'kalshi', okx_demo: 'okx', binance_testnet: 'binance', bybit_demo: 'bybit'};
export function allPositions(desk, pulse = null) {
  const a = desk?.accounts || {}, out = [];
  const served = alphasServed(desk), known = new Set((desk?.alphas || []).map(x => x.id));
  const missingOwners = p => p.owners === null;
  const full = new Map((a.alpaca_positions || []).map(p => [p.symbol, p]));
  for (const p of Array.isArray(a.positions_index) ? a.positions_index : a.alpaca_positions || []) {
    const f = full.get(p.symbol) || {};
    const avg = f.avg_entry_price ?? p.avg_entry_price ?? (finite(p.cost_basis) && finite(p.qty) && p.qty ? abs(p.cost_basis / p.qty) : null);
    const side = String(p.side || (p.qty < 0 ? 'short' : 'long')).toLowerCase();
    out.push({venue: 'alpaca', symbol: p.symbol, side, qty: finite(p.qty) ? abs(p.qty) : p.qty,
      avg, mark: p.current_price ?? f.current_price, value: p.market_value, pnl: p.unrealized_pl, day: p.unrealized_intraday_pl,
      stop: p.sl ?? f.sl ?? aiLevels(desk, p.symbol, p.owners, side, p.asset_class).stop ?? null,
      owners: p.owners || [], ownershipMissing: missingOwners(p), cls: p.asset_class, assetName: p.name ?? f.name ?? null});
  }
  const sources = desk?.kalshi_trading?.sources || {};
  const orderSource = t => (desk?.kalshi_trading?.orders || []).find(o => o.ticker === t)?.scanner;
  // A failed Kalshi read (the desk's, or a newer pulse's) shows no bets: never an older desk payload's rows (#80).
  for (const p of (a.kalshi_demo && !kalshiFailure(desk, pulse) ? a.kalshi_demo.positions : null) || []) {
    const s = sources[p.ticker] || orderSource(p.ticker);
    out.push({venue: 'kalshi', symbol: p.ticker, name: p.name, side: String(p.side || '').toLowerCase(), qty: p.contracts, avg: p.avg_price, mark: p.mark, value: p.value,
      pnl: p.pnl, day: null, stop: null, owners: Array.isArray(p.owners) ? p.owners : missingOwners(p) ? [] : s ? [s] : [], ownershipMissing: missingOwners(p), cls: 'event', close_at: p.close_time});
  }
  // The new venues' positions list their `owners` (alpha ids): one position shared by several alphas (the sleeves'
  // perps mirror) lists them all and shows under each; an empty list is an orphan. A payload without `owners` names
  // one `alpha`; its perp with a null alpha is shared in some way the payload does not say, so it gets a "Shared
  // perps" row rather than an orphan flag.
  for (const [key, venue] of NEW_ACCOUNTS) {
    const cls = venue === 'binance' ? 'spot' : 'perp';
    for (const p of a[key]?.positions || []) {
      const listed = Array.isArray(p.owners);
      out.push({venue, symbol: p.symbol, side: p.side, qty: p.qty, avg: p.avg, mark: p.mark, value: p.value, pnl: p.pnl, day: null, stop: null,
        owners: listed ? p.owners.filter(Boolean) : missingOwners(p) ? [] : p.alpha ? [p.alpha] : [], ownershipMissing: missingOwners(p), shared: !listed && !missingOwners(p) && !p.alpha && cls === 'perp', cls, fixture: p.fixture === true,
        label: p.label || a[key]?.label || null});
    }
  }
  // Today's OKX demo perps (`accounts.perps`) until `accounts.okx_demo` is served. Their owner is the perps job (its
  // `purpose`: the hedge and the sleeve mirror), not an alpha.
  const okx = a.okx_demo && typeof a.okx_demo === 'object' ? null : okxToday(a, {});
  for (const p of okx && !okx.error ? a.perps.positions || [] : []) {
    const long = String(p.side || '').toLowerCase() === 'long';
    out.push({venue: 'okx', symbol: p.ticker || p.symbol, name: p.name, side: long ? 'long' : 'short', qty: p.coins ?? p.contracts, qtyUnit: p.coins != null ? 'coins' : p.contracts != null ? 'contracts' : null, avg: p.entry_price, mark: p.mark,
      value: finite(p.notional) ? (long ? 1 : -1) * abs(p.notional) : null, pnl: p.pnl, day: null, stop: null, owners: Array.isArray(p.owners) ? p.owners : [], ownershipMissing: missingOwners(p), purpose: p.purpose || null, cls: 'perp',
      label: p.label || a.perps.label || null});
  }
  const live = new Map((pulse?.positions || []).map(p => [`${PULSE_VENUE[p.venue] || p.venue}|${p.symbol}`, p]));
  return out.map(p => {
    const lp = live.get(`${p.venue}|${p.symbol}`);
    const q = lp ? {...p, pnl: finite(lp.open_pl) ? lp.open_pl : p.pnl, day: finite(lp.day_pl) ? lp.day_pl : p.day} : p;
    if (q.ownershipMissing) return {...q, owners: [], ownershipMissing: true, shared: false, purpose: null, stop: null,
      demo: notEvidence(q), orphan: false};
    return {...q, demo: notEvidence(q), orphan: !q.shared && (served ? !q.owners.some(o => known.has(o)) : !q.owners.length && !q.purpose)};
  });
}
// The drawer's Alpaca position: the broker row's risk facts with the figures of the `allPositions` row on top, so the
// drawer and the Desk row show one mark, one value, one open P&L and one day P&L (the pulse's newer P&L included).
export function drawerPosition(p, raw) {
  if (!raw) return null;
  const cost = finite(p.avg) && finite(p.qty) ? abs(p.avg * p.qty) : null;
  return {...raw, current_price: p.mark, market_value: p.value, unrealized_pl: p.pnl, unrealized_intraday_pl: p.day,
    unrealized_plpc: finite(p.pnl) && cost ? p.pnl / cost : raw.unrealized_plpc};
}
// News on held names, as served and never recomputed: `held` on an intel story, or exposure on a market-read story. Markets is
// the home of the news (held stories marked; the order is the service's `score`, which already adds points for held names and
// their exposure, so there is no second sort here); the Desk shows the served held-name alerts (`intel.alerts`, importance 2 or more)
// in Needs you and otherwise one link chip with the count.
const records = v => Array.isArray(v) ? v.filter(x => x && typeof x === 'object' && !Array.isArray(x)) : [];
export const newsHeld = n => n?.held === true || (finite(n?.exposure_usd) && n.exposure_usd > 0);
export function newsRows(read, desk) {
  const ranked = records(read?.today?.top_news);
  return ranked.length ? ranked : records(desk?.intel?.news).map(n => ({...n, published_at: n.published_at ?? n.at}));
}
export const holdingsAlerts = desk => records(desk?.intel?.alerts).filter(a => typeof a.text === 'string' && a.text.trim());
export function heldStoryCount(read, desk, now = NOW()) {
  return newsRows(read, desk).filter(n => newsHeld(n) && !(Number.isFinite(Date.parse(n.published_at)) && now - Date.parse(n.published_at) > 24 * 3600e3)).length;
}
// Short names for one-line cells (the id or full name goes in the title).
export const SHORT = {'crypto-trend': 'BTC/ETH trend', 'crypto-trend-basket': 'Coin basket', 'etf-sma-trend': 'ETF trend', 'etf-tsmom-ls': 'ETF momentum L/S',
  'credit-spread-equity-filter': 'Credit filter',
  'ai-ideas': 'AI ideas', 'kalshi-hedge': 'Kalshi hedge', cross_venue: 'Cross-venue', crypto_fair: 'Crypto fair value', ai_forecast: 'AI forecast',
  asset_fair: 'Asset fair value', event_consensus: 'Event consensus', weather_fair: 'Weather', range_arb: 'Range arb', news_drift: 'News drift',
  treasury: 'T-bill sweep', probe: 'Test order'};  // idle cash held in BIL (lab/trading/live.py TREASURY, owner decision 2026-10-24): an overlay, not an edge
// A sleeve id without a short name reads as words (edgeLabel: credit-spread-equity-filter -> Credit spread equity filter).
// The short name the service serves (`alphas[].short`, lab.desk.alphas.LABELS) wins over the table above, which stays for ids the
// payload does not list (scanners, the sweep, a desk not read yet). `setServedShort` runs once per render.
let served = {};
export const setServedShort = desk => { served = Object.fromEntries((Array.isArray(desk?.alphas) ? desk.alphas : []).filter(a => a?.id && typeof a.short === 'string' && a.short).map(a => [a.id, a.short])); };
export const shortName = id => (served[id] !== id && served[id]) || SHORT[id] || (typeof id === 'string' && /^[a-z0-9]+(-[a-z0-9]+)+$/.test(id) ? edgeLabel(id) : id);
// A fill's or position's strategy by the one rule the server applies (lab/accounting/ledger.py fill_sleeve, #3007): its
// sleeve, else the labelled state it was given (never a tag such as "strategy" or "reconcile" read as a strategy).
export const UNOWNED = {reconcile: 'Reconcile, no strategy', probe: 'Execution probe', unattributed: 'Unattributed'};
export const sleeveText = r => r?.sleeve ? shortName(r.sleeve) : UNOWNED[r?.attribution] || UNOWNED.unattributed;
export const ownerText = p => p.ownershipMissing ? 'unavailable' : p.owners.length ? p.owners.map(shortName).join(' + ') : p.purpose ? 'perps overlay' : p.shared ? 'shared' : 'none';
// A position's one-line label: "BTC perp" for a perp (the venue has its own column), the Kalshi question from its
// ticker, else the symbol.
export const kalshiLabel = (ticker, name) => kalshiTickerName(ticker) || name || ticker;
export const displayName = p => p.cls === 'perp' && coinOf(p) ? `${coinOf(p)} perp` : p.venue === 'kalshi' ? kalshiTickerName(p.symbol) || p.name || p.symbol : p.symbol;
// The coin a crypto position is in ('BTCUSD', 'BTC/USD', 'BTC-USDT-SWAP' -> 'BTC'), else null.
export const coinOf = p => p.cls === 'crypto' || p.cls === 'perp' ? String(p.symbol || '').split(/[-/]/)[0].replace(/USDT?$|USD$/, '') || null : null;
// An alpha's positions. A position several alphas own shows under each with that alpha's `share` (USD) when
// book.exposure has exactly one leg for it (same coin, venue and alpha); otherwise the share is unknown (null).
export function positionsFor(desk, alphaId, pulse = null) {
  const all = allPositions(desk, pulse);
  if (alphaId == null) return all.filter(p => p.orphan);
  const legs = (desk?.book?.exposure || []).flatMap(e => (e.legs || []).map(l => ({...l, underlying: e.underlying})));
  return all.filter(p => p.owners.includes(alphaId)).map(p => {
    if (p.owners.length < 2) return p;
    const mine = legs.filter(l => l.alpha === alphaId && l.venue === p.venue && (l.symbol ? normSym(l.symbol) === normSym(p.symbol) : coinOf(p) !== null && l.underlying === coinOf(p)));
    const share = mine.length === 1 && finite(mine[0].usd) ? mine[0].usd : null;
    const w = finite(share) && finite(p.value) && p.value ? share / p.value : null;
    const part = x => w != null && finite(x) ? x * w : null;
    // A negative part (the hedge's share of a long perp) is a short: its own side, and a positive qty.
    const flip = w != null && w < 0, side = flip ? ({long: 'short', short: 'long'}[p.side] || p.side) : p.side;
    const qty = part(p.qty);
    return {...p, share, part: true, whole: {qty: p.qty, value: p.value, pnl: p.pnl, side: p.side}, side, qty: finite(qty) ? abs(qty) : qty, value: share,
      pnl: part(p.pnl), day: part(p.day)};
  });
}

// The anchor of a Net exposure line ("Alt basket" -> "x-alt-basket").
export const exposureId = u => 'x-' + String(u || '').toLowerCase().replace(/[^a-z0-9]+/g, '-');

// ---- answers: one computed line per page; each clause links to the row that proves it.
// The regime score is a gauge of ±100 (lab/desk/regime.py); a read on a ±1 scale keeps two decimals.
// A whole score (or one that rounds to zero) reads as a whole number, so "−3 then, 0 now" never mixes formats (#2606).
export const regimeScore = v => sNum(v, abs(v) >= 1 || abs(v) < 0.005 ? 0 : 2);
export function bestCross(cv) {
  const rows = (cv?.rows || []).filter(r => finite(r.best?.net_bps));
  return rows.sort((x, y) => y.best.net_bps - x.best.net_bps)[0] || null;
}
// Event quotes on the Markets board: only a quote the service calls `live` is a current price (audit #3: a 15-hour-old
// quote was the "best event"; #3350: the state, age and limit are served in `freshness`, the page computes none), and
// a quote from an edge that trades nothing (SHADOW, RESEARCH) is not an opportunity we take.
export const eventLive = e => e?.freshness?.state === 'live';
// Why the quotes that are not live are off the board, in the served ages: "2 past the 30 min limit (oldest 3.2 h old)".
export const quoteAge = v => !finite(v) ? null : v < 90 ? `${num(v, 0)} min` : `${num(v / 60, 1)} h`;
export function eventsHidden(rows) {
  const late = rows.filter(e => finite(e?.freshness?.age_min)), unknown = rows.length - late.length;
  const oldest = Math.max(...late.map(e => e.freshness.age_min)), limit = late[0]?.freshness?.limit_min;
  const updating = late.filter(e => e.freshness.state === 'updating').length;
  return [late.length ? `${late.length} past the ${finite(limit) ? `${num(limit, 0)} min ` : ''}limit (oldest ${quoteAge(oldest)} old${updating ? `, ${updating} being updated now` : ''})` : '',
          unknown ? `${unknown} with no usable quote time` : ''].filter(Boolean).join('; ');
}
export const alphaOf = (desk, id) => (desk?.alphas || []).find(a => a.id === id) || null;
// Whether the event's edge trades (paper or demo). Unknown until `alphas[]` is served, so it counts then.
export const eventTraded = (e, desk) => { const a = alphaOf(desk, e?.alpha); return a ? TRADING.has(a.state) : !alphasServed(desk); };
export const slipOf = v => {
  const q = v?.quality || {};
  return q.unit === 'c' ? {med: q.median_slip_c, p90: q.p90_slip_c, unit: '¢'} : {med: q.median_slip_bps, p90: q.p90_slip_bps, unit: 'bp'};
};
// Fills, one line per order (audit #6: one crypto session read as 20 partial-fill lines). Partial fills of one order
// (same venue and `order_id`) fold into one row: summed qty and fee, the volume-weighted price, the mainnet mid of
// the first fill that has one, and the qty-weighted slippage over the fills that carry it. `fills` counts the parts.
// Why an order was sent, from what its fill and the broker's order row serve (no trace read): a stop, an entry, an exit
// or a cost probe, and the order's evidence ref, whose record carries the decision trace behind it. Null when neither
// is known: a perps or Kalshi fill, or an order outside the account's latest orders.
const WHY = {stop: 'stop', probe: 'test order', entry: 'entry', exit: 'exit'};
export function orderWhy(fill, orders) {
  if (!fill) return null;
  const o = fill.order_id ? (orders || []).find(x => x && x.id === fill.order_id) : null;
  const ref = o?.ref || null, intent = String(o?.position_intent || '');
  const kind = /^lab-stop-/.test(ref || '') || String(fill.alpha_basis || '').includes('intraday_stop') ? 'stop'
    : fill.tag === 'probe' || o?.tag === 'probe' ? 'probe' : intent.endsWith('_to_open') ? 'entry' : intent.endsWith('_to_close') ? 'exit' : null;
  return kind || ref ? {kind, label: WHY[kind] || 'Order', ref} : null;
}
// What an order realized: the round trips its fills closed (lab/accounting/ledger.py, ``exit_fill``), null when it closed none.
export function orderPnl(order, trips) {
  const ids = new Set(order?.ids || []), closed = (trips || []).filter(t => t && ids.has(t.exit_fill) && finite(t.pnl));
  return closed.length ? closed.reduce((sum, t) => sum + t.pnl, 0) : null;
}
export function fillOrders(fills) {
  const by = new Map();
  for (const f of fills || []) {
    if (!f) continue;
    const k = `${f.venue}|${f.order_id || f.id || `${f.at}|${f.symbol}`}`;
    (by.get(k) || by.set(k, []).get(k)).push(f);
  }
  const wavg = (xs, k) => { const w = xs.filter(x => finite(x[k]) && finite(x.qty) && x.qty); const q = w.reduce((s, x) => s + Math.abs(x.qty), 0);
    return q ? w.reduce((s, x) => s + x[k] * Math.abs(x.qty), 0) / q : null; };
  return [...by.values()].map(xs => {
    xs.sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
    const first = xs[0], last = xs[xs.length - 1], mid = xs.find(x => x.mainnet_mid != null);
    const sum = k => xs.every(x => finite(x[k])) ? xs.reduce((s, x) => s + x[k], 0) : null;
    return {...first, at: last.at, first_at: first.at, qty: sum('qty'), fee: sum('fee'), price: xs.length > 1 ? wavg(xs, 'price') : first.price,
      mainnet_mid: mid ? mid.mainnet_mid : null, mid_error: mid ? null : xs.find(x => x.mid_error)?.mid_error || null,
      slip_bps: wavg(xs, 'slip_bps'), slip_c: wavg(xs, 'slip_c'), ids: xs.map(x => x.id).filter(Boolean), fills: xs.length, with_mid: xs.filter(x => x.mainnet_mid != null).length};
  }).sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}
// The execution probes (`probes.value`, lab/trading/probe.py): small round trips that measure what trading actually costs
// against the cost model the research gate assumes (AGENTS.md: costs are stressed by default). One row per probe.
export function probeRows(probes) {
  const v = probes?.value;
  if (!v || typeof v !== 'object') return [];
  const row = (id, label, venue, k) => k && typeof k === 'object' ? {id, label, venue, runs: k.probes ?? 0, last_at: k.last_at || null, ...k} : null;
  return [row('crypto', 'Crypto', 'alpaca', v.crypto), row('bybit_spot', 'Crypto · Bybit', 'bybit', v.bybit_spot), row('equity', 'Equity', 'alpaca', v.equity), row('kalshi', 'Kalshi', 'kalshi', v.kalshi)].filter(Boolean)
    .map(r => ({...r, symbol: r.last?.symbol || r.last?.ticker || null,
      // Positive gap = the cost model is stressed above what trading actually cost (the safe side).
      gap_bps: finite(r.avg_actual_cost_bps) && finite(r.model_cost_bps) ? r.model_cost_bps - r.avg_actual_cost_bps : null,
      latency_ms: finite(r.avg_latency_ms) ? r.avg_latency_ms : (() => { const l = (r.last?.legs || []).map(x => x.latency_ms).filter(finite); return l.length ? l.reduce((s, x) => s + x, 0) / l.length : null; })()}));
}
// A failed desk read (audit #7): one line that says so, with the last good read, instead of blanking the page or a
// panel saying "not served yet". `r` = {failedAt, status, lastOkAt, retryAt}.
export function readFailure(r, now = NOW()) {
  if (!r?.failedAt) return null;
  const retry = Number.isFinite(r.retryAt) ? Math.max(0, Math.round((r.retryAt - now) / 1000)) : null;
  return `The desk read failed at ${hmIL(r.failedAt)} IL${r.status ? ` (${r.status})` : ''}; ${r.lastOkAt ? `showing the read from ${hmIL(r.lastOkAt)} IL` : 'nothing to show yet'}${retry != null ? `; retrying in ${retry} s` : ''}.`;
}
// A preview clock qualifies intent only. Require a zoned ISO timestamp rather than Date.parse coercion.
export function planSessionState(value, now = NOW()) {
  const iso = typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.test(value);
  const time = iso ? Date.parse(value) : NaN;
  const day = iso ? Date.parse(`${value.slice(0, 10)}T00:00:00Z`) : NaN;
  // Date.parse normalizes impossible dates such as February 30; those are unknown, not past plans.
  if (!Number.isFinite(time) || !Number.isFinite(day) || !Number.isFinite(now)
    || new Date(day).toISOString().slice(0, 10) !== value.slice(0, 10)) return 'unknown';
  return time < now ? 'past' : 'planned';
}
export const executionRowsBasis = 'Displayed preview and Kalshi working records, including past and unknown-time previews; grouped plans count as one row. Not an active-order or account-wide count.';
// Why a planned order exists, in a few words, from its sleeve drivers (lab/trading/live.py `drivers`): which sleeve moves and
// from what to what ("Credit filter 12→13", "T-bill sweep enters", "ETF momentum L/S exits"), a stop exit, a trim to
// target (the served `drift` row), or an unowned remainder; "; last try rejected" when its last submit failed.
export function orderReason(o, {stopExit = false, flip = null} = {}) {
  if (!o) return '';
  if (flip) return flip.text;
  if (o.side === 'sell' && stopExit) return 'stop exit';
  const moves = (o.drivers || []).filter(d => d?.sleeve && d.sleeve !== 'drift' && finite(d.delta) && d.delta !== 0)
    .map(d => `${shortName(d.sleeve)} ${d.held === 0 ? 'enters' : d.planned === 0 ? 'exits' : finite(d.held) && finite(d.planned) ? `${qty(d.held)}→${qty(d.planned)}` : 'rebalances'}`);
  const why = moves.length ? moves.join(', ') : (o.drivers || []).some(d => d?.sleeve === 'drift') ? 'trim to target' : !(o.sleeves || []).length && !(o.drivers || []).length ? 'no strategy owns it' : 'rebalance';
  return `${why}${o.last_submit_error ? '; last try rejected' : ''}`;
}
// A flip (long to short or back): the broker refuses one order that crosses zero, so the plan goes flat first and the new side
// opens later (lab/trading/live.py `note`; "the same day's close auction for an open-session flip"). The row says what happens
// and shows each sleeve's target and their net, from the served drivers (`held`, `planned`); null when any is missing.
export function planFlip(o, drivers, session, quantity) {
  if (!/^(closes the long|covers the short)/.test(o?.note || '') || !finite(quantity) || !drivers.length || !drivers.every(d => finite(d.held) && finite(d.planned))) return null;
  const net = drivers.reduce((n, d) => n + d.planned, 0), after = net === 0 ? '' : `; the ${num(Math.abs(net), 0)}-share ${net < 0 ? 'short' : 'long'} opens ${session === 'open' ? "at today's close auction" : 'at the next session'}`;
  return {net, text: `${o.side} ${num(quantity, 0)}${session === 'open' ? ' at the open' : ''} to go flat${after}`,
    detail: `${drivers.map(d => `${shortName(d.sleeve)} ${sNum(d.planned, 0)}`).join(', ')}; net ${signedSize(net, 'shares', '', 0)}`};
}
export function workingOrders(desk, now = NOW()) {
  const out = [], job = desk?.plan, plan = job?.value || {};
  const crypto = plan.crypto || {};
  const planned = [...(plan.orders || []).map(o => [o, plan, 'equity']), ...(crypto.orders || []).map(o => [o, crypto, 'crypto'])];
  // An estimate in whole dollars: cents on a mark-based guess are false precision ("≈ $71.09" beside "≈ $101").
  const approx = v => Math.abs(v) >= 1 && Math.abs(v) < 100 ? `≈ $${Math.round(v)}` : `≈ ${kUsd(v)}`;
  for (const [o, part, channel] of planned) {
    const when = part.session_at, planState = planSessionState(when, now);
    const drivers = Array.isArray(o.drivers) ? o.drivers.filter(d=>d && typeof d.sleeve === 'string').slice()
      .sort((a,b)=>(finite(b.delta) ? Math.abs(b.delta) : -1)-(finite(a.delta) ? Math.abs(a.delta) : -1)) : [];
    const driver = drivers[0], legacyOwners = (o.sleeves || []).map(s=>s.name).filter(Boolean);
    const owners = drivers.length ? drivers.map(d=>d.sleeve) : legacyOwners;
    const ruleOrder = owners.some(id=>id !== 'ai-ideas' && part.sleeves?.[id]);
    const restored = plan.restored || job?.restored, provisional = part.bar?.complete === false && (channel === 'crypto' || ruleOrder);
    const stopOwners = owners.filter(id=>(part.sleeves?.[id]?.stopped || []).some(symbol=>normSym(symbol) === normSym(o.symbol)));
    const stopExit = stopOwners.length > 0;
    const provisionalText = provisional ? `provisional until ${channel === 'crypto' ? '00:00 UTC' : part.bar?.closes_at ? hmET(part.bar.closes_at) : '16:00 ET'}` : '';
    const numeric = v => finite(v) ? v : typeof v === 'string' && v.trim() && Number.isFinite(Number(v)) ? Number(v) : null;
    const quantity = numeric(o.qty), notional = numeric(o.notional);
    const venue = channel === 'crypto' ? (part.venue || desk?.accounts?.venue_positions?.venue || 'alpaca') : 'alpaca';
    const posRows = channel === 'crypto' && venue !== 'alpaca' ? (desk?.accounts?.venue_positions?.positions || []) : (desk?.accounts?.positions_index || []);
    const pos = posRows.find(p=>String(p.symbol).replaceAll('/','') === String(o.symbol).replaceAll('/',''))
      || (desk?.accounts?.positions_index || []).find(p=>String(p.symbol).replaceAll('/','') === String(o.symbol).replaceAll('/',''));
    // A symbol not held yet (the T-bill sweep's first BIL) is priced at the close its sleeve's rule read, as the Desk does.
    const ruleClose = Object.values(part.sleeves || {}).map(sl => Object.entries(sl?.explain || {}).find(([k]) => normSym(k) === normSym(o.symbol))?.[1]?.close).find(v => finite(v) && v > 0);
    const estimate = finite(notional) && notional > 0 ? notional : finite(quantity) && finite(pos?.current_price) && pos.current_price > 0 ? Math.abs(quantity*pos.current_price) : finite(quantity) && ruleClose ? Math.abs(quantity*ruleClose) : null;
    const stale = o.stale_quote || pos?.stale_quote;
    const flip = planFlip(o, drivers, part.session, quantity);

    out.push({when: when || null, venue, alpha: driver?.sleeve || legacyOwners[0] || null, driver, drivers, stopOwners, stopExit, provisionalText, action: stopExit ? `${o.side} · stop` : o.type && o.type !== 'market' ? `${o.side} ${o.type}` : o.side, type: o.type ? `${o.type} order` : null, symbol: o.symbol,
      size: finite(estimate) ? approx(estimate) : 'unpriced',
      sizeTitle: `${finite(quantity) ? `${quantity} ${unitWord(quantity, channel === 'crypto' ? 'coins' : 'shares')}` : 'Quantity unavailable'} · ${finite(estimate) ? finite(notional) && notional > 0 ? 'served order notional' : finite(pos?.current_price) && pos.current_price > 0 ? `at account mark ${price(pos.current_price)}${pos.stale_quote ? ' (stale)' : ''}` : `at the rule's close ${price(ruleClose)}` : 'positive account mark unavailable'}`,
      estimate, restored, provisional, staleQuote: (o.type === 'market' || !o.type) ? stale : null,
      status: planState === 'past' ? 'past plan' : planState === 'unknown' ? 'plan time unknown' : `planned${restored ? ' (restored)' : ''}${provisional ? ` · ${provisionalText}` : ''}`,
      planState, planChannel: channel, sourceFailed: !!(job?.error || plan.error || part.error), fixture: (o.sleeves || []).length ? isFixture(desk?.alphas) : false,
      overnight: o.overnight && typeof o.overnight === 'object' ? o.overnight : null,
      checks: o.checks || null, reason: orderReason(o, {stopExit, flip}), reasonDetail: flip?.detail || null, rejected: !!o.last_submit_error});
  }
  // A sleeve rebalancing many symbols at once is one line ("buy 33 symbols"); the symbols go in its title.
  const byAlpha = new Map();
  for (const o of out) { const k = `${o.planChannel}|${o.when}|${o.alpha}|${o.action}|${o.stopOwners?.join(',')}|${!!o.staleQuote}`; byAlpha.set(k, [...(byAlpha.get(k) || []), o]); }
  out.length = 0;
  for (const rows of byAlpha.values()) {
    if (rows.length <= 4) { out.push(...rows); continue; }
    const usdSum = total(rows,'estimate');
    out.push({...rows[0], driver:null, drivers:[], overnight:null, checks:null, reasonDetail:null, reason: rows.every(o => o.reason === rows[0].reason) ? rows[0].reason : null, symbol: `${rows.length} symbols`, name: rows.map(o => o.symbol).join(', '), size: finite(usdSum) ? approx(usdSum) : 'unpriced', sizeTitle: rows.map(o=>`${o.symbol}: ${o.sizeTitle}`).join('; '), members: rows.length});
  }
  for (const o of desk?.kalshi_trading?.orders || []) {
    if (!/resting|open|pending/i.test(o.status || '')) continue;
    out.push({when: o.at, venue: 'kalshi', alpha: o.scanner, action: `buy ${o.side}`, symbol: o.ticker, name: o.name, size: `${o.contracts} @ ${cents(o.limit)}`, status: o.status, checks: o.checks || null});
  }
  return out.sort((a,b)=>(a.planState !== 'unknown' && Number.isFinite(Date.parse(a.when)) ? Date.parse(a.when) : Infinity)-(b.planState !== 'unknown' && Number.isFinite(Date.parse(b.when)) ? Date.parse(b.when) : Infinity));
}
// Client references identify sessions even when a delayed fill lands more than five minutes later.
// Stop/reconciliation/probe activity has its own purpose and never starts a rebalance session.
export function executionOrderKind(o) {
  const ref = orderClientId(o);
  if (/^lab-stop-/.test(ref)) return 'stop';
  if (/^lab-rec-/.test(ref)) return 'reconcile';
  if (/^probe-/.test(ref) || o?.tag === 'probe') return 'probe';
  return /^lab-\d{4}-\d{2}-\d{2}-/.test(ref) ? 'session' : 'unknown';
}
const orderClientId = o => String(o?.client_order_id || o?.ref || '');
const scheduledRunId = id => /^(\d{4}-\d{2}-\d{2}-(?:crypto|open|close))$/.exec(String(id || ''))?.[1];
const orderRunId = o => /^lab-(\d{4}-\d{2}-\d{2}-(?:crypto|open|close))-/.exec(orderClientId(o))?.[1];
// A reconciler report is `<day>-reconcile-<HHMM>` and its orders `lab-rec-<day>-<HHMM>-<symbol>`. The HHMM is New York
// time and only an identity: the session's time is the report's own `at`, never read from the id.
const reconcileRunId = id => /^\d{4}-\d{2}-\d{2}-reconcile-\d{4}$/.exec(String(id || ''))?.[0];
const orderReconcileId = o => { const m=/^lab-rec-(\d{4}-\d{2}-\d{2})-(\d{4})-./.exec(orderClientId(o)); return m ? `${m[1]}-reconcile-${m[2]}` : undefined; };
const runClass = id => id.endsWith('-crypto') ? 'crypto' : 'us_equity';
const submissionCount = n => Number.isInteger(n) && n >= 0 ? n : null;
const submissionRefused = e => e.status != null ? e.status === 'rejected' : e.outcome === 'refused';

// Submission reports supply attempt totals, never fills. Reports and broker rows join only by the
// exact scheduled run/client ID; nearby symbols, stops and reconciliations cannot resolve an error.
// Reconciler reports (`accounts.recent_reconciles`) are their own 'reconcile' sessions, never merged into the day's
// scheduled session; their broker rows join only by the report's exact `lab-rec-<day>-<HHMM>-` client ID prefix.
export function executionSessions(accounts = {}, orders = accounts?.alpaca_orders, now = NOW(), start = -Infinity) {
  const inRange = at => Number.isFinite(Date.parse(at)) && Date.parse(at) >= start && Date.parse(at) <= now;
  const reports = [...(Array.isArray(accounts?.recent_runs) ? accounts.recent_runs : []), accounts?.last_run]
    .filter(r => r && scheduledRunId(r.id) && r.session === r.id.split('-').at(-1) && r.executed !== false && inRange(r.at))
    .sort((a,b) => Date.parse(b.at)-Date.parse(a.at));
  const reconciles = (Array.isArray(accounts?.recent_reconciles) ? accounts.recent_reconciles : [])
    .filter(r => r && reconcileRunId(r.id) && r.session === 'reconcile' && r.executed !== false && inRange(r.at))
    .sort((a,b) => Date.parse(b.at)-Date.parse(a.at));
  const runs = new Map();
  for (const r of reports) if (!runs.has(r.id)) runs.set(r.id, {id:r.id,at:r.at,cls:runClass(r.id),kind:'session',report:r,orders:[]});
  // lab.trading.live.reconcile trades US equity positions only (pinned by tests/trading/test_reconcile_history.py Scope).
  for (const r of reconciles) if (!runs.has(r.id)) runs.set(r.id, {id:r.id,at:r.at,cls:'us_equity',kind:'reconcile',report:r,orders:[]});
  const seen = new Set(), observed = (Array.isArray(orders) ? orders : []).filter(o => inRange(o?.submitted_at))
    .slice().sort((a,b) => Date.parse(b.updated_at || b.filled_at || b.submitted_at)-Date.parse(a.updated_at || a.filled_at || a.submitted_at))
    .filter(o => { const id=orderClientId(o) || o.id; if (!id) return true; if (seen.has(id)) return false; seen.add(id); return true; })
    .sort((a,b) => Date.parse(a.submitted_at)-Date.parse(b.submitted_at));
  let previous;
  for (const o of observed) {
    const kind=executionOrderKind(o);
    if (kind === 'probe') continue;
    const id=orderRunId(o), cls=o.asset_class || (id ? runClass(id) : null), rec=kind === 'reconcile' ? runs.get(orderReconcileId(o)) : null;
    if (id && cls === runClass(id)) {
      if (!runs.has(id)) runs.set(id,{id,at:o.submitted_at,cls,kind:'session',orders:[]});
      runs.get(id).orders.push(o);
    } else if (rec?.kind === 'reconcile' && rec.report) {
      rec.orders.push(o);
    } else {
      // Legacy broker rows may still be grouped for readability, but never joined to a report.
      const legacyKind=kind === 'session' ? 'unknown' : kind;
      if (!previous || previous.cls !== cls || previous.kind !== legacyKind || Date.parse(o.submitted_at)-Date.parse(previous.at) >= 5*60e3) {
        previous={id:`${legacyKind}-${o.submitted_at}-${cls}`,at:o.submitted_at,cls,kind:legacyKind,orders:[]};
        runs.set(previous.id,previous);
      }
      previous.orders.push(o);
    }
  }
  return [...runs.values()].map(r => {
    const byClientId=new Map(r.orders.map(o=>[orderClientId(o),o]).filter(([id])=>id));
    const errors=[...(Array.isArray(r.report?.rejected) ? r.report.rejected : []),...(Array.isArray(r.report?.unknown) ? r.report.unknown : [])], refused=[], unknown=[], resolved=[];
    for (const e of errors.filter(e=>e && typeof e === 'object')) {
      const broker=byClientId.get(String(e.client_order_id || ''));
      if (broker) resolved.push({...e,broker});
      else (submissionRefused(e) ? refused : unknown).push(e);
    }
    const attempted=submissionCount(r.report?.attempted), accepted=submissionCount(r.report?.accepted);
    return {...r,attempted,accepted:accepted != null && attempted != null && accepted <= attempted ? accepted : null,
      filled:r.orders.filter(o=>o.status === 'filled').length,
      partial:r.orders.filter(o=>o.status !== 'filled' && Number(o.filled_qty)>0).length,
      refused,unknown,resolved,brokerAvailable:Array.isArray(orders)};
  }).sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
}
export function sessionOutcomeText(s) {
  const symbols=rows => [...new Set(rows.map(o=>marketAsset(o.symbol) || 'symbol unavailable'))].join(', ');
  const fills=s.brokerAvailable ? `${s.filled}${s.attempted == null ? '/'+s.orders.length : ''} filled (observed)${s.partial ? `, ${s.partial} partial` : ''}` : 'fills unavailable';
  const ended=['rejected','canceled','expired'].map(status=>{
    const rows=s.orders.filter(o=>o.status === status && !(Number(o.filled_qty)>0));
    return rows.length ? `${rows.length} broker-${status} (${symbols(rows)})` : null;
  });
  return [s.report?.daily_loss?.tripped === true && 'Daily loss limit: adds held',
    s.attempted == null ? `${fills}; attempts unknown` : `${s.attempted} attempted, ${s.accepted ?? 'unknown'} accepted at submission, ${fills}`,
    s.refused.length && `${s.refused.length} refused (${symbols(s.refused)})`,
    s.unknown.length && `${s.unknown.length} unknown (${symbols(s.unknown)})`,...ended].filter(Boolean).join('; ');
}
// The Desk's one-line form: with nothing partial, refused, unknown or ended at the broker, a session whose every
// attempt filled reads "N orders, all filled", one that tried nothing "placed no orders", and one whose attempts went
// unreported but whose broker orders all filled "N/N filled"; anything else keeps the full outcome (sessionOutcomeText,
// which the timeline row still carries).
export function sessionOutcomeBrief(s) {
  const n = s.attempted, plain = s.brokerAvailable && !s.partial && !s.refused.length && !s.unknown.length
    && !s.orders.some(o => ['rejected','canceled','expired'].includes(o.status) && !(Number(o.filled_qty)>0));
  const brief = !plain ? null : finite(n) && n > 0 && s.accepted === n && s.filled === n ? `${n} order${n === 1 ? '' : 's'}, ${n === 1 ? 'filled' : 'all filled'}`
    : n === 0 && !s.orders.length ? 'placed no orders'
    : n == null && s.orders.length && s.filled === s.orders.length ? `${s.filled}/${s.orders.length} filled` : null;
  if (!brief) return sessionOutcomeText(s);
  return [s.report?.daily_loss?.tripped === true && 'Daily loss limit: adds held', brief].filter(Boolean).join('; ');
}
// An order's receipt (docs/operations/ops.md "Order receipt (checks)"): one line and its ladder as a title. A withheld switch rung
// (LAB_LIVE_EXECUTE=0) means the order was planned and never sent; a preview's unchecked switch is neutral. Null when
// the row carries no receipt.
export function orderChecks(checks) {
  if (!checks || typeof checks !== 'object' || !Array.isArray(checks.ladder)) return null;
  const ladder = checks.ladder.filter(r => r && typeof r === 'object');
  const title = ladder.map(r => `${r.name}: ${r.status}${r.detail ? ` · ${r.detail}` : ''}`).join('\n');
  if (ladder[0]?.name === 'switch' && ladder[0].status === 'withheld') return {text: 'planned, not sent (paper orders off)', tone: 'muted', title};
  const count = finite(checks.passed) && finite(checks.of) ? `checks: ${checks.passed} of ${checks.of} passed` : 'checks: count unavailable';
  const held = ladder.find(r => r.status === 'withheld');
  if (held) return {text: `${count}, ${held.name} withheld`, tone: 'warn', title};
  const unchecked = ladder.filter(r => r.status === 'unchecked');
  const neutral = unchecked.length && unchecked.every(r => r.name === 'switch');
  // A preview's switch rung is checked only when the session sends, so it reads as that, not as a gap.
  if (neutral) return {text: `${count}, switch at send`, tone: '', title};
  if (unchecked.length) return {text: `${count}, ${unchecked.map(r => r.name).join(', ')} unchecked`, tone: 'warn', title};
  return {text: count, tone: '', title};
}
export function sessionOutcomeDetails(s) {
  const errorText=e=>`${marketAsset(e.symbol)} ${e.side || 'side unavailable'}: ${submissionRefused(e) ? 'refused' : 'submission outcome unknown'}${e.http != null ? ` (HTTP ${e.http})` : ''}${e.error ? ' · '+e.error : ''}`;
  return [...s.refused.map(errorText),...s.unknown.map(errorText),...s.resolved.map(e=>`${marketAsset(e.symbol)}: submission error; exact broker order now ${e.broker.status || 'status unknown'}${e.error ? ' · '+e.error : ''}`)];
}
export const sessionOutcomeBasis = s => `${s.report ? 'Attempted and accepted are submission-report counts; acceptance is not a fill. ' : ''}Capped broker order list; session coverage may be incomplete. Partial fills are counted separately.${s.resolved.length ? ' Submission errors with an exact broker client ID are resolved by that order, not counted twice.' : ''}`;
export function executionFeeText(quality) {
  // The served venue average mixes stocks and crypto. It cannot be attributed to either asset class.
  return `${finite(quality?.fee_actual_bps) ? 'broker fees: asset split unavailable' : 'broker fees not reported'}; stressed model: crypto 25 bp/side, ETFs 0`;
}
export function executionAnswer(desk, now = NOW()) {
  const clauses = [], plan = desk?.plan?.value;
  // The desk broker list is capped: these are observed records, never a complete session denominator.
  const observed = (desk?.accounts?.alpaca_orders || []).filter(o=>Number.isFinite(Date.parse(o.submitted_at)) && Date.parse(o.submitted_at) <= now);
  const last=executionSessions(desk?.accounts,desk?.accounts?.alpaca_orders,now).find(s=>s.kind === 'session');
  if (last) {
    const stops=observed.filter(o=>executionOrderKind(o) === 'stop' && Date.parse(o.submitted_at)>Date.parse(last.at));
    const stopText=stops.length ? ` · since then ${stops.length} minute stop${stops.length === 1 ? '' : 's'} (${stops.map(o=>{
      const dollars=Number(o.filled_qty)>0 && Number(o.filled_avg_price)>0 ? Number(o.filled_qty)*Number(o.filled_avg_price) : null;
      const size=finite(dollars) ? dollars >= 1000 ? `$${(dollars/1000).toFixed(2)}k` : usd(dollars) : 'fill size unavailable';
      return `${marketAsset(o.symbol)} ${size}${o.status !== 'filled' ? ` ${o.status || 'status unknown'}` : ''}, ${hmIL(o.filled_at || o.submitted_at)} IL`;
    }).join('; ')})` : '';
    clauses.push({text:`Last ${last.cls === 'crypto' ? 'crypto' : 'US'} session ${hmIL(last.at)} IL: ${sessionOutcomeBrief(last)}${stopText}`,href:'#trades',
      title:`${last.at}. ${sessionOutcomeBasis(last)} ${sessionOutcomeDetails(last).join('; ')}`});
  } else clauses.push({text:'Last session outcome unavailable',href:'#trades',quiet:true});
  const venue=(desk?.venues || []).find(v=>v.id === 'alpaca'), q=venue?.quality, slip=slipOf(venue);
  // The headline keeps what the fills cost against mid; the fee caveat (no per-asset split, a fixed stress model) changes
  // nothing the owner does, so it lives in the hover and the Venues table's Fees cell.
  const sinceDay = Number.isFinite(Date.parse(q?.since)) ? dayIL(q.since) : '';
  if (q && (q.n === 0 || !finite(slip.med))) clauses.push({text:'No fill measured against the mid yet',href:'#execution/alpaca',quiet:true,
    title:`Fill history since ${q.since || 'unknown'}; ${q.n ?? '—'} measured of ${q.fills ?? '—'} fills.`});
  else if (q) clauses.push({text:`${finite(q.n) ? `${num(q.n,0)} fills` : 'Fills'}${sinceDay ? ` since ${sinceDay}` : ''}: median ${sNum(slip.med,1)} ${slip.unit}${finite(slip.med) ? slip.med > 0 ? ' worse than mid' : slip.med < 0 ? ' better than mid' : ' at mid' : ''}`,href:'#execution/alpaca',
    title:`${executionFeeText(q)}. Fill history since ${q.since || 'unknown'}; ${q.n ?? '—'} measured of ${q.fills ?? '—'} fills. This is not last-session slippage. Reported broker fee mean ${bp(q.fee_actual_bps)} bp; mixed-asset model mean ${bp(q.fee_model_bps)} bp is not a per-asset comparison.`});
  const bids=(desk?.kalshi_trading?.orders || []).filter(o=>/resting|open|pending/i.test(o.status || ''));
  if (bids.length) clauses.push({text:`${bids.length} Kalshi demo bid${bids.length === 1 ? '' : 's'} still unfilled`,href:'#trades'});
  // A crypto plan that waits for its venue baseline is a state, not a failed read: it is said as one sentence (#3063).
  const cryptoWait = cryptoBaselineWait(plan?.crypto);
  const previewIssue = (desk?.plan?.error || plan?.error || (plan?.crypto?.error && !cryptoWait)) ? 'Alpaca preview read failed'
    : !Array.isArray(plan?.orders) ? 'Alpaca preview unavailable' : null;
  const parts=[plan,plan?.crypto].filter(p=>Array.isArray(p?.orders));
  const undated=parts.filter(p=>p.orders.length && planSessionState(p.session_at,now) === 'unknown').reduce((n,p)=>n+p.orders.length,0);
  const next=parts.filter(p=>p.orders.length && planSessionState(p.session_at,now) === 'planned')
    .sort((a,b)=>Date.parse(a.session_at)-Date.parse(b.session_at))[0];
  const cryptoPending=(plan?.restored?.dropped || desk?.plan?.restored?.dropped || []).includes('crypto');
  if (!previewIssue) {
    const texts=[];
    const later = parts.filter(p => p !== next && planSessionState(p.session_at, now) === 'planned').reduce((n, p) => n + p.orders.length, 0);
    if (next) texts.push(`Next ${whenIL(next.session_at)} IL: ${next.orders.length} planned${later ? `, ${later} later` : ''}${plan.restored || desk?.plan?.restored ? ' (restored)' : ''}${workingOrders(desk,now).some(r=>r.when === next.session_at && r.provisional) ? next === plan.crypto ? ' · provisional' : ' · rule orders provisional' : ''}`);
    if (undated) texts.push(`${undated} planned; session time unknown`);
    if (cryptoWait) texts.push(cryptoWait.text);
    else if (cryptoPending) texts.push('Crypto preview pending');
    else if (plan?.crypto && !Array.isArray(plan.crypto.orders)) texts.push('Crypto preview unavailable');
    if (!texts.length) texts.push(parts.every(p=>p.orders.length === 0) ? 'No orders in served preview' : 'Past preview only; execution outcome unknown');
    // A missing outcome is not what the owner acts on: it stays in the hover, the headline says what is known (#2606).
    clauses.push({text:texts.join(' · '),href:'#trades',...(!next && !undated && !cryptoWait && !cryptoPending && parts.some(p=>p.orders.length) ? {quiet:true} : {})});
  }
  if (previewIssue) clauses.push({text:previewIssue,tone:'warn',href:'#trades'});
  return clauses;
}
// plan.crypto.status 'waiting_baseline': no crypto plan until the venue's baseline is registered by the next crypto
// session while the desk is flat there. `text` is the one sentence every Trades surface uses; `why` is the served reason.
export function cryptoBaselineWait(crypto) {
  if (crypto?.status !== 'waiting_baseline') return null;
  const venue = /\bthe (\w+) baseline\b/i.exec(crypto.error || '')?.[1];
  const name = venue ? venue.charAt(0).toUpperCase() + venue.slice(1) : 'venue';
  return {text: `Crypto is waiting for its ${name} baseline; the next crypto session registers it when the desk is flat`, why: crypto.error || ''};
}
// The Trades page's one sentence: the last session's outcome and what is next (the fill-cost clause lives on Fills and in the hover).
export function tradesSentence(clauses = []) {
  const loud = clauses.filter(c => !c.quiet), texts = (loud.length ? loud : clauses).map(c => String(c.text || '')).filter(Boolean), first = texts[0], last = texts.length > 1 ? texts[texts.length - 1] : '';
  return first ? `${first}${last ? `; ${/^(?:Alpaca|Kalshi|Bybit|OKX|Coinbase|Polymarket|IL|ET)\b/.test(last) ? last : last[0].toLowerCase() + last.slice(1)}` : ''}.` : 'Execution records unavailable.';
}
// An experiment's stage: the backend's `stage` once served, else what its verdict alone says (develop and holdout
// cannot be told apart without it, so an experiment without a verdict has no stage).
export const stageOf = e => has(e, 'stage') ? e.stage : e?.verdict === 'PASS' ? (e.live ? 'live' : 'pass') : e?.verdict === 'INCUBATE' ? 'incubate' : e?.verdict === 'FAIL' ? 'fail' : null;
// Whether an experiment trades on the strategy paper account. The leaderboard's `live` is false only for
// validation-only experiments, so it means "may trade", not "trades": a FAIL with `live: true` trades nothing.
export const trades = e => { const s = stageOf(e); return s === 'live' || (s === 'incubate' && e?.live !== false); };
// The leaderboard's default order (audit #10: it was alphabetical, so a reader scanned 31 FAILs): stage (live,
// incubate, pass, holdout, develop, idea, fail, none), then holdout t, highest first, a missing t last.
export const STAGE_ORDER = ['live', 'incubate', 'pass', 'holdout', 'develop', 'idea', 'fail'];
export const qualifiedExperiment = e => ['live', 'incubate', 'pass'].includes(stageOf(e));
export function filterExperiments(experiments, stage = 'qualified') {
  return sortExperiments((experiments || []).filter(e => stage === 'all' || (stage === 'qualified' ? qualifiedExperiment(e) : stageOf(e) === stage)));
}
export function sortExperiments(ex) {
  const rank = e => { const i = STAGE_ORDER.indexOf(stageOf(e)); return i < 0 ? STAGE_ORDER.length : i; };
  const t = e => finite(e?.holdout_t) ? e.holdout_t : -Infinity;
  return [...(ex || [])].sort((x, y) => rank(x) - rank(y) || t(y) - t(x) || String(x.experiment).localeCompare(String(y.experiment)));
}
// One plain line per experiment, from its served verdict and `reasons` (lab/results/<name>.json via /api/research); the
// numbers are the served reason text, never recomputed (#3093). A holdout t says the unseen data was looked at.
const DEVELOP_BAR = /^FAIL at the develop bar:\s*/i;
export const looked = e => finite(e?.holdout_t);
export const firstReason = e => { const r = (Array.isArray(e?.reasons) ? e.reasons : []).map(x => String(x || '').trim()).find(Boolean); return r ? r.replace(DEVELOP_BAR, '').replace(/[.\s]+$/, '') : ''; };
export function verdictLine(e) {
  const why = firstReason(e), v = e?.verdict;
  if (v === 'FAIL') return `Failed ${looked(e) ? 'on unseen data' : 'on the development window'}${why ? `: ${why}` : ''}.`;
  if (v === 'PASS') return `Passed every gate${trades(e) ? ' and trades on the strategy paper account' : '; not trading'}.`;
  if (v === 'INCUBATE') return `Passed the unseen-data test; on a forward trial${trades(e) ? ' with a labelled allocation' : ', not trading'}.`;
  if (v === 'DEVELOPED') return 'Developed on past data; the unseen data has not been looked at.';
  if (v === 'NOT_RUN') return 'Registered, not run yet.';
  return '';
}
// Failed ideas, the gate that stopped each (the unseen data when its holdout was scored, else the development window)
// and its first served reason; and the funnel from registered ideas to trading. Counts of served rows only.
export const graveyard = board => (board?.experiments || []).filter(e => e?.verdict === 'FAIL').map(e => ({e, gate: looked(e) ? 'Unseen data' : 'Development', why: firstReason(e), trials: e.trials}))
  .sort((a, b) => (a.gate === b.gate ? 0 : a.gate === 'Unseen data' ? -1 : 1) || String(a.e.experiment).localeCompare(String(b.e.experiment)));
export function funnel(board) {
  const ex = board?.experiments || [];
  return [['Registered', ex.length], ['Developed', ex.filter(e => e?.verdict && e.verdict !== 'NOT_RUN').length], ['Unseen data scored', ex.filter(looked).length],
    ['Passed the unseen-data test', ex.filter(e => e?.verdict === 'PASS' || e?.verdict === 'INCUBATE').length], ['Trading', ex.filter(trades).length]];
}
export function pipeline(board) {
  const ex = board?.experiments || [], count = {idea: 0, develop: 0, holdout: 0, incubate: 0, pass: 0, live: 0, fail: 0};
  for (const e of ex) { const s = stageOf(e); if (s) count[s] = (count[s] || 0) + 1; }
  return count;
}
// The bot's errors of the last day, newest first, repeats folded: the same message with its numbers stripped is one
// line with a count and its newest time. Sources: the pulse's events, the desk's activity and the activity list page,
// deduplicated by event id.
// The scheduler's "(repeated N× since last reported)" suffix is a count, not a different error: it folds too.
const REPEATED = /[\s;]*\(?repeated \d+× since last reported\)?$/;
export const errBase = t => String(t || '').replace(REPEATED, '');
// An error as one line (#2360): an HTML error page a venue returned (a proxy's 503 page) is cut to its title, as the
// scheduler now records it (terminal/scheduler.py html_reason); rows recorded before that read the same.
const HTML_PAGE = /<(?:!doctype\s+)?html\b[\s\S]*/i, HTML_TITLE = /<(title|h1)>\s*([\s\S]*?)\s*<\/\1>/i;
export const errText = t => errBase(t).replace(HTML_PAGE, page => `${(HTML_TITLE.exec(page)?.[2] || '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim() || 'error page'} (HTML page)`);
const errShape = t => errBase(t).replace(/\d+(?:[.,:]\d+)*/g, '#').replace(/\s+/g, ' ').trim();
export function recentErrors(lists, now = NOW(), {hours = 24, limit = 8} = {}) {
  const seen = new Set(), evs = [];
  for (const e of (lists || []).flat()) {
    if (!e || e.kind !== 'error') continue;
    const t = Date.parse(e.at), id = e.id || `${e.at}|${e.message}`;
    if (!finite(t) || now - t > hours * 3600000 || seen.has(id)) continue;
    seen.add(id); evs.push({text: String(e.message ?? e.text ?? ''), at: e.at, t, reviewed: !!e.reviewed, issue: e.issue || null});
  }
  evs.sort((x, y) => y.t - x.t);
  const groups = new Map();
  for (const e of evs) {
    const k = errShape(e.text), g = groups.get(k);
    if (g) {
      g.count++;
      if (e.reviewed) g.reviewed = true;
      if (e.issue && !g.issue) g.issue = e.issue;
    } else {
      groups.set(k, {text: plain(e.text), at: e.at, count: 1, reviewed: !!e.reviewed, issue: e.issue || null});
    }
  }
  const lines = [...groups.values()];
  return {n: evs.length, lines: lines.slice(0, limit), more: Math.max(0, lines.length - limit)};
}

export const sourceSeverity = s => ({failed:0,error:0,disabled:1,stale:2,missing:3,unknown:3,restored:4,manual:5,fresh:6}[s?.status] ?? 3);
// ---- System freshness (docs/product/ui-spec.md "6 System"): every job and source as one row, worst first, with the reason in
// plain words. A job is late once its last run is older than LATE_AT cadences (the server's own "stale" is 3); a job whose
// cadence is conditional (it runs only in some sessions: `conditional` in /api/system) is never judged late on cadence alone.
export const LATE_AT = 1.5;
export const durText = (s, now) => age(new Date(now - s * 1000).toISOString(), now);
const TONE_RANK = {bad: 0, warn: 1, ok: 2};
const BAD_STATUS = new Set(['failed', 'error', 'stale']), WARN_STATUS = new Set(['disabled', 'missing', 'unknown', 'restored', 'fallback']);
const cadenceSeconds = s => finite(s.cadenceS) ? s.cadenceS : (m => m ? Number(m[1]) * 60 : null)(/^every (\d+) min/.exec(String(s.cadence || '')));
export function freshnessRows(system, now = NOW()) {
  const rows = (system?.sources || []).map(s => {
    const status = s.status || 'unknown', isJob = !!s.job, cad = isJob ? cadenceSeconds(s) : null;
    const lastAt = s.updatedAt || s.restored?.ok_at || null, last = Date.parse(lastAt), age = Number.isFinite(last) ? Math.max(0, (now - last) / 1000) : null;
    const maxAge = isJob ? cad : finite(s.staleAfterHours) ? s.staleAfterHours * 3600 : null;
    const nextAt = isJob && cad && age != null ? new Date(last + cad * 1000).toISOString() : null;
    let tone = BAD_STATUS.has(status) ? 'bad' : WARN_STATUS.has(status) ? 'warn' : 'ok', reason = '', lateS = null;
    if (isJob && cad && age != null && age > cad) lateS = Math.round(age - cad);
    else if (!isJob && maxAge && age != null && age > maxAge && status !== 'manual') lateS = Math.round(age - maxAge);
    if (status === 'stale' && !isJob && maxAge && age != null && age <= maxAge * LATE_AT) tone = 'warn';
    const cls = s.errorClass ? `${s.errorClass.class !== 'unknown' ? s.errorClass.class : 'unknown error'}${s.errorClass.kind && s.errorClass.kind !== 'other' ? `, ${String(s.errorClass.kind).replace(/_/g, ' ')}` : ''}` : '';
    if (status === 'error' || status === 'failed') reason = `Last run failed${cls ? `: ${cls}` : s.error ? `: ${clip(sentenceCase(errBase(s.error)), 80)}` : ''}`;
    else if (status === 'stale') reason = age == null ? 'Has no recent run' : isJob ? `No run for ${durText(age, now)}${cad ? `, expected every ${durText(cad, now)}` : ''}`
      : !maxAge ? `Last update ${durText(age, now)} ago` : lateS ? `Past its ${durText(maxAge, now)} limit by ${durText(lateS, now)}` : `At its ${durText(maxAge, now)} limit`;
    else if (status === 'missing') reason = isJob ? 'Has not run since the restart' : 'Nothing recorded yet';
    else if (status === 'disabled') reason = String(s.error || 'Switched off').replace(/^disabled:\s*/i, '').replace(/^./, c => c.toUpperCase());
    else if (status === 'restored') reason = 'Warming up after the restart';
    else if (status === 'fallback') reason = `Live fetch failed; serving a snapshot${finite(s.ageDays) ? ` ${s.ageDays} day${s.ageDays === 1 ? '' : 's'} old` : ''}`;
    else if (status === 'unknown') reason = 'Status unknown';
    else if (lateS && isJob && !s.conditional && age > cad * LATE_AT) { tone = 'warn'; reason = `Late by ${durText(lateS, now)}`; }
    else if (lateS && !isJob) { tone = 'warn'; reason = `Past its max age by ${durText(lateS, now)}`; }
    const expected = isJob ? (cad ? `every ${durText(cad, now)}` : String(s.cadence || '—').replace(/\s*\(.*$/, '')) : maxAge ? `max ${durText(maxAge, now)}` : String(s.cadence || '—').replace(/\s*\(.*$/, '').slice(0, 40);
    return {src: s, kind: isJob ? 'job' : 'source', name: s.name ?? '', status, tone, reason, lastAt, age, expected, nextAt, lateS: tone === 'ok' ? null : lateS,
      restoredOnly: !!s.restored && !s.updatedAt};
  });
  return rows.sort((a, b) => TONE_RANK[a.tone] - TONE_RANK[b.tone] || sourceSeverity(a.src) - sourceSeverity(b.src) || (b.lateS ?? -1) - (a.lateS ?? -1) || String(a.name).localeCompare(String(b.name)));
}
// ---- System in plain words (docs/product/ui-spec.md "System"). Every job belongs to one purpose, says what it is for, and every
// red or amber row says what it means and whether it needs the owner. The owner acts only on real money, credentials, paid
// plans and removing a safety rule (AGENTS.md); everything else the desk retries or flags by itself.
// A job's plain name and what it is for. Whether it is trading-critical is the served `sources[].critical`, never decided here.
export const JOB_INFO = {
  trader: ['Strategy trader', "checks the plan and sends the day's orders"],
  account: ['Alpaca account', 'reads cash and positions'],
  probes: ['Execution test orders', 'tiny test orders that measure fill cost'],
  hedge: ['Crypto hedge (OKX demo)', 'hedges demo crypto with perpetuals'],
  ledger: ['Trade ledger', 'records every fill'],
  kalshi: ['Kalshi demo account', 'reads the Kalshi demo account'],
  venue_accounts: ['Bybit and Binance accounts', 'reads the other demo accounts'],
  preview: ['Next-session preview', 'shows what the bot plans next'],
  risk: ['Book risk', 'volatility and loss estimates for what we hold'],
  marketdata: ['Cross-venue prices', 'public prices from every exchange'],
  market_read: ['Market read', "regime, mood and the bot's plan"],
  intel: ['Market intelligence', 'news, macro and options reads'],
  scanners: ['Opportunity scanners', 'scans prediction markets for edges'],
  fast: ['Fast scan', 'the same scan, peak sessions only'],
  hl_carry: ['Hyperliquid carry recorder', 'records a study only, places no orders'],
  parity_collect: ['Parity quote collector', 'records Kalshi and Polymarket quotes for a study, no orders'],
  liq_record: ['Liquidation-feed recorder', 'records Bybit and OKX liquidations for a study, no orders'],
  kbook_record: ['Kalshi order-book recorder', 'records Kalshi order books for a study, no orders'],
  forward_benchmark: ['Strategy benchmarks', 'reference lines for the forward records'],
  brief: ['Desk brief', 'the daily written summary'],
  vetoes: ['AI veto scoring', "scores the AI's vetoes afterwards"],
  routines: ['AI routines', 'forecaster, analyst and coordinator'],
  backup: ['Nightly backup', 'copies the volume to the backup bucket'],
  desk_db: ['Desk database', 'writes the logs into desk.sqlite'],
  alerts: ['Alerts', 'opens a GitHub issue when something breaks'],
  notifications: ['Notifications', 'order and system events in the app'],
};
export const jobInfo = row => JOB_INFO[row?.src?.job] || null;
// The job table's groups, from the served `critical` flag (docs/product/ui-contract.md "System page"). A job row that does not
// carry it (older data) is "Not classified": never shown as trading-critical, never dropped.
export const JOB_SPLIT = [{key: 'critical', title: 'Trading-critical', test: c => c === true}, {key: 'support', title: 'Recorders and support', test: c => c === false},
  {key: 'unclassified', title: 'Not classified', test: c => c !== true && c !== false}];
export const jobSplit = jobs => JOB_SPLIT.map(g => ({...g, rows: jobs.filter(r => g.test(r.src?.critical))})).filter(g => g.rows.length);
// What a failure kind means, and whether it needs the owner: a rejected key (401) is a credential, so it does; a timeout, a
// refusal, a rate limit or a dropped connection is the venue's side and the next run tries again.
const KIND_MEANING = [
  [/^tls_handshake_timeout$|^timeout$/, 'The service did not answer in time. The next run tries again.'],
  [/^http_401$/, 'The service rejected our key.', true],
  [/^http_(403|451)$/, 'The service refused the request, usually a region block. Nothing to do on our side.'],
  [/^http_429$/, 'The service rate-limited us. The desk slows down and tries again.'],
  [/^http_5\d\d$/, 'The service had an error on its side. The next run tries again.'],
  [/^connection_|^dns$/, 'The service could not be reached. The next run tries again.'],
];
export function failureMeaning(kind) {
  const hit = KIND_MEANING.find(([re]) => re.test(String(kind || '')));
  return hit ? {text: hit[1], owner: !!hit[2]} : {text: 'It hit an error the desk could not sort. The next run tries again.', owner: false};
}
// One row's plain meaning: {text, owner}. A row on time says nothing.
export function rowMeaning(row) {
  if (row.tone === 'ok') return {text: '', owner: false};
  const s = row.src || {};
  if (row.status === 'error' || row.status === 'failed') return failureMeaning(s.errorClass?.kind);
  if (row.status === 'stale') return {text: row.kind === 'job' ? 'It has stopped running on schedule. The desk restarts it on its own; an alert opens if it stays down.' : 'This data is older than it should be. It refreshes on its next fetch.', owner: false};
  if (row.status === 'fallback') return {text: 'The live feed failed, so the desk is using its last saved copy. Numbers drawn from it are older than they look.', owner: false};
  if (row.status === 'disabled') return {text: 'Switched off here on purpose. Nothing is watching this until it is on.', owner: false};
  if (row.status === 'missing' || row.status === 'restored') return {text: 'Just started. It reports after its first run.', owner: false};
  if (row.lateS) return {text: 'Running behind. It catches up on its own.', owner: false};
  return {text: '', owner: false};
}
// Per-venue reads served by /api/system venues (lab/venues/stats.py): failures and timeouts in 24 h, the last hour's
// p50/p95 in ms, what one read is (basis 'job': one scheduled venue job run; 'request': one call on the wire) and as_of.
// Not served (an older build, or the block failed): every figure null, never 0. Served with no read of this venue: 0 reads.
export function venueReads(system, venue) {
  const block = system?.venues, served = !!block && typeof block === 'object' && !block.error;
  const r = served ? block[venue] : null;
  if (!served) return {served, reads: null, errors: null, timeouts: null, p50: null, p95: null, basis: null, asOf: null};
  return {served, reads: r?.requests_24h ?? 0, errors: r?.errors_24h ?? 0, timeouts: r?.timeouts_24h ?? 0, p50: r?.p50_ms ?? null,
    p95: r?.p95_ms ?? null, basis: r?.basis || null, asOf: r?.as_of || null};
}
// "All 26 jobs and 4 sources on time"; null while anything is red or amber. One wording for the answer and the panel.
export function onTimeText(rows) {
  if (!rows.length || rows.some(r => r.tone !== 'ok')) return null;
  const jobs = rows.filter(r => r.kind === 'job').length, sources = rows.length - jobs;
  return `All ${jobs && sources ? `${jobs} job${jobs === 1 ? '' : 's'} and ${plural(sources, 'source')}` : jobs ? plural(jobs, 'job') : plural(sources, 'source')} on time`;
}

// ---- Decision log materiality (one place). A line is material when it is an event someone decided or the book felt:
// a decision, a kill, an order, a block, a failed or missing record, the newest release, or a weight change of at least
// WEIGHT_MIN_PP percentage points. Minor: a rule in force with nothing wrong, an older release, a hold that changed
// nothing, a re-weight under the threshold. Identical repeats (same kind, text and status) collapse into one line with a count.
export const WEIGHT_MIN_PP = 1;
const MINOR_KINDS = new Set(['rule', 'hold', 'unchanged']);
export function journalSplit(lines) {
  const folded = [];
  const seen = new Map();
  for (const l of lines || []) {
    const key = `${l.kind}|${l.text}|${l.status || ''}`, first = seen.get(key);
    if (first) { first.count += 1; first.since = l.at || first.since; continue; }
    const line = {...l, count: 1, since: l.at};
    seen.set(key, line); folded.push(line);
  }
  const newestRelease = folded.find(l => l.kind === 'release');
  const material = l => l.status && l.status !== 'ok' ? true
    : finite(l.delta) ? Math.abs(l.delta) >= WEIGHT_MIN_PP
    : l.kind === 'release' ? l === newestRelease
    : !MINOR_KINDS.has(l.kind);
  return {material: folded.filter(material), minor: folded.filter(l => !material(l))};
}

// The Research page's one sentence: what trades and how it is doing against its backtest.
export const researchSentence = (clauses = []) => { const t = (clauses.some(c => !c.quiet) ? clauses.filter(c => !c.quiet) : clauses).map(c => String(c.text || '')).filter(Boolean).slice(0, 2); return t.length ? `${t.join('; ')}.` : 'Strategy records unavailable.'; };
// A sleeve the owner paused where it trades (`alphas[].paused`, venue-aware: live.sleeve_pause) trades nothing: no page
// counts it as live or ranks it against its kill (#2360). The plan's `limits.sleeve_pauses` lists every venue's pause
// (crypto holds only on Alpaca), so it is not read here (#2749); the Settings page shows it.
// A pause limited to one venue (`plan.value.limits.sleeve_pauses[id].venue`; crypto sleeves only, live.sleeve_venue) while the
// service's `CRYPTO_VENUE` moves the sleeve to a demo spot venue: it is paused on one venue and trading on the other, and
// no page counts it as paused. `null` for a pause that holds everywhere.
const SPOT_VENUES = new Set(['bybit', 'okx']);
export function pauseVenues(a, desk) {
  const where = String(desk?.plan?.value?.limits?.sleeve_pauses?.[a?.id]?.venue || '').toLowerCase();
  if (!where) return null;
  const now = String(desk?.settings?.env?.CRYPTO_VENUE?.value || '').toLowerCase();
  return {paused: where, trades: SPOT_VENUES.has(now) && now !== where ? now : null};
}
// "Paused on Alpaca · trading on Bybit demo": one clause per venue, never one tag for both.
export const pauseWhere = (a, desk) => { const v = pauseVenues(a, desk); return v ? `Paused on ${venueName(v.paused)}${v.trades ? ` · trading on ${venueName(v.trades)} demo` : ''}` : ''; };
export const isPaused = (a, desk) => !pauseVenues(a, desk)?.trades && Boolean(a?.paused || String(a?.state || '').toLowerCase() === 'paused');
export function researchForwardAnswer(desk) {
  if (!Array.isArray(desk?.alphas)) return [{text:'Strategy records unavailable',href:'#research/section%3Asleeves'}];
  const gated = desk.alphas.filter(a=>['PASS','INCUBATE'].includes(a.state)), live = gated.filter(a=>!isPaused(a,desk)), paused = gated.length-live.length;
  // Where each fill record sits among the holdout's same-length windows (backtest.range, lab/desk/alphas.py pace_range):
  // under the average is normal about half the time, so only "below" (under the 5th percentile) and "watch" (20th) count.
  const comparisons=live.map(a=>{
    const f=a.forward_fill, r=a.backtest?.range;
    const usable=f?.status === 'reconciled' && f.meta?.status === 'ok' && finite(f.pnl) && ['in_range','watch','below','too_early'].includes(r?.verdict);
    return {a,f,r,usable};
  });
  const known=comparisons.filter(c=>c.usable), judged=known.filter(c=>c.r.verdict !== 'too_early');
  const count=v=>judged.filter(c=>c.r.verdict === v).length, below=count('below'), watch=count('watch');
  const range=(values,format)=>Math.min(...values) === Math.max(...values) ? format(values[0]) : `${format(Math.min(...values))} to ${format(Math.max(...values))}`;
  let pace=!known.length ? 'Fill/backtest comparison unavailable'
    : !judged.length ? 'Too early to compare with the backtest'
    : `${judged.length-below-watch === live.length ? 'all' : `${judged.length-below-watch} of ${live.length}`} inside backtest range${below ? `; ${below} below it` : ''}${watch ? `; ${watch} to watch` : ''}`;
  if (known.length) {
    const sample=known.every(c=>finite(c.f.n)) ? range(known.map(c=>c.f.n),n=>num(n,0)).replace(' to ','–') : 'unknown';
    pace+=` (paper fills ${range(known.map(c=>c.f.pnl),p=>sPct(p))} over ${sample} sessions)`;
    if (known.length<live.length) pace+=`; ${live.length-known.length} ${live.length-known.length === 1 ? 'has' : 'have'} no current fill`;
  }
  const nth=n=>`${num(n,0)}${[11,12,13].includes(n%100) ? 'th' : ({1:'st',2:'nd',3:'rd'})[n%10] || 'th'}`;
  const rangeTitle=c=>!c.usable ? 'comparison unavailable' : c.r.verdict === 'too_early' ? `fill ${sPct(c.f.pnl,2)} over ${num(c.r.days,0)} days: too early (${num(c.r.windows,0)} unseen-data windows)`
    : `fill ${sPct(c.f.pnl,2)} over ${num(c.r.days,0)} days is the ${nth(c.r.percentile)} percentile of ${num(c.r.windows,0)} unseen-data windows (median ${sPct(c.r.p50,1)}, 5th ${sPct(c.r.p5,1)}): ${c.r.verdict.replace('_',' ')}`;
  const scanners = desk.alphas.filter(a=>['USD per contract','USD per $1 set','return per $1 notional'].includes(a.forward?.unit));
  const degraded=a=>[a.forward.meta?.status,a.forward.signals?.meta?.status].some(status=>['failed','stale','missing'].includes(status));
  const promising=scanners.filter(a=>{const f=a.forward.signals || a.forward;return !degraded(a) && finite(f.events) && f.events>=50 && finite(f.mean) && f.mean>0 && finite(f.t) && f.t>=2;}).length;
  const unknown=scanners.filter(a=>{const f=a.forward.signals || a.forward;return !finite(f.events) || f.events>=50 && (!finite(f.mean) || !finite(f.t)) || degraded(a);}).length;
  const ai=desk.alphas.find(a=>a.id === 'ai-ideas')?.forward, n=ai?.n_closed;
  return [{text:`Live: ${live.filter(a=>a.state === 'PASS').length} PASS, ${live.filter(a=>a.state === 'INCUBATE').length} on trial${paused ? ` (${paused} more paused, not counted)` : ''}`,href:'#research/section%3Asleeves'},
    {text:pace,quiet:!known.length,tone:below ? 'warn' : '',href:'#research/section%3Asleeves',title:comparisons.map(c=>`${c.a.name || c.a.id}: ${rangeTitle(c)}; ${c.f?.pnl_at || 'date unavailable'}; source ${c.f?.meta?.status || 'unknown'}; ${c.f?.meta?.basis_reason || c.f?.label || 'fill basis unavailable'}`).join(' | ')},
    {text:scanners.length ? `${promising ? `${promising} scanner${promising === 1 ? '' : 's'} promising` : 'no scanner promising'}${unknown ? `; ${unknown} unknown` : ''}` : 'Scanner records unavailable',href:'#research/section%3Asleeves',title:'Signal scorecard gate: at least 50 settled events, positive net mean and event-clustered t ≥ 2. Demo fill results remain separate in each scanner row.'},
    {text:`AI ideas: ${finite(n) ? n<10 ? `${n} closed, too few to judge` : `${n} closed; unproven` : 'sample unavailable'}`,href:'#research/ai-analyst'}];
}

// ---- command bar: pages, alphas, symbols, venues, experiments
export function commandItems(desk, research) {
  const items = PAGES.flatMap((p, i) => p.segments.map((s, j) => ({kind: 'Page', label: j ? `${p.title} · ${s.title}` : p.title, hint: j ? p.title : `${p.key}`,
    href: j ? `#${p.id}/${s.id}` : `#${p.id}`, keys: `${p.id} ${p.title} ${s.id} ${s.title} ${s.view}`})));
  for (const a of desk?.alphas || []) items.push({kind: 'Alpha', label: a.name, hint: a.state, href: routeFor('alpha', a.id), keys: `${a.id} ${a.edge}`});
  for (const r of desk?.cross_venue?.rows || []) items.push({kind: 'Market', label: `${r.symbol} cross-venue`, hint: price(r.ref_mid), href: `#markets/${r.symbol}`});
  for (const v of desk?.venues || []) items.push({kind: 'Venue', label: `${v.name} ${v.env}`, hint: v.readiness?.stage || '', href: hashFor('execution', v.id)});
  for (const e of research?.leaderboard?.experiments || []) items.push({kind: 'Experiment', label: e.experiment, hint: e.verdict || e.stage || '', href: `#research/${e.experiment}`});
  return items;
}

// ---- equity gaps (#70, docs/product/ui-spec.md "Equity gaps"): /api/equity drops history points that disagree with the
// account. `source: '1W-fallback'` uses its own fallback.dropped_n for gaps, not the rejected original read.
// `source: 'history'` with `dropped_n > 0` has a gap: one muted line names it (and the chart breaks the line there).
// A payload without these fields says nothing.
export function equityNote(e, venue = 'alpaca') {
  // The 1W fallback is real data, but its own read can drop up to half its points (`fallback.dropped_n`; the top-level
  // `dropped_n` counts the rejected 1D points): then it has a gap too, and the line breaks there (#80).
  if (e?.source === '1W-fallback') {
    const f = e.fallback?.dropped_n;
    return {label: 'from the 1W history (15-min)', gap: finite(f) && f > 0 ? `${f} point${f === 1 ? '' : 's'} of the 1W history dropped: ${venueName(venue)}'s history disagrees with the account` : null};
  }
  const n = e?.dropped_n;
  if (e?.source !== 'history' || !finite(n) || n <= 0) return {label: null, gap: null};
  return {label: null, gap: `${n} point${n === 1 ? '' : 's'} dropped: ${venueName(venue)}'s history disagrees with the account`};
}
// Where a `history` curve has a gap, whitespace points break the line instead of joining the neighbours: a step
// more than 1.5x the curve's usual step (its median) is a gap.
export function gapBreaks(points, gapped) {
  const pts = (points || []).filter(p => Array.isArray(p));
  if (!gapped || pts.length < 3) return pts;
  const t = p => typeof p[0] === 'number' ? p[0] : Date.parse(p[0]) / 1000;
  const steps = pts.slice(1).map((p, i) => t(p) - t(pts[i])).filter(d => d > 0).sort((a, b) => a - b);
  const step = steps[Math.floor(steps.length / 2)];
  const out = [pts[0]];
  for (let i = 1; i < pts.length; i++) {
    if (step && t(pts[i]) - t(pts[i - 1]) > 1.5 * step) out.push([t(pts[i - 1]) + step, null]);
    out.push(pts[i]);
  }
  return out;
}

// ---- equity ranges and the broker selector (#2982, docs/product/ui-spec.md "Equity ranges"). One chart: the Desk's `EQ`.
// A range is a button (day, week, month, three months, all time); an account is one broker or the labelled total. The
// choice lives in the URL as `?eq=<account>.<range>` and the journal's link carries it.
export const EQ_RANGES = [['1D', '1D', 'Day'], ['1W', '1W', 'Week'], ['1M', '1M', 'Month'], ['3M', '3M', '3 months'], ['ALL', 'All', 'All time']];
export const EQ_ACCOUNTS = ['alpaca', 'okx', 'bybit', 'kalshi', 'total'];
export const eqRangesFor = account => account === 'total' ? EQ_RANGES.filter(r => r[0] !== '1D') : EQ_RANGES;  // the total is daily bars
// The range the chart opens on: a month for an account (the desk rebalances daily, so a day is one flat line), all time for the total.
export const eqDefault = account => account === 'total' ? 'ALL' : '1M';
export const eqKey = (account, range) => range === '1D' ? account : `${account}:${range}`;
export const eqName = account => account === 'total' ? 'Total' : `${venueName(account)} ${account === 'alpaca' ? 'paper' : 'demo'}`;
export const equityUrl = (account, range) => `/api/equity?period=${encodeURIComponent(range)}${account === 'alpaca' ? '' : `&venue=${encodeURIComponent(account)}`}`;
export function eqFromSearch(search) {
  const [account, range] = (new URLSearchParams(search).get('eq') || '').split('.');
  if (!EQ_ACCOUNTS.includes(account)) return null;
  const r = EQ_RANGES.find(x => x[0] === (range || eqDefault(account)).toUpperCase());
  return r && eqRangesFor(account).some(x => x[0] === r[0]) ? {account, range: r[0]} : {account, range: eqDefault(account)};
}
export function eqSearch(search, account, range) {
  const p = new URLSearchParams(search);
  if (account === 'alpaca' && range === eqDefault(account)) p.delete('eq'); else p.set('eq', `${account}.${range}`);
  const s = p.toString();
  return s ? `?${s}` : '';
}
const eqDay = t => dayIL(new Date(t * 1000).toISOString());
// What stands under the chart for a longer range: whose money, from which recorded day, the change without the marked
// flows, what was marked and what the total leaves out. `empty` is the state for an account with no stored history.
export function equityCaption(e, account, range) {
  if (!e || e.error || e.notServed || range === '1D') return null;
  const name = eqName(account), pts = e.points || [];
  if (!pts.length) {
    if (e.first_at) return {lines: [], empty: `${name} has no recorded bar in this range; its first recorded day is ${dayIL(e.first_at)}.`};
    return {lines: [], empty: account === 'total'
      ? e.unavailable ? `No total: ${e.unavailable}.` : `No total yet: ${(e.excluded || []).map(x => `${venueName(x.venue)} ${x.reason}`).join('; ') || 'no account has a recorded daily bar'}.`
      : `No recorded history for ${name} in this range. The desk keeps one read every 5 minutes and one daily bar for good, so the line starts on the first day it has read.`};
  }
  const lines = [];
  const change = finite(e.change) ? `change ${sUsd(e.change).replace('−', '−⁠')}${e.markers?.length ? ` without ${plural(e.markers.length, 'marked flow')}` : ''}` : 'change needs two days';
  lines.push(`${account === 'total' ? 'Total, paper and demo money' : name} · first recorded day ${e.first_at ? dayIL(e.first_at) : '—'} · ${change}`);
  if (account === 'total') {
    lines.push(`Adds ${(e.accounts || []).map(a => `${a.name} (from ${dayIL(a.first_at)})`).join(', ')}, on the days all have a bar.${(e.excluded || []).length ? ` Not added: ${e.excluded.map(x => `${venueName(x.venue)} (${x.reason})`).join(', ')}.` : ''}`);
  }
  if (e.markers?.length) {
    const kind = m => m.kind === 'cashflow' ? 'deposit or cash journal' : 'step of 20% or more in a day (reset or deposit)';
    lines.push(`Marked, not performance: ${e.markers.slice(0, 3).map(m => `${eqDay(m.at)} ${sUsd(m.amount)} ${kind(m)}`).join('; ')}${e.markers.length > 3 ? `; ${e.markers.length - 3} more` : ''}.`);
  }
  lines.push(`As of ${hmIL(e.at)} IL: ${e.basis || 'recorded reads'}.`);
  return {lines, empty: null};
}

// The account's return over a range beside SPY and the 3-month T-bills over the same first and last days, as `/api/equity` serves
// them (`change_return`, `benchmarks`; lab/desk/book.py `range_benchmarks`, #3612). On Alpaca all time it is the return since the
// account's first funded day. Never computed here: a part the API could not give is null with its reason. null: not a daily
// range, or an old server without the fields (the 1D and 1W ranges and the demo accounts serve none).
export function rangeReturn(e) {
  if (!e || e.error || e.notServed || !('change_return' in e)) return null;
  const b = e.benchmarks || {}, spy = b.spy || {}, bills = b.tbills || {};
  const part = (v, why, fallback) => ({value: finite(v) ? v : null, why: finite(v) ? '' : why || fallback});
  const own = part(e.change_return, e.change_return_reason, 'no return is served for this range'), s = part(spy.return, spy.reason, 'no SPY return is served'),
    t = part(bills.return, bills.reason, 'no T-bill return is served');
  const since = b.start || (e.first_at ? String(e.first_at).slice(0, 10) : null);
  const title = [since && b.end && `${since} to ${b.end}`, finite(e.change_return) && e.basis, s.value !== null && spy.basis && `SPY: ${spy.basis}`, t.value !== null && bills.basis && `T-bills: ${bills.basis}`,
    own.why && `Return: ${own.why}`, s.why && `SPY: ${s.why}`, t.why && `T-bills: ${t.why}`].filter(Boolean).join('\n');
  return {own, spy: s, bills: t, since, until: b.end || null, title};
}

// ---- keys (docs/product/ui-spec.md "Keys"): what a key press does on a page, or null. Dialogs, the chart drawer and text
// inputs take their keys first (v2.js).
export function keyAction(e, page) {
  const k = e?.key;
  if (e?.metaKey || e?.ctrlKey) return String(k).toLowerCase() === 'k' && !e.altKey ? {type: 'palette'} : null;
  if (e?.altKey) return null;
  if (/^[1-9]$/.test(k) && PAGES[+k - 1]) return {type: 'page', page: PAGES[+k - 1].id};  // 1-5; 6 and 7 do nothing
  if (k === 'j' || k === 'ArrowDown') return {type: 'move', delta: 1};
  if (k === 'k' || k === 'ArrowUp') return {type: 'move', delta: -1};
  if (k === 'Enter') return {type: 'open'};
  if (k === 'Escape') return {type: 'close'};
  if (k === '/') return {type: 'palette'};
  if (k === '?') return {type: 'help'};
  if (k === 'v' && ['research', 'alpha'].includes(page)) return {type: 'venue'};
  if (k === 'b' && page === 'markets') return {type: 'board'};
  return null;
}

// ---- routing: #page[/id]. Bookmarks of the retired v1 screens land on the page that now answers their question.
export const LEGACY_PAGES = {economy: 'markets', book: 'desk', positions: 'desk', portfolio: 'desk', alpha: 'research', strategies: 'research', scanners: 'research', forecasts: 'research',
  execution: 'trades', pnl: 'trades/journal', settings: 'system/settings'};
const SLEEVE_PAGES = new Set(['alpha', 'strategies', 'scanners', 'forecasts']);
// Retired top-level pages whose entity suffix still means the same record under the new tab.
const LEGACY_VIEWS = {economy: 'markets', execution: 'execution', pnl: 'pnl', settings: 'settings'};
export const sleeveKey = id => `sleeve:${id}`;
// A sleeve and its saved experiment may share an ID. The route and row key retain their entity type.
export function researchEntity(id) {
  if (typeof id !== 'string' || !id || id.startsWith('section:') || id.startsWith('evidence:')) return null;
  return id.startsWith('sleeve:') ? {kind: 'sleeve', id: id.slice(7)} : {kind: 'experiment', id};
}
export function parseHash(hash) {
  const [page, ...rest] = String(hash || '').replace(/^#/, '').split('/');
  const id = rest.length ? decodeURIComponent(rest.join('/')) : null;
  if (SLEEVE_PAGES.has(page)) return {page: 'research', id: id ? id.startsWith('evidence:') ? id : sleeveKey(id) : 'section:sleeves'};
  if (Object.hasOwn(LEGACY_VIEWS, page)) return {page: LEGACY_VIEWS[page], id};  // Economy joined Markets; Execution, Journal and Settings became segments
  if (Object.hasOwn(LEGACY_PAGES, page)) return {page: LEGACY_PAGES[page], id: null};
  const tab = tabOf(page);
  if (!tab) return {page: VIEWS.some(v => v.id === page) ? page : 'desk', id};
  const [head, ...tail] = rest;
  if (page === 'research' && head === 'ratings') return {page: tab.segments[0].view, id: 'section:ratings'};  // Quant Desk ratings (#2478)
  if (page === 'research' && head === 'strategies') return {page: tab.segments[0].view, id: 'section:sleeves'};  // the Strategies fold is the sleeve monitor now
  const seg = head != null && tab.segments.find(s => s.id && s.id === head);
  if (page === 'system' && head === 'journal') return {page: 'pnl', id: tail.length ? decodeURIComponent(tail.join('/')) : null};
  if (seg) return {page: seg.view, id: tail.length ? decodeURIComponent(tail.join('/')) : seg.target || null};
  return {page: tab.segments[0].view, id};
}
// A hash on a retired page (or a retired segment) and the canonical hash it redirects to; null when it is current.
// Sections that left the Desk (UI_SPEC "Tidy rules"): an old link or a notification lands on their new home.
const DESK_MOVED = {strategies: '#research/strategies', 'ai-analyst': '#research/ai-analyst', bot: '#trades', closed: '#trades/journal', briefing: '#system/briefing'};
export function legacyRedirect(hash) {
  const raw = String(hash || '').replace(/^#/, ''), [page, head] = raw.split('/');
  if (page === 'desk' && Object.hasOwn(DESK_MOVED, head)) return DESK_MOVED[head];
  if (!(Object.hasOwn(LEGACY_PAGES, page) || (page === 'system' && head === 'journal'))) return null;
  const {page: view, id} = parseHash(hash);
  return hashFor(view, id);
}

// Canonical sleeve routes are namespaced within Research; existing experiment routes remain unchanged.
export function routeFor(kind, id) {
  if (kind === 'journal') return '#trades/journal';
  const page = {alpha: 'research', sleeve: 'research', experiment: 'research', position: 'desk'}[kind];
  const key = ['alpha', 'sleeve'].includes(kind) ? sleeveKey(id) : id;
  return page && id != null && id !== '' ? `#${page}/${encodeURIComponent(key)}` : null;
}

// Sparkline path for inline SVG (values only; the caller sizes the box).
export function sparkPath(points, w = 64, h = 16) {
  const v = (points || []).map(p => Array.isArray(p) ? p[1] : p).filter(finite);
  if (v.length < 2) return '';
  const lo = Math.min(...v), hi = Math.max(...v), span = hi - lo || 1;
  return v.map((y, i) => `${i ? 'L' : 'M'}${(i / (v.length - 1) * w).toFixed(1)},${(h - 1 - (y - lo) / span * (h - 2)).toFixed(1)}`).join('');
}

// ---- facts with `meta` (#160 contract as amended in #122 5847772265: {as_of, source, env, basis, status, reason?,
// failed_at?, last_ok_at?, link?}; env is the account environment, basis observed|broker-confirmed|modelled|simulated).
// Freshness and failure are read
// from `meta` only, never inferred here. A fact without `meta` says so rather than passing as current.
export const META_STATUS = {ok: '', stale: 'STALE', failed: 'FAILED', missing: 'MISSING'};
export function metaLine(meta, now = NOW()) {
  if (!meta || typeof meta !== 'object') return {text: 'no meta served', warn: true, status: null};
  const when = meta.as_of ? (String(meta.as_of).length === 10 ? meta.as_of : `${dayIL(meta.as_of)} ${hmIL(meta.as_of)} IL (${ago(meta.as_of, now)})`) : 'no time';
  const bad = meta.status && meta.status !== 'ok';
  // A derived series with estimated inputs says which (`basis_reason`, #162 review): its basis is never read as confirmed.
  const basis = meta.basis && meta.basis_reason ? `${meta.basis} (${clip(meta.basis_reason, 140)})` : meta.basis;
  return {text: [meta.env, basis, meta.source, bad ? `${meta.status}: ${meta.reason || 'no reason given'}` : `as of ${when}`].filter(Boolean).join(' · '),
    warn: !!bad, status: meta.status || null, title: bad && meta.as_of ? `last record ${when}` : ''};
}

// ---- forward record (#124/#137 fields on an Alpaca sleeve): model NAV (drives the kill rules) vs fill NAV
// (broker fills, net of fees). `forward_fill.status`: inception | reconciled | unavailable. A null point is a day that
// could not be reconciled: a gap, never 0 and never the model value.
export const FILL_STATUS = {inception: ['INCEPTION', 'st-demo'], reconciled: ['RECONCILED', 'st-pass'], unavailable: ['UNAVAILABLE', 'st-warn']};
export const hasFillRecord = a => !!a?.forward_fill && typeof a.forward_fill === 'object';
export function forwardRecord(a, now = NOW()) {
  if (!hasFillRecord(a)) return null;
  const ff = a.forward_fill, dv = a.divergence || {}, kill = a.risk?.kill, dd = a.risk?.drawdown;
  const since = a.forward?.since || null, t0 = Date.parse(since);
  const [label, cls] = FILL_STATUS[ff.status] || [String(ff.status || 'unknown').toUpperCase(), 'st-warn'];
  const series = ff.series || [];
  return {
    status: ff.status || null, statusLabel: label, statusCls: cls, reason: ff.reason || null,
    // The fill P&L is the last *available* point: shown only with its status and its own date (#138 item 3).
    pnl: finite(ff.pnl) ? ff.pnl : null, pnlAt: ff.pnl_at || null,
    modelPnl: finite(a.forward?.pnl) ? a.forward.pnl : null, divergence: finite(dv.latest) ? dv.latest : null,
    available: finite(ff.available_n) ? ff.available_n : series.filter(p => p[1] !== null).length, n: finite(ff.n) ? ff.n : series.length,
    gaps: series.filter(p => p[1] === null).length, since: ff.since || null, fees: finite(ff.fees_total) ? ff.fees_total : null,
    daysLive: Number.isFinite(t0) ? Math.max(0, Math.floor((now - t0) / 86400000)) : null, liveSince: since,
    kill: finite(kill) ? kill : null, drawdown: finite(dd) ? dd : null,
    // Distance to the kill rule in percentage points of model NAV drawdown (the series the rule reads).
    toKill: finite(kill) && finite(dd) ? dd - kill : null,
    meta: {model: a.forward?.meta || null, fill: ff.meta || null, divergence: dv.meta || null},
  };
}
// Dated reference context is independent of the legacy forward chart and experiment curves.
export const isAiSleeve = a => a?.family === 'ai';
export const hasForwardReference = a => !!a && !isAiSleeve(a) && venueRole(a, 'alpaca') === 'execute' && a.forward?.unit === 'return';
export const forwardReferenceVersion = summary => JSON.stringify(summary ?? null, (_key, value) =>
  value && typeof value === 'object' && !Array.isArray(value) ? Object.fromEntries(Object.keys(value).sort().map(k => [k, value[k]])) : value);
export function forwardReferenceStatus(a, readFailed = false) {
  const s = a?.forward_benchmark, job = s?.job?.status, meta = s?.meta?.status;
  const state = readFailed ? 'read failed' : !s ? 'unavailable' : job === 'failed' ? 'failed'
    : job == null ? 'unrun' : !['current','restored'].includes(job) ? 'unknown'
    : !['ok'].includes(meta) ? meta || 'unknown' : job === 'restored' ? 'restored'
    : ['fill','model'].some(k => !s[k] || s[k].state === 'unavailable') ? 'unavailable'
    : ['fill','model'].some(k => s[k].state === 'ended') ? 'ended'
    : ['fill','model'].some(k => s[k].state !== 'complete') ? 'partial' : 'available';
  return {state, text: `${state} · basis unverified`, usable: !readFailed && ['current','restored'].includes(job) && meta === 'ok',
    reason: readFailed ? 'Desk read failed; reference freshness unknown' : s?.meta?.reason || (!s ? 'reference summary not served' : null)};
}
// One entry per typed sleeve identity. A changed publication (including epoch/failure state) invalidates it;
// leaving the sleeve cancels its pending result. Returning can reuse only a completed identical publication.
export function createForwardReferenceReader(request) {
  const entries = Object.create(null);
  let active = null;
  const select = a => {
    const next = hasForwardReference(a) ? {key: sleeveKey(a.id), name: a.id, version: forwardReferenceVersion(a.forward_benchmark)} : null;
    if (active?.key !== next?.key || active?.version !== next?.version) {
      if (active && entries[active.key]?.status === 'loading') delete entries[active.key];
      active = next;
    }
    if (active && entries[active.key]?.version !== active.version) delete entries[active.key];
    return active;
  };
  return {entries, select,
    async load(a, retry = false) {
      const key = sleeveKey(a.id), version = forwardReferenceVersion(a.forward_benchmark);
      if (!active || active.key !== key || active.version !== version) return false;
      const prior = entries[key];
      if (prior && (prior.status !== 'failed' || !retry)) return false;
      const entry = entries[key] = {version, status: 'loading', detail: null};
      const current = () => active?.key === key && active.version === version && entries[key] === entry;
      try {
        const body = await request(`/api/detail?kind=forward_benchmark&name=${encodeURIComponent(a.id)}`);
        if (!current()) return false;
        if (body?.kind !== 'forward_benchmark' || body.sleeve !== a.id || forwardReferenceVersion(body.summary) !== version)
          throw new Error('Reference publication changed or identity mismatched; refresh Desk, then retry.');
        if (!Array.isArray(body.series?.columns) || !Array.isArray(body.series?.rows))
          throw new Error('Reference detail schema unavailable.');
        entry.status = 'loaded'; entry.detail = body;
      } catch (error) {
        if (!current()) return false;
        entry.status = 'failed'; entry.error = error?.message || 'Reference detail read failed.';
      }
      return true;
    },
  };
}
// The chart's series, in NAV levels so the lines' gap is the served divergence: model NAV on the valuation dates, fill
// NAV as served (`forward_fill.fill_nav`; null stays null: a gap), and model − fill.
export function fillChartSeries(a) {
  if (!hasFillRecord(a)) return null;
  const ff = a.forward_fill;
  return {model: (ff.model_nav || []).map(([t, v]) => [t, finite(v) ? v : null]),
    fill: (ff.fill_nav || []).map(([t, v]) => [t, finite(v) ? v : null]),
    divergence: (a.divergence?.series || []).map(([t, v]) => [t, finite(v) ? v : null])};
}

// A current journal boundary: the served `risk.kill_level`, never a peak inferred from the chart's truncated history.
const modelTimestamp = value => {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return null;
  const day=Date.parse(value.slice(0,10)+'T12:00:00Z'), at=Date.parse(value);
  return Number.isFinite(day) && new Date(day).toISOString().slice(0,10) === value.slice(0,10) && Number.isFinite(at) ? at : null;
};
export function modelKillReference(a, desk, context = {}) {
  const absent=reason=>({status:'unavailable',reason,level:null,cumulative:null,at:null});
  if (isAiSleeve(a) || a?.forward?.unit !== 'return' || venueRole(a,'alpaca') !== 'execute') return {status:'unsupported'};
  const account=desk?.accounts?.alpaca_strategy, journal=desk?.accounts?.sleeves?.[a.id], risk=a.risk, meta=a.forward?.meta;
  if (context.readFailed || desk?.error || account?.status !== 'current' || account.error || account.restored)
    return absent('current account read unavailable');
  // `current` above identifies the last successful account read, not the job's freshness. Research receives this
  // per-job basis on every Desk poll; optional System/Desk source caches can be absent or older than this payload.
  const sources=desk?.bot?.liveness?.basis;
  const accountSources=Array.isArray(sources) ? sources.filter(s=>s?.job === 'account') : [];
  if (accountSources.length !== 1 || accountSources[0].error || !['fresh','running'].includes(accountSources[0].status)) return absent('account source not current');
  if (a.forward.basis !== 'model' || journal?.nav_basis !== 'model' || meta?.basis !== 'modelled' || meta.env !== 'paper') return absent('model provenance unavailable');
  if (meta.status !== 'ok' || !meta.source || modelTimestamp(meta.as_of) == null || modelTimestamp(meta.as_of) > NOW() || meta.error || journal.error || journal.restored || risk?.error || risk?.restored)
    return absent('model source unavailable');
  if (risk?.kill_basis !== 'rule' || !finite(risk.kill) || risk.kill <= -1 || risk.kill >= 0) return absent('valid loss limit unavailable');
  const updated=modelTimestamp(journal.updated), riskAt=modelTimestamp(risk.as_of), readAt=modelTimestamp(account.asOf);
  if (updated == null || riskAt == null || updated !== riskAt || readAt == null || readAt < updated || readAt > NOW()) return absent('journal and risk dates do not match a current read');
  const level=risk.kill_level;
  if (!finite(level) || level <= 0) return absent('valid loss limit boundary unavailable');
  const at=new Date(updated).toISOString().replace('.000Z','Z');
  return {status:'available',level,cumulative:level-1,at,label:`Current planned-value loss limit · ${at.slice(0,10)}`};
}

// ---- decision journal (`journal` in /api/system, lab/desk/journal.py): dated decisions, kills and releases.
export const JOURNAL_KINDS = {decision: ['DECISION', 'st-k-decision'], rule: ['RULE', 'st-k-code'], kill: ['KILL', 'st-kill'], release: ['RELEASE', 'st-pass']};
export const journalServed = system => !!system?.journal && Array.isArray(system.journal.entries);
// A decision recorded mid-sentence ("at that review …") starts with a capital; a leading id ("etf-sma-trend …",
// "asset_fair:KXINX …") is a name and keeps its case.
export const sentenceCase = t => typeof t === 'string' && /^[a-z]+\s/.test(t) ? t[0].toUpperCase() + t.slice(1) : t;
export function journalLines(system, kind = 'all') {
  if (!journalServed(system)) return null;
  const all = system.journal.entries.filter(e => e && typeof e === 'object');
  const kinds = [...new Set(all.map(e => e.kind))];
  const lines = all.filter(e => kind === 'all' || e.kind === kind).map((e, i) => ({
    id: `j${i}`, kind: e.kind, label: (JOURNAL_KINDS[e.kind] || [String(e.kind || '').toUpperCase()])[0], cls: (JOURNAL_KINDS[e.kind] || [null, ''])[1],
    // A release line repeats its UTC time beside the row's IL time ("Release 2026-10-23 17:15: 26 PRs"): the row keeps
    // the count, the RELEASE label says the rest.
    text: sentenceCase(e.kind === 'release' && typeof e.text === 'string' ? e.text.replace(/^Release \d{4}-\d\d-\d\d \d\d:\d\d:\s*/, '') : e.text) || '—', detail: e.detail || '', at: e.meta?.as_of || null, source: e.meta?.source || null, link: e.meta?.link || null,
    status: e.meta?.status || null, reason: e.meta?.reason || null,
    route: e.related?.kind === 'alpha' ? routeFor('alpha', e.related.id) : null}));
  const failed = Object.entries(system.journal.parts || {}).filter(([, m]) => m?.status === 'failed').map(([k, m]) => ({part: k, reason: m.reason || 'no reason given'}));
  return {lines, kinds, failed, meta: system.journal.meta || null};
}
// The model-vs-fill chart needs two dated points on either line; before that the forward P&L chart stands.
export function useFillChart(a) {
  const s = fillChartSeries(a);
  return !!s && Math.max(s.model.length, s.fill.length) >= 2;
}

// Market prices are recorded Coinbase midpoints, not executable quotes or a full market universe.
// Chart capability is independent of the optional cross-venue snapshot warming up.
export const MARKET_OHLC_SYMBOLS = ['BTC', 'ETH', 'SOL'];
export const marketSymbols = desk => [...new Set([...MARKET_OHLC_SYMBOLS, ...(desk?.cross_venue?.rows || []).map(r => r.symbol).filter(s => /^[A-Z0-9]{1,12}$/.test(s))])];
export function marketPricePoints(payload) {
  const sorted = (payload?.series?.ref || []).filter(p => Array.isArray(p) && Number.isFinite(Date.parse(p[0])) && finite(p[1]) && p[1] > 0)
    .slice().sort((a, b) => Date.parse(a[0]) - Date.parse(b[0]));
  // Stable sort preserves provider order for duplicates; keep its first valid observation.
  return sorted.filter((p, i) => !i || Date.parse(p[0]) !== Date.parse(sorted[i - 1][0]));
}

export const MARKET_NAMES = {BTC: 'Bitcoin', ETH: 'Ethereum', SOL: 'Solana', XRP: 'XRP', DOGE: 'Dogecoin', LTC: 'Litecoin', LINK: 'Chainlink', AVAX: 'Avalanche', ADA: 'Cardano'};
// Candles only originate in served OHLC, never midpoint samples. Provider timestamps are UTC seconds.
export function marketCandleBars(payload) {
  const rows = (Array.isArray(payload?.bars) ? payload.bars : []).filter(b => b && finite(b.t) && b.t > 0 && Number.isFinite(new Date(b.t * 1000).getTime()) && [b.o, b.h, b.l, b.c].every(x => finite(x) && x > 0)
    && b.l <= Math.min(b.o, b.c) && b.h >= Math.max(b.o, b.c) && b.l <= b.h)
    .slice().sort((a, b) => a.t - b.t);
  return rows.filter((b, i) => !i || b.t !== rows[i - 1].t).map(b => ({time: b.t, open: b.o, high: b.h, low: b.l, close: b.c}));
}
// The bot's Alpaca paper fills on the Markets price panel. Pure selection: which served fills fall inside the chart
// window, which are probe legs (counted, never drawn), and the caption that says so.
// The panel names crypto by its base (BTC), fills and the list filter by the pair (BTC/USD, BTCUSD): all one key.
export const fillSymbolKey = symbol => { const k = String(symbol ?? '').toUpperCase().replace('/', ''); return Object.hasOwn(MARKET_NAMES, k) ? `${k}USD` : k; };
const fillSeconds = at => {
  if (typeof at === 'number') return Number.isFinite(at) ? at : NaN;
  if (typeof at !== 'string') return NaN;
  const iso = at.trim().replace(' ', 'T');
  return Date.parse(/(Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`) / 1000;
};
// Seconds one chart step covers: daily bars a day; crypto 5-minute buckets on 1D, hourly on 7D.
export const marketFillInterval = (symbol, range) => !isCryptoMarket(symbol) ? 86400 : range === '7D' ? 3600 : 300;
export const marketPriceTimes = (bars, points, candles) => [...new Set((candles ? bars.map(b => b.time) : points.map(p => Math.floor(Date.parse(p[0]) / 1000))).filter(Number.isFinite))].sort((a, b) => a - b);
export function marketFillView(items, symbol, times, interval) {
  const key = fillSymbolKey(symbol), out = {fills: [], shown: 0, probes: 0, buys: 0, sells: 0};
  const lo = times?.[0], hi = times?.length ? times[times.length - 1] + interval : NaN;
  for (const f of Array.isArray(items) ? items : []) {
    if (!f || typeof f !== 'object' || fillSymbolKey(f.symbol) !== key || (f.venue && f.venue !== 'alpaca')) continue;
    if (!['buy', 'sell'].includes(f.side)) continue;
    const t = fillSeconds(f.at);
    if (!Number.isFinite(t) || !(t >= lo) || !(t < hi)) continue;
    if (f.tag === 'probe') { out.probes += 1; continue; }
    out.fills.push({t, side: f.side, qty: finite(Number(f.qty)) ? Number(f.qty) : null});
    out.shown += 1; out[f.side === 'buy' ? 'buys' : 'sells'] += 1;
  }
  return out;
}
export function marketFillCaption(state, view, symbol) {
  if (!state || state.loading) return 'Loading the bot\u2019s paper fills\u2026';
  if (state.unavailable) return 'Paper fills are not loaded in saved fixtures.';
  if (state.error) return 'The bot\u2019s paper fills could not be loaded; the chart shows prices only.';
  if (!view.shown) return `No fills for ${symbol} in this window. Alpaca paper fills only.`;
  return `${view.shown} paper fill${view.shown === 1 ? '' : 's'} shown (${view.buys} buy \u00b7 ${view.sells} sell, Alpaca paper). Fills are executions, not evidence of an edge.`;
}
export const marketCandleRequest = (symbol, range) => isCryptoMarket(symbol)
  ? {symbol: symbol.endsWith('/USD') ? symbol : `${symbol}/USD`, tf: range === '7D' ? '1Hour' : '5Min', limit: range === '7D' ? 168 : 288}
  : {symbol, tf: '1Day', limit: range === '7D' ? 252 : 63};

const marketRows = value => Array.isArray(value) ? value.filter(r => r && typeof r === 'object') : [];
const marketAsset = value => typeof value === 'string' && /^[A-Z][A-Z0-9.-]{0,11}$/.test(value) ? value
  : typeof value === 'string' && /^[A-Z]+\/USD$/.test(value) ? value.split('/')[0] : null;
export const marketStopSide = (row, stop) => ['long','short'].includes(stop?.side) ? stop.side
  : ['long','short'].includes(row?.heldSide) ? row.heldSide : null;
export const marketStopBreached = (row, stop) => !stop?.blocked && finite(stop?.level) && stop.level > 0
  && finite(row?.mark) && marketStopSide(row,stop) != null
  && (marketStopSide(row,stop) === 'short' ? row.mark >= stop.level : row.mark <= stop.level);
// The served sleeve universe, including assets without a current holding. Position marks
// are a fallback price source only; they never supply an indicator or imply a target.
// A sleeve's own rule window from the served plan explain (`sma_window` days for an SMA rule, `lookback` days for a
// momentum rule; lab/trading/live_view.py explain): the symbol's own entry first, else any entry of the sleeve, since one sleeve
// uses one window. `window` is null when the plan serves none; callers say "unknown", never a remembered default.
// `kind` is null for a sleeve that is neither a known rule sleeve nor in the plan's explain.
export function sleeveRuleWindow(desk, sleeveId, symbol) {
  const plan = desk?.plan?.value || {};
  const explain = [plan.sleeves?.[sleeveId]?.explain, plan.crypto?.sleeves?.[sleeveId]?.explain].find(x => x && typeof x === 'object') || {};
  const rows = Object.entries(explain).filter(([, x]) => x && typeof x === 'object');
  const own = rows.filter(([key]) => normSym(key) === normSym(symbol)).map(([, x]) => x);
  const pick = field => [...own, ...rows.map(([, x]) => x)].map(x => x[field]).find(v => finite(v) && v > 0) ?? null;
  const sma = pick('sma_window'), lookback = pick('lookback');
  if (['etf-tsmom-ls', 'crypto-trend'].includes(sleeveId) || !sma && lookback) return {kind: 'momentum', window: lookback};
  if (sma || ['etf-sma-trend', 'crypto-trend-basket'].includes(sleeveId)) return {kind: 'sma', window: sma};
  // No served rule window: unassigned holdings, or a sleeve whose rule is not a price window (the credit-spread filter
  // serves closes only), so it has no rule cell rather than "SMA (window unknown)".
  return {kind: null, window: null};
}
// A minute stop's client id names its sleeve (lab/trading/live_stops.py stop_client_id): `lab-stop-{YYYYmmddTHHMMZ}-{sleeve}-{SYM}` with
// the full sleeve id, or the legacy `lab-stop-{YYYYmmddHHMM}-{sleeve[:12]}-{SYM}`. The full form must equal the sleeve id
// exactly; a substring match let crypto-trend-basket's stop mark crypto-trend stopped (#756). A legacy 12-character
// name counts only when no other known sleeve id shares those 12 characters (crypto-trend / crypto-trend-basket and
// etf-sma-trend / its volmanaged variant are ambiguous, so they never match).
export function stopRefOwner(ref, id, knownIds = []) {
  const m = /^lab-stop-(\d{8}T\d{4}Z|\d{12})-(.+)-([A-Za-z0-9.]+)$/.exec(String(ref ?? ''));
  if (!m || typeof id !== 'string' || !id) return false;
  if (m[1].includes('T')) return m[2] === id;
  const prefix = id.slice(0, 12);
  return m[2] === prefix && ![...new Set([id, ...knownIds])].some(other => other !== id && typeof other === 'string' && other.slice(0, 12) === prefix);
}
export function marketInstruments(desk, read, {foldCrypto = true} = {}) {
  const rows = new Map(), references = marketRows(read?.today?.leanings);
  const add = (symbol, crypto = false) => {
    if (!symbol) return null;
    if (!rows.has(symbol)) rows.set(symbol, {symbol, reference: references.find(r => marketAsset(r.asset) === symbol) || null, sleeves: [], mark: null, markAt: null});
    const row = rows.get(symbol);
    row.crypto = row.crypto || crypto || Object.hasOwn(MARKET_NAMES,symbol);
    row.chartSymbol = row.crypto && !Object.hasOwn(MARKET_NAMES,symbol) ? `${symbol}/USD` : symbol;
    return row;
  };
  for (const ref of references) {
    const owners = [...new Set([...(Array.isArray(ref.signals?.traded_by) ? ref.signals.traded_by : []), ...(Array.isArray(ref.plan_sleeves) ? ref.plan_sleeves : [])])];
    if (!owners.length && ref.universe !== 'sleeve') continue;
    const row = add(marketAsset(ref.asset), typeof ref.symbol === 'string' && ref.symbol.endsWith('/USD'));
    if (row) row.sleeves.push(...owners.filter(id => typeof id === 'string').map(id => ({id, source: 'market read', side: null})));
  }
  // Every sleeve id the payload names, so a legacy truncated stop id is used only when it is unambiguous.
  const sleeveIds = [...marketRows(desk?.alphas).map(a => a?.id), ...Object.keys(desk?.plan?.value?.sleeves || {}), ...Object.keys(desk?.plan?.value?.crypto?.sleeves || {})];
  for (const alpha of marketRows(desk?.alphas)) for (const leaning of marketRows(alpha.leanings)) {
    const row = add(marketAsset(leaning.asset), typeof leaning.asset === 'string' && leaning.asset.endsWith('/USD'));
    if (!row) continue;
    row.sleeves = row.sleeves.filter(s => s.id !== alpha.id);
    row.sleeves.push({id: alpha.id, name: alpha.name, source: 'strategy plan', side: leaning.side,
      inTarget: typeof leaning.in === 'boolean' ? leaning.in : null, distance: leaning.distance_pct,
      momentum: leaning.momentum, nextAt: alpha.next?.at || null,
      signal: leaning.signal, heldCurrent: has(leaning,'held_basis') || has(leaning,'planned_qty'), heldBasis: leaning.held_basis,
      heldSide: has(leaning,'held_basis') || has(leaning,'planned_qty') ? leaning.held_side : null,
      heldQty: has(leaning,'held_basis') || has(leaning,'planned_qty') ? leaning.held_qty : null, heldUnit: leaning.held_unit,
      plannedSide: has(leaning,'planned_side') ? leaning.planned_side : leaning.held_side,
      plannedQty: has(leaning,'planned_qty') ? leaning.planned_qty : leaning.held_qty,
      pendingAt: leaning.pending_at, pending: leaning.pending, stopped: leaning.stopped, stopStatus: leaning.stop_status, stopFill: leaning.stop_fill,
      // Legacy stopped+flat state and a matching broker stop fill establish execution, not a sleeve fill price.
      // A legacy client id truncates sleeve names, so never use it to assign the fill's quantity/price to this sleeve.
      legacyStopExecuted: !has(leaning,'stop_status') && leaning.stopped === true && leaning.held_qty === 0 && (desk?.accounts?.alpaca_orders || []).some(o=>executionOrderKind(o) === 'stop' && o.status === 'filled' && Number(o.filled_qty)>0 && normSym(o.symbol) === normSym(leaning.asset) && stopRefOwner(orderClientId(o),alpha.id,sleeveIds)),
      rebalance: leaning.rebalance, band: leaning.band,
      rebalanceServed: has(leaning,'next_rebalance'), nextRebalance: leaning.next_rebalance, rebalanceNote: leaning.next_rebalance_note});
  }
  for (const p of marketRows(desk?.accounts?.positions_index)) {
    const crypto = p.asset_class === 'crypto';
    const symbol = marketAsset(crypto ? coinOf({cls:'crypto',symbol:p.symbol}) : p.symbol), owners = Array.isArray(p.owners) ? p.owners : [];
    if (!rows.has(symbol) && !owners.length) continue;
    const row = add(symbol,crypto);
    if (!row) continue;
    row.mark = finite(p.current_price) ? p.current_price : null;
    row.markAt = p.at || desk?.accounts?.alpaca_strategy?.asOf || desk?.at || null;
    row.markStatus = desk?.accounts?.alpaca_strategy?.status || 'status unavailable';
    row.markStale = !!p.stale_quote || ['stale','failed'].includes(row.markStatus);
    row.markWarning = p.stale_quote && typeof p.stale_quote === 'object' ? {reason:p.stale_quote.reason,lastTradeAt:p.stale_quote.last_trade_at} : null;
    row.exposure = finite(p.market_value) ? Math.abs(p.market_value) : null;
    row.stopState = p.stop_state;
    row.heldSide = p.side || (finite(p.qty) && p.qty !== 0 ? p.qty < 0 ? 'short' : 'long' : null);
    const idea = positionIdea(desk,p.symbol,owners,row.heldSide,p.asset_class);
    row.idea = idea ? {...idea, ...(idea.status === 'open' ? ideaLevels(idea) : {stop:null,target:null}), exitAt:idea.status === 'open' ? ideaExitAt(idea) : null} : null;
    // [] is an authoritative stop read. Legacy sl can include a retired sleeve.
    const stops = Array.isArray(p.stops) ? p.stops : finite(p.sl) ? [{level:p.sl}] : [];
    row.stops = stops;
    row.throughStop = stops.some(s => marketStopBreached(row,s));
    for (const id of owners) if (!row.sleeves.some(s => s.id === id)) row.sleeves.push({id, source: 'position ownership', side: null});
  }
  // Each owner is ranked by its own rule; a generic 150d reference must not rank momentum-only ETFs.
  const proximity = row => {
    const q = row.reference?.signals || {};
    const distances = row.sleeves.map(s => {
      if (s.id === 'etf-tsmom-ls') return finite(s.momentum) ? Math.abs(s.momentum) : finite(q.momentum_pct) ? Math.abs(q.momentum_pct)/100 : Infinity;
      if (s.id === 'crypto-trend') return finite(s.momentum) ? Math.abs(Math.abs(s.momentum)-(finite(s.band) ? s.band : 0)) : Infinity;
      const distance = s.id === 'etf-sma-trend' && finite(q.sma_distance_pct) ? q.sma_distance_pct/100 : s.distance;
      if (!finite(distance)) return Infinity;
      return finite(s.band) ? Math.abs(Math.abs(distance)-s.band) : Math.abs(distance);
    });
    return Math.min(...distances,Infinity);
  };
  const urgency = row => row.sleeves.some(s=>s.pending === 'flip') ? 0 : row.throughStop || row.sleeves.some(s=>s.stopped || s.pending === 'exit') ? 1 : 2;
  const sorted = [...rows.values()].sort((a,b) => urgency(a)-urgency(b) || proximity(a)-proximity(b)
    || (b.exposure || 0)-(a.exposure || 0) || a.symbol.localeCompare(b.symbol));
  if (!foldCrypto) return sorted;
  // Coins also followed by a separate sleeve (BTC/ETH trend, for example) keep
  // their own row. Only the basket-only membership folds; no signal is averaged.
  const basketOnly = r => r.crypto && r.sleeves.length && r.sleeves.every(s => s.id === 'crypto-trend-basket');
  const crypto = sorted.filter(basketOnly);
  return [...sorted.filter(r => !basketOnly(r)), ...(crypto.length ? [{symbol:'crypto-basket', name:'Crypto basket', members:crypto, sleeves:[], reference:null}] : [])];
}
export const marketChartSymbols = (desk, read) => [...new Set([
  ...marketInstruments(desk,read,{foldCrypto:false}).map(r => r.chartSymbol),
  ...marketRows(read?.today?.leanings).map(r => marketAsset(r.asset)),
  ...marketRows(read?.sectors).map(r => marketAsset(r.symbol)), ...marketSymbols(desk).filter(isCryptoMarket),
].filter(Boolean))];
export const isCryptoMarket = symbol => Object.hasOwn(MARKET_NAMES, symbol) || /^[A-Z0-9]+\/USD$/.test(symbol);
