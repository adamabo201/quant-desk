import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {esc} from './units.js';
import {chartSymbol, parseSymbol, cents, fmtPrice, signedPct, countdown, chartTime} from './market.js';
import {kalshiSeries, fillMarkers, referenceLines, chartFactsMarkup} from './charts.js';
import {chartTheme} from './chart-theme.js';

const NOW = Date.parse('2026-09-25T09:00:00Z');

test('symbols: Alpaca crypto positions map to chart pairs; typed text is classified', () => {
  assert.equal(chartSymbol('AAVEUSD', 'crypto'), 'AAVE/USD');
  assert.equal(chartSymbol('VNQ', 'us_equity'), 'VNQ');
  assert.equal(chartSymbol('BTC/USD', 'crypto'), 'BTC/USD');
  assert.deepEqual(parseSymbol('btc'), {kind: 'alpaca', symbol: 'BTC/USD', cls: 'crypto'});
  assert.deepEqual(parseSymbol('ethusd'), {kind: 'alpaca', symbol: 'ETH/USD', cls: 'crypto'});
  assert.deepEqual(parseSymbol('brk.b'), {kind: 'alpaca', symbol: 'BRK.B', cls: 'us_equity'});
  assert.deepEqual(parseSymbol('kxfed-26oct-h25'), {kind: 'kalshi', ticker: 'KXFED-26OCT-H25'});
  for (const bad of ['', '<b>', 'a"b', 'TOOLONGSYMBOL', 'x/y']) assert.equal(parseSymbol(bad), null, bad);
});

test('formatting: cents without float noise, adaptive price precision, signed percent', () => {
  assert.equal(cents(0.72), '72¢'); assert.equal(cents(0.735), '73.5¢'); assert.equal(cents(null), '—');
  assert.equal(fmtPrice(84803.878), '84,803.88'); assert.equal(fmtPrice(0.0000046), '0.00000460'); assert.equal(fmtPrice(0.2568), '0.2568');
  assert.equal(signedPct(0.0123), '+1.23%'); assert.equal(signedPct(-0.005), '−0.50%');
  assert.equal(countdown(90 * 60000), '1h 30m'); assert.equal(countdown(3 * 86400000), '3d 0h');
});

test('chart time: timestamps shift to Israel time', () => {
  assert.equal(chartTime(0) , 7200);  // Israel is UTC+2 in January 1970
});



test('chart series helpers: NO prices are 1 − YES, fills snap to the bar that contains them', () => {
  const s = kalshiSeries([{t: 1, c: 0.3, bid: 0.29, ask: 0.31}, {t: 2, c: null}], 'no');
  assert.equal(s.length, 1); assert.ok(Math.abs(s[0].c - 0.7) < 1e-9); assert.ok(Math.abs(s[0].bid - 0.69) < 1e-9);
  const m = fillMarkers([{t: 150, side: 'buy'}, {t: 50, side: 'sell'}, {t: 400, side: 'sell'}], [100, 200, 300]);
  assert.deepEqual(m.map(x => [x.time, x.shape]), [[100, 'arrowUp'], [300, 'arrowDown']]);
});


