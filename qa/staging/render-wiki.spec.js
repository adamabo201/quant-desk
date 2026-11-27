import {test, expect} from '@playwright/test';
import {mkdirSync} from 'node:fs';

// The Wiki at every width (issue #2142 d1): the page list and the doc tables never scroll sideways, the chips are 44 px taps on a
// phone, no sticky table header stacks on the chrome, and the doc column holds the 80ch measure.
const SHOTS = process.env.WIKI_SHOTS;
for (const doc of ['Home', 'Glossary']) {
  test(`wiki ${doc} fits`, async ({page}, info) => {
    const width = page.viewportSize().width;
    await page.goto(`/#system/wiki/${doc}`);
    await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
    await expect(page.locator('.wiki-doc .md')).toBeVisible();
    if (SHOTS) { mkdirSync(SHOTS, {recursive: true}); await page.screenshot({path: `${SHOTS}/wiki-${doc}-${width}.png`, fullPage: true}); }
    const m = await page.evaluate(() => {
      const sideways = [...document.querySelectorAll('#page *')].filter(e => e.getClientRects().length && e.scrollWidth > e.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(e).overflowX)).map(e => e.className);
      const tables = [...document.querySelectorAll('.md table')].map(t => t.getBoundingClientRect().right - t.closest('.wiki-doc').getBoundingClientRect().right);
      const nav = [...document.querySelectorAll('.wiki-nav a')].map(a => a.getBoundingClientRect().height);
      const stickyTh = [...document.querySelectorAll('.md th')].filter(e => getComputedStyle(e).position === 'sticky').length;
      const prose = [...document.querySelectorAll('.md > p')].map(p => { const s = document.createElement('span'); s.style.cssText = 'position:absolute;visibility:hidden;width:80ch'; p.append(s); const w = s.getBoundingClientRect().width; s.remove(); return p.getBoundingClientRect().width - w; });
      return {page: document.documentElement.scrollWidth - innerWidth, sideways, tables, nav, stickyTh, prose,
        navCol: document.querySelector('.wiki-nav').getBoundingClientRect().width, tableCount: document.querySelectorAll('.md table').length};
    });
    expect(m.page, 'no horizontal page scroll').toBeLessThanOrEqual(1);
    expect(m.sideways, 'nothing scrolls sideways').toEqual([]);
    expect(Math.max(0, ...m.tables), 'tables stay inside the doc').toBeLessThanOrEqual(1);
    expect(m.stickyTh, 'no sticky table header').toBe(0);
    expect(Math.max(-1e9, ...m.prose), 'prose holds 80ch').toBeLessThanOrEqual(2);
    if (width <= 767) expect(Math.min(...m.nav), 'page chips are 44 px taps').toBeGreaterThanOrEqual(43.5);
    else expect(m.navCol, 'the page list is a fluid column').toBeLessThanOrEqual(16 * 16 + 1);
    if (doc === 'Glossary') expect(m.tableCount).toBeGreaterThan(0);
  });
}
