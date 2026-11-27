import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {esc, finite, pct} from './units.js';
import {when} from './lab-view.js';
import {chartTime, fmtPrice, priceFormat, signedPct, cents, countdown} from './market.js';
import {provenanceHtml} from './v2-views.js';
import {chartPlanContext, chartFactsMarkup, referenceLines, dailySMA, intradaySMA, isExtendedHours, extendedHoursPrimitive, heldBy, drawerStats, headerQuote, barChange} from './charts.js';
import {sideBadge, positionSide} from './lists.js';
import {aiOnly, ideaLevels, ideaExitAt, ideaDistances, ideaConviction, ideaThesis} from './ai-position.js';
import {num as unitNum} from './units.js';
import {SHORT, tone as moveTone} from './v2-model.js';
import {segmented, statStrip, delta} from './v2-ui.js';
import {chartTheme, tint} from './chart-theme.js';

const source = readFileSync(new URL('./charts.js', import.meta.url), 'utf8').replace(/^import .+;\n/gm, '')
  .replace(/^export \{[^}]*\} from ['"][^'"]+['"];\n/gm, '').replace(/^export /gm, '');
const AT = '2026-10-07T12:00:01Z';
const quote = (extra = {}, envelope = {}) => ({at: AT, quotes: {SPY: {price: 510, change_pct: .02, at: AT, ...extra}}, ...envelope});
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return {promise, resolve}; };

function harness(fetchImpl, {tf = '5Min', now = '2026-10-08T15:00:00Z', reducedMotion = true} = {}) {
  const nodes = new Map(), updates = [], initial = [], primitives = [], options = [];
  const node = id => {
    if (!nodes.has(id)) {
      const classes = new Set();
      nodes.set(id, {textContent: '', innerHTML: '', hidden: false, classes,
        classList: {add(...names) { names.forEach(x => classes.add(x)); }, remove(...names) { names.forEach(x => classes.delete(x)); }, toggle() {}}, focus() {}});
    }
    return nodes.get(id);
  };
  const series = (kind, opts) => { options.push({kind, opts}); return {attachPrimitive(p) { primitives.push(p); }, setData(data) { initial.push({kind, options: opts, data: JSON.parse(JSON.stringify(data))}); },
    update(data) { updates.push({kind, data}); }, priceScale: () => ({applyOptions() {}}), applyOptions() {}, createPriceLine() {}}; };
  const context = vm.createContext({Map, Set, URL, sideBadge, positionSide, esc, finite, pct, when, chartTime, fmtPrice, priceFormat, signedPct, cents, countdown, unitNum, aiOnly, ideaLevels, ideaExitAt, ideaDistances, ideaConviction, ideaThesis, provenanceHtml, SHORT, moveTone, segmented, statStrip, delta, C: chartTheme, tint, mountSegments() {},
    Date: class extends Date { static now() { return Date.parse(now); } },
    sessionAccess: {onEnd() {}, json: fetchImpl}, matchMedia: () => ({matches: reducedMotion}),
    document: {getElementById: node, body: {classList: {add() {}, remove() {}}}},
    LightweightCharts: {CandlestickSeries: 'candles', HistogramSeries: 'volume', LineSeries: 'timeline',
      createChart: () => ({addSeries: series, priceScale: () => ({applyOptions() {}}),
        timeScale: () => ({fitContent() {}, timeToCoordinate: () => 280, options: () => ({barSpacing: 6})}), subscribeCrosshairMove() {}, remove() {}})},
    setInterval() { return 1; }, clearInterval() {}, getComputedStyle: () => ({getPropertyValue: () => ''})});
  vm.runInContext(source + '\nglobalThis.api = {state, liveTick, loadAlpaca, openChart, closeChart, hydrateChartEvidence};', context);
  const bars = [{time: chartTime(Date.parse(AT) / 1000), raw: Date.parse(AT) / 1000,
    open: 499, high: 505, low: 497, close: 500, volume: 1234}];
  Object.assign(context.api.state, {open: true, token: 7, tf, target: {kind: 'alpaca', symbol: 'SPY'}, ctx: {},
    series: {candles: series('candles'), volume: series('volume')}, bars,
    historyCaption: 'IEX history snapshot · last bar starts 07/10/2026 · history fetched 07/10/2026'});
  node('chart-price').textContent = '500';
  return {...context.api, nodes, node, updates, initial, primitives, options, tick: () => context.api.liveTick(7)};
}

