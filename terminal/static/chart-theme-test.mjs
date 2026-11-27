// One palette, both themes (#3490): v2.css paints no surface in a hard-coded colour, both chart modules draw from
// chart-theme.js, which reads theme.css's tokens, and the light theme's green and red are legible as text.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {chartTheme, tint, CHART_TOKENS, CHART_DARK} from './chart-theme.js';
import {researchChart, alphaChart, destroyCharts} from './v2-charts.js';
import {VENUES} from './v2-model.js';

const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const theme = read('./theme.css');
const tokens = block => Object.fromEntries([...block.matchAll(/(--[\w-]+):\s*([^;]+);/g)].map(m => [m[1], m[2].trim()]));
const dark = tokens(theme.slice(theme.indexOf(':root, body.v2, body.v2.workspace {'), theme.indexOf('/* Light theme')));
const light = tokens(theme.slice(theme.indexOf('html[data-theme="light"], html[data-theme="light"] body.v2'), theme.indexOf('color-scheme: light;')));
const resolve = (set, name) => { const v = set[name], ref = /^var\((--[\w-]+)\)$/.exec(v || ''); return ref ? resolve(set, ref[1]) : v; };

// WCAG 2.1 contrast ratio of two #rrggbb colours.
const luminance = hex => { const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(c => c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const contrast = (a, b) => { const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };

test('v2.css paints no background in a hard-coded colour: surfaces are theme tokens, so the light theme reaches them', () => {
  const found = [];
  for (const [, selector, body] of read('./v2.css').replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    for (const decl of body.split(';').map(d => d.trim())) if (/^background(-color)?\s*:.*#[0-9a-f]{3,8}\b/i.test(decl)) found.push(`${selector.trim()} { ${decl.replace(/\s+/g, '')} }`);
  }
  // The two that stay the same in both themes: the staging warning stripe (dark text on amber) and the white plate an issuer's logo is drawn for.
  assert.deepEqual(found, ['.staging-banner { background:#f5a524 }', '.asset-identity--issuer { background:#f1f1ed }']);
});

test('the light theme\'s --up and --down read as text on the light page: at least 4.5:1', () => {
  for (const name of ['--up', '--down']) {
    assert.match(light[name], /^#[0-9a-f]{6}$/, name);
    for (const surface of ['--bg', '--panel', '--panel-2']) {
      const ratio = contrast(light[name], light[surface].replace(/^#fff$/, '#ffffff'));
      assert.ok(ratio >= 4.5, `light ${name} ${light[name]} on ${surface} ${light[surface]} is ${ratio.toFixed(2)}:1`);
    }
  }
  assert.ok(contrast(dark['--up'], '#000000') >= 4.5 && contrast(dark['--down'], '#000000') >= 4.5, 'the dark pair on the true-black page');
});

test('charts.js and v2-charts.js hold no colour of their own: both import the one palette', () => {
  for (const f of ['./charts.js', './v2-charts.js']) {
    const src = read(f);
    assert.match(src, /^import \{chartTheme as \w+, tint\} from '\.\/chart-theme\.js';$/m, f);
    assert.deepEqual(src.match(/['"`]#[0-9a-f]{3,8}['"`]/gi) || [], [], `${f}: a hex colour literal`);
    assert.deepEqual(src.match(/\brgba?\(/g) || [], [], `${f}: an rgb() literal`);
  }
});

test('the palette is theme.css: every chart colour is a token, defined in the dark theme and overridden in the light one', () => {
  assert.deepEqual(Object.keys(chartTheme), Object.keys(CHART_TOKENS));
  for (const [key, name] of Object.entries(CHART_TOKENS)) {
    assert.equal(CHART_DARK[name], resolve(dark, name), `the no-page value of ${name} is theme.css's dark value`);
    assert.equal(chartTheme[key], resolve(dark, name), key);
    assert.ok(light[name] && light[name] !== dark[name], `the light theme sets its own ${name}`);
  }
  assert.equal(tint('#22ab94', 0.35), 'rgba(34, 171, 148, 0.35)');
  assert.equal(tint('#fff', 0.1), 'rgba(255, 255, 255, 0.1)');
  assert.equal(tint('rgb(8, 153, 129)', 0.16), 'rgba(8, 153, 129, 0.16)');
});

// A Lightweight Charts double that records each series' options.
function page(values) {
  const drawn = [];
  const series = opts => ({setData() {}, createPriceLine(line) { drawn.push({priceLine: line}); }, applyOptions() {}, opts});
  globalThis.LightweightCharts = {LineSeries: 'line', BaselineSeries: 'baseline',
    createChart: (el, options) => { drawn.push({chart: options}); return {addSeries: (kind, opts) => { drawn.push({kind, ...opts}); return series(opts); }, timeScale: () => ({fitContent() {}}), remove() {}}; }};
  globalThis.requestAnimationFrame = () => 0;
  globalThis.document = {documentElement: {}};
  globalThis.getComputedStyle = () => ({getPropertyValue: name => values[name] || ''});
  return {drawn, close() { destroyCharts(); for (const k of ['LightweightCharts', 'requestAnimationFrame', 'document', 'getComputedStyle']) delete globalThis[k]; }};
}

test('the holdout curve has its own token, not a venue\'s colour, and a chart drawn on a light page takes the light tokens', () => {
  const p = page(light);
  try {
    researchChart({}, {equity: [['2026-01-02', 1], ['2026-01-05', 1.1]], benchmark_equity: [['2026-01-02', 1], ['2026-01-05', 1.05]]});
    const [chart, holdout, bench] = p.drawn;
    assert.equal(holdout.color, light['--chart-holdout']);
    assert.equal(bench.color, light['--muted']);
    assert.equal(chart.chart.layout.textColor, light['--muted']);
    assert.equal(chart.chart.crosshair.vertLine.color, light['--chart-rule']);
    assert.equal(chart.chart.crosshair.horzLine.labelBackgroundColor, light['--line-2']);
    assert.ok(!Object.values(VENUES).some(v => v.color === holdout.color || v.color === dark['--chart-holdout']), 'no venue shares the holdout colour');
  } finally { p.close(); }
});

test('a P&L curve fills green above zero and red below in the theme\'s --up and --down', () => {
  const p = page(light);
  try {
    alphaChart({}, {forward: {series: [['2026-01-02T10:00:00Z', 1], ['2026-01-05T10:00:00Z', -1]]}});
    const s = p.drawn.find(d => d.kind === 'baseline');
    assert.equal(s.topLineColor, light['--up']);
    assert.equal(s.topFillColor1, tint(light['--up'], 0.16));
    assert.equal(s.bottomFillColor2, tint(light['--down'], 0.16));
  } finally { p.close(); }
});
