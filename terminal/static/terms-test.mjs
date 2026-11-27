// Plain words (docs/product/ui-spec.md "Rules for every page"): the term map names real Glossary rows, and no page shows the
// desk's jargon in owner copy. Issue #2233 U1. The page cases carry {todo} until their copy moves to terms.js.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import {TERMS, NO_ROW, BANNED, RAW_IDS, GLOSSARY, term, plain, plainRead, verdictWord, modelName} from './terms.js';
import {wikiHash} from './wiki.js';
import * as DV from './desk-view.js';
import {fullDesk, fullData, fullRead, emptyDesk} from './desk-budget-fixture.mjs';
import * as S from './settings.js';
import {analystCall, analystCallHtml} from './analyst-view.js';
import * as V from './v2-views.js';
import {sleeveFilterOptions, sleeveFilterValue} from './v2-research.js';
import {gateWord, verdictLine} from './subject.js';
import {NOW, renderPages, visibleWords, visibleHtml} from './desk-budget-fixture.mjs';

M.setNow(() => Date.parse(NOW));
const glossary = readFileSync(new URL('../../docs/wiki/Glossary.md', import.meta.url), 'utf8');
const rows = glossary.split('\n').filter(l => l.startsWith('|')).slice(2).map(l => l.split('|')[1].trim());

test('every term names a Glossary row, or is listed as having none', () => {
  for (const [key, t] of Object.entries(TERMS)) {
    if (t.wiki === null) assert.ok(NO_ROW.includes(key));
    else assert.ok(rows.includes(t.wiki), `${key}: "${t.wiki}" is no row of docs/wiki/Glossary.md`);
    assert.ok(t.say && t.codes.length, `${key}: a plain word and the jargon it replaces`);
    assert.ok(BANNED.every(re => !re.test(t.say) && !re.test(t.many)), `${key}: its plain words are not themselves jargon`);
  }
});

test('the first use links to the Glossary page; later uses are plain text; hashes and codes stay', () => {
  assert.equal(GLOSSARY, '#system/wiki/Glossary');
  assert.equal(GLOSSARY, wikiHash('Glossary'));
  assert.equal(term('sleeve'), 'strategy');
  assert.equal(term('sleeve', {many: true}), 'strategies');
  assert.equal(term('sleeve', {first: true}), '<a class="term" href="#system/wiki/Glossary" title="Glossary: Sleeve">strategy</a>');
  assert.match(term('kill', {first: true, code: 'kill'}), /title="Glossary: Kill \(latched\) \(kill\)"/);
  assert.match(term('probe', {first: true}), /title="Glossary">test order</);
  assert.throws(() => term('nope'), /no term/);
  // The jargon survives only where it is a route, a data attribute or a hover: those are not words a reader reads.
  assert.deepEqual(visibleWords('<a href="#research/sleeve:etf-sma-trend" data-sleeve="x" title="kill">Strategy</a>'), ['Strategy']);
});

// Every page in each state, every <details> opened, and the Settings page: no jargon word and no raw id in the words a
// reader can see (a route, a data attribute and a title hover may carry them).
const SPAN = 60;
function hits(html, res = BANNED) {
  // The attributes a reader meets without a hover: a phone's cell label (CSS), a screen reader's label.
  const attrs = [...html.matchAll(/(?:data-label|aria-label|placeholder)="([^"]*)"/g)].map(m => m[1]).join(' ');
  const text = (visibleHtml(html) + ' ' + attrs).replace(/<(script|style)\b.*?<\/\1>/gs, ' ').replace(/<[^>]+>/g, ' ').replace(/&[a-z]+;/g, ' ').replace(/\s+/g, ' ');
  return res.flatMap(re => [...text.matchAll(new RegExp(re.source, `${re.flags.replace('g', '')}g`))].map(m => `"${m[0]}" in "…${text.slice(Math.max(0, m.index - SPAN / 2), m.index + SPAN / 2)}…"`));
}
const SETTINGS = {...fullDesk(), settings: {switches: {window_days: 30, switches: {LAB_LIVE_EXECUTE: {kill: true, exercised: {at: NOW, within_days: true}}, OKX_PERPS_TRADE: {kill: true}}}}};
const pages = [...renderPages(), {page: 'settings', state: 'full', html: S.settingsPage(SETTINGS, {})}, {page: 'settings', state: 'empty', html: S.settingsPage(emptyDesk(), {})}];
for (const {page, state, html} of pages) {
  test(`no jargon and no raw id in owner copy: ${page}, ${state}`, () => {
    const found = hits(html, [...BANNED, ...RAW_IDS]);
    assert.equal(found.length, 0, `${page} (${state}) shows ${found.length} jargon words or raw ids, first: ${found[0]}`);
  });
}

