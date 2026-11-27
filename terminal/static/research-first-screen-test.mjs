// Research first screen (UI_SPEC "Research"): the answer block, the quant stat strip and the sleeves table's record and
// drawdown columns, from served fields only.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as V from './v2-views.js';
import {fullDesk, fullRead, fullResearch, emptyDesk, visibleHtml} from './desk-budget-fixture.mjs';

const ui = {venue: 'all', state: 'all'};
const page = (desk, research, read) => V.researchWorkspacePage(desk, research, {...ui, read});

test('Research opens with one answer block, then the stat strip, then the sleeves panel', () => {
  const html = page(fullDesk(), fullResearch(), fullRead());
  const order = ['class="answer"', 'class="stat-strip"', 'id="section:sleeves"'].map(s => html.indexOf(s));
  assert.ok(order.every(i => i >= 0) && order[0] < order[1] && order[1] < order[2], order.join());
  assert.equal((html.match(/class="answer"/g) || []).length, 1);
  assert.doesNotMatch(html, /class="page-answer"|strategy-cockpit|strategy-diag/);
  const pts = html.match(/<ul class="answer-pts">[\s\S]*?<\/ul>/)[0];
  assert.ok((pts.match(/<li class="pt/g) || []).length <= 3);
  assert.match(html, /class="answer-t">Live: /);
  assert.match(html, /<span class="answer-asof[^"]*"[^>]*>as of /);
});

test('the stat strip carries live sleeves, the April-test return against T-bills, the account, drawdown against kill and waiting decisions', () => {
  const html = page(fullDesk(), fullResearch(), fullRead());
  const strip = html.match(/<dl class="stat-strip"[\s\S]*?<\/dl>/)[0];
  assert.deepEqual([...strip.matchAll(/data-stat="(\w+)"/g)].map(m => m[1]), ['live', 'forward', 'account', 'drawdown', 'decisions']);
  assert.match(strip, /<dt>Live strategies<\/dt><dd class="stat-v "><a class="stat-link"[^>]*>3<\/a>/);
  assert.match(strip, /data-stat="forward"[\s\S]*?class="stat-d [^"]*">[+−]\d+\.\d\d pp <small>vs T-bills/);
  assert.match(strip, /data-stat="drawdown"[\s\S]*?<progress class="stat-meter/);
  assert.match(strip, /data-stat="decisions"[\s\S]*?class="stat-v warn"><a [^>]*>1<\/a>/, 'a waiting decision is amber');
  assert.match(strip, /<dt>April test return<\/dt>[\s\S]*?ETF trend · 62 of 126 sessions/, 'the strip leads with the April-test sleeve, on its fill record');
  assert.match(strip, /data-stat="account"[\s\S]*?Alpaca paper/, 'then the account');
  assert.doesNotMatch(strip, /mean of|Trials|luck-adjusted Sharpe/, 'no equal-weight mean, no trial count');
});

test('Books on the Research road to real money reads the loaded reconciliation, and v2.js passes it', () => {
  const books = {reconciliation: {clean_weeks_in_a_row: 2, target: 4, recorded: 9}};
  assert.match(V.researchWorkspacePage(fullDesk(), fullResearch(), {...ui, read: fullRead(), system: books}), /<b>Books<\/b> 2\/4 clean weeks/);
  assert.match(page(fullDesk(), fullResearch(), fullRead()), /<b>Books<\/b> unread/);
  const v2 = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  assert.match(v2, /case 'research': return V\.researchWorkspacePage\([^\n]*system: data\.sources/, 'the sources read carries `reconciliation`');
});

test('the sleeves table shows drawdown against kill with a meter, and a dash where nothing trades', () => {
  const html = page(fullDesk(), fullResearch(), fullRead());
  const rows = [...html.matchAll(/<tr class="row"[^>]*data-sleeve="([^"]+)"[^>]*>([\s\S]*?)<\/tr>/g)];
  assert.ok(rows.length >= 3);
  const risk = rows.map(([, id, tr]) => [id, (tr.match(/<td [^>]*class="n rs-risk"[^>]*>([\s\S]*?)<\/td>/) || [])[1]]);
  assert.ok(risk.every(([, cell]) => cell !== undefined), 'every row has the cell');
  assert.ok(risk.some(([, cell]) => /<progress class="stat-meter/.test(cell)), 'a trading sleeve with both fields has a meter');
  assert.ok(risk.some(([, cell]) => /^<span class="muted"[^>]*>—<\/span>$/.test(cell)), 'a sleeve with nothing to measure is a dash');
  assert.match(html, /class="v-mn"[^>]*>SLV</);
});

test('a phone shows the record and drawdown figures with a visible label, since the header row is hidden', () => {
  const html = page(fullDesk(), fullResearch(), fullRead());
  assert.match(html, /<td [^>]*class="n dk-value rs-record" data-label="Record">/);
  assert.match(html, /<td [^>]*class="n rs-risk" data-label="Drawdown \/ loss limit">/);
  assert.match(readFileSync(new URL('./v2.css', import.meta.url), 'utf8'), /rs-table :is\(\.rs-record, \.rs-risk\)::before \{\s*content: attr\(data-label\)/);
});

test('a sleeve past half its kill is amber in the table and the strip', () => {
  const desk = fullDesk(), a = desk.alphas.find(x => ['PASS', 'INCUBATE'].includes(x.state));
  a.risk = {...(a.risk || {}), drawdown: -0.15, kill: -0.2, used: 0.75};  // the served share of the kill is the one reading
  const html = page(desk, fullResearch(), fullRead());
  assert.match(html, /class="stat is-warn" data-stat="drawdown"/);
  assert.doesNotMatch(html, /is closest to its loss limit/, 'the strip holds the drawdown; no takeaway repeats it');
  assert.match(html, /<progress class="stat-meter warn" max="1" value="0\.75"/);
});

test('with no desk read the strip says why instead of inventing figures', () => {
  const html = page(emptyDesk(), null, null);
  const strip = html.match(/<dl class="stat-strip"[\s\S]*?<\/dl>/)[0];
  assert.equal((strip.match(/class="stat-na"/g) || []).length >= 3, true);
  assert.match(strip, /The research read is unavailable/);
  assert.doesNotMatch(visibleHtml(html), /undefined|NaN|\[object/);
});

test('distance to kill is one reading, the Desk reading: the served share wins over drawdown / kill, and Research defines no calculator of its own', () => {
  const desk = fullDesk(), a = desk.alphas.find(x => ['PASS', 'INCUBATE'].includes(x.state));
  a.risk = {...(a.risk || {}), drawdown: -0.05, kill: -0.2, used: 0.6};  // the server says 60%; -5% / -20% would say 25%
  const html = page(desk, fullResearch(), fullRead());
  assert.match(html, /<progress class="stat-meter warn" max="1" value="0\.6"/);
  assert.doesNotMatch(html, /<progress class="stat-meter[^"]*" max="1" value="0\.25"/);
  const src = readFileSync(new URL('./v2-research.js', import.meta.url), 'utf8');
  assert.ok(!src.includes('sleeveRisk') && !/Math\.abs\([^)]*\) \/ Math\.abs\(/.test(src), 'no second |dd| / |kill| calculation');
  assert.match(src, /D\.killReading\(/);
});
