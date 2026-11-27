// Settings (audit improvement 4, concentrated by #538 S2): every switch and limit the jobs obey, read-only. A row is
// one line, setting and value in force; its default, where it is changed (a service variable, a code constant, an
// experiment toml, or a user decision with its date) and the doc that explains it open one step away in the row. The
// code-constant groups (Kalshi demo sizing, Perps hedge) and any setting that cannot take effect now (a Bybit switch
// while another venue is in use) sit behind one row that opens like
// every other row (`aria-expanded`, the `#settings/code-constants` route). Trading switches, the scanners that may not
// trade, every kill and cap, and every failed, unserved or unknown state stay on the page. There are no inputs: a
// service variable change restarts the bot, and a code or toml
// change goes through a PR. No secret is ever shown.
// Values come from the payload (`settings.env` for the service switches, else the fields the jobs already serve); the
// catalogue below only names, explains and locates them.
import * as M from './v2-model.js';
import {answer, panel, table, muted} from './v2-views.js';
import {REPO, requestLink} from './request.js';

const {esc, finite} = M;
const onOff = v => v === true ? 'on' : v === false ? 'off' : null;
const docUrl = path => `${REPO}/blob/main/${path}`;
const DOCS = {
  safety: ['AGENTS.md · safety', 'AGENTS.md#execution-safety'], research: ['AGENTS.md · research', 'AGENTS.md#research-rules'],
  ledger: ['owner decisions ledger', 'docs/decisions/LEDGER.md'],
  venues: ['venues.md', 'docs/architecture/venues.md'], ops: ['ops.md · daily-loss breaker', 'docs/operations/ops.md#daily-loss-circuit-breaker'], readme: ['README.md', 'README.md'],
};
const GROUPS = [['switch', 'Trading switches'], ['perps', 'Perps sizing (demo)'], ['money', 'Strategy money'], ['ai', 'AI ideas strategy'], ['llm', 'AI spend'], ['kalshi', 'Kalshi demo sizing'], ['hedge', 'Perps hedge']];
// The row that opens the folded settings: code constants (`fold: 'constants'`) and settings that cannot take effect now
// (`fold: 'inactive'`, with `inactiveWhy`). Every other row has `fold: null` and stays on the page.
export const FOLD_ID = 'code-constants';
// The perps venues the backend runs (lab/trading/perps.py VENUES) and each one's order switch; the job refuses any other PERPS_VENUE.
const PERPS_SWITCH = {okx: 'OKX_PERPS_TRADE', bybit: 'BYBIT_PERPS_TRADE'};
// A served PERPS_VENUE as a supported id, else null. Exact: 'okx' or 'bybit' as `perps.venue_id()` serves it (stripped and
// lower-cased); nothing is stripped here, so 'okx_demo', an unknown, malformed or non-string value is unknown (#563 QA).
const perpsVenueId = v => typeof v === 'string' && Object.hasOwn(PERPS_SWITCH, v) ? v : null;
// The hedge job and account venue labels: exactly 'okx_demo' or 'bybit_demo' (lab/trading/perps.py), mapped to their id.
// Any other label (e.g. a doubled 'okx_demo_demo') stays unknown, never stripped into a name.
const DEMO_VENUE = {okx_demo: 'okx', bybit_demo: 'bybit'};
const demoVenueId = v => typeof v === 'string' && Object.hasOwn(DEMO_VENUE, v) ? DEMO_VENUE[v] : null;

// The service switch `name`: its served {value, default}, else a fallback from a field the jobs serve.
function envOf(desk, name, fallback = null) {
  const e = desk?.settings?.env?.[name];
  if (e && M.has(e, 'value')) return {value: e.value, def: e.default, served: true};
  return fallback ? {...fallback, served: fallback.value != null} : {value: null, def: null, served: false};
}

