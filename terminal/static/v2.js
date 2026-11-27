// Trader room v2 (docs/product/ui-spec.md, "v2: trader room"): seven pages around alpha, read-only.
//   1 Desk  2 Markets  3 Execution  4 Journal  5 Research  6 System  7 Settings
// It reads today's endpoints and the new fields the spec names. A field the backend does not serve yet is named in a
// muted "not served yet" line. Only a dev fixture replay carries `_fixture_detail`, the
// chart series of the two new endpoints, labelled FIXTURE; production never serves that key.
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as C from './v2-charts.js';
import * as DV from './desk-view.js';
import * as S from './settings.js';
import * as E from './economy.js';
import * as J from './journal.js';
import * as WK from './wiki.js';
import {collectSources} from './sources.js';
import * as W from './workspace.js';
import {requestUrl} from './request.js';
import {openChart as openChartRaw, closeChart, initDrawer, chartIsOpen, positionIdeas, ideaLevels, chartPlanContext, loadPositionEvidence, accountEvidenceUnavailable, retryDeskView, setDeskViewRate} from './charts.js';
import {chartSymbol, parseSymbol} from './market.js';
import {parseSubject, findStrategy, strategyWhatIs, assetWhatIs, holdingsOf, newsFor, lookupApplies} from './subject.js';
import {ratingsNone, NO_RATINGS_WHY} from './ai-strategy.js';
import {mountNotifications} from './notifications.js';
import {sessionAccess, signInHref, signOut, postAsOwner} from './session-access.js';
import {patchPageSections, segmented, commandRow, button} from './v2-ui.js';
import {sleeveOrders} from './v2-research.js';
import * as Motion from './motion.js';
import * as G from './guests.js';

const $ = id => document.getElementById(id);
const data = {wiki: null, desk: null, pulse: null, research: null, system: null, healthz: null, sources: null, read: null, fills: null, trades: null, activity: null, orders: null, korders: null, cross: {}, marketPrices: {}, marketIndex: {}, marketFills: {}, equity: {}, curves: {}, econ: {}, econErrors: {}, journal: {months: {}, days: {}}, execution: null};
const ui = {page: 'desk', deskSort: {key: 'value', dir: 'desc'}, dgroup: 'venue', dview: 'simple', deskCollapsed: {}, id: null, open: {}, sel: {}, cursor: {}, venue: 'all', state: 'all', board: 'crypto', priceMode: 'candles', stage: 'qualified', account: 'alpaca', eqrange: M.eqDefault('alpaca'), density: 'comfortable', cadence: '30000'};
const fromAddress = M.eqFromSearch(location.search);  // `?eq=okx.1M`: the equity chart's account and range
if (fromAddress) Object.assign(ui, {account: fromAddress.account, eqrange: fromAddress.range});
const failed = new Set();
// A failed read of a key: {failedAt, status, lastOkAt, retryAt}. The desk payload retries sooner than the 30 s poll
// (5 s, then 10 s, then 20 s) and the page keeps its last good read under one line that says the read failed.
const failures = {}, lastOk = {};
const pending = new Set();
let deskRetry = null, deskPoll = null;
let notifications = null;
const MARKET_READ_REFRESH_MS = 300000;
const MARKET_READ_PENDING_MS = 15000;  // while the served read is `pending` (no read yet since the restart, #3667)
let marketReadAttemptAt = null;
let pendingTarget = null;
let chartPositionKey = null;
const evidenceState = {target: null, request: 0, returnHash: null, opener: null, openerHref: null};

function setDeskPoll(ms) {
  if (deskPoll) clearInterval(deskPoll);
  const cadence = Number(ms) || 30000;
  if (sessionAccess?.ended) return;
  deskPoll = setInterval(() => { if (!document.hidden) { loadDesk(renderWhenIdle); load('pulse', '/api/pulse', renderWhenIdle); refreshMarketRead(renderWhenIdle);
      // Pages that show a Desk panel's new home (DV.researchHomes, systemHomes) read the Desk's lists too.
      pageFeeds();
      if (['desk', 'execution', 'research', 'system'].includes(ui.page)) deskFeeds();
      if (ui.page === 'markets') { loadMarketPanel(); econFeeds(); }
      if (ui.page === 'pnl') journalFeeds();
    }
  }, cadence);
}

// Terminal preferences live in the brand popover (UI_SPEC "Overhaul 2026-10-30"): appearance and density, saved in
// this browser by motion.js. Telemetry cadence, audio and the colour theme were cut.
function initSettingsState() {
  ui.density = Motion.applyDensity();
  Motion.applyAppearance();
}
function paintAppearance() {
  V.setHtml($('appearance-seg'), segmented('appearance', Motion.APPEARANCES, Motion.appearance(), {label: 'Appearance'}));
  V.setHtml($('density-seg'), segmented('density', Motion.DENSITIES, Motion.density(), {label: 'Density'}));
  Motion.mountSegments($('appearance'));
}

// BEGIN desk-reader helpers (core polling and the alpha chart lines the core view thins).
// The 30 s poll reads /api/desk?view=core (service.py desk_core); an old server without the view answers the default
// body instead. A Research alpha chart needs the lines the core view thins (service.py alpha_core): the first open of
// one reads the default body once and keeps each alpha's full lines by id, put back on the thinned alpha of every
// later poll. Lines older than CONTEXT_MAX_AGE_MS are dropped, so the next open reads them again.
function createDeskReader(request, now = () => Date.now()) {
  const CONTEXT_MAX_AGE_MS = 15 * 60 * 1000;
  let coreSupported = true, contextPromise = null, loadedAt = null, charts = null;
  const context = {status: 'idle', at: null};
  const chartLines = a => ({series: a.forward?.series, model_nav: a.forward_fill?.model_nav, divergence: a.divergence?.series, expected: a.backtest?.expected});
  const withLines = (a, c) => ({...a, forward: {...a.forward, series: c.series}, ...(c.model_nav && a.forward_fill ? {forward_fill: {...a.forward_fill, model_nav: c.model_nav}} : {}),
    ...(c.divergence && a.divergence ? {divergence: {...a.divergence, series: c.divergence}} : {}), ...(c.expected && a.backtest ? {backtest: {...a.backtest, expected: c.expected}} : {})});
  const decorate = body => !charts || !Array.isArray(body?.alphas) ? body
    : {...body, alphas: body.alphas.map(a => a?.forward?.series_n != null && charts.has(a.id) ? withLines(a, charts.get(a.id)) : a)};
  const remember = body => {
    charts = new Map((Array.isArray(body?.alphas) ? body.alphas : []).filter(a => a?.id != null && a.forward?.series_n == null).map(a => [a.id, chartLines(a)]));
    loadedAt = now(); context.status = 'loaded'; context.at = body?.at || null;
  };
  const invalidate = () => { charts = null; loadedAt = null; context.status = 'idle'; context.at = null; };
  const stale = () => context.status === 'loaded' && !(now() - loadedAt < CONTEXT_MAX_AGE_MS);
  return {context, decorate,
    async core() {
      let body;
      try { body = await request(coreSupported ? '/api/desk?view=core' : '/api/desk'); }
      catch (error) {
        if (!coreSupported || !(error?.status === 404 || error?.status === 400 && ['bad_view', 'bad_query'].includes(error.code))) throw error;
        coreSupported = false; body = await request('/api/desk');
      }
      if (stale()) invalidate();
      return decorate(body);
    },
    full() {
      if (context.status === 'loaded') return Promise.resolve();
      if (contextPromise) return contextPromise;
      context.status = 'loading';
      contextPromise = request('/api/desk').then(remember)
        .catch(error => { context.status = 'failed'; throw error; }).finally(() => { contextPromise = null; });
      return contextPromise;
    },
  };
}
// END desk-reader helpers.
const deskReader = createDeskReader(get);
const forwardReferenceReader = M.createForwardReferenceReader(get);
function loadDesk(after = render) { return load('desk', '/api/desk?view=core', after, value => { M.setServedShort(value); return value; }, () => deskReader.core()); }
// A Research alpha's chart needs the lines the core view thins: the first open of one reads the default body once.
function loadAlphaLines() {
  if (deskReader.context.status !== 'idle') return;
  deskReader.full().catch(() => {}).then(() => {
    if (sessionAccess.ended || !data.desk) return;
    data.desk = deskReader.decorate(data.desk);
    if (ui.page === 'research') render();
  });
}
// BEGIN navigation-state helpers (pure; exercised without booting the browser app).
function navigationEntry(state, hash) {
  const entry = state?.deskNavigation;
  return entry?.version === 1 && entry.hash === hash && typeof entry.key === 'string' ? entry : null;
}
function navigationSnapshot(view, scroll, disclosures = [], focus = null, lookup = null) {
  return {view: structuredClone(view), scroll: Number.isFinite(scroll) ? Math.max(0, scroll) : 0,
    disclosures: structuredClone(disclosures), focus: structuredClone(focus), lookup: structuredClone(lookup)};
}
function navigationRouteHref(href, pages, legacy) {
  return typeof href === 'string' && href.startsWith('#') && (pages.some(p => p.id === href.slice(1).split('/')[0]) || Object.hasOwn(legacy, href.slice(1).split('/')[0]));
}
function navigationView(snapshot, page) {
  const view = snapshot?.view;
  if (view?.page === 'alpha' && page === 'research') {
    const migrated = structuredClone(view), key = id => id ? `sleeve:${id}` : null;
    migrated.page = 'research'; migrated.id = key(view.id);
    for (const field of ['open', 'sel', 'cursor']) migrated[field] = {...view[field], research: key(view[field]?.alpha)};
    return migrated;
  }
  return view?.page === page ? structuredClone(view) : null;
}
// Wait for this page's layout sources, but a definitive failure is a settled (visible) state.
// An unrelated background read must not keep Back/Forward restoration latched.
function navigationWaiting(page, records, failures, pending) {
  const required = page === 'research' ? ['desk', 'research'] : page === 'system' ? ['desk', 'system'] : ['desk'];
  const layout = {desk: ['desk', 'pulse', 'sources', 'fills', 'orders', 'korders', 'activity'], research: ['desk', 'research'],
    markets: ['desk', 'read'], execution: ['desk', 'fills'], system: ['desk', 'system', 'activity', 'pulse'], settings: ['desk']}[page] || ['desk'];
  return layout.some(key => pending.has(key)) || required.some(key => records[key] == null && !failures[key]);
}
// END navigation-state helpers.
let navigationHash = null, navigationCurrentKey = null, navigationRestore = null, navigationFocus = null, navigationScrollTimer = null;
const navigationKinds = ['market', 'session', 'guide', 'research', 'execution'];
const navigationKey = () => globalThis.crypto.randomUUID();
function rememberNavigation(opener = document.activeElement) {
  if (navigationHash !== location.hash || navigationRestore) return;
  const old = navigationEntry(history.state, location.hash);
  if (!old) return;
  const focus = opener?.id ? {id: opener.id} : opener?.getAttribute?.('href') ? {href: opener.getAttribute('href')} : null;
  const disclosures = navigationKinds.map(kind => capturePageDisclosure(kind, opener));
  const snapshot = navigationSnapshot(ui, window.scrollY, disclosures, focus, ui.page === 'execution' ? readEvidenceLookupDraft() : null);
  history.replaceState({...history.state, deskNavigation: {...old, snapshot}}, '', location.href);
}
function navigationButton() {
  let button = $('context-back');
  if (!button) {
    button = document.createElement('button'); button.id = 'context-back'; button.type = 'button'; button.className = 'cmd';
    $('workspace-title').parentElement.append(button);
    button.addEventListener('click', () => {
      rememberNavigation();
      if (navigationEntry(history.state, location.hash)?.previous) history.back();
      else go(M.hashFor(ui.page));
    });
  }
  const entry = navigationEntry(history.state, location.hash), previous = entry?.previous;
  button.hidden = !ui.id || ui.page === 'wiki' || W.isSectionTarget(ui.page, ui.id);  // the wiki list is its own way back  // the tabs are always on screen: back is for an opened record
  const page = previous ? W.parseRoute(previous.hash).page : ui.page;
  const title = M.viewOf(page)?.title || 'previous view';
  button.textContent = `← Back to ${title}`;
}
// Closed lazy lists retain child choices as data, scoped to the rendered parent/filter/sort.
function capturePageDisclosure(kind, active = document.activeElement) {
  const state = W.captureDisclosures($('page'), active, kind);
  if (kind === 'market') {
    const context = $('page').querySelector('.market-more-context')?.pendingContextDisclosures;
    for (const [key, open] of context?.open || []) if (!state.open.has(key)) state.open.set(key, open);
  }
  return state;
}
// Build secondary Markets content only after an explicit open or a restored/deep-linked selection.
function marketViewOptions() {
  return {open: ui.open.markets || null, board: ui.board, index: data.marketIndex,
    priceSymbol: selectedPrice(), fills: data.marketFills[selectedPrice()], priceRange: ui.priceRange, priceMode: ui.priceMode,
    moreContext: !!ui.moreContext, econ: E.econSections(data.desk, data.read, {...data.econ, errors: data.econErrors})};
}
function hydrateMarketContext(states = []) {
  if (ui.page !== 'markets') return false;
  const detail = $('page').querySelector('.market-more-context');
  if (!detail || detail.dataset.marketDisclosure !== 'more-context') return false;
  const saved = states.find(state => state?.kind === 'market' && state.open.has('more-context'));
  if (saved) {
    detail.open = saved.open.get('more-context');
    detail.pendingContextDisclosures = {kind:'market', focus:null, open:new Map(saved.open)};
  }
  ui.moreContext = detail.open;
  if (!detail.open) return false;
  let changed = false;
  if (detail.dataset.hydrated !== 'true') {
    const open = ui.open.markets;
    detail.querySelector('[data-market-more-context]').innerHTML = V.marketsMoreContext(data.desk, data.read,
      marketViewOptions(), open ? data.cross[open] : undefined, data.marketPrices[priceKey()]);
    detail.dataset.hydrated = 'true'; changed = true;
  }
  if (detail.pendingContextDisclosures) {
    W.restoreDisclosures(detail, detail.pendingContextDisclosures);
    delete detail.pendingContextDisclosures;
  }
  return changed;
}
function revealMarketContext(id) {
  if (ui.page !== 'markets' || !id || document.getElementById(id)) return;
  const detail = $('page').querySelector('.market-more-context');
  if (!detail) return;
  detail.open = true;
  if (hydrateMarketContext()) { fitSpans(); mountCharts(); renderWorkspace(); loadMarketPanel(); }
}
function restorePageDisclosures(states = []) {
  hydrateMarketContext(states);
  states.forEach(state => W.restoreDisclosures($('page'), state));
}
function restoreNavigationContext() {
  if (!navigationRestore) return;
  const snapshot = navigationRestore;
  restorePageDisclosures(snapshot.disclosures || []);
  if (snapshot.lookup) restoreEvidenceLookupDraft(snapshot.lookup);
  window.scrollTo(0, snapshot.scroll);
  const focus = navigationFocus || snapshot.focus;
  const target = focus?.id ? $(focus.id) : focus?.href ? [...$('page').querySelectorAll('a[href]')].find(a => W.sameRouteHref(a.getAttribute('href'), focus.href)) : null;
  target?.focus({preventScroll: true});
  // Keep the intended position while an asynchronous source still controls page height.
  if ($('page').getAttribute('aria-busy') !== 'true') {
    navigationRestore = null; navigationFocus = null; rememberNavigation(target || document.activeElement);
  }
}
function navigateHistory(href, snapshot = null) {
  const previous = navigationEntry(history.state, location.hash);
  history.pushState({deskNavigation: {version: 1, key: navigationKey(), hash: href,
    previous: previous ? {key: previous.key, hash: previous.hash} : null, snapshot}}, '', href);
  route();
}

