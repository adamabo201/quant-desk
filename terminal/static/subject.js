// One drawer for "what is this" (#1648 C7): a strategy or an asset, opened the same way from Research and from Desk
// (`data-subject="strategy:<id>"` or `"asset:<venue>|<symbol>"`, handled by v2.js). The top block answers four things in
// plain words: a one-line definition, what it is based on, its experiment file and its gate verdict. Everything below
// it is the drawer's existing evidence (chart with entries, exits and stops; the position; who holds it; news).
// Pure functions: the data comes from the payloads the pages already load (desk.alphas, research.leaderboard).
import * as M from './v2-model.js';
import {assetIdentityInfo, knownAssetName} from './asset-identities.js';

const {esc} = M;
import {finite} from './units.js';
import {verdictWord} from './terms.js';
import {RATING_WORDS} from './v2-research.js';
import {evidenceRoute, LOOKUP_SYMBOL} from './workspace.js';
import {button} from './v2-ui.js';

// The gate's four words and what each means for trading (AGENTS.md: only PASS trades automatically, INCUBATE gets a
// labelled 10% allocation, the explore tier is not evidence).
export const VERDICTS = {
  PASS: 'Passed the unseen-data test: trades automatically.',
  INCUBATE: 'Promising, not proven: trades on a labelled 10% allocation.',
  FAIL: 'Failed the gate: does not trade.',
  EXPLORE: 'Not through the gate: explore tier, not evidence.',
};
const RANK = {PASS: 3, INCUBATE: 2, EXPLORE: 1, FAIL: 0};

// An alpha state or an experiment verdict, as one of the gate's words.
export function gateWord(raw) {
  const v = String(raw || '').toUpperCase();
  if (v === 'PASS' || v === 'INCUBATE') return v;
  if (v === 'FAIL' || v === 'FAILING') return 'FAIL';
  return 'EXPLORE';
}
export const verdictLine = word => ({word, label: word === 'EXPLORE' ? 'explore' : verdictWord(word), means: VERDICTS[word]});

export const subjectKey = (kind, id) => `${kind}:${id}`;
export function parseSubject(key) {
  const m = /^(strategy|asset):(.+)$/.exec(String(key || ''));
  return m ? {kind: m[1], id: m[2]} : null;
}
const safeStem = v => typeof v === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(v) && !v.startsWith('fx-');

// The strategy for a Research experiment id or a Desk alpha id: its Desk alpha (what it trades, state) and its saved experiment.
export function findStrategy(id, {desk = null, research = null} = {}) {
  const alphas = desk?.alphas || [], exps = research?.leaderboard?.experiments || [];
  const alpha = alphas.find(a => a.id === id) || alphas.find(a => a.experiment === id) || null;
  const exp = exps.find(e => e.experiment === id) || exps.find(e => alpha && e.experiment === alpha.experiment) || null;
  return {alpha, exp};
}

// The "What is this" block for a strategy.
export function strategyWhatIs({alpha, exp}, id = '') {
  if (!alpha && !exp) return null;
  const experiment = exp?.experiment || alpha?.experiment || null;
  const word = exp ? gateWord(exp.verdict || exp.stage) : gateWord(alpha?.state);
  const universe = Array.isArray(exp?.universe) ? exp.universe : [];
  const inputs = [alpha?.edge && `trades ${alpha.edge}`, exp?.strategy && `signal: ${String(exp.strategy).replace(/_/g, ' ')}`,
    universe.length ? `universe: ${universe.slice(0, 6).join(', ')}${universe.length > 6 ? ` and ${universe.length - 6} more` : ''}` : null,
    exp?.benchmark && `benchmark: ${exp.benchmark}`].filter(Boolean);
  return {kind: 'strategy', title: alpha?.id ? M.shortName(alpha.id) : M.edgeLabel(experiment || id),
    definition: alpha?.hypothesis || exp?.hypothesis || 'No definition recorded.',
    basedOn: inputs.length ? inputs.join(' · ') : 'Inputs not recorded.',
    file: safeStem(experiment) ? `lab/experiments/${experiment}.toml` : null,
    verdict: verdictLine(word)};
}

