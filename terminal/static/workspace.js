// Workspace navigation and on-demand evidence. Every entity and fact comes from a served record.
import * as M from './v2-model.js';
import {posId} from './desk-model.js';
import {wikiItems} from './wiki.js';
import {RATING_WORDS, RATINGS_LABEL} from './v2-research.js';

const {esc} = M;
// C12's shared route helper is optional until the independently reviewed views slice lands.
const sharedRouteFor = M['routeFor'];
export const PAGE_CONTEXT = {
  desk: {group: 'Overview', task: 'Book & next actions', aliases: 'book holdings portfolio positions briefing analyst activity'},
  alpha: {group: 'Strategies', task: 'Edges & forward records', aliases: 'strategies performance forward model fills'},
  markets: {group: 'Market & macro', task: 'Moves, the economy & what they mean for us', aliases: 'prices quotes crypto events regime mood economy macro calendar releases cpi payrolls fed fomc rates yields credit liquidity inflation growth consensus surprise odds'},
  execution: {group: 'Execution quality', task: 'Orders, fills & costs', aliases: 'orders fills slippage fees readiness'},
  pnl: {group: 'Trading journal', task: 'P&L by day & trades', aliases: 'journal calendar pnl p&l profit loss daily day trades closed history diary'},
  research: {group: 'Strategy research', task: 'Strategies & saved evidence', aliases: 'alpha strategies performance forward model fills experiments unseen-data holdout sleeve backtest hypothesis benchmark evidence'},
  system: {group: 'Operations', task: 'Sources & health', aliases: 'health failures errors jobs freshness'},
  settings: {group: 'Configuration', task: 'Rules & limits', aliases: 'settings limits switches allocation loss limit kill'},
  wiki: {group: 'Documentation', task: 'How the desk works', aliases: 'wiki docs documentation help guide glossary playbook explain'},
};
// Function codes of the command bar (Bloomberg-style mnemonics, UI_SPEC "Design system v3"). A code and Enter opens its
// page. Every panel mnemonic (v2-ui.js panel({mn})) is a code here, so the header strip teaches the keyboard.
export const FUNCTIONS = [
  ['DESK', 'Desk', 'Book, risk and what needs you', '#desk'], ['POS', 'Positions', 'Open positions on the Desk', '#desk/positions'],
  ['EQ', 'Equity', 'Equity curve on the Desk', '#desk'], ['RISK', 'Risk', 'Exceptions and loss limit usage', '#system/briefing'],
  ['MKT', 'Markets', 'Movers, mood and catalysts', '#markets'], ['TRD', 'Trades', 'Plan, orders and fills', '#trades'],
  ['FILLS', 'Fills', 'What the broker filled', '#trades/today'], ['COST', 'Costs', 'Execution cost and slippage', '#trades/costs'],
  ['JRN', 'Journal', 'Daily profit and loss by trade', '#trades/journal'], ['RSC', 'Research', 'Edges and their records', '#research'],
  ['SYS', 'System', 'Health and sources', '#system'], ['SET', 'Settings', 'Switches and limits', '#system/settings'], ['WIKI', 'Wiki', 'How the desk works, in plain words', '#system/wiki'],
  ['JOB', 'Jobs', 'Trading-critical jobs first, with what is late', '#system/jobs'], ['VEN', 'Venues', 'Connection, timeouts and errors per venue', '#system/venues'], ['REC', 'Reconciliation', 'Broker records against the ledger', '#system/reconciliation'],
  ['SLV', 'Strategies', 'Every strategy and its record', '#research/section%3Asleeves'], ['GATE', 'Gate', 'Experiments and the research gate', '#research/section%3Aexperiments'],
  ['RTG', 'Ratings', 'Quant Desk ratings against the banks', '#research/ratings'],
  ['AI', 'AI analyst', 'Runs, ideas and scorecard of the analyst', '#research/ai-analyst'], ['RGM', 'Regime', 'Risk regime and its history', '#markets/regime'],
  ['DRV', 'Drivers', 'What drives the regime', '#markets/regime-drivers-panel'], ['CAL', 'Calendar', 'Releases in the next 7 days', '#markets/catalysts'],
  ['SECT', 'Sectors', 'Sector returns and relative strength', '#markets/market-sectors'], ['MOV', 'Movers', 'Regular-session movers', '#markets/market-movers'],
].map(([code, label, hint, href]) => ({kind: 'Function', scope: 'page', code, label, hint, href, keys: `${code} ${label}`,
  description: `${hint}.`, source: 'Terminal navigation', basis: `Function code ${code}; the same page opens from its tab.`}));