for (const [tf, now] of [['5Min', '2026-10-07T12:00:30Z'], ['5Min', '2026-10-07T12:06:01Z'], ['1Day', '2026-10-10T17:00:00Z']]) {
  test(`quote never alters source candles or volume (${tf}, ${now})`, async () => {
    const h = harness(async () => quote(), {tf, now});
    const before = JSON.stringify(h.state.bars);
    await h.tick();
    assert.equal(JSON.stringify(h.state.bars), before);
    assert.deepEqual(h.updates, []);
    assert.match(h.node('chart-change').textContent, /^(Quote|Last trade)/);
    assert.match(h.node('chart-feed').textContent, /history snapshot.*quote observed .*15:00:01.*quote fetched/);
    assert.doesNotMatch(h.node('chart-feed').textContent, /10\/10\/2026/);
  });
}

test('bar history and source times remain distinct from subsequent quotes', async () => {
  const h = harness(async path => path.startsWith('/api/bars')
    ? {feed: 'IEX', at: '2026-10-07T12:01:00Z', stale: true,
      bars: [{t: Date.parse('2026-10-07T11:55:00Z') / 1000, o: 499, h: 505, l: 497, c: 500, v: 1234}]}
    : quote());
  await h.loadAlpaca(7);
  assert.equal(h.node('chart-change').textContent, 'Bar close');
  assert.match(h.node('chart-feed').textContent, /last bar starts .*14:55:00.*history fetched .*15:01:00.*STALE history/);
  const before = JSON.stringify(h.state.bars);
  await h.tick();
  assert.equal(JSON.stringify(h.state.bars), before);
  assert.match(h.node('chart-feed').textContent, /STALE history.*quote observed .*15:00:01/);
  assert.equal(h.initial.find(x => x.kind === 'volume').data[0].value, 1234);
  assert.deepEqual(h.updates, []);
});

test('stale quotes keep their observation and fetch times and are neutral', async () => {
  const h = harness(async () => quote({at: '2026-10-06T12:00:01Z'}, {stale: true, at: '2026-10-06T12:00:02Z'}));
  await h.tick();
  assert.match(h.node('chart-change').textContent, /Quote · stale/);
  assert.equal(h.node('chart-change').className, 'drawer-change');
  assert.match(h.node('chart-feed').textContent, /quote observed 06 Oct 15:00:01 IL.*quote fetched 06 Oct 15:00:02 IL.*STALE quote/);
});

test('stale, unknown-time and failed quotes suppress colored tick animations', async () => {
  let body = quote();
  const h = harness(async () => { if (body === 'fail') throw Error('offline'); return body; }, {reducedMotion: false, now: '2026-10-07T12:01:00Z'});
  h.state.lastPrice = 500;
  await h.tick();
  assert.ok(h.node('chart-price').classes.has('flash-up'));
  for (const next of [quote({price: 520}, {stale: true}), quote({price: 530, at: null}), 'fail']) {
    body = next; await h.tick();
    assert.deepEqual([...h.node('chart-price').classes], []);
  }
});

for (const at of [null, '', 'bad', undefined]) {
  test(`missing or invalid quote timestamp is unavailable (${String(at)})`, async () => {
    const h = harness(async () => quote({at}, {at}));
    await h.tick();
    assert.match(h.node('chart-change').textContent, /time unknown/);
    assert.match(h.node('chart-feed').textContent, /quote observed unavailable · quote fetched unavailable/);
    assert.equal(h.node('chart-change').className, 'drawer-change');
  });
}

test('failed and empty reads qualify retained quotes; recovery clears the notice', async () => {
  let mode = 'ok';
  const h = harness(async () => { if (mode === 'fail') throw Error('offline'); return mode === 'empty' ? {quotes: {}} : quote(); });
  await h.tick();
  const price = h.node('chart-price').textContent;
  for (const modeValue of ['fail', 'empty']) {
    mode = modeValue; await h.tick();
    assert.equal(h.node('chart-price').textContent, price);
    assert.equal(h.node('chart-change').textContent, 'Quote unavailable');
    assert.match(h.node('chart-feed').textContent, /Previously loaded quote observed/);
    assert.match(h.node('chart-feed').textContent, mode === 'fail' ? /request failed/ : /No usable quote/);
  }
  mode = 'ok'; await h.tick();
  assert.doesNotMatch(h.node('chart-feed').textContent, /Previously loaded|failed|No usable/);
});

