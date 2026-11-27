// QA (#497, notify-1 in #490): the order and coverage semantics the contract freezes, each pinned so that relabelling
// a submission as a fill, deriving a cumulative fill, hiding a stale source or dropping the simulated label fails here.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createNotificationState, createNotificationController, notificationPanelHtml, notificationTarget} from './notifications.js';

const time = '2026-09-28T15:00:00Z';
const event = (overrides = {}) => ({id:'ledger:alpaca-strategy:e-1', category:'orders', type:'fill', severity:'info',
  occurred_at:time, observed_at:time, time_basis:'source', source_id:'ledger:alpaca-strategy', service_env:'production', execution_env:'paper',
  account_key:'alpaca:strategy', venue:'alpaca', symbol:'SPY', side:'buy', strategy:'etf-sma-trend', message:'Recorded.',
  order_ref:'order-abc', status:null, qty:'0.4', filled_qty:null, incident_id:null, incident_state:null,
  target:{tab:'execution', anchor:'order-abc'}, ...overrides});
const page = (items, overrides = {}) => ({contract:'notify-1', generated_at:time, items, next_cursor:null,
  sources:[{id:'ledger:alpaca-strategy', status:'ok', as_of:time, error_code:null}], coverage:{since:time, truncated:false}, ...overrides});
const state = () => createNotificationState({origin:'https://desk.example', storage:null});
const response = value => ({ok:true, status:200, json:async () => value});
const turn = () => new Promise(resolve => setImmediate(resolve));
function timers() {
  const pending = new Map(); let n = 0;
  return {pending, setTimer(fn, ms) { pending.set(++n, {fn, ms}); return n; }, clearTimer(id) { pending.delete(id); }};
}
// One rendered event: its summary line and its detail rows, keyed by the served id.
function rendered(items, filter = 'all') {
  const s = state(); s.ingest(page(items));
  const html = notificationPanelHtml(s.snapshot(), filter), out = {};
  for (const e of s.snapshot().items) {
    const at = html.indexOf(`data-nt-disclosure="${e.key.replace(/"/g, '&quot;')}"`);
    assert.ok(at >= 0, `${e.id} rendered`);
    const li = html.slice(at, html.indexOf('</li>', at));
    const summary = li.slice(li.indexOf('<summary>'), li.indexOf('</summary>'));
    const rows = Object.fromEntries([...li.matchAll(/<dt>([^<]+)<\/dt><dd>(.*?)<\/dd>/g)].map(m => [m[1], m[2]]));
    out[e.id] = {summary, rows, li};
  }
  return {html, out};
}

test('a submission is never shown as a fill, and its quantity is the requested size', () => {
  const {out} = rendered([event({id:'activity:sub-1', source_id:'activity', type:'order_submitted', qty:'3', status:'accepted'})]);
  const row = out['activity:sub-1'];
  assert.match(row.summary, /Order submitted/);
  assert.doesNotMatch(row.li, /Fill recorded|Execution quantity|Filled quantity/);
  assert.equal(row.rows['Requested quantity'], '3');
});

test('a fill shows its execution size; a cumulative appears only when the source supplied filled_qty', () => {
  const {out} = rendered([event({id:'ledger:alpaca-strategy:fill-a', qty:'0.4', filled_qty:null}),
    event({id:'ledger:alpaca-strategy:fill-b', qty:'0.6', filled_qty:'1.0', observed_at:'2026-09-28T15:00:01Z'})]);
  const a = out['ledger:alpaca-strategy:fill-a'], b = out['ledger:alpaca-strategy:fill-b'];
  assert.match(a.summary, /Bought 0\.4 · SPY/);
  assert.equal(a.rows['Execution quantity'], '0.4');
  assert.ok(!('Filled quantity supplied' in a.rows), 'no cumulative is derived from qty when filled_qty is null');
  assert.doesNotMatch(a.li, /Requested quantity/);
  assert.equal(b.rows['Execution quantity'], '0.6');
  assert.equal(b.rows['Filled quantity supplied'], '1.0');
});

test('uncertain is not rejected and a cancel request is not a cancellation', () => {
  const {out} = rendered([event({id:'activity:u', source_id:'activity', type:'order_uncertain', qty:'1'}),
    event({id:'activity:c', source_id:'activity', type:'cancel_requested', qty:'1', observed_at:'2026-09-28T15:00:01Z'})]);
  assert.match(out['activity:u'].summary, /Order uncertain/); assert.doesNotMatch(out['activity:u'].li, /rejected|failed/i);
  assert.match(out['activity:c'].summary, /Cancellation requested/); assert.doesNotMatch(out['activity:c'].li, /confirmed|cancelled/i);
});

