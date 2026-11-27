// Trader room v2 charts: line, baseline and genuine OHLC candlestick charts from TradingView Lightweight Charts (vendored, v5).
// Each venue keeps its colour (v2-model.js VENUES) and its code in the legend beside the chart, so identity never
// rests on colour alone. Price-axis badges are off: a last-value badge covers the axis tick labels next to it. Panes stack measures with different units; there is no dual axis.
import {tradeMarkers} from './charts.js';
import {chartTheme as INK, tint} from './chart-theme.js';
import {VENUES, PERPS, code, fillChartSeries, useFillChart, modelKillReference} from './v2-model.js';

const LWC = () => globalThis.LightweightCharts;
// Every colour is chart-theme.js's (the design tokens of theme.css, docs/product/ui-spec.md "Charts"), read when a chart is
// drawn so a theme change reaches it; a venue line keeps its venue's colour (v2-model.js VENUES).
const pnlFill = () => ({topFillColor1: tint(INK.up, 0.16), topFillColor2: tint(INK.up, 0.02), bottomFillColor1: tint(INK.down, 0.02), bottomFillColor2: tint(INK.down, 0.16)});
export const candleColors = () => ({up: INK.up, down: INK.down});
const live = [];

export const toTime = t => typeof t === 'number' ? t : Math.floor(Date.parse(t.length === 10 ? t + 'T00:00:00Z' : t) / 1000);
export function toData(points, scale = 1) {
  const out = [];
  for (const [t, v] of points || []) {
    const time = toTime(t);
    if (!Number.isFinite(time) || (out.length && time <= out[out.length - 1].time)) continue;
    if (v === null) { if (out.length) out.push({time}); continue; }  // whitespace: the line breaks here (an equity gap)
    if (typeof v === 'number' && Number.isFinite(v)) out.push({time, value: v * scale});
  }
  return out;
}

