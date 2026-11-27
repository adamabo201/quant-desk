// Markets cuts and text fixes (trader-lens audit 2026-11-24, batch 1b of #3612): the options read (VOL), the tokenized tab and
// the Polymarket legs are gone from the page; one regime-score format; the VIX move carries its unit and basis and is not
// shown as today's while its quote source is down; sector names are the sector; "the market it read" and "20-day ... 20d" are gone.
import {readFileSync} from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import {plainRead} from './terms.js';
import {indexCard, regimeCell, scoreChange, marketBookLine, marketSectorRow, regimeHistory, regimeChartSvg} from './v2-markets.js';

const DIR = new URL('./fixtures/markets-2026-11-14/', import.meta.url);
const fixture = name => JSON.parse(readFileSync(new URL(`${name}.json`, DIR), 'utf8'));
const NOW = Date.parse('2026-11-14T20:41:00Z');
M.setNow(() => NOW);
const desk = fixture('desk'), read = fixture('market_read');
const text = h => h.replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
const page = (extra = {}) => V.marketsPage(desk, read, {board: 'crypto', moreContext: true, ...extra}, undefined, {payload: fixture('bars_spy63')});

test('no options read, no Polymarket legs, no tokenized tab, no stray heading; nothing fetches their routes', () => {
  const html = page({board: 'tokenized'});
  assert.doesNotMatch(html, /market-vol|data-block="vol"|vol-card|Shadow book|poly-shadow|Polymarket legs|tokenized-table|Tokenized Overnight|The market it read|mk-state-h/);
  assert.match(html, /data-board="crypto"[^>]*>Crypto</);
  assert.match(html, /data-board="events"[^>]*>Events</);
  const src = ['v2.js', 'v2-markets.js', 'workspace.js'].map(f => readFileSync(new URL(f, import.meta.url), 'utf8')).join('\n');
  assert.doesNotMatch(src, /api\/vol|poly-shadow|polyShadow|'VOL'/);
});

test('the regime score reads the same in the strip, the headline, the chart and the table total', () => {
  const r = {...read, regime: {...read.regime, label: 'risk-off', score: -99.9, score_change: -3}};
  assert.equal(regimeCell(r).value, '−100');
  const html = V.marketsPage(desk, r, {board: 'crypto'});
  assert.match(text(html), /Risk-off at −100\./);
  assert.doesNotMatch(text(html), /−99\.9/);
  assert.match(V.regimeSentence({...r.regime, label: 'risk-off', score: -99.9}), /−100/);
});

test('a regime change of nothing says unchanged, a move says points, never a bare "0"', () => {
  assert.equal(scoreChange({score_change: 0, score_prev_session: '2026-11-12'}), 'unchanged since the 12 Nov session');
  assert.equal(scoreChange({score_change: -4, score_prev_session: '2026-11-12'}), '−4 pts since the 12 Nov session');
  assert.equal(scoreChange({}), '');
  assert.match(regimeCell({regime: {...read.regime, score_change: 0}}).delta.basis, /^unchanged since/);
});

test('the VIX move carries its unit and basis; while the quote source is down it is the last close, uncoloured and flagged', () => {
  const ok = indexCard('VIX', read, desk);
  assert.equal(ok.change, '+0.60 pts');
  assert.equal(ok.changeBasis, '13 Nov close vs prior');
  assert.equal(ok.tone, 'down');
  assert.equal(ok.warn, false);
  const intraday = indexCard('VIX', {...read, gauges: {vix: {...read.gauges.vix, intraday: true}}}, desk);
  assert.equal(intraday.changeBasis, 'vs prior close');
  const bad = {...read, sources: [...(read.sources || []), {error: 'cboe_quotes: URLError: timed out'}]};
  const down = indexCard('VIX', bad, desk);
  assert.equal(down.changeBasis, '13 Nov close, quote failed');
  assert.equal(down.tone, '');
  assert.equal(down.warn, true);
  const html = V.indexStrip(bad, desk, {});
  assert.match(html, /data-stat="VIX"[^>]*>[\s\S]*?is-warn|is-warn[\s\S]*?data-stat="VIX"/);
  assert.match(text(html), /\+0\.60 pts 13 Nov close, quote failed/);
});

test('sectors read as the sector with its ticker, not the fund name or a clipped word', () => {
  const html = marketSectorRow(read);
  assert.match(text(html), /Technology · XLK/);
  assert.match(text(html), /Consumer discretionary · XLY/);
  assert.doesNotMatch(text(html), /Select Sector SPDR|\bTech\b|\bComms\b|\bProperty\b/);
});

test('20-day and 20d are not both in one sentence', () => {
  assert.equal(plainRead('Stocks split, crypto split; Bitcoin 20-day trend -18.4% 20d'), 'Stocks split, crypto split; Bitcoin 20-day trend -18.4%');
  assert.equal(plainRead('Equity breadth (+4.6% 20d) supports risk'), 'Equity breadth (+4.6% over 20 days) supports risk');
  assert.equal(plainRead('SMA 20d'), 'SMA 20d');
});

test('the regime chart shades the two zones, keeps 90 days and says where a shorter history starts', () => {
  const r = read.regime, hist = regimeHistory(r);
  const svg = regimeChartSvg(hist, r);
  assert.match(svg, /class="rg-zone-on"/);
  assert.match(svg, /class="rg-zone-off"/);
  const at = d => new Date(NOW - d * 86400e3).toISOString();
  const long = {...r, score_history: [200, 120, 89, 30, 0].map((d, i) => ({at: at(d), score: i}))};
  assert.deepEqual(regimeHistory(long).map(p => p.score), [2, 3, 4], 'older than 90 days is off the chart');
  assert.match(text(page()), /History since 03 Nov\./);
});

test('what the regime means for the book: the served for-our-book rows with the strategies that trade each symbol, once per sentence', () => {
  const line = text(marketBookLine(read, desk));
  assert.match(line, /^For our book: SPY \(traded by [^)]*ETF trend[^)]*\), EFA \(traded by ETF trend\)/);
  assert.equal((line.match(/Long into a split stocks market/g) || []).length, 1);
  const own = text(marketBookLine({...read, mood: {...read.mood, for_us: [{symbol: 'SPY', text: 'SPY stays long; it exits below its 200-day average'}]}}, desk));
  assert.match(own, /^For our book: SPY \(traded by [^)]*\) · stays long; it exits below/, 'the ticker is not said twice');
  assert.equal(marketBookLine({...read, mood: {...read.mood, for_us: []}}, desk), '');
  assert.equal(marketBookLine(null, null), '');
  assert.match(page(), /data-book-line/);
});

test('the "For our book" fold opens with the page', () => {
  assert.match(page(), /data-market-disclosure="state-notes" open><summary>For our book/);
});
