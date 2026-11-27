// System page (C8 of #1648): the freshness table is worst first, says "All N jobs and M sources on time" when nothing
// is late, and the decision log hides minor rows and collapses identical repeats.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as V from './v2-views.js';

const now = Date.parse('2026-11-01T12:00:00Z');
const ago = s => new Date(now - s * 1000).toISOString();
const job = (name, over = {}) => ({name, job: name.toLowerCase(), cadence: 'every 1 min', cadenceS: 60, status: 'fresh', updatedAt: ago(20), ...over});

test('freshness rows are worst first: failing, then late, then on time', () => {
  const rows = M.freshnessRows({sources: [
    job('Fine'), job('Slow', {updatedAt: ago(200)}), job('Broken', {status: 'error', error: 'x', errorClass: {class: 'TimeoutError', kind: 'timeout'}}),
    job('Gone', {status: 'stale', updatedAt: ago(900)}), {name: 'FRED DGS10', status: 'fallback', ageDays: 5, updatedAt: '2026-10-27'},
  ]}, now);
  assert.deepEqual(rows.map(r => r.name), ['Broken', 'Gone', 'FRED DGS10', 'Slow', 'Fine']);
  assert.deepEqual(rows.map(r => r.tone), ['bad', 'bad', 'warn', 'warn', 'ok']);
  assert.equal(rows[0].reason, 'Last run failed: TimeoutError, timeout');
  assert.match(rows[1].reason, /^No run for 15m, expected every/);
  assert.equal(rows[2].reason, 'Live fetch failed; serving a snapshot 5 days old');
  assert.match(rows[3].reason, /^Late by 2m$/);
  assert.equal(rows[4].reason, '');
});

test('a conditional job is never late on cadence alone, and a run inside 1.5 cadences is on time', () => {
  const rows = M.freshnessRows({sources: [job('Fast', {conditional: true, updatedAt: ago(170)}), job('Near', {updatedAt: ago(80)})]}, now);
  assert.deepEqual(rows.map(r => r.tone), ['ok', 'ok']);
});

test('all on time reads as one line with job and source counts; any late row removes it', () => {
  const ok = [job('A'), job('B'), {name: 'Leaderboard', status: 'manual', updatedAt: ago(3600), cadence: 'when research runs'}];
  assert.equal(M.onTimeText(M.freshnessRows({sources: ok}, now)), 'All 2 jobs and 1 source on time');
  assert.equal(M.onTimeText(M.freshnessRows({sources: [job('Z', {updatedAt: ago(500)}), ...ok]}, now)), null);
  const html = V.systemPage({sources: ok}, now);
  assert.match(html, /<p class="fresh-ok">All 2 jobs and 1 source on time<\/p>/);
  const late = V.systemPage({sources: [job('Z', {updatedAt: ago(500)}), ...ok]}, now);
  assert.doesNotMatch(late, /fresh-ok/);
  // #2606: with price feeds served the line is one sentence, never "on time 8 price feeds quoting." run together.
  const feeds = V.systemPage({sources: ok, marketdata: {health: []}}, now);
  assert.match(feeds, /<p class="fresh-ok">All 2 jobs and 1 source on time; 0 price feeds quoting\.<\/p>/);
  assert.match(late, /<span class="warn"[^>]*>Late by 7m<\/span>/);
  assert.match(late, /Not classified<\/span> <span>1 needs attention<\/span>/, 'a job with no served critical flag is never shown as trading-critical');
});

const line = (kind, at, text, over = {}) => ({kind, text, detail: '', meta: {as_of: at, source: 's', status: 'ok'}, ...over});
const journal = entries => ({sources: [], marketdata: {health: []}, journal: {meta: {status: 'ok'}, parts: {}, entries}});

test('materiality: decisions, kills, failed records and the newest release stay; rules and older releases are minor', () => {
  const lines = M.journalLines(journal([
    line('kill', '2026-10-30', 'Kill A'), line('decision', '2026-10-29', 'Decide B'), line('release', '2026-10-28T10:00:00Z', 'R2'),
    line('release', '2026-10-27T10:00:00Z', 'R1'), line('rule', '2026-10-26', 'C capped at 10%'),
    line('rule', null, 'D capped', {meta: {as_of: null, status: 'missing', reason: 'no date'}}),
  ])).lines;
  const {material, minor} = M.journalSplit(lines);
  assert.deepEqual(material.map(l => l.text), ['Kill A', 'Decide B', 'R2', 'D capped']);
  assert.deepEqual(minor.map(l => l.text), ['R1', 'C capped at 10%']);
  assert.equal(M.journalSplit([{kind: 'rebalance', text: 'x', delta: 0.4}, {kind: 'rebalance', text: 'y', delta: -3}]).material.map(l => l.text).join(), 'y');
});

test('identical repeats collapse into one line with a count; the panel hides minor rows behind one disclosure', () => {
  const entries = [line('decision', '2026-10-30', 'Same'), line('decision', '2026-10-29', 'Same'), line('decision', '2026-10-28', 'Same'),
    line('release', '2026-10-27T10:00:00Z', 'R2'), line('release', '2026-10-26T10:00:00Z', 'R1')];
  const {material, minor} = M.journalSplit(M.journalLines(journal(entries)).lines);
  assert.equal(material.length, 2); assert.equal(material[0].count, 3); assert.equal(minor.length, 1);
  const html = V.journalPanel(journal(entries));
  assert.match(html, /<b class="st" title="Seen 3 times since [^"]+">×3<\/b>/);
  assert.match(html, /<summary class="muted">1 minor hidden — show<\/summary>/);
  assert.equal((html.split('<details')[0].match(/>Same</g) || []).length, 1);
});

test('the Jobs on time figure names how many late jobs are trading-critical, from the served flag (#3612)', () => {
  const late = (name, critical) => job(name, {critical, status: 'stale', updatedAt: ago(7200)});
  const cell = V.systemPage({at: new Date(now - 30e3).toISOString(), sources: [late('Trader', true), late('Backup', false), job('Account', {critical: true})]}, now)
    .match(/data-stat="jobs"[\s\S]*?<dd class="stat-b">([^<]*)</)[1];
  assert.equal(cell, '2 need attention, 1 trading-critical');
});