test('null quote payload is unavailable instead of an unhandled polling error', async () => {
  const h = harness(async () => null);
  await h.tick();
  assert.match(h.node('chart-feed').textContent, /Showing history bar close.*No usable quote/);
});

test('first quote failure labels retained price as history bar close', async () => {
  const h = harness(async () => { throw Error('offline'); });
  await h.tick();
  assert.match(h.node('chart-feed').textContent, /Showing history bar close.*request failed/);
  assert.equal(h.node('chart-price').textContent, '500');
});

for (const obsolete of ['token', 'close', 'newer request']) {
  test(`late quote cannot repaint after ${obsolete}`, async () => {
    const delayed = deferred(); let calls = 0;
    const h = harness(async () => ++calls === 1 ? delayed.promise : quote({price: 520}));
    const pending = h.tick();
    if (obsolete === 'token') h.state.token++;
    else if (obsolete === 'close') h.closeChart();
    else await h.tick();
    const price = h.node('chart-price').textContent, caption = h.node('chart-feed').textContent;
    delayed.resolve(quote()); await pending;
    assert.equal(h.node('chart-price').textContent, price);
    assert.equal(h.node('chart-feed').textContent, caption);
    assert.deepEqual(h.updates, []);
  });
}


for (const obsolete of ['close', 'new instrument', 'same instrument reopened']) {
  test(`late drawer evidence cannot replace facts after actual ${obsolete}`, async () => {
    const pending = deferred(), h = harness(async () => ({bars: []}));
    const ctx = {fillsState: 'loading', ordersState: 'loading', loadEvidence: () => pending.promise};
    h.openChart({kind: 'alpaca', symbol: 'SPY'}, ctx);
    if (obsolete === 'close') h.closeChart();
    else {
      if (obsolete === 'same instrument reopened') h.closeChart();
      h.openChart({kind: 'alpaca', symbol: obsolete === 'new instrument' ? 'QQQ' : 'SPY'}, {fillsState: 'unknown', ordersState: 'unknown'});
    }
    const facts = h.node('chart-facts').innerHTML, title = h.node('chart-title').textContent;
    pending.resolve({fills: [{t: 1, side: 'buy', qtyText: '1', price: 5}], fillsState: 'sample'});
    await pending.promise; await Promise.resolve();
    assert.equal(h.node('chart-facts').innerHTML, facts);
    assert.equal(h.node('chart-title').textContent, title);
    assert.equal(ctx.fillsState, 'loading');
    assert.equal(h.state.open, obsolete !== 'close');
  });
}

test('same-drawer evidence updates facts and chart without changing timeframe or focus', async () => {
  const pending = deferred(), h = harness(async () => quote());
  const ctx = {fillsState: 'loading', ordersState: 'loading', loadEvidence: () => pending.promise};
  h.state.ctx = ctx; h.state.contextRequest = 2;
  const hydration = h.hydrateChartEvidence(ctx, 2);
  h.state.tf = '1Day'; h.state.token++; // Timeframe changes chart requests, not the held instrument.
  pending.resolve({fills: [], fillsState: 'failed', open: [], ordersState: 'unknown'});
  await hydration;
  assert.match(h.node('chart-facts').innerHTML, /Fills: read failed/);
  assert.equal(h.state.tf, '1Day'); assert.equal(h.state.contextRequest, 2);
});

test('drawer history requests revalidate privately cached JSON', async () => {
  const h = harness(async (path, opts) => {
    assert.equal(opts.cache, 'no-cache');
    return {bars: []};
  });
  await h.loadAlpaca(7);
});

test('evidence hydration keeps per-sleeve stop facts and the current idea disclosure', async () => {
  const h = harness(async () => quote());
  const detail = {dataset: {ideaReasoning: 'held'}, open: true, querySelector: () => ({focus() {}})};
  h.node('chart-facts').querySelectorAll = () => [detail];
  const ctx = {position: {symbol: 'SPY', owners: ['ai-ideas'], side: 'long', qty: 1, current_price: 100,
    stops: [{sleeve: 'ai-ideas', level: 95, trigger: 'trader_pass', rule: 'AI idea stop 5%, checked each trader pass in US hours'}], stop_state: 'near', target: 1, review: 'on target'},
    ideas: [{id: 'held', side: 'long', status: 'open', entry_price: 100, stop_pct: 5, conviction: .2}],
    loadEvidence: async () => ({fills: [], fillsState: 'sample', open: [], ordersState: 'sample'})};
  h.state.ctx = ctx; h.state.contextRequest = 3;
  await h.hydrateChartEvidence(ctx, 3);
  assert.equal(detail.open, true);
  assert.match(h.node('chart-facts').innerHTML, /STOP AI · 5%/);
  assert.match(h.node('chart-facts').innerHTML, /Stop state<\/dt><dd class="">near/);
  assert.match(h.node('chart-facts').innerHTML, /Target size/);
  assert.match(h.node('chart-facts').innerHTML, /data-idea-status/);
});