// Every row: {id, group, label, value (text), def (text), kind: env|code|toml|decision, where, path, decided, doc, note,
// fold: null|'constants'|'inactive', inactiveWhy}.
// The crypto sleeves' venue spot switch (lab/venues/broker_shape.py TRADE_SWITCH).
const SPOT_SWITCH = {bybit: 'BYBIT_SPOT_TRADE', okx: 'OKX_SPOT_TRADE'};
// A crypto pause is on Alpaca only: with CRYPTO_VENUE elsewhere the sleeve still trades there (#3063).
const cryptoPause = desk => {
  const v = String(desk?.settings?.env?.CRYPTO_VENUE?.value || '').toLowerCase();
  return SPOT_SWITCH[v] ? `paused on Alpaca; trades on ${M.venueName(v)} demo` : 'paused on Alpaca';
};
export function settingsRows(desk) {
  const out = [], a = desk?.accounts || {}, perps = a.perps || {}, lim = desk?.plan?.value?.limits || {};
  const ai = a.ai_ideas?.limits || desk?.ai_ideas?.limits || {}, kl = desk?.kalshi_trading?.limits || {}, hl = desk?.hedge?.limits || {};
  const add = r => out.push({def: 'set in code', note: '', decided: null, fold: null, ...r});
  const sw = (id, label, env, doc, note, extra = {}) => add({id, group: 'switch', label, value: onOff(env.value), def: onOff(env.def), kind: 'env', where: id, doc, note,
    missing: env.served ? null : `settings.env.${id}`, ...extra});
  const okxMode = perps.venue === 'okx_demo' && perps.mode ? {value: perps.mode === 'trading', def: null} : null;
  sw('LAB_LIVE_EXECUTE', 'Send paper orders', envOf(desk, 'LAB_LIVE_EXECUTE', typeof desk?.bot?.execute === 'boolean' ? {value: desk.bot.execute, def: null} : null), DOCS.safety,
    'The strategy trader (Alpaca paper) and the perps job send orders only when it is 1; otherwise they plan only.');
  sw('KALSHI_DEMO_TRADING', 'Kalshi demo orders', envOf(desk, 'KALSHI_DEMO_TRADING'), DOCS.safety,
    'Tradeable scanner signals go to the Kalshi demo account. The user gave the go-ahead on 2026-09-25.', {decided: '2026-09-25'});
  sw('OKX_PERPS_TRADE', 'OKX demo perps orders', envOf(desk, 'OKX_PERPS_TRADE', okxMode), DOCS.safety,
    'The perps job sends OKX demo orders only with this and LAB_LIVE_EXECUTE on and PERPS_VENUE=okx; off, it plans (dry-run).');
  sw('BYBIT_PERPS_TRADE', 'Bybit demo perps orders', envOf(desk, 'BYBIT_PERPS_TRADE'), DOCS.venues, 'Only read when PERPS_VENUE=bybit.');
  sw('KALSHI_PERPS_TRADE', 'Kalshi demo perps hedge', envOf(desk, 'KALSHI_PERPS_TRADE'), DOCS.safety,
    'The rollback switch. User decision 2026-09-25: Kalshi demo perps are synthetic microstructure, so they are only flattened, not traded.', {decided: '2026-09-25'});
  const venue = envOf(desk, 'PERPS_VENUE', typeof desk?.hedge?.venue === 'string' && desk.hedge.venue ? {value: desk.hedge.venue, def: null, hedge: true} : null);
  // Each source validated exactly on its own: a PERPS_VENUE id ('okx' | 'bybit'), or the hedge label ('okx_demo' | 'bybit_demo').
  const venueId = venue.hedge ? demoVenueId(venue.value)
    : perpsVenueId(venue.value);  // null for an unknown or malformed venue: shown as served (a string) or "—", never as a looked-up name
  add({id: 'PERPS_VENUE', group: 'switch', label: 'Perps venue', value: venueId ? M.venueName(venueId) : typeof venue.value === 'string' && venue.value ? venue.value : null, def: venue.def ? M.venueName(venue.def) : '—',
    kind: 'env', where: 'PERPS_VENUE', doc: DOCS.venues, note: 'The demo venue the perps job hedges and mirrors on. The selected venue and its matching order switch apply.', missing: venue.served ? null : 'settings.env.PERPS_VENUE'});
  sw('PERPS_MIRROR', 'Mirror crypto strategies on perps', envOf(desk, 'PERPS_MIRROR'), DOCS.safety,
    'Mirrors the live Alpaca crypto strategies\' coin weights on the perps venue as a labelled second venue (demo, not evidence).');
  const budget = envOf(desk, 'PERPS_BUDGET_USD', finite(perps.budget_setting) ? {value: perps.budget_setting, def: null} : null);
  add({id: 'PERPS_BUDGET_USD', group: 'perps', label: 'Perps equity budget', value: finite(budget.value) ? M.usd(budget.value) : null, def: finite(budget.def) ? M.usd(budget.def) : '—',
    kind: 'env', where: 'PERPS_BUDGET_USD', decided: '2026-09-25', doc: DOCS.ledger, missing: budget.served ? null : 'settings.env.PERPS_BUDGET_USD',
    note: `Sizes use min(OKX demo USDT equity, this budget), never the demo's play-money total${finite(perps.equity_budget) ? `; in use now ${M.usd(perps.equity_budget)}` : ''}. Production runs $5,000 by the user's 2026-09-25 decision.`});
  const lev = envOf(desk, 'PERPS_LEVERAGE', finite(perps.leverage) ? {value: perps.leverage, def: null} : null);
  add({id: 'PERPS_LEVERAGE', group: 'perps', label: 'Perps leverage', value: finite(lev.value) ? `${lev.value}×` : null, def: finite(lev.def) ? `${lev.def}×` : '—', kind: 'env', where: 'PERPS_LEVERAGE',
    doc: DOCS.venues, note: 'Margin leverage on the demo perps account.', missing: lev.served ? null : 'settings.env.PERPS_LEVERAGE'});
  const ceiling = envOf(desk, 'MAX_ORDER_NOTIONAL_USD');
  add({id: 'MAX_ORDER_NOTIONAL_USD', group: 'switch', label: 'Per-order ceiling', value: ceiling.served ? (finite(ceiling.value) ? M.usd(ceiling.value) : 'off') : null,
    def: finite(ceiling.def) ? M.usd(ceiling.def) : '—', kind: 'env', where: 'MAX_ORDER_NOTIONAL_USD', doc: DOCS.safety, decided: '2026-10-23',
    note: 'The last check before any Alpaca order leaves the trader: an order whose estimated notional is over it is withheld, never trimmed, and the error row names it. Product review 2026-10-23, rank 1.',
    missing: ceiling.served ? null : 'settings.env.MAX_ORDER_NOTIONAL_USD'});

  // Strategy money: the plan's limits (code constants in lab/trading/live.py) and each live sleeve's allocation.
  const inc = lim.incubation || {};
  add({id: 'incubation.allocation', group: 'money', label: 'Trial share', value: finite(inc.allocation) ? M.pct(inc.allocation, 0) : null, kind: 'code', where: 'lab/trading/live.py', path: 'lab/trading/live.py',
    doc: DOCS.research, note: 'Each on-trial strategy trades this labelled share of the paper account. AGENTS.md: never widen the trial bar to admit a strategy.', missing: 'plan.value.limits.incubation'});
  add({id: 'incubation.kill', group: 'money', label: 'Trial loss limit', value: finite(inc.kill_drawdown) ? `${M.pct(inc.kill_drawdown, 0)} drawdown` : null, kind: 'code', where: 'lab/trading/live.py', path: 'lab/trading/live.py',
    doc: DOCS.readme, note: 'An on-trial strategy that falls this far is stopped: locked and closed.', missing: 'plan.value.limits.incubation'});
  const dl = envOf(desk, 'DAILY_LOSS_LIMIT_PCT'), pctText = v => finite(v) ? `${v}%` : null;
  add({id: 'DAILY_LOSS_LIMIT_PCT', group: 'money', label: 'Daily loss limit', value: pctText(dl.value) && `${pctText(dl.value)} from prior close`, def: pctText(dl.def) || '—', kind: 'env', where: 'DAILY_LOSS_LIMIT_PCT',
    doc: DOCS.ops, note: 'A session that starts with the strategy account down more than this since the prior close sends reductions only: no order opens or adds to a position. Nothing is locked.', missing: dl.served ? null : 'settings.env.DAILY_LOSS_LIMIT_PCT'});
  add({id: 'max_sleeve_share', group: 'money', label: 'Max strategy share', value: finite(lim.max_sleeve_share) ? M.pct(lim.max_sleeve_share, 0) : null, kind: 'code', where: 'lab/trading/live.py MAX_SLEEVE_SHARE', path: 'lab/trading/live.py',
    doc: DOCS.readme, note: 'No promoted strategy takes more than this share of the promoted budget.', missing: 'plan.value.limits.max_sleeve_share'});
  for (const [name, c] of Object.entries(lim.allocation_caps || {})) {
    if (!c || typeof c !== 'object') continue;
    add({id: `cap.${name}`, group: 'money', label: `${M.shortName(name)} cap`, value: finite(c.max) ? `${M.pct(c.max, 0)} of equity` : null, kind: 'decision', where: 'lab/trading/live.py ALLOCATION_CAPS', path: 'lab/trading/live.py',
      decided: c.decided || null, doc: DOCS.ledger, note: [c.reason, finite(c.kill) ? `held to a ${M.pct(c.kill, 0)} loss limit while capped` : '', c.by ? `by ${c.by}` : ''].filter(Boolean).join('; '), missing: null});
  }
  for (const [name, p] of Object.entries(lim.sleeve_pauses || {})) {
    if (!p || typeof p !== 'object') continue;
    const isCrypto = name.startsWith('crypto-') || ['crypto-trend', 'crypto-trend-basket'].includes(name);
    add({id: `pause.${name}`, group: 'money', label: `${M.shortName(name)} pause`, value: isCrypto ? cryptoPause(desk) : 'paused', kind: 'decision', where: 'lab/trading/live.py SLEEVE_PAUSES', path: 'lab/trading/live.py',
      decided: p.decided || null, doc: DOCS.ledger, note: [p.reason, p.by ? `by ${p.by}` : ''].filter(Boolean).join('; '), missing: null});
  }
  if (lim.cash_share && typeof lim.cash_share === 'object') add({id: 'cash_share', group: 'money', label: 'Held as cash by caps', value: finite(lim.cash_share.share) ? M.pct(lim.cash_share.share, 0) : null,
    kind: 'code', where: 'lab/trading/live.py (allocation caps)', path: 'lab/trading/live.py', doc: DOCS.ledger, note: lim.cash_share.reason || '', missing: null});
  for (const al of (desk?.alphas || []).filter(x => ['PASS', 'INCUBATE'].includes(x.state) && finite(x.allocation))) {
    const kill = finite(al.risk?.kill) ? `loss limit ${M.pct(al.risk.kill, 0)}`
      : al.risk?.kill == null && al.risk?.kill_basis === 'none' ? 'no loss limit' : 'loss limit unavailable';
    add({id: `alloc.${al.id}`, group: 'money', label: `${M.shortName(al.id)} allocation`, value: `${M.pct(al.allocation, al.allocation < 0.1 ? 1 : 0)} · ${kill}`, kind: 'toml',
      where: `lab/experiments/${al.experiment || al.id}.toml`, path: `lab/experiments/${al.experiment || al.id}.toml`, doc: DOCS.readme,
      note: al.state === 'INCUBATE' ? 'On trial: the trial share and loss limit.' : 'PASS: a share of the promoted budget in proportion to its stressed unseen-data Sharpe, capped by the max strategy share.', missing: null});
  }
  // AI ideas sleeve: a user decision of 2026-09-25 (AGENTS.md), enforced in lab/trading/live.py.
  const aiRow = (id, label, v, note) => add({id: `ai.${id}`, group: 'ai', label, value: v, kind: 'decision', where: 'lab/trading/live_ai.py ai_limits()', path: 'lab/trading/live_ai.py', decided: '2026-09-25', doc: DOCS.research, note, missing: 'accounts.ai_ideas.limits'});
  aiRow('allocation', 'AI strategy share', finite(ai.allocation) ? M.pct(ai.allocation, 0) : null, 'The labelled ai-ideas paper sleeve: mandatory stops, liquid names only, judged by its own forward record.');
  aiRow('max_idea_share', 'Max per idea', finite(ai.max_idea_share) ? `${M.pct(ai.max_idea_share, 0)} of the strategy` : null, 'No single idea takes more than this share of the AI strategy.');
  aiRow('kill', 'AI strategy loss limit', finite(ai.kill_drawdown) ? `${M.pct(ai.kill_drawdown, 0)} drawdown` : null, 'The strategy stops trading at this drawdown.');
  // The month's Claude API spend against the owner's monthly credit (2026-11-21), from `settings.llm_spend`
  // (ops/jobs/common.py month_spend: {month, usd, credit_usd, jobs}); the daily breaker is what caps it.
  const ls = desk?.settings?.llm_spend;
  const lsOk = ls && finite(ls.usd) && finite(ls.credit_usd);
  const lsJobs = lsOk && Array.isArray(ls.jobs) ? ls.jobs.filter(j => finite(j?.usd) && j.usd > 0).map(j => `${j.job} ${M.usd(j.usd)}`).join(', ') : '';
  add({id: 'llm_spend', group: 'llm', label: 'Claude spend this month', value: lsOk ? `${M.usd(ls.usd)} of ${M.usd(ls.credit_usd)}` : null, def: '—', kind: 'decision',
    where: 'LAB_DAILY_LLM_BUDGET_USD', path: 'ops/jobs/common.py', decided: '2026-11-21', doc: DOCS.ledger, missing: 'settings.llm_spend',
    note: `The routine AI jobs' metered calls this UTC month${lsOk && typeof ls.month === 'string' ? ` (${ls.month})` : ''}, against the owner's monthly credit. The daily ceiling LAB_DAILY_LLM_BUDGET_USD stops a call before it is spent.${lsJobs ? ` By job: ${lsJobs}.` : ''}`});
  // Kalshi demo: the order limits (lab/predmarkets/kalshi_trader.py) and the scanners that may not trade (lab/predmarkets/paper_book.py).
  const kRow = (id, label, v) => add({id: `kalshi.${id}`, group: 'kalshi', fold: 'constants', label, value: v, kind: 'code', where: 'lab/predmarkets/kalshi_trader.py', path: 'lab/predmarkets/kalshi_trader.py', doc: DOCS.safety,
    note: desk?.kalshi_trading?.rules || '', missing: 'kalshi_trading.limits'});
  kRow('per_order', 'Max per order', finite(kl.per_order) ? `${M.pct(kl.per_order, 0)} of the account` : null);
  kRow('per_event', 'Max per event', finite(kl.per_event) ? `${M.pct(kl.per_event, 0)} of the account` : null);
  kRow('open', 'Max open', finite(kl.open) ? `${M.pct(kl.open, 0)} of the account` : null);
  kRow('kelly', 'Kelly fraction', finite(kl.kelly) ? `${kl.kelly}` : null);
  const s = desk?.settings || {};
  add({id: 'EARN_FIRST', group: 'switch', label: 'Tracked-only scanners', value: Array.isArray(s.earn_first) ? s.earn_first.map(M.shortName).join(', ') || 'none' : null, kind: 'decision',
    where: 'lab/predmarkets/paper_book.py EARN_FIRST', path: 'lab/predmarkets/paper_book.py', decided: '2026-09-26', doc: DOCS.safety, missing: 'settings.earn_first',
    note: 'These scanners score signals but send no demo or simulated orders until their own forward scorecard is promising (≥50 settled, net > 0, t ≥ 2). crypto_fair, asset_fair and weather_fair stopped scanning on 2026-11-22 by the owner\'s decision and may not trade at all.'});
  // The perps hedge of the Kalshi demo bets (lab/trading/perps.py).
  const hRow = (id, label, v, note) => add({id: `hedge.${id}`, group: 'hedge', fold: 'constants', label, value: v, kind: 'code', where: 'lab/trading/perps.py', path: 'lab/trading/perps.py', doc: DOCS.safety, note, missing: 'hedge.limits'});
  hRow('band', 'Rebalance band', finite(hl.band) ? M.pct(hl.band, 0) : null, 'The hedge trades only when the coin exposure drifts more than this from its target.');
  hRow('min_notional', 'Min order', finite(hl.min_notional) ? M.usd(hl.min_notional) : null, 'Smaller hedge orders are skipped.');
  hRow('stop_before_settle_min', 'Stop before settle', finite(hl.stop_before_settle_min) ? `${hl.stop_before_settle_min} min` : null, 'The hedge of a bet is closed this long before the bet settles.');
  hRow('equity_cap', 'Gross notional cap', finite(hl.equity_cap) ? `${hl.equity_cap}× the budget` : null, 'Gross perps notional is capped at this multiple of the equity budget.');
  // A setting that cannot take effect now leaves the page for the fold, never the payload: the Bybit switch only while the
  // venue in use is a supported one other than Bybit (OKX today) and the switch is off (an armed switch, an unknown, malformed
  // or unsupported venue and an unserved switch all stay on the page).
  const idle = {};
  if (venueId && venueId !== 'bybit' && out.find(r => r.id === 'BYBIT_PERPS_TRADE')?.value === 'off') idle.BYBIT_PERPS_TRADE = `the perps venue is ${M.venueName(venueId)}, so this switch is not read`;
  return out.map(r => ({...r, fold: idle[r.id] ? 'inactive' : r.fold, inactiveWhy: idle[r.id] || null, missing: r.value == null ? r.missing || 'not served' : null}));
}