test('the Settings drill line names the switch in words and keeps its env name in the hover', () => {
  const html = S.drillLine(SETTINGS.settings.switches);
  assert.match(html, /Last emergency stop drill: .*<span title="LAB_LIVE_EXECUTE">send paper orders<\/span>/);
});

test('an analyst read shows its model and its sources in words, not ids, paths or ISO times', () => {
  const read = fullRead();
  read.session_summary.analyst.sources.push({n: 2, headline: `Desk market read (/api/market_read) at ${NOW}`, source: 'desk', at: NOW});
  read.session_summary.analyst.points[0].refs = [1, 2];
  const text = visibleWords(analystCallHtml(analystCall(read, Date.parse(NOW))).replaceAll('<details class="ac-step">', '<details class="ac-step" open>')).join(' ');  // a reason's sources show when it is opened
  assert.match(text, /Gemini 3\.5 Flash/);
  assert.match(text, /Desk market read at \d{2} \w{3} \d{2}:\d{2} IL/);
  assert.deepEqual(RAW_IDS.filter(re => re.test(text)), []);
});

test('plain() puts served text in plain words, keeps capitals, leaves ids and numbers alone', () => {
  assert.equal(plain('AI ideas sleeve kill latched at its 15% rule'), 'AI ideas strategy loss limit hit at its 15% rule');
  assert.equal(plain('Sleeve <x> killed'), 'Strategy <x> stopped');
  assert.equal(plain('KILL'), 'LOSS LIMIT');
  assert.equal(plain('asset_fair:KXWTI stop latched: early stop'), 'asset_fair:KXWTI stop locked: early stop');
  assert.equal(plain('Deflated Sharpe 0.60, fill NAV, model NAV and NAV'), 'Luck-adjusted Sharpe 0.60, actual value, planned value and value');
  assert.equal(plain('Last kill-switch drill; 2 of 6 switches'), 'Last emergency stop drill; 2 of 6 switches');
  assert.equal(plain('shadow-only scanners; records a shadow study; 3 probes'), 'tracked-only scanners; records a tracked study; 3 test orders');
  assert.equal(plain('Incubation share 10%; incubate; holdout t'), 'Trial share 10%; on trial; unseen-data test t');
  assert.equal(plain('orphan positions, ATR stop'), 'unowned positions, volatility stop');
  assert.equal(plain(null), null);
  assert.ok(BANNED.every(re => !re.test(plain('sleeve kill probe DSR NAV shadow incubate holdout orphan ATR latched Kill SLEEVES'))));
});

test('verdict codes and model ids read as words', () => {
  assert.equal(verdictWord('INCUBATE'), 'ON TRIAL');
  assert.equal(verdictWord('SHADOW'), 'TRACKED');
  assert.equal(verdictWord('PASS'), 'PASS');
  assert.equal(modelName('vertex:google/gemini-3.5-flash'), 'Gemini 3.5 Flash');
  assert.equal(modelName('claude-sonnet-5-5'), 'Claude Sonnet 5.5');
  assert.equal(modelName(null), '');
});

// Row 8 of the 2026-11-11 review: one display name per strategy, every number with a unit, singular for one.
test('a strategy the service lists by its id alone still has one readable name everywhere', () => {
  M.setServedShort({alphas: [{id: 'credit-spread-equity-filter', name: 'credit-spread-equity-filter', short: 'credit-spread-equity-filter'}, {id: 'etf-sma-trend', short: 'ETF trend'}]});
  assert.equal(M.shortName('credit-spread-equity-filter'), 'Credit filter');
  assert.equal(M.shortName('etf-sma-trend'), 'ETF trend');
  M.setServedShort({alphas: []});
  const desk = fullDesk();
  desk.alphas.push({id: 'credit-spread-equity-filter', name: 'credit-spread-equity-filter', short: 'credit-spread-equity-filter', state: 'PASS', allocation: 0.1, venue: 'alpaca', risk: {kill: -0.25, kill_basis: 'rule', drawdown: -0.03, as_of: NOW}});
  const text = visibleWords(DV.deskPage(desk, fullData(), {})).join(' ');
  assert.doesNotMatch(text, /credit-spread-equity-filter/);
});

