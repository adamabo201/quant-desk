// The AI analyst in one view (#1648 C9, #3008): the analyst's work, not a trade book. Its runs (the analyst, the brief and the
// ideas job), the ideas it produced and what became of each (traded, waiting, or traded at a quarter size after a veto), and
// how well it does: its scorecard, passes, position calls and forecasts. Its trades and P&L are under the strategy
// (`ai-strategy.js`, the AI ideas and AI ratings rows on Research), which this view links to and never repeats.
// The first line answers "did the analyst run, and what came of it"; when it has not run, the view says so and names the next
// scheduled run. Inputs are payloads the Desk already loads: `ai` (D.aiAnalyst), `desk.analyst.runs` (job_runs, terminal/service.py
// analyst_runs), `desk.alphas` and `desk.forecasts`.
import * as M from './v2-model.js';

const {esc} = M;
import {finite} from './units.js';
import {plainRead, modelName} from './terms.js';
import {moodModel} from './mood.js';
const when = iso => Number.isFinite(Date.parse(iso)) ? `${M.dayIL(iso)} ${M.hmIL(iso)} IL` : 'time unknown';
const utc = iso => Number.isFinite(Date.parse(iso)) ? new Date(iso).toLocaleString('en-GB', {timeZone: 'UTC', weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false}) + ' UTC' : null;

// The backend that answered, read from the model name the job_runs row records.
export function backendOf(model) {
  const m = String(model || '').toLowerCase();
  return !m ? null : /gemini/.test(m) ? 'Gemini' : /claude|opus|sonnet|haiku/.test(m) ? 'Anthropic' : /gpt|o\d/.test(m) ? 'OpenAI' : 'unknown backend';
}
// A confidence the analyst wrote: a 0-1 number reads as a percent, a word stays a word.
export function confidenceText(c) {
  if (finite(c)) return c <= 1 ? `${Math.round(c * 100)}%` : String(c);
  return typeof c === 'string' && c.trim() ? c.trim() : null;
}
const clip = (s, n = 140) => { const t = String(s || '').trim(); return t.length > n ? `${t.slice(0, n - 1).trimEnd()}…` : t; };

