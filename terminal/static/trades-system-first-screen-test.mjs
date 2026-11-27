// Trades and System first screens on design system v3 (phase 2 of #2006, docs/product/ui-spec.md "Trades" and "System"):
// an answer, a five-figure strip and blotter-style panels with their command codes, from real fields only.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import {NOW, budgetOf, fullDesk, fullData, emptyDesk, emptyData, visibleHtml, visibleWords, fullFills, fullSystem, fullErrors} from './desk-budget-fixture.mjs';

const now = Date.parse(NOW);
M.setNow(() => now);
const labels = html => [...html.matchAll(/<dt>([^<]+)<\/dt>/g)].map(m => m[1]);
const stripOf = html => html.match(/<dl class="stat-strip"[\s\S]*?<\/dl>/)[0];
const trades = (desk, fills) => V.executionPage(desk, fills, {open: null});
const system = (sys, desk, data) => V.systemPage(sys, now, M.recentErrors([fullErrors()], now), {desk, homes: DV.systemHomes(desk, data)});

test('Trades opens with an answer, then five figures, then one TRD blotter', () => {
  const desk = fullDesk(), html = trades(desk, fullFills());
  assert.match(html, /^<section class="answer"/);
  assert.match(html, /<span class="answer-t">Next [^<]*planned[^<]*\.<\/span>/, 'what is planned next, not the missing outcome');
  assert.doesNotMatch(html, /<span class="answer-t">[^<]*outcome unknown/, 'a missing outcome stays in the hover (#2606)');
  assert.deepEqual(labels(stripOf(html)), ['Orders working', 'Fills today', 'Fill rate', 'Slippage vs mid', 'Fees today']);
  assert.ok(html.indexOf('class="answer"') < html.indexOf('class="stat-strip"') && html.indexOf('class="stat-strip"') < html.indexOf('id="orders"'));
  assert.match(html, /<span class="v-mn"[^>]*>TRD<\/span><h2>Orders and fills/);
  assert.equal((html.match(/<h2>/g) || []).length, 1, 'orders, fills and activity are one panel');
  assert.doesNotMatch(html, /page-answer/);
  assert.ok(visibleWords(html).length <= 350, 'first-screen word budget');
});

test('Trades figures use served fields only; a figure without a source is a dash with its reason', () => {
  const desk = emptyDesk(), html = trades(desk, null);
  const strip = stripOf(html);
  assert.match(strip, /data-stat="fills-today"[^>]*data-tip="[^"]*fills not served/);
  assert.match(strip, /data-stat="fill-rate"[^>]*data-tip="[^"]*no orders sent/);
  assert.match(strip, /data-stat="slippage"[^>]*data-tip="[^"]*fill quality not served/);
  assert.doesNotMatch(strip, /NaN|undefined/);
});

test('Trades blotter shows the New York time under the Israel time and colours the side', () => {
  const html = trades(fullDesk(), fullFills());
  assert.match(html, /<small class="trd-et">\d\d:\d\d ET<\/small>/);
  assert.match(html, /class="side (long|short)"/);
});

test('Costs segment opens with its own answer, not the Today headline, and carries the COST code', () => {
  const html = V.executionPage(fullDesk(), fullFills(), {open: null, segment: 'costs'});
  assert.match(html, /^<section class="answer"/);
  assert.match(html, /class="answer-t">(Fills cost a median|No fill has a recorded mid yet)/);
  assert.doesNotMatch(html, /Last US session|planned\./);
  assert.match(html, />COST<\/span>/);
});