// The hedge's state line: unknown after a failed hedge run or Kalshi read (UI_SPEC "Failed hedge run"), never figures.
export function hedgeState(desk) {
  const h = desk?.hedge;
  if (h?.state !== 'unknown') return null;
  return `Hedge unknown: ${h.failed_source === 'kalshi' ? 'the Kalshi read' : 'the hedge job'} failed at ${M.hmIL(h.failed_at)} IL (${M.hmET(h.failed_at)}); nothing from the last good run is shown.`;
}

export function settingsAnswer(desk, rows = settingsRows(desk)) {
  const servedEnv = desk?.settings?.env;
  // Only an absent row permits fallback. A served unknown/null value never revives an older job/account state.
  const env = (n, fallback) => M.has(servedEnv, n) ? servedEnv[n]?.value : fallback;
  const boolean = v => typeof v === 'boolean' ? v : null;
  const execute = boolean(env('LAB_LIVE_EXECUTE', desk?.bot?.execute));
  const perps = desk?.accounts?.perps;
  const venue = M.has(servedEnv, 'PERPS_VENUE') ? perpsVenueId(env('PERPS_VENUE'))
    : M.has(desk?.hedge, 'venue') ? demoVenueId(desk.hedge.venue) : demoVenueId(perps?.venue);
  const tradeSwitch = PERPS_SWITCH[venue];
  const accountVenue = demoVenueId(perps?.venue);
  const accountMode = accountVenue === venue && venue ? perps?.mode === 'trading' ? true : perps?.mode === 'dry-run' ? false : null : null;
  // Unknown is not off. With no known selection, only both switches explicitly off can prove perps disabled.
  const perpsSwitch = tradeSwitch ? boolean(env(tradeSwitch, accountMode))
    : Object.values(PERPS_SWITCH).every(n => env(n) === false) ? false : null;
  const perpsState = execute === false || perpsSwitch === false ? false : execute === true && perpsSwitch === true ? true : null;
  const states = [['Alpaca paper', execute], ['Kalshi demo', boolean(env('KALSHI_DEMO_TRADING'))],
    [venue ? `${M.venueName(venue)} demo perps` : 'Perps routing', perpsState]];
  // The crypto sleeves trade on CRYPTO_VENUE's demo spot (ADR 0010, 0025) and the AI sleeves on Alpaca paper; each also needs
  // LAB_LIVE_EXECUTE. Named only when served, so an older payload keeps the three-venue line.
  const both = s => execute === false || s === false ? false : execute === true && s === true ? true : null;
  const cryptoVenue = String(env('CRYPTO_VENUE') || '').toLowerCase();
  if (SPOT_SWITCH[cryptoVenue]) states.push([`${M.venueName(cryptoVenue)} demo spot`, both(boolean(env(SPOT_SWITCH[cryptoVenue])))]);
  for (const [name, label] of [['AI_IDEAS_TRADE', 'AI ideas sleeve'], ['AI_RATINGS_TRADE', 'AI ratings sleeve']])
    if (M.has(servedEnv, name)) states.push([label, both(boolean(env(name)))]);
  const on = states.filter(([, state]) => state === true).map(([label]) => label);
  const unknown = states.filter(([, state]) => state === null).map(([label]) => label);
  // A partly-off desk names what is off (a kill-switch drill turns Alpaca paper off while the demo venues keep going).
  const off = states.filter(([, state]) => state === false).map(([label]) => label);
  const orders = {text: on.length ? `orders on: ${on.join(', ')}${off.length ? `; off: ${off.join(', ')}` : ''}${unknown.length ? ' · other status unavailable' : ''}`
    : unknown.length ? 'order status unavailable' : 'no orders are sent', href: '#settings/LAB_LIVE_EXECUTE',
    title: unknown.length ? `Unavailable order status: ${unknown.join(', ')}. Paper and demo accounts only.` : 'Paper and demo accounts only',
    ...(!on.length || unknown.length ? {tone: 'warn'} : {})};
  const earn = desk?.settings?.earn_first;
  return [
    {text: `${rows.length} settings`, href: '#settings'},
    orders,
    Array.isArray(earn) && {text: `${earn.length} scanner${earn.length === 1 ? '' : 's'} tracked-only`, href: '#settings/EARN_FIRST'},
  ].filter(Boolean);
}

