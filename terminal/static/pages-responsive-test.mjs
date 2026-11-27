import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fullDesk} from './desk-budget-fixture.mjs';
import {sleevesPanel} from './v2-research.js';

// Markets, Research and System on every width (#2142 c). The browser proof is qa/staging/render-pages.spec.js;
// these guards fail at source level without the fix, so they also cover what no fixture renders (the instruments table).
const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const css = read('./v2.css'), theme = read('./theme.css'), desk = read('./desk.css');
const pages = ['v2-markets.js', 'v2-research.js', 'v2-views.js', 'settings.js', 'v2-execution.js'].map(read);
const rules = (re, src = css) => src.split('\n').filter(l => re.test(l));
const decl = l => l.slice(l.lastIndexOf('{'));  // the last declaration block of a line, without its media query
const PX = /(?<![-\w])width:\s*(?!1px)\d+px/;  // a pixel width (1px is the visually-hidden header row)

test('the instruments table has fluid columns and never scrolls sideways', () => {
  assert.doesNotMatch(css, /min-width:\s*760px/);
  for (const l of rules(/#market-instruments/)) assert.doesNotMatch(decl(l), /(?<![-\w])width:\s*(\d+px|(?!100%)\d+%)|min-width:\s*\d+px|table-layout:\s*fixed/, l);
  assert.doesNotMatch(css, /\.market-instruments-scroll \{[^}]*overflow-x:\s*auto/);
  assert.match(css, /@media \(max-width: 767px\) \{\n  #market-instruments, #market-instruments tbody/, 'the phone card applies up to 767 px');
});
test('no table of these pages sets a pixel column width', () => {
  for (const src of pages) assert.doesNotMatch(src, /\bw: '/);
  for (const l of rules(/#settings-table|#alpha-table|\.rs-table|#sector-table|#market-state|#health-table/)) assert.doesNotMatch(decl(l), PX, l);
});
test('System grid and label widths are fluid', () => {
  assert.match(css, /\.g-sys \{ grid-template-columns: repeat\(auto-fit, minmax\(min\(100%, 36rem\), 1fr\)\)/);
  assert.doesNotMatch(css, /\.g-sys \{[^}]*3fr/);
  for (const l of rules(/^\.g-sys|\.workspace \.g-sys/)) assert.doesNotMatch(l, /minmax\(0, 1fr\)\s*\}?\s*$/, 'no breakpoint pins the grid to one column');
  assert.doesNotMatch(rules(/^\.lines \.t \{|^\.steps li b \{|^\.lines \.nm \{/).join('\n'), PX);
});
test('Markets: the regime sits beside its inputs and the calendar beside the sectors; one column under 1024px', () => {
  assert.match(desk, /\.v2 \.mk-grid \{ display: grid;[^}]*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/);
  assert.match(desk, /\.v2 \.mk-regime-row \{ grid-template-columns: minmax\(0, 2fr\) minmax\(0, 3fr\); \}/);
  assert.ok(desk.indexOf('.v2 .mk-regime-row {') < desk.indexOf('@media (max-width: 1023px) {\n  .v2 .mk-grid'),'the phone and tablet collapse comes later, so it wins');
});
test('Markets: market state and sectors become stacked rows on a phone, nothing cut', () => {
  const phone = css.slice(css.indexOf('/* Markets, Research and System on every width'));
  assert.match(phone, /#market-state-watched\) thead \{ position: absolute/);
  assert.match(phone, /td\.c-pts::before \{ content: "Points "/);
  assert.match(phone, /#sector-table \.sort-h \{ min-height: var\(--tap\)/);
  assert.match(phone, /white-space: normal; overflow: visible; text-overflow: clip/);
  assert.match(pages[0], /cls: 'c-name'/); assert.match(pages[0], /cls: 'c-pts'/);
});
test('Research: the sleeves table moves "what it trades" under the name from 768 to 1099 px and is a card on a phone', () => {
  assert.match(css, /@media \(min-width: 768px\) and \(max-width: 1099px\) \{\n  \.rs-table :is\(th, td\)\.rs-what \{ display: none; \}\n  \.rs-table td\.rs-name::after \{ content: attr\(data-what\)/);
  assert.match(css, /\.v2 \.tbl\.dk-table\.rs-table tr\.row \{ display: grid; grid-template-columns: minmax\(0, 1fr\) minmax\(0, 1fr\); grid-template-areas: "name verdict" "rec risk" "next next" "what what" "why why"/);
  assert.match(css, /-webkit-line-clamp: 3/);
});
test('Research: a long reason is a one-line thesis and a tap, a short one is plain; the figures carry tap notes, not titles', () => {
  const d = fullDesk();
  d.alphas = d.alphas.map((a, i) => i === 0 ? {...a, hypothesis: 'Trend following on US ETFs: hold each sleeve while its price is above the 200-day average and step aside below it, rebalanced at the session close.'} : a);
  const html = sleevesPanel(d, {});
  assert.match(html, /<details class="rs-more"><summary class="rs-cell">Trend following on US ETFs<\/summary><p class="rs-rest">Trend following on US ETFs: hold each strategy[^<]*session close\.<\/p>/, 'a one-line thesis, the whole hypothesis under it');
  assert.equal((html.match(/class="rs-more"/g) || []).length, 2, 'the two long hypotheses fold; the strategy without one is a dash');
  assert.match(html, /class="dk-ticker rs-name" data-what="/);
  assert.doesNotMatch(html, /class="rs-cell" title=/);
  assert.match(html, /tabindex="0" data-tip="/);
  assert.match(read('./v2.js'), /const more = t\.closest\('details\.rs-more'\)/, 'the toggle is not the row\'s drawer opener');
});
test('touch sizes use the width query, not the pointer alone', () => {
  assert.match(theme, /@media \(max-width: 767px\), \(hover: none\) and \(pointer: coarse\) \{\n  \.v2 \.src-chip, \.v2 \.answer-pts \.src-chip \{[^}]*border: 12px solid transparent; border-inline-width: 4px/);
  assert.match(desk, /@media \(max-width: 767px\), \(hover: none\) and \(pointer: coarse\) \{\n  \.v2 \.pg-filter select \{ min-height: 44px/);
});
test('System health: a row is name and last run, then the reason; errors show their whole message', () => {
  assert.match(css, /#venue-summary\) tr\.row \{ display: grid; grid-template-columns: minmax\(0, 1fr\) auto auto/);
  assert.match(css, /\.errs \.ev \{ white-space: normal; overflow: visible/);
  assert.match(pages[2], /id: 'health-table'/);
});
