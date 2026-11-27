// The 2026-11-24 trader-lens audit, batch 3 (#3612): what the API now serves and the pages show without computing it: Invested
// without the T-bill buffer, a strategy's return beside its declared benchmark and the T-bills, the account's return over a range
// beside SPY and T-bills, and the dated research calendar. Each figure has its full-state case and its unavailable-with-reason case.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import {whatsNextPanel, researchStats, NEXT_SHOWN} from './v2-research.js';
import {NOW, fullDesk, fullData, fullResearch, visibleWords} from './desk-budget-fixture.mjs';
import {BANNED} from './terms.js';

M.setNow(() => Date.parse(NOW));
const src = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const strip = html => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const cellOf = (html, key) => html.match(new RegExp(`<div class="stat[^"]*" data-stat="${key}".*?</div>`, 's'))[0];
const rowOf = (html, id) => html.match(new RegExp(`<tr class="row" data-strategy="${id}">.*?</tr>`, 's'))[0];
const kpisOf = desk => D.briefing({desk, b: D.blotter(desk), tl: [], next: []}).kpis;

// ---------------------------------------------------------------- Invested, without the cash buffer
test('Invested: the served risk exposure leads, the T-bills (BIL) and the gross sit beside it, none summed in the page', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  const cell = cellOf(html, 'invested');
  assert.match(cell, /<dd class="stat-v [^"]*"><a class="stat-link"[^>]*>\$59,852<\/a><\/dd>/, 'ex cash equivalents is the headline, not the $76,340 gross');
  const text = strip(cell);
  assert.match(text, /at risk · 61% of equity/);
  assert.match(text, /\$16,488 in T-bills \(BIL\) · \$76,340 gross/);
  assert.match(cell, /data-tip="[^"]*as of 12:00 IL[^"]*source: Alpaca paper account read[^"]*Risk exposure without the treasury buffer/s);
  assert.match(strip(DV.accountFigures(kpisOf({...fullDesk()}))), /Invested \$59,852 at risk · 61% of equity · \$16,488 in T-bills \(BIL\) · \$76,340 gross/, 'the fold on System reads the same figure');
});
test('Invested: an unavailable figure is a dash with the served reason, never the gross and never a zero', () => {
  for (const [served, why] of [[{ex_cash_usd: null, gross_usd: null, cash_equivalents: ['BIL'], reason: 'no market value for SPY'}, 'no market value for SPY'], [undefined, 'invested is not served'], [null, 'invested is not served']]) {
    const desk = fullDesk();
    if (served === undefined) delete desk.accounts.alpaca_strategy.invested; else desk.accounts.alpaca_strategy.invested = served;
    const cell = cellOf(DV.deskPage(desk, fullData()), 'invested');
    assert.match(cell, /<span class="stat-na">—<\/span>/);
    assert.ok(cell.includes(why), why);
    assert.doesNotMatch(strip(cell), /\$76,340|\$59,852|\$0\b/, 'the page never sums the positions it holds into this figure');
  }
  assert.deepEqual(D.investedReading({ex_cash_usd: 0, ex_cash_pct: 0, gross_usd: 0, cash_equivalent_usd: 0, cash_equivalents: ['BIL']}).value, 0, 'a served zero is a zero');
});

// ---------------------------------------------------------------- a strategy's return beside its benchmark and T-bills
const etf = (extra = {}) => ({vs_tbills: {fill_return: 0.021, cash_return: 0.009, excess: 0.012, days: 62, as_of: NOW, reason: null},
  vs_benchmark: {benchmark: 'SPY', fill_return: 0.021, benchmark_return: 0.034, start: '2026-08-03', end: '2026-11-02', sessions: 62, state: 'complete', note: null, reason: null}, ...extra});
