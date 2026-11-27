// The Markets page adds up (plan .claude/plans/2026-11-14-markets-page-rework.md, issue #2835): render `marketsPage` on a
// recorded production payload (fixtures/markets-2026-11-14/, a closed-market Saturday) and check, from the rendered
// markup, that one quantity has one value, one basis and one meaning. Each case belongs to one finding of the audit.
// KNOWN lists the findings not yet fixed: their case must fail, and a KNOWN entry whose case passes fails the suite, so
// the step that fixes a finding removes its entry.
import {readFileSync} from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as E from './economy.js';
import {marketsPage} from './v2-views.js';

const DIR = new URL('./fixtures/markets-2026-11-14/', import.meta.url);
const fixture = name => JSON.parse(readFileSync(new URL(`${name}.json`, DIR), 'utf8'));
const NOW = Date.parse('2026-11-14T20:41:00Z');  // when the payloads were recorded
M.setNow(() => NOW);

const desk = fixture('desk'), read = fixture('market_read');
const ui = {board: 'crypto', moreContext: true, priceSymbol: 'SPY', priceRange: '1D', priceMode: 'line',
  index: {SPY: fixture('bars_spy30'), QQQ: fixture('bars_qqq30'), BTC: fixture('bars_btc30')}, fills: {items: fixture('fills_spy').items},
  econ: E.econSections(desk, read, {macro: fixture('macro'), nowcasts: fixture('nowcasts'), fed: fixture('fed'), errors: {}}, NOW)};
