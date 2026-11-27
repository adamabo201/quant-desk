import test from 'node:test';
import assert from 'node:assert/strict';
import * as W from './workspace.js';
import * as M from './v2-model.js';

// Synthetic contract fixtures only; no production records, credentials or model calls.
const at = '2026-09-26T12:00:00Z';
const meta = overrides => ({status: 'ok', source: 'recorded source', as_of: at, env: 'paper', basis: 'observed', ...overrides});
const sample = () => ({kind: 'decision', id: 'dt-run-0123456789', status: 'ok', claim: 'Recorded evaluation',
  facts: [{label: 'Reason code', value: 'rebalance', meta: meta({basis: 'modelled'})},
    {label: 'Reason', value: 'the strategy target changed', meta: meta({basis: 'modelled'})}],
  trace: {trace_id: 'dt-run-0123456789', status: 'sent', sleeve: 'etf-sma-trend', session: 'open', run_id: 'run',
    attempts: 2, first_decided_at: '2026-09-26T11:55:00Z', decided_at: at, code_commit: 'abcdef0',
    config: {strategy: 'sma', hash: 'selected-config-hash'}, account: {held_qty: 1, net_target_qty: 2},
    decision: {symbol: 'SPY', reason_code: 'rebalance', unit: 'shares', prior_qty: 1, target_qty: 2, delta: 1, target_weight: 0.1},
    inputs: Array.from({length: 36}, (_, i) => ({name: `input-${i}`, value: i, unit: 'USD/share',
      source: `bars-${i}`, as_of: i === 35 ? null : '2026-09-25T20:00:00Z'})),
    constraints: [{rule: 'max_sleeve_share', value: 0.7, limit: 0.7, effect: 'binds'}], orders: ['lab-first', 'lab-retry'],
    submissions: [{client_order_id: 'lab-first', result: 'refused', http_status: 422, broker_status: null},
      {client_order_id: 'lab-retry', result: 'accepted', http_status: 200, broker_status: 'accepted'}]},
  fills: [{client_order_id: 'lab-first', status: 'rejected', filled_qty: 0, avg_price: null, fee_usd: null, fee_basis: null,
    source: 'account orders', meta: meta({basis: 'broker-confirmed'})},
    {client_order_id: 'lab-retry', status: 'filled', filled_qty: 1, avg_price: 510, fee_usd: 1.275,
      fee_basis: 'schedule 25 bp', source: 'fill ledger', meta: meta({basis: 'broker-confirmed'})}],
  outcome: {valuation_id: 'valuation-later', at: '2026-09-26T13:00:00Z', status: 'ok', fill_nav: 10001, model_nav: 10002,
    divergence: -1, meta: meta({basis: 'modelled', source: 'valuations.jsonl', as_of: '2026-09-26T13:00:00Z'})},
  related: [{kind: 'order', id: 'lab-retry', label: 'Retry order', route: '#execution/alpaca'}], records: []});

test('evidence IDs round trip without consuming existing page or entity routes', () => {
  for (const [kind, id, page] of [['decision', 'dt-run-123', 'execution'], ['order', 'o-0123456789abcdef', 'execution'],
    ['position', 'BTC/USD:paper', 'desk'], ['sleeve', 'etf-sma-trend', 'research'], ['verdict', 'experiment.1', 'research'], ['market', 'BTC', 'markets']]) {
    const route = W.evidenceRoute(kind, id), parsed = W.parseRoute(route);
    assert.equal(parsed.page, page);
    assert.deepEqual(W.parseEvidenceRoute(parsed.page, parsed.id), {kind, id});
    assert.equal(W.evidenceUrl(kind, id), `/api/evidence?kind=${kind}&id=${encodeURIComponent(id)}`);
  }
  assert.equal(W.evidenceRoute('decision', 'dt-run-123'), '#execution/decision%3Adt-run-123');
  for (const route of ['#execution/alpaca', '#research/sleeve%3Aetf-sma-trend', '#desk/SPY', '#research/experiment.1']) {
    const p = W.parseRoute(route);
    assert.equal(W.parseEvidenceRoute(p.page, p.id), null);
  }
  assert.equal(W.parseEvidenceRoute('desk', 'decision:dt-run-123'), null);
  assert.equal(W.parseEvidenceRoute('execution', 'evidence:decision:dt-run-123'), null);
  assert.equal(W.parseEvidenceRoute('desk', 'position:SPY'), null);
  for (const [kind, id] of [['toString', 'x'], ['decision', 'no-prefix'], ['order', 'bad/ref'], ['market', 'btc'],
    ['order', 'x\n'], ['sleeve', 'bad<script>'], ['decision', `dt-${'a'.repeat(91)}`]]) {
    assert.equal(W.evidenceUrl(kind, id), null);
    assert.equal(W.evidenceRoute(kind, id), null);
  }
});

