// The 2026-11-24 trader-lens audit, batch 2 (#3612): the Desk's strategies table, a long-only desk without "Long" labels and the
// equity chart opening on a month. The April test panel's cases are in april-test-test.mjs.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import {NOW, fullDesk, fullData, emptyDesk, emptyData, visibleWords} from './desk-budget-fixture.mjs';

M.setNow(() => Date.parse(NOW));
const src = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const rowOf = (html, id) => html.match(new RegExp(`<tr class="row" data-strategy="${id}">.*?</tr>`, 's'))[0];

test('the strategies table lists every trading strategy from the served alphas: value, day, drawdown of its loss limit, one state', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  const table = html.match(/<section data-block="strategies".*?<\/section>/s)[0];
  assert.deepEqual([...table.matchAll(/<th class="p1[^"]*" scope="col"[^>]*>([^<]+)/g)].map(m => m[1]), ['Strategy', 'Value', 'Day', 'Return', 'Drawdown of loss limit', 'State']);
  assert.deepEqual([...table.matchAll(/data-strategy="([^"]+)"/g)].map(m => m[1]), ['etf-sma-trend', 'crypto-trend-basket', 'ai-ideas'], 'the six tracked scanners are not trading, so not here');
  const etf = rowOf(table, 'etf-sma-trend');
  assert.match(etf, /<a class="nm" href="#research\/sleeve%3Aetf-sma-trend" data-subject="strategy:etf-sma-trend">ETF trend<\/a>/, 'a row opens its Research drawer');
  assert.match(etf, /<td class="n dk-st-value" data-label="Value"><span title="as of [^"]+">\$59,430<\/span><\/td>/, 'the served dollar line NAV, not summed here');
  assert.match(etf, /data-label="Day"><span class="down">−\$82<\/span>/);
  assert.match(etf, /<span class="warn" title="[^"]*">−9\.0% <small>of −12%<\/small><\/span><progress class="stat-meter warn" max="1" value="0\.75"/, 'amber from half the loss limit used');
  assert.match(etf, /<td class="dk-st-state"><span class="">trading<\/span>/);
  const coin = rowOf(table, 'crypto-trend-basket');
  assert.match(coin, /−15\.0% <small>of −25%<\/small><\/span><progress class="stat-meter warn" max="1" value="0\.6"/);
  assert.match(coin, /<span class="up">\+\$14<\/span>/);
  assert.match(coin, /<td class="dk-st-state"><span class="" title="[^"]+">on trial<\/span>/, 'the verdict in plain words, never INCUBATE');
  assert.doesNotMatch(table, /INCUBATE|killed|\bkill\b/i);
  assert.match(html, /<div class="stat[^"]*" data-stat="kill"/, 'the closest-to-its-loss-limit cell stays the headline');
});

test('a figure the desk did not serve is a dash with its reason, never a zero', () => {
  const ai = rowOf(DV.deskPage(fullDesk(), fullData()), 'ai-ideas');
  assert.match(ai, /<td class="n dk-st-value" data-label="Value"><span class="muted" tabindex="0" data-tip="no dollar line is served for this strategy \(Alpaca strategy sleeves only\)">—<\/span>/);
  assert.match(ai, /data-tip="a held position has no day P&amp;L served">—/);
  assert.match(ai, /data-tip="no drawdown is served">—/);
  assert.doesNotMatch(ai, /\$0\b|0\.0%|<progress/);
  const desk = fullDesk();
  desk.sleeve_dollars = {error: 'dollar lines: boom'};
  assert.match(rowOf(DV.deskPage(desk, fullData()), 'etf-sma-trend'), /data-tip="dollar lines not read: dollar lines: boom">—/);
  desk.sleeve_dollars = {as_of: NOW, sleeves: {'etf-sma-trend': {status: 'partial', nav_usd: null, unmarked: ['SPY']}}};
  assert.match(rowOf(DV.deskPage(desk, fullData()), 'etf-sma-trend'), /data-tip="SPY unmarked">—/);
  const noKill = fullDesk();
  noKill.alphas[0].risk = {drawdown: -0.02, as_of: NOW};
  assert.match(rowOf(DV.deskPage(noKill, fullData()), 'etf-sma-trend'), /data-tip="no loss limit is served">—/);
});

test('empty and unserved: one muted line, no table, no invented row', () => {
  const none = DV.deskPage(emptyDesk(), emptyData());
  assert.match(none, /<section data-block="strategies".*?No strategy is trading\./s);
  assert.doesNotMatch(none, /id="strategies-table"/);
  const unserved = DV.deskPage({at: NOW, accounts: {}, plan: null, book: {}}, emptyData());
  assert.match(unserved, /Strategies are not served, so none is listed\./);
  assert.equal(D.strategyRows({at: NOW}), null);
  assert.deepEqual(D.strategyRows(emptyDesk()), []);
});

test('state words: trading, on trial, paused (on one venue, trading on another), stopped', () => {
  const state = (a, desk = {}) => D.strategyRows({alphas: [{id: 'x', state: 'PASS', ...a}], ...desk})[0].state;
  assert.deepEqual(state({}), {word: 'trading', warn: false, why: ''});
  assert.equal(state({state: 'INCUBATE'}).word, 'on trial');
  assert.equal(state({state: 'AI'}).word, 'trading');
  assert.deepEqual(state({paused: {by: 'user', reason: 'x'}}), {word: 'paused', warn: true, why: 'paused by the owner'});
  assert.deepEqual(state({sleeve_state: 'killed'}), {word: 'stopped', warn: true, why: 'its loss limit was hit'}, 'terms.js keeps the code word out of the page');
  const limits = {plan: {value: {limits: {sleeve_pauses: {x: {venue: 'alpaca'}}}}}};
  assert.equal(state({paused: {}}, limits).word, 'Paused on Alpaca');
  const demo = {...limits, settings: {env: {CRYPTO_VENUE: {value: 'bybit'}}}};
  assert.equal(state({paused: {}}, demo).word, 'Paused on Alpaca · trading on Bybit demo');
  assert.equal(state({paused: {}}, demo).warn, false, 'a sleeve that trades elsewhere is not an alert');
  assert.deepEqual(D.strategyRows({alphas: [{id: 'y', state: 'SHADOW'}, {id: 'z', state: 'RESEARCH'}]}), [], 'tracked and research edges are not trading');
});

test('a long-only desk marks no position "Long"; a short keeps its tag', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  assert.doesNotMatch(visibleWords(html).join(' '), /\bLong\b/);
  assert.doesNotMatch(html, /dk-side-long/);
  const desk = fullDesk();
  desk.accounts.positions_index[0].side = 'short'; desk.accounts.alpaca_positions[0].side = 'short';
  assert.match(DV.deskPage(desk, fullData()), /<b class="dk-side dk-side-short">Short<\/b>/);
});

test('the equity chart opens on a month, the day one tap away, and the address keeps only a choice that is not the default', () => {
  assert.equal(M.eqDefault('alpaca'), '1M');
  assert.equal(M.eqDefault('okx'), '1M');
  assert.equal(M.eqDefault('total'), 'ALL', 'the total has no day');
  const month = DV.deskPage(fullDesk(), fullData());
  assert.match(month, /data-venue="alpaca" data-range="1M"/);
  assert.match(month, /data-eqrange="1M" aria-pressed="true"/);
  const day = DV.deskPage(fullDesk(), fullData(), {eqrange: '1D'});
  assert.match(day, /data-range="1D"/);
  const data = fullData();
  data.equity['alpaca:1M'] = {venue: 'alpaca', points: [[1790000000, 98000], [1790086400, 98500]], first_at: '2026-10-01T00:00:00Z', change: 500};
  assert.match(DV.deskPage(fullDesk(), data), /Alpaca paper · first recorded day/);
  assert.match(src('v2.js'), /eqrange: M\.eqDefault\('alpaca'\)/);
  assert.doesNotMatch(src('v2.js') + src('v2-views.js') + src('desk-view.js'), /eqrange \|\| '1D'|: '1D'\};|ui\.account === 'total' \? 'ALL' : '1D'/);
});
