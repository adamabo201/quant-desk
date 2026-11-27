import {test as base, expect} from '@playwright/test';
import {ORIGIN} from './synthetic.config.js';
import {AT, REF, TRACE, fixture, fills, evidence} from './synthetic-data.js';

const test = base.extend({
  synthetic: async ({page}, use) => {
    let state = 'normal';
    const violations = [], errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.clock.setFixedTime(new Date(AT));
    await page.addInitScript(at => document.addEventListener('DOMContentLoaded', () => {
      const note = document.createElement('p');
      note.id = 'synthetic-qa'; note.className = 'fixture-note';
      note.textContent = `SYNTHETIC QA · fixture time ${at} · invented API records · real checkout UI · no backend or production evidence`;
      document.body.prepend(note);
    }), AT);
    // Installed before the first navigation; unrecognised APIs fail rather than reaching any backend.
    await page.context().route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== ORIGIN || !['GET', 'HEAD'].includes(req.method())) {
        violations.push(`${req.method()} ${url.origin}${url.pathname}`);
        return route.abort('blockedbyclient');
      }
      if (!url.pathname.startsWith('/api/')) return route.continue();
      let body;
      if (url.pathname === '/api/desk') {
        body = fixture(state);
        if (state === 'unknown') delete body.plan.value.crypto.session_at;
      }
      else if (url.pathname === '/api/notifications') return route.fulfill({status: 503, json: {error: 'Notifications deliberately unavailable in synthetic QA'}});
      else if (url.pathname === '/api/pulse' || url.pathname === '/api/market_read') body = {};
      else if (url.pathname === '/api/list' && url.searchParams.get('kind') === 'fills') body = {items: fills};
      else if (url.pathname === '/api/evidence') body = evidence(url.searchParams.get('kind'), url.searchParams.get('id'));
      else {
        violations.push(`Unexpected synthetic API: ${url.pathname}${url.search}`);
        return route.fulfill({status: 503, json: {error: 'Synthetic API not declared'}});
      }
      return route.fulfill({json: body});
    });
    await use({page, setState: value => { state = value; }});
    expect(violations, 'No external, mutating or undeclared API requests').toEqual([]);
    expect(errors, 'No uncaught browser errors').toEqual([]);
  },
});
async function visit(page) {
  // Same-URL navigation may be same-document: explicitly reload to request the next fixture.
  if (page.url() === `${ORIGIN}/#execution`) await page.reload();
  else await page.goto('/#execution');
  await expect(page.locator('#page')).toHaveAttribute('aria-busy', 'false');
  await expect(page.locator('#synthetic-qa')).toBeVisible();
  await expect(page.locator('#orders')).toBeVisible();
}
async function noOverflow(page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'No document horizontal overflow').toBe(true);
}
async function shot(page, info, name) {
  await noOverflow(page);
  // Success captures are intentionally retained too; every capture includes the synthetic label.
  await page.evaluate(() => scrollTo(0, 0));
  await page.screenshot({path: info.outputPath(`${name}.png`), fullPage: true});
}