// The job_runs jobs that are the analyst's work, by the name a reader knows.
export const RUN_JOBS = {desk_analyst: 'Analyst', desk_brief: 'Brief', desk_ideas: 'Ideas'};
const runFailed = r => /error|crash|skip|rejected/.test(String(r?.status || ''));
const IDEAS_FRESH_MS = 36 * 3600e3;  // the age past which the sleeve stops reading a post (lab/analyst/documents.py, max_age_hours=36)
export function analystView(ai, desk, now = M.NOW()) {
  const rr = desk?.analyst?.runs || {};
  const runs = Array.isArray(rr.runs) ? rr.runs : [];
  const last = runs[0] || null, next = rr.next_run_at || null;
  // A run that failed before the call has no model: never credit the last post's model to it.
  const failed = /error|crash|skip|rejected/.test(String(last?.status || ''));
  const model = failed ? null : last?.model || ai?.model || null;
  const openNames = new Set((ai?.open || []).map(i => String(i.symbol || '').replace(/USD$/, '').replace('/USD', '')));
  const said = ai?.ideas ? [...(ai.ideas.approved || []).map(i => ({...i, passed: false})), ...(ai.ideas.passed || []).map(i => ({...i, passed: true}))] : [];
  // The brief job writes no ideas: the ideas keep their own date and author, whoever ran last.
  const ideasAt = ai?.ideas?.at || null, ideasModel = ai?.ideas?.model || null;
  const ideasOld = Number.isFinite(Date.parse(ideasAt)) && new Date(now).getTime() - Date.parse(ideasAt) > IDEAS_FRESH_MS;
  const rows = said.map(i => {
    const filled = openNames.has(String(i.name).replace(/USD$/, '').replace('/USD', ''));
    // A vetoed idea is not skipped: the bot books it at a quarter of its size (`AI_VETO_SIZE`).
    const why = i.passed ? `${i.reason ? `${i.reason}. ` : ''}Vetoed by the risk check; the bot trades it at 25% of the normal size.` : '';
    return {name: i.name, side: i.side, thesis: clip(i.thesis), confidence: confidenceText(i.conviction),
      did: filled ? {word: 'Filled', tone: 'up', why: i.passed ? `trading now at 25% size. ${why}` : 'trading now'}
        : i.passed ? {word: 'Quarter size', tone: 'warn', why: ideasOld ? `${why} No fill recorded.` : why}
        : {word: 'Sized', tone: '', why: ideasOld ? 'approved, no fill recorded' : 'approved, waiting for a fill'}};
  });
  const count = w => rows.filter(r => r.did.word === w).length;
  const jobs = Object.entries(RUN_JOBS).map(([job, label]) => ({job, label, run: runs.find(r => r.job === job) || null})).filter(j => j.run);
  const strategies = (desk?.alphas || []).filter(a => ['ai-ideas', 'ai-ratings'].includes(a.id)).map(a => ({id: a.id, name: a.name || M.shortName(a.id), href: M.routeFor('alpha', a.id)}));
  const forecasts = (desk?.forecasts || []).map(f => f.outcome?.brier_ai ?? f.brier_ai).filter(finite);
  const brier = forecasts.length ? forecasts.reduce((s, x) => s + x, 0) / forecasts.length : null;
  const ran = !!(last || ai);
  const shadow = desk?.analyst?.shadow || desk?.shadow || null;
  return {ran, last, next, model, shadow, now, backend: backendOf(model), at: ai?.at || last?.at || null, error: rr.error || null, ideasAt, ideasModel, ideasOld,
    rows, counts: {filled: count('Filled'), sized: count('Sized'), reduced: count('Quarter size')}, jobs, strategies,
    record: {passes: ai?.passes || null, calls: ai?.calls || null, brier, forecasts: forecasts.length},
    off: !!ai?.off_schedule, stale: !!ai?.stale};
}

// The answer line: what the last run did, or that there was none and when the next one is.
export function analystLead(v) {
  const sched = v.next ? ` Next scheduled run: ${utc(v.next)} (weekdays 07:30, 14:30 and 20:30 UTC).` : ' No next run is scheduled.';
  if (!v.ran) return `The analyst has not run yet: no post and no job run is recorded.${sched}`;
  if (!v.rows.length) return `${v.last ? `Last run ${when(v.last.at)}` : `Last post ${when(v.at)}`}: no new ideas.${sched}`;
  const c = v.counts, parts = [c.filled && `${c.filled} filled`, c.sized && `${c.sized} sized, waiting`, c.reduced && `${c.reduced} vetoed, quarter size`].filter(Boolean).join(', ');
  const run = `${v.last ? `Last run ${when(v.last.at)}` : `Last post ${when(v.at)}`}${v.model ? ` by ${modelName(v.model)}` : ''}`;
  return `${run}. ${M.plural(v.rows.length, 'idea')}${v.ideasAt ? ` from ${when(v.ideasAt)}` : ''}${v.ideasModel ? ` by ${modelName(v.ideasModel)}` : ''}: ${parts}.`;
}

const signed = x => `${x > 0 ? '+' : ''}${(+x).toFixed(1)}%`;
function recordCells(r) {
  const cells = [];
  cells.push(['Passes', r.passes ? (r.passes.n ? `${r.passes.n - r.passes.lost} would have won, ${r.passes.lost} would have lost, mean ${signed(r.passes.mean)} if taken` : 'none scored yet') : 'unavailable']);
  cells.push(['Position calls', r.calls ? (r.calls.n ? `${r.calls.n - r.calls.lost} hit, ${r.calls.lost} miss, held side mean ${signed(r.calls.mean)}` : 'none scored yet') : 'unavailable']);
  cells.push(['Forecast Brier', r.brier != null ? `${r.brier.toFixed(3)} over ${M.plural(r.forecasts, 'settled forecast')} (lower is better)` : 'no settled forecast yet']);
  return cells.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join('');
}