const html = marketsPage(desk, read, ui, undefined, {payload: fixture('bars_spy63')});
const unescape = s => s.replace(/&amp;/g, '&').replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>');
const textOf = s => unescape(s.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim();
const text = textOf(html);
const num = s => Number(String(s).replace(/[−–]/g, '-').replace(/,/g, '').replace(/^\+/, ''));
const must = (value, what) => { if (value === null || value === undefined) throw new Error(`the page no longer renders ${what}: the case cannot judge it`); return value; };
const tables = () => [...html.matchAll(/<table([^>]*)>([\s\S]*?)<\/table>/g)].map(m => ({id: m[1].match(/id="([^"]*)"/)?.[1] || '', html: m[2]}));
const table = id => must(tables().find(t => t.id === id), `table #${id}`);
const rowsOf = (t, section = 'tbody') => [...(t.html.match(new RegExp(`<${section}[^>]*>([\\s\\S]*?)</${section}>`))?.[1] || '').matchAll(/<tr[^>]*>([\s\S]*?)<\/tr>/g)]
  .map(r => ({html: r[0], cells: [...r[1].matchAll(/<t[dh]([^>]*)>([\s\S]*?)<\/t[dh]>/g)].map(c => ({attrs: c[1], text: textOf(c[2]), drawn: /<svg|role="img"/.test(c[2])}))}));

// --- finding 1: one close per symbol and session across the strip and the chart caption.
function closes() {
  const strip = sym => {
    const m = text.match(new RegExp(`${sym} · [A-Za-z0-9&. ]+? ([\\d,]+\\.\\d+) [−+-][\\d.]+% (\\d+ \\w+) session`));
    return must(m, `the ${sym} tile`) && {price: num(m[1]), session: m[2], where: 'strip'};
  };
  const asDay = iso => M.dayIL(`${iso}T12:00:00Z`);
  const out = {SPY: [strip('SPY')], QQQ: [strip('QQQ')]};
  const cap = must(text.match(/(\d+) recorded points · [\d-]+ session → (\d{4}-\d{2}-\d{2}) session · latest ([\d,]+\.\d+)/), 'the chart caption');
  out.SPY.push({price: num(cap[3]), session: asDay(cap[2]), where: 'chart caption'});
  return out;
}
function oneClose() {
  const bad = [];
  for (const [sym, list] of Object.entries(closes())) {
    const sessions = [...new Set(list.map(c => c.session))];
    if (sessions.length !== 1) { bad.push(`${sym}: sessions differ (${list.map(c => `${c.where} ${c.session}`).join(', ')})`); continue; }
    if (new Set(list.map(c => c.price)).size > 1) bad.push(`${sym} ${sessions[0]}: ${list.map(c => `${c.where} ${c.price}`).join(' vs ')}`);
  }
  return bad;
}

// --- finding 3: the Market state total row prints the sum of the scored rows above it.
function stateTotal() {
  const t = table('market-state');
  const pts = rowsOf(t).map(r => num(must(r.cells.find(c => /c-pts/.test(c.attrs)), 'a points cell').text));
  const total = num(must(rowsOf(t, 'tfoot')[0]?.cells[1]?.text, 'the total row'));
  const sum = Math.round(pts.reduce((a, b) => a + b, 0) * 10) / 10;
  // The total prints as the headline's whole number; the rows keep their one decimal, so they agree to half a point.
  return Math.abs(sum - total) <= 0.5 && Number.isInteger(total) ? [] : [`the rows add to ${sum.toFixed(1)}, the total row prints ${total}`];
}

// --- finding 4: the regime score is the total, not also a watched input.
function scoreListedAgain() {
  return rowsOf(table('market-state-watched')).filter(r => /regime score/i.test(r.cells[0].text)).map(r => `watched input "${r.cells[0].text}"`);
}

// --- finding 5: "Conviction" has one meaning (one tooltip text) on the page.
function convictionMeanings() {
  const meanings = new Set(), stack = [];
  for (const [, closing, tag, attrs, chunk] of html.matchAll(/<(\/)?([a-zA-Z][\w-]*)([^>]*)>|([^<]+)/g)) {
    if (tag) {
      const title = attrs?.match(/title="([^"]*)"/)?.[1];
      if (closing) stack.pop();
      else if (!/\/$/.test(attrs) && !['br', 'img', 'input', 'path', 'i'].includes(tag)) stack.push(title === undefined ? null : unescape(title));
      if (title !== undefined && /conviction/i.test(title)) meanings.add(unescape(title));
    } else if (chunk && /conviction/i.test(chunk)) {
      const title = [...stack].reverse().find(t => t !== null);
      meanings.add(title ?? unescape(chunk).trim());
    }
  }
  return meanings.size > 1 ? [...meanings].map(m => m.slice(0, 80)) : [];
}

// --- finding 10: the chart caption says one age and does not count test orders.
function captionAge() {
  const feed = text.match(/through (\d+ \w+) ago/), last = text.match(/last recorded (\d+\w+) ago/);
  const bad = [];
  if (feed && last) bad.push(`two ages: "through ${feed[1]} ago" and "last recorded ${last[1]} ago"`);
  if (/test-order legs? not drawn/.test(text)) bad.push('a test-order leg count in the fills caption');
  return bad;
}

// --- finding 12: nothing empty is drawn as content: no all-dash table column, no run of identical status lines.
function emptyContent() {
  const bad = [];
  for (const t of tables()) {
    const head = [...(t.html.match(/<thead>([\s\S]*?)<\/thead>/)?.[1] || '').matchAll(/<th[^>]*>([\s\S]*?)<\/th>/g)].map(h => textOf(h[1]));
    const body = rowsOf(t);
    if (body.length < 2) continue;
    head.forEach((h, i) => {
      if (i && body.every(r => !r.cells[i]?.drawn && /^(—|-|\+?\$?0\.00%?)?$/.test(r.cells[i]?.text ?? ''))) bad.push(`column "${h}" of ${t.id || 'a table'} is empty in every row`);
    });
  }
  const status = [...text.matchAll(/\b[A-Z]{2,5}: ok · ([^·]+) · ([^·]+) · history\/input coverage (\d+ of \d+)/g)].map(m => m.slice(1).join('|'));
  const run = Object.values(status.reduce((a, s) => ({...a, [s]: (a[s] || 0) + 1}), {})).sort((a, b) => b - a)[0] || 0;
  if (run >= 3) bad.push(`${run} identical status lines under Sectors`);
  return bad;
}

// --- the index tile names the feed the payload names (issue #2843): a completed session's close is the consolidated tape's
// when the payload says `alpaca-sip`, IEX when it says `alpaca-iex`; a feed the payload does not name is never printed.
function tileFeed() {
  const words = {'alpaca-sip': 'consolidated tape', 'alpaca-iex': 'IEX'}, bad = [];
  for (const sym of ['SPY', 'QQQ']) {
    const lean = must(read.today.leanings.find(l => l.asset === sym), `the ${sym} leaning`), feed = lean.today_metric?.source;
    const label = must(html.match(new RegExp(`data-stat="${sym}"[^>]*data-tip="[^"]*?basis: ([^\n"]*)`))?.[1], `the ${sym} tile's basis`);
    const want = words[feed];
    if (!want) bad.push(`${sym}: the payload names no known feed (${feed}); the label must name none, it prints "${label}"`);
    else if (!label.includes(want)) bad.push(`${sym}: the payload feed is ${feed}, the tile prints "${label}"`);
    if (Object.values(words).some(w => w !== want && label.includes(w))) bad.push(`${sym}: the tile names a feed the payload does not: "${label}"`);
  }
  return bad;
}

const CASES = {1: oneClose, 3: stateTotal, 4: scoreListedAgain, 5: convictionMeanings, 10: captionAge, 12: emptyContent, 'tile-feed': tileFeed};
// Findings 2, 7, 9 and 11 have no case here: 2 and 9 are guarded by their own steps' tests (R, O), 7 is a data check (V) and 11
// waits for the owner's answer (plan "Owner question").
// Finding 1 (step P): the recorded SPY and QQQ today_price/today_pct (754.27/-0.3817, 680.01/-1.1893, IEX) are replaced by
// what the fixed lab/desk/regime.py serves for the 13 Nov session, the last two closes of bars_spy30 and bars_qqq30 (SIP):
// 754.37 over 757.12 = -0.3632%, 679.89 over 688.17 = -1.2032%.
const KNOWN = {
};

test('the fixture renders the closed-market page the owner complained about', () => {
  assert.match(text, /Analyst read, written 13 Nov 22:31 IL \(24h ago\)/);
  assert.match(text, /SPY · S&P 500 754\.37/);
  assert.ok(html.includes('id="market-state"') && !html.includes('id="tokenized-table"') && !text.includes('Shadow book'));
});

test('every KNOWN entry names a case', () => {
  for (const n of Object.keys(KNOWN)) assert.ok(CASES[n], `KNOWN ${n} has no case`);
});

for (const [n, check] of Object.entries(CASES)) {
  test(`${/^\d+$/.test(n) ? `finding ${n}` : n}: ${KNOWN[n] ? 'still open (KNOWN)' : 'holds'}`, () => {
    const bad = check();
    if (KNOWN[n]) assert.ok(bad.length, `finding ${n} now passes: remove it from KNOWN (${KNOWN[n]})`);
    else assert.deepEqual(bad, [], `finding ${n} is broken again`);
  });
}