test('System opens with one plain sentence, five figures, Watching and Errors; Venues sit in a fold', () => {
  const desk = fullDesk(), html = system(fullSystem(), desk, fullData());
  assert.match(html, /^<section class="answer"/);
  assert.match(html, /<span class="answer-t">Running, but 2 jobs are failing, 7 error kinds unreviewed\. The desk retries on its own; nothing needs you\.<\/span>/);
  assert.deepEqual(labels(stripOf(html)), ['Jobs on time', 'Errors, 24 h', 'Venues connected', 'Books match broker', 'Bot last seen']);
  assert.match(html, /<span class="v-mn"[^>]*>JOB<\/span><h2>Watching/);
  assert.match(html, /<span class="v-mn"[^>]*>SYS<\/span><h2>Errors/);
  assert.match(html, /<details class="pg-fold"[^>]*data-session-disclosure="system-venues"[^>]*><summary><span class="pg-fold-t">Venues<\/span>/);
  assert.doesNotMatch(visibleHtml(html), /class="pt pt-/, 'the worst row is named once, in the Watching table, not again as a takeaway');
  assert.equal((visibleHtml(html).match(/Desk analyst/g) || []).length, 1, 'one mention of the failing routine on the first screen');
  assert.doesNotMatch(html, /page-answer/);
  assert.ok(visibleWords(html).length <= budgetOf('system').words, 'first-screen word budget');
});

const job = (name, over = {}) => ({name, job: name.toLowerCase(), cadence: 'every 1 min', cadenceS: 60, status: 'fresh', updatedAt: new Date(now - 20e3).toISOString(), ...over});
const venue = (id, over = {}) => ({id, name: id[0].toUpperCase() + id.slice(1), env: 'demo', role: 'execute', connected: true, keys: true, readiness: {stage: 'demo'}, ...over});
const deskWith = (venues, beatAgoS = 20) => ({...emptyDesk(), venues, bot: {heartbeat: new Date(now - beatAgoS * 1000).toISOString()}});
const at = () => new Date(now - 30e3).toISOString();
const err = (message, n = 1) => Array.from({length: n}, (_, i) => ({id: `${message}${i}`, kind: 'error', at: new Date(now - (i + 1) * 60e3).toISOString(), message}));

test('System healthy: "Healthy and trading", the owner is not needed, and the first line says so', () => {
  const html = V.systemPage({at: at(), sources: [job('trader'), job('account')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('alpaca')])});
  assert.match(html, /<span class="answer-t">Healthy and trading\. All 2 jobs are on time and nothing needs you\.<\/span>/);
  assert.match(html, /<p class="fresh-ok">All 2 jobs on time<\/p>/);
});

test('System with a missing source is a dash with the reason; errors still loading say so', () => {
  const html = V.systemPage({at: at(), sources: [job('A'), job('B')]}, now, M.recentErrors([[]], now));
  assert.match(html, /<span class="answer-t">Healthy\. All 2 jobs are on time and nothing needs you\.<\/span>/, 'no heartbeat: never claims trading');
  const strip = stripOf(html);
  assert.match(strip, /data-stat="venues"[^>]*data-tip="[^"]*venues not served/);
  assert.match(strip, /data-stat="heartbeat"[^>]*data-tip="[^"]*no bot heartbeat/);
  assert.match(strip, /data-stat="recon"[^>]*data-tip="[^"]*no reconciliation/);
  assert.match(V.systemPage({sources: [job('A')]}, now, null), /errors are still loading/);
});