const ASSET_KIND = {crypto: 'a crypto asset, traded around the clock', company: 'a US-listed company stock', underlying: 'a US-listed fund', issuer: 'a US-listed fund'};
// One line of plain definition for an asset, from what the bundle knows; never a guess about what it does.
export function assetDefinition({symbol, venue, name, cls}) {
  if (venue === 'kalshi') return `A Kalshi prediction-market contract${name ? `: ${name}` : ''}. Pays $1 if the answer is yes, $0 if no.`;
  const info = assetIdentityInfo(symbol), label = name || knownAssetName(symbol) || info.symbol;
  const kind = cls === 'crypto' || info.kind === 'crypto' ? ASSET_KIND.crypto : ASSET_KIND[info.kind] || 'a US-listed stock or ETF';
  return `${label}${label === info.symbol ? '' : ` (${info.symbol})`}: ${kind}.`;
}

// The "What is this" block for an asset: its holders define what it is based on, the best holder's verdict is the gate verdict.
export function assetWhatIs({symbol, venue = 'alpaca', cls = null, name = null, owners = []}, {desk = null, research = null} = {}) {
  const holders = holdersOf(owners, {desk, research});
  const best = holders.slice().sort((a, b) => RANK[b.verdict.word] - RANK[a.verdict.word])[0] || null;
  const files = [...new Set(holders.map(h => h.file).filter(Boolean))];
  return {kind: 'asset', title: name || symbol, definition: assetDefinition({symbol, venue, name, cls}),
    basedOn: holders.length ? `Held by ${holders.map(h => h.name).join(', ')}: ${[...new Set(holders.map(h => h.edge).filter(Boolean))].map(e => `trades ${e}`).join('; ') || 'rules not recorded'}.` : 'Not held by any strategy: shown for reference only.',
    file: files[0] || null, files, verdict: best ? best.verdict : null, holders};
}

// Strategies that hold an asset, from the position's owner ids.
export function holdersOf(owners, ctx = {}) {
  return (owners || []).map(id => {
    const {alpha, exp} = findStrategy(id, ctx);
    const w = strategyWhatIs({alpha, exp}, id);
    return w ? {id, name: w.title, edge: alpha?.edge || null, file: w.file, verdict: w.verdict, experiment: exp?.experiment || alpha?.experiment || id} : {id, name: M.edgeLabel(id), edge: null, file: null, verdict: verdictLine('EXPLORE'), experiment: id};
  });
}

const sizeLine = p => !p ? '' : p.venue === 'kalshi' ? M.sizeText(p.qty, 'contracts')
  : M.sizeText(p.qty, p.cls === 'crypto' || String(p.symbol).includes('/') ? 'coins' : 'shares', p.symbol);

// Assets a strategy holds now, with size and unit.
export function holdingsOf(alphaId, desk) {
  return M.positionsFor(desk, alphaId).map(p => ({key: `${p.venue}|${p.symbol}`, symbol: p.symbol, venue: p.venue, name: M.displayName(p), size: sizeLine(p), side: p.side}));
}

