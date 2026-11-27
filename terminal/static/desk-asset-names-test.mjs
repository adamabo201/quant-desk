// User report 2026-10-10: "the first page doesn't even show the name of the assets that we hold anymore". The Desk's
// position cell shows the ticker (bold) and the asset's name (small, muted, one line below; full name in the title),
// from the server's positions_index `name`, else the bundled identity's name, else no name (never the ticker twice).
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import {knownAssetName} from './asset-identities.js';

const now = '2026-10-10T14:00:00Z';
M.setNow(() => Date.parse(now));
const row = (symbol, name, extra = {}) => ({symbol, ...(name === undefined ? {} : {name}), asset_class: 'us_equity', side: 'long', qty: 10, market_value: 1000,
  cost_basis: 990, unrealized_pl: 10, unrealized_intraday_pl: 1, owners: ['etf-sma-trend'], current_price: 100, ...extra});
const desk = () => ({at: now, accounts: {
  alpaca_strategy: {status: 'current', asOf: now, equity: 100000, dayChangeUSD: 0},
  positions_index: [
    row('DBC', 'Invesco DB Commodity Index Tracking Fund'),
    row('BMY', 'Bristol-Myers Squibb Company', {side: 'short', qty: -34, owners: ['ai-ideas']}),
    row('PEPEUSD', 'Pepe', {asset_class: 'crypto', qty: 1e8, current_price: 0.0000098, market_value: 980, owners: ['crypto-trend-basket']}),
    row('ZZZZ', null),
    row('AAPL'),  // an older server: no name served, the bundled identity names it
  ]}, plan: {value: {orders: []}}});

test('the blotter carries each Alpaca holding\'s name, never the ticker as a name', () => {
  const rows = new Map(D.blotter(desk()).rows.map(r => [r.symbol, r]));
  assert.deepEqual(['DBC', 'BMY', 'PEPEUSD', 'ZZZZ', 'AAPL'].map(s => [rows.get(s).name, rows.get(s).assetName]),
    [['DBC', 'Invesco DB Commodity Index Tracking Fund'], ['BMY', 'Bristol-Myers Squibb Company'], ['PEPE', 'Pepe'], ['ZZZZ', null], ['AAPL', 'Apple']]);
  assert.equal(rows.get('DBC').full, 'Invesco DB Commodity Index Tracking Fund · DBC');
  assert.equal(knownAssetName('NOPE'), null);
});

test('the position cell shows the ticker and the name on the line below, with qty, entry, price, value and P&L kept', () => {
  const html = DV.deskPage(desk(), {}, {view: 'full'});
  assert.match(html, /<span class="nm-stack" title="Invesco DB Commodity Index Tracking Fund · DBC"><span class="nm nm-tk">DBC<\/span><small class="nm-full">Invesco DB Commodity Index Tracking Fund<\/small><\/span>/);
  assert.match(html, /<span class="nm nm-tk">PEPE<\/span><small class="nm-full">Pepe<\/small>/);
  assert.match(html, /<span class="nm" title="ZZZZ">ZZZZ<\/span>/);  // no name: the ticker alone, no empty second line
  assert.doesNotMatch(html, /<small class="nm-full">ZZZZ</);
  for (const h of ['Qty', 'Avg entry', 'Price', 'Value', 'Open P&amp;L']) assert.ok(html.includes(h), h);
});

test('the name line is one muted line cut with an ellipsis at every width', () => {
  const css = readFileSync(new URL('./desk.css', import.meta.url), 'utf8');
  assert.match(css, /\.blot \.nmb \.nm-full \{ display: block; max-width: 100%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;[^}]*color: var\(--muted\); \}/);
  assert.match(css, /\.blot \.nmb \.nm-stack \{ display: flex; flex-direction: column; flex: 1 1 8ch; min-width: 0; overflow: hidden;/);
  assert.match(css, /\.blot \.nmb \.nm-stack \.nm-tk \{ font-weight: 700; \}/);
});

