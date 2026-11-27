// Trader room v2: page markup as pure functions of (data, view state), so node tests can check every page.
// Charts are placeholders (`data-chart`) that v2.js mounts with Lightweight Charts after each render.
import * as M from './v2-model.js';
import {requestUrl} from './request.js';
import {panel, muted, nsLine, num, key, segmented, table, answer, statStrip, fold, folds, button, vcode} from './v2-ui.js';
import {metaNote} from './v2-research.js';
import {venuesPanel} from './v2-execution.js';
import {plain} from './terms.js';

const {esc, finite} = M;

// The page modules (ADR 0024): importers keep reading every page function from this file.
export {provenanceHtml, nev, nevLead, fx, panel, muted, failLine, nsLine, spark, table, answer, setHtml, patchPageSections, auditProofsHtml, fold, folds} from './v2-ui.js';
export {answerBlock, statStrip, delta, button, icon, kbd, segmented, sourceChips, followUps, commandRow} from './v2-ui.js';
export {INDEX_BAR_SYMBOLS, indexCard, indexStrip, marketHeadline, marketBookLine, regimeAxis, regimeHistoryNote, spreadLabels, regimeSentence, regimeChartSvg, regimeHistory, treasuryCurveSvg, cryptoMarketRibbon, cryptoBoard, eventsBoard, marketDetail, marketPricePanel, treasuryPanel, moverPair, marketNews, failedSourcesLine, moodAgreement, marketRegimeCard, marketState, marketInstrumentPanel, marketSectorRow, marketRegularMovers, marketsMoreContext, marketsPage} from './v2-markets.js';
export {bookImbalanceSvg, orderDepthLadderSvg, fillTimelineRibbon, ladder, decisionEntryPanel, executionPlanContext, executionStatus, BLOTTER_SHOWN, BLOTTER_FILTERS, blotterRows, blotterFilter, executionPage, renderExecution, venuesPanel, venuesLink, probesPanel, executionCockpitPanel, slippageRibbonSvg, latencyBarsSvg} from './v2-execution.js';
export {thesis, sleeveFilterValue, sleevesPanel, filterMenu, matrix, gateNote, killText, aiReviewLine, metaNote, forwardRecordFacts, forwardReferenceHtml, POSITION_LINKS, positionLinks, researchDecisionState, researchDecisionsHtml, researchPage, researchDecisionAttention, researchAIRecord, researchWorkspacePage, roadHtml, ratingsPanel, ratingsRecord, ratingsRows, ratingsFilterValue, ratingsAssetValue} from './v2-research.js';

// ---------------------------------------------------------------- side panels (on the Desk)
// Paper classes are the headline; demo exposure is a separate labelled amount.
export function exposurePanel(desk, ui = {}) {
  const book = desk?.book || {}, missed = (book.missing || []).map(M.code);
  let classes = Array.isArray(book.classes) ? book.classes : null;
  if (!classes && Array.isArray(book.exposure)) {
    const coins = new Set(M.marketInstruments(desk,null,{foldCrypto:false}).filter(r=>r.crypto).map(r=>r.symbol));
    const groups = new Map();
    for (const e of book.exposure) {
      const cls = e.asset_class || (coins.has(e.underlying) || ['BTC','ETH','SOL'].includes(e.underlying) ? 'Crypto' : e.underlying);
      const legs = Array.isArray(e.legs) ? e.legs.filter(l=>l.venue !== 'binance') : null;
      const sum = rows => rows.every(l=>finite(l.usd)) ? rows.reduce((n,l)=>n+l.usd,0) : null;
      const paper = M.has(e,'paper_usd') ? e.paper_usd : legs && !missed.includes('ALP') ? sum(legs.filter(l=>l.venue === 'alpaca')) : null;
      const demo = M.has(e,'demo_usd') ? e.demo_usd : legs && !missed.some(v=>v !== 'ALP') ? sum(legs.filter(l=>l.venue !== 'alpaca')) : null;
      const child = {underlying:e.underlying,paper_usd:paper,demo_usd:demo,lines_n:1};
      if (!groups.has(cls)) groups.set(cls,[]); groups.get(cls).push(child);
    }
    classes = [...groups].map(([asset_class,children])=>({asset_class,children,paper_usd:M.total(children,'paper_usd'),demo_usd:M.total(children,'demo_usd')}));
    for (const c of classes.filter(c=>c.asset_class === 'Crypto')) {
      const alts=c.children.filter(x=>!['BTC','ETH'].includes(x.underlying));
      if (alts.length > 1) c.children=[...c.children.filter(x=>!alts.includes(x)),{underlying:'ALTS',paper_usd:M.total(alts,'paper_usd'),demo_usd:M.total(alts,'demo_usd'),lines_n:alts.length}];
    }
  }
  if (!classes) return panel('Net exposure',nsLine(M.NS.exposure),{id:'exposure'});
  classes = classes.slice().sort((a,b)=>(finite(b.paper_usd)?Math.abs(b.paper_usd):-1)-(finite(a.paper_usd)?Math.abs(a.paper_usd):-1));
  const row = c => {
    const name=c.asset_class, children=c.children || [];
    const open=ui.expoOpen === name || ui.id === M.exposureId(name) || children.some(x=>ui.id===M.exposureId(x.underlying));
    return `<li class="x${open ? ' open' : ''}" id="${esc(M.exposureId(name))}" data-expo-line="${esc(name)}" aria-expanded="${open}"><span class="nm">${esc(name)}${children.length ? ' ▸' : ''}</span><span class="legs">paper</span><b class="n">${M.skUsd(c.paper_usd)}</b></li>${open ? children.map(ch=>`<li class="sub" id="${esc(M.exposureId(ch.underlying))}"><span class="nm">${esc(ch.underlying === 'ALTS' ? 'Alts' : ch.underlying)}${ch.lines_n > 1 ? ` · ${ch.lines_n}` : ''}</span><span></span><b class="n">${M.skUsd(ch.paper_usd)}</b></li>`).join('') : ''}`;
  };
  const demo = M.has(book,'demo_usd') ? book.demo_usd : Array.isArray(book.classes) || missed.some(v=>v !== 'ALP') ? null : M.total(classes,'demo_usd');
  const line = `<li class="exposure-demo"><span class="nm">Demo</span><span class="legs">not counted in results</span><b class="n">${M.skUsd(demo)}</b></li>`;
  const paperUnread = missed.includes('ALP') || desk?.accounts?.alpaca_strategy?.status === 'failed' || desk?.accounts?.alpaca_strategy?.error;
  const paper = classes.length ? `<ul class="lines">${classes.slice(0,9).map(row).join('')}</ul>${classes.length>9 ? `<details><summary>${classes.length-9} other classes</summary><ul class="lines">${classes.slice(9).map(row).join('')}</ul></details>` : ''}` : muted(paperUnread ? 'Paper exposure unavailable.' : 'No paper exposure in served read.');
  const body = `${paper}<ul class="lines">${line}</ul>`;
  return panel('Net exposure', `${missed.length ? `<p class="v-empty ns">incomplete: ${esc(missed.join(', '))} read failed; affected exposure unavailable</p>` : ''}${body}`, {tag:'paper by class',fixture:M.isFixture(book),id:'exposure'});
}
export function equityPanel(desk, pulse, ui) {
  const accts = M.accountChips(desk, pulse).filter(c => !c.error && M.EQ_ACCOUNTS.includes(c.venue)), missing = M.missingAccounts(desk);
  const range = M.eqRangesFor(ui.account).some(r => r[0] === ui.range) ? ui.range : M.eqDefault(ui.account);
  const cap = M.equityCaption(ui.equity, ui.account, range);
  const ranges = segmented('eqrange', M.eqRangesFor(ui.account).map(([v, l]) => [v, l]), range, {size: 'sm', label: 'Equity range'});
  const rr = range === '1D' ? null : M.rangeReturn(ui.equity);
  const rrPart = (label, p, own = false) => `${esc(label)} ${p.value === null ? '<span class="muted">—</span>' : `<b class="${own ? esc(M.tone(p.value)) : ''}">${esc(M.sPct(p.value, 1))}</b>`}`;
  const header = rr ? `<p class="eq-return" data-eq-return tabindex="0" data-tip="${esc(rr.title)}">${[rrPart(ui.account === 'total' ? 'Total return' : 'Return', rr.own, true), rrPart('SPY', rr.spy), rrPart('T-bills', rr.bills)].join(' · ')}${rr.since && range === 'ALL' ? ` · since ${esc(M.shortDay(rr.since))}` : ''}</p>` : '';
  const caption = cap ? `<div class="eq-caption" data-eq-caption>${cap.empty ? `<p class="v-empty">${esc(cap.empty)}</p>` : cap.lines.map((l, i) => `<p class="${i ? 'muted' : ''}">${esc(l)}</p>`).join('')}</div>` : '';
  return panel('Equity', `<div class="eq-ctl">${ranges}</div>${header}<div class="chart ch-eq" data-chart="equity" data-venue="${esc(ui.account)}" data-range="${esc(range)}" data-state="${ui.equity == null ? 'loading' : ui.equity.error ? 'error' : 'read'}"></div>${caption}${missing.length && !ui.quiet ? nsLine(...missing.map(M.NS.account)) : ''}`,
    {tools: segmented('account', [...accts.map(c => [c.venue, ui.quiet ? M.venueName(c.venue) : c.code]), ['total', 'Total']], ui.account, {size: 'sm', label: 'Account'}), id: 'equity', mn: 'EQ', asof: ui.asof ? `as of ${ui.asof}` : ''});
}


