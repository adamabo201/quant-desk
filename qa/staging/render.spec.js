import {test, expect} from '@playwright/test';
import {ORIGIN} from './render.config.js';
import {shortTapTargets} from './tap-targets.js';
import {PAGES} from '../../terminal/static/v2-model.js';
import {writeFileSync} from 'node:fs';
import {budgetOf, fullDesk, fullData, fullRead, fullBars, fullFills, fullResearch, fullSystem, fullErrors} from '../../terminal/static/desk-budget-fixture.mjs';

// Viewport checks (issue #2142): the same four tests on every page and width, all in the page itself.
// (i) the page never scrolls sideways; (ii) nothing visible inside #page scrolls sideways either; (iii) at 375 px every shell
// control has a 44 px hit box; (iv) at 1920 px the page is wider than 1440 px and running text in an answer holds 80 characters.
// A closed <details> keeps its boxes in Chromium, so every walk skips what sits in one.
const sidewaysInPage = (page, allow = []) => page.evaluate(allow => {
  const shown = el => el.getClientRects().length > 0 && el.checkVisibility({visibilityProperty: true}) && !el.closest('details:not([open])');
  return [...document.querySelectorAll('#page *')].filter(el => shown(el) && !allow.some(a => el.matches(a)) && /^(auto|scroll)$/.test(getComputedStyle(el).overflowX) && el.scrollWidth > el.clientWidth + 1)
    .map(el => `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.classList[0] ? '.' + el.classList[0] : ''} ${el.clientWidth}<${el.scrollWidth}`);
}, allow);
// A hit box is what a finger lands on: the control's own box plus its pseudo-element, so probe 22 px above and below its centre.
const shortHitBoxes = (page, selector) => page.evaluate(selector => [...document.querySelectorAll(selector)]
  .filter(el => el.getClientRects().length > 0 && el.checkVisibility({visibilityProperty: true}))
  .map(el => {
    const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    const hits = [y - 21.5, y + 21.5].map(py => { const t = document.elementFromPoint(x, py); return !!t && (el === t || el.contains(t)); });
    return hits.every(Boolean) ? null : `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.classList[0] ? '.' + el.classList[0] : ''} ${Math.round(r.width)}x${Math.round(r.height)}`;
  }).filter(Boolean), selector);
const SHELL_CONTROLS = '.v-head button, .v-head a, .v-head select, #tabs a, #segments a';
// Text blocks in an answer: no wider than 80 characters (the "ch" of the block's own font), plus 2 px for rounding.
const wideAnswerText = page => page.evaluate(() => [...document.querySelectorAll('#page .answer :is(p, li, .pt)')]
  .filter(el => el.getClientRects().length > 0 && !el.closest('details:not([open])') && el.textContent.trim().length > 40)
  .map(el => { const probe = document.createElement('span'); probe.style.cssText = 'position:absolute;visibility:hidden;width:80ch;'; el.appendChild(probe);
    const ch80 = probe.getBoundingClientRect().width; probe.remove(); return {text: el.textContent.trim().slice(0, 30), width: Math.round(el.getBoundingClientRect().width), ch80: Math.round(ch80)}; })
  .filter(b => b.width > b.ch80 + 2));
const viewportChecks = async (page, info, {allow = []} = {}) => {
  const width = page.viewportSize().width;
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 'no horizontal page scroll').toBeLessThanOrEqual(1);
  expect(await sidewaysInPage(page, allow), 'nothing inside the page scrolls sideways').toEqual([]);
  if (width <= 430) expect(await shortHitBoxes(page, SHELL_CONTROLS), 'shell controls have a 44 px hit box').toEqual([]);
  if (width <= 430) expect(await shortTapTargets(page), 'every control is 44 px on both sides on a phone (hit box, qa/staging/tap-targets.js)').toEqual([]);
  if (width >= 1920) {
    expect((await page.locator('#page').boundingBox()).width, 'the page uses the screen').toBeGreaterThan(1440);
    expect(await wideAnswerText(page), 'answer text holds 80 characters').toEqual([]);
  }
};

