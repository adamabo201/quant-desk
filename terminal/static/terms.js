// Plain words for the desk's jargon: the one place a plain word is chosen (docs/product/ui-spec.md "Rules for every page",
// owner direction 2026-11-09 and 2026-11-11). Owner copy says `say`; the first use on a page links to the Glossary
// (docs/wiki/Glossary.md, served at #system/wiki/Glossary); terms-test.mjs fails if a code word is visible.
// Only visible copy changes: route hashes, data-* attributes, CSS classes, API fields and strategy ids keep the code
// word, and a title hover may name it.
// The Glossary page's hash (wiki.js wikiHash('Glossary'); terms-test.mjs checks they agree). Not imported: wiki.js loads v2-model.js, which uses this module.
import {esc} from './units.js';

// key -> {say: plain word, many: its plural, wiki: the Glossary row's first-column word (null: no row yet),
//         codes: the jargon it replaces}.
export const TERMS = {
  sleeve: {say: 'strategy', many: 'strategies', wiki: 'Sleeve', codes: [/\bsleeves?\b/i]},
  kill: {say: 'loss limit', many: 'loss limits', wiki: 'Kill (latched)', codes: [/\bkill(?:s|ed|ing)?\b/i, /\blatched\b/i]},
  probe: {say: 'test order', many: 'test orders', wiki: null, codes: [/\bprobes?\b/i]},
  dsr: {say: 'luck-adjusted Sharpe', many: 'luck-adjusted Sharpe', wiki: 'DSR', codes: [/\bDSR\b/, /\bDeflated Sharpe\b/i]},
  modelNav: {say: 'planned value', many: 'planned value', wiki: 'Model NAV / fill NAV', codes: [/\bmodel NAV\b/i]},
  fillNav: {say: 'actual value', many: 'actual value', wiki: 'Model NAV / fill NAV', codes: [/\bfill NAV\b/i]},
  nav: {say: 'value', many: 'value', wiki: 'Model NAV / fill NAV', codes: [/\bNAV\b/]},
  shadow: {say: 'tracked, not traded', many: 'tracked, not traded', wiki: 'Shadow', codes: [/\bshadow(?:s|ed)?\b/i]},
  incubate: {say: 'on trial (10%)', many: 'on trial (10%)', wiki: 'INCUBATE', codes: [/\bincubat\w*/i]},
  holdout: {say: 'unseen-data test', many: 'unseen-data tests', wiki: 'Holdout', codes: [/\bholdouts?\b/i]},
  orphan: {say: 'position no strategy owns', many: 'positions no strategy owns', wiki: null, codes: [/\borphan\w*/i]},
  atr: {say: 'volatility', many: 'volatility', wiki: null, codes: [/\bATR\b/]},
};
// Terms the Glossary has no row for yet: the link names the page, not a row (docs/wiki/Glossary.md is the docs PR's).
export const NO_ROW = Object.keys(TERMS).filter(k => TERMS[k].wiki === null);
export const BANNED = Object.values(TERMS).flatMap(t => t.codes);
// Raw ids that are no words either (2026-11-11 review, row 12): an env var name, a model id with its provider, an endpoint
// path, an ISO timestamp, Kalshi's "odds 95¢". The hover and the Settings detail rows may carry them; visible copy may not.
export const RAW_IDS = [/\bLAB_[A-Z0-9_]{3,}\b/, /\b(?:vertex|openai|anthropic|google):[\w./-]+/i, /\/api\/[a-z_]+/, /\b\d{4}-\d\d-\d\dT\d\d:\d\d/, /\bodds \d+¢|\d+¢ Kalshi odds/i];
export const GLOSSARY = '#system/wiki/Glossary';

// The plain word. {first} links it to the Glossary (once per page, by the caller); {many} the plural; {code} the
// served word, shown only in the hover.
export function term(key, {first = false, many = false, code = ''} = {}) {
  const t = TERMS[key];
  if (!t) throw new Error(`terms.js: no term "${key}"`);
  const say = many ? t.many : t.say;
  if (!first) return say;
  const row = t.wiki ? `Glossary: ${t.wiki}` : 'Glossary';
  return `<a class="term" href="${GLOSSARY}" title="${esc(code ? `${row} (${code})` : row)}">${esc(say)}</a>`;
}