// ---------------------------------------------------------------- 6 System
// The decision journal (`journal` in /api/system, lab/desk/journal.py): one dated line per user decision, code rule, kill
// and release, newest first, with its evidence link and its record in the terminal. Details are in the line's title.
// Decisions, kills and rules lead with the newest release beside them (the newest JOURNAL_SHOWN, in date order); older
// releases and the rest open under a native <details> (no script, no unconnected button).
export const JOURNAL_SHOWN = 6;
export function journalPanel(system, now = M.NOW()) {
  const j = M.journalLines(system);
  if (!j) return panel('Decision log', nsLine('journal'), {cls: 'wide', id: 'journal'});
  const when = at => !at ? 'no time' : String(at).length === 10 ? M.dayIL(at) : `${M.dayIL(at)} ${M.hmIL(at)}`;
  // A short entry ("26 PRs") stays on its date row on a phone instead of taking a second line.
  const line = l => `<li${String(l.text || '').length <= 24 ? ' class="short"' : ''}><span class="t" title="${esc(l.at ? `${l.at}${l.source ? ' · ' + l.source : ''}` : l.reason || '')}">${esc(when(l.at))}</span>`
    + `<b class="st ${l.cls}">${esc(plain(l.label))}</b>${l.status && l.status !== 'ok' ? `<b class="st st-warn" title="${esc(l.reason || '')}">${esc(M.META_STATUS[l.status] || l.status)}</b>` : ''}`
    + `<span class="ev" title="${esc(l.detail || l.text)}">${esc(plain(l.text))}</span>${l.count > 1 ? `<b class="st" title="Seen ${l.count} times since ${esc(when(l.since))}">×${l.count}</b>` : ''}`
    + `${l.route ? `<a href="${esc(l.route)}">record</a>` : ''}${l.link ? `<a href="${esc(l.link)}" target="_blank" rel="noopener" title="${esc(l.source || l.link)}">evidence ↗</a>` : ''}</li>`;
  const {material, minor} = M.journalSplit(j.lines);
  const head = material.slice(0, JOURNAL_SHOWN), rest = material.slice(JOURNAL_SHOWN);
  const fails = j.failed.map(f => `<p class="v-empty warn-line">journal ${esc(f.part)} failed: ${esc(M.clip(f.reason, 140))}</p>`).join('');
  const hidden = minor.length ? `<details class="sys-more"><summary class="muted">${minor.length} minor hidden — show</summary><ul class="lines">${minor.map(line).join('')}</ul></details>` : '';
  const body = fails + (j.lines.length ? (head.length ? `<ul class="lines">${head.map(line).join('')}</ul>` : muted('Nothing material recorded.'))
    + (rest.length ? `<details class="sys-more"><summary class="muted">${rest.length} older entr${rest.length === 1 ? 'y' : 'ies'}</summary><ul class="lines">${rest.map(line).join('')}</ul></details>` : '') + hidden
    : muted('No decisions, loss limits or releases recorded.')) + metaNote('journal', j.meta, now);
  return panel('Decision log', body, {tag: `${material.length}`, cls: 'wide', id: 'journal'});
}

// `errors`: M.recentErrors(...) over the pulse, the desk and the activity page (null while none has loaded).
// Reconciliation of the strategy paper account (`reconciliation` and `reconciliation_day` in /api/system, docs/product/ui-spec.md):
// evidence, not an account dashboard. One line per window, the last settled day first (the window that can reach
// complete); a residual only when the total is complete, otherwise the sources that are not. Reasons sit in a disclosure.
const RECON_SOURCES = {opening: 'opening snapshot', closing: 'closing snapshot', fills: 'fills', fees: 'fees', orders: 'order census',
  activities: 'activity stream', allocations: 'strategy allocations'};