// ---- markup
export function whatIsHtml(w) {
  if (!w) return '<section class="what-is"><h3>What is this</h3><p class="facts-note">No definition recorded for this one.</p></section>';
  const v = w.verdict;
  const file = w.file ? `<a href="https://github.com/example-owner/polymarket-research-desk/blob/main/${esc(w.file)}" target="_blank" rel="noopener noreferrer">${esc(w.file)}</a>`
    : '<span class="muted">none: not a registered experiment</span>';
  return `<section class="what-is" data-what-is="${esc(w.kind)}"><h3>What is this</h3><p class="what-def">${esc(w.definition)}</p>`
    + `<dl class="facts"><div><dt>Based on</dt><dd>${esc(w.basedOn)}</dd></div><div><dt>Experiment file</dt><dd>${file}</dd></div>`
    + `<div><dt>Gate verdict</dt><dd>${v ? `<b class="st st-${esc(v.word.toLowerCase())}">${esc(v.label)}</b> <small>${esc(v.means)}</small>` : '<span class="muted">none: no strategy holds it</span>'}</dd></div></dl></section>`;
}
export function holdersHtml(holders) {
  if (!holders?.length) return '';
  return `<h3>Held by</h3><ul class="subject-list">${holders.map(h => `<li><button type="button" class="link-btn" data-subject="${esc(subjectKey('strategy', h.experiment))}">${esc(h.name)}</button> <b class="st st-${esc(h.verdict.word.toLowerCase())}">${esc(h.verdict.label)}</b></li>`).join('')}</ul>`;
}
export function holdingsHtml(items, emptyNote = '') {
  if (!items?.length) return `<h3>Holds now</h3><p class="facts-note">${esc(emptyNote || 'No open position.')}</p>`;
  return `<h3>Holds now</h3><ul class="subject-list">${items.map(i => `<li><button type="button" class="link-btn" data-subject="${esc(subjectKey('asset', i.key))}">${esc(i.name)}</button> <span class="num">${esc(i.size)}</span> <small>${esc(i.side || '')}</small></li>`).join('')}</ul>`;
}
// Recent headlines that name the asset (`/api/list?kind=news` rows: headline, url, at, symbols). Null while not loaded.
export function newsFor(rows, symbol, n = 3) {
  if (!Array.isArray(rows)) return null;
  const s = String(symbol).replace('/USD', '').replace(/USD$/, '').toUpperCase();
  return rows.filter(r => (r.symbols || []).some(x => String(x).toUpperCase() === s)).slice(0, n);
}
export function newsHtml(items) {
  if (items == null) return '';
  if (!items.length) return '<h3>News</h3><p class="facts-note">No recent headline names this asset.</p>';
  return `<h3>News</h3><ul class="subject-list">${items.map(r => `<li>${r.url && /^https:/.test(r.url) ? `<a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer">${esc(r.headline || r.title)}</a>` : esc(r.headline || r.title)} <small>${esc(r.source || '')}${r.at ? ` · ${esc(M.dayIL(r.at))}` : ''}</small></li>`).join('')}</ul>`;
}

// A strategy's drawer body (no chart): what is this, then its gate, then what it holds now.
export function strategyFacts(ctx) {
  const gate = (ctx.gate || []).length ? `<h3>Gate</h3><ul class="gate">${ctx.gate.map(g => `<li class="${g.ok ? 'ok' : ''}"><i aria-hidden="true">${g.ok ? '✓' : '·'}</i>${esc(M.gateText(g))}</li>`).join('')}</ul>` : '';
  return whatIsHtml(ctx.what) + gate + holdingsHtml(ctx.holdings, ctx.holdingsNote)
    + (ctx.researchHref ? `<p class="facts-note"><a href="${esc(ctx.researchHref)}" data-subject-close>Full record on Research</a></p>` : '');
}

