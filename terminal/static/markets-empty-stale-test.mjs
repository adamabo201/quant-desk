// The empty and stale rules of the Markets page (plan .claude/plans/2026-11-14-markets-page-rework.md step E, issue #2835):
// one helper set in v2-ui.js, used by every Markets panel. A source that failed still says so; only what has no value, no time
// or no history yet is left out, and said once.
import {readFileSync} from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import {liveCols, sessionsBehind, olderThanWindow, collapseSame, notReportingLine} from './v2-ui.js';
import {marketState, marketSectorRow, marketsPage} from './v2-markets.js';
import {econDriverLines} from './economy.js';

const fixture = name => JSON.parse(readFileSync(new URL(`./fixtures/markets-2026-11-14/${name}.json`, import.meta.url), 'utf8'));
const NOW = Date.parse('2026-11-14T20:41:00Z');  // a Saturday
M.setNow(() => NOW);
const clone = x => JSON.parse(JSON.stringify(x));
const textOf = s => s.replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();

test('sessionsBehind counts weekdays after the reading; a weekend adds none', () => {
  assert.equal(sessionsBehind('2026-11-13', NOW), 0);   // Friday, read on Saturday
  assert.equal(sessionsBehind('2026-11-10', NOW), 3);   // Tuesday: Wed, Thu, Fri
  assert.equal(sessionsBehind('2026-11-10', Date.parse('2026-11-16T10:00:00Z')), 4);  // Monday morning adds Monday
  assert.equal(olderThanWindow('2026-11-10', 2, NOW), true);
  assert.equal(olderThanWindow('2026-11-11', 2, NOW), false);
  assert.equal(olderThanWindow(null, 2, NOW), false);
});

test('a credit spread older than its publication lag is amber with its date and its age', () => {
  const econ = {macro: {drivers: fixture('macro').drivers}};
  const old = econDriverLines(econ, NOW);
  assert.match(old, /class="econ-driver warn"/);
  assert.match(textOf(old), /Credit spread 1\.51% \(10 Nov\), below 1\.64%.* Dated 3 sessions ago; usually 2\./);
  const fresh = econDriverLines(econ, Date.parse('2026-11-12T20:00:00Z'));
  assert.doesNotMatch(fresh, /warn|Dated/);
});

test('the age rule reads the served publication lag of each driver, and says when none is served (#2842)', () => {
  const withLag = lag => ({macro: {drivers: fixture('macro').drivers.map(d => ({...d, reading: {...d.reading, lag_sessions: lag}}))}});
  assert.doesNotMatch(econDriverLines(withLag(5), NOW), /warn|Dated/, 'three sessions old is inside a five-session lag');
  assert.match(textOf(econDriverLines(withLag(1), NOW)), /Dated 3 sessions ago; usually 1\./);
  const unserved = econDriverLines(withLag(undefined), NOW);
  assert.match(unserved, /class="econ-driver warn"/);
  assert.match(textOf(unserved), /Publication lag not served, so its age is not judged\./);
});

test('watched inputs with no value and no time are counted in one line and not drawn', () => {
  const read = clone(fixture('market_read'));
  const silent = new Set(['putcall.equity', 'funding.btc', 'funding.eth']);
  for (const m of ['stocks', 'crypto']) for (const r of read.sentiment[m].readings) if (silent.has(r.id)) Object.assign(r, {display: '—', as_of: null, greed: null});
  const html = marketState(read);
  assert.match(textOf(html), /3 inputs not reporting: Equity put\/call \(10-day\), BTC perp funding \(7-day\), ETH perp funding \(7-day\)/);
  for (const k of ['putcall', 'btc_funding', 'eth_funding']) assert.doesNotMatch(html, new RegExp(`data-state-input="${k}"`));
  assert.match(html, /data-state-input="btc_oi_7d"/, 'the inputs that do report stay');
  assert.equal(notReportingLine([]), '');
});

test('a failed or stale source is never hidden by the rules', () => {
  const read = clone(fixture('market_read'));
  const r = read.sentiment.stocks.readings.find(x => x.id === 'putcall.equity');
  Object.assign(r, {display: '—', as_of: '2026-11-01', state: 'stale', greed: null});
  const html = marketState(read);
  assert.match(html, /data-state-input="putcall"/);   // a value-less reading that has a time still shows
});

test('a column whose every cell is empty is not drawn; the first column stays', () => {
  const cols = [{h: 'Name', cell: r => r.n}, {h: 'After hours', cell: () => '—'}, {h: 'Move', cell: r => r.m}, {h: 'Spark', cell: () => '<svg></svg>'}];
  assert.deepEqual(liveCols(cols, [{n: 'a', m: '1%'}, {n: 'b', m: '2%'}]).map(c => c.h), ['Name', 'Move', 'Spark']);
  assert.deepEqual(liveCols(cols, [{n: 'a', m: ''}]).map(c => c.h), ['Name', 'Spark']);
  assert.deepEqual(liveCols(cols, []).map(c => c.h), ['Name', 'After hours', 'Move', 'Spark']);
});

test('the Sectors method says identical statuses once and lists only the symbols that differ', () => {
  const read = fixture('market_read');
  const same = textOf(marketSectorRow(read));
  assert.match(same, /11 of 11 ok, alpaca-sip, 13 Nov session/);
  assert.doesNotMatch(same, /XLK: ok/);
  const odd = clone(read);
  odd.sectors.find(s => s.symbol === 'XLE').metrics.ret_1d.status = 'stale';
  const html = marketSectorRow(odd), text = textOf(html);
  assert.match(text, /10 of 11 ok, alpaca-sip, 13 Nov session/);
  assert.match(text, /XLE: stale · alpaca-sip · 13 Nov session/);
  assert.equal(collapseSame([1, 2, 3], x => x).common, null);
});

test('a market read served as pending says why there is no read yet, and nothing reads as a value (#3667)', () => {
  const pending = {at: null, pending: 'not read yet: the first market read since the restart is running', session_summary: null};
  const html = marketsPage({}, pending);
  assert.match(textOf(html), /Market read not read yet: the first market read since the restart is running/);
  assert.doesNotMatch(marketsPage({}, fixture('market_read')), /data-read-pending/);
});