async function get(url) {
  return sessionAccess.json(url, {headers: {Accept: 'application/json'}, cache: 'no-cache'});
}
function renderSessionEnded() {
  $('page').setAttribute('aria-busy', 'false');
  $('account-link').href = signInHref(location.hash);
  if (!$('session-sign-in')) {
    $('page').innerHTML = '<section class="v-panel" role="alert" aria-labelledby="session-ended-title"><div class="v-bar"><h2 id="session-ended-title">Session ended</h2></div><p class="v-empty">Sign in to continue. Automatic refresh has stopped.</p><p class="v-empty"><a id="session-sign-in" href="/login">Sign in</a></p></section>';
  }
  $('session-sign-in').href = signInHref(location.hash);
}
function endSession() {
  notifications?.destroy(); notifications = null;
  clearTimeout(deskRetry); deskRetry = null;
  clearInterval(deskPoll); deskPoll = null;
  pending.clear();
  C.destroyCharts();
  closeChart();
  hideEvidence();
  $('evidence-body').setAttribute('aria-busy', 'false');
  for (const id of ['palette', 'help', 'guests', 'chart-drawer']) $(id).hidden = true;
  guestsPanel?.clear();
  setModalBackground(false);
  $('heartbeat').textContent = 'Session ended'; $('heartbeat').className = 'hb stale';
  $('workspace-source-label').textContent = 'Session ended';
  $('workspace-source-detail').replaceChildren();
  renderSessionEnded();
  $('session-sign-in').focus({preventScroll: true});
}
sessionAccess.onEnd(endSession);
function recordFailure(key, error) {
  failed.add(key);
  const prev = failures[key], wait = Math.min(20000, prev?.wait ? prev.wait * 2 : 5000);
  failures[key] = {failedAt: new Date().toISOString(), status: /^HTTP \d+$/.test(error?.message || '') ? error.message : 'no response', lastOkAt: lastOk[key] || null, retryAt: Date.now() + wait, wait};
}
// A background read (the 30 s poll, the Desk's lists, the Economy feeds) re-renders the whole page. One that lands
// while the reader is touching or scrolling waits until the scroll has settled, and reads that land together paint
// once: on a phone a re-render mid-swipe stopped the swipe and could jump the page (owner report 2026-10-23).
// The touch and scroll listeners that feed it are added in boot().
let touching = false, scrolledAt = 0, idleRender = null;
function renderWhenIdle() {
  if (idleRender) return;
  const attempt = () => {
    if (touching || Date.now() - scrolledAt < 400) { idleRender = setTimeout(attempt, 150); return; }
    idleRender = null; render();
  };
  idleRender = setTimeout(attempt, 0);
}
async function load(key, url, after = render, transform = value => value, request = get) {
  if (sessionAccess.ended || pending.has(key)) return;
  pending.add(key);
  if (key === 'read') marketReadAttemptAt = Date.now();
  try {
    data[key] = transform(await request(url)); failed.delete(key); delete failures[key]; lastOk[key] = new Date().toISOString();
  } catch (e) {
    if (sessionAccess.ended) { pending.delete(key); return; }
    recordFailure(key, e);
    if (key === 'desk' && !deskRetry) deskRetry = setTimeout(() => { deskRetry = null; loadDesk(); }, failures[key].wait);
  }
  pending.delete(key);
  after();
}

// Re-read the cached server briefing at most every five minutes while visible.
// Measure attempts, not successes, so failed reads do not cause a retry storm.
function refreshMarketRead(after = render) {
  if (sessionAccess.ended || document.hidden || pending.has('read')) return;
  if (marketReadAttemptAt !== null && Date.now() - marketReadAttemptAt < (data.read?.pending ? MARKET_READ_PENDING_MS : MARKET_READ_REFRESH_MS)) return;
  return load('read', '/api/market_read', after);
}

// The two new endpoints. A response without the new fields is "not served yet" (null here). A dev fixture replay
// (its desk carries `_fixture_detail`) reads its fixture copy and never calls the live endpoints.
const fixtureDetail = () => data.desk?._fixture_detail || null;
// The price and deviation pane reads range=1D; the funding pane reads range=7D (spec: funding by venue over 7 days).
async function crossDetail(sym) {
  if (data.cross[sym] !== undefined) return;
  data.cross[sym] = 'loading';
  let day = null, week = null;
  if (fixtureDetail()) day = week = fixtureDetail().cross?.[sym] || null;
  else {
    const one = range => get(`/api/markets/cross?symbol=${encodeURIComponent(sym)}&range=${range}`).catch(() => null);
    [day, week] = await Promise.all([one('1D'), one('7D')]);
  }
  data.cross[sym] = M.crossDetailOf(day, week);
  render();
}
const selectedPrice = () => {
  const symbols = M.marketChartSymbols(data.desk, data.read);
  return symbols.includes(ui.priceSymbol) ? ui.priceSymbol : symbols.includes('SPY') ? 'SPY' : symbols[0];
};
const priceKey = () => `${selectedPrice()}:${ui.priceRange === '7D' ? '7D' : '1D'}:${ui.priceMode === 'candles' ? 'candles' : 'line'}`;
// The bot's Alpaca paper fills for the selected symbol (read-only list, symbol filter on the server), refreshed at most
// every 5 minutes and only while the price panel is open. Keyed by the panel's symbol (BTC, SPY).
async function loadMarketFills() {
  if (ui.page !== 'markets' || document.hidden || !$('page').querySelector('.market-more-context[open] #market-prices')) return;
  const symbol = selectedPrice(), old = data.marketFills[symbol];
  if (!symbol || old?.loading || (old?.requestedAt && Date.now() - old.requestedAt < 300000)) return;
  const state = data.marketFills[symbol] = {...old, loading: true, error: false, requestedAt: Date.now()};
  try {
    if (fixtureDetail()) { state.unavailable = true; state.items = []; }
    else {
      const result = await get(`/api/list?kind=fills&symbol=${encodeURIComponent(M.marketCandleRequest(symbol, '1D').symbol)}&offset=0&limit=200`);
      if (!Array.isArray(result?.items)) throw new Error('invalid list response');
      state.items = result.items;
    }
  } catch (_) { state.error = true; }
  state.loading = false;
  if (ui.page === 'markets' && selectedPrice() === symbol) render();
}
// The index cards' daily bars: one read per symbol while Markets is open, at most every five minutes. A failed read leaves the
// card without a price or a line; the day's move still comes from the market read.
const marketIndexAt = {};
async function loadMarketIndex() {
  if (ui.page !== 'markets' || document.hidden || fixtureDetail()) return;
  for (const [card, symbol] of Object.entries(V.INDEX_BAR_SYMBOLS)) {
    if (marketIndexAt[card] && Date.now() - marketIndexAt[card] < 300000) continue;
    marketIndexAt[card] = Date.now();
    get(`/api/bars?symbol=${encodeURIComponent(symbol)}&tf=1Day&limit=30`).then(payload => {
      if (!Array.isArray(payload?.bars) || !payload.bars.length) return;
      data.marketIndex[card] = payload;
      if (ui.page === 'markets') render();
    }).catch(() => {});
  }
}
const loadMarketPanel = () => { loadMarketIndex(); loadMarketPrice(); loadMarketFills(); };
async function loadMarketPrice() {
  if (ui.page !== 'markets' || document.hidden) return;
  // The panel exists before its first request; the chart element exists only after data arrives.
  if (!$('page').querySelector('.market-more-context[open] #market-prices')) return;
  const symbol = selectedPrice();
  if (!symbol) return;
  const range = ui.priceRange === '7D' ? '7D' : '1D', mode = ui.priceMode === 'candles' ? 'candles' : 'line', key = `${symbol}:${range}:${mode}`, old = data.marketPrices[key];
  if (old?.loading || (old?.requestedAt && Date.now() - old.requestedAt < 300000)) return;
  const state = data.marketPrices[key] = {...old, loading: true, error: false, requestedAt: Date.now()};
  try {
    if (mode === 'candles' || !M.isCryptoMarket(symbol)) {
      const req = M.marketCandleRequest(symbol, range);
      if (fixtureDetail()) state.payload = {bars: [], fixture: true, note: 'Saved midpoint fixtures do not include OHLC bars.'};
      else {
        const payload = await get(`/api/bars?symbol=${encodeURIComponent(req.symbol)}&tf=${req.tf}&limit=${req.limit}`);
        if (payload.error || !Array.isArray(payload.bars) || payload.symbol !== req.symbol || payload.tf !== req.tf || (payload.bars.length && !M.marketCandleBars(payload).length)) throw new Error('Invalid OHLC response');
        state.payload = payload;
      }
    } else state.payload = fixtureDetail() ? fixtureDetail().cross?.[symbol] || {series: {ref: []}} : await get(`/api/markets/cross?symbol=${encodeURIComponent(symbol)}&range=${range}`);
  } catch (_) { state.error = true; }
  state.loading = false;
  if (ui.page === 'markets' && priceKey() === key) render();
}
async function equityOf(venue, range = '1D') {
  const key = M.eqKey(venue, range);
  if (data.equity[key] !== undefined) return;
  data.equity[key] = null;
  let e = null;
  if (fixtureDetail()) e = range === '1D' ? fixtureDetail().equity?.[venue] || null : null;
  else {
    try { e = await get(M.equityUrl(venue, range)); } catch { e = {error: true}; }
  }
  data.equity[key] = e?.fixture || M.equityServed(e, venue) ? e : e?.error ? e : {notServed: M.NS.equity(venue)};
  render();
}
// The chart's account and range live in the address (`?eq=okx.1M`): a reload or a link opens the same view.
function setEquityView(account, range) {
  ui.account = account;
  ui.eqrange = M.eqRangesFor(account).some(r => r[0] === range) ? range : M.eqDefault(account);
  const search = M.eqSearch(location.search, ui.account, ui.eqrange);
  if (search !== location.search) history.replaceState(history.state, '', `${location.pathname}${search}${location.hash}`);
  if (data.equity[M.eqKey(ui.account, ui.eqrange)]?.error) delete data.equity[M.eqKey(ui.account, ui.eqrange)];  // a failed read is retried on the next choice
  equityOf(ui.account, ui.eqrange);
}
async function curvesOf(name) {
  if (data.curves[name] !== undefined) return;
  data.curves[name] = null;
  try { data.curves[name] = await get(`/api/detail?kind=experiment&name=${encodeURIComponent(name)}`); } catch { data.curves[name] = {}; }
  render();
}

