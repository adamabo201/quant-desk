import {test} from 'node:test';
import assert from 'node:assert/strict';
import {problems, verdict, views, within, litPixels, cspFindings, smoke, TimedOut, PAGES, PUBLIC_PAGES, WIDTHS, LOCALES, WEDGED_AFTER} from './smoke.mjs';

test('a clean page has no problems', () => {
  assert.deepEqual(problems({text: 5000}), []);
});

test('the #1200 Desk: panels collapsed to 2px fail', () => {
  assert.deepEqual(problems({text: 9500, narrow: ['briefing 2px', 'positions 2px']}), ['collapsed panels: briefing 2px, positions 2px']);
});

test('script errors, sideways scroll and an empty page each fail', () => {
  assert.deepEqual(problems({errors: ['script error: x is undefined'], overflow: true, text: 12}),
    ['script error: x is undefined', 'the page scrolls sideways', 'almost no text (12 characters)']);
});

test('the #3323 Record: a blank chart and a grid wider than its box fail', () => {
  assert.deepEqual(problems({text: 5000, blank: ['record-chart'], clipped: ['months 980px in 343px']}),
    ['blank charts (no pixel drawn): record-chart', 'content wider than its box: months 980px in 343px']);
});

test('a canvas is blank when every pixel is its background, transparent or solid', () => {
  assert.equal(litPixels(new Uint8ClampedArray(4 * 64)), 0);
  assert.equal(litPixels(new Uint8ClampedArray(4 * 64).fill(17)), 0);
  const drawn = new Uint8ClampedArray(4 * 64);
  drawn.set([200, 40, 40, 255], 4 * 8);
  assert.equal(litPixels(drawn), 1);
});

test('CSP: the chart library and the Cloudflare beacon are known, anything else is a finding', () => {
  const known = [
    {directive: 'style-src-attr', blocked: 'inline', source: 'https://example.com/vendor/lightweight-charts.js'},
    {directive: 'script-src-elem', blocked: 'https://static.cloudflareinsights.com/beacon.min.js', source: ''},
  ];
  assert.deepEqual(cspFindings(known), []);
  const other = {directive: 'style-src-attr', blocked: 'inline', source: 'https://example.com/site-record.js'};
  assert.deepEqual(cspFindings([...known, other, other]), ['CSP blocked inline (style-src-attr, from site-record.js)']);
  assert.deepEqual(problems({text: 5000, csp: [other]}), ['CSP blocked inline (style-src-attr, from site-record.js)']);
});

test('every page at both widths, with a valid locale and with the browser own', () => {
  assert.deepEqual(PAGES, ['desk', 'markets', 'execution', 'research', 'system', 'settings']);
  assert.deepEqual(PUBLIC_PAGES, ['/', '/record', '/strategies', '/method', '/about']);
  assert.deepEqual(WIDTHS, [1440, 375]);
  assert.deepEqual(LOCALES, ['en-US', null]);
  const all = views('http://proxy', 'https://site');
  assert.equal(all.length, (PAGES.length + PUBLIC_PAGES.length) * WIDTHS.length * LOCALES.length);
  assert.ok(all.some(v => v.url === 'https://site/record' && v.width === 375 && v.locale === null && v.signedOut));
  assert.ok(all.some(v => v.url === 'http://proxy/#desk' && !v.signedOut));
  assert.equal(views(null, 'https://site').length, PUBLIC_PAGES.length * 4);
});

test('a step that hangs ends as a timeout, never a wait', async () => {
  await assert.rejects(within(new Promise(() => {}), 20, 'the page'), (e) => e instanceof TimedOut && e.message === 'the page did not finish in 0.02 s');
  assert.equal(await within(Promise.resolve(7), 1000, 'x'), 7);
});

test('a hung page is "could not run", and the browser is given up after a few in a row', async () => {
  const hung = new Promise(() => {});
  const browser = {newContext: () => hung, close: () => hung};
  const rows = await smoke(null, null, async () => browser, {publicBase: 'https://site', timeout: 20});
  assert.equal(rows.length, PUBLIC_PAGES.length * 4);
  assert.ok(rows.every(r => r.couldNotRun && !r.problems.length));
  assert.match(rows[0].couldNotRun, /did not finish/);
  assert.match(rows[WEDGED_AFTER].couldNotRun, /skipped after 3 views in a row timed out/);
  assert.equal(verdict(rows).code, 3);
});

test('verdict: problems beat could-not-run, and only problems exit 1', () => {
  const ok = {page: 'desk', width: 1440, locale: 'en-US', problems: [], couldNotRun: null};
  const bad = {page: '/record', width: 375, locale: null, problems: ['blank charts (no pixel drawn): record'], couldNotRun: null};
  const skip = {page: '/about', width: 375, locale: 'en-US', problems: [], couldNotRun: 'the page did not finish in 30 s'};
  assert.deepEqual(verdict([ok]), {code: 0, lines: ['smoke: 1 of 1 page views pass']});
  assert.equal(verdict([ok, skip]).code, 3);
  const both = verdict([ok, bad, skip]);
  assert.equal(both.code, 1);
  assert.deepEqual(both.lines, ['FAIL /record at 375px, browser locale', '       blank charts (no pixel drawn): record',
    'SKIP /about at 375px: could not run (the page did not finish in 30 s)', 'smoke: 1 of 3 page views pass, 1 have problems, 1 could not run']);
});

test('a public page is short by design; a signed-in page that short is still empty', () => {
  assert.deepEqual(problems({text: 366, minText: 200}), []);
  assert.deepEqual(problems({text: 366}), ['almost no text (366 characters)']);
});

test('a page that did not load gets one more go, and only one', async () => {
  let goes = 0;
  const tab = (loads) => ({on() {}, goto: async () => { goes++; if (!loads()) throw new Error('page.goto: Timeout 20000ms exceeded.\nCall log'); },
    waitForTimeout: async () => {}, evaluate: async () => ({text: 5000}), screenshot: async () => {}});
  const browser = (loads) => ({newContext: async () => ({addInitScript: async () => {}, newPage: async () => tab(loads), close: async () => {}}), close: async () => {}});
  const once = await smoke('http://proxy', null, async () => browser(() => goes > 1), {timeout: 1000});
  assert.equal(goes, PAGES.length * 4 + 1);  // the first view twice, every other once
  assert.ok(once.every(r => !r.problems.length));
  goes = 0;
  const never = await smoke('http://proxy', null, async () => browser(() => false), {timeout: 1000});
  assert.equal(goes, PAGES.length * 4 * 2);
  assert.deepEqual(never[0].problems, ['did not load: page.goto: Timeout 20000ms exceeded.']);
});