test('returnBeside: its own return, the benchmark and the T-bills as served, no difference', () => {
  const b = D.returnBeside(etf());
  assert.deepEqual([b.own, b.name, b.bench, b.bills, b.sessions, b.start, b.end], [0.021, 'SPY', 0.034, 0.009, 62, '2026-08-03', '2026-11-02']);
  assert.ok(!('diff' in b) && !('excess' in b), 'the API serves no sleeve-minus-benchmark, so none is carried');
  assert.match(b.title, /SPY over the same 62 sessions \(2026-08-03 to 2026-11-02\)/);
  assert.match(b.title, /T-bills over 62 days/);
});
test('returnBeside: a null benchmark keeps the return the T-bill record carries and the served reason', () => {
  const b = D.returnBeside(etf({vs_benchmark: {benchmark: 'EW', fill_return: null, benchmark_return: null, sessions: null, reason: 'no supported declared reference series'}}));
  assert.deepEqual([b.own, b.bench, b.name, b.bills], [0.021, null, 'buy-and-hold universe', 0.009]);
  assert.equal(b.benchWhy, 'no supported declared reference series');
  const none = D.returnBeside({});
  assert.equal(none.any, false);
  assert.equal(D.returnBeside({vs_tbills: {fill_return: null, cash_return: null, reason: 'no T-bill rows'}}).billsWhy, 'no T-bill rows');
});
test('Desk strategies: a Return column with the return beside SPY and T-bills; a missing part is a dash with its reason', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  const table = html.match(/<section data-block="strategies".*?<\/section>/s)[0];
  assert.match(table, /<th class="p1" scope="col" title="[^"]+">Return<\/th>/);
  const row = strip(rowOf(table, 'etf-sma-trend'));
  assert.match(row, /\+2\.1% SPY \+3\.4% · T-bills \+0\.9%/);
  assert.doesNotMatch(row, /−1\.3|1\.3 ?%|pp\b/, 'no difference is computed or shown');
  assert.match(strip(rowOf(table, 'crypto-trend-basket')), /\+0\.6% BTC −1\.2% · T-bills \+0\.3%/);
  const desk = fullDesk();
  desk.alphas[0].vs_benchmark = {benchmark: 'EW', fill_return: null, benchmark_return: null, sessions: null, reason: 'no supported declared reference series'};
  const ret = rowOf(DV.deskPage(desk, fullData()), 'etf-sma-trend').match(/<td class="dk-st-ret".*?<\/td>/s)[0];
  assert.match(strip(ret), /\+2\.1% buy-and-hold universe — · T-bills \+0\.9%/);
  assert.match(ret, /data-tip="[^"]*no supported declared reference series/);
  assert.match(rowOf(DV.deskPage(fullDesk(), fullData()), 'ai-ideas'), /<td class="dk-st-ret" data-label="Return"><span class="muted" tabindex="0" data-tip="no benchmark is served for this strategy">—<\/span>/);
});
test('Research: a sleeve row and its drawer show the return beside its benchmark, T-bills and sessions; the reason when the benchmark is null', () => {
  const page = V.researchWorkspacePage(fullDesk(), fullResearch(), {venue: 'all', state: 'all', open: 'sleeve:etf-sma-trend'});
  const row = page.match(/<tr class="row open" data-sleeve="etf-sma-trend".*?<\/tr>/s)[0];
  assert.match(strip(row), /\+2\.1% SPY \+3\.4% · T-bills \+0\.9% · 62 sessions/);
  assert.doesNotMatch(strip(row), /\bsess\b/, 'one session count: the benchmark\'s matched sessions');
  const road = page.match(/<h3>Road to real money<\/h3>.*?<\/dl>/s)[0];
  assert.match(strip(road), /Against its benchmark \+2\.1% SPY \+3\.4% over the same 62 sessions, 3 Aug to 2 Nov/);
  const desk = fullDesk();
  desk.alphas[0].vs_benchmark = {benchmark: 'EW', fill_return: null, benchmark_return: null, sessions: null, reason: 'no supported declared reference series'};
  const bare = V.researchWorkspacePage(desk, fullResearch(), {venue: 'all', state: 'all', open: 'sleeve:etf-sma-trend'});
  assert.match(strip(bare.match(/<h3>Road to real money<\/h3>.*?<\/dl>/s)[0]), /Against its benchmark unavailable: no supported declared reference series/);
  assert.match(bare.match(/<tr class="row open" data-sleeve="etf-sma-trend".*?<\/tr>/s)[0], /buy-and-hold universe —/);
});