// Served free text (an analyst read, a journal decision, an alert) arrives in the desk's own words; `plain` puts it in the
// plain ones before it is shown. Only text goes through it, never a route, an id or an attribute. Capitals follow the word
// replaced ("Sleeve" -> "Strategy"); a verdict code ("INCUBATE") is `verdictWord`'s.
const REWRITES = [
  [/\bdeflated sharpe(?: ratio)?\b|\bDSR\b/gi, 'luck-adjusted Sharpe'],
  [/\bfill NAV\b/gi, 'actual value'], [/\bmodel NAV\b/gi, 'planned value'], [/\bNAV\b/g, 'value'],
  [/\bkill[- ]switch(es)?\b/gi, (m, s) => `emergency stop${s ? 's' : ''}`], [/\bkilled\b/gi, 'stopped'],
  [/\b(?:latched kill|kill latched)\b/gi, 'loss limit hit'], [/\bkills\b/gi, 'loss limits'], [/\bkill\b/gi, 'loss limit'], [/\blatched\b/gi, 'locked'],
  [/\bsleeves\b/gi, 'strategies'], [/\bsleeve\b/gi, 'strategy'],
  [/\bprobes\b/gi, 'test orders'], [/\bprobe\b/gi, 'test order'],
  [/\bshadow-only\b/gi, 'tracked-only'], [/\bshadowed\b|\bshadow\b/gi, 'tracked'],
  [/\bincubation\b/gi, 'trial'], [/\bincubated?\b/gi, 'on trial'],
  [/\bholdouts?\b/gi, m => /s$/i.test(m) ? 'unseen-data tests' : 'unseen-data test'],
  [/\borphan\w*/gi, 'unowned'], [/\bATR\b/g, 'volatility'],
  // "Bitcoin 20-day trend -18.4% 20d" names the window twice in two spellings: the figure keeps "20-day" when the text has it.
  [/(\d%)\s+(\d+)d(?![\w-])/g, (m, v, n, ...rest) => rest.at(-1).includes(`${n}-day`) ? v : `${v} over ${n} days`],
];
const keepCase = (from, to) => from.length > 3 && from === from.toUpperCase() && /[A-Z]/.test(from) ? to.toUpperCase() : /^[A-Z][a-z]/.test(from) ? to[0].toUpperCase() + to.slice(1) : to;
// Words that are English as well (probe, shadow, kill, holdout, orphan): an analyst's read quotes the news, so `plainRead` leaves them.
const ENGLISH = /probe|shadow|kill|holdout|orphan|latched/i;
const apply = (text, rules) => rules.reduce((s, [re, to]) => s.replace(re, (m, ...g) => keepCase(m, typeof to === 'function' ? to(m, ...g) : to)), text);
export function plain(text) {
  if (typeof text !== 'string') return text;
  return apply(text, REWRITES);
}
export const plainRead = text => typeof text === 'string' ? apply(text, REWRITES.filter(([re]) => !ENGLISH.test(re.source))) : text;
// A verdict code as the reader sees it; PASS, FAIL, AI and the like are already plain.
const VERDICT_WORDS = {INCUBATE: 'ON TRIAL', SHADOW: 'TRACKED', AI: 'AI PAPER'};
export const verdictWord = code => VERDICT_WORDS[code] || code;
// A model id as served ("vertex:google/gemini-3.5-flash", "claude-sonnet-5-5") as a name a person says ("Gemini 3.5 Flash").
export function modelName(id) {
  if (typeof id !== 'string' || !id.trim()) return '';
  const tail = id.trim().split(/[/:]/).pop().replace(/-(?=\d+-\d+\b)/g, '-').replace(/(\d)-(\d)/g, '$1.$2');
  if (!tail.includes('-')) return tail;  // a bare id ("m", "gpt") is shown as served
  return tail.split('-').map(w => /^\d/.test(w) ? w : w[0].toUpperCase() + w.slice(1)).join(' ');
}