test('simulated and shadow rows carry their environment in the summary line, not only in the detail', () => {
  const {out} = rendered([event({id:'book:s', source_id:'book', execution_env:'simulated'}),
    event({id:'scan:h', source_id:'scan', execution_env:'shadow', observed_at:'2026-09-28T15:00:01Z'}),
    event({id:'ledger:n', source_id:'ledger', execution_env:null, observed_at:'2026-09-28T15:00:02Z'})]);
  assert.match(out['book:s'].summary, /simulated/); assert.equal(out['book:s'].rows.Execution, 'simulated');
  assert.match(out['scan:h'].summary, /shadow/); assert.equal(out['scan:h'].rows.Execution, 'shadow');
  assert.doesNotMatch(out['ledger:n'].summary, /not supplied/);
  assert.doesNotMatch(out['book:s'].summary + out['scan:h'].summary, /\bpaper\b|\bdemo\b/);
});

test('stale, error and unavailable sources are each a coverage gap; nothing renders as an all-clear', () => {
  const src = status => ({id:`src-${status}`, status, as_of:null, error_code:null});
  for (const status of ['stale', 'error', 'unavailable']) {
    const s = state(); s.ingest(page([], {sources:[src('ok'), src(status)]}));
    const html = notificationPanelHtml(s.snapshot());
    assert.match(html, /1 of 2 sources has gaps/, status);
    assert.match(html, new RegExp(`nt-source-${status}">${status}<`));
  }
  const none = state(); none.ingest(page([], {sources:[]}));
  assert.match(notificationPanelHtml(none.snapshot()), /Source coverage not supplied/);
  const ok = state(); ok.ingest(page([]));
  const html = notificationPanelHtml(ok.snapshot());
  assert.match(html, /1 source reporting/); assert.match(html, /Coverage is limited to the supplied sources/);
  assert.doesNotMatch(html, /all clear|all systems|no issues|healthy/i);
});

test('only new, unread actionable or critical events raise attention; informational and already-read ones do not', () => {
  const values = new Map(), shared = {getItem:k => values.get(k) ?? null, setItem:(k, v) => values.set(k, v)};
  const later = (id, severity) => event({id:`jobs:${id}`, source_id:'jobs', category:'system', type:'job_failing', severity, observed_at:'2026-09-28T15:05:00Z'});
  const read = later('read', 'critical');
  // Another tab of the same origin/service/account already read this event.
  const other = createNotificationState({origin:'https://desk.example', storage:shared}); other.ingest(page([read]));
  other.markRead(other.snapshot().items.map(e => e.key));
  const s = createNotificationState({origin:'https://desk.example', storage:shared});
  s.ingest(page([event({id:'jobs:base', source_id:'jobs', category:'system', type:'job_failing'})]));
  assert.deepEqual(s.ingest(page([later('info', 'info')])), []);
  assert.deepEqual(s.ingest(page([read, later('crit', 'critical'), later('act', 'actionable')])).map(e => e.id).sort(), ['jobs:act', 'jobs:crit']);
});

test('marking read issues no request: read state never reaches the backend or an order', async () => {
  const clock = timers(), calls = [], s = state();
  const c = createNotificationController({state:s, ...clock, fetcher:async (url, options) => { calls.push({url, options}); return response(page([event()])); }});
  c.start(); await turn();
  c.markRead(c.snapshot().items.map(e => e.key));
  assert.equal(c.snapshot().unread, 0); assert.equal(calls.length, 1);
  assert.ok(calls.every(x => x.options.method === 'GET' && x.url.startsWith('/api/notifications?')));
  c.stop();
});

test('failure backoff doubles from 30 s and is capped at five minutes', async () => {
  const clock = timers(), s = state(), waits = [];
  const c = createNotificationController({state:s, ...clock, fetcher:async () => ({ok:false, status:404})});
  c.start(); await turn();
  for (let i = 0; i < 7; i++) {
    const [[id, {fn, ms}]] = [...clock.pending].filter(([, t]) => t.ms !== 10000);
    waits.push(ms); clock.pending.delete(id); fn(); await turn();
  }
  assert.deepEqual(waits, [60000, 120000, 240000, 300000, 300000, 300000, 300000]);
  assert.equal(c.snapshot().error, 'unavailable'); c.stop();
});

