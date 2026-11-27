import {test, expect} from '@playwright/test';
import {writeFileSync, mkdirSync} from 'node:fs';
import {shortTapTargets} from './tap-targets.js';
import {fullDesk, fullData, fullRead, fullBars, fullFills, fullResearch, fullSystem, fullErrors} from '../../terminal/static/desk-budget-fixture.mjs';

// Markets, Research and System (Health, Settings) at 375, 768, 1024, 1440 and 1920 with the full fixtures (#2142 c):
// the page and nothing in #page scrolls sideways; on a phone every visible control is a 44 px tap target (the answer's own sentence links are the one exemption: they are the sentence, each a whole line or more of text; its
// source chips and the inline source links are checked by hit box, a transparent border and padding that make 44 px); no text is cut by overflow: hidden unless a tap or focus opens the full text (data-tip, a drawer link).
const SHOTS = process.env.PAGES_SHOTS;
const routes = async page => {
  const now = new Date().toISOString(), ctx = page.context();
  await ctx.route(/\/api\/desk(\?|$)/, r => r.fulfill({json: fullDesk()}));
  await ctx.route(/\/api\/pulse(\?|$)/, r => r.fulfill({json: {...fullData().pulse, at: now, heartbeat: now, events: fullErrors(now)}}));
  await ctx.route(/\/api\/equity(\?|$)/, r => r.fulfill({json: fullData().equity.alpaca}));
  await ctx.route(/\/api\/market_read(\?|$)/, r => r.fulfill({json: fullRead(now)}));
  await ctx.route(/\/api\/bars\?/, r => r.fulfill({json: fullBars(new URL(r.request().url()).searchParams.get('symbol'))}));
  await ctx.route(/\/api\/research(\?|$)/, r => r.fulfill({json: fullResearch(now)}));
  await ctx.route(/\/api\/system(\?|$)/, r => r.fulfill({json: fullSystem(now)}));
  await ctx.route(/\/api\/list\?kind=fills/, r => r.fulfill({json: {items: fullFills(now)}}));
  await ctx.route(/\/api\/list\?kind=activity/, r => r.fulfill({json: {items: fullErrors(now)}}));
};
const probe = page => page.evaluate(() => {
  const shown = el => el.getClientRects().length > 0 && el.checkVisibility({visibilityProperty: true}) && !(el.tagName === 'SUMMARY' ? el.parentElement.parentElement : el).closest('details:not([open])');
  const path = e => { const b = []; for (let x = e; x && x.id !== 'page' && b.length < 3; x = x.parentElement) b.unshift(x.tagName.toLowerCase() + (x.id ? '#' + x.id : '') + (x.classList[0] ? '.' + x.classList[0] : '')); return b.join('>'); };
  const all = [...document.querySelectorAll('#page *')].filter(shown);
  const sideways = all.filter(e => /auto|scroll/.test(getComputedStyle(e).overflowX) && e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0).map(e => `${path(e)} ${e.clientWidth}<${e.scrollWidth}`);
  const inline = e => e.matches('a.src-link, .src-mark > a, .src-chip') && [-21.5, 21.5].every(dy => { const r = e.getBoundingClientRect(), t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2 + dy); return !!t && (e === t || e.contains(t)); });
  const small = all.filter(e => e.matches('a[href],button,[role=button],[role=tab],input:not([type=hidden]),select,summary,[data-tip][tabindex],[data-w][tabindex]') && !(e.closest('.answer-pts') && !e.matches('.src-chip')) && !e.matches('.stat-link') && !inline(e) && e.getBoundingClientRect().height < 43.5)
    .map(e => `${path(e)} "${(e.textContent || e.getAttribute('aria-label') || '').trim().slice(0, 18)}" ${Math.round(e.getBoundingClientRect().width)}x${Math.round(e.getBoundingClientRect().height)}`);
  const tap = e => !!e.closest('[data-tip][tabindex], summary, [data-subject], [data-pos], [data-id]');
  const cut = all.filter(e => e.textContent.trim() && e.children.length <= 3 && /hidden|clip/.test(getComputedStyle(e).overflowX) && e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 8 && !tap(e))
    .map(e => `${path(e)}: ${e.textContent.trim().slice(0, 28)}`);
  const pg = document.getElementById('page').getBoundingClientRect();
  return {pageScroll: document.documentElement.scrollWidth - innerWidth, sideways, small, cut, pageW: Math.round(pg.width), vh: innerHeight};
});
const PAGES = [['markets', '#markets', '#market-state'], ['research', '#research', '#section\\:sleeves'], ['system', '#system', '.g-sys'], ['settings', '#system/settings', '#page .v-panel']];
const check = async (page, id, hash, ready, width) => {
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await routes(page); await page.goto('/' + hash);
  await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
  await expect(page.locator(ready).first()).toBeVisible();
  await page.waitForTimeout(600);
  const m = await probe(page);
  if (SHOTS) { mkdirSync(SHOTS, {recursive: true}); await page.screenshot({path: `${SHOTS}/${id}-${width}.png`, fullPage: true}); writeFileSync(`${SHOTS}/${id}-${width}.json`, JSON.stringify(m, null, 1)); }
  expect(errors).toEqual([]);
  expect.soft(m.pageScroll, 'no horizontal page scroll').toBeLessThanOrEqual(1);
  expect.soft(m.sideways, 'no block in #page scrolls sideways').toEqual([]);
  if (width <= 430) expect.soft(m.small, 'every control is at least 44 px tall on a phone').toEqual([]);
  if (width <= 430) expect.soft(await shortTapTargets(page), 'every control is 44 px on both sides on a phone (hit box, qa/staging/tap-targets.js)').toEqual([]);
  if (width <= 768) expect.soft(m.cut, 'no text is cut without a tap path').toEqual([]);
};
for (const [id, hash, ready] of PAGES) {
  test(`${id} fits the screen`, async ({page}) => check(page, id, hash, ready, page.viewportSize().width));
  test(`${id} fits a tablet`, async ({page}, info) => {
    test.skip(info.project.name !== '1024px', 'the tablet width runs once');
    await page.setViewportSize({width: 768, height: 1024});
    await check(page, id, hash, ready, 768);
  });
}