// ---------------------------------------------------------------- the Desk view (#3316, `GET /api/lookup`)
// Opens above the asset drawer's own evidence for a US stock or ETF, held or not. Display only: it reads what the desk
// already stored and decided; it sizes and orders nothing. `view` is `{state: 'loading' | 'failed' | 'ok', lookup,
// earnings, error}`; every part the desk could not serve is a dash with its reason, never a blank or a guess.
export const lookupApplies = (symbol, cls) => cls !== 'crypto' && LOOKUP_SYMBOL.test(String(symbol || ''));
const dash = why => `<span class="muted">— ${esc(why)}</span>`;
const src = part => part?.source ? `<small class="dv-src">${esc(part.source)} · as of ${part.as_of ? esc(M.dayIL(part.as_of)) : 'not served'}</small>` : '';
const okPart = (part, what) => part?.status === 'unavailable' ? dash(`${what}: ${part.reason || 'unavailable'}`) : '';
// The stored rating: word, conviction, 12-month target and age, then why and what would be wrong.
function ratingHtml(l) {
  const r = l.rating;
  if (!r) return `<h3>Rating</h3>${src(l.rating_source)}<p class="facts-note">${dash(l.in_universe ? 'not rated yet: the daily batch has not stored one' : 'not in the rated universe, so no rating')}</p>`;
  const target = finite(r.target_pct) ? `${r.target_pct > 0 ? '+' : ''}${r.target_pct}%` : '—';
  const cat = (r.catalysts || []).length ? `<h3>Catalysts</h3><ul class="subject-list">${r.catalysts.map(c => `<li>${esc(c)}</li>`).join('')}</ul>` : '';
  return `<h3>Rating</h3>${src(l.rating_source)}<dl class="facts"><div><dt>Rating</dt><dd>${esc(RATING_WORDS[r.rating] || r.rating)}</dd></div>`
    + `<div><dt>Conviction</dt><dd>${finite(r.conviction) ? esc(r.conviction.toFixed(2)) : '—'}</dd></div><div><dt>12-month target</dt><dd>${esc(target)}</dd></div>`
    + `<div><dt>Age</dt><dd>${finite(r.age_days) ? `${esc(Math.round(r.age_days))} d` : '—'}${r.stale ? '<small>stale</small>' : ''}</dd></div></dl>`
    + `<h3>Thesis</h3><p class="dv-prose">${esc(r.thesis)}</p><h3>Bear case</h3><p class="dv-prose">${esc(r.bear_case)}</p>${cat}`;
}
// What the ai-ratings sleeve does next, from the trader's own selection; while it is parked it says so first and keeps
// the would-be sentence so the reason stays readable.
function actionHtml(l) {
  const a = l.action;
  if (a?.status === 'unavailable') return `<h3>What the sleeve does</h3>${src(a)}<p class="facts-note">${dash(`the trader's state could not be read (${a.reason})`)}</p>`;
  const would = a?.would ? `<p class="dv-would"><b>Would do</b> ${esc(a.would.text)}</p>` : '';
  return `<h3>What the sleeve does</h3><p class="dv-action" data-action="${esc(a?.code || '')}">${esc(a?.text || '')}</p>${would}${src(a)}`;
}
// "Rate this now" (#2941 step D): a name outside the ratings book may be rated on request, display only, at most
// `cap` a UTC day. The on-demand rating is its own block with its own label, never the book's rating above and never
// the sleeve's action. Only the owner's session gets the button (`view.role`, from /auth/session); the server decides
// again (POST /api/lookup/rate refuses viewers and guests). `view.rate` is the click's state: running or failed.
function onDemandHtml(view) {
  const l = view.lookup, o = l.on_demand;
  if (!o || l.rating) return '';
  const r = o.rating, run = view.rate || {};
  const body = r ? `<p class="dv-label">${esc(o.label)}</p>${src(o)}<dl class="facts"><div><dt>Rating</dt><dd>${esc(RATING_WORDS[r.rating] || r.rating)}</dd></div>`
    + `<div><dt>Conviction</dt><dd>${finite(r.conviction) ? esc(r.conviction.toFixed(2)) : '—'}</dd></div><div><dt>12-month target</dt><dd>${finite(r.target_pct) ? `${r.target_pct > 0 ? '+' : ''}${esc(r.target_pct)}%` : '—'}</dd></div>`
    + `<div><dt>Age</dt><dd>${finite(r.age_days) ? `${esc(Math.round(r.age_days))} d` : '—'}${r.stale ? '<small>stale</small>' : ''}</dd></div></dl>`
    + `<h3>Thesis</h3><p class="dv-prose">${esc(r.thesis)}</p><h3>Bear case</h3><p class="dv-prose">${esc(r.bear_case)}</p>` : '';
  if (view.role !== 'owner') return r ? `<h3>On-demand rating</h3>${body}` : '';
  const left = `${esc(o.left)} of ${esc(o.cap)} left today (UTC)`;
  const act = run.state === 'running'
    ? `<p class="facts-note" role="status">${button('Rating…', {size: 'sm', disabled: true, loading: true})} One model call, up to a minute.</p>`
    : o.eligible ? `<p class="facts-note">${button(r ? 'Rate again now' : 'Rate this now', {size: 'sm', attrs: `data-rate-now="${esc(l.symbol)}"`})} <span class="muted">${left}; display only, never traded.</span></p>`
    : `<p class="facts-note">${dash(`Rate this now: ${o.reason}`)}</p>`;
  const failed = run.state === 'failed' ? `<p class="facts-note warn-line" role="status">Not rated: ${esc(run.reason || 'the request failed')}.</p>` : '';
  return `<h3>On-demand rating</h3>${body}${failed}${act}`;
}
function earningsHtml(view) {
  const e = view.earnings, sym = view.lookup.symbol;
  if (!e || e.status === 'error' || e.error) return `<h3>Next earnings</h3><p class="facts-note">${dash(`the earnings calendar could not be read${e?.error ? ` (${e.error})` : ''}`)}</p>`;
  const r = (e.reports || {})[sym], at = `<small class="dv-src">${esc(e.source || 'Earnings calendar')} · as of ${e.at ? esc(M.dayIL(e.at)) : 'not served'}</small>`;
  if (!r) return `<h3>Next earnings</h3>${at}<p class="facts-note">${(e.none_within_days || []).includes(sym) ? `None within ${esc(e.days)} days.` : dash('the calendar did not list this name')}${e.status === 'partial' ? ' Some days failed to load.' : ''}</p>`;
  return `<h3>Next earnings</h3>${at}<p class="facts-note"><b>${esc(r.date)}</b>${r.timing && r.timing !== 'time-not-supplied' ? `, ${esc(String(r.timing).replace(/-/g, ' '))}` : ''}${finite(r.eps_forecast) ? `. EPS forecast ${esc(r.eps_forecast)}` : ''}.</p>`;
}
function ownersHtml(l) {
  const p = l.position;
  if (p?.status === 'unavailable') return `<h3>Held by</h3>${src(p)}<p class="facts-note">${dash(`the trader's state could not be read (${p.reason})`)}</p>`;
  const owners = p?.owners || [];
  if (!owners.length) return `<h3>Held by</h3>${src(p)}<p class="facts-note">No sleeve holds it.</p>`;
  return `<h3>Held by</h3>${src(p)}<ul class="subject-list">${owners.map(o => `<li>${esc(o)}${p.shares?.[o] ? ` <span class="num">${esc(p.shares[o])} sh</span>` : ''}</li>`).join('')}</ul>`;
}
function decisionsHtml(l) {
  const d = l.decisions;
  if (!d || d.status === 'unavailable') return `<h3>Recent decisions</h3><p class="facts-note">${dash(d?.reason || 'unavailable')}</p>`;
  if (d.status !== 'recorded') return `<h3>Recent decisions</h3>${src(d)}<p class="facts-note">Not recorded: ${esc(d.reason)}.</p>`;
  const row = t => { const href = evidenceRoute('decision', t.trace_id), word = [t.sleeve, t.reason_code || t.status].filter(Boolean).join(' · ');
    return `<li>${href ? `<a href="${esc(href)}" data-subject-close>${esc(word || t.trace_id)}</a>` : esc(word)} <small>${t.decided_at ? esc(`${M.dayIL(t.decided_at)} ${M.hmIL(t.decided_at)} IL`) : ''}</small></li>`; };
  return `<h3>Recent decisions</h3>${src(d)}<ul class="subject-list">${d.records.map(row).join('')}</ul>`;
}
export function deskViewHtml(view) {
  if (!view) return '';
  const head = '<h3>Desk view</h3>';
  if (view.state === 'loading') return `<section class="desk-view" data-desk-view="loading" aria-busy="true">${head}<p class="facts-note">Loading the desk's view…</p></section>`;
  if (view.state === 'failed') return `<section class="desk-view" data-desk-view="failed">${head}<p class="facts-note warn-line" role="status">The desk's view could not be read${view.error ? `: ${esc(view.error)}` : ''}. <button type="button" class="link-btn" data-lookup-retry>Retry now</button></p></section>`;
  const l = view.lookup;
  const name = [l.name, l.sector].filter(Boolean).join(' · ');
  return `<section class="desk-view" data-desk-view="ok">${head}<p class="dv-label">${esc(l.label)}</p>${name ? `<p class="facts-note">${esc(name)}</p>` : ''}`
    + `${actionHtml(l)}${ratingHtml(l)}${onDemandHtml(view)}${earningsHtml(view)}${ownersHtml(l)}${decisionsHtml(l)}</section>`;
}
