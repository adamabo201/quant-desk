import {shortTapTargets} from './tap-targets.js';
import {test, expect} from '@playwright/test';
import {writeFileSync, mkdirSync} from 'node:fs';
import {fullDesk, fullData, fullRead, fullBars, fullFills, fullResearch, fullSystem, fullErrors} from '../../terminal/static/desk-budget-fixture.mjs';

// Trades at every width with the full book (the fixtures render.spec.js uses): Today, Journal and Costs never scroll
// sideways (page or any block in #page), on a phone every visible Trades control is a 44 px tap target and a filled
// row shows its size, price and time without a tap (#2142 b2).
const SHOTS = process.env.TRADES_SHOTS;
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
  const small = all.filter(e => e.matches('a[href],button,[role=button],[role=tab],input:not([type=hidden]),select,summary,[data-tip][tabindex]') && !e.closest('.answer-pts') && !e.matches('.stat-link') && e.getBoundingClientRect().height < 43.5)
    .map(e => `${path(e)} "${(e.textContent || e.getAttribute('aria-label') || '').trim().slice(0, 18)}" ${Math.round(e.getBoundingClientRect().width)}x${Math.round(e.getBoundingClientRect().height)}`);
  const pg = document.getElementById('page').getBoundingClientRect();
  const row = document.querySelector('#orders-table tr.row[data-state="filled"]');
  const cell = c => { const e = row && row.querySelector('td.' + c); if (!e || !e.getClientRects().length) return null; const b = e.getBoundingClientRect(); return b.width > 0 && b.right <= innerWidth + 1 && b.left >= -1 ? (e.textContent || '').trim() : null; };
  const strip = document.querySelector('.trd-stats'), sb = strip && strip.getBoundingClientRect();
  return {pageScroll: document.documentElement.scrollWidth - innerWidth, sideways, small, pageW: Math.round(pg.width),
    row: row ? {when: cell('c-when'), size: cell('c-size'), price: cell('c-price'), strategy: cell('c-strategy'), rowH: Math.round(row.getBoundingClientRect().height)} : null,
    stripBottom: sb ? Math.round(sb.bottom) : null, vh: innerHeight};
});
for (const [id, hash, ready] of [['today', '#trades', '#orders'], ['journal', '#trades/journal', '.journal'], ['costs', '#trades/costs', '#cockpit']]) {
  test(`trades ${id} fits without sideways scroll`, async ({page}) => {
    const width = page.viewportSize().width, errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await routes(page); await page.goto('/' + hash);
    await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
    await expect(page.locator(ready).first()).toBeVisible();
    await page.waitForTimeout(500);
    if (id === 'today') for (const s of await page.locator('#orders details.dk-more > summary').all()) await s.click();
    const m = await probe(page);
    if (SHOTS) { mkdirSync(SHOTS, {recursive: true}); await page.screenshot({path: `${SHOTS}/trades-${id}-${width}.png`, fullPage: true}); writeFileSync(`${SHOTS}/trades-${id}-${width}.json`, JSON.stringify(m, null, 1)); }
    expect(errors).toEqual([]);
    expect(m.pageScroll, 'no horizontal page scroll').toBeLessThanOrEqual(1);
    expect(m.sideways, 'no block in #page scrolls sideways').toEqual([]);
    if (width <= 430) expect(m.small, 'every Trades control is at least 44 px tall on a phone').toEqual([]);
    if (width <= 430) expect(await shortTapTargets(page), 'every control is 44 px on both sides on a phone (hit box, qa/staging/tap-targets.js)').toEqual([]);
    if (id === 'today' && width <= 430) {
      expect(m.row, 'the fixtures hold a filled order').not.toBeNull();
      expect(m.row.when, 'a filled row shows its time').toBeTruthy();
      expect(m.row.size, 'a filled row shows its size').toBeTruthy();
      expect(m.row.price, 'a filled row shows its price').toBeTruthy();
      expect(m.row.rowH, 'a phone row is two lines, not a tall column').toBeLessThan(110);
    }
    if (id === 'today' && width === 375) expect(m.stripBottom, 'the answer and stat strip fit the first screen').toBeLessThan(m.vh);
  });
}
test('the Trades page grows with the screen (no cap of its own)', async ({page}) => {
  await routes(page); await page.goto('/#trades');
  await expect(page.locator('#orders')).toBeVisible();
  const [w, pg] = await page.evaluate(() => [document.getElementById('orders').getBoundingClientRect().width, document.getElementById('page').getBoundingClientRect().width]);
  expect(w, 'the orders panel is as wide as the page content').toBeGreaterThan(pg - 80);
});