// Each page of the real UI against the real dev service on empty state: it must finish rendering, name itself,
// throw nothing, fit the viewport, keep every panel readably wide and ask nothing outside the loopback origin. A page that degrades to its
// "unavailable" states passes; a page that crashes, hangs busy or overflows at 375 px does not.
for (const {id, title} of PAGES) {
  test(`${id} renders`, async ({page}, info) => {
    const errors = [], outside = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
    await page.context().route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === ORIGIN) return route.continue();
      outside.push(url.origin);
      return route.abort('blockedbyclient');
    });
    await page.goto(`/#${id}`);
    await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
    await expect(page.locator('#workspace-title')).toHaveText(title);
    await expect(page.locator('#page')).not.toBeEmpty();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    // #1200: the Desk threw nothing and did not overflow, but its panels rendered 2 px wide.
    const narrow = await page.evaluate(() => {
      const floor = Math.min(240, window.innerWidth / 2);
      return [...document.querySelectorAll('#page .v-panel')].filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden' && !el.closest('details:not([open])'))
        .map(el => ({panel: el.querySelector('h2,h3,.v-panel-title')?.textContent?.trim().slice(0, 40) || el.className, width: Math.round(el.getBoundingClientRect().width)}))
        .filter(p => p.width < floor);
    });
    await page.screenshot({path: info.outputPath(`${id}.png`), fullPage: false});
    expect(errors, 'no uncaught errors or console errors').toEqual([]);
    expect(overflow, 'no horizontal page scroll').toBeLessThanOrEqual(1);
    await viewportChecks(page, info);
    expect(narrow, 'no visible panel narrower than min(240 px, half the viewport)').toEqual([]);
    expect([...new Set(outside)], 'no request outside the loopback origin').toEqual([]);
  });
}

