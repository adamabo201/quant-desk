// The asset drawer (Desk > a position): what the owner saw on 2026-11-12 (#2355), pinned so it cannot come back.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {chartFactsMarkup, exitTitle, chartPlanContext} from './charts.js';
import {whatIsHtml} from './subject.js';

const css = name => readFileSync(new URL(name, import.meta.url), 'utf8');
const rule = (sheet, selector) => {
  const at = sheet.indexOf(selector + ' {');
  assert.ok(at >= 0, `${selector} rule exists`);
  return sheet.slice(at, sheet.indexOf('}', at));
};

test('the drawer panel and its chart area are opaque in every state, so the page behind never shows through', () => {
  const panel = rule(css('style.css'), '.drawer-panel');
  assert.doesNotMatch(panel, /opacity/, 'a panel mid-fade is half transparent and shows the Desk blotter through the chart');
  assert.match(panel, /background: var\(--bg/);
  assert.match(rule(css('style.css'), '.drawer.open .drawer-panel'), /transform: none/);
  assert.match(rule(css('style.css'), '.drawer-chart-wrap'), /background: var\(--bg\)/);
  assert.match(css('theme.css'), /\.v2 \.drawer-panel \{ background: var\(--bg\)/);
});

test('the chart line key wraps on every width; it is never a hidden scroll row', () => {
  const theme = css('theme.css');
  assert.doesNotMatch(theme, /\.chart-lines\s*\{[^}]*(nowrap|overflow-x)/);
  assert.match(rule(theme, '.v2 .chart-lines'), /min-width: 0/);
});

test('exit line: the trend sell level in plain words, with the right figure', () => {
  assert.equal(exitTitle(748.2431, 733.2782, 150), 'Sell level · 2% below 150d avg');
  assert.equal(exitTitle(90, 88, 150), 'Sell level · 2.2% below 150d avg');
  assert.equal(exitTitle(100, 100, 150), 'Sell level · at 150d avg');
  assert.equal(exitTitle(null, 88, 150), 'Sell level');
  const desk = {plan: {ok_at: '2026-11-12T08:00:00Z', value: {session_at: '2026-11-12T10:00:00-05:00', bar: {complete: true}, orders: [],
    sleeves: {'etf-sma-trend': {explain: {SPY: {sma: 748.2431, sma_window: 150, exit_below: 733.2782}}}}}}};
  const ctx = chartPlanContext(desk, {kind: 'alpaca', symbol: 'SPY', cls: 'us_equity'}, ['etf-sma-trend']);
  assert.equal(ctx.rules[1].price, 733.2782);
  assert.doesNotMatch(JSON.stringify(ctx.rules), /EXIT|rebalance/);
});

test('"What is this" is one column in the body face, not bold mono figures in a narrow grid', () => {
  const theme = css('theme.css');
  assert.match(rule(theme, '.v2 .what-is .facts'), /grid-template-columns: minmax\(0, 1fr\)/);
  assert.match(rule(theme, '.v2 .what-is dd'), /font: 400 var\(--fs-13\)[^;]*var\(--sans\)/);
  assert.match(rule(theme, '.v2 .what-is .what-def'), /var\(--fs-13\)/, 'no oversized title');
  const html = whatIsHtml({kind: 'asset', title: 'SPY', definition: 'SPDR S&P 500 ETF Trust (SPY): a US-listed fund.', basedOn: 'Held by ETF SMA trend: trades ETFs above their long moving average.', file: null, verdict: null});
  assert.match(html, /<dt>Based on<\/dt><dd>Held by ETF SMA trend/);
});

test('the side panel does not repeat the strip and names no ATR: the Entry and Last Mark boxes are gone, the stop carries its distance', () => {
  const html = chartFactsMarkup({kind: 'alpaca', symbol: 'SPY'}, {position: {symbol: 'SPY', qty: '20', side: 'long', avg_entry_price: 760.58, current_price: 750,
    stops: [{sleeve: 'ai-ideas', level: 712.5, stop_pct: 5, trigger: 'trader_pass'}], owners: ['ai-ideas']}});
  assert.doesNotMatch(html, /ATR Stop|Last Mark|journey-risk-corridor/);
  assert.match(html, /STOP AI · 5%.*712\.50.*−5\.0% from last/s);
});