// The chart drawer with the context v2.js passes to openChart (openPosition): a Kalshi position as {name, position:
// {side, close_at, avg_price, mark}}, an Alpaca position as the raw account row (or the index row) with its entry.
test('drawer: the v2 position context gives the reference lines and the facts panel', () => {
  const k = {name: 'Bitcoin above $85,000 <5pm>', position: {side: 'no', contracts: 26, close_at: '2026-09-25T21:00:00Z', avg_price: 0.73, mark: 0.62, value: 16.12, pnl: -2.86}};
  assert.deepEqual(referenceLines({kind: 'kalshi'}, k, 'no').map(l => [l.title, l.price]), [['FILL', 0.73], ['MARK', 0.62]]);
  const yes = referenceLines({kind: 'kalshi'}, k, 'yes');  // a NO position drawn on the YES chart is 1 − price
  assert.ok(Math.abs(yes[0].price - 0.27) < 1e-9 && Math.abs(yes[1].price - 0.38) < 1e-9);
  const kf = chartFactsMarkup({kind: 'kalshi', ticker: 'KXBTCD-26SEP2517-T84999.99'}, k, NOW);
  assert.match(kf, /Kalshi demo account position/); assert.match(kf, />NO</); assert.match(kf, /73¢/); assert.match(kf, /in 12h 00m/);
  assert.match(kf, /<dt>Contracts<\/dt><dd class="">26</); assert.match(kf, /\$16\.12/); assert.match(kf, /class="negative">−\$2\.86/);
  assert.match(kf, /Bitcoin above \$85,000 &lt;5pm&gt;/); assert.ok(!kf.includes('<5pm>'));
  const raw = {symbol: 'TSLA', asset_class: 'us_equity', side: 'short', qty: '-10', avg_entry_price: 250, current_price: 240, market_value: -2400,
    unrealized_pl: 100, unrealized_plpc: 0.04, owners: ['etf-tsmom-ls'], sl: 262.5};
  assert.deepEqual(referenceLines({kind: 'alpaca'}, {position: raw}).map(l => [l.title, l.price]), [['ENTRY', 250], ['STOP', 262.5]]);
  const what = {kind: 'asset', title: 'TSLA', definition: 'TSLA: a US-listed stock.', basedOn: 'x', file: null, verdict: null, holders: [{id: 'etf-tsmom-ls', name: 'ETF momentum L/S', experiment: 'etf-tsmom-ls', verdict: {word: 'PASS', label: 'PASS'}}]};
  const af = chartFactsMarkup({kind: 'alpaca', symbol: 'TSLA'}, {position: raw, what}, NOW);
  assert.match(af, /ETF momentum L\/S/);
  assert.match(chartFactsMarkup({kind: 'alpaca', symbol: 'SPY'}, {position: null}), /Not held by the strategy account/);
  assert.match(chartFactsMarkup({kind: 'kalshi', ticker: 'KXA-1'}, {}), /Not held/);
});

// Exercise the real drawLines path, including the options sent to Lightweight
// Charts and its legend. No browser, chart library or account access is needed.
const chartSource = readFileSync(new URL('./charts.js', import.meta.url), 'utf8');
const drawLinesSource = chartSource.slice(chartSource.indexOf('function drawLines('), chartSource.indexOf('export function sessionMarkerPrimitive('));
function renderedReferences(target, ctx, side = 'yes') {
  const options = [], legend = {innerHTML: ''};
  let autoscale;
  const series = {
    createPriceLine(value) { options.push(JSON.parse(JSON.stringify(value))); return value; },
    applyOptions(value) { autoscale = value.autoscaleInfoProvider; },
  };
  vm.runInNewContext(drawLinesSource + '\ndrawLines(series, lines);', {
    series, lines: referenceLines(target, ctx, side), state: {target, ruleLabels: []},
    $: () => legend, esc, cents, fmtPrice,
  });
  return {options, legend: legend.innerHTML, autoscale};
}
const referenceStyle = line => [line.color, line.lineStyle, line.lineWidth];
function assertLegendMatches({options, legend}) {
  assert.equal((legend.match(/<svg aria-hidden="true" focusable="false"/g) || []).length, options.length);
  for (const line of options) {
    const dash = [[], [1, 1], [2, 2], [6, 6], [1, 4]][line.lineStyle].map(n => n * line.lineWidth).join(' ');
    assert.ok(legend.includes(`stroke="${line.color}" stroke-width="${line.lineWidth}" stroke-dasharray="${dash}"`), line.title);
    assert.ok(legend.includes(`</svg>${esc(line.title)} `), line.title);
    assert.equal(line.axisLabelVisible, true);
  }
  assert.ok(!legend.includes('<i '), 'legacy colored legend classes cannot override the chart role');
}

