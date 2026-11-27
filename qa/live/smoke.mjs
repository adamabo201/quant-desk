// Live smoke check (the owner 2026-10-23: review what shipped once it is live, not only /healthz). Release #1200 passed
// every check and /healthz, yet its Desk rendered as the equity chart alone. This renders each page the way a viewer
// sees it and fails on what a reader would notice.
//
// Usage: node qa/live/smoke.mjs <base url> [screenshot dir] [--public <url>]. ops/live_smoke.sh serves the live
// commit's static files through terminal/dev_proxy.py (live data, read-only) and runs this against it, and checks the
// public pages signed out where production serves them (--public; #3323: release #3319 passed while /record's charts
// were blank).

export const PAGES = ['desk', 'markets', 'execution', 'research', 'system', 'settings'];
export const PUBLIC_PAGES = ['/', '/record', '/strategies', '/method', '/about'];
export const WIDTHS = [1440, 375];
// Each view runs twice: with a valid locale, and with the browser's own, which on a POSIX shell is the invalid tag
// "en-US@posix" that once made the Record chart throw while painting and stay blank (#3323, #3324).
export const LOCALES = ['en-US', null];
export const VIEW_TIMEOUT_MS = 30_000;  // one page view, all of it: a browser step once hung for two hours (#3280)
export const WEDGED_AFTER = 3;          // views in a row that time out: the browser is stuck, the rest could not run
const LOAD_TIMEOUT_MS = 20_000;
// Owner-only routes the dev proxy answers with a labelled 404 (terminal/dev_proxy.py OWNER_ONLY): expected here.
const PROXY_404 = new Set(['/api/notifications']);
const MIN_TEXT = 400;   // characters of page text: an empty or error-only page has far fewer
const MIN_PUBLIC_TEXT = 200;  // a public page is short by design (/strategies: about 370)

export class TimedOut extends Error {}

// `promise`, or a TimedOut after `ms`: nothing the browser does can hold the release longer than that.
export function within(promise, ms, what) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new TimedOut(`${what} did not finish in ${ms / 1000} s`)), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

// How many sampled pixels of RGBA `data` differ from the first one (the background, transparent or solid): 0 is a
// blank canvas. Runs in the page too (pageFacts), so it uses nothing outside itself.
export function litPixels(data, stride = 4) {
  let lit = 0;
  for (let i = 0; i < data.length; i += 4 * stride) {
    if (data[i] !== data[0] || data[i + 1] !== data[1] || data[i + 2] !== data[2] || data[i + 3] !== data[3]) lit++;
  }
  return lit;
}

// CSP reports a viewer cannot see and that break nothing: the chart library's inline-style notes and the Cloudflare
// beacon the edge injects. Any other violation is a finding.
const CLOUDFLARE = /cloudflareinsights\.com|\/cdn-cgi\//;
export function knownCsp({directive = '', blocked = '', source = ''}) {
  if (CLOUDFLARE.test(blocked) || CLOUDFLARE.test(source)) return true;
  return directive.startsWith('style-src') && /lightweight-charts/.test(source);
}

export function cspFindings(violations = []) {
  const seen = new Set();
  for (const v of violations) {
    if (!knownCsp(v)) seen.add(`CSP blocked ${v.blocked || 'inline'} (${v.directive}${v.source ? `, from ${v.source.split('/').pop()}` : ''})`);
  }
  return [...seen];
}

// What a reader would notice on one rendered page, from facts the page reports (pure, so it is unit-tested).
export function problems({errors = [], narrow = [], overflow = false, text = 0, blank = [], clipped = [], csp = [], minText = MIN_TEXT}) {
  const out = [...errors, ...cspFindings(csp)];
  if (narrow.length) out.push(`collapsed panels: ${narrow.join(', ')}`);
  if (blank.length) out.push(`blank charts (no pixel drawn): ${blank.join(', ')}`);
  if (clipped.length) out.push(`content wider than its box: ${clipped.slice(0, 4).join(', ')}`);
  if (overflow) out.push('the page scrolls sideways');
  if (text < minText) out.push(`almost no text (${text} characters)`);
  return out;
}

