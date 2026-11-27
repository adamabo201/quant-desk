// One home per figure (#2360): the registry of the figures two views show
// (terminal/figures.json) names functions that exist, no page subtracts a registered figure, and the contradictions of the
// 2026-11-12 live review stay fixed: a tile's mark and move share one dated basis, the analyst's frozen score is said
// beside the live one, paused sleeves are neither live nor ranked against their kill (one ranking on Desk and Research),
// and System counts an unread venue apart and prints an HTML error page as one line.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as V from './v2-views.js';
import {indexCard, regimeCell, scoreChange} from './v2-markets.js';
import {analystCall, analystCallHtml} from './analyst-view.js';
import {researchModel, researchStats, experimentsCount, sleevesPanel} from './v2-research.js';

const NOW = '2026-11-12T09:20:00Z', now = Date.parse(NOW);
M.setNow(() => now);
const src = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const FIGURES = JSON.parse(readFileSync(new URL('../figures.json', import.meta.url), 'utf8'));

// ---------------------------------------------------------------- the registry
test('every page function the registry names exists, and no two figures share a label', () => {
  for (const f of FIGURES) for (const s of f.shown_by) {
    const [file, fn] = s.split(':');
    assert.match(src(`./${file}`), new RegExp(`(function|const) ${fn}\\b`), `${f.id}: ${s}`);
  }
  const labels = FIGURES.map(f => f.label);
  assert.equal(new Set(labels).size, labels.length);
});
test('no page module subtracts the prior regime score: the change is served (regime.score_change)', () => {
  const modules = [...new Set(FIGURES.flatMap(f => f.shown_by.map(s => s.split(':')[0])))];
  for (const file of modules) assert.doesNotMatch(src(`./${file}`), /score\s*-\s*[\w?.]*score_prev\b/, file);
});