// Fuzzy score of `query` against `text`: -1 for no match; exact > prefix > substring > in-order letters (word starts and
// runs score higher). Spaces in the query are ignored, so "etf sma" finds "etf-sma-trend".
export function fuzzyScore(query, text) {
  const q = String(query ?? '').toLocaleLowerCase().replace(/\s+/g, ''), t = String(text ?? '').toLocaleLowerCase();
  if (!q) return 0;
  if (t === q) return 1000;
  if (t.startsWith(q)) return 800 - Math.min(t.length, 200);
  const at = t.indexOf(q);
  if (at >= 0) return 600 - Math.min(at, 100);
  let from = 0, run = 0, score = 0;
  for (const ch of q) {
    const found = t.indexOf(ch, from);
    if (found < 0) return -1;
    run = found === from ? run + 1 : 0;
    score += 10 + run * 5 + (found === 0 || /[\s\-_/:.]/.test(t[found - 1]) ? 15 : 0);
    from = found + 1;
  }
  return Math.min(399, Math.max(0, score - (t.length - q.length) * .1));
}
// Keys are long strings, so only a plain substring of them counts (in-order letters would match almost anything).
const keyScore = (query, keys) => { const k = fuzzyScore(query, keys); return k >= 600 ? k * .6 : -1; };
// Items whose code, label or keys match `query` fuzzily, best first (code weighs most); no query keeps the order.
export function matchCommands(items, query, limit = Infinity) {
  if (!String(query ?? '').trim()) return items.slice(0, limit);
  return items.map((item, index) => ({item, index, score: Math.max(fuzzyScore(query, item.code) * 1.2, fuzzyScore(query, item.label), keyScore(query, item.keys))}))
    .filter(x => x.score >= 0).sort((a, b) => b.score - a.score || a.index - b.index).slice(0, limit).map(x => x.item);
}
// "?" is the help: every function code with the page it opens, in the order of the tabs.
export const HELP_QUERY = '?';
const pageTitle = href => M.PAGES.find(p => p.id === String(href).replace(/^#/, '').split('/')[0])?.title || '';
export const helpResults = () => FUNCTIONS.map(f => ({...f, hint: `${pageTitle(f.href)} · ${f.hint}`}))
  .sort((a, b) => M.PAGES.findIndex(p => p.title === a.hint.split(' · ')[0]) - M.PAGES.findIndex(p => p.title === b.hint.split(' · ')[0]));
// The command bar's result list. No query: the last five things opened, then the function codes, then the records.
// A query: an exact code first, then the records the older substring search finds, then fuzzy function matches, then
// fuzzy record matches (two letters or more). `recents` are rows saved by motion.js rememberCommand; one that no longer
// matches a loaded record is dropped, so a closed position never reappears.
export function commandResults(records, query = '', scope = 'all', recents = []) {
  const q = String(query ?? '').trim(), funcs = scope === 'all' || scope === 'page' ? FUNCTIONS : [];
  if (q === HELP_QUERY) return scope === 'all' || scope === 'page' ? helpResults() : [];
  if (!q) {
    const rest = [...funcs, ...searchRecords(records, '', scope, Infinity)];
    const recent = scope === 'all' ? recents.map(r => rest.find(i => i.href === r.href && i.label === r.label)).filter(Boolean).map(i => ({...i, recent: true, hint: `recent · ${i.hint || i.kind}`})) : [];
    const seen = new Set(recent.map(i => `${i.href}|${i.label}`));
    return [...recent, ...rest.filter(i => !seen.has(`${i.href}|${i.label}`))];
  }
  const seen = new Set(), fresh = list => list.filter(i => { const k = `${i.href}|${i.label}`; return seen.has(k) ? false : (seen.add(k), true); });
  const exact = fresh(funcs.filter(f => f.code.toLocaleLowerCase() === q.toLocaleLowerCase()));
  const direct = fresh(searchRecords(records, q, scope, Infinity));
  const near = fresh(matchCommands(funcs, q));
  const fuzzy = q.length >= 2 ? fresh(matchCommands(records.filter(i => scope === 'all' || i.scope === scope), q)) : [];
  return [...exact, ...direct, ...near, ...fuzzy];
}

export const SCOPES = [['all', 'All'], ['page', 'Pages'], ['position', 'Positions'], ['alpha', 'Strategies'], ['evidence', 'Research'], ['order', 'Orders'], ['market', 'Markets'], ['venue', 'Venues']];
const PAGE_GUIDES = {
  research: {label: 'Follow the evidence', title: 'Is the strategy holding up?', body: 'Active paper and demo strategies first; saved tests and decisions below. Forward records, backtests and broker outcomes keep their own bases.', steps: [['Track the strategy', 'Inspect its state, risk limits and forward record. A model return is not a broker fill.'], ['Inspect the test', 'Read costs, sample size, verdict and unseen-data caveats in its saved experiment.'], ['Keep failed tests', 'All results remain available. An owner decision record is not order authority.']], next: [['Desk', 'Inspect current positions', '#desk'], ['Execution', 'Compare intent with broker outcomes', '#execution']]},
  alpha: {label: 'Track the strategy', title: 'Is the strategy holding up?', body: 'Connect each strategy to what it trades, its risk limits and its forward evidence.', steps: [['Know its status', 'PASS, trial, AI and tracked records have different evidence.'], ['Compare like with like', 'Backtests, model returns and broker fills are separate records.'], ['Watch the risk', 'Inspect allocation, drawdown and loss limit limits before judging performance.']], next: [['Research', 'Trace the original experiment', '#research'], ['Desk', 'Inspect current positions', '#desk'], ['Execution', 'Inspect broker outcomes', '#execution']]},
  execution: {label: 'Verify the outcome', title: 'Did the broker do what we expected?', body: 'Trace recorded intent to orders, fills and costs. Missing records are gaps, not successful execution.', steps: [['Read the intent', 'Which strategy wanted what, and why?'], ['Check the broker', 'An order request is not a confirmed fill.'], ['Measure the cost', 'Compare recorded fees and slippage with research assumptions when available.']], next: [['Research', 'Find the strategy and its saved evidence', '#research'], ['Desk', 'Reconcile current positions', '#desk']]},
};
const METRIC_GUIDES = {
  alpha: [['Forward record', 'Observations gathered after the strategy was selected. Inspect whether they are broker fills, model returns or a tracked scorecard.'], ['Forward t', 'Mean outcome relative to its statistical uncertainty. It is not a return, win rate or guarantee.'], ['Unseen-data Sharpe', 'Historical return relative to variability in a reserved test window. It is not directly comparable with a short forward P&L.']],
  research: [['Forward record', 'After-selection observations: inspect model, fill or tracked basis and each series timestamp.'], ['Unseen-data', 'A reserved historical window used once to assess the selected configuration. Contaminated or stale results need their recorded caveats.'], ['Sharpe', 'Return relative to variability, not a percentage profit. Read it alongside costs, benchmark and sample size.'], ['luck-adjusted Sharpe and trials', 'Deflated Sharpe adjusts evidence for the number of attempts and return distribution. A high score is not a promised trading edge.']],
  execution: [['Basis points', '1 bp is 0.01%. Read whether costs are per side or per round trip before comparing them.'], ['Slippage', 'Fill price compared with the recorded reference price. Positive slippage here means a worse fill for us.'], ['Cost headroom', 'Assumed research cost minus recorded actual cost. Positive headroom is not strategy profit.']],
};
export function pageGuideHtml(page) {
  const g = PAGE_GUIDES[page];
  if (!g) return '';
  return `<section class="page-guide" aria-label="How to use ${esc(page)}"><span class="page-guide-label">${esc(g.label)}</span><h2>${esc(g.title)}</h2><p>${esc(g.body)}</p><details data-guide-disclosure="purpose"><summary>How to read this page</summary><ol>${g.steps.map(([title, body]) => `<li><b>${esc(title)}</b><span>${esc(body)}</span></li>`).join('')}</ol><dl class="metric-guide">${METRIC_GUIDES[page].map(([term, definition]) => `<div><dt>${esc(term)}</dt><dd>${esc(definition)}</dd></div>`).join('')}</dl></details><nav aria-label="Related workflow">${g.next.map(([name, title, route]) => `<a href="${route}" title="${esc(title)}">${esc(name)} <span aria-hidden="true">↗</span></a>`).join('')}</nav></section>`;
}
const ICONS = {
  desk: 'M3 3h6v6H3z M13 3h6v6h-6z M3 13h6v6H3z M13 13h6v6h-6z',
  markets: 'M4 7v9 M2 10h4 M9 3v12 M7 7h4 M14 9v11 M12 15h4 M19 3v13 M17 9h4',
  trades: 'M3 7h16l-4-4 M19 15H3l4 4',
  research: 'M4 3h11l4 4v13H4z M14 3v5h5 M7 12h9 M7 16h6',
  system: 'M2 12h5l3-8 4 15 3-7h4',
};
// The header's one status mark (UI_SPEC "Tidy rules" 1): a dot that stays quiet and says words only when something is
// wrong. The bot's last action and the clocks live in its tooltip.
export const clockLine = (now = new Date()) => ['Asia/Jerusalem', 'America/New_York'].map((timeZone, i) => `${now.toLocaleTimeString('en-GB', {timeZone, hour: '2-digit', minute: '2-digit'})} ${i ? 'ET' : 'IL'}`).join(' · ');
export function headerStatus({beat, age, snapshot = null, failedReads = 0, now = new Date()}) {
  const title = `${beat ? `Last bot action ${M.hmIL(beat)} IL` : 'The bot is not reporting'} · ${clockLine(now)}`;
  if (snapshot) return {cls: 'snapshot', text: snapshot, title};
  if (!Number.isFinite(age)) return {cls: 'stale', text: 'No heartbeat', title};
  if (age > 180) return {cls: 'stale', text: `Bot stalled ${M.age(beat)}`, title};
  if (failedReads) return {cls: 'stale', text: `${M.plural(failedReads, 'read')} failed`, title};
  return {cls: 'live', text: '', title};
}
// The five tabs; `#tab-pill` is the sliding indicator the shell moves under the current tab (motion.js).
export function navigationHtml() {
  return M.PAGES.map(p => `<a href="#${p.id}" data-page="${p.id}" title="${esc(p.q)}"><svg viewBox="0 0 22 22" aria-hidden="true"><path d="${ICONS[p.id]}"/></svg><span class="nav-label">${esc(p.title)}</span><kbd>${p.key}</kbd></a>`).join('')
    + '<span class="tab-pill" aria-hidden="true"></span>';
}

const href = (page, id) => page === 'alpha' && id != null && typeof sharedRouteFor === 'function' ? sharedRouteFor('alpha', id)
  : M.hashFor(page, id);
const validAt = at => Number.isFinite(Date.parse(at)) ? at : null;
const stamp = at => validAt(at) ? `${M.dayIL(at)} ${M.hmIL(at)} IL` : 'Unavailable';
const accountFor = (desk, venue) => {
  const a = desk?.accounts || {};
  const perps = a.perps, perpsVenue = String(perps?.venue || '').replace(/_demo$/, '');
  return ({alpaca: a.alpaca_strategy, kalshi: a.kalshi_demo, okx: a.okx_demo || (perpsVenue === 'okx' ? perps : null), bybit: a.bybit_demo || (perpsVenue === 'bybit' ? perps : null), binance: a.binance_testnet})[venue];
};
const modeFor = (desk, venue) => accountFor(desk, venue)?.env || ({alpaca: 'paper', kalshi: 'demo', okx: 'demo', bybit: 'demo', binance: 'testnet'})[venue] || 'Mode unavailable';
const link = (label, page, id) => ({label, href: href(page, id)});

// The Desk view (#3316): a stock or ETF ticker, opened through the one subject path (v2.js openSubject), never by hash.
export const LOOKUP_SYMBOL = /^[A-Z]{1,5}(\.[A-Z])?$/;
export const subjectHref = symbol => `subject:asset:alpaca|${symbol}`;
const deskViewItem = (symbol, extra = {}) => ({kind: 'Desk view', scope: 'market', label: symbol, hint: 'Desk view', subject: `asset:alpaca|${symbol}`, href: subjectHref(symbol),
  source: 'Quant Desk ratings (GET /api/ratings)', basis: RATINGS_LABEL, related: [], ...extra});
// One record per rated stock or ETF, found by symbol or name; the loaded `/api/ratings` payload is the source.
export function ratingItems(ratings) {
  return (Array.isArray(ratings?.ratings) ? ratings.ratings : []).filter(r => r?.asset !== 'crypto' && LOOKUP_SYMBOL.test(r?.symbol || '')).map(r => deskViewItem(r.symbol, {
    keys: `${r.symbol} ${r.name || ''} ${RATING_WORDS[r.rating] || ''} rating desk view lookup`, at: r.at, timeLabel: 'Rated',
    description: `${RATING_WORDS[r.rating] || r.rating}${Number.isFinite(r.conviction) ? `, conviction ${r.conviction.toFixed(2)}` : ''}. ${r.thesis || ''}`}));
}
// A typed ticker no record answers: offer the lookup (the desk reads any ticker, rated or not). An exact record or
// function code keeps first place; an uppercase ticker goes first, anything else last.
export function lookupItem(query, items = []) {
  const q = String(query ?? '').trim().toUpperCase();
  if (!LOOKUP_SYMBOL.test(q) || items.some(i => i.subject === `asset:alpaca|${q}`)) return null;
  const typed = String(query).trim() === q, taken = items.some(i => String(i.code || i.label).toUpperCase() === q);
  return {...deskViewItem(q, {label: `Look up ${q}`, keys: q, source: 'The desk (GET /api/lookup)', at: null, basis: 'Fetched when opened',
    description: `Read the desk's rating, what the sleeve does about ${q} and why. Not advice; nothing is ordered.`}), first: typed && !taken};
}
export function recordItems(data = {}, failures = {}) {
  const {desk, pulse, research} = data;
  const alphas = desk?.alphas || [];
  const alphaLink = id => alphas.find(a => a.id === id);
  // Extend the existing command index; its entity set and the hash grammar remain authoritative.
  const commands = M.commandItems(desk, research);
  // Current public quote snapshots may use `coins`; v2's expanded board uses `rows`.
  for (const symbol of Object.keys(desk?.cross_venue?.coins || {})) {
    if (!commands.some(i => i.kind === 'Market' && i.href === `#markets/${symbol}`)) commands.push({kind: 'Market', label: `${symbol} cross-venue`, href: `#markets/${symbol}`});
  }
  const items = commands.map(item => {
    const route = parseRoute(item.href), id = item.kind === 'Alpha' ? M.researchEntity(route.id)?.id : route.id;
    if (item.kind === 'Page') {
      const p = M.viewOf(route.page);
      return {...item, scope: 'page', keys: `${item.keys || ''} ${p.q} ${PAGE_CONTEXT[p.id].aliases}`, description: p.q,
        source: 'Workspace page', at: null, basis: 'Navigation', related: []};
    }
    if (item.kind === 'Alpha') {
      const a = alphaLink(id);
      return {...item, kind: 'Strategy', scope: 'alpha', label: a.name || a.id, href: href('alpha', a.id),
        evidence: {kind: 'sleeve', id: a.id},
        keys: `${item.keys} ${a.hypothesis || ''}`, description: a.hypothesis || a.edge || 'Strategy rationale unavailable.',
        source: 'Desk · strategy record', at: desk?.at, timeLabel: 'Desk snapshot', basis: a.forward?.basis === 'model' ? 'Model forward record' : a.forward?.basis === 'fills' ? 'Fill-based forward record' : a.forward?.basis === 'scorecard' ? 'Scanner scorecard' : 'Forward basis unavailable',
        failure: failures.desk, related: [link('Positions', 'desk', 'positions'), ...(a.experiment ? [link('Research evidence', 'research', a.experiment)] : [])]};
    }
    if (item.kind === 'Market') return {...item, scope: 'market', href: href('markets', id), hint: 'Quotes', evidence: {kind: 'market', id}, keys: `${id} crypto prices funding basis`,
      description: 'Compare served spot quotes, funding and venue differences.', source: 'Desk · cross-venue snapshot', at: desk.cross_venue.at,
      timeLabel: 'Quote snapshot', basis: 'Market data · leg freshness shown in the record', failure: failures.desk, related: []};
    if (item.kind === 'Venue') {
      const v = (desk?.venues || []).find(v => v.id === id);
      return {...item, scope: 'venue', href: href('execution', v.id), label: v.name || M.venueName(v.id), hint: v.env || 'Mode unavailable',
        keys: `${v.id} ${v.name} ${v.env} fills costs readiness`, description: 'Inspect recorded fill quality and the venue readiness checklist.', source: 'Desk · venue record', at: v.at,
        timeLabel: 'Venue read', basis: v.env || 'Mode unavailable', failure: failures.desk, related: []};
    }
    const e = (research?.leaderboard?.experiments || []).find(e => e.experiment === id);
    if (!e) return {...item, scope: 'page', description: 'Open the source record.', source: 'Workspace', basis: 'Unavailable', related: []};
    return {...item, kind: 'Research', scope: 'evidence', href: href('research', e.experiment),
      evidence: {kind: 'verdict', id: e.experiment},
      keys: `${e.experiment} ${e.strategy || ''} ${e.hypothesis || ''} ${e.benchmark || ''}`, description: e.hypothesis || 'Hypothesis unavailable.',
      source: 'Research · leaderboard', at: research.leaderboard.generated_at, timeLabel: 'Leaderboard generated', basis: e.stale ? 'Stale evidence · inspect the research record' : 'Backtest · experiment run time unavailable',
      failure: failures.research, related: alphas.filter(a => a.experiment === e.experiment).map(a => link(a.name || a.id, 'alpha', a.id))};
  });
  items.push(...wikiItems(data.wiki), ...ratingItems(data.ratings));
  // The shared position normalizer honors Kalshi failure precedence. Never index a failed account's old holdings.
  for (const p of M.allPositions(desk, pulse)) {
    const account = accountFor(desk, p.venue);
    if (M.accountReadFailed(account, p.venue === 'alpaca' ? pulse?.totals?.alpaca : null)) continue;
    const owners = (p.owners || []).map(alphaLink).filter(Boolean);
    // Owner ids without a served strategy record still name the owner, as the Desk does; only links need the record.
    const ownerIds = [...new Set(p.owners || [])].filter(id => !['probe', 'unassigned'].includes(id));
    const label = p.name || M.displayName(p);
    // The holding itself leads the record: side, size, last price and open profit, as on the Desk row.
    const mark = Number.isFinite(p.mark) ? (p.venue === 'kalshi' ? M.cents(p.mark) : M.price(p.mark)) : null;
    const size = Number.isFinite(p.qty) ? `${p.side ? `${p.side[0].toUpperCase()}${p.side.slice(1)} ` : ''}${p.qty.toLocaleString('en-US', {maximumFractionDigits: 4})}${p.venue === 'kalshi' ? ' contracts' : ''}` : null;
    const holding = [size && mark ? `${size} at ${mark}` : size || (mark && `Last ${mark}`), Number.isFinite(p.pnl) && `open ${M.sUsd(p.pnl)}`].filter(Boolean).join(' · ');
    const owned = owners.length ? `Owned by ${owners.map(a => a.name || a.id).join(', ')}.` : ownerIds.length ? `Owned by ${ownerIds.map(M.shortName).join(', ')}; strategy records not loaded.` : 'Strategy ownership unavailable in this record.';
    items.push({kind: 'Position', scope: 'position', label, hint: `${M.code(p.venue)} · ${modeFor(desk, p.venue)}`,
      evidence: ['alpaca', 'kalshi'].includes(p.venue) ? {kind: 'position', id: p.symbol} : null,
      href: typeof sharedRouteFor === 'function' ? sharedRouteFor('position', p.symbol) : href('desk', posId(p.venue, p.symbol)),
      keys: `${p.symbol} ${p.venue} ${owners.map(a => `${a.id} ${a.name}`).join(' ')} ${ownerIds.map(id => `${id} ${M.shortName(id)}`).join(' ')}`, source: `${M.venueName(p.venue)} · account read`, at: account?.asOf || account?.at, timeLabel: 'Account read',
      description: holding ? `${holding}. ${owned}` : owned,
      basis: p.demo ? 'Demo, not evidence of an edge' : `${modeFor(desk, p.venue)} · reported holding`, failure: failures.desk || failures.pulse,
      related: [...owners.map(a => link(a.name || a.id, 'alpha', a.id)), ...[...new Set(owners.map(a => a.experiment).filter(Boolean))].map(id => link(`${id} evidence`, 'research', id))]});
  }
  // Only the API's served ref is an order ID; opaque broker IDs are never reconstructed in the browser.
  const account = desk?.accounts?.alpaca_strategy;
  if (!M.accountReadFailed(account)) {
    for (const order of desk?.accounts?.alpaca_orders || []) {
      if (!evidenceUrl('order', order.ref)) continue;
      items.push({kind: 'Order', scope: 'order', label: `${order.symbol || 'Order'} · ${order.ref}`,
        hint: order.status || 'Status unavailable', href: evidenceRoute('order', order.ref), evidence: {kind: 'order', id: order.ref},
        keys: `${order.ref} ${order.symbol || ''} ${order.side || ''} ${order.status || ''}`, source: 'Alpaca paper account · served order',
        at: order.submitted_at, timeLabel: 'Submitted', basis: 'Paper · broker order record', failure: failures.desk,
        description: 'Inspect the recorded order and any linked decision trace.', related: []});
    }
  }
  return desk?._fixture_detail ? items.map(item => item.kind === 'Page' ? item : {...item, basis: `FIXTURE · ${item.basis}`}) : items;
}

export function searchRecords(items, query = '', scope = 'all', limit = 30) {
  const terms = String(query).trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  return items.map((item, index) => {
    if (scope !== 'all' && item.scope !== scope) return null;
    const label = String(item.label || '').toLocaleLowerCase();
    const hay = `${label} ${item.keys || ''} ${item.kind} ${item.hint || ''}`.toLocaleLowerCase();
    if (!terms.every(t => hay.includes(t))) return null;
    const exact = terms.length && label === terms.join(' ');
    const score = exact ? 100 : terms.reduce((s, t) => s + (label.startsWith(t) ? 8 : label.includes(t) ? 4 : 1), 0);
    return {item, index, score};
  }).filter(Boolean).sort((a, b) => b.score - a.score || a.index - b.index).slice(0, limit).map(x => x.item);
}

export function previewHtml(item) {
  if (!item) return '<p class="navigator-empty">No matching record in the loaded data. Try a symbol, strategy name or a different category.</p>';
  const time = item.kind === 'Page' || item.kind === 'Function' ? '' : `<div><dt>${esc(item.timeLabel || 'As of')}</dt><dd>${esc(stamp(item.at))}</dd></div>`;
  return `<span class="navigator-kind">${esc(item.kind)}</span><h3>${esc(item.label)}</h3><p class="navigator-description">${esc(item.description)}</p>
    <dl><div><dt>Source</dt><dd>${esc(item.source)}</dd></div>${time}<div><dt>Basis</dt><dd>${esc(item.basis)}</dd></div></dl>
    ${item.failure ? '<p class="navigator-warning">Latest read failed. This is a previously loaded record.</p>' : ''}
    ${item.subject ? `<button type="button" class="navigator-open" data-subject="${esc(item.subject)}">Open desk view <span aria-hidden="true">↗</span></button>`
      : `<a class="navigator-open" data-navigate href="${esc(item.href)}">Open ${item.kind === 'Page' || item.kind === 'Function' ? 'page' : 'record'} <span aria-hidden="true">↗</span></a>`}
    ${item.evidence && evidenceRoute(item.evidence.kind, item.evidence.id) && item.href !== evidenceRoute(item.evidence.kind, item.evidence.id) ? `<div class="navigator-related">${evidenceLink(item.evidence.kind, item.evidence.id, 'Inspect evidence')}</div>` : ''}
    ${item.related?.length ? `<div class="navigator-related"><h4>Follow the evidence</h4>${item.related.map(r => `<a data-navigate href="${esc(r.href)}">${esc(r.label)} <span aria-hidden="true">→</span></a>`).join('')}</div>` : ''}`;
}

const SOURCE_DEFS = {
  desk: ['Desk', '/api/desk'], pulse: ['Account pulse', '/api/pulse'], read: ['Market read', '/api/market_read'],
  research: ['Research', '/api/research'], system: ['System', '/api/system'], sources: ['System sources', '/api/system?view=sources'],
  fills: ['Fill record', '/api/list?kind=fills'], orders: ['Alpaca orders', '/api/list?kind=orders'],
  korders: ['Kalshi orders', '/api/list?kind=kalshi_orders'], activity: ['Activity', '/api/list?kind=activity&exclude=scan'],
  trades: ['Closed trades', '/api/list?kind=trades'], wiki: ['Wiki', '/api/wiki'],
};
const PAGE_SOURCES = {desk: ['desk', 'pulse', 'read', 'sources', 'fills', 'orders', 'korders', 'activity'], alpha: ['desk'], markets: ['desk', 'read'], execution: ['desk', 'fills', 'activity', 'orders', 'korders', 'trades'], pnl: ['desk'], research: ['research', 'desk', 'read'], system: ['system', 'activity', 'pulse', 'desk', 'sources'], settings: ['desk'], wiki: ['wiki']};
// Only sources needed to answer this page's main question get a page banner.
const PRIMARY_SOURCES = {desk: ['desk', 'pulse'], markets: ['desk', 'read'], execution: ['desk', 'fills'], pnl: ['desk'],
  research: ['desk', 'research'], system: ['desk', 'system'], settings: ['desk'], wiki: ['wiki']};
export const primarySourceFailures = (page, rows) => rows.filter(row => row.state === 'Read failed' && (PRIMARY_SOURCES[page] || ['desk']).includes(row.key));

// Find this Israel calendar day's boundary without assuming a fixed UTC offset.
// The 30-hour bracket also covers the daylight-saving transition days.
export function startOfILDay(now = Date.now()) {
  if (!Number.isFinite(now)) return null;
  const fmt = new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Jerusalem', year: 'numeric', month: '2-digit', day: '2-digit'});
  const day = fmt.format(now);
  let low = Math.floor(now) - 30 * 3600000, high = Math.floor(now);
  while (high - low > 1) {
    const middle = Math.floor((low + high) / 2);
    if (fmt.format(middle) === day) high = middle; else low = middle;
  }
  return new Date(high).toISOString();
}

export async function deskOrderList(get, kind, limit, now) {
  const base = `/api/list?kind=${kind}&offset=0&limit=${limit}`, since = startOfILDay(now);
  if (!['orders', 'kalshi_orders'].includes(kind) || !since) return get(base);
  try { return await get(`${base}&since=${encodeURIComponent(since)}`); }
  catch (error) {
    // Older service revisions reject this additive filter. Authentication and
    // source failures remain failures, and never start a second broad request.
    if (error?.status !== 400 || error?.code !== 'bad_query') throw error;
    return get(base);
  }
}

export const EXCEPTION_HELP = [['x', 'Next position cited by Attention (Desk)'], ['X', 'Previous position cited by Attention (Desk)']];
export function attentionRows(root) {
  // Position identity is independent of chart support: cited demo perps also
  // belong in keyboard traversal, without gaining a chart-opening data-pos.
  const positions = [...root.querySelectorAll('tr[data-position-key]')], out = [];
  for (const cite of root.querySelectorAll('[data-attention-position]')) {
    const row = positions.find(row => row.dataset.positionKey === cite.dataset.attentionPosition && visibleRow(row));
    if (row && !out.includes(row)) out.push(row);
  }
  return out;
}
export function cycleAttention(rows, cursor, backwards = false) {
  if (!rows.length) return null;
  const index = rows.findIndex(row => (row.id || row.dataset.id) === cursor);
  return rows[index < 0 ? backwards ? rows.length - 1 : 0 : (index + (backwards ? -1 : 1) + rows.length) % rows.length];
}

// Closed disclosures and hidden groups remain in the DOM so their selection can be restored.
export function visibleRow(row) {
  for (let node = row; node; node = node.parentElement) {
    if (node.hidden || node.getAttribute?.('aria-hidden') === 'true') return false;
    if (node.tagName === 'DETAILS' && !node.open && !node.querySelector?.('summary')?.contains(row)) return false;
  }
  return !!row.getClientRects().length && row.checkVisibility?.({visibilityProperty: true}) !== false;
}

export function sourceRows(page, data = {}, failures = {}, lastOk = {}) {
  return (PAGE_SOURCES[page] || ['desk']).map(key => {
    const [name, endpoint] = SOURCE_DEFS[key], fail = failures[key], value = data[key];
    const at = key === 'research' ? value?.leaderboard?.generated_at : value?.at || value?.asOf;
    return {key, name, endpoint, state: fail ? 'Read failed' : value == null ? 'Not loaded' : 'Response received',
      snapshot: validAt(at), received: validAt(lastOk[key]), failedAt: validAt(fail?.failedAt)};
  });
}
// How old the snapshot already was when it arrived ("6d old"), so an aged payload reads as aged next to a fresh receipt.
const snapshotAge = r => { const s = Date.parse(r.snapshot), got = Date.parse(r.received);
  return Number.isFinite(s) && Number.isFinite(got) && got >= s ? ` · ${M.age(r.snapshot, got)} old` : ''; };
export function sourceHtml(rows) {
  return `<h2>Page sources</h2><p>Response times do not establish source freshness.</p>${rows.map(r => `<div class="workspace-source-row"><b>${esc(r.name)}</b><span${r.failedAt ? ' class="warn"' : ''}>${esc(r.state)}${r.state === 'Read failed' ? ` <button type="button" class="workspace-retry" data-retry="${esc(r.key)}">Retry</button>` : ''}</span><small>${esc(r.endpoint)}</small><dl><dt>Snapshot</dt><dd>${esc(stamp(r.snapshot))}${snapshotAge(r)}</dd><dt>Received</dt><dd>${esc(stamp(r.received))}</dd>${r.failedAt ? `<dt>Failed</dt><dd>${esc(stamp(r.failedAt))}</dd>` : ''}</dl></div>`).join('')}<a href="#system">Inspect jobs & source freshness →</a>`;
}

// Malformed URL encoding must never take down the shell or prevent returning to a valid page.
export function parseRoute(hash) {
  try { return M.parseHash(hash); }
  catch { return M.parseHash(String(hash || '').split('/')[0]); }
}
// History may hold an older Alpha href after the rendered link has become canonical.
export function sameRouteHref(a, b) {
  if (a === b) return true;
  const known = href => typeof href === 'string' && href.startsWith('#') && (M.PAGES.some(p => p.id === href.slice(1).split('/')[0]) || M.VIEWS.some(v => v.id === href.slice(1).split('/')[0]) || Object.hasOwn(M.LEGACY_PAGES, href.slice(1).split('/')[0]));
  if (!known(a) || !known(b)) return false;
  const left = parseRoute(a), right = parseRoute(b);
  return left.page === right.page && left.id === right.id;
}
export function revealFilters(page, id) {
  if (!id) return {};
  if (page === 'alpha') return {venue: 'all', state: 'all'};
  if (page === 'research') {
    const entity = M.researchEntity(id);
    return entity?.kind === 'sleeve' ? {venue: 'all', state: 'all'} : entity?.kind === 'experiment' ? {stage: 'all'} : {};
  }
  if (page === 'desk' && !isSectionTarget(page, id) && !id.startsWith('x-')) return {dgroup: 'venue'};
  return {};
}
// A Desk deep link to a held position (#desk/SPY: the position's href, the command bar's ticker result, a bookmark, back
// and forward) opens that position's drawer, as a click on its row does; the row's chart key is its `data-pos`. Before
// this the route only scrolled to the row, so the Desk seemed to open itself again (owner, 2026-11-09).
export function deepLinkPosition(page, dataset) {
  return page === 'desk' && dataset?.pos ? dataset.pos : null;
}
export function isSectionTarget(page, id) {
  return ({desk: ['positions', 'equity', 'exposure'], markets: ['board', 'market-news', 'catalysts', 'regime', 'regime-drivers-panel', 'market-sectors', 'market-movers'],
    research: ['section:sleeves', 'section:experiments', 'section:decisions', 'section:ai-record', 'strategies', 'ai-analyst'], execution: ['orders', 'probes', 'decision-evidence', 'working', 'fills', 'bot', 'closed'], system: ['errors', 'journal', 'briefing', 'health', 'reconciliation', 'venues', 'jobs', 'mainnet', 'machine']})[page]?.includes(id) || false;
}
export function moveIndex(index, key, length) {
  if (!length) return 0;
  if (key === 'Home') return 0;
  if (key === 'End') return length - 1;
  return Math.max(0, Math.min(length - 1, index + (key === 'ArrowDown' ? 1 : -1)));
}

// Evidence IDs mirror lab/desk/evidence.py. A syntactically valid lookup is not evidence that a record exists.
const EVIDENCE_IDS = {
  position: /^[A-Za-z0-9][A-Za-z0-9._/:-]{0,63}$/, sleeve: /^[a-z0-9][a-z0-9_-]{0,63}$/,
  order: /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/, verdict: /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/,
  market: /^[A-Z0-9]{1,12}$/, decision: /^dt-[A-Za-z0-9._-]{1,90}$/,
};
const EVIDENCE_PAGES = {position: 'desk', sleeve: 'research', order: 'execution', verdict: 'research', market: 'markets', decision: 'execution'};
const validEvidence = (kind, id) => Object.hasOwn(EVIDENCE_IDS, kind) && typeof id === 'string' && EVIDENCE_IDS[kind].test(id) && !/[\r\n]/.test(id);
export function evidenceUrl(kind, id) {
  return validEvidence(kind, id) ? `/api/evidence?kind=${encodeURIComponent(kind)}&id=${encodeURIComponent(id)}` : null;
}
export function evidenceRoute(kind, id) {
  if (!validEvidence(kind, id)) return null;
  const key = `${kind === 'decision' || kind === 'order' ? '' : 'evidence:'}${kind}:${id}`;
  return `#${EVIDENCE_PAGES[kind]}/${encodeURIComponent(key)}`;
}
export function parseEvidenceRoute(page, id) {
  if (typeof id !== 'string') return null;
  const match = /^(?:(evidence):)?(position|sleeve|order|verdict|market|decision):(.+)$/.exec(id);
  if (!match) return null;
  const [, prefix, kind, ident] = match;
  if (EVIDENCE_PAGES[kind] !== (page === 'alpha' ? 'research' : page) || !validEvidence(kind, ident)) return null;
  if ((kind === 'decision' || kind === 'order') ? !!prefix : !prefix) return null;
  return {kind, id: ident};
}
export function evidenceLookup(query) {
  const q = String(query || '').trim(), explicit = /^(decision|order)\s+(\S+)$/i.exec(q);
  const kind = explicit ? explicit[1].toLowerCase() : q.startsWith('dt-') ? 'decision' : null;
  const id = explicit ? explicit[2] : q;
  if (!validEvidence(kind, id)) return null;
  return {kind: `${kind === 'decision' ? 'Decision' : 'Order'} lookup`, scope: 'order', label: id, hint: 'Unverified lookup',
    href: evidenceRoute(kind, id), evidence: {kind, id}, keys: `${kind} ${id}`, source: 'Explicit ID lookup', at: null,
    basis: 'Unverified until fetched', description: 'Fetch this exact ID from the evidence API. No matching record has been established yet.', related: []};
}
function evidenceLink(kind, id, label) {
  const route = evidenceRoute(kind, id);
  return route ? `<a href="${esc(route)}" data-evidence-kind="${esc(kind)}" data-evidence-id="${esc(id)}">${esc(label || id)}</a>` : esc(label || id || 'Unavailable');
}
const rows = value => Array.isArray(value) ? value.filter(v => v && typeof v === 'object') : [];
const textValue = value => value == null || value === '' ? 'Unavailable' : typeof value === 'object' ? JSON.stringify(value) : String(value);
const valueHtml = value => esc(textValue(value));
const pairHtml = (label, value) => `<div><dt>${esc(label)}</dt><dd>${valueHtml(value)}</dd></div>`;
const gridHtml = pairs => `<dl class="ev-grid">${pairs.map(([k, v]) => pairHtml(k, v)).join('')}</dl>`;
const timeHtml = value => validAt(value) ? `<time datetime="${esc(value)}" title="${esc(value)}">${esc(stamp(value))}</time>` : 'Unknown';
const statusHtml = value => `<span class="ev-status">${valueHtml(value || 'unknown')}</span>`;
const unavailableSource = meta => ['failed', 'missing'].includes(meta?.status);
function metaHtml(meta = {}) {
  return `<dl class="ev-meta">${pairHtml('Source status', meta.status || 'Not supplied')}${pairHtml('Source', meta.source)}
    <div><dt>As of</dt><dd>${timeHtml(meta.as_of)}</dd></div>${pairHtml('Account mode', meta.env)}${pairHtml('Evidence basis', meta.basis)}
    ${meta.reason ? pairHtml('Reason', meta.reason) : ''}${meta.failed_at ? `<div><dt>Failed</dt><dd>${timeHtml(meta.failed_at)}</dd></div>` : ''}
    ${meta.last_ok_at ? `<div><dt>Last good read</dt><dd>${timeHtml(meta.last_ok_at)}</dd></div>` : ''}</dl>`;
}
const gapHtml = message => `<p class="ev-gap">${esc(message)}</p>`;
const sectionHtml = (title, content) => `<section class="ev-section"><h3>${esc(title)}</h3>${content}</section>`;
const detailsHtml = (title, content, open = false) => `<details class="ev-section"${open ? ' open' : ''}><summary>${esc(title)}</summary>${content}</details>`;
function factsHtml(facts) {
  return `<div class="ev-list">${facts.map(f => `<article class="ev-row"><h4>${valueHtml(f.label)}</h4>
    <p>${unavailableSource(f.meta) ? 'Unavailable' : valueHtml(f.value)}</p>${metaHtml(f.meta)}</article>`).join('')}</div>`;
}
function provenanceHtml(body) {
  let content = '';
  if (body.origin) {
    const o = body.origin;
    content += sectionHtml('Record origin', gridHtml([['Service environment', o.service_env], ['Scope', o.scope],
      ['Replayed', o.replayed === true ? 'Yes' : o.replayed === false ? 'No' : null], ['Reason', o.reason]]));
  }
  if (body.provenance) content += sectionHtml('Research provenance', gridHtml([['Status', body.provenance.status],
    ['Evaluation revision', body.provenance.revision], ['Source', body.provenance.source], ['Reason', body.provenance.reason]]));
  return content;
}
function safeRecordLink(value) {
  if (typeof value !== 'string' || value.length > 300) return null;
  try {
    const u = new URL(value);
    return u.origin === 'https://github.com' && !u.username && !u.password && !u.search && !u.hash
      && /^\/example-owner\/polymarket-research-desk\/(?:blob|tree|commit|issues|pull)\/[A-Za-z0-9._/-]{1,200}$/.test(u.pathname)
      && !value.split('/').includes('..') ? u.href : null;
  } catch { return null; }
}
function recordsHtml(body) {
  const related = rows(body.related).filter(r => validEvidence(r.kind, r.id));
  const records = rows(body.records);
  return (related.length ? sectionHtml('Follow evidence', `<ul class="ev-records">${related.map(r => `<li>${evidenceLink(r.kind, r.id, r.label || r.id)}</li>`).join('')}</ul>`) : '')
    + (records.length ? detailsHtml('Source records', `<ul class="ev-records">${records.map(r => {
      const url = safeRecordLink(r.link), name = `${r.type || 'Record'}: ${r.id || 'Unavailable'}`;
      const destination = validEvidence(r.type, r.id) && !(r.type === body.kind && r.id === body.id) ? evidenceLink(r.type, r.id, name)
        : url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(name)}</a>` : esc(name);
      return `<li>${destination}<span>${timeHtml(r.at)}</span>${r.pinned === false ? '<span>Evaluation revision unpinned</span>' : ''}</li>`;
    }).join('')}</ul>`) : '');
}
function decisionHtml(body) {
  const t = body.trace, facts = rows(body.facts), d = t.decision || {};
  const factMeta = label => facts.find(f => f.label === label)?.meta;
  const reason = facts.find(f => f.label === 'Reason')?.value;
  const descriptions = {decided: 'Evaluated; no order of its own.', sent: 'Submitted; acceptance or an unknown submission outcome is not a fill.',
    rejected: 'Every submitted order was refused.', skipped: 'Evaluated but blocked or skipped.'};
  const statusDescription = Object.hasOwn(descriptions, t.status) ? descriptions[t.status] : null;
  let html = sectionHtml('Latest evaluation', `${statusHtml(t.status)}${statusDescription ? `<p>${esc(statusDescription)}</p>` : ''}
    <p>${typeof t.attempts === 'number' ? `${esc(t.attempts)} recorded attempts; latest inputs shown.` : 'Latest recorded inputs shown; attempt count unavailable.'} The API serves a bounded record, not a complete attempt history.</p>
    ${gridHtml([['Strategy', t.sleeve], ['Symbol', d.symbol], ['Reason code', d.reason_code], ...(reason ? [['Recorded reason', reason]] : []),
      ['Unit', d.unit], ['Prior quantity', d.prior_qty], ['Target', d.target_qty], ['Change', d.delta], ['Target weight (fraction of strategy capital)', d.target_weight]])}
    ${metaHtml(factMeta('Reason code') || factMeta('Strategy'))}`);
  html += detailsHtml('Run & configuration', gridHtml([['Trace ID', t.trace_id], ['Session', t.session], ['Run ID', t.run_id], ['Attempts', t.attempts],
    ['Code commit', t.code_commit], ['Configuration strategy', t.config?.strategy], ['Configuration hash', t.config?.hash]])
    + `<dl class="ev-meta"><div><dt>Decided</dt><dd>${timeHtml(t.decided_at)}</dd></div><div><dt>First decided</dt><dd>${timeHtml(t.first_decided_at)}</dd></div></dl>`
    + (t.account ? gridHtml([['Account held quantity', t.account.held_qty], ['Account net target', t.account.net_target_qty]]) : ''));
  const inputs = rows(t.inputs);
  html += detailsHtml(`Inputs (${inputs.length})`, inputs.length ? `<div class="ev-list">${inputs.map(i => {
    const meta = factMeta(`Input: ${i.name}${i.unit ? ` (${i.unit})` : ''}`);
    return `<article class="ev-row"><h4>${valueHtml(i.name)}</h4>${gridHtml([['Value', i.value], ['Unit', i.unit]])}
      ${metaHtml({...meta, source: i.source, as_of: i.as_of})}</article>`;
  }).join('')}</div>` : gapHtml('No input rows in this trace.'));
  const constraints = rows(t.constraints);
  html += detailsHtml(`Constraints (${constraints.length})`, constraints.length ? `<div class="ev-list">${constraints.map(c => `<article class="ev-row"><h4>${valueHtml(c.rule)}</h4>
    ${gridHtml([['Value', c.value], ['Limit', c.limit], ['Effect', c.effect]])}${metaHtml(factMeta(`Constraint: ${c.rule}`))}</article>`).join('')}</div>` : gapHtml('No constraint rows in this trace.'));
  const submissions = rows(t.submissions), orders = Array.isArray(t.orders) ? t.orders : [];
  html += sectionHtml('Order submissions', `<p>Submission results describe attempts; fills are reported separately below.</p>`
    + (submissions.length ? `<div class="ev-list">${submissions.map(s => `<article class="ev-row"><h4>${valueHtml(s.client_order_id)}</h4>
      ${gridHtml([['Result', s.result], ['HTTP status', s.http_status], ['Broker submission status', s.broker_status]])}</article>`).join('')}</div>`
      : gapHtml('No submissions recorded in this trace.'))
    + (orders.length ? detailsHtml('Recorded order IDs', `<ul class="ev-records">${orders.map(id => `<li>${valueHtml(id)}</li>`).join('')}</ul>`) : ''));
  const fills = rows(body.fills);
  html += sectionHtml('Broker fills', fills.length ? `<div class="ev-list">${fills.map(f => {
    const shown = unavailableSource(f.meta) ? {...f, status: null, filled_qty: null, avg_price: null, fee_usd: null, fee_basis: null} : f;
    const feeKnown = shown.fee_usd != null, basis = String(shown.fee_basis || '');
    const estimated = /schedule|estimat|model|assum/i.test(basis), none = basis === 'none';
    const feeNote = none ? 'No fee: a commission-free fill on paper; zero is the fee, not a missing one.'
      : !feeKnown ? 'Fee unavailable; it is not zero.' : estimated ? 'Estimated fee; broker fill confirmation does not confirm this fee.'
      : !basis ? 'Fee basis unavailable; broker fee confirmation is unknown.' : 'Fee provenance is shown separately from fill confirmation.';
    return `<article class="ev-row"><h4>${valueHtml(f.client_order_id)}</h4>${gridHtml([['Order status', shown.status], ['Filled quantity', shown.filled_qty],
      ['Average price', shown.avg_price], ['Fill record', f.source]])}${metaHtml(f.meta)}
      <div class="ev-gap">${gridHtml([['Fee (USD)', none && !feeKnown ? 0 : shown.fee_usd], ['Fee basis', none ? 'no fee' : shown.fee_basis]])}<p>${esc(feeNote)}</p></div></article>`;
  }).join('')}</div>` : gapHtml('No fill records supplied for this decision.'));
  const outcome = unavailableSource(body.outcome?.meta) ? {...body.outcome, valuation_id: null, at: null, status: null, fill_nav: null, model_nav: null, divergence: null} : body.outcome;
  html += sectionHtml('Later strategy valuation', `<p>The first recorded strategy valuation after this decision covers the strategy. It is not causal trade P&amp;L; other holdings, decisions, prices and fee estimates can affect it.</p>`
    + (outcome ? gridHtml([['Valuation ID', outcome.valuation_id], ['Valuation status', outcome.status], ['Actual value', outcome.fill_nav],
      ['Planned value', outcome.model_nav], ['Divergence', outcome.divergence]]) + `<dl class="ev-meta"><div><dt>Valued at</dt><dd>${timeHtml(outcome.at)}</dd></div></dl>` + metaHtml(outcome.meta)
      : gapHtml('Later strategy valuation unavailable.'))
    + gapHtml('Where fees are missing or estimated, they remain unreconciled here. This valuation does not establish trade profitability.'));
  return html;
}
export function evidenceHtml(body) {
  if (!body || typeof body !== 'object') return gapHtml('Evidence response unavailable.');
  let html = `<div class="ev-summary"><p>Evidence response ${statusHtml(body.status)}</p>
    ${['ok', 'stale'].includes(body.status) && body.claim ? `<p>${esc(body.claim)}</p>` : ''}${body.reason ? gapHtml(body.reason) : ''}
    ${body.failed_at || body.last_ok_at ? `<dl class="ev-meta">${body.failed_at ? `<div><dt>Failed</dt><dd>${timeHtml(body.failed_at)}</dd></div>` : ''}
      ${body.last_ok_at ? `<div><dt>Last good read</dt><dd>${timeHtml(body.last_ok_at)}</dd></div>` : ''}</dl>` : ''}
    ${body.searched?.length ? `<p>Searched: ${esc(body.searched.join(', '))}</p>` : ''}</div>` + provenanceHtml(body);
  if (body.kind === 'decision' && body.trace && ['ok', 'stale'].includes(body.status)) html += decisionHtml(body);
  else {
    if (body.kind === 'order' && body.trace) {
      const t = body.trace;
      html += sectionHtml('Decision trace', `${statusHtml(t.status)}${t.reason ? gapHtml(t.reason) : ''}
        ${t.failed_at ? `<dl class="ev-meta"><div><dt>Failed</dt><dd>${timeHtml(t.failed_at)}</dd></div></dl>` : ''}
        ${Array.isArray(t.decisions) && t.decisions.length ? `<ul class="ev-records">${t.decisions.map(id => `<li>${evidenceLink('decision', id, id)}</li>`).join('')}</ul>` : ''}`);
    }
    // The explicit trace status outranks the legacy fallback Rationale fact on failed trace reads.
    const facts = rows(body.facts).filter(f => !(body.kind === 'order' && ['failed', 'missing'].includes(body.trace?.status) && f.label === 'Rationale'));
    if (facts.length) html += sectionHtml('Recorded facts', factsHtml(facts));
  }
  return html + recordsHtml(body);
}

// Native disclosures survive background refreshes only within the same page/record context.
export function disclosureContext(ui) {
  if (ui.page === 'markets') return {kind: 'market', key: JSON.stringify([ui.page, ui.id, ui.board, ui.open.markets])};
  if (ui.page === 'research') return {kind: 'research', key: JSON.stringify([ui.page, ui.open.research])};
  if (ui.page === 'execution') return {kind: 'execution', key: 'execution'};
  if (ui.page === 'system') return {kind: 'session', key: 'system'};
  if (ui.page === 'pnl') return {kind: 'journal', key: JSON.stringify(['pnl', ui.id])};
  return null;
}
export function captureDisclosures(root, active, kind = 'market') {
  const nodes = [...root.querySelectorAll(`details[data-${kind}-disclosure]`)];
  const key = n => n.dataset[`${kind}Disclosure`];
  return {kind, open: new Map(nodes.map(n => [key(n), n.open])),
    focus: nodes.find(n => n.querySelector(':scope > summary') === active)?.dataset[`${kind}Disclosure`] || null};
}
export function restoreDisclosures(root, state) {
  if (!state) return;
  const kind = state.kind;
  for (const node of root.querySelectorAll(`details[data-${kind}-disclosure]`)) {
    const key = node.dataset[`${kind}Disclosure`];
    if (state.open.has(key)) node.open = state.open.get(key);
    if (state.focus === key) node.querySelector(':scope > summary')?.focus({preventScroll: true});
  }
}