// Runs in the page (as source, with litPixels passed in): the facts problems() judges.
function pageFacts(lit, {signedOut}) {
  const main = document.getElementById('page') || document.querySelector('main') || document.body;
  const name = (e) => String(e.closest('[id]')?.id || e.className || e.tagName.toLowerCase()).slice(0, 40);
  // A panel narrower than this has lost its grid area (the #1200 Desk: 2 px wide panels).
  const narrow = [...main.querySelectorAll('.v-panel')].filter(e => e.offsetParent && e.getBoundingClientRect().width < Math.min(240, innerWidth * 0.5))
    .map(e => `${e.id || e.className} ${Math.round(e.getBoundingClientRect().width)}px`);
  // A chart is its canvases together (Lightweight Charts draws the plot, the axes and the crosshair on separate ones):
  // blank when none of them has a pixel unlike its background.
  const charts = new Map();
  for (const c of main.querySelectorAll('canvas')) {
    if (!c.offsetParent || !c.width || !c.height) continue;
    let n;
    try { n = lit(c.getContext('2d').getImageData(0, 0, c.width, c.height).data); } catch { continue; }
    const host = c.closest('.tv-lightweight-charts') || c.parentElement;
    charts.set(host, (charts.get(host) || 0) + n);
  }
  const blank = [...charts].filter(([, n]) => n === 0).map(([host]) => name(host));
  // Content cut off by its box, or a scroll box that hides a real part of its content (the Record months grid at
  // 375 px; a sliver under 10% is a table's padding, not a hidden month), outside a chart's internals, an ellipsis and
  // a screen-reader-only label.
  const clipped = !signedOut ? [] : [...main.querySelectorAll('*')].filter(e => {
    if (e.clientWidth <= 1 || e.scrollWidth <= e.clientWidth + 1) return false;
    const s = getComputedStyle(e);
    if (s.overflowX === 'visible' || s.textOverflow === 'ellipsis' || e.closest('.tv-lightweight-charts')) return false;
    return !['auto', 'scroll'].includes(s.overflowX) || e.scrollWidth > e.clientWidth * 1.1;
  }).map(e => `${name(e)} ${e.scrollWidth}px in ${e.clientWidth}px`);
  return {narrow, blank, clipped, csp: window.__smokeCsp || [], overflow: document.documentElement.scrollWidth > innerWidth + 1, text: main.innerText.length};
}

function recordCsp() {
  window.__smokeCsp = [];
  document.addEventListener('securitypolicyviolation', e => window.__smokeCsp.push(
    {directive: e.effectiveDirective || e.violatedDirective, blocked: e.blockedURI, source: e.sourceFile}));
}

async function check(browser, view, shot) {
  const ctx = view.ctx = await browser.newContext({viewport: {width: view.width, height: 900}, ...(view.locale ? {locale: view.locale} : {})});
  await ctx.addInitScript(recordCsp);
  const tab = await ctx.newPage(), errors = [];
  tab.on('pageerror', e => errors.push(`script error: ${e.message.slice(0, 200)}`));
  tab.on('console', m => {
    const t = m.text();  // a CSP refusal is judged from its event (cspFindings), not from its console line
    if (m.type() === 'error' && !t.startsWith('Failed to load resource') && !t.includes('Content Security Policy')) errors.push(`console error: ${t.slice(0, 200)}`);
  });
  tab.on('response', r => { const path = new URL(r.url()).pathname; if (r.status() >= 400 && !PROXY_404.has(path)) errors.push(`HTTP ${r.status()} ${path}`); });
  try {
    await tab.goto(view.url, {waitUntil: 'networkidle', timeout: LOAD_TIMEOUT_MS});
  } catch (e) { errors.push(`did not load: ${e.message.split('\n')[0]}`); }
  await tab.waitForTimeout(2_000);
  const facts = await tab.evaluate(`(${pageFacts})(${litPixels}, ${JSON.stringify({signedOut: view.signedOut})})`)
    .catch(e => ({failed: e.message}));
  if (facts.failed) errors.push(`could not read the page: ${facts.failed}`);
  if (shot) await tab.screenshot({path: shot}).catch(() => {});
  return problems({errors, ...facts, minText: view.signedOut ? MIN_PUBLIC_TEXT : MIN_TEXT});
}

async function launch() {
  const {chromium} = await import('playwright-core');
  return chromium.launch(process.env.SMOKE_CHROMIUM ? {executablePath: process.env.SMOKE_CHROMIUM} : {});
}

// No browser, no check: a launch that fails (a missing system library, #3285) says nothing about the pages.
export class CouldNotRun extends Error {}

