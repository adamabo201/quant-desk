// The AI lens (#2603): one line at the foot of a page's answer block that says what the AI thinks and where it pulls
// against the rules, so the reader sees the second opinion and our blind spots without leaving the page. Pure functions
// over served fields only: the analyst's call (`/api/market_read` `session_summary.analyst`), the deterministic method
// agreement (`/api/desk` `agreement`, lab/desk/agreement.py) and the AI ideas scorecard (`/api/desk` `ai_ideas`). No
// model is called and no figure is invented: a field the payload lacks leaves its clause out.
import * as M from './v2-model.js';
import {finite} from './units.js';
import {plainRead, modelName} from './terms.js';
import * as D from './desk-model.js';
import {analystView} from './analyst-view.js';

const HOME = '#research/ai-analyst';  // where the agreement table and the analyst's record live
const rowsOf = a => (Array.isArray(a?.rows) ? a.rows : []).filter(r => r && typeof r.symbol === 'string');
const nameOf = r => r.venue === 'kalshi' ? r.name || r.symbol : r.symbol;
const list = (rows, n = 3) => {
  const names = rows.slice(0, n).map(nameOf);
  return rows.length > n ? `${names.join(', ')} and ${rows.length - n} more` : names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names.at(-1)}` : names[0] || '';
};
const voteText = v => `${v.method}: ${v.stance === 'p' ? v.detail : v.stance}`;
const votesTitle = rows => rows.map(r => `${r.symbol}: ${(r.votes || []).map(voteText).join('; ')}`).join('\n');

// The bias check: where the rules, the AI and the forecasts pull apart. `held` narrows it to the book (the Desk);
// otherwise it counts every name the methods speak about (Research). One clause, the most serious first.
export function biasCheck(agreement, {held = false} = {}) {
  if (!agreement) return null;
  if (agreement.error) return {text: 'Rules vs AI check unavailable.', tone: '', href: HOME, title: String(agreement.error)};
  const rows = rowsOf(agreement).filter(r => !held || r.held);
  if (!rows.length) return null;
  const by = s => rows.filter(r => r.status === s), opposed = by('opposed'), split = by('split'), agree = by('agree');
  const flagged = rows.filter(r => r.watch && r.status !== 'opposed');
  const scope = held ? 'held' : 'tracked';
  if (opposed.length) return {text: `Rules and AI take opposite sides on ${list(opposed)}.`, tone: 'warn', href: HOME, title: votesTitle(opposed)};
  if (flagged.length) return {text: `AI flags ${list(flagged)}; the rules still hold it.`, tone: 'warn', href: HOME, title: votesTitle(flagged)};
  if (split.length) return {text: `Rules and AI split on ${list(split)}; ${agree.length} agree.`, tone: '', href: HOME, title: votesTitle(split)};
  if (agree.length) return {text: `Rules and AI agree on ${M.plural(agree.length, `${scope} name`)}.`, tone: 'up', href: HOME, title: votesTitle(agree)};
  return {text: `One method only on ${M.plural(rows.length, `${scope} name`)}: nothing to compare.`, tone: '', href: HOME};
}

// The analyst's latest call as a quoted line: who, when and whether it is past its age limit (amber).
export function analystQuote(read, now = M.NOW()) {
  const an = read?.session_summary?.analyst;
  if (!an || typeof an.headline !== 'string' || !an.headline.trim()) return null;
  const stale = !!an.freshness && !['fresh', 'ok'].includes(an.freshness);
  const at = Number.isFinite(Date.parse(an.accepted_at)) ? an.accepted_at : null;
  // The text is a frozen document: its dates, holdings and figures are as of the write, not now (#3063).
  const by = [modelName(an.model), at ? `written ${M.hmIL(at)} IL, ${M.ago(at, now)}` : null, 'frozen text, may be out of date'].filter(Boolean).join(' · ');
  return {quote: plainRead(an.headline.trim()), by: by + (stale ? ' · older read' : ''), stale, href: '#markets', title: [plainRead(an.summary || ''), at ? `Written ${M.dayIL(at)} ${M.hmIL(at)} IL` : ''].filter(Boolean).join('\n')};
}

// The AI ideas' closed record, from the one served scorecard; null until an idea closes.
export function ideasRecord(desk) {
  const sc = desk?.ai_ideas?.scorecard?.all;
  if (!finite(sc?.n) || sc.n <= 0) return null;
  const parts = [`AI ideas: ${sc.n} closed`];
  if (finite(sc.hit_rate)) parts.push(`${M.pct(sc.hit_rate, 0)} hit`);
  if (finite(sc.alpha?.mean)) parts.push(`${M.sPct(sc.alpha.mean, 1)} each vs SPY`);
  const tone = finite(sc.alpha?.mean) ? M.tone(sc.alpha.mean) : '';
  return {text: `${parts.join(', ')}${sc.n < 10 ? ' (too few)' : ''}.`, tone: sc.n < 10 ? '' : tone, href: HOME, title: 'ai_ideas.scorecard.all: closed ideas, hit rate and mean alpha against SPY over the same days'};
}

// The analyst's work in one line, with the way to its work log (#3008, owner: "see what he did in the desk part"): when it
// last ran and how its latest ideas post split. Trades and P&L are not here: they are under the strategy.
export function analystWork(desk, now = M.NOW()) {
  const run = (desk?.analyst?.runs?.runs || []).find(r => r && Number.isFinite(Date.parse(r.at)));
  const ideas = desk?.analyst?.ideas, approved = (ideas?.items || []).length, vetoed = (ideas?.vetoed || []).length;
  if (!run && !ideas) return null;
  const failed = /error|crash|skip|rejected/.test(String(run?.status || ''));
  const post = ideas ? `${M.plural(approved + vetoed, 'idea')} in its latest post (${approved} approved, ${vetoed} vetoed)` : 'no ideas post yet';
  return {text: `Analyst work: ${[run && `last run ${M.ago(run.at, now)}${failed ? ' failed' : ''}`, post].filter(Boolean).join(' · ')}.`, tone: failed ? 'warn' : '', href: HOME,
    title: 'The analyst’s runs, ideas and scorecard. Its trades and P&L are under the AI ideas and AI ratings strategies.'};
}

// The lens per page; null when the AI has nothing served, so the answer block renders as before.
export function deskLens(desk, read, now = M.NOW()) {
  const q = analystQuote(read, now), checks = [biasCheck(desk?.agreement, {held: true}), analystWork(desk, now)].filter(Boolean);
  return q || checks.length ? {...(q || {}), checks} : null;
}
export function researchLens(desk) {
  const checks = [biasCheck(desk?.agreement), ideasRecord(desk)].filter(Boolean).slice(0, 1);
  return checks.length ? {checks} : null;
}

// Markets (#2606): the AI's one-word sentiment (`desk.brief.sentiment`) beside the rules' regime label
// (`read.regime.label`), amber when they point opposite ways. A word either side does not place is left out of the verdict.
const AI_SIDE = [[/fear|bear|risk[- ]?off|negative|defensive/i, -1], [/greed|bull|risk[- ]?on|positive|optimis/i, 1]];
const sideOf = word => (AI_SIDE.find(([re]) => re.test(String(word || ''))) || [null, 0])[1];
export function marketsLens(desk, read) {
  const word = typeof desk?.brief?.sentiment === 'string' ? desk.brief.sentiment.trim() : '', label = typeof read?.regime?.label === 'string' ? read.regime.label.trim() : '';
  if (!word || !label) return null;
  const ai = sideOf(word), rules = sideOf(label), opposed = ai && rules && ai !== rules;
  return {checks: [{text: `The AI reads sentiment as ${word.toLowerCase()}; the rules' regime is ${label}${opposed ? ': they point opposite ways' : ''}.`, tone: opposed ? 'warn' : '', href: '#markets',
    title: `AI brief sentiment "${word}" (desk.brief, ${desk.brief.at || 'time unavailable'}) against the regime label "${label}" (market read)`}]};
}
// Trades (#2606): what the AI proposed in its last ideas post and what the risk check did with it.
export function tradesLens(desk, now = M.NOW()) {
  const v = analystView(D.aiAnalyst(desk, now), desk, now), n = v.rows.length;
  if (!n) return null;
  const {filled, sized, reduced} = v.counts, parts = [filled && `${filled} filled`, sized && `${sized} sized, waiting`, reduced && `${reduced} cut to quarter size by the risk check`].filter(Boolean);
  return {checks: [{text: `The AI proposed ${n} idea${n === 1 ? '' : 's'} in its last post${v.ideasAt ? ` (${M.dayIL(v.ideasAt)} ${M.hmIL(v.ideasAt)} IL)` : ''}: ${parts.join(', ')}.`, tone: v.ideasOld ? 'warn' : '', href: HOME}]};
}