// Shadow ideas (ADR 0033): recorded and scored, never traded. Kept apart from the ideas above, which the sleeve can book.
// Each row says when it was written: a thesis is as of then, not as of the last run (#2483).
export function shadowHtml(s) {
  if (!s) return '';
  const head = '<h3>Tracked ideas</h3>';
  if (s.error) return `${head}<p class="v-empty warn-line">Tracked ideas unavailable (${esc(s.error)}).</p>`;
  if (!s.n) return `${head}<p class="v-empty">Recorded and scored, never traded. The first ones post on a weekday at 14:45 UTC.</p>`;
  const pct = x => finite(x) ? signed(x) : '—';
  const scored = s.scored ? `${s.wins} of ${s.scored} scored made money, mean ${pct(s.mean_return_pct)} after costs, ${pct(s.mean_excess_pct)} against SPY.` : 'None scored yet: an idea enters at the next close and takes up to five sessions.';
  const vetoed = s.vetoed_scored ? ` The ${M.plural(s.vetoed_scored, 'idea')} it vetoed: mean ${pct(s.vetoed_mean_return_pct)}.` : '';
  // #2521: an idea whose five closes span an earnings report is an earnings bet; its result is shown apart.
  const be = s.by_earnings || {}, grp = g => g?.scored ? `${g.wins} of ${g.scored} made money, mean ${pct(g.mean_return_pct)}` : 'none scored';
  const earn = be.spanning?.scored || be.not_spanning?.scored ? ` Across an earnings report: ${grp(be.spanning)}; without one: ${grp(be.not_spanning)}${be.unknown?.scored ? `; ${be.unknown.scored} not tagged` : ''}.` : '';
  const row = r => `<tr><td><b class="sym">${esc(r.symbol)}</b> <b class="st st-ai">${esc(String(r.side || '').toUpperCase())}</b>${r.verdict === 'approve' ? '' : ' <small>vetoed</small>'}${r.spans_earnings === true ? ' <small>across earnings</small>' : ''} <small class="av-when">written ${esc(when(r.decided_at))}</small><span class="av-thesis">${esc(clip(r.thesis))}</span></td>`
    + `<td class="num">${r.status === 'scored' ? `<span class="${M.tone(r.return_pct)}">${pct(r.return_pct)}</span><span class="av-thesis">${esc(r.exit || '')}</span>` : 'open'}</td></tr>`;
  return `${head}<p class="av-meta">Recorded and scored, never traded; not evidence. ${s.open} open. ${esc(scored)}${esc(vetoed)}${esc(earn)}</p>`
    + `<div class="tbl-wrap"><table class="tbl av-table"><thead><tr><th>The idea</th><th>After costs</th></tr></thead><tbody>${(s.rows || []).map(row).join('')}</tbody></table></div>`;
}

