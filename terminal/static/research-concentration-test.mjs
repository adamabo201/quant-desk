import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as W from './workspace.js';
import * as V from './v2-views.js';

const at = '2026-10-05T10:00:00Z';
M.setNow(() => Date.parse(at));
const sleeve = (id, state = 'PASS') => ({id, name: id, family: 'trend', edge: 'ETFs', venues: [{id: 'alpaca', role: 'execute'}], state,
  risk: {drawdown: -.18, kill: -.2, used: 0.9}, forward: {n: 3, pnl: 0, unit: 'return', basis: 'model', t: null, since: at, series: [['2026-10-01', 0], ['2026-10-02', .01], ['2026-10-03', 0]]},
  backtest: {holdout_sharpe: .9}, gate: [], experiment: id});
const desk = () => ({at, alphas: [sleeve('shadow', 'SHADOW'), sleeve('etf-sma-trend')], accounts: {}});
const experiment = (experiment, stage) => ({experiment, stage, verdict: stage === 'live' ? 'PASS' : stage.toUpperCase(),
  hypothesis: 'Test hypothesis', venues: ['alpaca'], family: 'trend', holdout_sharpe: .9, owner_decisions: []});
const research = () => ({leaderboard: {generated_at: at, total_trials: 7, experiments: [experiment('etf-sma-trend', 'live'), experiment('incubator', 'incubate'),
  experiment('qualified', 'pass'), experiment('failed', 'fail'), experiment('pending', 'develop')]}});
const ui = {open: null, venue: 'all', state: 'all', stage: 'qualified'};
const tableBody = (html, id) => html.match(new RegExp(`<table[^>]*id="${id}"[^>]*>([\\s\\S]*?)<\\/table>`))?.[1] || '';

test('legacy Alpha links retain their sleeve identity even when a saved experiment has the same ID', () => {
  const legacy = W.parseRoute('#alpha/etf-sma-trend'), canonical = W.parseRoute(M.routeFor('alpha', 'etf-sma-trend'));
  assert.deepEqual(legacy, {page: 'research', id: 'sleeve:etf-sma-trend'});
  assert.deepEqual(canonical, legacy);
  assert.equal(W.sameRouteHref('#alpha/etf-sma-trend', M.routeFor('alpha', 'etf-sma-trend')), true);
  assert.equal(W.sameRouteHref('#research/etf-sma-trend', M.routeFor('alpha', 'etf-sma-trend')), false);
  assert.equal(W.sameRouteHref('#unregistered', '#desk'), false);
  assert.deepEqual(M.researchEntity(legacy.id), {kind: 'sleeve', id: 'etf-sma-trend'});
  assert.deepEqual(M.researchEntity(W.parseRoute('#research/etf-sma-trend').id), {kind: 'experiment', id: 'etf-sma-trend'});
  assert.deepEqual(W.parseRoute('#strategies/etf-sma-trend'), legacy);
  assert.deepEqual(W.parseRoute('#alpha/evidence%3Asleeve%3Aetf-sma-trend'), {page: 'research', id: 'evidence:sleeve:etf-sma-trend'});
  assert.deepEqual(W.parseEvidenceRoute('research', 'evidence:sleeve:etf-sma-trend'), {kind: 'sleeve', id: 'etf-sma-trend'});
  assert.deepEqual(W.revealFilters('research', legacy.id), {venue: 'all', state: 'all'});
  assert.deepEqual(W.revealFilters('research', 'etf-sma-trend'), {stage: 'all'});
  assert.deepEqual(W.revealFilters('research', 'section:sleeves'), {});
});

