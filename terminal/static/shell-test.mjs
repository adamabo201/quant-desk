// Shell and design system (docs/product/ui-spec.md "Overhaul 2026-10-30"): five tabs, segments, legacy redirects, keys 1-5,
// and the shared helpers page modules build with (segmented control, skeleton, sortable table, motion helpers).
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as U from './v2-ui.js';
import * as Motion from './motion.js';
import * as W from './workspace.js';

test('five tabs with their keys; Trades and System hold segments that render the existing views', () => {
  assert.deepEqual(M.PAGES.map(p => [p.key, p.id, p.title]), [['1', 'desk', 'Desk'], ['2', 'markets', 'Markets'], ['3', 'trades', 'Trades'], ['4', 'research', 'Research'], ['5', 'system', 'System']]);
  assert.deepEqual(M.tabOf('system').segments.map(s => [s.id, s.view]), [['health', 'system'], ['settings', 'settings'], ['wiki', 'wiki']]);
  assert.deepEqual(['1', '2', '3', '4', '5'].map(k => M.keyAction({key: k}, 'desk').page), ['desk', 'markets', 'trades', 'research', 'system']);
  assert.equal(M.keyAction({key: '6'}, 'desk'), null); assert.equal(M.keyAction({key: '7'}, 'desk'), null);
  for (const v of M.VIEWS) assert.ok(M.tabOf(v.tab), v.id);
});

test('routes: #tab[/segment][/id] parse to a view; canonical hashes round trip', () => {
  const cases = [['#trades', 'execution', null], ['#trades/today', 'execution', null], ['#trades/journal', 'pnl', null], ['#trades/costs', 'execution', 'probes'],
    ['#trades/working', 'execution', 'working'], ['#trades/today/journal', 'execution', 'journal'], ['#system', 'system', null], ['#system/health', 'system', null],
    ['#system/settings', 'settings', null], ['#system/errors', 'system', 'errors'], ['#research/sleeve%3Ax', 'research', 'sleeve:x'], ['#desk/BTC%2FUSD', 'desk', 'BTC/USD']];
  for (const [hash, page, id] of cases) assert.deepEqual(M.parseHash(hash), {page, id}, hash);
  for (const [hash, page, id] of cases) assert.deepEqual(M.parseHash(M.hashFor(page, id)), {page, id}, `${hash} round trip`);
  assert.equal(M.hashFor('execution'), '#trades'); assert.equal(M.hashFor('pnl'), '#trades/journal'); assert.equal(M.hashFor('settings'), '#system/settings');
  assert.equal(M.hashFor('execution', 'journal'), '#trades/today/journal');  // an id named like a segment keeps its segment
  assert.deepEqual(M.tabFor('execution', 'probes'), {tab: 'trades', segment: 'costs'});
  assert.deepEqual(M.tabFor('settings'), {tab: 'system', segment: 'settings'});
  assert.deepEqual(M.tabFor('desk'), {tab: 'desk', segment: ''});
});

test('legacy routes redirect and keep their record: #execution, #pnl, #settings, #system/journal', () => {
  assert.equal(M.legacyRedirect('#execution'), '#trades');
  assert.equal(M.legacyRedirect('#execution/working'), '#trades/working');
  assert.equal(M.legacyRedirect('#execution/decision%3Adt-1'), '#trades/decision%3Adt-1');
  assert.equal(M.legacyRedirect('#pnl'), '#trades/journal');
  assert.equal(M.legacyRedirect('#pnl/2026-10-01'), '#trades/journal/2026-10-01');
  assert.equal(M.legacyRedirect('#settings'), '#system/settings');
  assert.equal(M.legacyRedirect('#system/journal'), '#trades/journal');
  assert.equal(M.legacyRedirect('#economy/catalysts'), '#markets/catalysts');
  assert.equal(M.legacyRedirect('#positions/SPY'), '#desk');
  for (const current of ['#desk', '#trades', '#trades/journal', '#system/settings', '#markets/BTC']) assert.equal(M.legacyRedirect(current), null, current);
  assert.ok(W.sameRouteHref('#execution/working', '#trades/working'));
});

