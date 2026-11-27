// One formatter per job: units.js owns esc, num, pct and ago/age; no other module defines its own copy.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import * as U from './units.js';
import * as M from './v2-model.js';

const sources = readdirSync(new URL('.', import.meta.url)).filter(f => f.endsWith('.js') && f !== 'units.js');
const DEFINES = /^(?:export\s+)?(?:async\s+)?(?:function|const|let)\s+(esc|escape|num|pct|ago|age)\b/m;

test('no page module defines its own esc, num, pct, ago or age', () => {
  const own = sources.filter(f => DEFINES.test(readFileSync(new URL(`./${f}`, import.meta.url), 'utf8')) && !/^v2-(model|ui)\.js$/.test(f));
  assert.deepEqual(own, []);
  // The two barrels that re-export them do so as one-line aliases of units.js, never a second implementation.
  assert.match(readFileSync(new URL('./v2-model.js', import.meta.url), 'utf8'), /export const pct = .*percentage|export const num = \(v, dp = 2\) => U\.num/);
});

test('ago says "5m ago" from both callers, age the bare "5m", and a minute of clock skew never reads as the future', () => {
  const now = Date.parse('2026-11-02T10:00:00Z'), at = '2026-11-02T09:55:00Z';
  assert.equal(U.ago(at, now), '5m ago');
  assert.equal(M.ago(at, now), '5m ago');
  assert.equal(U.age(at, now), '5m');
  assert.equal(M.age(at, now), '5m');
  assert.equal(U.ago('2026-11-02T10:00:20Z', now), '0s ago');
  assert.equal(U.ago('2026-11-02T13:00:00Z', now), 'in 3h 0m');
  assert.equal(U.ago('nope', now), '—');
  assert.equal(M.age('nope', now), '—');
});

test('one esc escapes text, attributes and backticks', () => {
  assert.equal(U.esc(`<a href="x" t='y'>\`&`), '&lt;a href=&quot;x&quot; t=&#39;y&#39;&gt;&#96;&amp;');
  assert.equal(U.esc(null), '');
  assert.equal(M.esc, U.esc);
});