// A time-axis tick reads in the desk's clock (Israel, as every "as of" says IL) and in one style: a clock time inside a day, "Nov 12" at a day,
// "Nov" at a month, the year at a year. Lightweight Charts passes a bare "12" for a day tick otherwise, between clock times.
const IL = {timeZone: 'Asia/Jerusalem'};
export function tickLabel(time, type) {
  const d = new Date(time * 1000);
  if (type === 0) return d.toLocaleDateString('en-GB', {...IL, year: 'numeric'});
  if (type === 1) return d.toLocaleDateString('en-GB', {...IL, month: 'short'});
  if (type === 2) return d.toLocaleDateString('en-GB', {...IL, day: 'numeric', month: 'short'});
  return d.toLocaleTimeString('en-GB', {...IL, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
}
export const crosshairTime = time => new Date(time * 1000).toLocaleString('en-GB', {...IL, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});

function base(el, {timeVisible = true, format = v => v.toFixed(2)} = {}) {
  return LWC().createChart(el, {
    autoSize: true, handleScroll: false, handleScale: false,
    layout: {background: {type: 'solid', color: 'transparent'}, textColor: INK.text, fontSize: 12, fontFamily: '"Inter Desk", Inter, system-ui, sans-serif', attributionLogo: false,
      panes: {separatorColor: INK.border, separatorHoverColor: INK.border}},
    grid: {vertLines: {visible: false}, horzLines: {color: INK.grid}},
    rightPriceScale: {borderColor: INK.border, scaleMargins: {top: 0.12, bottom: 0.1}},
    timeScale: {borderColor: INK.border, timeVisible, secondsVisible: false, fixLeftEdge: true, fixRightEdge: true, ...(timeVisible ? {tickMarkFormatter: tickLabel} : {})},
    crosshair: {mode: 1, vertLine: {color: INK.rule, labelBackgroundColor: INK.label}, horzLine: {color: INK.rule, labelBackgroundColor: INK.label}},
    localization: {locale: 'en-US', priceFormatter: format, ...(timeVisible ? {timeFormatter: crosshairTime} : {})},
  });
}

function line(chart, data, {color, title = '', dashed = false, width = 2, pane = 0, format} = {}) {
  const s = chart.addSeries(LWC().LineSeries, {color, lineWidth: width, lineStyle: dashed ? 2 : 0, title, priceLineVisible: false, lastValueVisible: false,
    crosshairMarkerRadius: 3, ...(format ? {priceFormat: {type: 'custom', formatter: format, minMove: 0.0001}} : {})}, pane);
  s.setData(data);
  return s;
}
const zero = (series, label = '') => series.createPriceLine({price: 0, color: INK.rule, lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: label});
function modelKillLine(series, reference, cumulative = false) {
  if (reference.status !== 'available') return;
  const price=cumulative ? reference.cumulative : reference.level;
  series.createPriceLine({price,color:INK.down,lineWidth:1,lineStyle:2,axisLabelVisible:false,title:reference.label});
  // LWC price lines do not expand the axis on their own. Only the model pane owns this range.
  series.applyOptions({autoscaleInfoProvider: original => {
    const info=original();
    return info ? {...info,priceRange:{minValue:Math.min(info.priceRange.minValue,price),maxValue:Math.max(info.priceRange.maxValue,price)}}
      : {priceRange:{minValue:price,maxValue:price}};
  }});
}

function finish(chart, panes = null) {
  if (panes) chart.panes?.().forEach((p, i) => p.setStretchFactor?.(panes[i] ?? 1));
  chart.timeScale().fitContent();
  requestAnimationFrame(() => chart.timeScale().fitContent());
  live.push(chart);
}

export function destroyCharts() {
  while (live.length) { try { live.pop().remove(); } catch { /* already gone */ } }
}

// Cross-venue: the Coinbase mid, then each perp venue's mid minus it (bp) in a second pane.
export function crossChart(el, detail) {
  const chart = base(el, {format: v => Math.abs(v) >= 100 ? v.toLocaleString('en-US', {maximumFractionDigits: 2}) : v.toFixed(2)});
  line(chart, toData(detail.series?.ref), {color: INK.entry, title: 'CB', width: 2});
  let first = null;
  for (const v of PERPS) {
    const s = line(chart, toData(detail.series?.dev_bps?.[v]), {color: VENUES[v].color, title: code(v), width: 1.5, pane: 1, format: x => `${x.toFixed(1)} bp`});
    first = first || s;
  }
  if (first) zero(first);
  finish(chart, [3, 2]);
}
export function fundingChart(el, detail) {
  const chart = base(el, {format: v => `${v.toFixed(1)}%`});
  const funding = detail.funding7d || detail.series?.funding_ann;  // the 7D series (crossDetailOf)
  for (const v of PERPS) line(chart, toData(funding?.[v], 100), {color: VENUES[v].color, title: code(v), width: 1.5});
  finish(chart);
}
// Slippage against the mainnet mid, one line per venue (all in the same unit).
export function slipChart(el, venues) {
  const chart = base(el, {format: v => v.toFixed(1)});
  const series = venues.map(v => line(chart, toData(v.quality?.series), {color: VENUES[v.id]?.color || INK.entry, title: code(v.id), width: 1.5}));
  if (series[0]) zero(series[0]);
  finish(chart);
}
// An Alpaca sleeve's forward record (#124/#137): fill NAV (solid, cyan: our fills) and model NAV (dashed) as NAV
// levels, and model − fill in a second pane. A day the fill NAV could not be reconciled is a gap in both the fill line
// and the divergence (whitespace, never 0 and never the model value). Other alphas keep the forward P&L chart.
export function fillNavChart(el, alpha, desk = null, context = {}) {
  const s = fillChartSeries(alpha);
  const chart = base(el, {timeVisible: false, format: v => v.toFixed(3)});
  line(chart, toData(s.fill), {color: INK.fill, title: 'fill', width: 2});
  const model = line(chart, toData(s.model), {color: INK.entry, title: 'model', dashed: true, width: 1.5});
  modelKillLine(model,modelKillReference(alpha,desk,context));
  const d = line(chart, toData(s.divergence), {color: INK.text, title: 'model − fill', width: 1.5, pane: 1, format: x => x.toFixed(4)});
  zero(d);
  finish(chart, [3, 2]);
}

// The strategy sheet's backtest chart (#3686): the actual value's return since its record began (a day that could not be
// reconciled is a gap), and at its last day two dots, the 5th percentile and the median of the holdout's windows of the same length
// (`backtest.range`, served). The band over time waits for a served envelope.
export function rangeChart(el, alpha) {
  const ff = alpha.forward_fill, range = alpha.backtest?.range, pct = v => `${(v * 100).toFixed(1)}%`;
  const chart = base(el, {timeVisible: false, format: pct});
  const fill = line(chart, toData(ff.series), {color: INK.fill, title: 'actual', width: 2});
  zero(fill);
  const last = [...(ff.series || [])].reverse().find(p => p[1] !== null)?.[0];
  if (last && range && Number.isFinite(range.p5) && Number.isFinite(range.p50)) {
    for (const [value, title] of [[range.p5, '5th percentile'], [range.p50, 'median']]) {
      chart.addSeries(LWC().LineSeries, {color: INK.holdout, lineVisible: false, pointMarkersVisible: true, pointMarkersRadius: 4, title, priceLineVisible: false, lastValueVisible: false}).setData([{time: toTime(last), value}]);
    }
  }
  finish(chart);
}

// Forward cumulative P&L (green above zero, red below) with the backtest's expected path dashed.
export function alphaChart(el, alpha, desk = null, context = {}) {
  if (useFillChart(alpha)) return fillNavChart(el, alpha, desk, context);
  const chart = base(el, {format: alpha.forward?.unit === 'return' ? v => `${(v * 100).toFixed(1)}%` : v => v.toFixed(2)});
  const s = chart.addSeries(LWC().BaselineSeries, {baseValue: {type: 'price', price: 0}, lineWidth: 2, topLineColor: INK.up, bottomLineColor: INK.down,
    ...pnlFill(),
    priceLineVisible: false, lastValueVisible: false, title: 'forward'});
  s.setData(toData(alpha.forward?.series));
  zero(s);
  modelKillLine(s,modelKillReference(alpha,desk,context),true);
  if (alpha.backtest?.expected) line(chart, toData(alpha.backtest.expected), {color: INK.entry, dashed: true, width: 1, title: 'expected'});
  finish(chart);
}
export function researchChart(el, curves) {
  const chart = base(el, {timeVisible: false, format: v => v.toFixed(2)});
  line(chart, toData(curves.equity), {color: INK.holdout, title: 'holdout', width: 2});
  line(chart, toData(curves.benchmark_equity), {color: INK.text, title: 'bench', dashed: true, width: 1});
  finish(chart);
}
// A real account's equity, from its own start value (the drawdown pane comes with the v1 equity chart).
// The daily ranges (month, three months, all time and the total) draw one bar a day with a date axis; a deposit, reset or
// step the server marked (`markers`, #2982) is a circle on its day, never part of the change.
const DAILY = new Set(['1M', '3M', 'ALL']);
export function equityChart(el, eq) {
  const daily = DAILY.has(eq.range);
  const chart = base(el, {timeVisible: !daily, format: v => Math.abs(v) >= 1000 ? `$${Math.round(v).toLocaleString('en-US')}` : `$${v.toFixed(2)}`});
  const b = (daily ? null : eq.base_value) ?? eq.points?.[0]?.[1] ?? 0;
  const s = chart.addSeries(LWC().BaselineSeries, {baseValue: {type: 'price', price: b}, lineWidth: 2, topLineColor: INK.up, bottomLineColor: INK.down,
    ...pnlFill(),
    priceLineVisible: false, lastValueVisible: false});
  s.setData(toData(eq.points));
  s.createPriceLine({price: b, color: INK.rule, lineWidth: 1, lineStyle: 2, axisLabelVisible: false,
    title: daily ? 'first day' : eq.venue && eq.venue !== 'alpaca' ? 'day start' : 'prior close'});
  const marks = (eq.markers || []).map(m => ({time: m.at, position: 'inBar', color: INK.entry, shape: 'circle', size: 1,
    text: `${m.kind === 'cashflow' ? 'deposit' : 'step'} ${m.amount > 0 ? '+' : '−'}$${Math.abs(Math.round(m.amount)).toLocaleString('en-US')}`}));
  if (marks.length) {
    try { if (LWC().createSeriesMarkers) LWC().createSeriesMarkers(s, marks); else s.setMarkers?.(marks); } catch (e) { console.error(e); }
  }
  finish(chart);
}
export const chartsReady = () => !!LWC();

// Buy/sell markers from the bot's paper fills; no fills or no marker API means a plain chart.
function paperFillMarkers(series, layer) {
  if (!layer?.fills?.length) return;
  try {
    const markers = tradeMarkers(layer.fills, layer.times, {labelExits: false, interval: layer.interval, collapse: true});
    if (!markers.length) return;
    if (LWC().createSeriesMarkers) LWC().createSeriesMarkers(series, markers);
    else series.setMarkers?.(markers);
  } catch (e) { console.error(e); }
}

export function marketPriceChart(el, points, title = 'USD mid', fillLayer = null) {
  const chart = base(el, {format: v => v.toLocaleString('en-US', {maximumFractionDigits: 2})});
  paperFillMarkers(line(chart, toData(points), {color: INK.entry, title, width: 2}), fillLayer);
  finish(chart);
}

export function marketCandleChart(el, bars, fillLayer = null) {
  const chart = base(el, {format: v => v.toLocaleString('en-US', {maximumFractionDigits: 6})});
  const series = chart.addSeries(LWC().CandlestickSeries, {
    upColor: INK.up, downColor: INK.down, borderVisible: false, wickUpColor: INK.up, wickDownColor: INK.down,
    priceLineVisible: false, lastValueVisible: false,
  });
  series.setData(bars);
  paperFillMarkers(series, fillLayer);
  finish(chart);
}