test('explicit lookups are unverified requests, never fabricated navigator records', () => {
  for (const q of ['decision dt-run-123', 'dt-run-123', 'order lab-20260926-SPY']) {
    const item = W.evidenceLookup(q);
    assert.ok(item.href.startsWith('#execution/'));
    assert.match(item.hint, /Unverified/);
    assert.match(W.previewHtml(item), /Unverified until fetched/);
  }
  for (const q of ['', 'SPY', 'lab-order', 'decision missing-prefix', 'order bad/ref', 'decision dt-a extra']) assert.equal(W.evidenceLookup(q), null);
  assert.equal(W.recordItems({}).length, M.PAGES.flatMap(p => p.segments).length);
});

test('full served trace inputs survive capped facts and keep their own units, sources and times', () => {
  const body = sample(), html = W.evidenceHtml(body);
  assert.match(html, /Inputs \(36\)/);
  assert.match(html, /input-35/);
  assert.match(html, /bars-35/);
  assert.match(html, /USD\/share/);
  assert.match(html, /datetime="2026-09-25T20:00:00Z"/);
  const lastInput = html.slice(html.indexOf('<h4>input-35</h4>'), html.indexOf('<summary>Constraints'));
  assert.match(lastInput, /<dt>As of<\/dt><dd>Unknown/);
  assert.match(lastInput, /<dt>Source status<\/dt><dd>Not supplied/);
  assert.doesNotMatch(lastInput, /datetime="2026-09-26T12:00:00Z"/);
  assert.match(html, /2 recorded attempts; latest inputs shown/);
  assert.match(html, /bounded record, not a complete attempt history/);
  assert.match(html, /selected-config-hash/);
  assert.match(html, /abcdef0/);
  assert.match(html, /max_sleeve_share/);
  assert.match(html, /<details class="ev-section"><summary>Inputs \(36\)<\/summary>/);
  assert.match(html, /<details class="ev-section"><summary>Run &amp; configuration<\/summary>/);
  assert.match(html, /Prior quantity/);
  assert.match(html, /Target weight \(fraction of strategy capital\)/);
});

test('submission attempts, rejected orders, broker fills, fees and later valuation stay distinct', () => {
  const html = W.evidenceHtml(sample());
  assert.match(html, /Order submissions/);
  assert.match(html, /refused/);
  assert.match(html, /422/);
  assert.match(html, /Broker fills/);
  assert.match(html, /rejected/);
  assert.match(html, /Fee unavailable; it is not zero/);
  assert.match(html, /schedule 25 bp/);
  assert.match(html, /Estimated fee; broker fill confirmation does not confirm this fee/);
  assert.match(html, /Later strategy valuation/);
  assert.match(html, /not causal trade P&amp;L/);
  assert.match(html, /Where fees are missing or estimated, they remain unreconciled/);
  assert.match(html, /data-evidence-kind="order" data-evidence-id="lab-retry"/);
  assert.doesNotMatch(html, /href="#execution\/alpaca"/);
  assert.ok(html.indexOf('Order submissions') < html.indexOf('Broker fills'));
  assert.ok(html.indexOf('Broker fills') < html.indexOf('Later strategy valuation'));
  const unclassified = sample();
  unclassified.fills[1].fee_basis = null;
  assert.match(W.evidenceHtml(unclassified), /Fee basis unavailable; broker fee confirmation is unknown/);
  const free = sample();
  free.fills[1].fee_basis = 'none';
  free.fills[1].fee_usd = 0;
  const freeHtml = W.evidenceHtml(free);
  assert.match(freeHtml, /No fee: a commission-free fill on paper/);
  assert.match(freeHtml, />no fee</);
  assert.doesNotMatch(freeHtml.slice(freeHtml.lastIndexOf('<h4>lab-retry')), /Fee unavailable|Estimated fee/);
});