// ---------------------------------------------------------------- the account's return beside SPY and T-bills
const range = (extra = {}) => ({...fullData().equity['alpaca:1M'], ...extra});
const header = (equity, account = 'alpaca', rangeKey = '1M') => (V.equityPanel(fullDesk(), {at: NOW}, {account, range: rangeKey, equity}).match(/<p class="eq-return".*?<\/p>/s) || [''])[0];
test('equity header: the range return beside SPY and T-bills, as served', () => {
  const html = header(range());
  assert.equal(strip(html), 'Return +2.1% · SPY +3.4% · T-bills +0.4%');
  assert.match(html, /data-tip="3 Oct|data-tip="2026-10-03 to 2026-11-02/);
  assert.match(html, /SPY: price return/);
  assert.match(strip(header(range(), 'alpaca', 'ALL')), /since 3 Oct$/, 'all time says which first day it starts on');
  assert.match(strip(header(range(), 'total', 'ALL')), /^Total return /);
});
test('equity header: a part the API could not give is a dash with its reason; no field, no line', () => {
  const noSpy = header(range({benchmarks: {start: '2026-10-03', end: '2026-11-02', spy: {return: null, reason: 'the forward benchmark job has published no SPY closes'}, tbills: {return: 0.0036, days: 30, reason: null}}}));
  assert.equal(strip(noSpy), 'Return +2.1% · SPY — · T-bills +0.4%');
  assert.match(noSpy, /SPY: the forward benchmark job has published no SPY closes/);
  const noReturn = header(range({change_return: null, change_return_reason: 'fewer than two daily points in the range', benchmarks: {start: null, end: null, spy: {return: null, reason: 'fewer than two daily points in the range'}, tbills: {return: null, reason: 'fewer than two daily points in the range'}}}));
  assert.equal(strip(noReturn), 'Return — · SPY — · T-bills —');
  assert.match(noReturn, /Return: fewer than two daily points in the range/);
  assert.doesNotMatch(strip(noReturn), /0\.0%/);
  const old = range(); delete old.change_return; delete old.benchmarks;
  assert.equal(header(old), '', 'an old server without the fields shows no line');
  assert.equal(header({...range(), error: true}), '');
  assert.equal(header(range(), 'alpaca', '1D'), '', 'the day range serves none');
});

// ---------------------------------------------------------------- Research strip: the account's return since its first day
const accountCell = equity => cellOf(researchStats(fullDesk(), fullResearch(), null, M.NOW(), equity), 'account');
test('Research strip: the account cell carries its return since the first funded day, from /api/equity ALL', () => {
  const all = {...range(), benchmarks: {...range().benchmarks, start: '2026-04-06'}};
  const cell = accountCell(all);
  assert.match(strip(cell), /Account equity \$98,563 −\$156\.00 today Alpaca paper · \+2\.1% since 6 Apr/);
  assert.match(cell, /Return since the first day: \+2\.1% since 6 Apr\. Marked deposits and cash journals are left out\./);
});
test('Research strip: no return yet is a dash with its reason (loading, failed, not served, null with a reason)', () => {
  for (const [equity, why] of [[null, 'still loading'], [undefined, 'still loading'], [{error: true}, 'the read failed'], [{notServed: 'x'}, 'not served'], [(() => { const e = range(); delete e.change_return; delete e.benchmarks; return e; })(), 'not served']]) {
    const cell = accountCell(equity);
    assert.match(strip(cell), /Alpaca paper · since first day —/);
    assert.ok(cell.includes(why), why);
  }
  const reason = accountCell(range({change_return: null, change_return_reason: 'the first point is not positive'}));
  assert.match(strip(reason), /since first day —/);
  assert.match(reason, /\(the first point is not positive\)/);
  assert.doesNotMatch(strip(reason), /0\.0%/);
});