// The Desk with a full book (invented values, desk-budget-fixture.mjs): the same page, its budgets in a real browser, and a
// click on every control the tidy shell touched (tabs, Show all, Show more, a row's drawer, notifications). Only /api/desk,
// /api/pulse and /api/equity are answered from the fixture; everything else is the real dev service.
test('full Desk: first screen, budgets and every control', async ({page}, info) => {
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  await page.context().route(/\/api\/desk(\?|$)/, route => route.fulfill({json: fullDesk()}));
  await page.context().route(/\/api\/pulse(\?|$)/, route => route.fulfill({json: {...fullData().pulse, at: new Date().toISOString(), heartbeat: new Date().toISOString()}}));
  await page.context().route(/\/api\/equity(\?|$)/, route => route.fulfill({json: fullData().equity.alpaca}));
  await page.goto('/#desk');
  await expect(page.locator('.answer-t')).toContainText('$98,563, down $156 today');
  await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
  await page.screenshot({path: info.outputPath('desk-full-first-screen.png'), fullPage: false});
  await page.screenshot({path: info.outputPath('desk-full-page.png'), fullPage: true});
  await viewportChecks(page, info);
  // Chrome: one bar; below 768 px the tabs are a bottom bar and nothing overlaps the header's controls.
  const box = async s => page.locator(s).boundingBox();
  const head = await box('.v-head'), tabs = await box('#tabs'), width = page.viewportSize().width;
  if (width < 768) expect(tabs.y + tabs.height).toBeCloseTo(page.viewportSize().height, 0);
  else expect(tabs.y).toBeLessThan(head.y + head.height);
  for (const s of ['#brand', '#cmd', '#notifications', '.envhead', '#heartbeat']) {
    const b = await box(s);
    expect(b.x + b.width, `${s} inside the bar`).toBeLessThanOrEqual(width + 1);
  }
  // The first phone screen answers the question: the answer block and the stat strip are in view.
  const figures = await box('.dk-stats');
  expect(figures.y + figures.height).toBeLessThanOrEqual(page.viewportSize().height);
  // Show all and back.
  await expect(page.locator('.dk-ticker')).toHaveCount(8);
  await page.locator('[data-desk-all]').click();
  await expect(page.locator('.dk-ticker')).toHaveCount(12);
  await page.locator('[data-desk-all]').click();
  await expect(page.locator('.dk-ticker')).toHaveCount(8);
  // Show more opens exposure and accounts.
  await expect(page.locator('#exposure')).toBeHidden();
  await page.locator('.dk-more > summary').click();
  await expect(page.locator('#exposure')).toBeVisible();
  await expect(page.locator('.dk-accounts')).toContainText('Alpaca');
  await page.screenshot({path: info.outputPath('desk-show-more.png'), fullPage: true});
  // All details and back.
  await page.locator('[data-desk-view="full"]').click();
  await expect(page.locator('.blot')).toBeVisible();
  await page.locator('#positions [data-dview="simple"]').click();
  await expect(page.locator('#blotter')).toBeVisible();
  // A row opens the shared drawer; its ticker link does too.
  await page.locator('.dk-table tr.row[data-pos] .dk-value').first().click();
  await expect(page.locator('#chart-drawer')).toBeVisible();
  await page.screenshot({path: info.outputPath('desk-drawer.png'), fullPage: false});
  // Below 1024 px the drawer is the whole screen with a 44 px close; above, it never needs more than the screen.
  await page.evaluate(() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => 0))));  // the slide-in moves the boxes
  const drawer = await box('#chart-drawer .drawer-panel');
  if (width < 1024) { expect(drawer.width, 'the drawer is full screen').toBeCloseTo(width, 0); expect(await shortHitBoxes(page, '#chart-close'), 'the drawer close has a 44 px hit box').toEqual([]); const close = await box('#chart-close'); expect(Math.min(close.width, close.height), 'close is 44 px').toBeGreaterThanOrEqual(44); }
  else expect(drawer.width).toBeLessThanOrEqual(width);
  await page.keyboard.press('Escape');
  await expect(page.locator('#chart-drawer')).toBeHidden();
  await page.locator('.dk-table .dk-ticker a').first().click();
  await expect(page.locator('#chart-drawer')).toBeVisible();
  await page.keyboard.press('Escape');
  // Notifications.
  await page.locator('#notifications button').first().click();
  await expect(page.locator('#notification-panel')).toBeVisible();
  await page.screenshot({path: info.outputPath('desk-notifications.png'), fullPage: false});
  await page.keyboard.press('Escape');
  // The brand menu holds the account link; the search opens.
  await page.locator('#brand').click();
  await expect(page.locator('#account-link')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.locator('#cmd').click();
  await expect(page.locator('#palette')).toBeVisible();
  await page.keyboard.press('Escape');
  // Every tab, and each moved panel on its home.
  for (const [tab, selector] of [['trades', '#orders'], ['research', '[id="section:sleeves"]'], ['research', '#ai-analyst'], ['system', '#briefing']]) {
    await page.locator(`#tabs [data-page="${tab}"]`).click();
    await expect(page.locator('#tabs [aria-current="page"]')).toHaveAttribute('data-page', tab);
    await expect(page.locator(selector)).toBeAttached();
  }
  await page.locator('#tabs [data-page="markets"]').click();
  await expect(page.locator('#workspace-title')).toHaveText('Markets');
  await page.locator('#tabs [data-page="desk"]').click();
  await expect(page.locator('.answer-t')).toBeVisible();
  expect(errors, 'no uncaught errors or console errors').toEqual([]);
});