// One line per job the analyst's work runs on: when it last ran, how it ended and which model answered.
function runsHtml(v) {
  if (!v.jobs.length) return '';
  const line = ({label, run}) => `<li${runFailed(run) ? ' class="warn-line"' : ''}><b>${esc(label)}</b> ${esc(when(run.at))} · ${esc(run.status || 'unknown')}${run.model ? ` · ${esc(modelName(run.model))}` : ''}${runFailed(run) && run.detail ? ` · ${esc(run.detail)}` : ''}</li>`;
  return `<ul class="av-runs" aria-label="Latest run of each analyst job">${v.jobs.map(line).join('')}</ul>`;
}
// Where its trades and P&L are: under each AI strategy, never in this view (#3008).
const strategyLink = v => v.strategies.length ? `<p class="av-meta" data-analyst-strategies>Its trades and P&amp;L are under the strategy: ${v.strategies.map(s => `<a href="${esc(s.href)}">${esc(s.name)}</a>`).join(' · ')} →</p>` : '';
// `record`: the scorecard fold's html (v2-research `researchAIRecord`): the analyst's quality, beside the rest of its record.
export function analystViewHtml(v, {record: scorecard = ''} = {}) {
  const meta = v.ran ? `<p class="av-meta">${/error|crash|skip|rejected/.test(String(v.last?.status || '')) ? `<b class="warn-line">Last run failed${v.last?.detail ? `: ${esc(v.last.detail)}` : ''}</b>` : v.model ? `Answered by <b title="${esc(v.model)}">${esc(modelName(v.model))}</b>${v.backend ? ` (${esc(v.backend)})` : ''}` : 'Model not recorded'}${v.last ? ` · run ${esc(when(v.last.at))} · ${esc(v.last.status)}` : ' · no job run recorded for this post'}${v.last?.tokens_in != null ? ` · ${v.last.tokens_in + (v.last.tokens_out || 0)} tokens` : ''}</p>` : '';
  const warn = v.error ? `<p class="v-empty warn-line">Run history unavailable (${esc(v.error)}).</p>` : v.off ? '<p class="v-empty">Weekend: the analyst posts on weekdays; this is Friday\'s post.</p>' : v.stale ? '<p class="v-empty">The last post is more than 12 hours old.</p>' : '';
  const old = v.ideasOld && v.rows.length ? `<p class="v-empty warn-line">These ideas are ${esc(M.age(v.ideasAt, v.now))} old. The scheduled brief writes no ideas, so none are new.</p>` : '';
  const table = v.rows.length ? `<div class="tbl-wrap"><table class="tbl av-table"><thead><tr><th>The analyst said</th><th>Confidence</th><th>The bot did</th></tr></thead><tbody>${v.rows.map(r =>
    `<tr><td title="${esc(r.thesis)}"><b class="sym">${esc(r.name)}</b>${r.side ? ` <b class="st st-ai">${esc(String(r.side).toUpperCase())}</b>` : ''}<span class="av-thesis">${esc(r.thesis)}</span></td><td class="num">${esc(r.confidence || '—')}</td>`
    + `<td title="${esc(r.did.why)}"><b class="av-did ${esc(r.did.tone)}">${esc(r.did.word)}</b><span class="av-thesis">${esc(r.did.why)}</span></td></tr>`).join('')}</tbody></table></div>` : '';
  const currentIdeas = (!v.ideasOld && v.rows.length) ? table : '';
  const olderIdeas = (v.ideasOld && v.rows.length) ? `<details class="av-older-ideas" data-session-disclosure="av-older-ideas"><summary>Older ideas from ${esc(when(v.ideasAt))} (${esc(M.age(v.ideasAt, v.now))} old) · ${M.plural(v.rows.length, 'idea')}</summary>${old}${table}</details>` : '';
  // The market read is written once, on Markets (Today); this view keeps what the analyst said about our book and what came of it.
  const marketRead = '<p class="av-meta"><a href="#markets">The analyst&#39;s market read, and what it rests on, is at the top of Markets →</a></p>';
  const shadow = shadowHtml(v.shadow);
  const record = v.ran ? `<h3>Its record</h3><dl class="facts av-record">${recordCells(v.record)}</dl>${scorecard}` : scorecard;
  return `<div class="av" id="analyst-view" data-analyst-ran="${v.ran}"><p class="av-lead">${esc(analystLead(v))}</p>${meta}${runsHtml(v)}${warn}${strategyLink(v)}${marketRead}${shadow}${currentIdeas}${record}${olderIdeas}</div>`;
}

// ---------------------------------------------------------------- the analyst's call on Markets (the page's first block)
// The page answers "how does the analyst see the market, and which headlines and numbers made the desk act?". The
// brief (market_read.session_summary.analyst) is a frozen document: its words and figures are as of `accepted_at`, while
// every tile below it is live. The block says so, and shows the one figure the read serves for then and now (the regime
// score, `today.analyst_superseded`). Each point of the brief lists the sources it cites (headline, outlet, time, link)
// and the desk actions that name the same ticker (what the mood read says for our book, planned orders changed since).
// A served link opens only when it is a plain https URL (no credentials): the analyst's words are data, not markup.
const safeHttps = url => { try { const u = new URL(url); return u.protocol === 'https:' && !u.username && !u.password; } catch { return false; } };
const STALE_NEWS_MS = 72 * 3600e3;   // a cited story older than this is marked old: the reader judges whether it still applies
const SIGN = {'+': 'added', '−': 'removed', '-': 'removed'};