test('future planned session creates only time whitespace and a vertical marker; quotes never create prices there', async () => {
  const history = {feed: 'Alpaca SIP (consolidated US tape) through 15 min ago', feed_id: 'sip', at: '2026-10-08T15:00:00Z',
    bars: [{t: Date.parse('2026-10-08T04:00:00Z') / 1000, o: 499, h: 505, l: 497, c: 500, v: 1234}]};
  const h = harness(async path => path.startsWith('/api/bars') ? history : quote(), {tf: '1Day'});
  const session = {at: '2026-10-09T14:00:00Z', time: chartTime(Date.parse('2026-10-09T14:00:00Z') / 1000), label: 'SELL 18', state: 'provisional'};
  h.state.ctx = {nextSession: session}; await h.loadAlpaca(7);
  const candleData = h.initial.find(i => i.kind === 'candles').data;
  assert.equal(candleData.length, 1); assert.equal(candleData[0].close, 500);
  assert.deepEqual(h.initial.find(i => i.kind === 'timeline').data, [{time: session.time}]);
  assert.equal(h.primitives.length, 1);
  const lines = [], labels = [];
  h.primitives[0].paneViews()[0].renderer().draw({useMediaCoordinateSpace(fn) { fn({mediaSize: {width: 320, height: 260}, context: {
    save() {}, restore() {}, setLineDash() {}, beginPath() {}, moveTo(...point) { lines.push(point); }, lineTo(...point) { lines.push(point); },
    stroke() {}, fillRect() {}, measureText: text => ({width: text.length * 6}), fillText(text) { labels.push(text); }
  }}); }});
  assert.deepEqual(lines, [[280, 0], [280, 260]]); assert.deepEqual(labels, ['SELL 18', 'provisional']);
  await h.tick(); assert.deepEqual(h.updates, []); assert.equal(h.state.bars.length, 1);
  assert.match(h.node('chart-feed').textContent, /Alpaca SIP.*history snapshot/);
});

test('daily history labels the served IEX fallback and never upgrades unknown feed to SIP', async () => {
  for (const feed of ['Alpaca IEX (SIP unavailable: HTTP 403), split and dividend adjusted', null]) {
    const h = harness(async () => ({feed, at: AT, bars: [{t: Date.parse(AT) / 1000, o: 1, h: 2, l: 1, c: 2, v: 20}]}), {tf: '1Day'});
    await h.loadAlpaca(7);
    assert.ok(h.node('chart-feed').textContent.startsWith(feed || 'Feed unavailable'));
    if (!feed) assert.doesNotMatch(h.node('chart-feed').textContent, /SIP|IEX/);
  }
});

const epoch = iso => Date.parse(iso) / 1000;
const dailyBars = (n = 55) => Array.from({length: n}, (_, i) => ({t: epoch('2026-08-15T00:00:00Z') + i * 86400, o: 100 + i, h: 102 + i, l: 99 + i, c: 101 + i, v: 1000}));
const cryptoTarget = {kind: 'alpaca', symbol: 'SOL/USD', cls: 'crypto'};
const cryptoDesk = (ex = {sma: 140, sma_window: 50}, extra = {}) => ({plan: {at: AT, value: {crypto: {
  bar: {complete: false, closes_at: '2026-10-09T00:00:00Z'},
  sleeves: {'crypto-trend-basket': {explain: {'SOL/USD': ex}}, 'crypto-trend': {explain: {'SOL/USD': {close: 150, momentum: .5, lookback: 112}}}},
  ...extra,
}}}});

