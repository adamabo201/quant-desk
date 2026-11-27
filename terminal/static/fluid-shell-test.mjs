import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
// Source-level guards for the fluid shell (issue #2142 a). The browser check is qa/staging/render.spec.js.
const css = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const theme = css('./theme.css');

test('type and spacing tokens are fluid clamp() values', () => {
  for (const t of ['--t-0', '--t-1', '--t-2', '--t-3', '--sp-4', '--sp-5', '--sp-6', '--sp-7', '--sp-8'])
    assert.match(theme, new RegExp(`${t}: clamp\\(`), `${t} is a clamp()`);
  assert.match(theme, /--fs-22: var\(--t-3\);/, 'the size aliases follow the scale');
});

test('body type is the 13 px token that grows to 15 px', () => {
  assert.match(theme, /--t-1: clamp\(13px, [^)]*, 15px\)/);
  assert.match(theme, /body\.v2 \{ font: var\(--t-1\)\/1\.5/);
});

test('no page, bar or footer is capped at a fixed 1440 or 1680 px', () => {
  for (const f of ['./theme.css', './v2.css', './style.css']) assert.doesNotMatch(css(f), /max-width:\s*(1440|1680)px/, f);
  assert.match(theme, /--page-max: 1920px/);
  assert.equal((theme.match(/max-width: var\(--page-max\)/g) || []).length, 3, 'context, page and footer share the column');
});

test('running text holds 80 characters and the stat strip adds columns', () => {
  assert.match(theme, /#page :is\(p, \.cap, \.answer-t, \.lines \.ev, \.mk-today-i\) \{ max-inline-size: 80ch; \}/);
  assert.match(theme, /\.v2 \.stat-strip \{ display: grid; grid-template-columns: repeat\(auto-fit, minmax\(var\(--cell-min\), 1fr\)\)/);
});

test('the shell respects safe areas, taps 44 px and the drawers go full screen below 1024 px', () => {
  assert.match(theme, /\.v2 \.v-head \{[^}]*env\(safe-area-inset-top\)/);
  assert.match(theme, /\.v2 :is\(\.nt-trigger, \.hb\) \{ min-height: var\(--tap\)/);
  assert.match(theme, /\(#cmd, \.mark\)::after/);
  assert.match(theme, /@media \(max-width: 1023px\) \{\s*\.v2 \.drawer-panel, \.v2 \.ev-panel \{ width: 100vw/);
  assert.match(theme, /#chart-close, #evidence-close\) \{ min-width: var\(--tap\); min-height: var\(--tap\)/);
  assert.match(theme, /\.v2 \.drawer-panel \{ width: min\(1180px, 92vw\)/);
});

test('touch sizes also apply at phone width, not only when the browser reports a coarse pointer (#2142)', () => {
  // A 375 px phone without a coarse-pointer match (and Playwright's emulation) kept 36 px answer pills: the size rules
  // matched only (hover: none) and (pointer: coarse). Only rules that hide keyboard hints may stay pointer-only.
  const pointerOnly = [...theme.matchAll(/^@media \(hover: none\) and \(pointer: coarse\) \{([^\n]*)/gm)].map(m => m[1]);
  for (const body of pointerOnly) assert.match(body, /^\s*\.v2 [^{]+\{ display: none; \} \}$/, `pointer-only rule sizes a control: ${body}`);
  assert.match(theme, /@media \(max-width: 767px\), \(hover: none\) and \(pointer: coarse\) \{ \.v2 \.pill \{ min-height: var\(--tap\); \} \}/);
});