// "+ buy 39 NVDA" is an order the plan gained, "− sell 186 BIL" one it dropped (lab/desk/regime.py plan_changes): said in words.
export function parsePlanChange(text) {
  const t = String(text ?? '').trim(), m = /^([+−-])\s+(buy|sell)\s+([\d.,]+)\s+(\S+)/i.exec(t);
  if (!m) return {op: SIGN[t[0]] || 'changed', text: t.replace(/^[+−-]\s*/, ''), symbol: null};
  return {op: SIGN[m[1]], side: m[2].toLowerCase(), qty: m[3], symbol: m[4].replace(/\/?USD$/, ''), text: `${m[2].toLowerCase()} ${m[3]} ${m[4]}`};
}
// A source's own name as the page shows it: the endpoint path and the ISO time a job wrote into it are not words.
const sourceName = h => typeof h === 'string' ? M.isoTimes(h.replace(/\s*\(\/api\/[\w/]+\)/g, '')) : h;
const mentions = (symbol, text) => !!symbol && new RegExp(`(^|[^A-Za-z0-9])${symbol.replace(/[^A-Za-z0-9]/g, '')}([^A-Za-z0-9]|$)`).test(text);

export function analystCall(read, now = M.NOW(), fallback = {}) {
  const an = read?.session_summary?.analyst || null;
  const mood = moodModel(read), sup = read?.today?.analyst_superseded || null;
  const has = !!(an && typeof an.headline === 'string' && an.headline.trim());
  const byN = new Map((an?.sources || []).map(s => [s.n, s]));
  const changes = (Array.isArray(sup?.changes) ? sup.changes : []).map(c => parsePlanChange(typeof c === 'string' ? c : c?.text || c?.change)).filter(c => c.text)
    .map(c => ({kind: 'plan', linked: false, ...c}));
  const forUs = (mood?.forUs || []).filter(r => r.text).map(r => ({kind: 'book', linked: false, who: r.symbol || r.sleeve || null, symbol: r.symbol || null, text: r.text}));
  const points = (has ? an.points || [] : []).filter(p => p?.title).map(p => {
    const text = `${p.title} ${p.detail || ''}`;
    const cited = (p.refs || []).map(n => byN.get(n)).filter(Boolean).map(s => {
      const t = Date.parse(s.at);
      return {n: s.n, headline: sourceName(s.headline), url: safeHttps(s.url) ? s.url : null, source: s.source || null, at: Number.isFinite(t) ? s.at : null,
        old: Number.isFinite(t) && new Date(now).getTime() - t > STALE_NEWS_MS};
    });
    // A point that names its own outlet or link, with no numbered source, is still evidence: shown as written.
    const evidence = cited.length || !(p.source || p.url) ? cited : [{n: null, headline: p.source || 'source', url: safeHttps(p.url) ? p.url : null, source: null, at: null, old: false}];
    const acts = [...changes, ...forUs].filter(a => mentions(a.symbol, text));
    acts.forEach(a => { a.linked = true; });
    return {title: plainRead(p.title), detail: plainRead(p.detail || ''), evidence, acts};
  });
  // The brief numbers its sources among everything it read, so the cited ones come with gaps (2, 4, 9, 5): number them 1, 2, 3 in the order the page shows them.
  const order = new Map();
  points.forEach(p => p.evidence.forEach(e => { if (e.n != null) { if (!order.has(e.n)) order.set(e.n, order.size + 1); e.n = order.get(e.n); } }));
  // The score when the brief was written and now, as served (`today.analyst_regime`, #2360); `analyst_superseded` only
  // while a service predates it. The page never says how far it moved without both numbers.
  const ar = read?.today?.analyst_regime, then = finite(ar?.then) ? ar.then : sup?.regime_then;
  const regimeNow = finite(ar?.now) ? ar.now : finite(sup?.regime_now) ? sup.regime_now : read?.regime?.score;
  return {has, rules: !has && !!(fallback.items?.length || finite(read?.regime?.score) || mood),headline: plainRead(has ? an.headline.trim() : fallback.headline || ''), summary: plainRead(has ? an.summary || '' : ''),
    at: has ? an.accepted_at : null, model: has ? modelName(an.model) : null, freshness: has ? an.freshness : null, now,
    points, items: has ? [] : fallback.items || [], forUs, changes,
    regime: finite(regimeNow) ? {then: finite(then) ? then : null, now: regimeNow, moved: finite(ar?.moved) ? ar.moved : null, nowAt: ar?.now_at || read?.regime?.computed_at || null} : null, planAt: sup?.plan_at || null};
}