test('crypto rules match owning sleeve and normalized symbol; zero momentum and close decision are independent of an order', () => {
  const ctx = chartPlanContext(cryptoDesk(), {...cryptoTarget, symbol: 'SOLUSD'}, ['crypto-trend-basket', 'crypto-trend']);
  assert.equal(ctx.rules[0].kind, 'sma'); assert.equal(ctx.rules[0].window, 50);
  assert.equal(ctx.rules[1].price, 100); assert.match(ctx.rules[1].title, /0 momentum · 112d/);
  assert.equal(ctx.closeDecision.at, '2026-10-09T00:00:00Z'); assert.equal(ctx.nextSession, null);
  assert.equal(chartPlanContext(cryptoDesk(), cryptoTarget, []).closeDecision, null);
  const complete = cryptoDesk(); complete.plan.value.crypto.bar.complete = true;
  assert.equal(chartPlanContext(complete, cryptoTarget, ['crypto-trend']).closeDecision, null);
});

test('SMA series contains actual rolling averages, never a flat preview price', async () => {
  const bars = dailyBars(), h = harness(async () => ({feed: 'Alpaca crypto', at: AT, bars}), {tf: '1Day'});
  h.state.target = cryptoTarget; h.state.ctx = chartPlanContext(cryptoDesk(), cryptoTarget, ['crypto-trend-basket']);
  await h.loadAlpaca(7);
  const sma = h.initial.find(s => s.options?.title === '50d SMA');
  assert.equal(sma.data.length, 6); assert.equal(sma.data[0].value, 125.5); assert.equal(sma.data.at(-1).value, 130.5);
  assert.ok(sma.data.every(p => p.value !== 140));
  assert.deepEqual(referenceLines(cryptoTarget, h.state.ctx), []);
  assert.match(h.node('chart-lines').innerHTML, /50d SMA · daily bars/);
  assert.equal(h.initial.find(s => s.kind === 'candles').data.length, 55);
  assert.equal(dailySMA([...bars.slice(0, 49), {...bars[49], c: 0}], 50).length, 0);
});

test('intraday SMA loads daily history, shows only prior-day values and draws the midnight decision without fabricating prices', async () => {
  const requests = [], daily = dailyBars();
  const bars = [{t: epoch('2026-10-08T12:00:00Z'), o: 145, h: 151, l: 144, c: 150, v: 20}];
  const h = harness(async url => { requests.push(url); return {feed: 'Alpaca crypto', at: AT, bars: url.includes('tf=1Day') ? daily : bars}; });
  h.state.target = cryptoTarget; h.state.ctx = chartPlanContext(cryptoDesk(), cryptoTarget, ['crypto-trend-basket']);
  await h.loadAlpaca(7);
  assert.equal(requests.length, 2); assert.match(requests[1], /tf=1Day&limit=365/);
  const sma = h.initial.find(s => s.options?.title === '50d SMA');
  assert.equal(sma.data.length, 1); assert.equal(sma.data[0].value, 129.5); // Oct 7, not Oct 8's later daily close.
  assert.deepEqual(h.initial.find(s => s.kind === 'timeline' && !s.options.title).data, [{time: h.state.ctx.closeDecision.time}]);
  assert.equal(h.primitives.length, 1);
  assert.match(h.node('chart-lines').innerHTML, /prior-day daily bars/);
  assert.match(h.node('chart-feed').textContent, /SMA daily history.*Alpaca crypto.*fetched/);
  const historical = intradaySMA(dailySMA(daily, 50), [{raw: daily[49].t, time: chartTime(daily[49].t)}], true);
  assert.deepEqual(historical, []);
});

test('invalid or nonpositive preview levels are unavailable and never drawn', async () => {
  for (const value of [null, 0, -1, NaN]) {
    const ctx = chartPlanContext(cryptoDesk({sma: value, sma_window: 50}), cryptoTarget, ['crypto-trend-basket']);
    assert.match(chartFactsMarkup(cryptoTarget, ctx), /50d SMA.*level unavailable/s);
    const h = harness(async () => ({bars: dailyBars()}), {tf: '1Day'});
    h.state.target = cryptoTarget; h.state.ctx = ctx; await h.loadAlpaca(7);
    assert.ok(!h.initial.some(s => s.options?.title === '50d SMA'));
    assert.match(h.node('chart-lines').innerHTML, /50d SMA · level unavailable/);
    assert.doesNotMatch(h.node('chart-lines').innerHTML, /daily history unavailable/);
  }
  assert.deepEqual(referenceLines(cryptoTarget, {position: {avg_entry_price: 0, sl: -1}, rules: [{price: 0}, {price: -1}]}), []);
  const desk = cryptoDesk(); desk.plan.value.crypto.sleeves['crypto-trend'].explain['SOL/USD'].momentum = -1;
  assert.match(chartFactsMarkup(cryptoTarget, chartPlanContext(desk, cryptoTarget, ['crypto-trend'])), /level unavailable/);
});