test('drawer renders distinct stop/target roles with unchanged strategy and broker reference levels', () => {
  const rendered = renderedReferences({kind: 'alpaca'}, {
    position: {avg_entry_price: 100, tp: 120, sl: 75, stops: [
      {sleeve: 'ai-ideas', level: 90, stop_pct: 6},
      {sleeve: 'crypto-trend', level: 80, blocked: true},
      {sleeve: 'invalid', level: 0},
    ]},
    rules: [{kind: 'breakout', title: 'BREAKOUT <daily>', price: 112}],
    open: [{side: 'sell', limit_price: '110', stop_price: '95'}, {side: 'buy', limit_price: '85', stop_price: '105'}],
  });
  assert.deepEqual(rendered.options.map(l => [l.title, l.price]), [
    ['ENTRY', 100], ['TARGET', 120], ['STOP AI · 6%', 90], ['BREAKOUT <daily>', 112],
    ['SELL LMT', 110], ['SELL STOP', 95], ['BUY LMT', 85], ['BUY STOP', 105],
  ]);
  const byTitle = Object.fromEntries(rendered.options.map(l => [l.title, l]));
  for (const title of ['STOP AI · 6%', 'SELL STOP', 'BUY STOP']) {
    assert.deepEqual(referenceStyle(byTitle[title]), [chartTheme.stop, 3, 2]);
    for (const limit of ['SELL LMT', 'BUY LMT', 'BREAKOUT <daily>']) {
      assert.notEqual(byTitle[title].color, byTitle[limit].color);
      assert.notEqual(byTitle[title].lineStyle, byTitle[limit].lineStyle);
    }
  }
  assert.deepEqual(referenceStyle(byTitle.TARGET), [chartTheme.target, 0, 2]);
  assert.deepEqual(referenceStyle(byTitle.ENTRY), [chartTheme.entry, 2, 1]);
  assert.deepEqual(referenceStyle(byTitle['SELL LMT']), [chartTheme.text, 1, 1]);
  assert.deepEqual(JSON.parse(JSON.stringify(rendered.autoscale(() => ({priceRange: {minValue: 99, maxValue: 101}})))),
    {priceRange: {minValue: 85, maxValue: 120}});
  assertLegendMatches(rendered);
  assert.ok(!rendered.legend.includes('<daily>'), 'source labels stay escaped');
  assert.deepEqual(renderedReferences({kind: 'alpaca'}, {position: {sl: 75, stops: []}}).options, [], 'explicitly absent active protection stays absent');
  assert.deepEqual(referenceStyle(renderedReferences({kind: 'alpaca'}, {position: {sl: 75}}).options[0]), referenceStyle(byTitle['SELL STOP']));
});

test('Kalshi TP/SL share strategy protection styling and stay distinct from marks and limits on either side', () => {
  const ctx = {position: {side: 'no', avg_price: .6, mark: .65, tp: .8, sl: .4}, open: [{side: 'YES', price: .3}]};
  for (const side of ['no', 'yes']) {
    const rendered = renderedReferences({kind: 'kalshi'}, ctx, side);
    const convert = n => side === 'no' ? n : 1 - n;
    assert.deepEqual(rendered.options.map(l => [l.title, l.price]), [
      ['FILL', convert(.6)], ['MARK', convert(.65)], ['TP', convert(.8)], ['SL', convert(.4)], ['YES LMT', side === 'no' ? .7 : .3],
    ]);
    const byTitle = Object.fromEntries(rendered.options.map(l => [l.title, l]));
    assert.deepEqual(referenceStyle(byTitle.SL), [chartTheme.stop, 3, 2]);
    assert.deepEqual(referenceStyle(byTitle.TP), [chartTheme.target, 0, 2]);
    assert.notEqual(byTitle.TP.color, byTitle.MARK.color);
    assert.notEqual(byTitle.TP.lineStyle, byTitle.MARK.lineStyle);
    assert.notEqual(byTitle.SL.color, byTitle['YES LMT'].color);
    assert.notEqual(byTitle.SL.lineStyle, byTitle['YES LMT'].lineStyle);
    assertLegendMatches(rendered);
  }
  const signal = renderedReferences({kind: 'kalshi'}, {signal: {side: 'yes', price: .3}}, 'no');
  assert.deepEqual(signal.options.map(l => [l.title, l.price]), [['SIGNAL', .7]]);
  assert.deepEqual(referenceStyle(signal.options[0]), [chartTheme.text, 2, 1]);
  assertLegendMatches(signal);
});