test('combined Research keeps all strategy records and gives historical Sharpe one overview home', () => {
  const html = V.researchWorkspacePage(desk(), research(), ui), roster = tableBody(html, 'sleeves-table'), saved = tableBody(html, 'research-table');
  assert.match(roster, /data-subject="strategy:etf-sma-trend"/); assert.doesNotMatch(roster, /strategy:shadow/);  // what trades leads
  assert.match(html, /data-session-disclosure="research-sleeves-shadow"><summary>1 tracked or research edge · not trading<\/summary>[\s\S]*data-subject="strategy:shadow"/);
  assert.match(V.researchWorkspacePage(desk(), research(), {...ui, open: 'sleeve:shadow'}), /data-session-disclosure="research-sleeves-shadow" open>/);
  assert.match(tableBody(V.researchWorkspacePage(desk(), research(), {...ui, state: 'SHADOW'}), 'sleeves-table'), /strategy:shadow/);
  assert.doesNotMatch(roster, /Unseen-data Sharpe/);
  assert.match(saved, /Unseen-data Sharpe/);
  assert.match(saved, /data-id="etf-sma-trend"/);
  assert.match(saved, /data-id="incubator"/);
  assert.match(saved, /data-id="qualified"/);
  assert.doesNotMatch(saved, /data-id="failed"|data-id="pending"/);
  const all = V.researchWorkspacePage(desk(), research(), {...ui, stage: 'all'});
  assert.equal((tableBody(all, 'research-table').match(/<tr class="row/g) || []).length, 5);
  assert.equal((tableBody(html, 'research-table').match(/<tr class="row/g) || []).length, 3);
  assert.match(html, /Generated:.*5 Oct/s);
  assert.doesNotMatch(html, /Full sleeve records|id="alpha-table"/, 'the sleeve monitor is the one sleeve list');
});

test('same-named records open only their own detail and chart', () => {
  const alpha = V.researchWorkspacePage(desk(), research(), {...ui, open: 'sleeve:etf-sma-trend'});
  assert.match(alpha, /data-chart="alpha" data-id="etf-sma-trend"/);
  assert.match(alpha, /<tr class="row open" data-sleeve="etf-sma-trend"/);
  assert.doesNotMatch(alpha, /class="research-detail"/);
  const saved = V.researchWorkspacePage(desk(), research(), {...ui, open: 'etf-sma-trend'});
  assert.match(saved, /class="research-detail"/);
  assert.doesNotMatch(saved, /data-chart="alpha"/);
});

test('failed Research reads cannot suppress independent sleeve records or their risk details', () => {
  const html = V.researchWorkspacePage(desk(), null, {...ui, open: 'sleeve:etf-sma-trend'}, {}, '<p role="status">Research read failed. Retry read</p>');
  assert.match(html, /data-subject="strategy:etf-sma-trend"/);
  assert.match(html, /−20% drawdown/);
  assert.match(html, /Research read failed/);
  assert.doesNotMatch(html, /0 saved experiments/);
  const source = W.sourceRows('research', {desk: desk()}, {research: {failedAt: at}});
  assert.equal(source.find(x => x.key === 'desk').state, 'Response received');
  assert.equal(source.find(x => x.key === 'research').state, 'Read failed');
});

test('expired owner decisions remain primary when their FAIL experiment is filtered out', () => {
  const r = research(), record = JSON.parse(readFileSync(new URL('../../lab/research/decisions/shortfall-feasibility-v1.json', import.meta.url), 'utf8'));
  Object.assign(record, {research_id: 'failed', expires_at: '2026-10-01T00:00:00Z', fixture: true});
  r.leaderboard.experiments.find(x => x.experiment === 'failed').owner_decisions = [record];
  const html = V.researchWorkspacePage(desk(), r, ui);
  assert.match(html, /Expired — revalidation needed/);
  assert.match(html, /SYNTHETIC FIXTURE/);
  assert.match(html, /href="#research\/failed"/);
  assert.doesNotMatch(tableBody(html, 'research-table'), /data-id="failed"/);
  assert.match(html, /These records do not authorize action/);
});

test('actual shell open handler fetches curves for experiments only, never sleeves or section/evidence routes', () => {
  const source = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
  const body = source.slice(source.indexOf('function onOpen() {'), source.indexOf('// ---------------------------------------------------------------- routing'));
  for (const [id, expected] of [['sleeve:etf-sma-trend', []], ['etf-sma-trend', ['etf-sma-trend']], ['section:sleeves', []], ['evidence:sleeve:etf-sma-trend', []]]) {
    const calls = [];
    new Function('ui', 'M', 'curvesOf', 'crossDetail', body + ';onOpen();')({page: 'research', open: {research: id}}, M, id => calls.push(id), () => assert.fail('unexpected market fetch'));
    assert.deepEqual(calls, expected, id);
  }
});

test('five primary destinations and shortcuts keep old Alpha discoverable through Research', () => {
  assert.deepEqual(M.PAGES.map(p => p.id), ['desk', 'markets', 'trades', 'research', 'system']);
  assert.equal(M.keyAction({key: '6'}, 'research'), null);
  assert.deepEqual(M.keyAction({key: 'v'}, 'research'), {type: 'venue'});
  assert.equal(W.searchRecords(W.recordItems({desk: desk(), research: research()}), 'alpha', 'page')[0].href, '#research');
});