test('failed daily history keeps intraday source candles and labels the unavailable SMA', async () => {
  const h = harness(async url => { if (url.includes('tf=1Day')) throw Error('offline'); return {bars: dailyBars(1), feed: 'crypto', at: AT}; });
  h.state.target = cryptoTarget; h.state.ctx = chartPlanContext(cryptoDesk(), cryptoTarget, ['crypto-trend-basket']);
  await h.loadAlpaca(7);
  assert.equal(h.initial.find(s => s.kind === 'candles').data.length, 1);
  assert.match(h.node('chart-lines').innerHTML, /level unavailable \(daily history unavailable\)/);
});

test('late daily history cannot replace a newer selected chart', async () => {
  const delayed = deferred(), h = harness(async url => url.includes('tf=1Day') ? delayed.promise : {bars: dailyBars(1)});
  h.state.target = cryptoTarget; h.state.ctx = chartPlanContext(cryptoDesk(), cryptoTarget, ['crypto-trend-basket']);
  const loading = h.loadAlpaca(7); h.state.token++; h.state.target = {kind: 'alpaca', symbol: 'BTC/USD', cls: 'crypto'};
  delayed.resolve({bars: dailyBars()}); await loading;
  assert.deepEqual(h.initial, []);
});

test('PEPE mark and nearby stop retain distinct significant digits and usable chart ticks', async () => {
  const mark = .00000377, stop = .000003729;
  assert.equal(fmtPrice(mark), '0.00000377'); assert.equal(fmtPrice(stop), '0.000003729');
  assert.equal(priceFormat(mark).precision, 9); assert.equal(priceFormat(mark).minMove, 1e-9);
  assert.ok(priceFormat(mark).minMove < Math.abs(mark - stop));
  for (const p of [mark, stop, .000000001234, .004321, .4321]) {
    const fmt = priceFormat(p); assert.ok(Number(fmtPrice(p)) > 0); assert.ok(fmt.minMove <= p / 1000);
  }
  const h = harness(async () => ({bars: [{t: epoch(AT), o: mark, h: mark, l: stop, c: mark, v: 10}]}));
  h.state.target = {...cryptoTarget, symbol: 'PEPE/USD'}; await h.loadAlpaca(7);
  assert.equal(h.options.find(s => s.kind === 'candles' && s.opts)?.opts.priceFormat.precision, 9);
  assert.match(h.node('chart-legend').innerHTML, /0\.000003729/);
});