// Layout audit 2026-10-10, redone for #2142: Position once got a pixel width (200 px, 168 px on a phone) so the fixed-layout
// table could scroll sideways. Now no column has a pixel width: the table lays itself out, the lower-priority columns give
// way by the panel's own width, and a phone gets one stacked card per position with every column labelled.
test('the Position column is fluid: no pixel widths, priorities drop by container width, cards on a phone', () => {
  const css = readFileSync(new URL('./desk.css', import.meta.url), 'utf8');
  const html = DV.deskPage(desk(), {}, {view: 'full'});
  assert.match(html, /<th class="p1 c-name"/);
  assert.doesNotMatch(html, /data-w=/);
  assert.doesNotMatch(css, /[;{]\s*min-width:\s*\d{3,}px/, 'no table or panel minimum of hundreds of pixels');
  assert.doesNotMatch(css, /\bwidth:\s*\d+px\s*!important/, 'no pixel column widths');
  assert.doesNotMatch(css, /\.blot \{ min-width:/);
  assert.match(css, /\n\.v2 :is\(\.dk, \.desk-home\) \.blot \.c-name \{ position: sticky; left: 0;/);
  assert.match(css, /@container \(max-width: 1519px\) \{ \.blot :is\(th, td\)\.p3 \{ display: none; \} \}/);
  assert.match(css, /@container \(max-width: 1179px\) \{ \.blot :is\(th, td\):is\(\.p2, \.c-entry\) \{ display: none; \} \}/);
  assert.match(css, /@media \(max-width: 899px\) \{[^@]*desk-position-scroll:has\(\.blot:not\(\.blot-simple\)\) \{ overflow-x: visible; \}/);
  assert.match(css, /td::before \{ content: attr\(data-label\);/);
  for (const k of ['c-pct', 'c-day']) assert.match(html, new RegExp(`<th class="p3 n ${k}"`));
  assert.match(html, /<th class="p2 c-strat"/);
  assert.match(html, /<td class="p1 c-name" data-label="Position">/);
});

test('group subtotals start at the left inside the visible scroll area', () => {
  const css = readFileSync(new URL('./desk.css', import.meta.url), 'utf8');
  assert.match(css, /\.desk-group-summary \{ display: flex; align-items: center; justify-content: flex-start;/);
  assert.doesNotMatch(css, /justify-content: space-between; flex-wrap: wrap; gap: 3px 16px/);
  assert.match(css, /\.v2 :is\(\.dk, \.desk-home\) \.desk-position-scroll \{ overflow-x: auto; overscroll-behavior-x: contain; container-type: inline-size; \}/);
  assert.match(css, /\.v2 :is\(\.dk, \.desk-home\) \.blot \.desk-group-summary \{ position: sticky; left: 8px; z-index: 2; max-width: calc\(100cqw - 16px\); \}/);
});

test('on a phone each row carries its value and open P&L under the name', () => {
  const css = readFileSync(new URL('./desk.css', import.meta.url), 'utf8');
  const html = DV.deskPage(desk(), {}, {view: 'full'});
  assert.match(html, /<small class="desk-mobile-money" aria-hidden="true"[^>]*>\$1,000 · <span class="up">\+\$10\.00<\/span><\/small>/);
  assert.match(css, /\n\.desk-mobile-money \{ display: none; \}/);
  assert.match(css, /\.desk-mobile-money \{ display: block;/);
});

test('the dead Desk overrides are gone: one KPI grid per width and one width per stop and next column', () => {
  const css = readFileSync(new URL('./desk.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /\.9fr 1\.05fr|\.8fr 1\.5fr|1fr 1\.25fr 1\.25fr 1fr/);  // the old 7- and 4-column KPI grids
  assert.equal(css.match(/\.c-stop \{ [^}]*width:/g).length, 1);
  assert.equal(css.match(/\.c-next \{ [^}]*width:/g).length, 1);
  assert.doesNotMatch(css, /th\.c-next \{ width/);
});