// ---------------------------------------------------------------- What's next
test("What's next: the first rows show, soonest first as served, the rest fold; each row is date, experiment, event and phase", () => {
  const html = whatsNextPanel(fullResearch());
  const open = html.replace(/<details.*?<\/details>/s, '');
  const rows = [...open.matchAll(/<li data-next="([^"]+)"><time datetime="([^"]+)">([^<]+)<\/time>.*?<span[^>]*>([^<]+)<\/span><span class="muted">([^<]+)<\/span><\/li>/gs)];
  assert.equal(rows.length, NEXT_SHOWN);
  assert.deepEqual(rows.map(m => m[1]).slice(0, 3), ['perp-liquidation-reversion', 'kalshi-maker-queue-forward', 'crypto-trend-basket'], 'the served order is kept');
  assert.deepEqual(rows[0].slice(2), ['2026-11-07', '7 Nov', 'window opens', 'before window']);
  assert.match(html, /<details class="dk-more"[^>]*><summary>2 more<\/summary>/);
  assert.equal((html.match(/<li data-next=/g) || []).length, 8, 'all rows are in the markup, two behind the fold');
  assert.match(strip(html), /9 decided, left out/);
  assert.match(html, /<a class="nm" href="#research\/perp-liquidation-reversion" title="perp-liquidation-reversion">Perp liquidation reversion<\/a>/);
  assert.match(html, /title="The unseen-data test window opens/);
  assert.ok(!BANNED.some(re => re.test(visibleWords(html).join(' '))), 'no banned word in the visible copy');
  assert.match(html, /as of 2 Nov/);
});
test("What's next: unserved, errored or empty is said with its reason; a year shows when it is not this one", () => {
  assert.match(strip(whatsNextPanel(null)), /— the research read is unavailable/);
  assert.match(strip(whatsNextPanel({})), /— the research calendar is not served/);
  assert.match(strip(whatsNextPanel({whats_next: {as_of: null, rows: null, count: null, error: 'toml directory unreadable'}})), /— toml directory unreadable/);
  assert.match(strip(whatsNextPanel({whats_next: {as_of: '2026-11-02', rows: [], count: 0, decided: 3, unreadable: []}})), /No experiment has a date ahead\. 3 decided, left out/);
  const bad = whatsNextPanel({whats_next: {as_of: '2026-11-02', count: 1, decided: 0, unreadable: ['broken-one'], rows: [{experiment: 'kalshi-maker-queue-forward', next: {date: '2027-03-22', event: 'one look'}, phase: 'awaiting look'}]}});
  assert.match(strip(bad), /22 Mar 2027 Kalshi maker queue forward one look awaiting look 1 unreadable: broken-one/);
  assert.doesNotMatch(bad, /<details/, 'six rows or fewer need no fold');
});
test('the Research page lists What\'s next under the strategies, and the Desk and Research both read /api/equity ALL only through the model', () => {
  const page = V.researchWorkspacePage(fullDesk(), fullResearch(), {venue: 'all', state: 'all'});
  assert.ok(page.indexOf('id="section:sleeves"') < page.indexOf('id="whats-next"') && page.indexOf('id="whats-next"') < page.indexOf('research-ratings'), 'between the strategies and the folds');
  assert.match(src('./v2.js'), /if \(ui\.page === 'research'\) equityOf\('alpaca', 'ALL'\);/);
});

// ---------------------------------------------------------------- the page derives none of it
test('no page module subtracts, sums or divides a served benchmark, return or invested figure', () => {
  const modules = ['desk-model.js', 'desk-view.js', 'v2-research.js', 'v2-views.js', 'v2-model.js'].map(f => [f, src(`./${f}`)]);
  const derived = [/fill_return\s*[-+*/]/, /[-+*/]\s*(?:\w+\??\.)*benchmark_return/, /benchmark_return\s*[-+*/]/, /change_return\s*[-+*/]/, /ex_cash_usd\s*[-+*/]/, /cash_equivalent_usd\s*[-+*/]/,
    /\bown\s*-\s*(?:\w+\.)?bench\b/, /\bbench\s*-\s*(?:\w+\.)?own\b/, /spy\.return\s*[-+*/]/, /tbills\.return\s*[-+*/]/];
  for (const [file, text] of modules) for (const re of derived) assert.doesNotMatch(text, re, `${file}: ${re}`);
});