test('ETF IEX volume is a labelled subset and extended-hours shading respects New York DST and boundaries', async () => {
  for (const [iso, expected] of [
    ['2026-10-08T08:00:00Z', true], ['2026-10-08T13:29:00Z', true], ['2026-10-08T13:30:00Z', false],
    ['2026-10-08T19:59:00Z', false], ['2026-10-08T20:00:00Z', true], ['2026-10-09T00:00:00Z', false],
    ['2026-12-08T09:00:00Z', true], ['2026-12-08T14:30:00Z', false], ['2026-12-08T21:00:00Z', true],
  ]) assert.equal(isExtendedHours(epoch(iso)), expected, iso);
  const bars = ['2026-10-08T12:00:00Z', '2026-10-08T15:00:00Z', '2026-10-08T21:00:00Z'].map(t => ({t: epoch(t), o: 500, h: 505, l: 497, c: 502, v: 100}));
  const h = harness(async () => ({feed: 'Alpaca IEX', feed_id: 'iex', at: AT, bars}));
  await h.loadAlpaca(7); assert.equal(h.primitives.length, 2);
  assert.match(h.node('chart-feed').textContent, /IEX volume \(subset of the tape\).*shaded/);
  const rects = [], labels = [];
  const target = {useMediaCoordinateSpace(fn) { fn({mediaSize: {width: 320, height: 260}, context: {save() {}, restore() {}, fillRect(...r) { rects.push(r); }, fillText(text) { labels.push(text); }}}); }};
  for (const p of h.primitives) p.paneViews()[0].renderer().draw(target);
  assert.equal(rects.length, 2); assert.ok(rects.every(r => r[3] === 260));
  assert.deepEqual(labels, ['IEX volume (subset of the tape)']);
  assert.deepEqual(h.initial.find(s => s.kind === 'volume').data.map(b => b.value), [100, 100, 100]);
});
test('the drawer subtitle names the holders and the strip above the chart carries size, entry, value and P&L', () => {
  assert.equal(heldBy({owners: ['etf-sma-trend']}), 'Held by ETF trend');
  assert.match(heldBy({owners: ['etf-sma-trend', 'etf-tsmom-ls']}), /ETF trend \+ ETF momentum L\/S$/);
  assert.equal(heldBy({qty: '-3', side: 'short'}), 'Held by no recorded strategy');
  assert.equal(heldBy(null), '');
  const p = {qty: '12', side: 'long', avg_entry_price: 500, current_price: 505, market_value: 6060, unrealized_pl: 54.71, unrealized_plpc: 0.0059, unrealized_intraday_pl: -38.76, owners: ['etf-sma-trend']};
  const html = drawerStats({kind: 'alpaca', symbol: 'SPY'}, {position: p});
  assert.match(html, /data-stat="size"[^>]*>.*?LONG 12/s);
  assert.match(html, /data-stat="open"[\s\S]*?\+\$54\.71[\s\S]*?\+0\.59%/);
  assert.match(html, /data-stat="today"[\s\S]*?−\$38\.76/);
  assert.match(html, /class="stat-strip stat-compact"/);
  // Every cell names its account and the desk read it came from.
  const kalshi = {contracts: 4, side: 'yes', avg_price: .4, mark: .5, value: 2, pnl: .4};
  for (const [target, position, src] of [[{kind: 'alpaca', symbol: 'SPY'}, p, 'Alpaca paper account'], [{kind: 'kalshi', ticker: 'K'}, kalshi, 'Kalshi demo account']]) {
    const cells = [...drawerStats(target, {position, at: '2026-11-02T10:00:00Z'}).matchAll(/data-tip="([^"]*)"/g)].map(m => m[1]);
    assert.ok(cells.length >= 5, src);
    for (const tip of cells) { assert.match(tip, /as of .+ IL/, tip); assert.ok(tip.includes(`source: ${src}`), tip); }
  }
  assert.equal(drawerStats({kind: 'alpaca', symbol: 'SPY'}, {position: null}), '', 'a held-nothing asset has no strip');
  assert.equal(drawerStats({kind: 'strategy', id: 'x'}, {position: p}), '', 'a strategy has none');
  assert.match(drawerStats({kind: 'alpaca', symbol: 'SPY'}, {position: {qty: '1', side: 'long'}}), /not in this position read/, 'a missing figure is a dash with its reason');
  assert.doesNotMatch(chartFactsMarkup({kind: 'alpaca', symbol: 'SPY'}, {position: p}), /<dt>(Qty|Entry|Value|Open P&amp;L|Today)<\/dt>/, 'one home per fact: the strip holds them');
});

test('each rule level says how far it sits from the last price', () => {
  const html = chartFactsMarkup({kind: 'alpaca', symbol: 'DBC'}, {position: {symbol: 'DBC', qty: '291', avg_entry_price: '32.90', current_price: '34.10', owners: []},
    rules: [{title: '150d SMA', price: 30.24, kind: 'sma'}, {title: 'Exit', price: 0}], planAt: '2026-10-24T18:07:00Z'});
  assert.match(html, /150d SMA.*30\.24<small>−11\.3% from last<\/small>/s);
  assert.match(html, /Exit.*level unavailable/s);
  assert.doesNotMatch(chartFactsMarkup({kind: 'alpaca', symbol: 'DBC'}, {rules: [{title: '150d SMA', price: 30.24}]}), /from last/);
});

// #2355: 2026-11-12 pre-market. SPY held, broker mark 756.39, the last IEX trade 760.13 at 21:13 UTC the evening before.
// The header said "760.13 · +1.36% vs prev close" (that trade against the Nov 10 close) while Today said -$68.40.
const PRE = {price: 760.13, market_open: false, prev_close: 759.81, prev_close_session: '2026-11-11', change_pct: 760.13 / 759.81 - 1, at: '2026-11-11T21:13:05Z'};
const HELD = {symbol: 'SPY', qty: '20', side: 'long', current_price: 756.39, change_today: 756.39 / 759.81 - 1, mark_at: '2026-11-12T09:14:00Z',
  session_close: {price: 759.81, session: '2026-11-11', basis: 'sip'}};
const PRE_NOW = Date.parse('2026-11-12T09:15:00Z');