test('evaluated no-action and blocked decisions do not become accepted or filled orders', () => {
  for (const [status, reason] of [['decided', 'hold'], ['skipped', 'stale_data'], ['rejected', 'short_refused']]) {
    const body = sample();
    body.trace.status = status; body.trace.decision.reason_code = reason;
    body.trace.orders = []; body.trace.submissions = []; body.fills = [];
    body.outcome = {status: null, meta: meta({status: 'missing', as_of: null, reason: 'no valuation of the sleeve after this decision yet'})};
    const html = W.evidenceHtml(body);
    assert.match(html, new RegExp(`ev-status">${status}`));
    assert.ok(html.includes(reason));
    assert.match(html, /No submissions recorded/);
    assert.match(html, /No fill records supplied/);
    assert.match(html, /no valuation of the sleeve after this decision yet/);
    assert.doesNotMatch(html.slice(html.indexOf('<h3>Later strategy valuation</h3>')), /<dd>0<\/dd>/);
  }
});

test('failed and missing source evidence preserves authoritative status and origin independently', () => {
  const body = sample();
  body.origin = {service_env: 'staging', scope: 'local', replayed: false, reason: 'Decision records belong to this service.'};
  body.fills[0].meta = meta({status: 'missing', as_of: null, reason: 'fill not found'});
  body.outcome = {status: null, meta: meta({status: 'failed', reason: 'latest valuation read failed', failed_at: at, last_ok_at: '2026-09-25T12:00:00Z'})};
  const html = W.evidenceHtml(body);
  assert.match(html, /Service environment<\/dt><dd>staging/);
  assert.match(html, /Scope<\/dt><dd>local/);
  assert.match(html, /Replayed<\/dt><dd>No/);
  assert.match(html, /Code commit<\/dt><dd>abcdef0/);
  assert.match(html, /fill not found/);
  assert.match(html, /latest valuation read failed/);
  const failed = W.evidenceHtml({kind: 'decision', id: body.id, status: 'failed', reason: 'trace read failed', claim: 'Must not be shown', failed_at: at, searched: ['decision trace']});
  assert.match(failed, /trace read failed/);
  assert.match(failed, /ev-status">failed/);
  assert.doesNotMatch(failed, /Must not be shown|Latest evaluation/);
});

test('failed or missing fill and valuation sources suppress accidentally retained figures', () => {
  for (const status of ['failed', 'missing']) {
    const body = sample();
    body.fills = [{client_order_id: 'lab-poisoned', status: 'filled', filled_qty: 9876541, avg_price: 9876542,
      fee_usd: 9876543, fee_basis: 'broker-confirmed fees', source: 'fill ledger',
      meta: meta({status, reason: 'fill source unavailable', failed_at: at})}];
    body.outcome = {valuation_id: 'retained-valuation', at, status: 'ok', fill_nav: 9876544, model_nav: 9876545,
      divergence: 9876546, meta: meta({status, reason: 'valuation source unavailable', failed_at: at})};
    const html = W.evidenceHtml(body), fill = html.slice(html.indexOf('<h3>Broker fills</h3>'));
    for (const value of [9876541, 9876542, 9876543, 9876544, 9876545, 9876546]) assert.ok(!html.includes(String(value)));
    assert.match(fill, /Order status<\/dt><dd>Unavailable/);
    assert.match(fill, /Fee \(USD\)<\/dt><dd>Unavailable/);
    assert.match(fill, /Actual value<\/dt><dd>Unavailable/);
    assert.match(fill, /fill source unavailable/);
    assert.match(fill, /valuation source unavailable/);
    assert.match(fill, new RegExp(`Source status<\\/dt><dd>${status}`));
    assert.doesNotMatch(fill, /broker-confirmed fees|retained-valuation/);
  }
});

test('order trace failures outrank contradictory legacy rationale, while historical absence remains explicit', () => {
  const order = {kind: 'order', id: 'lab-order', status: 'ok', facts: [
    {label: 'Rationale', value: null, meta: meta({status: 'missing', reason: 'not recorded historically'})},
    {label: 'Decision trace', value: null, meta: meta({status: 'failed', reason: 'source read failed'})}],
    trace: {status: 'failed', reason: 'source read failed'}, records: [], related: []};
  assert.doesNotMatch(W.evidenceHtml(order), /not recorded historically/);
  assert.match(W.evidenceHtml(order), /source read failed/);
  order.trace = {status: 'not_recorded', reason: 'not recorded historically'};
  assert.match(W.evidenceHtml(order), /not recorded historically/);
  order.trace = {status: 'recorded', decisions: ['dt-order-123']};
  assert.match(W.evidenceHtml(order), /href="#execution\/decision%3Adt-order-123" data-evidence-kind="decision"/);
});

test('all evidence text is escaped and record links stay in the reviewed repository', () => {
  const body = sample();
  body.claim = '<img src=x onerror=bad()>'; body.trace.inputs[35].source = '<script>bad()</script>';
  body.records = [{type: 'spec', id: '<script>', link: 'javascript:bad()', at: null},
    {type: 'result', id: 'unsafe repo', link: 'https://github.com/attacker/repo/blob/main/x', at: null},
    {type: 'result', id: 'approved result', link: 'https://github.com/example-owner/polymarket-research-desk/blob/main/lab/results/test.json', pinned: false, at}];
  const html = W.evidenceHtml(body);
  assert.doesNotMatch(html, /<img|<script>|javascript:|attacker\/repo/);
  assert.match(html, /&lt;img/);
  assert.match(html, /&lt;script/);
  assert.match(html, /target="_blank" rel="noopener noreferrer"/);
  assert.match(html, /Evaluation revision unpinned/);
});

test('navigator indexes only served order refs, preserves ordinary routes, and adds optional evidence links', () => {
  const desk = {at, accounts: {alpaca_strategy: {asOf: at}, alpaca_orders: [
    {ref: 'o-0123456789abcdef', symbol: 'SPY', status: 'filled', submitted_at: at},
    {id: 'broker-id', client_order_id: 'client-id', symbol: 'UNKNOWN'}, {ref: 'bad/ref', symbol: 'BAD'}]},
    alphas: [{id: 'etf-sma-trend', name: 'ETF trend', hypothesis: 'Trend persists'}], venues: []};
  const items = W.recordItems({desk});
  assert.equal(items.filter(i => i.scope === 'order').length, 1);
  assert.equal(items.find(i => i.scope === 'order').href, '#execution/order%3Ao-0123456789abcdef');
  const strategy = items.find(i => i.scope === 'alpha');
  assert.equal(strategy.href, '#research/sleeve%3Aetf-sma-trend');
  assert.match(W.previewHtml(strategy), /Inspect evidence/);
  assert.match(W.previewHtml(strategy), /data-evidence-kind="sleeve"/);
  for (const original of M.commandItems(desk)) assert.ok(items.some(i => i.href === original.href));
});