// Markets, Trades, Research and System with a full day (invented values): the budgets in a real browser, each page's first
// screen and a click on every control the tidy pages touched. Measures are written beside the screenshots.
const fullRoutes = async page => {
  const now = new Date().toISOString(), ctx = page.context();
  await ctx.route(/\/api\/desk(\?|$)/, route => route.fulfill({json: fullDesk()}));
  await ctx.route(/\/api\/pulse(\?|$)/, route => route.fulfill({json: {...fullData().pulse, at: now, heartbeat: now, events: fullErrors(now)}}));
  await ctx.route(/\/api\/equity(\?|$)/, route => route.fulfill({json: fullData().equity.alpaca}));
  await ctx.route(/\/api\/market_read(\?|$)/, route => route.fulfill({json: fullRead(now)}));
  await ctx.route(/\/api\/bars\?/, route => route.fulfill({json: fullBars(new URL(route.request().url()).searchParams.get('symbol'))}));
  await ctx.route(/\/api\/research(\?|$)/, route => route.fulfill({json: fullResearch(now)}));
  await ctx.route(/\/api\/system(\?|$)/, route => route.fulfill({json: fullSystem(now)}));
  await ctx.route(/\/api\/list\?kind=fills/, route => route.fulfill({json: {items: fullFills(now)}}));
  await ctx.route(/\/api\/list\?kind=activity/, route => route.fulfill({json: {items: fullErrors(now)}}));
};
const BROWSER_SLACK = 15;
const measures = page => page.evaluate(() => {
  const root = document.querySelector('#page');
  // Content in a closed <details> keeps its boxes in Chromium; only the walk up says it is hidden. A summary shows with its own details closed.
  const shown = el => el.getClientRects().length > 0 && !(el.tagName === 'SUMMARY' ? el.parentElement.parentElement : el).closest('details:not([open])');
  return {height: document.documentElement.scrollHeight, words: root.innerText.split(/\s+/).filter(w => /[\p{L}\p{N}]/u.test(w)).length,
    controls: [...root.querySelectorAll('a,button,select,summary,input')].filter(shown).length,
    firstScreenBlocks: [...root.querySelectorAll('[data-block]')].filter(el => shown(el) && el.getBoundingClientRect().top < innerHeight).length,
    overflow: document.documentElement.scrollWidth - innerWidth};
});
for (const [id, hash, sentence] of [['markets', '#markets', 'Rates lead, stocks follow'], ['trades', '#trades', /session|unavailable/i], ['research', '#research', /PASS|unavailable/], ['system', '#system', /jobs?/]]) {
  test(`full ${id}: first screen, budgets and every control`, async ({page}, info) => {
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
    await fullRoutes(page);
    await page.goto(`/${hash}`);
    // Markets opens with the analyst's call (UI_SPEC, 2026-11-11), every other page with one answer line.
    const lead = id === 'markets' ? page.locator('#analyst-call h2') : page.locator('.answer-t');
    await expect(lead).toHaveCount(1);
    await expect(lead).toContainText(sentence);
    await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
    await page.screenshot({path: info.outputPath(`${id}-first-screen.png`), fullPage: false});
    await page.screenshot({path: info.outputPath(`${id}-full-page.png`), fullPage: true});
    const m = await measures(page);
    writeFileSync(info.outputPath(`${id}-measures.json`), JSON.stringify(m));
    console.log(`${id} ${info.project.name}: ${JSON.stringify(m)}`);
    // The budgets are the "Page budgets" table in docs/product/ui-spec.md; innerText also counts what a screen reader hears, so the browser gets BROWSER_SLACK words over the rendered-markup count.
    const budget = budgetOf(id);
    expect(m.words, `visible words (budget ${budget.words})`).toBeLessThanOrEqual(budget.words + BROWSER_SLACK);
    expect(m.overflow, 'no horizontal page scroll').toBeLessThanOrEqual(1);
    await viewportChecks(page, info);
    if (info.project.name === '1440px') expect(m.firstScreenBlocks, 'blocks on the first screen').toBeLessThanOrEqual(budget.blocks);
    const opens = async (key, kind = 'session') => {
      const fold = page.locator(`[data-${kind}-disclosure="${key}"]`);
      await fold.locator(':scope > summary').click();
      await expect(fold).toHaveAttribute('open', '');
      return fold;
    };
    if (id === 'markets') {
      for (const symbol of ['SPY', 'QQQ', 'BTC', 'VIX']) await expect(page.locator(`[data-stat="${symbol}"] .stat-v`)).not.toHaveText('—');
      await expect(page.locator('[data-stat="SPY"] svg')).toBeVisible();
      await expect(page.locator('.regime-chart')).toBeVisible();
      const chart = await page.locator('.regime-chart').boundingBox();
      expect(chart.height, 'the regime chart is small').toBeLessThanOrEqual(200);
      await expect(page.locator('#catalysts')).toBeVisible();
      await expect(page.locator('#market-sectors')).toBeVisible();
      await expect(page.locator('#market-movers')).toBeHidden();  // movers sit under Show more
      await expect(page.locator('#regime-drivers-panel')).toBeVisible();
      // One market-state panel: each input once, and no second mood or readings panel.
      await expect(page.locator('#market-state tbody tr.row').first()).toBeVisible();
      await expect(page.locator('#mood, #mood-readings, .market-analyst-fold')).toHaveCount(0);
      await expect(page.locator('#market-instruments-panel, .market-instruments-panel')).toHaveCount(0);  // moved to Desk
      await page.screenshot({path: info.outputPath('markets-show-more.png'), fullPage: true});
      await opens('more-context', 'market');  // one Show more fold
      await expect(page.locator('#market-prices')).toBeVisible();
      await page.locator('[data-sources-footer] > summary').click();
      await expect(page.locator('[data-sources-footer]')).toHaveAttribute('open', '');
    }
    if (id === 'trades') {
      await expect(page.locator('#orders')).toBeVisible();  // orders, fills and refusals: one blotter
      expect(await page.locator('#orders-table tbody tr.row').count()).toBeLessThanOrEqual(6);
      await expect(page.locator('#orders th:has-text("P&L")').first()).toBeAttached();
      await expect(page.locator('.answer a[href="#trades/journal"]')).toBeVisible();
      await expect(page.locator('#bot, #closed, #working, #fills')).toHaveCount(0);
      await page.locator('[data-tfilter="filled"]').click();
      await expect(page.locator('[data-tfilter="filled"]')).toHaveAttribute('aria-pressed', 'true');
      expect(await page.locator('#orders-table tbody tr.row:not([data-state="filled"])').count()).toBe(0);
      await page.locator('[data-tfilter="all"]').click();
      await opens('plan-context', 'execution');
      await opens('orders-more', 'execution');
      await opens('fills-how', 'execution');
      for (const segment of ['Journal', 'Costs']) {
        await page.locator(`#segments a:has-text("${segment}")`).click();
        await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
        await expect(page.locator(`#segments a[aria-current="page"]`)).toHaveText(segment);
      }
    }
    if (id === 'research') {
      await expect(page.locator('.rs-table').first().locator('th')).toHaveCount(7);  // Name, Verdict, What, Why, Record, Drawdown / kill, Next (#2010)
      // Each sleeve shows what it trades, why, its record and its next action (issue #1780)
      await expect(page.locator('.rs-table .rs-what').first()).not.toBeEmpty();
      await expect(page.locator('.rs-table .rs-why').first()).not.toBeEmpty();
      await expect(page.locator('.rs-table .rs-record').first()).not.toBeEmpty();
      await expect(page.locator('.rs-table .rs-next').first()).not.toBeEmpty();

      // Render-smoke check for overflowing text (issue #1780): no strategy name or figure is cut
      const cutText = await page.evaluate(() => {
        const targets = [...document.querySelectorAll('.rs-table .nm, .rs-table .rs-what, .rs-table .rs-why, .rs-table .rs-record, .rs-table .rs-next')];
        return targets.filter(el => {
          const s = getComputedStyle(el);
          const isEllipsis = s.textOverflow === 'ellipsis';
          const isHidden = s.overflow === 'hidden' || s.overflowX === 'hidden';
          return (isEllipsis || isHidden) && (el.scrollWidth > el.clientWidth + 1);
        }).map(el => ({text: el.textContent.trim().slice(0, 30), scrollWidth: el.scrollWidth, clientWidth: el.clientWidth}));
      });
      expect(cutText, 'no strategy name or figure is cut at this viewport').toEqual([]);

      await page.locator('#research-filter').selectOption('state:PASS');
      await expect(page.locator('.rs-table tbody tr.row')).toHaveCount(1);
      await page.locator('#research-filter').selectOption('all');
      await opens('research-sleeves-shadow');
      // A row opens the shared drawer; its name link does too.
      await page.locator('.rs-table tr.row .dk-value').first().click();
      await expect(page.locator('#chart-drawer')).toBeVisible();
      await page.screenshot({path: info.outputPath('research-drawer.png'), fullPage: false});
      await page.keyboard.press('Escape');
      await expect(page.locator('#chart-drawer')).toBeHidden();
      await page.locator('.rs-table .dk-ticker a').first().click();
      await expect(page.locator('#chart-drawer')).toBeVisible();
      await page.keyboard.press('Escape');
      for (const key of ['research-decisions', 'research-experiments', 'research-ai-analyst']) await opens(key);
      await expect(page.locator('#ai-analyst')).toBeVisible();

      // One sleeve monitor: the row's Record link expands the full record and the road to real money (issue #1774, consolidation).
      await expect(page.locator('#strategies, #alpha-table, details.audit-proofs')).toHaveCount(0);
      await expect(page.locator('.rs-real-money .rm')).toBeVisible();
      await page.locator('#research-stage').selectOption('all');
      await expect(page.locator('#research-table tbody tr.row')).toHaveCount(12);

      // Click through Saved experiments (issue #1774): expand the first experiment detail
      const firstExp = page.locator('#research-table tbody tr.row').first();
      await firstExp.click();
      await expect(page.locator('#research-table .research-detail')).toBeVisible();
      await expect(page.locator('#research-table .research-detail .research-hypothesis')).not.toBeEmpty();

      await page.screenshot({path: info.outputPath('research-open.png'), fullPage: true});
      // The Record link expands the row (it does not open the drawer); the second click closes it.
      await page.locator('.rs-table .rs-record-link').first().click();
      // The row opens as the strategy sheet (#3686): its sentence and charts show, nothing scrolls sideways; the road to real money is under More.
      await expect(page.locator('[data-sheet-answer]').first()).toBeVisible();
      await expect(page.locator('[data-sheet-block="backtest"] .chart, [data-sheet-block="backtest"] [data-sheet-dash]').first()).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
      await page.locator('[data-session-disclosure^="sheet-more:"] > summary').first().click();
      await expect(page.locator('[data-sleeve-road]').first()).toBeVisible();
      await page.locator('.rs-table .rs-record-link').first().click();
    }
    if (id === 'system') {
      await expect(page.locator('#venues')).toBeHidden();  // venues are one fold, open only when a venue is down
      for (const key of ['system-venues', 'system-errors-more', 'system-mainnet', 'system-machine', 'system-reconciliation', 'system-journal', 'system-briefing']) await opens(key);
      await expect(page.locator('#briefing')).toBeVisible();
      await expect(page.locator('#venues')).toBeVisible();
      await page.screenshot({path: info.outputPath('system-open.png'), fullPage: true});
    }
    expect(errors, 'no uncaught errors or console errors').toEqual([]);
  });
}