test('a held position outside regular hours shows the broker mark against the last finished session, as Today does', async () => {
  const view = headerQuote({q: PRE, position: HELD, now: PRE_NOW});
  assert.equal(view.price, 756.39);
  assert.equal(view.text, 'Broker mark · −0.45% vs 11 Nov close');
  assert.doesNotMatch(view.text, /1\.36|prev close/);
  assert.ok(view.pct < 0 && view.live);
  const h = harness(async () => ({quotes: {SPY: PRE}, at: '2026-11-12T09:15:00Z'}), {now: '2026-11-12T09:15:00Z'});
  h.state.ctx = {position: HELD};
  await h.tick();
  assert.equal(h.node('chart-price').textContent, '756.39');
  assert.match(h.node('chart-change').textContent, /^Broker mark.*−0\.45% vs 11 Nov close/);
  assert.ok(h.node('chart-change').className.includes('negative'));
  assert.match(h.node('chart-feed').textContent, /header price is the broker mark as of 11:14 IL, the figure Value and Today use/);
});

test('without a position a quote hours old says so with its time and is not coloured', () => {
  const view = headerQuote({q: PRE, now: PRE_NOW});
  assert.equal(view.price, 760.13);
  assert.equal(view.text, 'Last trade 11 Nov 23:13 IL · +0.04% vs 11 Nov close');
  assert.equal(view.live, false);
});

test('in regular hours a fresh quote is the header, against the close before today', () => {
  const q = {...PRE, market_open: true, at: '2026-11-12T15:00:00Z', price: 761, change_pct: 761 / 759.81 - 1};
  const view = headerQuote({q, position: HELD, now: Date.parse('2026-11-12T15:01:00Z')});
  assert.equal(view.price, 761);
  // #2360: the header's source is said, and the caption names the broker mark Value and Today use, with its price.
  assert.match(view.text, /^IEX quote · \+0\.16% vs 11 Nov close$/);
  assert.match(view.caption, /^header price is the IEX quote; Value and Today use the broker mark \d/);
  assert.ok(view.live);
  assert.equal(headerQuote({q, now: Date.parse('2026-11-12T15:01:00Z')}).text, 'Quote · +0.16% vs 11 Nov close', 'not held: a plain quote');
  assert.equal(headerQuote({q, stale: true, now: Date.parse('2026-11-12T15:01:00Z')}).text.split(' · ')[1], 'stale');
});

test('crypto keeps its own basis and never switches to a broker mark', () => {
  const view = headerQuote({q: {price: 100, change_pct: .02, at: '2026-11-12T15:00:00Z'}, position: {...HELD, current_price: 99}, now: Date.parse('2026-11-12T20:00:00Z'), crypto: true});
  assert.equal(view.text, 'Quote · +2.00% since 00:00 UTC');
  assert.equal(view.price, 100);
});

test('the legend percent is the bar against the previous bar close, and says so', async () => {
  const bar = (t, o, c) => ({time: t, open: o, high: Math.max(o, c), low: Math.min(o, c), close: c});
  const bars = [bar(1, 100, 110), bar(2, 112, 121)];
  assert.equal(barChange(bars, bars[0]), null);
  assert.ok(Math.abs(barChange(bars, bars[1]) - 0.1) < 1e-12, 'against 110, not its own open 112');
  const h = harness(async () => ({feed: 'Alpaca SIP', at: AT, bars: [
    {t: Date.parse('2026-10-05T04:00:00Z') / 1000, o: 100, h: 111, l: 99, c: 110, v: 10}, {t: Date.parse('2026-10-06T04:00:00Z') / 1000, o: 112, h: 122, l: 111, c: 121, v: 10}]}), {tf: '1Day'});
  await h.loadAlpaca(7);
  assert.match(h.node('chart-legend').innerHTML, /\+10\.00% vs prior bar/);
  assert.doesNotMatch(h.node('chart-legend').innerHTML, /\+8\.04%/);
});

test('a held position starts the header on its broker mark, before any quote', async () => {
  const h = harness(async () => ({feed: 'Alpaca SIP', at: AT, bars: [{t: Date.parse(AT) / 1000, o: 499, h: 505, l: 497, c: 500, v: 1}]}), {tf: '1Day'});
  h.state.ctx = {position: HELD};
  await h.loadAlpaca(7);
  assert.equal(h.node('chart-price').textContent, '756.39');
  assert.match(h.node('chart-change').textContent, /^Broker mark/);
});