export function reconciliationLine(label, r) {
  if (!r) return null;
  if (r.error) return {label, status: 'unavailable', text: `unavailable: ${M.clip(String(r.error), 90)}`, warn: true, open: []};
  const c = r.cash || {}, o = r.orders || {}, trades = c.lines?.trades;
  const open = Object.entries(r.sources || {}).filter(([, v]) => v?.status !== 'complete').map(([k, v]) => ({name: RECON_SOURCES[k] || k, status: v?.status || 'unknown', reason: v?.reason || ''}));
  const residual = c.status === 'complete' && finite(c.residual) ? (c.balanced ? 'balanced' : `residual ${M.sUsd(c.residual)}`) : null;
  // What holds the cash total back is in its reason ("fees:partial; fills:partial"); sleeve allocations never enter it.
  const blockers = String(c.reason || '').split(';').map(x => x.trim().split(':')[0]).filter(k => k && k !== 'allocations').map(k => RECON_SOURCES[k] || k);
  const parts = [finite(c.opening) && finite(c.closing) ? `cash ${M.usd(c.opening)} → ${M.usd(c.closing)}` : 'cash unavailable',
    finite(trades?.n) ? M.plural(trades.n, 'trade') : null,
    finite(o.total) ? `${M.num(o.reconciled ?? 0, 0)} of ${M.num(o.total, 0)} orders matched` : null,
    residual || (blockers.length ? `no residual yet: ${blockers.length > 1 ? `${blockers.slice(0, -1).join(', ')} and ${blockers.at(-1)}` : blockers[0]} incomplete` : null)].filter(Boolean);
  const at = r.window ? `${M.dayIL(r.window.start)} ${M.hmIL(r.window.start)} → ${M.dayIL(r.window.end)} ${M.hmIL(r.window.end)} IL` : '';
  return {label, status: r.status || 'unknown', text: parts.join(' · '), at, warn: residual != null && !c.balanced, ok: c.balanced === true, open};
}
export function reconciliationVerdict(system) {
  const r = system?.reconciliation_day || system?.reconciliation;
  if (!r) return {verdict: 'UNKNOWN', gap: 'unavailable', pass: false, fail: false};
  if (r.error) return {verdict: 'FAIL', gap: 'error', pass: false, fail: true, detail: String(r.error)};
  const c = r.cash || {};
  if (c.status === 'complete') {
    if (c.balanced || (finite(c.residual) && Math.abs(c.residual) < 0.005)) {
      return {verdict: 'PASS', gap: '$0.00', pass: true, fail: false};
    }
    const gapStr = finite(c.residual) ? M.sUsd(c.residual) : 'unbalanced';
    return {verdict: 'FAIL', gap: gapStr, pass: false, fail: true};
  }
  if (finite(c.residual) && Math.abs(c.residual) >= 0.005) {
    return {verdict: 'FAIL', gap: M.sUsd(c.residual), pass: false, fail: true};
  }
  return {verdict: 'PENDING', gap: 'pending complete sources', pass: false, fail: false};
}
export function reconciliationPanel(system) {
  const lines = [reconciliationLine('Last settled day', system?.reconciliation_day), reconciliationLine('Today so far', system?.reconciliation)].filter(Boolean);
  if (!lines.length) return '';
  const v = reconciliationVerdict(system);
  const vClass = v.pass ? 'st-pass' : v.fail ? 'st-bad' : 'st-warn';
  const intro = `<div class="recon-head"><p class="recon-intro">Reconciliation compares the bot's own record of trades and cash with what the broker reports; a gap means the desk's figures cannot be trusted (<a href="https://github.com/example-owner/polymarket-research-desk/issues/372" target="_blank" rel="noopener">#372</a>).</p>`
    + `<p class="recon-status"><b class="st ${vClass}">${esc(v.verdict)}</b> Gap: <b>${esc(v.gap)}</b></p></div>`;
  const row = l => `<li><b class="st ${l.ok ? 'st-pass' : l.status === 'complete' ? '' : 'st-warn'}">${esc(String(l.status).toUpperCase())}</b><span class="ev${l.warn ? ' warn' : ''}"${l.at ? ` title="${esc(l.at)}"` : ''}><b>${esc(l.label)}</b> · ${esc(plain(l.text))}</span></li>`;
  const why = lines.filter(l => l.open.length).map(l => `<p><b>${esc(l.label)}</b></p><ul class="lines">${l.open.map(s => `<li><b class="st">${esc(String(s.status).toUpperCase())}</b><span class="ev"${s.reason ? ` title="${esc(s.reason)}"` : ''}>${esc(plain(s.name))}${s.reason ? `: ${esc(plain(M.isoTimes(s.reason)))}` : ''}</span></li>`).join('')}</ul>`).join('');
  return panel('Reconciliation', `${intro}<ul class="lines">${lines.map(row).join('')}</ul>${why ? `<details><summary class="muted">Why not complete</summary>${why}</details>` : ''}<p class="v-empty">Strategy paper account, broker records against the bot's ledger. A residual is shown only when every source is complete.</p>`, {mn: 'REC', cls: 'wide', id: 'reconciliation'});
}
// One muted line under the sources table (docs/product/ui-spec.md "Export"): plain links to /api/export, which answers each as
// a CSV attachment of the same rows /api/list serves.
export const EXPORT_KINDS = [['fills', 'fills'], ['orders', 'orders'], ['positions', 'positions'], ['trades', 'closed trades']];
const EXPORT_LINE = `<p class="muted export-line" id="export">Download CSV: ${EXPORT_KINDS.map(([k, label]) => `<a href="/api/export?kind=${k}" download>${label}</a>`).join(' · ')}</p>`;

// The System page's first screen (UI_SPEC "System"): one plain sentence, five figures, what needs attention, the venues.
// Everything comes from /api/system, the errors read, the desk (venues, bot heartbeat) and /healthz (the live commit). A
// figure whose source is missing shows a dash and why. The owner is needed only for real money, credentials, paid plans or
// removing a safety rule (AGENTS.md); every other row says what the desk does about it.
const sysIL = at => Number.isFinite(Date.parse(at)) ? `${M.hmIL(at)} IL` : '';
const degradedFeeds = (system, now) => (M.healthServed(system) ? system.marketdata.health : []).filter(f => f.expected !== false
  && (f.blocked || !f.last_quote_at || !Number.isFinite(Date.parse(f.last_quote_at)) || now - Date.parse(f.last_quote_at) > 120000 || f.errors_1h > 2));