test('System counts venue timeouts from /api/system venues and says the desk retries; nothing needs the owner', () => {
  const reads = (over = {}) => ({requests_1h: 60, errors_1h: 0, timeouts_1h: 0, requests_24h: 1440, errors_24h: 0, timeouts_24h: 0, p50_ms: 420, p95_ms: 1800, last_ok_at: at(), last_error_class: null, basis: 'job', as_of: at(), ...over});
  const venues = {kalshi: reads({errors_24h: 14, timeouts_24h: 12, last_error_class: 'TimeoutError'}), okx: reads({errors_24h: 2}), alpaca: reads()};
  const html = V.systemPage({at: at(), sources: [job('trader')], venues}, now, M.recentErrors([[]], now), {desk: deskWith([venue('kalshi'), venue('okx'), venue('alpaca', {env: 'paper'})])});
  assert.match(html, /<span class="answer-t">Trading, but Kalshi timed out 12 times\. The desk retries on its own; nothing needs you\.<\/span>/);
  const kalshi = html.match(/<tr class="row" ><td class="p1 c-name"><i class="vc[^>]*>KAL<\/i>[\s\S]*?<\/tr>/)[0];
  assert.match(kalshi, /<td class="p1 n"><span class="warn">12<\/span><\/td>/, 'timeouts, counted');
  assert.match(kalshi, /<span class="warn">2<\/span>/, 'the other errors');
  assert.match(kalshi, /420 ms <small class="muted-2">p95 1\.8 s<\/small>/, 'the last hour\'s read time');
  assert.match(kalshi, /Slow to answer\. Each run tries again; nothing needs you\./);
  assert.match(html, /Timeouts and errors count the last 24 hours of reads \(one read is one scheduled run of the venue&#39;s job\)/);
  assert.match(html, /<span class="pg-fold-n">3 of 3 connected · 12 timeouts<\/span>/);
  // Not served (an older build): a dash with the reason, never a 0 that reads as healthy.
  const unserved = V.systemPage({at: at(), sources: [job('trader')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('kalshi')])});
  const row = unserved.match(/<tr class="row" ><td class="p1 c-name"><i class="vc[^>]*>KAL<\/i>[\s\S]*?<\/tr>/)[0];
  assert.doesNotMatch(row, />0<\/td>/);
  assert.match(unserved, /Read counts and times are not in this read of \/api\/system/);
  assert.deepEqual(M.venueReads({venues: {}}, 'alpaca'), {served: true, reads: 0, errors: 0, timeouts: 0, p50: null, p95: null, basis: null, asOf: null});
  assert.equal(M.venueReads({venues: {error: 'x'}}, 'alpaca').errors, null);
});

test('System says "Needs you" only for a credential: a rejected key, no keys or a disconnected account', () => {
  const rejected = {name: 'Kalshi demo account (x)', job: 'kalshi', cadence: 'every 1 min', cadenceS: 60, status: 'error', error: 'HTTP Error 401: Unauthorized', errorClass: {class: 'HTTPError', kind: 'http_401'}, updatedAt: at()};
  const html = V.systemPage({at: at(), sources: [rejected, job('trader')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('kalshi')])});
  assert.match(html, /<span class="answer-t">Needs you: Kalshi demo account needs a new key\.<\/span>/);
  assert.match(html, /<b class="st st-bad">Needs you<\/b> <span class="down"/);
  const keys = V.systemPage({at: at(), sources: [job('trader')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('bybit', {keys: false})])});
  assert.match(keys, /<span class="answer-t">Needs you: Bybit has no keys\.<\/span>/);
  const timeout = {...rejected, error: 'timed out', errorClass: {class: 'TimeoutError', kind: 'timeout'}};
  assert.doesNotMatch(V.systemPage({at: at(), sources: [timeout]}, now, M.recentErrors([[]], now)), /Needs you:|st-bad">Needs you/);
});

test('System: a silent bot is said first; a restart shows the live commit and when it started', () => {
  const silent = V.systemPage({at: at(), sources: [job('trader')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('alpaca')], 900)});
  assert.match(silent, /<span class="answer-t">The bot has not checked in for 15m, so it may not be trading\.<\/span>/);
  const html = V.systemPage({at: at(), sources: [job('trader')], resources: {uptime_hours: 5.5, rss_mb: 410, peak_rss_mb: 620, cpu_share: 0.12, disk: {used_pct: 41, free_mb: 20480}}},
    now, M.recentErrors([[]], now), {health: {source: 'abc1234', env: 'prod'}});
  const machine = html.match(/id="machine"[\s\S]*?<\/ul>/)[0];
  assert.match(machine, /commit\/abc1234" target="_blank" rel="noopener"><code>abc1234<\/code><\/a> <small class="muted-2">prod environment<\/small>/);
  assert.match(machine, /5\.5 h ago/);
  assert.match(machine, /410 MB now in the process that answers <small class="muted-2">peak 620 MB/);
  assert.match(machine, /12% of one core/);
  assert.match(machine, /Process mode<\/span><span class="legs"><span class="muted-2">unknown<\/span>/);
  assert.doesNotMatch(machine, /one process/i, 'no claim the page cannot back');
  const proc = {mode: 'split', answering: 'web', restarts: 2, last_exit_code: -9, last_restart_at: at(), error: null, as_of: at()};
  const split = V.systemPage({at: at(), sources: [job('trader')], resources: {process: proc}}, now, M.recentErrors([[]], now)).match(/id="machine"[\s\S]*?<\/ul>/)[0];
  assert.match(split, /Process mode<\/span><span class="legs">Trader and web run apart <small class="muted-2">web restarted 2 times since the supervisor started, last .* \(exit -9\)/);
  const withTrader = V.systemPage({at: at(), sources: [job('trader')], resources: {rss_mb: 300, process: {...proc, trader: {rss_mb: 512, peak_rss_mb: 700, as_of: at()}}}}, now, M.recentErrors([[]], now));
  assert.match(withTrader, /Trader memory<\/span><span class="legs">512 MB in the trader process <small class="muted-2">peak 700 MB/);
  assert.doesNotMatch(split, /Trader memory/, 'no line before the trader published its memory');
  const torn = V.systemPage({at: at(), sources: [job('trader')], resources: {process: {...proc, restarts: null, error: 'no supervisor record'}}}, now, M.recentErrors([[]], now));
  assert.match(torn, /restart count not read: no supervisor record/);
  const single = V.systemPage({at: at(), sources: [job('trader')]}, now, M.recentErrors([[]], now), {health: {source: 'abc1234', process: 'single'}});
  assert.match(single, /Process mode<\/span><span class="legs">One process runs trader and web<\/span>/);
  assert.match(html, /<span class="pg-fold-n">commit abc1234<\/span>/);
});

const heads = html => [...html.matchAll(/<tr class="grp-h"><th[^>]*>(?:<span[^>]*>)?([^<]+)(?:<\/span>)? <span>([^<]*)<\/span>/g)].map(m => [m[1], m[2]]);
test('System splits the jobs on the served critical flag: trading-critical first, a row without the flag is never critical (#3612)', () => {
  const late = {status: 'stale', updatedAt: new Date(now - 3 * 3600e3).toISOString()};
  const html = V.systemPage({at: at(), sources: [job('trader', {critical: true, ...late}), job('account', {critical: true}), job('marketdata', {critical: false}), job('brief', {critical: false}), job('mystery')]}, now, M.recentErrors([[]], now));
  const off = html.match(/id="freshness"[\s\S]*?<\/table>/)[0], on = html.match(/id="freshness-ok"[\s\S]*?<\/table>/)[0];
  assert.deepEqual(heads(off), [['Trading-critical', '1 needs attention'], ['Recorders and support', 'ok'], ['Not classified', 'ok']]);
  assert.deepEqual(heads(on), [['Trading-critical', '1'], ['Recorders and support', '2'], ['Not classified', '1']]);
  assert.match(off, /<tr class="row" data-tone="bad">[\s\S]*?Strategy trader[\s\S]*?<b class="st st-bad">stopped<\/b>/, 'the late critical row is tinted and says what it means');
  assert.doesNotMatch(off, /Trading-critical[\s\S]*(Mystery|mystery)/, 'a job with no flag is not under Trading-critical');
  assert.match(on, /Alpaca account/);
  assert.match(html, /<summary>4 on time<\/summary>/);
  assert.match(on, /Alpaca account<\/span><small class="muted-2 sys-does">reads cash and positions/, 'a job says what it is for');
});
test('System: nothing late means no late table, only the on-time disclosure; the page keeps no list of critical jobs', () => {
  const html = V.systemPage({at: at(), sources: [job('trader'), job('backup', {critical: false})]}, now, M.recentErrors([[]], now));
  assert.doesNotMatch(html, /id="freshness"/);
  assert.deepEqual(heads(html.match(/id="freshness-ok"[\s\S]*?<\/table>/)[0]), [['Recorders and support', '1'], ['Not classified', '1']]);
  assert.match(html, /<span title="This read does not say whether the job is trading-critical">Not classified<\/span>/);
  assert.doesNotMatch(readFileSync(new URL('./v2-model.js', import.meta.url), 'utf8') + readFileSync(new URL('./v2-views.js', import.meta.url), 'utf8'), /JOB_GROUPS|Housekeeping/);
});

// Row 14 of the 2026-11-12 UI review: a source 13 h old against a 13 h limit read red, "13h ago, max 13h".
test('a stale source is amber until it is 1.5 limits old and says by how much it is over; a job keeps the server\'s verdict', () => {
  const source = (hoursAgo, over = {}) => ({name: 'Desk analyst routine', status: 'stale', staleAfterHours: 13, updatedAt: new Date(now - hoursAgo * 3600e3).toISOString(), ...over});
  const row = (hours, over) => M.freshnessRows({at: at(), sources: [source(hours, over)]}, now)[0];
  assert.equal(row(13).tone, 'warn', '13 h of 13 h is not over');
  assert.equal(row(13).reason, 'At its 13h limit');
  assert.equal(row(14).tone, 'warn');
  assert.equal(row(14).reason, 'Past its 13h limit by 60m');
  assert.equal(row(20).tone, 'bad', 'past 1.5 limits it is red');
  assert.equal(row(5, {updatedAt: null}).tone, 'bad', 'no update on record stays red');
  assert.equal(M.freshnessRows({at: at(), sources: [job('trader', {status: 'stale', updatedAt: new Date(now - 3 * 3600e3).toISOString()})]}, now)[0].tone, 'bad');
  assert.doesNotMatch(row(14).reason, /max/);
});

test('one status word on the Desk and on System: Watching, and the item once on each', () => {
  const html = V.systemPage({at: at(), sources: [job('trader'), {name: 'Desk analyst routine', status: 'stale', staleAfterHours: 13, updatedAt: new Date(now - 14 * 3600e3).toISOString()}]}, now, M.recentErrors([[]], now));
  const first = visibleHtml(html);
  assert.match(first, /<h2>Watching<\/h2>/);
  assert.doesNotMatch(first, /<h2>Needs attention<\/h2>/);
  assert.equal((first.match(/Desk analyst routine/g) || []).length, 1, 'named once: in the table, not in the headline or a takeaway');
  assert.doesNotMatch(first, /class="pt pt-/);
});

test('Venues are one fold with their count, open only when a venue is down', () => {
  const ok = V.systemPage({at: at(), sources: [job('trader')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('alpaca', {env: 'paper'}), venue('okx')])});
  assert.match(ok, /<details class="pg-fold" data-session-disclosure="system-venues"><summary><span class="pg-fold-t">Venues<\/span><span class="pg-fold-n">2 of 2 connected<\/span>/);
  const down = V.systemPage({at: at(), sources: [job('trader')]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('alpaca', {env: 'paper'}), venue('okx', {connected: false, cred: true})])});
  assert.match(down, /data-session-disclosure="system-venues" open>/);
});

test('a source past its limit but not 1.5 limits over is counted in the headline, amber, so the sentence matches Watching', () => {
  const stale = new Date(now - 14 * 3600e3).toISOString();
  const html = V.systemPage({at: at(), sources: [job('trader'), {name: 'Desk analyst routine', status: 'stale', staleAfterHours: 13, updatedAt: stale}]}, now, M.recentErrors([[]], now), {desk: deskWith([venue('alpaca', {env: 'paper'})])});
  assert.match(html, /<span class="answer-t">Trading, but 1 data source past its limit\. Nothing needs you\.<\/span>/);
  assert.match(html, /<span class="v-tag">1 of \d+ items<\/span>/);
});