const KIND = {env: ['ENV', 'A service variable (Secret Manager or desk-env): changing it restarts the bot'], code: ['CODE', 'A code constant: changed through a PR'],
  toml: ['TOML', 'An experiment file: changed through a PR and the research gate'], decision: ['DECISION', 'A user decision, recorded in AGENTS.md or docs/decisions/LEDGER.md; enforced in code']};
const kindBadge = k => `<b class="st st-k-${esc(k)}" title="${esc(KIND[k]?.[1] || '')}">${esc(KIND[k]?.[0] || k)}</b>`;
const docLink = r => r.doc ? `<a href="${esc(docUrl(r.doc[1]))}" target="_blank" rel="noopener noreferrer" title="${esc(r.doc[0])}">${esc(r.doc[0])}</a>` : '—';
const valueCell = r => r.value == null ? `<span class="muted" title="not served yet: ${esc(r.missing)}">—</span>` : `<span class="sv${r.value === 'on' ? ' on' : ''}" title="${esc(r.value)}">${esc(r.value)}</span>`;

// The kill-switch drill (docs/operations/kill-switches.md "Kill switch drill", LIVE_ROADMAP precondition 4), from `settings.switches`
// (`{switches: {NAME: record}, window_days, drill}`): the newest `exercised.at` across the kill switches, and how many
// were exercised inside the window. '' until served.
// The order switches by the words the table above uses; the env name stays in the hover.
const SWITCH_WORDS = {LAB_LIVE_EXECUTE: 'send paper orders', KALSHI_DEMO_TRADING: 'Kalshi demo orders', OKX_PERPS_TRADE: 'OKX demo perps orders', BYBIT_PERPS_TRADE: 'Bybit demo perps orders', KALSHI_PERPS_TRADE: 'Kalshi demo perps hedge'};
export function drillLine(served) {
  const records = served?.switches && typeof served.switches === 'object' ? served.switches : {};
  const kills = Object.entries(records).filter(([, r]) => r?.kill);
  if (!kills.length) return '';
  const days = finite(served.window_days) ? served.window_days : 30;
  const how = `<a href="${esc(docUrl(typeof served.drill === 'string' && served.drill ? served.drill : 'docs/operations/ops.md#kill-switch-drill'))}" target="_blank" rel="noopener noreferrer">How to drill</a>`;
  const done = kills.filter(([, r]) => Number.isFinite(Date.parse(r.exercised?.at))).sort((a, b) => Date.parse(b[1].exercised.at) - Date.parse(a[1].exercised.at));
  const fresh = kills.filter(([, r]) => r.exercised?.within_days === true).length;
  if (!done.length) return `<p class="v-empty warn-line set-drill" id="drill">Emergency-stop drill: never run on paper. It is due before real money. ${how}</p>`;
  const [name, rec] = done[0];
  return `<p class="${fresh ? 'v-empty' : 'v-empty warn-line'} set-drill" id="drill">Last emergency stop drill: ${esc(M.dayIL(rec.exercised.at))} (<span title="${esc(name)}">${esc(SWITCH_WORDS[name] || name)}</span>), ${fresh} of ${kills.length} switches drilled in the last ${days} days. ${how}</p>`;
}