const BEAT_LIVE_S = 300;
// The four venues the owner watches; their read counts and latency come from /api/system venues (M.venueReads).
const WATCHED_VENUES = ['alpaca', 'okx', 'bybit', 'kalshi'];
const label = r => M.jobInfo(r)?.[0] || String(r.name).split(/ (?=\()/)[0];
const feedRowOf = (f, now) => {
  const quiet = f.expected === false || !f.blocked && f.last_quote_at && (now - Date.parse(f.last_quote_at)) / 1000 <= 120 && !(f.errors_1h > 2);
  return {kind: 'feed', name: `${M.venueName(f.venue)} prices`, expected: f.expected === false ? 'not polled' : 'a quote within 2 min', src: {error: f.blocked ? `${f.blocked}${f.error ? ' · ' + f.error : ''}` : f.error || ''},
    lastAt: f.last_quote_at || null, nextAt: null, tone: quiet ? 'ok' : 'warn', status: quiet ? 'fresh' : 'feed', feed: f,
    reason: f.expected === false ? (f.note || 'outside this snapshot') : quiet ? '' : f.blocked ? 'Blocked by the exchange' : !f.last_quote_at ? (f.error || 'No quote yet')
      : `${f.errors_1h > 2 ? `${f.errors_1h} failed requests in 1 h` : 'Last quote is late'}`};
};
const feedMeaning = r => r.feed?.blocked ? {text: 'The exchange blocks our server\'s region. Nothing to do on our side.', owner: false} : r.tone === 'ok' ? {text: '', owner: false}
  : {text: 'The feed is quiet. It recovers on its own when the exchange answers.', owner: false};
const meaningOf = r => r.kind === 'feed' ? feedMeaning(r) : M.rowMeaning(r);
// What the desk can say about itself: every fact the sentence, the takeaways and the figures read, computed once.
export function systemFacts(system, rows, errors, desk, now = M.NOW()) {
  const feeds = M.healthServed(system) ? system.marketdata.health : null, feedRows = (feeds || []).map(f => feedRowOf(f, now));
  const health = [...rows, ...feedRows], attention = health.filter(r => r.tone !== 'ok');
  const jobs = rows.filter(r => r.kind === 'job'), failing = jobs.filter(r => r.tone === 'bad'), idle = jobs.filter(r => r.status === 'disabled'), warming = jobs.filter(r => ['missing', 'restored'].includes(r.status)), late = jobs.filter(r => r.tone === 'warn' && !idle.includes(r) && !warming.includes(r));
  const beat = desk?.bot?.heartbeat, age = Number.isFinite(Date.parse(beat)) ? (now - Date.parse(beat)) / 1000 : null;
  const served = M.venuesServed(desk), byId = Object.fromEntries((served ? desk.venues : []).map(v => [v.id, v]));
  const venues = WATCHED_VENUES.filter(id => byId[id]).map(id => {
    const v = byId[id], feed = (feeds || []).find(f => f.venue === id), trouble = M.venueReads(system, id);
    const cred = v.connected === false || v.keys === false, blocked = !!feed?.blocked;
    const tone = cred ? 'bad' : blocked || v.readiness?.error || trouble.errors || (feed && degradedFeeds({marketdata: {health: [feed]}}, now).length) ? 'warn' : 'ok';
    return {id, name: v.name || M.venueName(id), env: v.env, connected: v.connected, why: v.connected_why || null, keys: v.keys, cred, tone, feed, trouble, stage: v.readiness?.stage, error: v.readiness?.error};
  });
  const owner = [...attention.filter(r => meaningOf(r).owner).map(r => `${label(r)} needs a new key`), ...venues.filter(v => v.cred).map(v => `${v.name} ${v.keys === false ? 'has no keys' : 'is disconnected'}`)];
  const rec = reconciliationVerdict(system);
  const timeouts = venues.filter(v => v.trouble.timeouts).sort((a, b) => b.trouble.timeouts - a.trouble.timeouts);
  const sourcesBad = rows.filter(r => r.kind !== 'job' && r.tone === 'bad'), sourcesLate = rows.filter(r => r.kind !== 'job' && r.tone === 'warn' && r.status === 'stale');
  return {rows, health, attention, jobs, failing, sourcesBad, sourcesLate, late, idle, warming, feeds, feedRows, venues, owner: [...new Set(owner)], rec, age, live: age == null ? null : age <= BEAT_LIVE_S, timeouts,
    now, errorsN: errors == null ? null : errors.n, errorsLoaded: errors != null, unreviewed: (errors?.lines || []).filter(l => !l.reviewed).length};
}
// The one sentence. Never claims more than the records back: "trading" needs a fresh bot heartbeat.
export function systemVerdict(f) {
  if (f.owner.length) return {headline: `Needs you: ${f.owner[0]}${f.owner.length > 1 ? `, and ${f.owner.length - 1} more` : ''}.`, tone: 'down'};
  const quiet = f.feedRows.filter(r => r.tone !== 'ok').length;
  const problems = [
    f.failing.length ? `${f.failing.length === 1 ? '1 job is' : `${f.failing.length} jobs are`} failing` : '',
    f.sourcesBad.length ? `${M.plural(f.sourcesBad.length, 'data source')} stale or failing` : '',
    f.sourcesLate.length ? `${M.plural(f.sourcesLate.length, 'data source')} past ${f.sourcesLate.length === 1 ? 'its' : 'their'} limit` : '',
    f.late.length ? `${M.plural(f.late.length, 'job')} running late` : '',
    f.idle.length ? `${M.plural(f.idle.length, 'job')} switched off` : '',
    f.warming.length ? `${M.plural(f.warming.length, 'job')} warming up after the restart` : '',
    ...f.timeouts.slice(0, 2).map(v => `${v.name} timed out ${M.plural(v.trouble.timeouts, 'time')}`),
    f.rec.fail ? 'the books do not match the broker' : '',
    quiet ? `${quiet} price feed${quiet === 1 ? '' : 's'} quiet` : '',
  ].filter(Boolean);
  if (f.live === false) return {headline: `The bot has not checked in for ${M.durText(f.age, f.now)}, so it may not be trading${problems.length ? `; also ${problems[0]}` : ''}.`, tone: 'down'};
  if (!problems.length && f.errorsN === 0 && f.jobs.length) return {headline: `Healthy${f.live ? ' and trading' : ''}. All ${f.jobs.length} jobs are on time and nothing needs you.`, tone: ''};
  if (!problems.length) return {headline: `${f.live ? 'Trading' : 'Healthy'}${f.errorsN ? `, with ${M.plural(f.errorsN, 'error')} logged in 24 h${f.unreviewed ? `, ${M.plural(f.unreviewed, 'kind')} unreviewed` : ''}` : ''}. Nothing needs you${f.errorsLoaded ? '' : '; errors are still loading'}.`, tone: f.errorsN ? 'warn' : ''};
  const unreviewed = f.unreviewed ? [`${M.plural(f.unreviewed, 'error kind')} unreviewed`] : [];
  return {headline: `${f.live ? 'Trading' : 'Running'}, but ${[...problems, ...unreviewed].slice(0, 3).join(', ')}. ${f.failing.length || f.sourcesBad.length || f.late.length || f.timeouts.length || quiet ? 'The desk retries on its own; nothing' : 'Nothing'} needs you.`, tone: 'warn'};
}
export function systemAnswerBlock(system, rows, errors, now = M.NOW(), desk = null) {
  const f = systemFacts(system, rows, errors, desk, now), {headline} = systemVerdict(f), stamp = sysIL(system?.at);
  const takeaways = [
    f.owner.length ? {text: `You are needed for: ${f.owner.join('; ')}.`, tone: 'down', href: '#system/health', cites: [1]} : null,
    f.timeouts[0] ? {text: `${f.timeouts[0].name}: ${M.plural(f.timeouts[0].trouble.timeouts, 'timeout')} in 24 h, counted from its reads. The next run tries again.`, tone: 'warn', href: '#system/venues', cites: [2]} : null,
    f.rec.fail ? {text: `Books and broker differ by ${f.rec.gap}. The reconciliation is flagged; trading rules are unchanged.`, tone: 'down', href: '#system/reconciliation', cites: [3]} : null,
  ].filter(Boolean).slice(0, 3);
  return answer({headline, asof: stamp ? `as of ${stamp}` : '', asofTitle: system?.at ? `${M.dayIL(system.at)} ${stamp} · ${M.hmET(system.at)}` : '',
    stale: Number.isFinite(Date.parse(system?.at)) && now - Date.parse(system.at) > 300e3, takeaways,
    sources: [{label: 'Scheduler jobs, sources and feeds', href: '#system', asof: stamp}, {label: 'Error log, last 24 hours', href: '#system/errors'}, {label: 'Books against the broker (#372)', href: '#system/reconciliation'}],
    follow: [{label: 'Errors', href: '#system/errors'}, {label: 'Venues', href: '#system/venues'}, {label: 'Jobs', href: '#system/jobs'}]});
}
export function systemFigures(system, rows, errors, desk, now = M.NOW()) {
  const f = systemFacts(system, rows, errors, desk, now), stamp = sysIL(system?.at), {jobs, rec} = f;
  const beat = desk?.bot?.heartbeat, connected = f.venues.filter(v => v.connected === true).length;
  // The count says which venues are not connected and why (#2360): a venue no job reads (`connected_why`) is "not read",
  // not down, and only a failed connection warns.
  const notConnected = f.venues.filter(v => v.connected !== true).map(v => `${v.name} ${v.cred ? 'down' : v.why ? 'not read' : 'unknown'}`);
  const off = jobs.filter(r => r.tone !== 'ok'), critOff = off.filter(r => r.src?.critical === true).length;
  return [
    {key: 'jobs', label: 'Jobs on time', value: jobs.length ? `${jobs.length - off.length} / ${jobs.length}` : null, why: 'no jobs reported yet', warn: off.length > 0,
      basis: off.length ? `${off.length} need attention${critOff ? `, ${critOff} trading-critical` : ''}` : 'all on schedule', asof: stamp, src: 'job runs', href: '#system/jobs'},
    {key: 'errors', label: 'Errors, 24 h', value: errors == null ? null : String(errors.n), why: 'errors still loading', tone: errors?.n ? 'down' : '', warn: errors?.n > 0,
      basis: errors?.lines?.length ? `${M.plural(errors.lines.length, 'kind')}, repeats folded` : 'from the bot\'s error log', asof: sysIL(new Date(now).toISOString()), src: 'error log', href: '#system/errors'},
    {key: 'venues', label: 'Venues connected', value: f.venues.length ? `${connected} / ${f.venues.length}` : null, why: 'venues not served', warn: f.venues.some(v => v.cred),
      basis: notConnected.length ? notConnected.join(' · ') : 'all connected', asof: sysIL(desk?.at), src: 'venue records', title: f.venues.filter(v => v.why).map(v => `${v.name}: ${v.why}`).join('\n'), href: '#system/venues'},
    {key: 'recon', label: 'Books match broker', value: rec.verdict === 'UNKNOWN' ? null : rec.verdict, why: 'no reconciliation in this payload', tone: rec.fail ? 'down' : rec.pass ? 'up' : '', warn: rec.verdict === 'PENDING',
      basis: rec.verdict === 'PENDING' ? 'sources incomplete' : `gap ${rec.gap}`, asof: stamp, src: 'reconciliation', href: '#system/reconciliation'},
    {key: 'heartbeat', label: 'Bot last seen', value: f.age == null ? null : M.ago(beat, now), why: 'no bot heartbeat in the desk read', warn: f.age != null && f.age > BEAT_LIVE_S, tone: f.age != null && f.age > BEAT_LIVE_S ? 'down' : '',
      basis: 'the trading loop', asof: f.age == null ? '' : sysIL(beat), src: 'bot heartbeat'},
  ];
}
const needsCell = r => meaningOf(r).owner ? '<b class="st st-bad">Yes</b>' : '<span class="muted-2">No</span>';
// A plain state word for a row: ok, late or failing, never a status code.
const stateWord = r => r.tone === 'ok' ? '<b class="st st-pass">ok</b>' : r.tone === 'bad' ? `<b class="st st-bad">${r.status === 'stale' ? 'stopped' : 'failing'}</b>` : `<b class="st st-warn">${r.status === 'fallback' ? 'fallback' : r.status === 'disabled' ? 'off' : 'late'}</b>`;
const lastRun = (r, now) => r.restoredOnly ? `restored ${esc(M.ago(r.src.restored.ok_at, now))}` : r.lastAt ? `${esc(M.ago(r.lastAt, now))}` : '—';
const nextRun = (r, now) => r.lateS ? `<span class="${r.tone === 'bad' ? 'down' : 'warn'}">late ${esc(M.age(new Date(now - r.lateS * 1000).toISOString(), now))}</span>` : r.nextAt ? esc(M.until(r.nextAt, now)) : '—';
const nameCell = r => { const info = M.jobInfo(r); return `<span class="sys-nm">${esc(label(r))}</span>${info ? `<small class="muted-2 sys-does">${esc(info[1])}</small>` : ''}`; };
// Venues: connected, how long its reads took and how many failed or timed out (M.venueReads). A timeout is shown as it is:
// a count with its window, never "healthy" because the last read happened to succeed; unserved counts are a dash, never 0.
const readMs = ms => finite(ms) ? (ms < 1000 ? `${M.num(ms, 0)} ms` : `${M.num(ms / 1000, 1)} s`) : '—';
const BASIS_WORDS = {job: 'one read is one scheduled run of the venue\'s job', request: 'one read is one call to the venue'};
export function venueSummary(f, {now = M.NOW()} = {}) {
  const cols = [
    {h: 'Venue', p: 1, cls: 'c-name', cell: v => `${vcode(v.id)}<span class="nm">${esc(v.name)}</span> <small class="muted-2">${esc(v.env || '')}</small>`},
    {h: 'Connected', p: 1, cell: v => v.cred ? `<b class="st st-bad">${v.keys === false ? 'no keys' : 'no'}</b>` : v.connected === true ? '<b class="st st-pass">yes</b>' : v.why ? `<span class="muted-2" title="${esc(v.why)}">not read</span>` : '<span class="muted-2" title="The desk read did not say">unknown</span>'},
    {h: 'Read time, 1 h', p: 2, n: 1, title: 'Median and 95th percentile of the last hour\'s reads of this venue', cell: v => finite(v.trouble.p50) ? `${readMs(v.trouble.p50)} <small class="muted-2">p95 ${readMs(v.trouble.p95)}</small>` : '—'},
    {h: 'Last price', p: 2, n: 1, cell: v => v.feed?.last_quote_at ? `${esc(M.ago(v.feed.last_quote_at, now))}` : v.feed?.expected === false ? '<span class="muted-2" title="Priced by the Kalshi scanners, not the cross-venue feed">scanners</span>' : '—'},
    {h: 'Timeouts, 24 h', p: 1, n: 1, title: 'Reads of this venue that timed out in the last 24 hours', cell: v => !v.trouble.served ? '—' : v.trouble.timeouts ? `<span class="warn">${v.trouble.timeouts}</span>` : '0'},
    {h: 'Other errors', p: 2, n: 1, cell: v => !v.trouble.served ? '—' : v.trouble.errors - v.trouble.timeouts ? `<span class="warn">${v.trouble.errors - v.trouble.timeouts}</span>` : '0'},
    {h: 'What it means', p: 1, cls: 'c-why', cell: v => v.cred ? `<span class="down">${v.keys === false ? 'No API keys are set.' : 'The account is disconnected.'} Needs you.</span>`
      : v.feed?.blocked ? `<span class="warn">Price feed blocked: ${esc(v.feed.blocked)}. Nothing to do.</span>`
      : v.trouble.timeouts ? '<span class="warn">Slow to answer. Each run tries again; nothing needs you.</span>'
      : v.trouble.errors ? '<span class="warn">Some calls failed. Each run tries again.</span>' : v.why && v.connected == null ? `<span class="muted-2">${esc(M.sentenceCase(v.why))}.</span>` : '<span class="muted-2">Working.</span>'},
  ];
  return table(cols, f.venues, {id: 'venue-summary', empty: 'No venues.'});
}
// resources.process (split.process_view) or /healthz process: the mode, and in split mode the web restarts since the supervisor started.
const PROCESS_MODE = {split: 'Trader and web run apart', single: 'One process runs trader and web', web: 'Web process alone', trader: 'Trader process alone'};
const processLine = (proc, mode) => {
  const m = proc?.mode || mode;
  if (!PROCESS_MODE[m]) return ['<span class="muted-2">unknown</span>', 'not in this read'];
  if (m !== 'split' || !proc) return [esc(PROCESS_MODE[m]), ''];
  if (!finite(proc.restarts)) return [esc(PROCESS_MODE[m]), `restart count not read: ${proc.error || 'no record'}`];
  const last = proc.last_restart_at ? `, last ${M.dayIL(proc.last_restart_at)} ${M.hmIL(proc.last_restart_at)} IL (exit ${proc.last_exit_code})` : '';
  return [esc(PROCESS_MODE[m]), `web restarted ${proc.restarts} time${proc.restarts === 1 ? '' : 's'} since the supervisor started${last}`];
};
const venueCaption = venues => {
  const served = venues.find(v => v.trouble.served);
  if (!served) return 'Read counts and times are not in this read of /api/system.';
  const basis = [...new Set(venues.map(v => v.trouble.basis).filter(Boolean))].map(b => BASIS_WORDS[b] || b).join('; ');
  const asOf = served.trouble.asOf ? ` As of ${sysIL(served.trouble.asOf)}.` : '';
  return `Timeouts and errors count the last 24 hours of reads${basis ? ` (${basis})` : ''}; read time is the last hour's median and 95th percentile.${asOf}`;
};
const resourceLines = (res, health, now) => {
  const li = (nm, val, note = '') => `<li><span class="nm sys-key">${esc(nm)}</span><span class="legs">${val}${note ? ` <small class="muted-2">${esc(note)}</small>` : ''}</span></li>`;
  const up = finite(res?.uptime_hours) ? res.uptime_hours : null, since = up == null ? null : new Date(now - up * 3600e3).toISOString();
  const commit = health?.source && health.source !== 'local' ? `<a href="https://github.com/example-owner/polymarket-research-desk/commit/${esc(health.source)}" target="_blank" rel="noopener"><code>${esc(health.source)}</code></a>` : health?.source ? '<code>local</code>' : null;
  return `<ul class="lines sys-machine" id="machine">`
    + li('Live commit', commit || '<span class="muted-2">not read yet</span>', health?.env ? `${health.env} environment` : '')
    + li('Running since', since ? `${esc(M.dayIL(since))} ${esc(M.hmIL(since))} IL, ${up < 1 ? `${M.num(up * 60, 0)} min` : `${M.num(up, 1)} h`} ago` : '<span class="muted-2">not served</span>', 'a deploy or a crash restarts it')
    + li('Process mode', ...processLine(res?.process, health?.process))
    + li('Memory', finite(res?.rss_mb) ? `${M.num(res.rss_mb, 0)} MB now in the process that answers` : '<span class="muted-2">not served</span>', finite(res?.peak_rss_mb) ? `peak ${M.num(res.peak_rss_mb, 0)} MB` : '')
    + (finite(res?.process?.trader?.rss_mb) ? li('Trader memory', `${M.num(res.process.trader.rss_mb, 0)} MB in the trader process`, finite(res.process.trader.peak_rss_mb) ? `peak ${M.num(res.process.trader.peak_rss_mb, 0)} MB` : '') : '')
    + li('Processor', finite(res?.cpu_share) ? `${M.num(res.cpu_share * 100, 0)}% of one core, averaged` : '<span class="muted-2">not served</span>')
    + li('Disk', finite(res?.disk?.used_pct) ? `${M.num(res.disk.used_pct, 0)}% used` : '<span class="muted-2">not served</span>', finite(res?.disk?.free_mb) ? `${M.num(res.disk.free_mb / 1024, 1)} GB free` : '')
    + '</ul>';
};
export function systemPage(system, now = M.NOW(), errors = null, {desk = null, open = null, homes = '', health = null} = {}) {
  const rows = M.freshnessRows(system, now), f = systemFacts(system, rows, errors, desk, now);
  const tc = r => r.tone === 'bad' ? 'down' : r.tone === 'warn' ? 'warn' : 'muted-2';
  // Watching: the jobs split by the served `critical` flag (trading-critical first), worst row first in each group, every late or
  // failing row tinted with what it means and whether it needs the owner. Sources and price feeds that are not on time follow
  // in their own table (all of them stay under Data sources).
  const whyCell = r => { const m = meaningOf(r); return `<span class="${tc(r)}"${r.src.error && r.src.error !== r.reason ? ` tabindex="0" data-tip="${esc(r.src.error)}"` : ''}>${esc(r.reason)}</span>${m.text ? `<small class="muted-2 sys-does">${esc(m.text)}</small>` : ''}`; };
  const acols = [
    {h: 'What', p: 1, cls: 'c-name', cell: nameCell},
    {h: 'Last run', p: 1, n: 1, cls: 'c-last', cell: r => lastRun(r, now)},
    {h: 'What it means', p: 1, cls: 'c-why', cell: whyCell},
    {h: 'Needs you', p: 1, title: 'Only real money, credentials, paid plans or removing a safety rule need you. The desk handles the rest.', cell: needsCell},
  ];
  const offCols = [
    {h: 'Job', p: 1, cls: 'c-name', cell: nameCell},
    {h: 'Last run', p: 1, n: 1, cls: 'c-last', cell: r => lastRun(r, now)},
    {h: 'State', p: 1, cell: stateWord},
    {h: 'Why', p: 1, cls: 'c-why', cell: r => `${meaningOf(r).owner ? '<b class="st st-bad">Needs you</b> ' : ''}${whyCell(r)}`},
  ];
  const onCols = [
    {h: 'Job', p: 1, cls: 'c-name', cell: nameCell},
    {h: 'Runs', p: 3, cell: r => `<span class="muted-2" title="${esc(r.src.cadence || '')}">${esc(r.expected)}</span>`},
    {h: 'Last run', p: 1, n: 1, cls: 'c-last', cell: r => lastRun(r, now)},
    {h: 'Next run', p: 3, n: 1, cell: r => nextRun(r, now)},
    {h: 'State', p: 1, cell: stateWord},
  ];
  // The late or failing jobs, then the on time ones behind one disclosure, each under the same group headers.
  const split = M.jobSplit(f.jobs), jobsOff = f.jobs.filter(r => r.tone !== 'ok'), jobsOn = f.jobs.filter(r => r.tone === 'ok');
  const groupHead = g => g.key === 'unclassified' ? `<span title="This read does not say whether the job is trading-critical">${esc(g.title)}</span>` : esc(g.title);
  const offGroups = split.map(g => { const off = g.rows.filter(r => r.tone !== 'ok'); return {html: groupHead(g), note: off.length ? `${off.length} need${off.length === 1 ? 's' : ''} attention` : 'ok', rows: off}; });
  const onGroups = split.map(g => ({html: groupHead(g), rows: g.rows.filter(r => r.tone === 'ok')})).filter(g => g.rows.length);
  const tone = r => r.tone === 'ok' ? '' : `data-tone="${r.tone}"`;
  const jobsBody = (jobsOff.length ? table(offCols, jobsOff, {id: 'freshness', cls: 'sys-jobs', groups: offGroups, rowAttrs: tone}) : '')
    + (jobsOn.length ? `<details class="dk-more" data-session-disclosure="system-jobs-on-time"><summary>${jobsOn.length} on time</summary>${table(onCols, jobsOn, {id: 'freshness-ok', cls: 'sys-jobs', groups: onGroups})}</details>` : '');
  const feedOff = [...rows.filter(r => r.kind !== 'job'), ...f.feedRows].filter(r => r.tone !== 'ok');
  const quietNote = f.feeds ? '' : nsLine(M.NS.health);
  const allOk = !f.attention.length ? `<p class="fresh-ok">${esc(M.onTimeText(rows) || 'Nothing is late')}${f.feeds ? `; ${M.plural(f.feeds.length, 'price feed')} quoting.` : ''}</p>` : '';
  const attBody = !f.health.length ? muted(f.feeds ? 'No jobs, sources or feeds reported yet.' : 'No jobs or sources reported yet.')
    : allOk + (f.jobs.length ? `<div id="jobs">${jobsBody}</div>` : muted('No jobs reported yet.'))
      + (feedOff.length ? `<h3 class="sys-sub">Data sources and price feeds</h3>${table(acols, feedOff, {id: 'health-table', rowAttrs: tone})}` : '') + quietNote;
  // Data sources: what is not a scheduled job (FRED series, the leaderboard, the AI routines) and every price feed.
  const srcRows = [...rows.filter(r => r.kind !== 'job'), ...f.feedRows];
  const scols = [
    {h: 'Source', p: 1, cls: 'c-name', cell: r => esc(label(r))},
    {h: 'Updated', p: 1, n: 1, cell: r => lastRun(r, now)},
    {h: 'State', p: 1, cell: r => r.tone === 'ok' ? '<b class="st st-pass">fresh</b>' : stateWord(r)},
    {h: 'Why', p: 1, cls: 'c-why', cell: r => r.reason ? `<span class="${tc(r)}">${esc(r.reason)}</span>${meaningOf(r).text ? `<small class="muted-2 sys-does">${esc(meaningOf(r).text)}</small>` : ''}` : '<span class="muted-2">within its limit</span>'},
  ];
  const srcBad = srcRows.filter(r => r.tone !== 'ok').length;
  const sourcesFold = srcRows.length ? table(scols, srcRows, {id: 'mainnet'}) : muted('No data sources reported yet.');
  // The bot's errors of the last 24 h, one line per kind (repeats folded with a count), newest first.
  const askButton = ctx => button('Ask', {variant: 'ghost', size: 'sm', href: requestUrl(ctx), attrs: 'data-req target="_blank" rel="noopener noreferrer"', title: 'Ask the agents about this: opens a pre-filled GitHub issue that you submit yourself (nothing is sent from here)'});
  const errLine = e => {
    const revBadge = e.reviewed
      ? (e.issue ? `<a class="st st-pass" href="https://github.com/example-owner/polymarket-research-desk/issues/${esc(e.issue)}" target="_blank" rel="noopener">#${esc(e.issue)} reviewed</a>` : '<b class="st st-pass">reviewed</b>')
      : (e.issue ? `<a class="st st-warn" href="https://github.com/example-owner/polymarket-research-desk/issues/${esc(e.issue)}" target="_blank" rel="noopener">#${esc(e.issue)} unreviewed</a>` : '<b class="st st-warn">unreviewed</b>');
    return `<li><span class="t" title="${esc(M.dayIL(e.at))} · ${esc(M.hmET(e.at))}">${esc(M.ago(e.at, now))}</span>${revBadge}<span class="ev" title="${esc(M.errText(e.text))}">${esc(M.sentenceCase(M.isoTimes(M.errText(e.text))))}</span>${e.count > 1 ? `<b class="st st-warn">×${e.count}</b>` : ''}`
      + `${askButton({page: 'System', row: 'error', values: [['message', e.text], ['last seen', `${M.dayIL(e.at)} ${M.hmIL(e.at)} IL`], ['count in 24 h', e.count]], at: system?.at || null})}</li>`;
  };
  const ERRORS_SHOWN = 5, shownErrors = errors?.lines.slice(0, ERRORS_SHOWN) || [], moreErrors = errors?.lines.slice(ERRORS_SHOWN) || [];
  const moreKinds = moreErrors.length + (errors?.more || 0);
  const errs = errors == null ? muted('Loading…') : errors.lines.length ? `<ul class="lines errs">${shownErrors.map(errLine).join('')}</ul>${moreKinds ? `<details class="dk-more" data-session-disclosure="system-errors-more"><summary>${M.plural(moreKinds, 'more kind')}</summary>${moreErrors.length ? `<ul class="lines errs">${moreErrors.map(errLine).join('')}</ul>` : ''}${errors.more ? `<p class="v-empty">${errors.more} further ${errors.more === 1 ? 'kind is' : 'kinds are'} in the activity record.</p>` : ''}</details>` : ''}` : muted('No errors in the last 24 hours.');
  // Venues: the plain summary is always on the page; the order, fill and fee table keeps its fold (Trades links to it).
  const venueFills = desk && M.venuesServed(desk) ? venuesPanel(desk, {open, feeds: f.feeds, now}).replace('id="venues"', 'id="venue-fills"') : '';
  const venuesBody = !desk ? muted('Venues not read yet.') : !f.venues.length ? (M.venuesServed(desk) ? muted('None of Alpaca, OKX, Bybit or Kalshi is in the desk read.') : nsLine(M.NS.venues))
    : `${venueSummary(f, {now})}<p class="cap">${esc(venueCaption(f.venues))}</p>`;
  const block = (name, html) => html.replace('<section ', `<section data-block="${name}" `), asof = system?.at ? `as of ${sysIL(system.at)}` : '';
  const connectedN = f.venues.filter(v => v.connected === true).length, timeouts = f.venues.reduce((n, v) => n + (v.trouble.timeouts || 0), 0);
  return systemAnswerBlock(system, rows, errors, now, desk)
    + `<section class="sys-stats" data-block="figures" aria-label="System figures">${statStrip(systemFigures(system, rows, errors, desk, now), {label: 'System figures'})}</section>`
    + `<div class="grid g-sys">${block('health', panel('Watching', attBody, {mn: 'JOB', asof, fixture: M.isFixture(system?.marketdata), tag: f.attention.length ? `${f.attention.length} of ${f.health.length} items` : '', id: 'health'}))}${block('errors', panel('Errors', errs, {mn: 'SYS', tag: errors?.lines.length ? `${errors.n} in 24 h` : '', id: 'errors'}))}</div>`
    + folds(
      fold('system-venues', 'Venues', `<div id="venues">${venuesBody}</div>`, {note: f.venues.length ? `${connectedN} of ${f.venues.length} connected${timeouts ? ` · ${M.plural(timeouts, 'timeout')}` : ''}` : '', open: f.venues.some(v => v.connected !== true && v.cred)}),
      fold('system-mainnet', 'Data sources', sourcesFold, {note: srcRows.length ? (srcBad ? `${srcBad} of ${srcRows.length} need attention` : `${srcRows.length} fresh`) : ''}),
      fold('system-machine', 'Processes and deploy', resourceLines(system?.resources, health, now), {note: health?.source ? `commit ${esc(health.source)}` : ''}),
      fold('system-reconciliation', 'Books against the broker', reconciliationPanel(system)),
      fold('system-venue-fills', 'Orders, fills and fees by venue', venueFills, {open: !!open}),
      fold('system-journal', 'Decision log', journalPanel(system, now)), homes)
    + EXPORT_LINE;
}

// One chip per key: "j / k  ↑ / ↓" reads as j or k, ↑ or ↓, never as one "k ↑" key.
// A lone "/" is the command bar key itself, not a separator.
export const helpKeys = keys => keys.split(/\s{2,}/).map(group => group.split(/\s+/)
  .map((k, _, all) => k === '/' && all.length > 1 ? '<span class="kbd-or">/</span>' : `<kbd>${esc(k)}</kbd>`).join('')).join('<span class="kbd-gap"></span>');
export const HELP = [['1–5', 'Tabs'], ['j / k  ↑ / ↓', 'Move the selection'], ['Enter', 'Open the selected row'], ['Esc', 'Close the row, drawer or dialog'],
  ['/', 'Command bar'], ['v', 'Next strategy venue filter (Research)'], ['b', 'Crypto / Events board (Markets)'], ['?', 'This list']];
