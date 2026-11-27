import {shortTapTargets} from './tap-targets.js';
import {test, expect} from '@playwright/test';
import {writeFileSync, mkdirSync} from 'node:fs';
import {fullDesk, fullData, fullRead, fullBars, fullFills, fullResearch, fullSystem, fullErrors} from '../../terminal/static/desk-budget-fixture.mjs';

// The Desk at every width, with the full book (the fixtures render.spec.js uses): Simple and "All details" never
// scroll sideways (page or any block in #page), and on a phone every visible Desk control is a 44 px tap target (#2142).
const SHOTS = process.env.DESK_SHOTS;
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
  const small = all.filter(e => e.matches('a[href],button,[role=button],[role=tab],input:not([type=hidden]),select,summary') && !e.closest('.answer-pts') && !e.matches('.stat-link') && e.getBoundingClientRect().height < 43.5)
    .map(e => `${path(e)} "${(e.textContent || e.getAttribute('aria-label') || '').trim().slice(0, 18)}" ${Math.round(e.getBoundingClientRect().width)}x${Math.round(e.getBoundingClientRect().height)}`);
  const pg = document.getElementById('page').getBoundingClientRect();
  return {pageScroll: document.documentElement.scrollWidth - innerWidth, sideways, small, pageW: Math.round(pg.width)};
});
for (const view of ['simple', 'full']) {
  test(`desk ${view} fits without sideways scroll`, async ({page}, info) => {
    const width = page.viewportSize().width, errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await routes(page); await page.goto('/#desk');
    await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
    if (view === 'full') await page.locator('[data-desk-view="full"]').first().click();
    await expect(page.locator(view === 'full' ? '.blot' : '.dk-table').first()).toBeVisible();
    await page.waitForTimeout(500);
    const m = await probe(page);
    if (SHOTS) { mkdirSync(SHOTS, {recursive: true}); await page.screenshot({path: `${SHOTS}/desk-${view}-${width}.png`, fullPage: true}); await page.locator('#positions').screenshot({path: `${SHOTS}/pos-${view}-${width}.png`}); writeFileSync(`${SHOTS}/desk-${view}-${width}.json`, JSON.stringify(m, null, 1)); }
    expect(errors).toEqual([]);
    expect(m.pageScroll, 'no horizontal page scroll').toBeLessThanOrEqual(1);
    expect(m.sideways, 'no block in #page scrolls sideways').toEqual([]);
    if (width <= 430) expect(m.small, 'every Desk control is at least 44 px tall on a phone').toEqual([]);
    if (width <= 430) expect(await shortTapTargets(page), 'every control is 44 px on both sides on a phone (hit box, qa/staging/tap-targets.js)').toEqual([]);
    if (width <= 430) expect(await page.evaluate(() => [...document.querySelectorAll('.dk-ticker')].filter(td => td.scrollWidth > td.clientWidth + 1).map(td => td.textContent.trim().slice(0, 30))), 'a position title is wrapped, never cut').toEqual([]);
  });
}
test('the Desk grid fills the page (no cap of its own)', async ({page}) => {
  await routes(page); await page.goto('/#desk');
  await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
  const [dk, pg] = await page.evaluate(() => [document.querySelector('.dk').getBoundingClientRect().width, document.getElementById('page').getBoundingClientRect().width]);
  expect(dk, 'the grid is as wide as the page content').toBeGreaterThan(pg - 80);
});