test('counts carry their unit: "1 share", "12 shares", a signed driver size, a coin by its symbol', () => {
  assert.equal(M.unitWord(1, 'shares'), 'share');
  assert.equal(M.unitWord(-1, 'shares'), 'share');
  assert.equal(M.unitWord(12, 'shares'), 'shares');
  assert.equal(M.unitWord(1, 'contracts'), 'contract');
  assert.equal(M.unitWord(5, 'coins', 'PEPE/USD'), 'PEPE');
  assert.equal(M.signedSize(-419.02, 'coins', 'PEPE/USD'), '−419.02 PEPE');
  assert.equal(M.signedSize(1, 'shares', '', 0), '+1 share');
  assert.equal(M.signedSize(-30, 'shares', '', 0), '−30 shares');
});

test('a test order fill names its strategy "Test order", not the served tag', () => {
  assert.equal(M.shortName('probe'), 'Test order');
  assert.equal(M.orderWhy({tag: 'probe'}, []).label, 'test order');
});

test('Research names a strategy as every other page does, and its verdict in words', () => {
  M.setServedShort({alphas: []});
  const desk = fullDesk();
  desk.alphas.push({id: 'credit-spread-equity-filter', name: 'Credit spread equity filter', state: 'PASS', allocation: 0.1, venue: 'alpaca', risk: {kill: -0.25, kill_basis: 'rule', drawdown: -0.03, as_of: NOW}});
  const html = V.sleevesPanel(desk, {read: null});
  const text = visibleWords(html).join(' ');
  assert.match(text, /ETF trend/);
  assert.match(text, /Credit filter/);
  assert.doesNotMatch(text, /ETF SMA trend|Credit spread equity filter/);
  assert.match(text, /ON TRIAL/);
  assert.equal(verdictLine(gateWord('INCUBATE')).label, 'ON TRIAL');
});

test('every option of the Research filter menu leaves at least one row', () => {
  const desk = fullDesk();
  desk.alphas.push({id: 'perp-funding-carry', name: 'perp-funding-carry', state: 'RESEARCH', venue: 'binance', venues: [{id: 'binance', role: 'execute'}, {id: 'okx', role: 'execute'}]});
  const options = sleeveFilterOptions(desk.alphas).flatMap(o => o.options || [o]);
  assert.ok(options.length > 3);
  for (const o of options) {
    const rows = M.filterAlphas(desk.alphas, sleeveFilterValue(o.value === 'all' ? 'all:' : o.value));
    assert.ok(rows.length > 0, `${o.label} lists no row`);
  }
  const binance = options.find(o => /^Binance/.test(o.label));
  assert.match(binance.label, /\(not traded\)/);
  assert.ok(options.every(o => !/INCUBATE|SHADOW|\(Strategy\)/.test(o.label)), options.map(o => o.label).join(' | '));
});

test('plainRead puts the desk\'s own words in plain ones and leaves English the news may use', () => {
  assert.equal(plainRead('The trend sleeve rebalances; fill NAV and DSR hold'), 'The trend strategy rebalances; actual value and luck-adjusted Sharpe hold');
  assert.equal(plainRead('reports of a probe into the CEO; a shadow banking scare; a holdout vote'), 'reports of a probe into the CEO; a shadow banking scare; a holdout vote');
});

test('AI position reviews and the method basis read in plain words', () => {
  const html = DV.reviewExceptions({reviews: {at: NOW, counts: {keep: 14, orphan: 2}, folded: [{n: 2, verdict: 'orphan', symbols: ['BTC', 'ETH'], why: 'Dust owned by no strategy; the crypto sleeves split'}],
    flagged: [{symbol: 'NVDA', venue: 'alpaca', verdict: 'orphan', why: 'no sleeve owns it'}], exits: {}, summary: 'The shadow list is empty'}});
  const text = visibleWords(html.replaceAll('<details', '<details open')).join(' ');
  assert.deepEqual(BANNED.filter(re => re.test(text)), [], text);
  assert.match(text, /2 unowned/);
});