// System -> Wiki (#2053): the repo's own docs/wiki through the real GET /api/wiki and the renderer. The answer line first, the
// page list, a rendered page, a wiki link that stays in the terminal, a repo link that opens GitHub in a new tab, the brand
// menu link, a title search in the command bar, no sideways scroll and no console error.
test('wiki renders and its links behave', async ({page}, info) => {
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  await page.goto('/#system/wiki');
  await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
  await expect(page.locator('#workspace-title')).toHaveText('System');
  await expect(page.locator('#segments [aria-current="page"], #segments [aria-pressed="true"]')).toContainText('Wiki');
  await expect(page.locator('.answer-t')).toContainText(/\d+ wiki pages/);
  expect(await page.locator('.wiki-nav a').count()).toBeGreaterThanOrEqual(7);
  await expect(page.locator('.wiki-doc .md h2').first()).toBeVisible();
  await expect(page.locator('.wiki-meta')).toContainText('Updated');
  await page.screenshot({path: info.outputPath('wiki-home.png'), fullPage: false});
  const repoLink = page.locator('.wiki-doc .md a.md-out[href*="/blob/develop/"]').first();
  await expect(repoLink).toHaveAttribute('target', '_blank');
  await expect(repoLink).toHaveAttribute('rel', /noopener/);
  await page.locator('.wiki-doc .md a[href="#system/wiki/Glossary"]').first().click();
  await expect(page).toHaveURL(/#system\/wiki\/Glossary$/);
  await expect(page.locator('.wiki-nav a[aria-current="page"]')).toHaveText('Glossary');
  await expect(page.locator('.wiki-doc .md h2').first()).toBeVisible();
  await page.goto('/#system/wiki/Sessions/2026-11-09');
  await expect(page.locator('.wiki-nav a[aria-current="page"]')).toContainText('Session');
  await page.goto('/#system/wiki/No-such-page');
  await expect(page.locator('.wiki-doc')).toContainText('not in the wiki');
  await page.goto('/#system/wiki/Terminal-guide');
  await expect(page.locator('.wiki-doc .md table').first()).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  expect(overflow, 'no horizontal page scroll').toBeLessThanOrEqual(1);
  await viewportChecks(page, info);
  await page.locator('#brand').click();
  await expect(page.locator('#wiki-link')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.locator('#cmd').click();
  await page.locator('#palette-input').fill('glossary');
  await expect(page.locator('#palette-list li').first()).toContainText('Glossary');
  await page.keyboard.press('Escape');
  expect(errors, 'no uncaught errors or console errors').toEqual([]);
});