test('tab bar: five real links with icons, a pill, and no seven-key leftovers', () => {
  const nav = W.navigationHtml();
  assert.equal((nav.match(/<a /g) || []).length, 5);
  assert.match(nav, /class="tab-pill" aria-hidden="true"/);
  for (const p of M.PAGES) assert.match(nav, new RegExp(`href="#${p.id}" data-page="${p.id}"[^>]*>.*?<kbd>${p.key}</kbd>`));
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  assert.match(html, /<button id="brand" class="mark"[^>]*aria-haspopup="dialog"[^>]*aria-controls="appearance"/);
  assert.match(html, /id="appearance" class="popover" role="dialog"/);
  assert.doesNotMatch(html, /style="/);
});

test('segmented control: buttons with aria-pressed or links with aria-current, plus a sliding thumb', () => {
  const b = U.segmented('view', [['simple', 'Simple'], ['all', 'All <x>']], 'all', {label: 'Positions view'});
  assert.match(b, /^<div class="seg-ctl" role="group" aria-label="Positions view">/);
  assert.match(b, /<button type="button" data-view="simple" aria-pressed="false">Simple<\/button>/);
  assert.match(b, /data-view="all" aria-pressed="true">All &lt;x&gt;<\/button>/);
  assert.match(b, /<span class="seg-thumb" aria-hidden="true"><\/span><\/div>$/);
  const l = U.segmented('segment', [['today', 'Today', '#trades'], ['journal', 'Journal', '#trades/journal']], 'journal', {links: true, label: 'Trades sections'});
  assert.match(l, /^<nav class="seg-ctl" aria-label="Trades sections">/);
  assert.match(l, /<a href="#trades\/journal" data-seg="journal" aria-current="page">Journal<\/a>/);
  assert.doesNotMatch(l, /href="#trades" data-seg="today" aria-current/);
});

test('skeletons are labelled status shapes of the final layout', () => {
  assert.match(U.skeleton(), /^<div class="skeleton sk-rows" role="status" aria-label="Loading">(<i class="sk sk-row"><\/i>){4}<\/div>$/);
  assert.match(U.skeleton({kind: 'card', label: 'Loading equity'}), /aria-label="Loading equity"><i class="sk sk-title"><\/i><i class="sk sk-figure"><\/i>/);
  assert.equal((U.skeleton({kind: 'lines', rows: 3}).match(/sk-short/g) || []).length, 1);
});

test('sorting: new column descends, same column toggles, missing values sink, ties keep order', () => {
  assert.deepEqual(Motion.nextSort(null, 'cap'), {key: 'cap', dir: 'desc'});
  assert.deepEqual(Motion.nextSort({key: 'cap', dir: 'desc'}, 'cap'), {key: 'cap', dir: 'asc'});
  assert.deepEqual(Motion.nextSort({key: 'cap', dir: 'asc'}, 'name', 'asc'), {key: 'name', dir: 'asc'});
  const rows = [{s: 'B', v: 2}, {s: 'A', v: null}, {s: 'C', v: 5}, {s: 'D', v: 2}, {s: 'E', v: NaN}];
  assert.deepEqual(Motion.sortRows(rows, {key: 'v', dir: 'desc'}).map(r => r.s), ['C', 'B', 'D', 'A', 'E']);
  assert.deepEqual(Motion.sortRows(rows, {key: 'v', dir: 'asc'}).map(r => r.s), ['B', 'D', 'C', 'A', 'E']);
  assert.deepEqual(Motion.sortRows([{n: 'ETH10'}, {n: 'eth2'}, {n: 'BTC'}], {key: 'n', dir: 'asc'}).map(r => r.n), ['BTC', 'eth2', 'ETH10']);
  assert.equal(Motion.ariaSort({key: 'v', dir: 'asc'}, 'v'), 'ascending'); assert.equal(Motion.ariaSort({key: 'v', dir: 'asc'}, 'w'), 'none');
});

test('table({sortTable}) sorts by the column value and renders sortable headers with aria-sort', () => {
  const cols = [{h: 'Name', key: 'name', sortValue: r => r.name, cell: r => r.name}, {h: 'Price', n: true, key: 'price', sortValue: r => r.price, cell: r => String(r.price)}, {h: 'Note', cell: () => ''}];
  const rows = [{name: 'ETH', price: 2000}, {name: 'BTC', price: 70000}, {name: 'SOL', price: 150}];
  Motion.toggleSort('qa-board', 'price');
  const html = U.table(cols, rows, {sortTable: 'qa-board'});
  assert.deepEqual([...html.matchAll(/<td class="p1">(\w+)<\/td>/g)].map(m => m[1]), ['BTC', 'ETH', 'SOL']);
  assert.match(html, /<th class="p1 n" aria-sort="descending"><button type="button" class="sort-h" data-sort-table="qa-board" data-sort-key="price">Price<span class="sort-arrow" aria-hidden="true">↓<\/span><\/button><\/th>/);
  assert.match(html, /<th class="p1" aria-sort="none"><button[^>]*data-sort-key="name">Name/);
  assert.match(html, /<th class="p1">Note<\/th>/);  // no key: a plain header
  Motion.toggleSort('qa-board', 'price');
  assert.deepEqual([...U.table(cols, rows, {sortTable: 'qa-board'}).matchAll(/<td class="p1">(\w+)<\/td>/g)].map(m => m[1]), ['SOL', 'ETH', 'BTC']);
  assert.deepEqual([...U.table(cols, rows).matchAll(/<td class="p1">(\w+)<\/td>/g)].map(m => m[1]), ['ETH', 'BTC', 'SOL']);  // unsorted by default
});

test('number ticks roll only the changed digits and tint by direction', () => {
  assert.deepEqual(Motion.changedDigits(null, '$98,758'), []);  // first paint: nothing to compare
  assert.deepEqual(Motion.changedDigits('$98,758', '$98,758'), []);
  assert.deepEqual(Motion.changedDigits('$98,758', '$98,761'), [5, 6]);
  assert.deepEqual(Motion.changedDigits('$9,999', '$10,001'), [1, 2, 4, 5, 6]);
  assert.equal(Motion.tickDirection('$98,758', '$98,761'), 1);
  assert.equal(Motion.tickDirection('−$261.09', '−$300.00'), -1);
  assert.equal(Motion.tickDirection('+1.2%', '+1.2%'), 0);
  assert.equal(Motion.tickDirection('—', '$5'), 0);
});

test('appearance resolves System by the OS; sheets settle to the nearest detent or dismiss', () => {
  assert.equal(Motion.resolveAppearance('system', true), 'dark'); assert.equal(Motion.resolveAppearance('system', false), 'light');
  assert.equal(Motion.resolveAppearance('light', true), 'light'); assert.equal(Motion.resolveAppearance('dark', false), 'dark');
  assert.deepEqual(Motion.APPEARANCES.map(([k]) => k), ['system', 'light', 'dark']);
  assert.deepEqual(Motion.DENSITIES.map(([k]) => k), ['comfortable', 'compact']);
  assert.equal(Motion.appearance(), 'dark'); assert.equal(Motion.density(), 'comfortable');  // no storage in node: the defaults
  assert.equal(Motion.settleDetent(0.2), null); assert.equal(Motion.settleDetent(0.55), 0.5); assert.equal(Motion.settleDetent(0.8), 0.92);
});

test('theme.css: no black or amber chrome left in the shell; light theme and reduced motion are wired', () => {
  const css = readFileSync(new URL('./theme.css', import.meta.url), 'utf8');
  const shell = css.slice(css.indexOf('header: brand, command line'), css.indexOf('---- page heading')).replace(/mask-image:[^;]*;/g, '');  // a mask is alpha, not colour
  assert.doesNotMatch(shell, /#000\b|background: var\(--amber\)|color: var\(--amber\)[^;]*; font: 700/);
  assert.match(css, /html\[data-theme="light"\]/);
  assert.match(css, /prefers-reduced-motion: reduce\) \{\s*:root[^}]*--dur-tick: 1ms/);
  for (const sel of ['.seg-ctl', '.sheet-panel', '.popover', '.toast', '.skeleton', '.tick-roll', '.page-enter', '.tab-pill']) assert.ok(css.includes(sel), sel);
  assert.doesNotMatch(css.slice(css.indexOf('panels and tables')), /\.v-bar h2 \{[^}]*text-transform: uppercase/);
});