const actWord = op => op === 'added' ? 'Added to the plan' : op === 'removed' ? 'Dropped from the plan' : 'Plan changed';
const who = (symbol, text) => symbol ? `<a class="src-link" href="#desk/${encodeURIComponent(symbol)}">${esc(symbol)}</a>` : esc(text || '');
function evidenceHtml(e) {
  const head = e.url ? `<a class="src-link" href="${esc(e.url)}" target="_blank" rel="noopener noreferrer">${esc(e.headline)} ↗</a>` : esc(e.headline);
  const meta = [e.source, e.at ? when(e.at) : null].filter(Boolean).join(' · ');
  return `<li class="ac-ev${e.old ? ' old' : ''}"><span class="ac-n">${e.n ?? '·'}</span><span>${head}${meta ? ` <small>${esc(meta)}</small>` : ''}${e.old ? ' <small class="warn-line">old story</small>' : ''}</span></li>`;
}
// A for-our-book line often opens with its own ticker ("SPY stays long"): the ticker links, it is not said twice.
const bookText = a => a.symbol && a.text.startsWith(a.symbol) ? `${who(a.symbol)}${esc(a.text.slice(a.symbol.length))}` : `${a.symbol ? `${who(a.symbol)} ` : ''}${esc(a.text)}`;
const orderText = x => x.symbol ? `${esc(x.side)} ${esc(x.qty)} ${who(x.symbol)}` : esc(x.text);
const actHtml = a => a.kind === 'plan' ? `<li><b>${esc(actWord(a.op))}</b>: ${orderText(a)}</li>` : `<li>${bookText(a)}</li>`;