test('a burst arriving in the middle of a catch-up walk leaves no gaps and no duplicate rows', async () => {
  const at = i => new Date(Date.parse(time) + i * 1000).toISOString();
  const feed = n => Array.from({length:n}, (_, i) => event({id:`ledger:alpaca-strategy:q-${i + 1}`, observed_at:at(i + 1)})).reverse();
  let retained = feed(120);
  const serve = cursor => {
    const start = cursor === null ? 0 : retained.findIndex(e => e.id === cursor) + 1;
    const rows = retained.slice(start, start + 50);
    return page(rows, {generated_at:at(retained.length), next_cursor:start + rows.length < retained.length ? rows.at(-1).id : null});
  };
  const clock = timers(), s = state();
  const c = createNotificationController({state:s, ...clock, fetcher:async url => response(serve(new URL(url, 'https://x').searchParams.get('cursor')))});
  c.start(); await turn();
  await c.refresh({older:true});        // 100 of 120 loaded
  retained = feed(260); await c.refresh(); // 140 new rows land mid-walk
  for (let pages = 0; c.snapshot().nextCursor && pages < 12; pages++) { await c.refresh({older:true}); await c.refresh(); }
  const ids = c.snapshot().items.map(e => e.id);
  assert.equal(ids.length, new Set(ids).size, 'no duplicate rows');
  assert.deepEqual(new Set(ids), new Set(retained.map(e => e.id)), 'every retained event reachable');
  assert.equal(c.snapshot().nextCursor, null); c.stop();
});

test('evidence links are internal hash routes only, whatever the anchor holds', () => {
  for (const anchor of ['javascript:alert(1)', 'https://evil.test/x', '//evil.test', '../../etc', null]) {
    const href = notificationTarget({tab:'execution', anchor});
    assert.match(href, /^#execution(\/[^:/]*)?$/, String(anchor));
  }
  for (const tab of ['javascript:alert(1)', 'https://evil.test', 'constructor', '__proto__', 'markets']) assert.equal(notificationTarget({tab, anchor:null}), null, tab);
});

test('position incidents preserve severity, source time and supplied evidence destination without execution claims', () => {
  const kinds = [['stop_near', 'Stop near'], ['stop_through', 'Stop through'], ['kill_near', 'Loss limit near'],
    ['plan_change_held', 'Held position plan changed'], ['stale_market_order', 'Order on an old price'], ['target_unfilled', 'Target not filled']];
  for (const [type, label] of kinds) {
    const e = event({id: 'positions:' + type, source_id: 'positions', category: 'positions', type, severity: 'actionable',
      qty: null, side: null, target: {tab: 'desk', anchor: 'positions'}, incident_state: 'open', incident_id: type});
    const {out} = rendered([e]); const row = out[e.id];
    assert.ok(row.summary.includes(label)); assert.match(row.summary, /Heads-up/);
    assert.match(row.li, /href="#desk\/positions"/); assert.equal(row.rows.Incident, 'open');
    assert.doesNotMatch(row.summary, /Fill recorded|Order submitted|resolved/);
  }
});

test('overnight estimates are labelled in collapsed rows with time; grouped stops preserve first-recorded stale-mark story', () => {
  const {out} = rendered([
    event({id: 'positions:estimate', source_id: 'positions', category: 'positions', type: 'kill_near', status: 'estimate', symbol: null, severity: 'critical',
      message: 'crypto-trend-basket: estimated drawdown -21.3%; estimate at 21:31 UTC; kill checks only at the session, on closes'}),
    event({id: 'positions:group', source_id: 'positions', category: 'positions', type: 'stop_near', symbol: null, strategy: 'crypto-trend-basket',
      message: '13 of 22 coins through daily-close stops, 30 min to close; 2 not in plan; BONK stale mark, last trade 4 h ago'}),
  ], 'positions');
  const est = out['positions:estimate'], group = out['positions:group'];
  assert.match(est.summary, /Loss limit near · estimate/); assert.match(est.summary, new RegExp(`datetime="${time}"`));
  assert.equal(est.rows.Basis, 'Estimate; separate from the session loss limit reading'); assert.ok(!('Source status' in est.rows));
  assert.match(est.li, /estimate at 21:31 UTC/); assert.match(est.li, /not a live update/);
  assert.match(group.summary, /Strategy stops near/); assert.match(group.summary, /crypto-trend-basket/);
  assert.match(group.li, /13 of 22.*2 not in plan.*stale mark/); assert.match(group.li, /Recorded when this incident opened/);
});

test('legacy per-coin stop and rule-kill labels remain distinct from estimates; future kinds remain generic', () => {
  const {out} = rendered([
    event({id: 'positions:coin', source_id: 'positions', category: 'positions', type: 'stop_through', symbol: 'SOL/USD'}),
    event({id: 'positions:rule', source_id: 'positions', category: 'positions', type: 'kill_near', status: null}),
    event({id: 'positions:future', source_id: 'positions', category: 'positions', type: 'future_kind', status: 'estimate', symbol: null}),
  ]);
  assert.match(out['positions:coin'].summary, /Stop through · SOL\/USD/); assert.doesNotMatch(out['positions:coin'].summary, /Sleeve stops/);
  assert.match(out['positions:rule'].summary, /Loss limit near/); assert.doesNotMatch(out['positions:rule'].summary, /estimate/);
  assert.match(out['positions:future'].summary, /Recorded event/); assert.doesNotMatch(out['positions:future'].summary, /estimate|Loss limit near|Sleeve stops/);
});
