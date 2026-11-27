// Owner report 2026-10-23, phone: scrolling the Desk was jumpy, and the BTC perp row covered the OKX demo menu.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as V from './v2-views.js';

const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');

test('background reads wait for the reader to stop touching and scrolling before they re-render the page', () => {
  const js = read('./v2.js');
  assert.match(js, /deskPoll = setInterval\(\(\) => \{ if \(!document\.hidden\) \{ loadDesk\(renderWhenIdle\); load\('pulse', '\/api\/pulse', renderWhenIdle\); refreshMarketRead\(renderWhenIdle\);/);
  assert.match(js, /\/api\/list\?kind=\$\{kind\}&offset=0&limit=\$\{limit\}`, renderWhenIdle/);
  assert.match(js, /if \(touching \|\| Date\.now\(\) - scrolledAt < 400\)/);
  assert.match(js, /window\.addEventListener\('touchstart', \(\) => \{ touching = true; \}/);
});

test('the positions group header stays pinned above the pinned ticker cells when the table scrolls sideways', () => {
  const css = read('./desk.css');
  assert.match(css, /\.v2 :is\(\.dk, \.desk-home\) \.blot tr\.gsum > td \{ overflow: visible; \}/);
  assert.match(css, /\.desk-group-summary \{ position: sticky; left: 8px; z-index: 2;/);
});

test('every Desk block names its grid area in every Desk template, so no panel adds implicit tracks', () => {
  // The AI analyst panel once had no area in theme.css and collapsed the briefing to a 2 px column (2026-10-23).
  const css = read('./desk.css');
  const areas = [...css.matchAll(/\n\.dk-(?:stats|chart|side) \{ grid-area: ([a-z]+);/g)].map(m => m[1]);
  assert.ok(areas.includes('stats') && areas.includes('chart') && areas.includes('side'));
  assert.match(css, /\.dk-positions, \.v2 \.dk > \.d-blot \{ grid-area: pos; \}/);
  const templates = [...css.matchAll(/\.v2 \.dk \{[^}]*grid-template-areas: ([^;]+);/g)].map(m => m[1]);
  assert.equal(templates.length, 2, 'desktop and one column');
  for (const tpl of templates) for (const a of [...areas, 'pos']) assert.match(tpl, new RegExp(`\\b${a}\\b`), `"${a}" missing from ${tpl}`);
});