// The analyst's call in the same framed card as every page's answer (#2606): the call and who wrote it on one line, the
// summary, one grey line that the text is frozen with the regime then and now, then one line per reason (its title and
// the first line of its detail, with its source count). A reason opens for its full text, its sources and the desk
// actions that name its ticker; actions no reason names stay one line under the list.
// The first point of the call's chain shows; the rest sit under one line (#2606), so the index strip reaches the first phone screen.
const foldMore = items => items.length < 2 ? items.join('') : `${items[0]}<li class="ac-more-li"><details class="ac-more"><summary>${items.length - 1} more point${items.length === 2 ? '' : 's'}</summary><ol class="ac-chain">${items.slice(1).join('')}</ol></details></li>`;
export function analystCallHtml(c) {
  const stale = c.has && c.freshness && !['fresh', 'ok'].includes(c.freshness);
  const head = c.has ? `<p class="ac-who${stale ? ' warn' : ''}">Analyst read${c.at ? `, written ${esc(when(c.at))} (${esc(M.ago(c.at, c.now))})` : ''}${c.model ? ` · ${esc(c.model)}` : ''}${stale ? ' · older read' : ''}</p>`
    : `<p class="ac-who">${c.rules ? 'No analyst read is stored: this is the desk&#39;s rules read, not the analyst' : 'No market read is served yet'}</p>`;
  // A frozen document beside live tiles: its numbers are dated, and the one figure served for both times is shown twice.
  const frozen = `Frozen text: its numbers are as of ${esc(M.dayIL(c.at))} ${esc(M.hmIL(c.at))} IL; the tiles below are live.`;
  const nowAt = c.regime?.nowAt ? ` (read ${esc(M.hmIL(c.regime.nowAt))} IL)` : '';
  const then = !c.has ? '' : !c.regime ? `<p class="ac-then">${frozen}</p>`
    : finite(c.regime.then) ? `<p class="ac-then">${frozen} Regime score <b>${esc(M.regimeScore(c.regime.then))}</b> when written, <b>${esc(M.regimeScore(c.regime.now))}</b> now${nowAt}${c.regime.moved === 0 ? ', unchanged' : finite(c.regime.moved) ? `, ${esc(M.sNum(c.regime.moved, 0))} points` : ''}.</p>`
    : `<p class="ac-then">${frozen} Regime score <b>${esc(M.regimeScore(c.regime.now))}</b> now${nowAt}; none was recorded when written.</p>`;
  const stop = t => /[.:!?]$/.test(t) ? '' : '.';
  const cites = p => p.evidence.length ? `<span class="ac-cnt" title="Sources cited">${p.evidence.length === 1 ? '1 source' : `${p.evidence.length} sources`}</span>` : '<span class="ac-cnt none">no source</span>';
  const chain = c.points.length ? `<h3 class="ac-h">Why: what the call rests on</h3><ol class="ac-chain">${foldMore(c.points.map(p => `<li><details class="ac-step"><summary><p class="ac-pt"><b>${esc(p.title)}${stop(p.title)}</b> <span class="ac-d">${esc(p.detail)}</span></p>${cites(p)}${p.acts.length ? '<span class="ac-cnt act">desk acted</span>' : ''}</summary>`
      + (p.evidence.length ? `<ul class="ac-evs">${p.evidence.map(evidenceHtml).join('')}</ul>` : '<p class="ac-none">No source is cited for this point.</p>')
      + (p.acts.length ? `<ul class="ac-acts" aria-label="Desk actions that name the same ticker">${p.acts.map(actHtml).join('')}</ul>` : '') + '</details></li>'))}</ol>`
    : c.items.length ? `<ol class="ac-chain">${c.items.map(i => `<li><p class="ac-pt"><b>${esc(i.title)}${stop(i.title)}</b> ${i.detail && i.detail !== i.title ? esc(i.detail) : ''}${i.source ? ` <small>${esc(i.source)}</small>` : ''}</p></li>`).join('')}</ol>` : '';
  const loose = [...c.forUs, ...c.changes].filter(a => !a.linked);
  const planned = ['added', 'removed', 'changed'].map(op => [op, loose.filter(a => a.kind === 'plan' && a.op === op)]).filter(([, xs]) => xs.length)
    .map(([op, xs]) => `<li><b>${esc(actWord(op))}</b> since the read${c.planAt ? ` (plan of ${esc(M.hmIL(c.planAt))} IL)` : ''}: ${xs.map(orderText).join(', ')}</li>`);
  const book = loose.filter(a => a.kind === 'book').map(a => `<li>${a.symbol ? bookText(a) : `<b>${esc(M.shortName(a.who || ''))}</b> ${esc(a.text)}`}</li>`);
  const did = book.length || planned.length ? `<h3 class="ac-h">${c.points.some(p => p.acts.length) ? 'Other desk actions' : 'What the desk did about it'}</h3><ul class="ac-did">${[...book, ...planned].join('')}</ul>` : '';
  return `<section class="answer ac" id="analyst-call" data-block="analyst" aria-label="The analyst's call">${head}<h2 class="ac-call">${esc(c.headline || 'Market read unavailable.')}</h2>${c.summary ? `<details class="ac-sum-d"><summary><p class="ac-sum">${esc(c.summary)}</p></summary></details>` : ''}${then}${chain}${did}</section>`;
}
