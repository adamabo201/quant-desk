// The one chart palette (docs/product/ui-spec.md "Charts"). charts.js and v2-charts.js take every series, axis and
// crosshair colour from here, and each is a design token of theme.css read when a chart is drawn, so a chart follows
// the dark or the light theme. Green and red are for price change and P&L only; amber for stops, cyan for targets and
// our own fills, violet for models, blue for a holdout curve; grey ink for everything else.
export const CHART_TOKENS = {text: '--muted', ink: '--text', entry: '--text-2', grid: '--chart-grid', border: '--line-2', rule: '--chart-rule', label: '--line-2',
  pane: '--panel-2', up: '--up', down: '--down', stop: '--amber', target: '--cyan', fill: '--cyan', model: '--chart-model', holdout: '--chart-holdout'};
// Where there is no page (the node tests) a chart takes the dark theme's values; chart-theme-test.mjs holds each to theme.css.
export const CHART_DARK = {'--muted': '#8e95a1', '--text': '#eceef1', '--text-2': '#b9bfc8', '--chart-grid': 'rgba(255, 255, 255, .045)', '--line-2': '#2c3036',
  '--chart-rule': '#5d6470', '--panel-2': '#131417', '--up': '#22ab94', '--down': '#f7525f', '--amber': '#e9a23b', '--cyan': '#6ea8fe', '--chart-model': '#b49cff',
  '--chart-holdout': '#4c8ff0'};
const read = name => (globalThis.document ? globalThis.getComputedStyle(globalThis.document.documentElement).getPropertyValue(name).trim() : '') || CHART_DARK[name];
export const chartTheme = Object.defineProperties({}, Object.fromEntries(Object.entries(CHART_TOKENS).map(([key, name]) => [key, {enumerable: true, get: () => read(name)}])));

// A palette colour at an opacity (volume at 35%, the fill under a line), in the rgba() form Lightweight Charts parses.
export function tint(color, opacity) {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color)?.[1];
  const rgb = hex ? (hex.length === 3 ? [...hex].map(c => c + c) : hex.match(/../g)).map(c => parseInt(c, 16)) : (color.match(/[\d.]+/g) || []).slice(0, 3).map(Number);
  return `rgba(${rgb.join(', ')}, ${opacity})`;
}