// Every view to check: the signed-in pages on `base` (none when null), the public ones signed out on `publicBase`.
export function views(base, publicBase) {
  const out = [];
  for (const locale of LOCALES) for (const width of WIDTHS) {
    if (base) for (const page of PAGES) out.push({page, url: `${base}/#${page}`, width, locale, signedOut: false});
    if (publicBase) for (const page of PUBLIC_PAGES) out.push({page, url: `${publicBase}${page}`, width, locale, signedOut: true});
  }
  return out;
}

const shotName = (v) => `${v.page === '/' ? 'intro' : v.page.replace(/^\//, 'public-')}-${v.width}${v.locale ? '' : '-browser-locale'}.png`;

export async function smoke(base, shots, open = launch, {publicBase = null, timeout = VIEW_TIMEOUT_MS} = {}) {
  const browser = await within(open(), timeout, 'the browser start')
    .catch(e => { throw new CouldNotRun(String(e?.message || e).trim().split('\n')[0]); });
  const results = [];
  let late = 0;
  try {
    for (const view of views(base, publicBase)) {
      const row = {page: view.page, width: view.width, locale: view.locale, problems: [], couldNotRun: null};
      results.push(row);
      if (late >= WEDGED_AFTER) { row.couldNotRun = `skipped after ${WEDGED_AFTER} views in a row timed out`; continue; }
      // A page that did not load gets one more go: the first view after a release meets cold caches behind the proxy
      // (the Desk once took over 20 s, then loaded at once).
      for (let attempt = 0; attempt < 2 && !row.couldNotRun; attempt++) {
        try {
          row.problems = await within(check(browser, view, shots ? `${shots}/${shotName(view)}` : null), timeout, 'the page');
          late = 0;
        } catch (e) {
          if (!(e instanceof TimedOut)) throw e;
          row.couldNotRun = e.message; late++;
        } finally {
          if (view.ctx) await within(view.ctx.close(), Math.min(timeout, 5_000), 'closing the page').catch(() => {});
          view.ctx = null;
        }
        if (!row.problems.some(p => p.startsWith('did not load'))) break;
      }
    }
  } finally { await within(browser.close(), Math.min(timeout, 10_000), 'closing the browser').catch(() => {}); }
  return results;
}

const label = (r) => `${r.page} at ${r.width}px${r.locale ? '' : ', browser locale'}`;

// The report and the exit code: 0 every view passes, 1 at least one has problems, 3 none has problems but at least
// one could not run (it timed out), which is not a page problem.
export function verdict(results) {
  const lines = [];
  for (const r of results) {
    if (r.couldNotRun) lines.push(`SKIP ${label(r)}: could not run (${r.couldNotRun})`);
    else if (r.problems.length) { lines.push(`FAIL ${label(r)}`); for (const p of r.problems.slice(0, 8)) lines.push(`       ${p}`); }
  }
  const failed = results.filter(r => !r.couldNotRun && r.problems.length).length, skipped = results.filter(r => r.couldNotRun).length;
  lines.push(`smoke: ${results.length - failed - skipped} of ${results.length} page views pass`
    + (failed ? `, ${failed} have problems` : '') + (skipped ? `, ${skipped} could not run` : ''));
  return {code: failed ? 1 : skipped ? 3 : 0, lines};
}

// Exit code: 0 every page view passes, 1 at least one has problems, 2 usage, 3 the browser could not start or a view
// could not run (ops/live_smoke.sh reports 2 and 3 as "could not run").
export async function main(argv, open = launch) {
  const args = [...argv], at = args.indexOf('--public');
  const publicBase = at >= 0 ? (args.splice(at, 2)[1] || '').replace(/\/$/, '') : null;
  const [base, shots] = args;
  if (!base || publicBase === '') { console.error('usage: node qa/live/smoke.mjs <base url> [screenshot dir] [--public <url>]'); return 2; }
  let results;
  try {
    results = await smoke(base.replace(/\/$/, ''), shots, open, {publicBase});
  } catch (e) {
    if (!(e instanceof CouldNotRun)) throw e;
    console.log(`live smoke could not run: ${e.message}`);
    return 3;
  }
  const {code, lines} = verdict(results);
  for (const l of lines) console.log(l);
  return code;
}

if (import.meta.url === `file://${process.argv[1]}`) process.exit(await main(process.argv.slice(2)));