function activeForwardReference() {
  const entity = ui.page === 'research' ? M.researchEntity(ui.open.research) : null;
  return entity?.kind === 'sleeve' ? data.desk?.alphas?.find(a => a.id === entity.id) : null;
}
function loadForwardReference(retry = false) {
  const alpha = activeForwardReference();
  forwardReferenceReader.select(alpha);
  if (!alpha || !$('page').querySelector('details[data-forward-reference][open]')) return;
  const key = M.sleeveKey(alpha.id), before = forwardReferenceReader.entries[key];
  const result = forwardReferenceReader.load(alpha, retry);
  if (forwardReferenceReader.entries[key] !== before) render();
  result.then(changed => {
    if (changed && !sessionAccess.ended) render();
  });
}

// A strategy's orders and fills (#3007), read once when its fold opens (`retry`: again after a failure).
async function loadSleeveOrders(id, retry = false) {
  const was = sleeveOrders[id];
  if (!id || was?.status === 'loading' || (was?.status === 'loaded' && !retry)) return;
  sleeveOrders[id] = {status: 'loading'};
  render();
  try { sleeveOrders[id] = {status: 'loaded', data: await get(`/api/journal?sleeve=${encodeURIComponent(id)}`)}; }
  catch (e) { sleeveOrders[id] = {status: 'failed', error: e?.status ? `HTTP ${e.status}` : String(e?.message || 'unavailable').slice(0, 120)}; }
  if (!sessionAccess.ended) render();
}

// ---------------------------------------------------------------- render
function pageHtml() {
  if (ui.page === 'wiki') return wikiHtml();  // the wiki reads nothing from the desk: it renders whatever state its own reads are in
  const d = data.desk, open = ui.open[ui.page] || null;
  // A failed desk read is said in one line: over the last good read, or alone when there is none yet (audit #7).
  const note = failures.desk ? `<p class="v-empty warn-line read-fail" role="status">Desk: ${M.esc(M.readFailure(failures.desk))} ${button('Retry now', {size: 'sm', attrs: 'data-retry="desk"'})}</p>` : '';
  if (!d && ui.page !== 'research') return note || '<p class="v-empty">Loading…</p>';
  const otherFailed = W.primarySourceFailures(ui.page, W.sourceRows(ui.page, data, failures, lastOk)).filter(s => s.key !== 'desk'
    && !(['research', 'system'].includes(s.key) && s.key === ui.page && !data[s.key]));
  const otherNote = otherFailed.length ? `<p class="v-empty warn-line read-fail" role="status">${M.esc(otherFailed.map(s => s.name).join(', '))}: read failed. Previous responses are retained where available; inspect Sources &amp; times.</p>` : '';
  return note + otherNote + pageBody(d, open);
}
// Every page ends with its sources, numbered once (sources.js); a page whose renderer marks no figure lists what its
// payloads cite.
const sourcesFooter = (...payloads) => collectSources(payloads).footer();
function pageBody(d, open) {
  switch (ui.page) {
    case 'desk': return deskHtml(d) + sourcesFooter(d, data.read);
    case 'markets': return V.marketsPage(d, data.read, marketViewOptions(), open ? data.cross[open] : undefined, data.marketPrices[priceKey()]);
    case 'execution': return V.executionPage(d, data.fills, {open, trades: data.trades, segment: ui.id === 'probes' ? 'costs' : '', filter: ui.tfilter}, data.execution) + sourcesFooter(d, data.fills, data.execution);
    case 'pnl': return J.journalPage(data.journal, ui.id) + sourcesFooter(data.journal);
    case 'research': return V.researchWorkspacePage(d, data.research, {open, boardSource: (data.sources?.sources || []).find(r => r.name === 'Research leaderboard'), stage: ui.stage, venue: ui.venue, state: ui.state, read: data.read, system: data.sources, equity: data.equity[M.eqKey('alpaca', 'ALL')], homes: open ? '' : DV.researchHomes(d, {...deskData(), record: V.researchAIRecord(d)}), chartContext:alphaChartContext(), forwardReferences:forwardReferenceReader.entries, ratings: data.ratings, ratingsFailed: !!failures.ratings, ratingFilter: ui.ratingFilter, ratingAsset: ui.ratingAsset, ratingOpen: ui.ratingOpen}, data.curves, data.research ? '' : sourcePlaceholder('research')) + (data.research ? sourcesFooter(data.research) : '');
    case 'system': return data.system ? V.systemPage(data.system, M.NOW(), data.activity == null ? null
      : M.recentErrors([data.pulse?.events, d.activity, data.activity], M.NOW(), {limit: 50}), {desk: d, open, health: data.healthz, homes: open ? '' : DV.systemHomes(d, deskData())}) + sourcesFooter(data.system, d.sources) : sourcePlaceholder('system');
    case 'settings': return S.settingsPage(d, {open, owner: account.owner});
  }
  return '';
}
function sourcePlaceholder(key) {
  return failures[key] ? `<p class="v-empty warn-line" role="status">${key === 'research' ? 'Research' : 'System'} read failed. ${button('Retry read', {size: 'sm', attrs: `data-retry="${key}"`})}</p>` : '<p class="v-empty">Loading…</p>';
}

// The wiki (wiki.js): the page list and the page in the route, each read once and kept; a failed read waits for Retry.
const wikiKey = () => `wiki:${WK.wikiName(ui.id)}`;
function wikiFeeds() {
  if (!data.wiki && !failures.wiki) load('wiki', '/api/wiki');
  const name = WK.wikiName(ui.id), key = wikiKey();
  if (WK.WIKI_NAME.test(name) && (!data.wiki || data.wiki.pages.some(p => p.name === name)) && !data[key] && !failures[key]) load(key, WK.wikiPageUrl(name));
}
const wikiHtml = () => WK.wikiPage({list: data.wiki, listFailure: failures.wiki, id: ui.id, entry: data[wikiKey()], entryFailure: failures[wikiKey()]});

// The Desk: one sentence, four figures, the equity chart beside what needs the owner and what happens next, then positions.
const deskData = () => ({...data, system: data.sources});
const deskHtml = d => DV.deskPage(d, deskData(), {sort: ui.deskSort, group: ui.dgroup, collapsed: ui.deskCollapsed, view: ui.dview, all: ui.deskAll, account: ui.account, eqrange: ui.eqrange, id: ui.id, expoAll: ui.expoAll, expoOpen: ui.expoOpen});

function renderHeader() {
  const d = data.desk;
  const beat = data.pulse?.heartbeat || d?.bot?.heartbeat, age = (M.NOW() - Date.parse(beat)) / 1000;
  const snapshot = fixtureDetail() ? 'Fixture' : document.body.classList.contains('staging') ? 'Staging' : null;
  const status = W.headerStatus({beat, age, snapshot, failedReads: W.sourceRows(ui.page, data, failures, lastOk).filter(s => s.state === 'Read failed').length});
  const hb = $('heartbeat');
  hb.className = `hb ${status.cls}`;
  hb.title = status.title;
  hb.setAttribute('aria-label', status.text || `Bot running. ${status.title}`);
  hb.querySelector('.hb-t').textContent = status.text;
  $('fixture-note').hidden = !M.isFixture(d?.alphas, d?.venues, d?.cross_venue);
  // The footer's Request link names the page (and the open row) it was clicked from.
  const title = M.viewOf(ui.page)?.title || ui.page;
  $('req-foot').href = requestUrl({page: title, row: ui.open[ui.page] || null, at: d?.at || null, release: d?.source || null, kind: 'change'});
}