test('synthetic plan, fills and exact evidence route in real shell', async ({synthetic}, info) => {
  const {page} = synthetic;
  await visit(page);
  const work = page.locator('#orders');
  await expect(work.getByRole('columnheader', {name: 'Status', exact: true})).toBeVisible();
  await expect(work.getByRole('cell', {name: 'planned', exact: true})).toHaveCount(2);
  for (const cell of await work.getByRole('cell', {name: 'planned', exact: true}).all()) await expect(cell).toBeVisible();
  await expect(page.locator('#orders')).toContainText('SPY');
  await expect(work).toContainText('computed');
  const summary = work.locator('.execution-plan-context summary');
  await summary.focus(); await page.keyboard.press('Enter');
  await expect(work.locator('.execution-plan-context')).toHaveAttribute('open', '');
  await expect(work).toContainText('Synthetic equity target rebalance');
  await expect(work).toContainText('Synthetic crypto target reduction');
  await expect(work).toContainText('recorded skip: stale_data');
  await expect(work).toContainText('Synthetic borrow unavailable');
  await shot(page, info, 'execution-context');
  await summary.focus(); await page.keyboard.press('Space');
  await expect(work.locator('.execution-plan-context')).not.toHaveAttribute('open', '');
  await page.locator('[data-execution-disclosure="decision-evidence"] > summary').click();
  await page.locator('.ev-order-picker summary').click();
  const order = page.locator(`[data-evidence-id="${REF}"]`);
  await expect(order).toContainText('partially_filled');
  await order.click();
  await expect(page).toHaveURL(new RegExp(`#execution/order%3A${REF}$`));
  await expect(page.locator('#evidence-body')).toHaveAttribute('aria-busy', 'false');
  const decision = page.locator(`#evidence-body [data-evidence-id="${TRACE}"]`);
  await expect(decision).toBeVisible();
  await decision.click();
  await expect(page.locator('#evidence-reference')).toHaveText(TRACE);
  await expect(page.locator('#evidence-body')).toHaveAttribute('aria-busy', 'false');
  await noOverflow(page);
  await page.keyboard.press('Escape');
  await expect(page.locator('#evidence-drawer')).toBeHidden();
});

test('synthetic failed, missing and past preview states', async ({synthetic}, info) => {
  const {page, setState} = synthetic;
  for (const [state, text] of [
    ['failed', 'Previously loaded plan; current intent and blockers are unknown.'],
    ['missing', 'Plan unavailable; intended actions and blockers are unknown.'],
    ['past', 'A planned session time has passed; execution outcome is unknown from this preview.'],
    ['unknown', 'plan time unknown'],
  ]) {
    setState(state); await visit(page);
    await expect(page.locator('#orders')).toContainText(text);
    if (state === 'missing') {
      await expect(page.locator('#orders .execution-plan-context')).toHaveCount(0);
      await expect(page.locator('#page .answer-t')).toContainText(/preview unavailable/i);
      await expect(page.locator('#page .answer-t')).not.toContainText('0 orders working or planned');
    }
    if (state === 'past') {
      const past = page.locator('#orders [data-plan-state="past"]');
      await expect(past).toHaveCount(1);
      await expect(past.locator('.execution-row-status')).toHaveText('past planoutcome unknown');
      await expect(past.locator('.execution-row-status')).toBeVisible();
      await expect(past).toContainText('SPY');
      const future = page.locator('#orders [data-plan-state="planned"]');
      await expect(future).toHaveCount(1); await expect(future).toContainText('BTC/USD');
      await expect(future.locator('.execution-row-status')).toHaveText('planned');
      expect(await past.evaluate(row => {
        const probe = document.createElement('span'); probe.style.color = 'var(--muted)'; row.append(probe);
        const grey = getComputedStyle(probe).color; probe.remove();
        return [...row.querySelectorAll('td')].every(cell => getComputedStyle(cell).color === grey)
          && getComputedStyle(row).opacity === '1';
      }), 'Past plan cells use the readable subdued-grey token without opacity').toBe(true);
      await expect(page.locator('#orders .v-tag')).toContainText('2 pending');
      await expect(page.locator('#orders .v-tag span')).toHaveAttribute('title', /including past and unknown-time previews/);
    }
    if (state === 'unknown') {
      const unknown = page.locator('#orders [data-plan-state="unknown"]');
      await expect(unknown).toHaveCount(1); await expect(unknown).toContainText('BTC/USD');
      await expect(unknown.locator('.execution-row-status')).toHaveText('plan time unknownoutcome unknown');
      await expect(unknown.locator('.execution-row-status')).toBeVisible();
      await expect(page.locator('#orders [data-plan-state="past"]')).toHaveCount(0);
    }
    if (state === 'failed') {
      await expect(page.locator('#orders .execution-source-failed')).toHaveCount(2);
      for (const note of await page.locator('#orders .execution-source-failed').all()) await expect(note).toBeVisible();
    }
    await shot(page, info, state);
  }
});
