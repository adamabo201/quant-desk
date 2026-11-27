// Every stat cell says where its number comes from and when (docs/product/ui-spec.md rule 7): the hover holds
// "as of <time>" for a served figure and "source: <name>" for every figure, served or not.
import test from 'node:test';
import assert from 'node:assert/strict';
import {renderPages} from './desk-budget-fixture.mjs';

const unescape = s => s.replaceAll('&#39;', "'").replaceAll('&quot;', '"').replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&amp;', '&');
const cellsOf = html => [...html.matchAll(/<div class="stat([^"]*)"([^>]*?) data-tip="([^"]*)"/g)]
  .map(m => ({missing: m[1].includes('is-missing'), key: (m[2].match(/data-stat="([^"]*)"/) || [])[1] || '?', tip: unescape(m[3])}));

test('every stat cell on every page names its source, and its as-of when it has a value', () => {
  const found = {};
  for (const {page, state, html} of renderPages().filter(p => p.state === 'full')) {
    const cells = cellsOf(html);
    found[page] = cells.length;
    for (const c of cells) {
      assert.match(c.tip, /(^|\n)source: \S/, `${page} / ${c.key}: no source`);
      if (!c.missing) assert.match(c.tip, /(^|\n)as of \S/, `${page} / ${c.key}: no as-of`);
    }
  }
  // The walk is real: each page that has a strip yields its cells.
  for (const [page, n] of Object.entries({desk: 5, markets: 5, trades: 5, research: 5, system: 5})) assert.ok(found[page] >= n, `${page}: ${found[page]} cells`);
});

test('an as-of is a time, never a description of the source', () => {
  for (const {page, html} of renderPages().filter(p => p.state === 'full')) {
    for (const c of cellsOf(html)) assert.doesNotMatch(c.tip, /as of (broker list|capped|live)\b/, `${page} / ${c.key}`);
  }
});