let renderedDisclosureKey = null;
let renderedGuidePage = null;
function moveTabPill() {
  const nav = $('tabs');
  Motion.slideIndicator(nav, nav?.querySelector('.tab-pill'), nav?.querySelector('[aria-current="page"]'));
}
function render() {
  if (sessionAccess.ended) return renderSessionEnded();
  $('account-link').href = signInHref(location.hash);
  renderHeader();
  const {tab} = M.tabFor(ui.page, ui.id);
  document.querySelectorAll('#tabs [data-page]').forEach(b => {
    const on = b.dataset.page === tab;
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  moveTabPill();
  const scrollY = window.scrollY;
  // Polls and sort/group renders must not move the position columns a reader is inspecting.
  const deskScroll = ui.page === 'desk' && renderedGuidePage === 'desk'
    ? [...$('page').querySelectorAll('[data-desk-scroll]')].map(el => ({key:el.dataset.deskScroll,left:el.scrollLeft,focused:el === document.activeElement})) : [];
  const deskFocus = ui.page === 'desk' ? document.activeElement : null;
  const deskControl = deskFocus?.id === 'desk-sort' ? {id:'desk-sort'} : deskFocus?.dataset?.sort ? {sort:deskFocus.dataset.sort} : null;
  const lookupDraft = readEvidenceLookupDraft();
  const priceSelectFocused = document.activeElement?.id === 'market-chart-symbol';
  const referenceRetryFocused = document.activeElement?.id === 'forward-reference-retry';
  const disclosureContext = ui.page === 'desk' ? {kind: 'session', key: JSON.stringify(['desk', ui.id])} : W.disclosureContext(ui);
  const disclosureStates = disclosureContext?.key === renderedDisclosureKey
    ? [capturePageDisclosure(disclosureContext.kind),
      ...(disclosureContext.kind !== 'session' ? [capturePageDisclosure('session')] : [])] : [];
  const guideState = renderedGuidePage === ui.page ? W.captureDisclosures($('page'), document.activeElement, 'guide') : null;
  forwardReferenceReader.select(activeForwardReference());
  const page = $('page'), html = pageHtml();
  if (page && page._lastHtml === html && (page.children ? page.children.length > 0 : page.childNodes?.length > 0)) {
    page.setAttribute('aria-busy', navigationWaiting(ui.page, data, failures, pending) ? 'true' : 'false');
    renderWorkspace();
    if (chartIsOpen()) renderPositionContext();
    if (!$('palette').hidden) paintPalette(true);
    window.scrollTo(0, scrollY);
    revealTarget();
    navigationButton();
    restoreNavigationContext();
    rememberNavigation();
    loadForwardReference();
    return;
  }
  C.destroyCharts();
  if (page) { if (typeof patchPageSections === 'function') patchPageSections(page, html); else { page.innerHTML = html; page._lastHtml = html; } }
  W.restoreDisclosures($('page'), guideState);
  if (renderedGuidePage !== null && renderedGuidePage !== ui.page) Motion.pageEnter(page);
  renderedGuidePage = ui.page;
  restorePageDisclosures(disclosureStates);
  if (referenceRetryFocused) ($('forward-reference-retry') || $('page').querySelector('[data-forward-reference] > summary'))?.focus({preventScroll:true});
  renderedDisclosureKey = disclosureContext?.key || null;
  if (priceSelectFocused && ui.page === 'markets') document.getElementById('market-chart-symbol')?.focus({preventScroll: true});
  restoreEvidenceLookupDraft(lookupDraft);
  $('page').setAttribute('aria-busy', navigationWaiting(ui.page, data, failures, pending) ? 'true' : 'false');
  // Widths are data attributes (the Content-Security-Policy blocks style attributes); the CSSOM may set them.
  for (const el of $('page').querySelectorAll('[data-w]')) el.style.width = el.dataset.w;
  for (const el of $('page').querySelectorAll('[data-at]')) el.style.setProperty('--at', `${el.dataset.at}%`);
  markSecondaryFailures();
  fitSpans();
  for (const el of $('page').querySelectorAll('[data-desk-scroll]')) {
    const saved=deskScroll.find(s => s.key === el.dataset.deskScroll);
    if (saved) { el.scrollLeft=saved.left; if (saved.focused) el.focus({preventScroll:true}); }
  }
  if (ui.page === 'desk' && deskControl) {
    const control=deskControl.id ? $(deskControl.id) : [...$('page').querySelectorAll('[data-sort]')].find(el=>el.dataset.sort === deskControl.sort);
    control?.focus({preventScroll:true});
  }
  applySelection();
  Motion.mountSegments($('page'));
  Motion.tickNumbers($('page'), ui.page);
  mountCharts();
  if (ui.page === 'markets') loadMarketPanel();
  renderWorkspace();
  if (chartIsOpen()) renderPositionContext();
  if (!$('palette').hidden) paintPalette(true);
  window.scrollTo(0, scrollY);
  revealTarget();
  navigationButton();
  restoreNavigationContext();
  rememberNavigation();
  loadForwardReference();
}

function markSecondaryFailures() {
  const sourceRows = W.sourceRows(ui.page, data, failures, lastOk);
  const primary = new Set(W.primarySourceFailures(ui.page, sourceRows).map(row => row.key));
  const hosts = {desk: {read: 'desk-side', sources: 'desk-side', activity: 'desk-side', orders: 'desk-side', korders: 'desk-side', fills: 'positions'},
    execution: {fills: 'orders', trades: 'orders'},
    system: {activity: 'journal', pulse: 'errors'}}[ui.page] || {};
  for (const source of sourceRows.filter(row => row.state === 'Read failed' && !primary.has(row.key))) {
    const host = $(hosts[source.key]);
    if (!host) continue; // The named failure remains visible in Sources & times on every page.
    const note = document.createElement('p'); note.className = 'v-empty warn-line'; note.setAttribute('role', 'status');
    note.textContent = `${source.name}: read failed. ${source.received ? 'Previously received response retained; freshness unknown.' : 'Data unavailable.'}`;
    host.querySelector('.v-body')?.prepend(note);
  }
}

function renderWorkspace() {
  const {tab, segment} = M.tabFor(ui.page, ui.id), tabDef = M.tabOf(tab);
  $('workspace-title').textContent = tabDef.title;
  const segs = tabDef.segments.filter(s => s.id);
  $('segments').hidden = !segs.length;
  V.setHtml($('segments'), segs.length ? segmented('segment', segs.map((s, i) => [s.id, s.title, i ? `#${tab}/${s.id}` : `#${tab}`]), segment, {links: true, label: `${tabDef.title} sections`}) : '');
  if (segs.length) Motion.mountSegments($('segments').parentElement);
  const sources = W.sourceRows(ui.page, data, failures, lastOk);
  const errors = sources.filter(s => s.state === 'Read failed').length;
  $('workspace-source-label').textContent = errors ? `Sources · ${errors} failed` : 'Sources & times';
  $('workspace-source-label').classList.toggle('warn', errors > 0);
  V.setHtml($('workspace-source-detail'), W.sourceHtml(sources));
}
function openTargetAncestors(target) {
  for (let parent = target.parentElement; parent && parent !== $('page'); parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') parent.open = true;
  }
}
function revealTarget() {
  if (!pendingTarget) return;
  revealMarketContext(pendingTarget);
  const target = $('page').querySelector(`tr.row[data-id="${CSS.escape(pendingTarget)}"]`) || document.getElementById(pendingTarget);
  if (target && $('page').contains(target)) {
    openTargetAncestors(target);
    target.scrollIntoView({block: 'center'});
    target.classList.add('flash');
    pendingTarget = null;
    const position = W.deepLinkPosition(ui.page, target.dataset);
    if (position) openPosition(position);
  }
}

// An expanded row or group header spans the columns visible at this width; spanning hidden ones would make the
// table reserve their width.
function fitSpans() {
  for (const t of $('page').querySelectorAll('table.tbl')) {
    const spans = t.querySelectorAll('tr.exp > td, tr.grp-h > th');
    if (!spans.length || !t.tHead?.rows[0]) continue;
    const n = [...t.tHead.rows[0].cells].filter(c => getComputedStyle(c).display !== 'none').length;
    for (const c of spans) c.colSpan = n;
  }
}

function alphaChartContext() {
  return {readFailed:!!failures.desk};
}
function mountCharts() {
  if (!C.chartsReady()) {
    for (const el of $('page').querySelectorAll('[data-chart="market-price"]')) el.innerHTML = '<p class="v-empty">Price chart library unavailable. Recorded timestamps and latest midpoint remain below.</p>';
    for (const el of $('page').querySelectorAll('[data-chart="equity"]')) { el.innerHTML = '<p class="v-empty">Chart library unavailable. The figures above are current.</p>'; el.classList.add('ch-none'); }
    return;
  }
  for (const el of $('page').querySelectorAll('[data-chart]')) {
    const kind = el.dataset.chart, id = el.dataset.id;
    try {
      if (kind === 'equity') {
        const range = el.dataset.range || '1D', e = data.equity[M.eqKey(el.dataset.venue, range)], note = M.equityNote(e, el.dataset.venue);
        if (note.gap) el.insertAdjacentHTML('afterend', V.muted(note.gap));
        if (e?.points?.length > 1) C.equityChart(el, {...e, range, points: M.gapBreaks(e.points, !!note.gap)});
        else if (note.gap) { el.innerHTML = ''; el.classList.add('ch-none'); }
        else {
          const said = e == null ? 'Loading…' : e.error ? (['alpaca', 'total'].includes(el.dataset.venue) && (M.alpacaMissing(data.desk) || M.accountReadFailed(data.desk?.accounts?.alpaca_strategy)) ? 'The account was not read, so there is no equity curve to draw; System says why.' : 'The equity curve failed to load. Choose the range again to retry.')
            : range === '1D' ? 'No equity curve for this account yet.' : e.points?.length === 1 ? 'One recorded day so far: a line needs two.' : '';  // an empty range says why below the chart
          el.innerHTML = e?.notServed ? V.nsLine(e.notServed) : said ? `<p class="v-empty">${said}</p>` : '';
          el.classList.toggle('ch-none', !!e);
          equityOf(el.dataset.venue, range);
        }
        const tag = el.closest('.v-panel')?.querySelector('.v-bar');
        if (tag && M.isFixture(e) && !tag.querySelector('.fx')) tag.insertAdjacentHTML('beforeend', V.fx(e));
        // What the curve records when it is not equity: Kalshi's cash balance, the Binance testnet's P&L since its baseline.
        const series = [{balance: 'cash balance', baseline_pl: 'P&L since baseline'}[e?.series], note.label].filter(Boolean).join(' · ');
        if (tag && series && e?.points?.length > 1 && !tag.querySelector('.v-tag')) tag.querySelector('h2')?.insertAdjacentHTML('afterend', `<span class="v-tag">${M.esc(series)}</span>`);
      } else if (kind === 'market-price') {
        const payload = data.marketPrices[priceKey()]?.payload;
        const sym = selectedPrice(), candles = ui.priceMode === 'candles', range = ui.priceRange === '7D' ? '7D' : '1D';
        const bars = M.marketCandleBars(payload), crypto = M.isCryptoMarket(sym);
        const points = candles ? [] : crypto ? M.marketPricePoints(payload) : bars.map(b => [new Date(b.time * 1000).toISOString(), b.close]);
        const times = M.marketPriceTimes(bars, points, candles), interval = M.marketFillInterval(sym, range);
        const layer = {fills: M.marketFillView(data.marketFills[sym]?.items, sym, times, interval).fills, times, interval};
        if (candles) { if (bars.length) C.marketCandleChart(el, bars, layer); }
        else if (points.length >= 2) C.marketPriceChart(el, points, crypto ? 'USD mid' : 'Daily close', layer);
      } else if (kind === 'cross' || kind === 'funding') {
        const det = data.cross[id];
        if (det && det !== 'loading') (kind === 'cross' ? C.crossChart : C.fundingChart)(el, det);
        else if (det === undefined) crossDetail(id);
      } else if (kind === 'slip') C.slipChart(el, (data.desk.venues || []).filter(v => v.quality?.unit !== 'c' && (v.quality?.series || []).length));
      else if (kind === 'slip-venue') C.slipChart(el, (data.desk.venues || []).filter(v => v.id === id));
      else if (kind === 'alpha') { const a = (data.desk.alphas || []).find(x => x.id === id); if (a) C.alphaChart(el, a, data.desk, alphaChartContext()); if (a?.forward?.series_n != null) loadAlphaLines(); }
      else if (kind === 'alpha-range') { const a = (data.desk.alphas || []).find(x => x.id === id); if (a) C.rangeChart(el, a); }
      else if (kind === 'research') { const c = data.curves[id]; if (c?.equity?.length) C.researchChart(el, c); else el.innerHTML = '<p class="v-empty">No unseen-data curve.</p>'; }
    } catch (e) { el.innerHTML = '<p class="v-empty">Chart failed to draw.</p>'; console.error(e); }
  }
}

// ---------------------------------------------------------------- selection and rows
const rows = () => [...$('page').querySelectorAll('tr.row[data-id], tr.row[data-pos], tr.row[data-row-subject]')].filter(W.visibleRow);
const rowId = row => row.dataset.id || row.id || row.dataset.rowSubject;
const cursorId = row => row.id || row.dataset.id || row.dataset.rowSubject;
function applySelection() {
  const all = rows(), id = ui.sel[ui.page] ?? ui.open[ui.page];
  all.forEach(r => { r.classList.toggle('sel', rowId(r) === id); r.classList.toggle('keyboard-cursor', cursorId(r) === ui.cursor[ui.page]); });
}
function select(delta) {
  const all = rows();
  if (!all.length) return;
  const i = all.findIndex(r => ui.cursor[ui.page] ? cursorId(r) === ui.cursor[ui.page] : rowId(r) === (ui.sel[ui.page] ?? ui.open[ui.page]));
  const next = all[Math.max(0, Math.min(all.length - 1, i < 0 ? 0 : i + delta))];
  ui.sel[ui.page] = rowId(next);
  ui.cursor[ui.page] = cursorId(next);
  applySelection();
  next.scrollIntoView({block: 'nearest'});
  rememberNavigation();
}
function selectAttention(backwards) {
  const next = W.cycleAttention(W.attentionRows($('page')), ui.cursor.desk, backwards);
  if (!next) return;
  ui.sel.desk = rowId(next); ui.cursor.desk = cursorId(next);
  applySelection(); next.scrollIntoView({block: 'center'}); rememberNavigation();
}
function toggle(id) {
  rememberNavigation();
  const open = ui.open[ui.page] === id ? null : id;
  ui.open[ui.page] = open; ui.sel[ui.page] = id;
  const href = M.hashFor(ui.page, open);
  ui.id = open;
  navigateHistory(href, navigationSnapshot(ui, window.scrollY));
  const row = $('page').querySelector(`tr.row[data-id="${CSS.escape(id)}"]`);
  row?.scrollIntoView({block: 'nearest'});
}
function onOpen() {
  const id = ui.open[ui.page];
  if (ui.page === 'markets' && id && id !== 'events') crossDetail(id);
  const entity = ui.page === 'research' ? M.researchEntity(id) : null;
  if (entity?.kind === 'experiment') curvesOf(entity.id);
}

// ---------------------------------------------------------------- routing
function route() {
  if (sessionAccess.ended) return renderSessionEnded();
  const saved = navigationEntry(history.state, location.hash);
  navigationHash = location.hash;
  navigationRestore = saved?.snapshot || null;
  if (!saved) history.replaceState({...history.state, deskNavigation: {version: 1, key: navigationKey(), hash: location.hash, previous: null, snapshot: null}}, '', location.href);
  navigationCurrentKey = navigationEntry(history.state, location.hash)?.key || null;
  const {page, id} = W.parseRoute(location.hash);
  const evidenceTarget = W.parseEvidenceRoute(page, id);
  if (!evidenceTarget && !$('evidence-drawer').hidden) hideEvidence();
  const redirect = M.legacyRedirect(location.hash);
  if (redirect) {
    const hash = redirect;
    const state = history.state || {}, entry = state.deskNavigation;
    history.replaceState({...state, ...(entry ? {deskNavigation: {...entry, hash}} : {})}, '', hash);
    return route();
  }  // Preserve the entity suffix, history snapshot and return path of older bookmarks.
  const restoredView = navigationView(navigationRestore, page);
  if (restoredView) Object.assign(ui, restoredView);
  ui.page = page; ui.id = id;
  if (evidenceTarget) {
    ui.id = null; ui.open[page] = null; pendingTarget = null;
    feeds(); render(); openEvidence(evidenceTarget); return;
  }
  if (!restoredView) ui.cursor[page] = null;
  pendingTarget = restoredView ? null : id;
  if (!restoredView) {
  Object.assign(ui, W.revealFilters(page, id));
  ui.open[page] = null;
  if (id && page === 'desk') { ui.sel.desk = id; ui.deskCollapsed = {}; }
  if (page === 'markets' && id === 'events') { ui.board = 'events'; ui.open.markets = null; }
  else if (id && !id.startsWith('x-') && !W.isSectionTarget(page, id)) { ui.open[page] = id; ui.sel[page] = id; if (page === 'markets') ui.board = 'crypto'; }
  }
  document.title = `${document.body.classList.contains('staging') ? 'STAGING · ' : fixtureDetail() ? 'FIXTURE · ' : ''}${M.viewOf(page).title} · Quant Desk`;
  feeds();
  onOpen();
  render();
  if (!restoredView && (!id || pendingTarget)) window.scrollTo(0, 0);
  rememberNavigation();
}
function feeds() {
  pageFeeds();
  if (ui.page === 'wiki') wikiFeeds();
  // The errors panel reads the activity log back 24 hours, 200 events a page (at most 6 pages); the pulse and the desk
  // carry only the latest few events.
  if (ui.page === 'system' && !data.activity) loadActivity();
  if (ui.page === 'execution' && !data.fills) loadList('fills', 'fills', 100);
  if (ui.page === 'desk') { equityOf(ui.account, ui.eqrange); equityOf('alpaca'); }
  if (ui.page === 'research') equityOf('alpaca', 'ALL');
  if (['desk', 'execution', 'research', 'system'].includes(ui.page)) deskFeeds();
  if (ui.page === 'markets') econFeeds();
  if (ui.page === 'pnl') journalFeeds();
}

// The Journal's reads (journal.js): the month on screen and the tapped day, each kept by its key. A failed read keeps
// the last good one (or reads null, "failed", when there is none). Re-read at most once a minute while open.
const journalAt = {};
function journalFeeds(force = false) {
  const {month, day} = J.journalRoute(ui.id);
  for (const [store, key, url] of [['months', month, J.monthUrl(month)], ...(day ? [['days', day, J.dayUrl(day)]] : [])]) {
    const tag = `${store}:${key}`;
    if (!force && Date.now() - (journalAt[tag] || 0) < J.JOURNAL_REFRESH_MS) continue;
    journalAt[tag] = Date.now();
    get(url).then(value => { data.journal[store][key] = value; }, e => { if (!data.journal[store][key] || data.journal[store][key].error) data.journal[store][key] = {error: e?.message || 'read failed'}; })
      .finally(() => { if (ui.page === 'pnl') renderWhenIdle(); });
  }
}

// Markets' economy reads (economy.js ECON_SOURCES), each on its own: a failed read keeps the last good one (or reads
// null, "unavailable", when there is none). Re-read at most every ten minutes while the page is open.
let econAt = 0;
function econFeeds(force = false) {
  if (!force && (document.hidden || Date.now() - econAt < E.ECON_REFRESH_MS)) return;
  econAt = Date.now();
  for (const [key, url] of Object.entries(E.ECON_SOURCES)) {
    get(url).then(value => { data.econ[key] = value; delete data.econErrors[key]; }, error => {
      if (data.econ[key] === undefined) data.econ[key] = null;
      if (data.econ[key] === null) data.econErrors[key] = /^HTTP \d+$/.test(error?.message || '') ? error.message : 'no response';
    }).finally(() => { if (ui.page === 'markets') renderWhenIdle(); });
  }
}

// The Desk's lists: today's non-scan activity, Alpaca and Kalshi orders, fills, and the
// compact source table for failed jobs. Refreshed every minute while the Desk is open.
let deskAt = 0;
// A page's own payload, read again while it is open. Read once, System counted "late" against a frozen snapshot: on
// 2026-11-03 it showed 15 jobs stalled while /healthz had the trader 48 seconds old.
function pageFeeds() {
  const older = (key, ms) => !data[key] || !(Date.now() - Date.parse(lastOk[key]) < ms);
  if (ui.page === 'system' && older('system', 55000)) { load('healthz', '/healthz', renderWhenIdle); load('system', '/api/system', renderWhenIdle); }
  if (ui.page === 'execution' && older('execution', 55000)) load('execution', '/api/execution', renderWhenIdle);
  if (ui.page === 'research' && older('research', 300000)) load('research', '/api/research', renderWhenIdle);
  if (ui.page === 'research' && older('ratings', 300000)) load('ratings', '/api/ratings', renderWhenIdle);
}
function deskFeeds(force = false) {
  if (!force && Date.now() - deskAt < 55000) return;
  deskAt = Date.now();
  loadActivity();  // back 24 hours: covers today in Israel time
  loadList('orders', 'orders', 100);
  loadList('korders', 'kalshi_orders', 200);
  loadList('fills', 'fills', 100);
  loadList('trades', 'trades', 200);
  load('sources', '/api/system?view=sources', renderWhenIdle);
}

function loadList(key, kind, limit) {
  return load(key, `/api/list?kind=${kind}&offset=0&limit=${limit}`, renderWhenIdle, result => {
    if (!Array.isArray(result?.items)) throw new Error('invalid list response');
    return result.items;
  }, ['orders', 'kalshi_orders'].includes(kind) ? () => W.deskOrderList(get, kind, limit, M.NOW()) : get);
}
async function loadActivity() {
  if (pending.has('activity')) return;
  pending.add('activity');
  try { data.activity = await activityDay(); failed.delete('activity'); delete failures.activity; lastOk.activity = new Date().toISOString(); }
  catch (error) { recordFailure('activity', error); }
  pending.delete('activity'); renderWhenIdle();
}
async function activityDay(pages = 6) {
  const since = M.NOW() - 24 * 3600000, out = [];
  for (let i = 0; i < pages; i++) {
    const r = await get(`/api/list?kind=activity&exclude=scan&offset=${i * 200}&limit=200`);
    if (!Array.isArray(r?.items)) throw new Error('invalid activity response');
    const items = r.items;
    out.push(...items);
    if (!r?.more || !items.length || Date.parse(items.at(-1).at) < since) break;
  }
  return out;
}

// ---------------------------------------------------------------- command bar and help
let paletteItems = [], paletteIndex = 0, paletteScope = 'all', returnFocus = null;
function setModalBackground(open) {
  document.querySelectorAll('.workspace-frame, .v-head, .skip-link').forEach(el => { el.inert = open; });
  document.body.classList.toggle('workspace-modal-open', open);
}
function openPalette() {
  if (sessionAccess.ended) return;
  if (chartIsOpen()) return;
  if (!$('palette').hidden) { $('palette-input').focus(); return; }
  if (!$('help').hidden) closeHelp();
  returnFocus = document.activeElement;
  paletteScope = 'all';
  $('palette').hidden = false; $('palette-input').value = ''; paletteIndex = 0;
  setModalBackground(true);
  if (!data.research) load('research', '/api/research');
  if (!data.wiki) load('wiki', '/api/wiki', paintPalette);
  if (!data.ratings) load('ratings', '/api/ratings', paintPalette);
  paintPalette(); $('palette-input').focus();
}
function closePalette(restore = true) {
  $('palette').hidden = true; setModalBackground(false);
  if (restore && returnFocus?.isConnected) returnFocus.focus();
}
function paintPalette(preserve = false) {
  const selectedHref = preserve ? paletteItems[paletteIndex]?.href : null;
  const query = $('palette-input').value;
  const items = W.commandResults(W.recordItems(data, failures), query, paletteScope, Motion.recentCommands());
  const typed = W.lookupItem(query, items);
  if (typed && (paletteScope === 'all' || paletteScope === typed.scope)) typed.first ? items.unshift(typed) : items.push(typed);
  const lookup = W.evidenceLookup(query);
  if (lookup && (paletteScope === 'all' || paletteScope === lookup.scope) && !items.some(i => i.href === lookup.href)) items.unshift(lookup);
  paletteItems = items.slice(0, 30);
  if (selectedHref) paletteIndex = Math.max(0, paletteItems.findIndex(x => x.href === selectedHref));
  paletteIndex = Math.min(paletteIndex, Math.max(0, paletteItems.length - 1));
  // Preserve focused category buttons while data refreshes; only their pressed state changes.
  if (!$('palette-scopes').children.length) $('palette-scopes').innerHTML = W.SCOPES.map(([id, name]) => `<button type="button" data-scope="${id}">${name}</button>`).join('');
  $('palette-scopes').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', b.dataset.scope === paletteScope));
  $('palette-status').textContent = query.trim() === W.HELP_QUERY ? 'Every function code and the page it opens' : `${items.length > 30 ? 'First 30 of ' + items.length : items.length} result${items.length === 1 ? '' : 's'}${!query.trim() && items[0]?.recent ? ' · recent first · ? lists every code' : ''}${pending.has('research') ? ' · loading research…' : failures.research ? ' · research read failed' : ''}`;
  $('palette-list').innerHTML = paletteItems.map((it, i) => commandRow(it, {i, selected: i === paletteIndex})).join('')
    || '<li class="none" role="presentation">No matching record</li>';
  if (paletteItems.length) $('palette-input').setAttribute('aria-activedescendant', `palette-option-${paletteIndex}`);
  else $('palette-input').removeAttribute('aria-activedescendant');
  const preview = W.previewHtml(paletteItems[paletteIndex]);
  if ($('palette-preview').innerHTML !== preview) {
    const wasFocused = $('palette-preview').contains(document.activeElement);
    const focusHref = wasFocused ? document.activeElement.getAttribute('href') : null;
    $('palette-preview').innerHTML = preview;
    if (wasFocused) ([...$('palette-preview').querySelectorAll('a[href]')].find(a => a.getAttribute('href') === focusHref) || $('palette-input')).focus({preventScroll: true});
  }
}
// A palette item that names a subject opens through openSubject, the one drawer path; the rest navigate by hash.
function choose(item) {
  if (!item.subject) return go(item.href);
  Motion.rememberCommand(item);
  openSubject(item.subject);
}
function go(href, opener = document.activeElement, destination = null) {
  if (!$('palette').hidden) { const chosen = paletteItems[paletteIndex]; if (chosen?.href === href) Motion.rememberCommand(chosen); }
  rememberNavigation(opener);
  const target = W.parseRoute(href);
  if (W.parseEvidenceRoute(target.page, target.id) && $('evidence-drawer').hidden) {
    evidenceState.returnHash = location.hash || M.hashFor(ui.page);
    evidenceState.opener = $('palette').hidden ? opener : $('cmd');
    evidenceState.openerHref = evidenceState.opener?.getAttribute?.('href');
  }
  if (!$('palette').hidden) closePalette(false);
  if ($('evidence-drawer').hidden) $('page').focus({preventScroll: true});
  if (destination) Object.assign(ui, destination);
  if (location.hash === href) { if (destination) { navigationRestore = null; onOpen(); render(); } else route(); } else navigateHistory(href);
}

// The evidence drawer reads only the bounded evidence API. A late response cannot replace a newer record or reopen it.
async function openEvidence(target) {
  if (sessionAccess.ended) return;
  const url = W.evidenceUrl(target.kind, target.id);
  if (!url) return;
  const alreadyOpen = !$('evidence-drawer').hidden;
  if (chartIsOpen()) closeChart();
  if (!$('palette').hidden) closePalette(false);
  if (!$('help').hidden) closeHelp();
  evidenceState.target = target;
  const request = ++evidenceState.request;
  $('evidence-drawer').hidden = false; setModalBackground(true);
  $('evidence-title').textContent = target.kind === 'decision' ? 'Decision record' : `${target.kind[0].toUpperCase()}${target.kind.slice(1)} evidence`;
  $('evidence-reference').textContent = target.id;
  document.title = `${document.body.classList.contains('staging') ? 'STAGING · ' : ''}${$('evidence-title').textContent} · Quant Desk`;
  $('evidence-permalink').href = W.evidenceRoute(target.kind, target.id);
  $('evidence-body').innerHTML = '<p class="ev-gap">Reading the source record…</p>';
  $('evidence-body').scrollTop = 0;
  $('evidence-body').setAttribute('aria-busy', 'true');
  $('evidence-read-state').textContent = 'Loading';
  $('evidence-refresh').disabled = true;
  if (!alreadyOpen) $('evidence-close').focus({preventScroll: true});
  else $('evidence-body').focus({preventScroll: true});
  try {
    const body = await get(url);
    if (request !== evidenceState.request) return;
    if (body?.kind !== target.kind || body?.id !== target.id) throw new Error('invalid evidence response');
    $('evidence-body').innerHTML = W.evidenceHtml(body);
    $('evidence-read-state').textContent = 'Response received · fact times below';
  } catch (error) {
    if (request !== evidenceState.request) return;
    $('evidence-body').innerHTML = `<p class="ev-gap" role="alert">Evidence could not be read${/^HTTP \d+$/.test(error?.message || '') ? ` (${M.esc(error.message)})` : ''}. The record’s state is unknown. Refresh to retry.</p>`;
    $('evidence-read-state').textContent = 'Read failed';
  } finally {
    if (request === evidenceState.request) {
      $('evidence-body').setAttribute('aria-busy', 'false'); $('evidence-refresh').disabled = false;
    }
  }
}
function hideEvidence() {
  ++evidenceState.request; evidenceState.target = null;
  $('evidence-drawer').hidden = true; setModalBackground(false);
}
function closeEvidence() {
  const {opener, openerHref} = evidenceState;
  const back = evidenceState.returnHash || navigationEntry(history.state, location.hash)?.previous?.hash || M.hashFor(ui.page);
  hideEvidence(); evidenceState.returnHash = null; evidenceState.opener = null; evidenceState.openerHref = null;
  navigationFocus = opener?.id ? {id: opener.id} : openerHref ? {href: openerHref} : null;
  if (navigationEntry(history.state, location.hash)?.previous?.hash === back) { history.back(); return; }
  go(back);
  const restored = opener?.isConnected ? opener : openerHref ? [...document.querySelectorAll('#page a[href]')].find(a => a.getAttribute('href') === openerHref) : null;
  (restored || $('page')).focus({preventScroll: true});
}
function openHelp() {
  returnFocus = document.activeElement; V.setHtml($('help-guide'), W.pageGuideHtml(ui.page)); $('help').hidden = false; setModalBackground(true);
  $('help').querySelector('button').focus();
}
function closeHelp() { $('help').hidden = true; setModalBackground(false); if (returnFocus?.isConnected) returnFocus.focus(); }
// Guest access (owner only, #3256): a dialog the shell owns, so a new guest's password survives the page's refreshes.
// The owner is read from /auth/session; every other role never sees the menu line or the Settings panel, and the
// server refuses them anyway.
let guestsPanel = null, account = {owner: false};
async function loadAccount() {
  try {
    const state = await sessionAccess.json('/auth/session', {cache: 'no-store'});
    account = {owner: G.isOwner(state)};
  } catch { account = {owner: false}; }
  $('guests-pop').hidden = !account.owner;
  if (ui.page === 'settings') render();
}
async function openGuests() {
  if (!account.owner || sessionAccess.ended) return;
  let state;
  try { state = await sessionAccess.json('/auth/session', {cache: 'no-store'}); } catch { return; }
  if (!G.isOwner(state)) { account = {owner: false}; $('guests-pop').hidden = true; return Motion.toast('Guest access is for the owner session.'); }
  guestsPanel ||= G.mountGuests(document, G.request);
  if (Motion.popoverOpen()) Motion.closePopover();
  returnFocus = document.activeElement; guestsPanel.show(state); $('guests').hidden = false; setModalBackground(true);
  $('guest-label').focus();
}
function closeGuests() { $('guests').hidden = true; guestsPanel?.clear(); setModalBackground(false); if (returnFocus?.isConnected) returnFocus.focus(); }
function trapFocus(e, dialog) {
  if (e.key !== 'Tab') return;
  const focusable = [...dialog.querySelectorAll('button, input, a[href], select, textarea, summary, [tabindex="0"]')].filter(el => !el.disabled && el.getClientRects().length);
  const first = focusable[0], last = focusable.at(-1);
  const unlisted = !focusable.includes(document.activeElement);
  if (e.shiftKey && (document.activeElement === first || unlisted)) { e.preventDefault(); last?.focus(); }
  else if (!e.shiftKey && (document.activeElement === last || unlisted)) { e.preventDefault(); first?.focus(); }
}

// Chart context is navigation to each fact's home, never a second valuation or inferred trade rationale.
function renderPositionContext() {
  const host = $('position-context');
  if (!chartPositionKey) { host.innerHTML = ''; host.hidden = true; return; }
  const [venue, symbol] = (chartPositionKey || '').split('|');
  const p = M.allPositions(data.desk, data.pulse).find(x => x.venue === venue && x.symbol === symbol);
  const account = venue === 'alpaca' ? data.desk?.accounts?.alpaca_strategy : data.desk?.accounts?.kalshi_demo;
  const failedAccount = (venue === 'kalshi' && M.kalshiFailure(data.desk, data.pulse))
    || M.accountReadFailed(account, venue === 'alpaca' ? data.pulse?.totals?.alpaca : null);
  let content;
  if (failures.desk || failures.pulse || failedAccount) content = '<p>Source read failed. Strategy links are unavailable until the source recovers.</p>';
  else if (!p) content = '<p>This position is no longer present in the latest account response.</p>';
  else if (p.ownershipMissing) content = '<p>Strategy ownership is unavailable in this position record.</p>';
  else {
    const owners = [...new Set(p.owners || [])];
    const alphas = data.desk?.alphas || [];
    content = owners.length ? `<ul>${owners.map(id => {
      const a = ['probe', 'unassigned'].includes(id) ? null : alphas.find(x => x.id === id);
      if (!a) return `<li title="${M.esc(id)}">${M.esc(M.shortName(id))}<span>Strategy record unavailable.</span></li>`;
      return `<li><a data-position-context href="${M.routeFor('alpha', a.id)}">${M.esc(a.name || M.shortName(a.id))}</a><span>Thesis, risk &amp; forward record</span>${a.experiment ? `<a data-position-context href="#research/${encodeURIComponent(a.experiment)}">Saved research</a>` : '<span>Research link unavailable.</span>'}</li>`;
    }).join('')}</ul>` : '<p>No strategy owner is recorded for this position.</p>';
    // The snapshot time in the desk's own words ("Fri 00:32 IL (5d ago)"), the raw timestamp in the hover.
    const ownedAt = t => Number.isFinite(Date.parse(t)) ? `<span title="${M.esc(t)}">${M.esc(M.whenIL(t))} IL (${M.esc(M.ago(t))})</span>` : 'time unavailable';
    if (owners.length) content += `<p class="position-context-source">Ownership: Desk snapshot · ${ownedAt(data.desk?.at)}. Forward results cover the strategy, not this trade.</p>`;
  }
  const html = `<h3>Strategy context</h3>${content}`;
  // Snapshot times change on polls; keep the keyboard on the same surviving route.
  const active = host.contains(document.activeElement) ? document.activeElement.closest('a[href]') : null;
  const focusedHref = active?.getAttribute('href');
  if (V.setHtml(host, html)) {
    if (focusedHref) ([...host.querySelectorAll('a[href]')].find(a => a.getAttribute('href') === focusedHref) || $('chart-close')).focus({preventScroll: true});
  }
  host.hidden = false;
}

function openPosition(key) {
  const [venue, symbol] = key.split('|');
  const p = M.allPositions(data.desk, data.pulse).find(x => x.venue === venue && x.symbol === symbol);
  if (!p) return;
  chartPositionKey = key;
  renderPositionContext();
  const analyst = M.analystReview(data.desk, symbol);  // the desk analyst's review, drawn under the position
  if (venue === 'kalshi') {
    const account = data.desk?.accounts?.kalshi_demo;
    const accountFailed = !!(failures.desk || failures.pulse || !account || account.env !== 'demo' || M.kalshiFailure(data.desk, data.pulse));
    const open = Array.isArray(account?.resting_orders) ? account.resting_orders.filter(order => order?.ticker === symbol) : null;
    const context = {name: p.name, position: {side: p.side, contracts: p.qty, close_at: p.close_at, avg_price: p.avg, mark: p.mark, value: p.value, pnl: p.pnl},
      analyst, fillsState: 'loading', ordersState: 'loading'};
    context.loadEvidence = () => loadPositionEvidence(get, {symbol, venue: 'kalshi', account: 'kalshi:demo', accountFailed, now: M.NOW(),
      orderContext: {open: open || [], ordersState: open ? 'sample' : 'unknown', ordersAt: account?.at,
        orderPricesUnknown: open?.some(order => typeof order.price !== 'number' || !Number.isFinite(order.price))}});
    openChart({kind: 'kalshi', ticker: symbol}, context);
  }
  else if (venue === 'alpaca') {
    const a = data.desk.accounts || {};
    const full = (a.alpaca_positions || []).find(x => x.symbol === symbol);
    const index = (a.positions_index || []).find(x => x.symbol === symbol);
    // The compact index owns additive risk facts; full broker rows keep price
    // priority. An explicitly empty stops array suppresses legacy stop overlays.
    // Its figures (mark, value, P&L) are the row's: `M.allPositions` is the one place they are chosen.
    const raw = full || index ? M.drawerPosition(p, {...index, ...full, ...(Array.isArray(index?.stops) ? {stops: index.stops, stop_state: index.stop_state} : {})}) : null;
    const ideas = positionIdeas(data.desk, symbol, p.owners, p.side, p.cls);
    const lv = M.aiOnly(p.owners) && ideas.length === 1 && ideas[0].status === 'open' ? ideaLevels(ideas[0]) : {};
    const target = {kind: 'alpaca', symbol: chartSymbol(symbol, p.cls), cls: p.cls};
    const context = {position: raw ? {...raw, owners: p.owners, avg_entry_price: raw.avg_entry_price ?? p.avg,
      sl: raw.sl ?? lv.stop ?? null, tp: raw.tp ?? lv.target ?? null} : null, at: data.desk?.at, analyst, ideas,
      ideasExpected: (p.owners || []).includes('ai-ideas'), aiStopFallbackAllowed: !!a.sleeves?.['ai-ideas'],
      accountFailed: !!(failures.desk || failures.pulse || accountEvidenceUnavailable(a.alpaca_strategy, data.pulse?.totals?.alpaca)),
      ...chartPlanContext(data.desk, target, p.owners), fillsState: 'loading', ordersState: 'loading'};
    // Drawer evidence has its own symbol/account scope; never reuse the mixed recent-fills page.
    context.loadEvidence = () => loadPositionEvidence(get, {symbol, venue: 'alpaca', account: 'alpaca:strategy', cls: p.cls,
      accountFailed: !!(failures.desk || failures.pulse || accountEvidenceUnavailable(a.alpaca_strategy, data.pulse?.totals?.alpaca)), now: M.NOW()});
    openChart(target, context);
  }
}

function openMarketRow(row) {
  const basket = row.querySelector('details[data-market-disclosure="crypto-members"]');
  if (basket) { basket.open = !basket.open; return; }
  openMarketInstrument(row.querySelector('[data-instrument-chart]')?.dataset.instrumentChart || row.dataset.instrumentSymbol);
}
function openMarketInstrument(symbol) {
  const target = parseSymbol(symbol);
  if (target?.kind !== 'alpaca') return;
  const held = M.allPositions(data.desk, data.pulse).find(p => p.venue === 'alpaca'
    && chartSymbol(p.symbol, p.cls) === target.symbol);
  if (held) return openPosition(`${held.venue}|${held.symbol}`);
  chartPositionKey = null;
  renderPositionContext();
  openChart(target);
}

// ---------------------------------------------------------------- events
const whatCtx = () => ({desk: data.desk, research: data.research});
// Every asset drawer opens with the same "What is this" block, whichever page opened it (#1648 C7): this wrapper adds the
// definition, the holding strategies and the news to the context the caller built.
function openChart(target, ctx = {}) {
  if (target.kind === 'strategy' || ctx.what) return openChartRaw(target, ctx);
  const kalshi = target.kind === 'kalshi', symbol = kalshi ? target.ticker : target.symbol;
  const held = M.allPositions(data.desk, data.pulse).find(p => p.venue === (kalshi ? 'kalshi' : 'alpaca') && (kalshi ? p.symbol === symbol : chartSymbol(p.symbol, p.cls) === symbol));
  const what = assetWhatIs({symbol, venue: kalshi ? 'kalshi' : 'alpaca', cls: target.cls || held?.cls, name: ctx.name || held?.assetName || held?.name, owners: held?.owners || ctx.position?.owners || []}, whatCtx());
  return openChartRaw(target, {...ctx, what, ...(kalshi ? {} : {news: newsFor(data.desk?.news, symbol)}),
    ...(!kalshi && lookupApplies(symbol, target.cls || held?.cls) ? {loadDeskView: () => deskView(symbol)} : {})});
}
// The Desk view's reads (#3316): the desk's lookup and the earnings calendar. The lookup's failure is the view's; the
// calendar's is only its own block's (a dash with the reason), so one slow source never hides the rest.
async function deskView(symbol) {
  const q = encodeURIComponent(symbol);
  const [lookup, earnings, session] = await Promise.allSettled([get(`/api/lookup?symbol=${q}`), get(`/api/earnings?symbols=${q}`), get('/auth/session')]);
  if (lookup.status === 'rejected') return {state: 'failed', error: String(lookup.reason?.message || lookup.reason).slice(0, 120)};
  return {state: 'ok', lookup: lookup.value, role: session.status === 'fulfilled' ? session.value?.role || null : null,
    earnings: earnings.status === 'fulfilled' ? earnings.value : {error: String(earnings.reason?.message || earnings.reason).slice(0, 120)}};
}
// "Rate this now" (#2941 step D): one owner POST (session-access.js postAsOwner); the server refuses anyone but the owner, past
// today's cap or over the daily LLM budget, with a plain reason the block shows. Success re-reads the Desk view.
async function rateNow(symbol) {
  setDeskViewRate({state: 'running'});
  try { await postAsOwner('/api/lookup/rate', {symbol}); }
  catch (e) {
    return setDeskViewRate({state: 'failed', reason: String(e?.reason || (e?.code ? `${e.message}: ${e.code}` : e?.message) || e).slice(0, 200)});
  }
  retryDeskView();
}
// One open path for a strategy or an asset (#1648 C7): Desk rows, Desk strategy cards and Research rows all land here.
function openSubject(key) {
  const s = parseSubject(key);
  if (!s) return;
  if (!$('palette').hidden) closePalette(false);
  if (s.kind === 'asset') {
    const held = M.allPositions(data.desk, data.pulse).some(p => `${p.venue}|${p.symbol}` === s.id);
    return held ? openPosition(s.id) : openMarketInstrument(s.id.split('|').pop());
  }
  chartPositionKey = null; renderPositionContext();
  const found = findStrategy(s.id, whatCtx());
  const what = strategyWhatIs(found, s.id);
  const id = found.alpha?.id ?? found.exp?.experiment ?? s.id;
  openChart({kind: 'strategy', id: s.id}, {what, gate: found.alpha?.gate, subtitle: [found.alpha?.state, Number.isFinite(found.alpha?.allocation) ? M.pct(found.alpha.allocation, 0) + ' allocation' : null].filter(Boolean).join(' · '),
    holdings: found.alpha ? holdingsOf(found.alpha.id, data.desk) : [], holdingsNote: found.alpha && ratingsNone(found.alpha.id, data.ratings) ? NO_RATINGS_WHY : '', researchHref: M.routeFor('alpha', id)});
}

function onKey(e) {
  if (sessionAccess.ended || notifications?.isOpen()) return;
  if (!$('evidence-drawer').hidden) {
    trapFocus(e, $('evidence-drawer'));
    if (e.key === 'Escape') { e.preventDefault(); closeEvidence(); }
    return;
  }
  if (chartIsOpen() || Motion.sheetOpen() || Motion.popoverOpen()) return;  // the drawer, a sheet or a popover owns its keyboard and focus until closed
  if (e.key === 'Escape' && $('workspace-sources').open && $('palette').hidden && $('help').hidden) {
    e.preventDefault(); $('workspace-sources').open = false; $('workspace-source-label').focus(); return;
  }
  const act = M.keyAction(e, ui.page);
  if (e.metaKey || e.ctrlKey || e.altKey) {
    if (act?.type === 'palette') { e.preventDefault(); openPalette(); }
    return;
  }
  if (!$('palette').hidden) {
    trapFocus(e, $('palette'));
    if (e.key === 'Escape') { e.preventDefault(); closePalette(); }
    else if (e.target === $('palette-input') && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
      e.preventDefault(); paletteIndex = W.moveIndex(paletteIndex, e.key, paletteItems.length); paintPalette();
      $(`palette-option-${paletteIndex}`)?.scrollIntoView({block: 'nearest'});
    }
    else if (e.target === $('palette-input') && e.key === 'Enter' && paletteItems[paletteIndex]) { e.preventDefault(); choose(paletteItems[paletteIndex]); }
    return;
  }
  if (!$('guests').hidden) { trapFocus(e, $('guests')); if (e.key === 'Escape') { e.preventDefault(); closeGuests(); } return; }
  if (!$('help').hidden) { trapFocus(e, $('help')); if (e.key === 'Escape' || e.key === '?') { e.preventDefault(); closeHelp(); } return; }
  if (e.target.closest?.('input, textarea, select, [contenteditable="true"]')) return;
  if (ui.page === 'desk' && ['x', 'X'].includes(e.key)) { e.preventDefault(); selectAttention(e.key === 'X'); return; }
  switch (act?.type) {
    case 'page': e.preventDefault(); location.hash = '#' + act.page; break;
    case 'move': e.preventDefault(); select(act.delta); break;
    case 'open': if (!e.target.closest?.('a, button, summary')) { const id = ui.sel[ui.page] ?? ui.open[ui.page]; if (id) { e.preventDefault(); const row = rows().find(r => ui.cursor[ui.page] ? cursorId(r) === ui.cursor[ui.page] : rowId(r) === id); if (row?.dataset.instrumentSymbol) openMarketRow(row); else if (row?.dataset.pos) openPosition(row.dataset.pos); else if (row?.dataset.id) toggle(id); else if (row?.dataset.rowSubject) openSubject(row.dataset.rowSubject); } } break;
    case 'close': if (ui.open[ui.page]) { e.preventDefault(); toggle(ui.open[ui.page]); } else if (ui.accountsOpen) { ui.accountsOpen = false; render(); } break;
    case 'palette': e.preventDefault(); openPalette(); break;
    case 'help': e.preventDefault(); openHelp(); break;
    case 'venue': {
      const opts = ['all', ...M.MATRIX.filter(id => (data.desk?.alphas || []).some(a => M.venueRole(a, id)))];
      ui.venue = opts[(opts.indexOf(ui.venue) + 1) % opts.length]; render(); break;
    }
    case 'board': ui.board = ui.board === 'events' ? 'crypto' : 'events'; render(); break;
  }
}

function onClick(e) {
  if (sessionAccess.ended) return;
  const t = e.target;
  const instEl = t.closest('[data-instrument-symbol]');
  const instDetails = t.closest('details');
  const instrument = t.closest('[data-instrument-chart]') || (!t.closest('a, button, summary') && !(instDetails && instEl?.contains(instDetails)) && instEl);
  if (instrument) { e.preventDefault(); return instrument.dataset.instrumentChart ? openMarketInstrument(instrument.dataset.instrumentChart) : openMarketRow(instrument); }
  const ratingOpen = t.closest('[data-rating-open]');
  if (ratingOpen) { const sym = ratingOpen.dataset.ratingOpen; ui.ratingOpen = ui.ratingOpen === sym ? null : sym; render(); document.querySelector(`[data-rating-open="${CSS.escape(sym)}"]`)?.focus(); return; }
  const more = t.closest('details.rs-more');  // "Show more" on a sleeve's reason is its own tap, not the row's drawer
  if (more) { if (t === more) more.open = !more.open; return; }
  const subject = t.closest('[data-subject]');
  if (subject) { e.preventDefault(); return openSubject(subject.dataset.subject); }
  const closeLink = t.closest('a[data-subject-close]');
  if (closeLink) { e.preventDefault(); closeChart(); return go(closeLink.getAttribute('href')); }
  const contextLink = t.closest('a[data-position-context]');
  if (contextLink) { e.preventDefault(); closeChart(); return go(contextLink.getAttribute('href')); }
  if (t.closest('[data-close-evidence]')) { e.preventDefault(); return closeEvidence(); }
  if (t.closest('[data-retry-journal]')) { e.preventDefault(); journalFeeds(true); return; }
  if (t.closest('[data-retry-evidence]')) { e.preventDefault(); if (evidenceState.target) openEvidence(evidenceState.target); return; }
  const evidenceLink = t.closest('a[data-evidence-kind]');
  if (evidenceLink) { e.preventDefault(); return go(evidenceLink.getAttribute('href'), evidenceLink); }
  if ($('workspace-sources').open && !t.closest('#workspace-sources')) $('workspace-sources').open = false;
  if (t.closest('.skip-link')) { e.preventDefault(); $('page').focus(); return; }
  const scope = t.closest('[data-scope]');
  if (scope) { paletteScope = scope.dataset.scope; paletteIndex = 0; paintPalette(); return; }
  const navigation = t.closest('[data-navigate]');
  if (navigation) { e.preventDefault(); return go(navigation.getAttribute('href')); }
  if (t.closest('[data-forward-reference-retry]')) { e.preventDefault(); loadForwardReference(true); return; }
  if (t.closest('[data-sleeve-orders-retry]')) { e.preventDefault(); loadSleeveOrders(t.closest('[data-sleeve-orders-retry]').dataset.sleeveOrdersRetry, true); return; }
  if (t.closest('[data-lookup-retry]')) { e.preventDefault(); return retryDeskView(); }
  const rate = t.closest('[data-rate-now]');
  if (rate) { e.preventDefault(); return rateNow(rate.dataset.rateNow); }
  const retry = t.closest('[data-retry]');
  if (retry) {
    const key = retry.dataset.retry;
    if (key === 'activity') loadActivity();
    else if (['fills', 'orders', 'korders', 'trades'].includes(key)) loadList(key, key === 'korders' ? 'kalshi_orders' : key, ['korders', 'trades'].includes(key) ? 200 : 100);
    else if (key === 'sources') load('sources', '/api/system?view=sources');
    else if (key === 'econ') econFeeds(true);
    else if (key === 'desk') loadDesk();
    else if (key === 'wiki') { delete failures.wiki; delete failures[wikiKey()]; wikiFeeds(); }
    else if (['pulse', 'read', 'research', 'system', 'ratings'].includes(key)) load(key, `/api/${key === 'read' ? 'market_read' : key}`);
    return render();
  }
  const eqLink = t.closest('a[data-eq]');  // the journal's link opens the equity chart on the view it names (`total.ALL`)
  if (eqLink) { const v = M.eqFromSearch(`?eq=${eqLink.dataset.eq}`); if (v) setEquityView(v.account, v.range); }
  const localLink = t.closest('a[href^="#"]');
  if (localLink && navigationRouteHref(localLink.getAttribute('href'), M.PAGES, M.LEGACY_PAGES) && !localLink.hasAttribute('data-cite') && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey && !localLink.target) { e.preventDefault(); return go(localLink.getAttribute('href'), localLink); }
  if (t.closest('a[href]')?.closest('tr.row')) return;  // owner/evidence links keep their own navigation
  if (t.closest('a[data-req]')) return;  // a Request link opens GitHub in a new tab; it never opens the row or its chart
  const pos = t.closest('[data-pos]');
  if (pos) {
    // Native disclosures and controls inside a position keep their default
    // interaction; the row's chart shortcut applies only to ordinary row text.
    if (t.closest('a, button, summary, details, input, select, textarea, label, [contenteditable="true"]')) return;
    e.preventDefault(); return openPosition(pos.dataset.pos);
  }
  const rowSubject = t.closest('tr[data-row-subject]');
  if (rowSubject && !t.closest('a, button, summary, details, input, select, textarea, label')) { e.preventDefault(); ui.sel[ui.page] = rowId(rowSubject); ui.cursor[ui.page] = cursorId(rowSubject); return openSubject(rowSubject.dataset.rowSubject); }
  const segBtn = t.closest('#page .seg-ctl button, .market-quotes button');
  if (segBtn) {
    if (segBtn.dataset.priceSymbol !== undefined) ui.priceSymbol = segBtn.dataset.priceSymbol;
    if (segBtn.dataset.priceMode !== undefined) ui.priceMode = segBtn.dataset.priceMode;
    if (segBtn.dataset.priceRange !== undefined) ui.priceRange = segBtn.dataset.priceRange;
    for (const k of ['venue', 'state', 'board', 'stage', 'account', 'eqrange', 'dgroup', 'dview', 'tfilter']) if (segBtn.dataset[k] !== undefined) {
      ui[k] = segBtn.dataset[k];
      if (k === 'account' || k === 'eqrange') setEquityView(ui.account, ui.eqrange);
      if (k === 'board' && ui.board === 'crypto' && !ui.open.markets) { ui.open.markets = M.bestCross(data.desk?.cross_venue)?.symbol || null; onOpen(); }
    }
    return render();
  }
  const groupToggle = t.closest('[data-desk-group]');
  if (groupToggle) {
    const key = groupToggle.dataset.deskGroup;
    ui.deskCollapsed ||= {};
    ui.deskCollapsed[key] = groupToggle.getAttribute('aria-expanded') === 'true';
    render();
    [...document.querySelectorAll('[data-desk-group]')].find(el => el.dataset.deskGroup === key)?.focus({preventScroll:true});
    return;
  }
  const srt = t.closest('[data-sort]');
  if (srt) {
    const k = srt.dataset.sort, cur = ui.deskSort;
    ui.deskSort = {key: k, dir: cur.key === k ? (cur.dir === 'desc' ? 'asc' : 'desc') : ['name', 'strategy', 'side', 'next', 'stop'].includes(k) ? 'asc' : 'desc'};
    return render();
  }
  const cite = t.closest('[data-cite]');
  if (cite) {
    e.preventDefault();
    let el = document.getElementById(cite.dataset.cite);
    const hiddenGroup = el?.closest('.desk-group-rows[hidden]');
    if (hiddenGroup) {
      const toggle = [...document.querySelectorAll('[data-desk-group]')].find(button => button.getAttribute('aria-controls') === hiddenGroup.id);
      if (toggle) { ui.deskCollapsed[toggle.dataset.deskGroup] = false; render(); el = document.getElementById(cite.dataset.cite); }
    }
    if (el) { el.scrollIntoView({block: 'center'}); el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash'); }
    // The briefing moved to System: its proof now lives on another page (positions on Desk, the timeline on Trades).
    else go(/^(tl|nx)-/.test(cite.dataset.cite) ? '#trades' : '#desk');
    return;
  }
  const deskAll = t.closest('[data-desk-all]');
  if (deskAll) { ui.deskAll = !ui.deskAll; render(); return document.querySelector('[data-desk-all]')?.focus({preventScroll: true}); }
  const deskView = t.closest('[data-desk-view]');
  if (deskView) { ui.dview = deskView.dataset.deskView; render(); return $('positions')?.querySelector('button')?.focus({preventScroll: true}); }
  if (t.closest('[data-expo]')) { ui.expoAll = true; return render(); }
  const xl = t.closest('[data-expo-line]');
  if (xl) { ui.expoOpen = ui.expoOpen === xl.dataset.expoLine ? null : xl.dataset.expoLine; return render(); }
  const li = t.closest('#palette-list li[data-palette-index]');
  if (li) { paletteIndex = +li.dataset.paletteIndex; paintPalette(); return; }
  if (t.closest('[data-close-palette]')) return closePalette();
  if (t.closest('[data-close-guests]')) return closeGuests();
  if (t.closest('[data-open-guests]')) return openGuests();
  if (t.closest('[data-close-help]')) return closeHelp();
  if (t.closest('[data-open-help]')) return openHelp();
  const appearance = t.closest('#appearance [data-appearance]');
  if (appearance) { Motion.setAppearance(appearance.dataset.appearance); paintAppearance(); $('appearance').querySelector('[data-appearance][aria-pressed="true"]')?.focus(); $('page')._lastHtml = null; return render(); }
  const dens = t.closest('#appearance [data-density]');
  if (dens) { ui.density = Motion.setDensity(dens.dataset.density); paintAppearance(); $('appearance').querySelector('[data-density][aria-pressed="true"]')?.focus(); return render(); }
  const sortHead = t.closest('[data-sort-table][data-sort-key]');
  if (sortHead && $('page').contains(sortHead)) {
    Motion.toggleSort(sortHead.dataset.sortTable, sortHead.dataset.sortKey);
    render();
    return [...$('page').querySelectorAll('[data-sort-table][data-sort-key]')].find(b => b.dataset.sortTable === sortHead.dataset.sortTable && b.dataset.sortKey === sortHead.dataset.sortKey)?.focus({preventScroll: true});
  }
  const row = t.closest('tr.row[data-id]');
  const innerDetails = t.closest('details');
  if (row && !t.closest('a, button, summary') && !(innerDetails && row.contains(innerDetails)) && $('page').contains(row)) toggle(row.dataset.id);
}

// The clocks live in the status dot's tooltip.
function tick() { if (!document.hidden && !sessionAccess.ended) renderHeader(); }

function onEvidenceSubmit(e) {
  const form = e.target;
  // Named controls can shadow native form properties, including form.id.
  if (form.getAttribute?.('id') !== 'evidence-lookup') return;
  e.preventDefault();
  const kind = form.elements.namedItem('kind').value;
  const id = form.elements.namedItem('id').value.trim();
  const message = form.querySelector('[role="status"]');
  if (!W.evidenceUrl(kind, id)) { message.textContent = 'Enter a valid served order reference or a decision ID beginning dt-.'; return; }
  message.textContent = '';
  go(W.evidenceRoute(kind, id));
}

function readEvidenceLookupDraft() {
  const form = document.getElementById('evidence-lookup');
  if (!form) return null;
  const input = form.elements.namedItem('id'), kind = form.elements.namedItem('kind');
  const focused = document.activeElement === input ? 'id' : document.activeElement === kind ? 'kind'
    : document.activeElement === form.elements.namedItem('inspect') ? 'inspect' : null;
  return {id: input.value, kind: kind.value, focused, start: input.selectionStart, end: input.selectionEnd,
    direction: input.selectionDirection, message: form.querySelector('[role="status"]').textContent};
}

function restoreEvidenceLookupDraft(draft) {
  const form = document.getElementById('evidence-lookup');
  if (!draft || !form) return;
  const input = form.elements.namedItem('id');
  input.value = draft.id;
  form.elements.namedItem('kind').value = draft.kind;
  form.querySelector('[role="status"]').textContent = draft.message;
  if (draft.focused) form.elements.namedItem(draft.focused).focus({preventScroll: true});
  if (draft.start != null) input.setSelectionRange(draft.start, draft.end, draft.direction);
}

// Sign out (header on a desktop, the brand menu on a phone): the same POST /auth/logout the account page uses.
function bindSignOut() {
  const buttons = ['sign-out', 'sign-out-pop'].map($);
  const set = disabled => buttons.forEach(b => { b.disabled = disabled; });
  buttons.forEach(b => b.addEventListener('click', async () => {
    set(true);
    try { await signOut(); location.replace('/login'); }
    catch (error) { Motion.toast(error.message); set(false); }
  }));
}

function boot() {
  initSettingsState();
  bindSignOut();
  loadAccount();
  document.body.classList.add('workspace');
  $('help-list').innerHTML = [...V.HELP, ...(Array.isArray(W.EXCEPTION_HELP) ? W.EXCEPTION_HELP : [])].map(([k, t]) => `<dt>${V.helpKeys(k)}</dt><dd>${M.esc(t)}</dd>`).join('');
  $('tabs').innerHTML = W.navigationHtml();
  paintAppearance();
  Motion.mountTips();
  $('brand').addEventListener('click', () => Motion.popoverOpen() ? Motion.closePopover() : Motion.openPopover($('brand'), $('appearance')));
  window.addEventListener('resize', () => { moveTabPill(); Motion.mountSegments(); }, {passive: true});
  document.fonts?.ready?.then(() => { moveTabPill(); Motion.mountSegments(); });
  document.addEventListener('keydown', onKey);
  document.addEventListener('click', onClick);
  document.addEventListener('change', e => { if (e.target?.id === 'research-filter') { Object.assign(ui, V.sleeveFilterValue(e.target.value)); render(); return; } if (e.target?.id === 'ratings-rating') { Object.assign(ui, V.ratingsFilterValue(e.target.value)); render(); document.getElementById('ratings-rating')?.focus(); return; } if (e.target?.id === 'ratings-asset') { Object.assign(ui, V.ratingsAssetValue(e.target.value)); render(); document.getElementById('ratings-asset')?.focus(); return; } if (e.target?.id === 'research-stage') { ui.stage = e.target.value; render(); return; } if (e.target?.id === 'desk-sort') { const [key, dir] = e.target.value.split(':'); ui.deskSort = {key, dir}; render(); document.getElementById('desk-sort')?.focus(); return; } if (e.target?.id === 'market-chart-symbol') { ui.priceSymbol = e.target.value; render(); document.getElementById('market-chart-symbol')?.focus(); } });
  document.addEventListener('submit', onEvidenceSubmit);
  // Browser Back may leave without go(); save the active lookup draft and caret as they change.
  for (const event of ['input', 'change', 'focusin', 'selectionchange']) document.addEventListener(event, e => {
    if (ui.page === 'execution' && (event === 'selectionchange' ? document.activeElement : e.target)?.closest?.('#evidence-lookup')) rememberNavigation();
  });
  $('cmd').addEventListener('click', openPalette);
  $('palette-input').addEventListener('input', () => { paletteIndex = 0; paintPalette(); });
  $('palette-list').addEventListener('pointermove', e => {
    const item = e.target.closest('[data-palette-index]');
    if (item && +item.dataset.paletteIndex !== paletteIndex) { paletteIndex = +item.dataset.paletteIndex; paintPalette(); }
  });
  history.scrollRestoration = 'manual';
  const historyChanged = () => {
    if (navigationHash === location.hash && navigationCurrentKey === navigationEntry(history.state, location.hash)?.key) return;
    if (chartIsOpen() && W.parseRoute(location.hash).page !== ui.page) closeChart();
    route();
  };
  window.addEventListener('hashchange', historyChanged);
  window.addEventListener('popstate', historyChanged);
  window.addEventListener('scroll', () => { if (!navigationScrollTimer) navigationScrollTimer = setTimeout(() => { navigationScrollTimer = null; rememberNavigation(); }, 150); }, {passive:true});
  for (const event of ['wheel','touchstart']) window.addEventListener(event, () => { navigationRestore = null; navigationFocus = null; }, {passive:true});
  window.addEventListener('touchstart', () => { touching = true; }, {passive:true});
  for (const event of ['touchend','touchcancel']) window.addEventListener(event, () => { touching = false; scrolledAt = Date.now(); }, {passive:true});
  window.addEventListener('scroll', () => { scrolledAt = Date.now(); }, {passive:true});
  document.addEventListener('toggle', e => {
    if (e.target.matches?.('[data-forward-reference]') && e.target.open) loadForwardReference();
    if (e.target.matches?.('[data-sleeve-orders]') && e.target.open) loadSleeveOrders(e.target.dataset.sleeveOrders);
    if (e.target.matches?.('.market-more-context')) {
      ui.moreContext = e.target.open;
      if (e.target.open && hydrateMarketContext()) { fitSpans(); mountCharts(); renderWorkspace(); loadMarketPanel(); }
    }
    rememberNavigation();
  }, true);
  document.addEventListener('keydown', e => { if (['ArrowDown','ArrowUp','PageDown','PageUp','Home','End','Tab'].includes(e.key)) { navigationRestore = null; navigationFocus = null; } });
  for (const q of ['(max-width: 1599px)', '(max-width: 1439px)', '(max-width: 1199px)', '(max-width: 1023px)']) matchMedia(q).addEventListener('change', fitSpans);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshMarketRead(); });
  initDrawer();
  try {
    notifications = mountNotifications({host: $('notifications'), navigate: href => go(href)});
  } catch {
    notifications = null;
    const host = $('notifications');
    if (host) host.innerHTML = '<button type="button" class="nt-trigger nt-has-error" aria-label="Notifications unavailable" title="Notifications unavailable" disabled><span class="nt-trigger-label">Notifications</span><span class="nt-badge">!</span></button>';
    console.warn('Notifications unavailable; Desk initialization continues.');
  }
  tick(); setInterval(tick, 20000);
  render();
  Promise.all([loadDesk(() => {}), load('pulse', '/api/pulse', () => {}), refreshMarketRead(() => {})]).then(() => {
    // A dev fixture replay is a saved snapshot: ages are measured from its own time.
    if (data.desk?._fixture_detail && Date.parse(data.desk.at)) M.setNow(() => Date.parse(data.desk.at));
    route();
  });
  setDeskPoll(30000);
}
boot();