test('no page module recomputes a drawdown or a NAV level: the loss limit level and the fill NAV are served (#2363)', () => {
  const modules = [...new Set(FIGURES.flatMap(f => f.shown_by.map(s => s.split(':')[0]))), 'v2-model.js', 'v2-charts.js', 'v2-research.js', 'desk-model.js'];
  const rederived = [/journal\.peak/, /\bnav\s*\/\s*(?:\w+\.)?peak\s*-\s*1/, /\bpeak\s*\*\s*\(\s*1\s*\+\s*[\w.?]*kill/, /\?\s*1\s*\+\s*v\s*:\s*null/, /drawdown\s*\/\s*(?:\w+\.)?kill\b/];
  for (const file of modules) for (const re of rederived) assert.doesNotMatch(src(`./${file}`), re, `${file}: ${re}`);
});

// ---------------------------------------------------------------- row 1: one mark and one basis per tile
const spyRead = lean => ({at: NOW, today: {leanings: [{asset: 'SPY', symbol: 'SPY', ...lean}]}});
const bars = {SPY: {bars: [{t: '2026-11-10T05:00:00Z', c: 750}, {t: '2026-11-11T05:00:00Z', c: 759.81}].map(b => ({t: Date.parse(b.t) / 1000, o: b.c, h: b.c, l: b.c, c: b.c}))}};
test('row 1: a closed session\'s move is printed with that session\'s close and its date, never as "day"', () => {
  const c = indexCard('SPY', spyRead({today_pct: 1.3, today_basis: 'session', today_price: 759.81, today_session: '2026-11-11', today_metric: {status: 'ok'}}), {}, bars);
  assert.equal(c.price, M.price(759.81));
  assert.equal(c.change, M.sPct(0.013));
  assert.equal(c.changeBasis, '11 Nov session');
  assert.equal(c.asof, '11 Nov close');
});
test('row 1: in regular hours the tile is the latest trade against the prior close, both from the read', () => {
  const c = indexCard('SPY', spyRead({today_pct: -0.5, today_basis: 'intraday', today_price: 756.02, today_session: '2026-11-12', today_metric: {status: 'ok', observed_newest: NOW}}), {}, bars);
  assert.equal(c.price, M.price(756.02));
  assert.equal(c.changeBasis, 'vs prior close');
  assert.match(c.source, /latest trade/);
});
test('row 1: the tile source names the feed the payload names, and none it does not (#2843)', () => {
  const src = (lean, b = bars) => indexCard('SPY', spyRead({today_pct: 1.3, today_price: 759.81, today_session: '2026-11-11', ...lean}), {}, b).source;
  const session = {today_basis: 'session'};
  assert.equal(src({...session, today_metric: {status: 'ok', source: 'alpaca-sip'}}), 'session close, consolidated tape');
  assert.equal(src({...session, today_metric: {status: 'ok', source: 'alpaca-iex'}}), 'session close, IEX');
  assert.equal(src({...session, today_metric: {status: 'ok'}}), 'session close', 'no feed named: none printed');
  assert.equal(src({today_basis: 'intraday', today_metric: {status: 'ok', source: 'alpaca-iex'}}), 'latest trade, IEX');
  const daily = feed_id => ({SPY: {...bars.SPY, feed_id}});
  assert.equal(src({today_basis: 'stale'}, daily('sip')), 'last of 2 daily bars, consolidated tape');
  assert.equal(src({today_basis: 'stale'}, daily('iex')), 'last of 2 daily bars, IEX');
  assert.equal(src({today_basis: 'stale'}, daily(undefined)), 'last of 2 daily bars');
});
test('row 1: without a served price the tile prints the bars\' close and the bars\' own move, dated', () => {
  const c = indexCard('SPY', spyRead({today_pct: 9.9, today_basis: 'session', today_metric: {status: 'ok'}}), {}, bars);
  assert.equal(c.price, M.price(759.81));
  assert.equal(c.change, M.sPct(759.81 / 750 - 1), 'never the read\'s move beside the bar\'s price');
  assert.equal(c.changeBasis, '11 Nov session');
});

// ---------------------------------------------------------------- row 2: the frozen brief beside the live tiles
const brief = {headline: 'Neutral regime prevails', freshness: 'stale', accepted_at: '2026-11-11T20:30:00Z', points: []};
test('row 2: the analyst block says the text is frozen, and states the score then and now with the served move', () => {
  const read = {regime: {score: 3, label: 'neutral', computed_at: NOW, score_change: 18, score_prev_session: '2026-11-11'},
    today: {analyst_superseded: null, analyst_regime: {then: 5, then_at: '2026-11-11T20:29:00Z', now: 3, now_at: NOW, moved: -2}},
    session_summary: {analyst: brief}};
  const html = analystCallHtml(analystCall(read, now));
  assert.match(html, /Frozen text: its numbers are as of 11 Nov 22:30 IL; the tiles below are live\. Regime score <b>\+5<\/b> when written, <b>\+3<\/b> now \(read 11:20 IL\), −2 points\./);
  assert.doesNotMatch(html, /has not moved/);
  assert.equal(regimeCell(read).delta.basis, '+18 pts since the 11 Nov session', 'the tile names what its change is against');
  assert.equal(scoreChange({score: 3, score_prev: -15}), '', 'no served change: nothing is computed');
});
test('row 2: a score not recorded at the brief\'s time is said, never guessed', () => {
  const read = {regime: {score: 3, computed_at: NOW}, today: {analyst_regime: {then: null, now: 3, now_at: NOW, moved: null}}, session_summary: {analyst: brief}};
  assert.match(analystCallHtml(analystCall(read, now)), /Regime score <b>\+3<\/b> now \(read 11:20 IL\); none was recorded when written\./);
});

// ---------------------------------------------------------------- rows 3 and 4: paused sleeves
const PAUSE = {decided: '2026-10-24', by: 'user', reason: 'ADR 0025'};
const sleeve = (id, state, drawdown, extra = {}) => ({id, name: id, state, risk: {kill: -0.25, kill_basis: 'rule', drawdown, used: drawdown / -0.25, as_of: NOW},
  forward: {unit: 'return', pnl: drawdown, n: 20, since: '2026-10-01T00:00:00Z'}, ...extra});
const desk = {at: NOW, alphas: [sleeve('credit-spread-equity-filter', 'PASS', -0.03), sleeve('etf-sma-trend', 'INCUBATE', -0.02),
  sleeve('crypto-trend', 'INCUBATE', -0.071, {paused: PAUSE}), sleeve('crypto-trend-basket', 'INCUBATE', -0.01, {paused: PAUSE})]};
test('row 3: Desk and Research rank the same sleeve closest to its kill, leaving paused sleeves out and naming them', () => {
  const k = D.killRanking(desk);
  assert.equal(k.ranked[0].id, 'credit-spread-equity-filter');
  assert.deepEqual(k.paused.map(a => a.id), ['crypto-trend', 'crypto-trend-basket']);
  const m = researchModel(desk, null, null, now);
  assert.equal(m.closest.c.id, k.ranked[0].id, 'one definition on both pages');
  assert.match(researchStats(desk, null, null, now), /credit-spread[^<]*· limit 25%[^<]*· 2 paused not counted|· 2 paused not counted/);
});
test('row 4: Research counts only unpaused sleeves as live and averages only them', () => {
  const m = researchModel(desk, null, null, now);
  assert.equal(m.live.length, 2);
  assert.equal(m.april.c.id, 'etf-sma-trend', 'the April-test sleeve is read by id, whatever its verdict');
  assert.equal('meanResult' in m, false, 'no equal-weight mean of the live sleeves');
  const html = researchStats(desk, null, null, now);
  assert.match(html, /data-stat="live"[\s\S]*?>2<[\s\S]*?1 PASS · 1 on trial · 2 paused/);
  assert.match(M.researchForwardAnswer(desk)[0].text, /^Live: 1 PASS, 1 on trial \(2 more paused, not counted\)$/);
});

// #3472: the headline counted two sleeves as paused while their rows read "ON TRIAL" and "Trading". The row reads the
// same M.isPaused, with or without a served next action.
test('a paused sleeve\'s row says Paused with its reason, never its verdict as live or "Trading"', () => {
  const planned = {at: NOW, text: 'crypto session: 0 orders planned'};
  const d = {...desk, alphas: desk.alphas.map(a => a.id === 'crypto-trend-basket' ? {...a, next: planned} : a)};
  const html = sleevesPanel(d), row = id => html.match(new RegExp(`<tr class="row" data-sleeve="${id}"[\\s\\S]*?</tr>`))[0];
  for (const id of d.alphas.filter(a => M.isPaused(a)).map(a => a.id)) {
    assert.match(row(id), /class="dk-pnl rs-verdict"><b class="st st-warn"[^>]*>PAUSED<\/b>/, `${id}: the verdict cell says paused`);
    assert.match(row(id), /class="rs-next"><span class="rs-cell">Paused by the owner 2026-10-24: ADR 0025<\/span>/, `${id}: the next action says paused and why`);
    assert.doesNotMatch(row(id), />Trading<|>ON TRIAL<|orders planned/, id);
  }
  assert.match(row('etf-sma-trend'), /rs-verdict"><b class="st st-incubate">ON TRIAL<\/b>[\s\S]*rs-next"><span class="rs-cell">Trading</, 'an unpaused row is unchanged');
  assert.equal(d.alphas.filter(a => M.isPaused(a)).length, 2, 'the two the headline counts');
});
// ---------------------------------------------------------------- row 5: System venues and error text
test('row 5: the venue count names the venue that is not read and why, and does not warn for it', () => {
  const venues = [['alpaca', true], ['okx', true], ['kalshi', true], ['bybit', null]].map(([id, connected]) => ({id, name: M.venueName(id), keys: true, connected,
    ...(connected == null ? {connected_why: 'not read: no account job reads it (demo perps run on OKX, PERPS_VENUE)'} : {})}));
  const d = {at: NOW, venues}, figs = V.systemFigures({at: NOW}, [], {n: 0, lines: []}, d, now), cell = figs.find(f => f.key === 'venues');
  assert.equal(cell.value, '3 / 4');
  assert.equal(cell.basis, 'Bybit not read');
  assert.ok(!cell.warn);
  assert.match(cell.title, /Bybit: not read: no account job reads it/);
  const unserved = V.systemFigures({at: NOW}, [], {n: 0, lines: []}, {at: NOW, venues: venues.map(({connected_why, ...v}) => v)}, now).find(f => f.key === 'venues');
  assert.equal(unserved.basis, 'Bybit unknown', 'without a served reason the count does not claim one');
  assert.match(V.venueSummary(V.systemFacts({at: NOW}, [], {n: 0, lines: []}, d, now), {now}), /title="not read: no account job[^"]*">not read<\/span>/);
});
test('row 5: an HTML error page in an error row is one line: its title', () => {
  const raw = 'Kalshi failed: KalshiError: kalshi demo GET /portfolio/balance -> 503: <html> <head><title>503 Service Temporarily Unavailable</title></head> <body> <center><h1>503 Service Temporarily Unavailable</h1></center> </body> </html>';
  assert.equal(M.errText(raw), 'Kalshi failed: KalshiError: kalshi demo GET /portfolio/balance -> 503: 503 Service Temporarily Unavailable (HTML page)');
  assert.equal(M.errText('plain failure (repeated 2× since last reported)'), 'plain failure');
});

// ---------------------------------------------------------------- one count of the saved experiments
test('the saved experiments are counted one way: files, those with a verdict, those not on the board yet', () => {
  const rows = [{verdict: 'PASS'}, {verdict: 'FAIL'}, {verdict: 'NOT_RUN'}, {verdict: 'NOT_RUN', board: 'pending'}];
  assert.equal(experimentsCount(rows).text, '4 experiments, 2 with a verdict, 1 not on the board yet');
});

test('#2606: a zero regime score reads "0", never "0.00" beside a whole "−3"', () => {
  assert.equal(M.regimeScore(0), '0');
  assert.equal(M.regimeScore(0.001), '0');
  assert.equal(M.regimeScore(-3), '−3');
  assert.equal(M.regimeScore(-0.25), '−0.25', 'a real fraction keeps its decimals');
});

test('the analyst call shows its first point and folds the rest under one line (#2606)', () => {
  const read = {at: '2026-11-18T11:20:00Z', session_summary: {analyst: {source: 'analyst', headline: 'Risk-off deepens', summary: 's', accepted_at: '2026-11-18T09:00:00Z', freshness: 'fresh',
    points: [1, 2, 3].map(n => ({title: `Point ${n}`, detail: 'd', evidence: []}))}}, regime: {label: 'risk-off', score: -40}};
  const html = analystCallHtml(analystCall(read, Date.parse('2026-11-18T12:00:00Z')));
  const [front, folded] = html.split('<li class="ac-more-li">');
  assert.match(front, /Point 1/);
  assert.doesNotMatch(front, /Point 2/);
  assert.match(folded, /2 more points<\/summary>[\s\S]*Point 2[\s\S]*Point 3/);
});