export function settingsPage(desk, ui = {}) {
  const rows = settingsRows(desk), ctx = r => ({page: 'Settings', row: `${r.label} (${r.id})`, kind: 'change',
    values: [['value', r.value], ['default', r.def], ['where', `${r.kind}: ${r.where}${r.decided ? `, decided ${r.decided}` : ''}`]], at: desk?.at, release: desk?.source});
  // The page shows setting and value; the default, where it changes and the doc open in the row.
  const detail = r => `<div class="vfacts set-d"><p class="hyp">${esc(r.note || '')}</p><dl class="kv"><dt>Value</dt><dd>${esc(r.value ?? '—')}${r.value == null ? ` <small>not served yet: ${esc(r.missing)}</small>` : ''}</dd>
    ${r.inactiveWhy ? `<dt>In effect</dt><dd>no: ${esc(r.inactiveWhy)}</dd>` : ''}<dt>Default</dt><dd>${esc(r.def ?? '—')}</dd>
    <dt>Changed in</dt><dd>${kindBadge(r.kind)} <code>${esc(r.where)}</code>${r.path ? ` · <a href="${esc(docUrl(r.path))}" target="_blank" rel="noopener noreferrer">source</a>` : ''}<br><small>${esc(KIND[r.kind]?.[1] || '')}</small></dd>
    ${r.decided ? `<dt>Decided</dt><dd>${esc(r.decided)} (user)</dd>` : ''}<dt>Doc</dt><dd>${docLink(r)}</dd></dl>
    <p class="links">${requestLink(ctx(r), 'Request a change →')}</p></div>`;
  const folded = rows.filter(r => r.fold), hedge = hedgeState(desk);
  // One row stands for the folded settings. It opens by its own id or by the id of any setting inside it, so a link to
  // a folded setting (`#settings/hedge.band`) shows that setting open. Unserved values are counted on the closed row.
  const unserved = folded.filter(r => r.value == null).length;
  const fold = {id: FOLD_ID, isFold: true, label: folded.some(r => r.fold === 'inactive') ? 'Constants & inactive' : 'Code constants'};
  const foldOpen = ui.open === FOLD_ID || folded.some(r => r.id === ui.open);
  const foldValue = `<span class="muted-2">${folded.length} more</span>${unserved ? ` <b class="st st-warn" title="${esc(`${unserved} of the folded settings are not served yet`)}">${unserved} not served</b>` : ''}`;
  const cols = [
    {h: 'Setting', p: 1, cell: r => r.isFold ? `<span class="nm" title="Code constants (changed through a PR) and settings that cannot take effect now">${esc(r.label)}</span>` : `<span class="nm" title="${esc(r.id)}">${esc(r.label)}</span>`},
    {h: 'Value', p: 1, cell: r => r.isFold ? foldValue : valueCell(r)},
  ];
  const rowAttrs = r => `data-id="${esc(r.id)}"`;
  const foldGroups = [...GROUPS.map(([id, title]) => ({id, title, rows: folded.filter(r => r.fold === 'constants' && r.group === id)})),
    {id: 'inactive', title: 'Not in effect now', rows: folded.filter(r => r.fold === 'inactive')}].filter(g => g.rows.length);
  if (hedge) { const g = foldGroups.find(x => x.id === 'hedge'); if (g) g.html = `${esc(g.title)} <b class="st st-warn" title="${esc(hedge)}">UNKNOWN</b>`; }
  const foldTable = () => table(cols, folded, {id: 'settings-folded', groups: foldGroups, rowAttrs, expand: {isOpen: r => ui.open === r.id, body: detail}});
  const groups = GROUPS.map(([id, title]) => ({id, title, rows: rows.filter(r => r.group === id && !r.fold)})).filter(g => g.rows.length);
  groups.push({id: 'folded', rows: [fold]});
  const err = desk?.settings?.error ? `<p class="v-empty ns warn-line">settings failed: ${esc(desk.settings.error)}</p>` : !desk?.settings ? '<p class="v-empty ns">not served yet: <code>settings</code> (the service switches fall back to the fields the jobs serve)</p>' : '';
  const note = `<p class="v-empty set-note">Read-only, no secrets. Open a setting for its default, where it changes and how to ask for a change.</p>`;
  const tbl = table(cols, rows, {id: 'settings-table', groups, rowAttrs, expand: {isOpen: r => r.isFold ? foldOpen : ui.open === r.id, body: r => r.isFold ? foldTable() : detail(r)}, empty: 'No settings served.'});
  const [count, orders, ...rest] = settingsAnswer(desk, rows);
  const warnNote = orders.tone === 'warn' ? [{text: orders.title, tone: 'warn', href: orders.href}] : [];
  const lead = answer({headline: `${count.text}; ${orders.text}.`,
    takeaways: [...warnNote, ...rest.map(c => ({text: c.text, tone: c.tone, href: c.href, title: c.title}))]});
  const guests = ui.owner ? panel('Guest access', `<p class="v-empty">Give someone read-only access to the desk for 24 hours, then revoke it. <button type="button" class="btn btn-secondary btn-md" data-open-guests>Open guest access</button></p>`, {cls: 'wide', id: 'guest-access'}) : '';
  return lead + (hedge ? muted(hedge) : '')
    + panel('Switches and limits', err + note + drillLine(desk?.settings?.switches) + tbl, {cls: 'wide', id: 'switches'}) + guests;
}
