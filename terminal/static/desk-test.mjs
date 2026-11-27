// Desk (home page prototype): the blotter, the timeline, the next actions and the cited briefing.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import {chartFactsMarkup, referenceLines, positionIdeas, ideaLevels} from './charts.js';
// Panels that left the Desk (docs/product/ui-spec.md "Tidy rules"): these assertions follow them to their new homes.
// The bot-activity timeline is no longer a panel: its events are the orders and fills on Trades and the errors on System.
// D.timeline still builds them for the briefing, so these tests read its text fields.
const timelineText = (tl, next = []) => [...tl, ...next].map(x => [x.text, x.full, x.why, ...(Array.isArray(x.detail) ? x.detail : [x.detail])].filter(Boolean).join(' | ')).join('\n');
const deskAndHomes = (d, data = {}, ui = {}) => DV.deskPage(d, data, ui) + DV.systemHomes(d, data) + DV.researchHomes(d, data);

const now = '2026-09-26T10:00:00Z';  // 13:00 in Israel
M.setNow(() => Date.parse(now));
const desk = () => ({
  at: now,
  accounts: {
    alpaca_strategy: {status: 'current', asOf: now, equity: 100000, dayChangeUSD: -31.5, day_parts:{since:'2026-09-25T20:00:00Z'}},
    positions_index: [
      {symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 17, market_value: 13113, cost_basis: 13055, unrealized_pl: 58, unrealized_intraday_pl: 0, owners: ['etf-sma-trend'], sl: null, current_price: 771.35},
      {symbol: 'BTCUSD', asset_class: 'crypto', side: 'long', qty: 0.07, market_value: 5929, cost_basis: 5966, unrealized_pl: -37, unrealized_intraday_pl: -1.06, owners: ['crypto-trend', 'crypto-trend-basket'], sl: 79379, current_price: 84056},
      {symbol: 'MSFT', asset_class: 'us_equity', side: 'long', qty: 3, market_value: 1549, cost_basis: 1549.32, unrealized_pl: -0.81, unrealized_intraday_pl: 0, owners: ['ai-ideas'], sl: null, current_price: 516.17},
    ],
    kalshi_demo: {at: now, balance: {total_usd: 861.93}, positions: [{ticker: 'KXPAYROLLS-26SEP-T100000', name: 'Will above 100000 jobs be added?', side: 'YES', contracts: 45, avg_price: 0.39, mark: 0.06, value: 2.7, pnl: -14.85, close_time: '2026-10-02T12:29:00Z'}]},
    okx_demo: {env: 'demo', at: now, equity: 5000, day_pl: null, open_pl: -0.4, keys: true, positions: [{symbol: 'BTC-USDT-SWAP', side: 'long', qty: 0.0035, avg: 83919.9, mark: 83980, value: 293.9, pnl: 0.21, owners: ['crypto-trend', 'crypto-trend-basket']}]},
    ai_ideas: {ideas: {msft: {symbol: 'MSFT', venue: 'alpaca', status: 'open', side: 'long', entry_price: 516.44, stop_pct: 4, target_pct: 7, horizon_days: 10, horizon_from: '2026-09-25T15:16:10Z', thesis: 'news drift', sources: ['https://example.com/a']}}},
  },
  book: {exposure: [{underlying: 'BTC', net_usd: 6220, legs: [{venue: 'alpaca', alpha: 'crypto-trend', instrument: 'spot', usd: 5307}, {venue: 'alpaca', alpha: 'crypto-trend-basket', instrument: 'spot', usd: 622},
    {venue: 'okx', alpha: 'crypto-trend', instrument: 'perp', usd: 263}, {venue: 'okx', alpha: 'crypto-trend-basket', instrument: 'perp', usd: 31}]}]},
  ledger: {open: [{venue: 'alpaca', symbol: 'SPY', opened_at: '2026-09-25T14:41:40Z'}, {venue: 'alpaca', symbol: 'BTC/USD', opened_at: '2026-09-25T10:25:39Z'}]},
  plan: {value: {session_at: '2026-09-28T10:00:00-04:00', orders: [{symbol: 'SPY', qty: '3', side: 'sell', sleeves: [{name: 'etf-sma-trend'}], why: 'etf-sma-trend: +6.3% above 150d SMA'}],
    crypto: {session_at: '2026-09-27T00:10:00+00:00', orders: [{symbol: 'BTC/USD', side: 'buy', notional: '799.63', sleeves: [{name: 'crypto-trend'}], why: 'crypto-trend: 112d momentum +38%'}]}}},
  analyst: {reviews: {at: '2026-09-25T20:42:23Z', summary: 'Watch VNQ.', items: [{symbol: 'VNQ', verdict: 'watch', why: 'below its SMA'}, {symbol: 'SPY', verdict: 'keep', why: 'ok'}]}},
  brief: {source: 'data', headline: 'Neutral'},
});

const aiHolding = (ideas, position = {}) => ({accounts: {
  positions_index: [{symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 1, current_price: 94, owners: ['ai-ideas'], ...position}],
  ai_ideas: {ideas},
}, plan: {value: {orders: [], session_at: '2026-10-12T13:30:00Z'}}});
const bookedIdea = extra => ({symbol: 'SPY', venue: 'alpaca', status: 'open', side: 'long', entry_price: 100,
  stop_pct: 5, target_pct: 10, horizon_days: 5, horizon_from: '2026-10-08T15:00:00Z', ...extra});

test('ambiguous booked AI ideas supply no position stop, target or horizon, while both idea cards remain visible', () => {
  const d = aiHolding({first: bookedIdea(), second: bookedIdea({entry_price: 80})});
  const p = M.allPositions(d)[0], row = D.blotter(d).rows[0];
  assert.deepEqual([p.stop, row.stop, row.target, row.next.horizon ?? null], [null, null, null, null]);
  assert.deepEqual(M.aiLevels(d, 'SPY', ['ai-ideas'], 'long', 'us_equity'), {});
  const ideas = positionIdeas(d, 'SPY', p.owners, p.side, p.cls);
  assert.deepEqual(ideas.map(i => i.id), ['first', 'second']);
  assert.deepEqual(ideas.map(i => ideaLevels(i).stop), [95, 76]);
  const html = chartFactsMarkup({kind: 'alpaca'}, {ideas});
  assert.ok(html.includes('Saved idea first') && html.includes('Saved idea second'));
  d.accounts.positions_index[0].sl = 92;
  assert.deepEqual([M.allPositions(d)[0].stop, D.blotter(d).rows[0].stop], [92, 92], 'the broker stop remains authoritative even with ambiguous AI records');
});

test('Desk AI levels and horizons use one explicitly scoped held idea and preserve shared ownership and broker stops', () => {
  for (const status of ['open', 'exiting']) for (const side of ['long', 'short']) {
    const d = aiHolding({held: bookedIdea({status, side})}, {side});
    const row = D.blotter(d).rows[0], levels = ideaLevels(positionIdeas(d, 'SPY', ['ai-ideas'], side)[0]);
    assert.deepEqual([row.stop, row.target], status === 'open' ? [levels.stop, levels.target] : [null, null]);
    if (status === 'open') {
      assert.equal(row.next.horizon, true); assert.equal(row.next.at, '2026-10-13T15:00:00.000Z');
    } else {
      assert.equal(M.allPositions(d)[0].stop, null);
      assert.deepEqual(M.aiLevels(d, 'SPY', ['ai-ideas'], side, 'us_equity'), {});
      assert.equal(row.next.text, 'exit in progress'); assert.equal(row.next.horizon, undefined);
    }
    d.accounts.positions_index[0].sl = 92;
    assert.equal(D.blotter(d).rows[0].stop, 92);
    d.accounts.positions_index[0].owners.push('etf-sma-trend');
    const shared = D.blotter(d).rows[0];
    assert.deepEqual([shared.stop, shared.target, shared.next.horizon ?? null], [92, null, null]);
    assert.equal(positionIdeas(d, 'SPY', shared.owners, side).length, 1);
  }
});

test('unknown or foreign AI provenance cannot supply Desk levels or an exit horizon', () => {
  for (const patch of [{status: 'pending'}, {status: 'closed'}, {status: null}, {venue: 'okx'}, {venue: null},
    {side: 'short'}, {side: null}, {entry_price: null}, {entry_price: 0}]) {
    const d = aiHolding({held: bookedIdea(patch)}), row = D.blotter(d).rows[0];
    assert.deepEqual([row.stop, row.target, row.next.horizon ?? null], [null, null, null], JSON.stringify(patch));
  }
  const d = aiHolding({});
  d.ai_ideas = {open: [bookedIdea()]}; // an old side channel is not the booked account record
  assert.deepEqual([D.blotter(d).rows[0].stop, D.blotter(d).rows[0].target], [null, null]);
});

test('AI record ambiguity survives invalid prices', () => {
  const d = aiHolding({held: bookedIdea(), incomplete: bookedIdea({entry_price: null})});
  assert.deepEqual([D.blotter(d).rows[0].stop, D.blotter(d).rows[0].target, D.blotter(d).rows[0].next.horizon ?? null], [null, null, null]);
});

test('AI exit horizons require a valid deadline or positive duration on the selected held record', () => {
  for (const patch of [{horizon_days: null}, {horizon_days: 0}, {horizon_days: -1}, {horizon_days: 1e300},
    {horizon_from: 'invalid'}, {flatten_by: 'invalid'}]) {
    const d = aiHolding({held: bookedIdea(patch)}), row = D.blotter(d).rows[0];
    assert.equal(row.next.horizon, undefined, JSON.stringify(patch));
    assert.match(chartFactsMarkup({kind: 'alpaca'}, {ideas: positionIdeas(d, 'SPY', ['ai-ideas'], 'long')}), /Planned exit<\/dt><dd class="">Unknown/);
  }
  const d = aiHolding({held: bookedIdea({flatten_by: '2026-10-08T19:50:00Z', horizon_days: null})});
  assert.equal(D.blotter(d).rows[0].next.at, '2026-10-08T19:50:00.000Z');
  assert.match(chartFactsMarkup({kind: 'alpaca'}, {ideas: positionIdeas(d, 'SPY', ['ai-ideas'], 'long')}), /2026-10-08T19:50:00Z/);
});
const orders = [
  {symbol: 'BTC/USD', side: 'buy', status: 'filled', filled_qty: '0.0023', filled_avg_price: '84063', submitted_at: '2026-09-26T00:11:03Z', asset_class: 'crypto', tag: 'strategy'},
  {symbol: 'XTZ/USD', side: 'sell', status: 'filled', filled_qty: '228.7', filled_avg_price: '0.33', submitted_at: '2026-09-26T00:11:06Z', asset_class: 'crypto', tag: 'strategy'},
  {symbol: 'WIF/USD', side: 'buy', status: 'canceled', filled_qty: '0', filled_avg_price: null, submitted_at: '2026-09-26T00:11:05Z', asset_class: 'crypto', tag: 'strategy'},
  {symbol: 'SPY', side: 'buy', status: 'filled', filled_qty: '17', filled_avg_price: '767.95', submitted_at: '2026-09-25T14:41:40Z', asset_class: 'us_equity', tag: 'strategy'},  // yesterday
];

// Synthetic submission reports exercise #795's contract; broker rows alone establish fills.
const session799Now = Date.parse('2026-10-09T18:00:00Z');
const session799Order = (symbol, extra = {}) => ({symbol, side:'sell', asset_class:'crypto', status:'filled',
  submitted_at:'2026-10-09T00:11:00Z', filled_qty:'1', filled_avg_price:'10',
  client_order_id:`lab-2026-10-09-crypto-0010-${symbol.replace('/','')}`, ...extra});
const session799Report = extra => ({id:'2026-10-09-crypto', at:'2026-10-09T00:10:00Z', session:'crypto',
  attempted:15, accepted:14, filled:14, unknown:[], rejected:[{symbol:'PEPE/USD', side:'sell', qty:'1000', http:403, status:'rejected',
    client_order_id:'lab-2026-10-09-crypto-0010-PEPEUSD', error:'insufficient balance'}], ...extra});
function session799Read(report, rows = []) {
  const d={accounts:{alpaca_orders:rows, recent_runs:report ? [report] : []}}, tl=D.timeline({desk:d,orders:rows},session799Now);
  const did=D.briefing({desk:d,b:D.blotter(d),tl,next:[]},session799Now).sentences.find(s=>s.k==='Bot did').parts.join('');
  return {d,tl,did,answer:M.executionAnswer(d,session799Now)[0]};
}
test('#799 primary summary, timeline and execution retain the refused fifteenth attempt', () => {
  const rows=Array.from({length:14},(_,i)=>session799Order(`COIN${i}/USD`));
  const r=session799Read(session799Report(),rows);
  for(const text of [r.did,r.tl.find(x=>x.session).text,r.answer.text]) {
    assert.match(text,/15 attempted.*14 accepted.*14 filled.*1 refused \(PEPE\)/);
    assert.doesNotMatch(text,/14\/14/);
  }
  assert.match(r.tl.find(x=>x.session).detail.join(' '),/PEPE.*HTTP 403.*insufficient balance/);
  assert.match(timelineText(r.tl,[],r.d),/1 refused \(PEPE\)/);
});
test('#799 rejection-only sessions remain visible even before the broker list loads', () => {
  const report=session799Report({attempted:1,accepted:0}), r=session799Read(report);
  for(const text of [r.did,r.tl.find(x=>x.session)?.text || '',r.answer.text]) assert.match(text,/1 attempted.*0 accepted.*0 filled.*1 refused \(PEPE\)/);
  const pending=D.timeline({desk:{accounts:{last_run:report}},orders:null},session799Now);
  assert.match(pending.find(x=>x.session)?.text || '',/fills unavailable.*1 refused \(PEPE\)/);
});
test('#799 partial fills and uncertain submissions stay separate; exact broker IDs resolve uncertainty once', () => {
  const error={symbol:'ETH/USD',side:'sell',client_order_id:'lab-2026-10-09-crypto-0010-ETHUSD',status:'unknown',http:null,error:'timeout'};
  const report=session799Report({attempted:3,accepted:2,rejected:[],unknown:[error]});
  const rows=[session799Order('BTC/USD'),session799Order('SOL/USD',{status:'partially_filled',filled_qty:'.2'})];
  const unresolved=session799Read(report,rows);
  for(const text of [unresolved.did,unresolved.answer.text]) {
    assert.match(text,/3 attempted.*2 accepted.*1 filled.*1 partial.*1 unknown \(ETH\)/);
    assert.doesNotMatch(text,/refused|rejected/);
  }
  const matched=session799Order('ETH/USD'); matched.ref=matched.client_order_id; delete matched.client_order_id;
  const resolved=session799Read(report,[...rows,matched,matched]);
  for(const text of [resolved.did,resolved.answer.text]) {
    assert.match(text,/3 attempted.*2 accepted at submission.*2 filled.*1 partial/);
    assert.doesNotMatch(text,/1 unknown|refused/);
  }
  assert.match(resolved.tl.find(x=>x.session).detail.join(' '),/ETH.*submission error.*broker.*filled/);
});
test('#799 exact run identity keeps old crypto refusals after US open and separates delayed orders and stops', () => {
  const crypto=session799Report({attempted:3,accepted:2}), us=session799Report({id:'2026-10-09-open',session:'open',at:'2026-10-09T14:00:00Z',attempted:1,accepted:1,rejected:[]});
  const rows=[session799Order('BTC/USD'),session799Order('ETH/USD',{submitted_at:'2026-10-09T00:20:00Z'}),
    session799Order('SPY',{asset_class:'us_equity',client_order_id:'lab-2026-10-09-open-SPY',submitted_at:'2026-10-09T14:00:01Z'}),
    session799Order('PEPE/USD',{client_order_id:'lab-stop-202610090011-trend-PEPEUSD'}),
    session799Order('PEPE/USD',{client_order_id:'lab-rec-2026-10-09-0011-PEPEUSD'}),
    session799Order('PEPE/USD',{client_order_id:'probe-crypto-PEPEUSD'})];
  const d={accounts:{recent_runs:[us,crypto],last_run:us,alpaca_orders:rows}};
  const sessions=D.timeline({desk:d,orders:rows},session799Now).filter(x=>x.session);
  assert.equal(sessions.length,4);
  const c=sessions.find(x=>x.session.kind==='session' && x.session.cls==='crypto');
  assert.match(c.text,/3 attempted.*2 accepted.*2 filled.*1 refused \(PEPE\)/);
  assert.match(M.executionAnswer(d,session799Now)[0].text,/Last US session 17:00 IL: 1 order, filled/);
});
test('#799 same symbol and nearby time never attach an unrelated broker order to a rejected run', () => {
  const rows=[session799Order('PEPE/USD',{client_order_id:'lab-2026-10-08-crypto-0010-PEPEUSD'}),
    session799Order('PEPE/USD',{client_order_id:'user-PEPE'})];
  const r=session799Read(session799Report({attempted:1,accepted:0}),rows);
  const refused=r.tl.filter(x=>x.session).find(x=>/1 refused/.test(x.text));
  assert.match(refused?.text || '',/1 attempted.*0 accepted.*0 filled.*1 refused \(PEPE\)/);
});
test('#799 legacy or incomplete reports expose observed counts and unknown attempt totals', () => {
  for(const report of [null,session799Report({attempted:null,accepted:null,rejected:null})]) {
    const r=session799Read(report,[session799Order('BTC/USD'),session799Order('ETH/USD',{status:'partially_filled',filled_qty:'.2'})]);
    for(const text of [r.did,r.tl.find(x=>x.session).text,r.answer.text]) assert.match(text,/1\/2 filled \(observed\), 1 partial.*attempts unknown/);
  }
});
test('#799 submission counts never infer fills when broker rows are missing', () => {
  const report=session799Report({attempted:2,accepted:2,rejected:[]}), r=session799Read(report,[]);
  assert.match(r.did,/2 attempted.*2 accepted.*0 filled \(observed\)/);
  assert.equal(M.executionAnswer({accounts:{last_run:report}},session799Now)[0].text.includes('fills unavailable'),true);
});
test('#799 reported refusal details are escaped and compatibility outcomes never turn unknown into refused', () => {
  const error={symbol:'PEPE/USD',client_order_id:'lab-2026-10-09-crypto-0010-PEPEUSD',outcome:'unknown',error:'timeout <img src=x onerror=alert(1)>'};
  const r=session799Read(session799Report({attempted:1,accepted:0,rejected:[error]}));
  assert.match(r.did,/1 unknown \(PEPE\)/); assert.doesNotMatch(r.did,/refused/);
});
test('#799 an unknown submission resolved to a broker rejection remains visible once; canceled partial fills stay partial', () => {
  const pending={symbol:'ETH/USD',client_order_id:'lab-2026-10-09-crypto-0010-ETHUSD',status:'unknown',error:'timeout'};
  const report=session799Report({attempted:2,accepted:1,rejected:[],unknown:[pending]});
  const r=session799Read(report,[session799Order('ETH/USD',{status:'rejected',filled_qty:'0',filled_avg_price:null}),
    session799Order('SOL/USD',{status:'canceled',filled_qty:'.2'})]);
  for(const text of [r.did,r.answer.text]) {
    assert.match(text,/2 attempted.*1 accepted.*0 filled \(observed\), 1 partial; 1 broker-rejected \(ETH\)/);
    assert.doesNotMatch(text,/unknown|refused|2 filled|broker-canceled/);
  }
  assert.match(r.tl.find(x=>x.session).detail.join(' '),/ETH.*broker order now rejected.*SOL.*partial fill; broker canceled/);
  assert.equal(r.tl.filter(x=>x.text.startsWith('Orders ended without fills:')).length,1);
});
// Reconciler reports (RECON339, accounts.recent_reconciles): their own labelled sessions, joined to broker rows only by
// the report's exact lab-rec-<day>-<HHMM>- client ID prefix. The HHMM is New York time; the time shown is report.at.
const recNow = Date.parse('2026-10-05T18:00:00Z');
const recRow = (symbol, ref, extra = {}) => ({ref, symbol, side:'sell', qty:3, notional:null, filled_qty:3, filled_avg_price:526.08,
  status:'filled', type:'market', time_in_force:'day', submitted_at:'2026-10-05T14:50:03.541084Z', filled_at:'2026-10-05T14:50:04Z',
  tag:'strategy', asset_class:'us_equity', ...extra});
const recReport = extra => ({id:'2026-10-05-reconcile-1049', at:'2026-10-05T14:49:02+00:00', session:'reconcile', executed:true,
  orders:2, attempted:2, accepted:1, unknown:[], rejected:[{symbol:'BMY', side:'sell', qty:'34', notional:null,
    client_order_id:'lab-rec-2026-10-05-1049-BMY', http:403, status:'rejected', error:'HTTP 403: refused in this test'}], ...extra});
const recOpen = {id:'2026-10-05-open', at:'2026-10-05T14:00:30+00:00', session:'open', executed:true, orders:1, attempted:1, accepted:1, rejected:[], unknown:[]};
const recRows = () => [recRow('MSFT','lab-rec-2026-10-05-1049-MSFT'),
  recRow('SPY','lab-2026-10-05-open-SPY',{side:'buy',qty:2,filled_qty:2,filled_avg_price:670,submitted_at:'2026-10-05T14:00:41Z'})];
const recLog = {id:'r1049', at:'2026-10-05T14:50:03+00:00', kind:'trade', venue:'alpaca', data:{run:'2026-10-05-reconcile-1049', venue:'alpaca', symbols:['BMY','MSFT']},
  message:'reconcile session: submitted 2 orders: sell 34 BMY, sell 3 MSFT (1 rejected: BMY sell 34: rejected, HTTP 403: refused in this test)'};
function recRead(accounts, rows = recRows(), activity = []) {
  const d={accounts:{recent_runs:[recOpen], last_run:recOpen, alpaca_orders:rows, ...accounts}};
  const tl=D.timeline({desk:d, orders:rows, activity}, recNow);
  const did=D.briefing({desk:d, b:D.blotter(d), tl, next:[]}, recNow).sentences.find(s=>s.k==='Bot did').parts.join('');
  return {d, tl, did, sessions:tl.filter(x=>x.session), html:timelineText(tl,[],d), answer:M.executionAnswer(d,recNow)[0]};
}
test('RECON339 a reconcile report renders as its own labelled session with its refusal and its exact broker fill', () => {
  const r=recRead({recent_reconciles:[recReport()]});
  const rec=r.sessions.filter(x=>x.session.kind === 'reconcile');
  assert.equal(rec.length,1);
  assert.equal(rec[0].session.id,'2026-10-05-reconcile-1049');
  assert.match(rec[0].text,/^Reconciliation: 2 attempted, 1 accepted at submission, 1 filled \(observed\); 1 refused \(BMY\): sold MSFT for /);
  assert.doesNotMatch(rec[0].text,/2 filled|unknown/);
  assert.equal(rec[0].level,'warn');
  assert.match(rec[0].why,/reconciler run.*separate from the scheduled sessions/);
  assert.match(rec[0].full,/acceptance is not a fill/);
  assert.match(rec[0].detail.join(' · '),/BMY sell: refused \(HTTP 403\) · HTTP 403: refused in this test · S MSFT \$1,578 @ 526\.08$/);
  assert.deepEqual(rec[0].session.orders.map(o=>o.ref),['lab-rec-2026-10-05-1049-MSFT']);
  assert.match(r.did,/reconciliation 2 attempted, 1 accepted at submission, 1 filled \(observed\); 1 refused \(BMY\)/);
  assert.match(r.html,/Reconciliation: 2 attempted, 1 accepted at submission, 1 filled \(observed\); 1 refused \(BMY\)/);
  // Not merged into the same day's scheduled session, and never taken as the last scheduled session.
  const open=r.sessions.find(x=>x.session.kind === 'session');
  assert.match(open.text,/^US session: 1 attempted, 1 accepted at submission, 1 filled \(observed\): bought 1 symbol/);
  assert.doesNotMatch(open.text + open.detail.join(' '),/BMY|MSFT|refused/);
  assert.deepEqual(open.session.orders.map(o=>o.ref),['lab-2026-10-05-open-SPY']);
  assert.match(r.answer.text,/^Last US session 17:00 IL: 1 order, filled$/);
  // One session per report: the accepted MSFT order is counted once, not again as a broker-only reconciliation.
  assert.equal(r.tl.filter(x=>/^Reconciliation/.test(x.text)).length,1);
  assert.equal(r.sessions.flatMap(x=>x.session.orders).filter(o=>o.symbol === 'MSFT').length,1);
  assert.equal(r.sessions.length,2);
});
test('RECON339 report.at drives the time; the New York HHMM in the id is never read as a clock', () => {
  const r=recRead({recent_reconciles:[recReport()]}), rec=r.sessions.find(x=>x.session.kind === 'reconcile');
  assert.equal(rec.at,'2026-10-05T14:49:02+00:00');
  assert.match(r.did,/17:49 IL reconciliation/);
  // Order: the reconciliation (report.at 14:49 UTC) is newer than the 14:00 open session, older than nothing else.
  assert.deepEqual(r.sessions.map(x=>x.session.kind),['reconcile','session']);
  // A report without a usable time is not placed at a time read from its id.
  for (const at of [null,'','10:49','not a time']) assert.equal(recRead({recent_reconciles:[recReport({at})]}).sessions.filter(x=>x.session.report?.session === 'reconcile').length,0,String(at));
});
test('RECON339 joins are exact: other HHMM, same symbol, other prefixes and unknown outcomes stay apart', () => {
  const unknown={symbol:'MSFT', side:'sell', qty:'3', notional:null, client_order_id:'lab-rec-2026-10-05-1049-MSFT', http:null, status:'unknown', error:'URLError: timed out'};
  const rows=[...recRows(), recRow('MSFT','lab-rec-2026-10-05-1117-MSFT',{submitted_at:'2026-10-05T15:17:09Z'}),
    recRow('BMY','user-BMY',{submitted_at:'2026-10-05T14:50:10Z',qty:34,filled_qty:34,filled_avg_price:58.58})];
  const r=recRead({recent_reconciles:[recReport({accepted:0,unknown:[unknown]})]}, rows);
  const rec=r.sessions.find(x=>x.session.report?.session === 'reconcile');
  // The exact unknown client ID resolves to its broker order once; the BMY refusal is not resolved by user-BMY.
  assert.match(rec.text,/^Reconciliation: 2 attempted, 0 accepted at submission, 1 filled \(observed\); 1 refused \(BMY\)/);
  assert.doesNotMatch(rec.text,/unknown/);
  assert.match(rec.detail.join(' '),/MSFT: submission error; exact broker order now filled/);
  assert.deepEqual(rec.session.orders.map(o=>o.ref),['lab-rec-2026-10-05-1049-MSFT']);
  // 11:17's order has no report here: it stays today's broker-only reconciliation; user-BMY is a broker order.
  const legacy=r.sessions.filter(x=>x.session.kind === 'reconcile' && !x.session.report);
  assert.deepEqual(legacy.map(x=>x.session.orders.map(o=>o.ref)),[['lab-rec-2026-10-05-1117-MSFT']]);
  assert.match(legacy[0].text,/^Reconciliation: 1\/1 filled \(observed\); attempts unknown/);
  assert.deepEqual(r.sessions.filter(x=>x.session.kind === 'unknown').map(x=>x.session.orders.map(o=>o.ref)),[['user-BMY']]);
  // An unresolved unknown stays unknown, never refused.
  const u=recRead({recent_reconciles:[recReport({rejected:[],accepted:1,unknown:[{...unknown,symbol:'GLD',client_order_id:'lab-rec-2026-10-05-1049-GLD'}]})]});
  const urec=u.sessions.find(x=>x.session.kind === 'reconcile');
  assert.match(urec.text,/2 attempted, 1 accepted at submission, 1 filled \(observed\); 1 unknown \(GLD\)/);
  assert.doesNotMatch(urec.text,/refused/);
  assert.match(urec.detail.join(' '),/GLD sell: submission outcome unknown · URLError: timed out/);
});
test('RECON339 the reconciler log row joins its report by exact run id; without the field today\'s Desk is unchanged', () => {
  const other={...recLog, id:'r1117', at:'2026-10-05T15:17:09+00:00', data:{run:'2026-10-05-reconcile-1117'}, message:'reconcile session: submitted 1 orders: sell 3 MSFT'};
  const r=recRead({recent_reconciles:[recReport()]}, recRows(), [recLog, other]);
  const rec=r.sessions.find(x=>x.session.kind === 'reconcile');
  assert.equal(rec.detail[0],'Attempted: sell 34 BMY, sell 3 MSFT');
  assert.equal(r.tl.filter(x=>x.id === 'tl-act-r1049').length,0);
  assert.equal(r.tl.filter(x=>x.id === 'tl-act-r1117').length,1);  // no report for 11:17: the log row stays as written
  // Absent, empty or malformed recent_reconciles: the same timeline, briefing and answer as before the field existed.
  const base=recRead({}, recRows(), [recLog, other]);
  for (const recent_reconciles of [[], null, 'x', [{...recReport(), session:'open'}], [{...recReport(), id:'2026-10-05-reconcile'}], [{...recReport(), executed:false}]]) {
    const same=recRead({recent_reconciles}, recRows(), [recLog, other]);
    assert.deepEqual(same.tl, base.tl, JSON.stringify(recent_reconciles));
    assert.equal(same.did, base.did); assert.equal(same.html, base.html); assert.deepEqual(same.answer, base.answer);
  }
  const legacy=base.sessions.find(x=>x.session.kind === 'reconcile');
  assert.equal(legacy.session.report, undefined);
  assert.match(legacy.text,/^Reconciliation: 1\/1 filled \(observed\); attempts unknown: sold MSFT for /);
  assert.equal(legacy.why,'account reconciliation order');
  assert.equal(base.tl.filter(x=>x.id === 'tl-act-r1049').length,1);
  // The field never changes the positions, the account totals or the scheduled session.
  const withField=recRead({recent_reconciles:[recReport()]});
  assert.deepEqual(D.blotter(withField.d), D.blotter(base.d));
  assert.deepEqual(withField.sessions.find(x=>x.session.kind === 'session'), base.sessions.find(x=>x.session.kind === 'session'));
});
const korders = [{at: '2026-09-26T00:11:20Z', kind: 'entry', scanner: 'cross_venue', ticker: 'KXPAYROLLS-26SEP-T100000', name: 'Will above 100000 jobs be added?', side: 'yes', contracts: 45, limit_price: 0.39, filled: 45, avg_price: 0.39, status: 'filled 45/45', reason: 'took the demo ask 0.39; edge 9.6c after fee', edge: 0.096}];
const activity = [
  {id: 'e1', at: '2026-09-26T00:05:02Z', kind: 'error', message: 'Kalshi demo: transfer $399.91 from shard 0 to 2 failed: kalshi demo POST /portfolio/x -> 400: {"error":{"code":"insufficient_balance","message":"'},
  {id: 'p1', at: '2026-09-26T01:00:00Z', kind: 'plan', message: 'New plan. US session 2026-09-28T10:00: sell 3 SPY; crypto session: 6 orders'},
  {id: 'p2', at: '2026-09-26T02:00:00Z', kind: 'plan', message: 'New plan. US session 2026-09-28T10:00: sell 3 SPY; crypto session: 6 orders'},
  {id: 'p3', at: '2026-09-26T03:00:00Z', kind: 'plan', message: 'New plan. US session 2026-09-28T10:00: sell 3 SPY; crypto session: 9 orders'},
  {id: 'o1', at: '2026-09-25T22:25:11Z', kind: 'trade', message: 'Perps (OKX demo): filled buy 0.35 BTC-USDT-SWAP at 83919.9 (mid 83920.7, -0.1 bp)'},
  {id: 's1', at: '2026-09-26T00:11:06Z', kind: 'trade', message: 'crypto session: submitted 3 orders: …'},
  {id: 'x1', at: '2026-09-26T09:00:00Z', kind: 'scan', message: 'Marked 6 AI forecasts'},
  {id: 'b1', at: '2026-09-26T08:00:00Z', kind: 'system', message: 'Bot started (source abc1234)'},
  {id: 'y1', at: '2026-09-25T10:00:00Z', kind: 'error', message: 'yesterday'},
];

test('blotter: one group per real account, demo perps apart and out of the total, stops, targets and next actions', () => {
  const b = D.blotter(desk());
  assert.deepEqual(b.groups.map(g => g.venue), ['alpaca', 'kalshi', 'okx']);
  const okx = b.groups.find(g => g.venue === 'okx');
  assert.ok(okx.demo && okx.rows.every(r => r.demo));
  assert.ok(!okx.inTotal && b.groups.filter(g => g.inTotal).every(g => !g.demo));  // the OKX demo perp is apart
  assert.equal(b.groups.find(g => g.venue === 'kalshi').day, null);  // Kalshi reports no day P&L: never a partial sum
  const msft = b.rows.find(r => r.symbol === 'MSFT');
  assert.ok(Math.abs(msft.stop - 516.44 * 0.96) < 1e-9 && Math.abs(msft.target - 516.44 * 1.07) < 1e-9);
  assert.equal(msft.next.text, 'exit');
  assert.equal(b.rows.find(r => r.symbol === 'SPY').next.text, 'planned sell 3');
  assert.equal(b.rows.find(r => r.symbol === 'BTCUSD').next.text, 'planned buy $799.63');
  assert.equal(b.rows.find(r => r.symbol === 'BTCUSD').name, 'BTC');
  assert.equal(b.rows.find(r => r.symbol === 'BTCUSD').age, '2026-09-25T10:25:39Z');
  assert.equal(b.rows.find(r => r.venue === 'kalshi').next.text, 'settles');
  assert.equal(b.rows.find(r => r.symbol === 'SPY').pct, 0.13113);
  // By strategy: a shared position shows under each owner with its part; demo perps keep their own group.
  const g = D.blotterByStrategy(desk(), null, b);
  assert.ok(g.find(x => x.title === 'crypto-trend').rows.some(r => r.symbol === 'BTCUSD' && r.value === 5307 && r.part));
  assert.equal(g[g.length - 1].venue, 'okx');
  assert.deepEqual(D.sortRows(b.groups[0].rows, {key: 'value', dir: 'asc'}).map(r => r.symbol), ['MSFT', 'BTCUSD', 'SPY']);
});

test('timeline: the served trading-day window, one line per session, plan changes only, errors honest, demo perps tagged', () => {
  const tl = D.timeline({desk: desk(), activity, orders, korders});
  const ses = tl.find(x => x.session);
  assert.match(ses.text, /Broker orders: 2\/3 filled \(observed\); attempts unknown; 1 broker-canceled \(WIF\): bought 1 coin for \$193\.34; sold XTZ for \$75\.47/);
  assert.ok(tl.some(x => /Orders ended without fills: WIF\/USD canceled/.test(x.text)));
  assert.ok(!tl.some(x => /^crypto session: submitted/.test(x.text)), 'the raw session line is replaced by the order list');
  const err = tl.find(x => x.level === 'error');
  assert.equal(err.text, 'Transfer $399.91 from shard 0 to 2 failed: insufficient_balance (HTTP 400)');
  assert.ok(!tl.some(x => x.text === 'yesterday'));
  assert.deepEqual(tl.filter(x => x.who === 'planner').map(x => x.text), ['Plan changed: crypto session 6 → 9 orders', 'Plan: US session 1 order, crypto session 6 orders']);
  const perp = tl.find(x => x.venue === 'okx');
  assert.ok(perp.demo); assert.equal(perp.text, 'Filled buy 0.35 BTC-USDT-SWAP at 83919.9'); assert.equal(perp.why, 'mid 83920.7, -0.1 bp');
  assert.match(tl.find(x => x.venue === 'kalshi' && x.who === 'Cross-venue').text, /^Bought 45 YES Nonfarm payrolls above 100,000/);
  assert.ok(!tl.some(x => x.kind === 'scan'));
  assert.match(tl.find(x => x.id === 'tl-restarts').text, /restarted 1 time in this window .*abc1234/);
});

test('briefing: every sentence carries numbers and a citation to a proving row; the AI analyst stays apart', () => {
  const d = desk(), b = D.blotter(d), tl = D.timeline({desk: d, activity, orders, korders}), next = D.nextActions(d, null, b);
  assert.deepEqual(next.filter(n => n.plan).map(n => n.id), ['nx-crypto', 'nx-us']);
  const br = D.briefing({desk: d, pulse: null, read: {regime: {label: 'neutral', score: 3, components: [{key: 'crypto', change: -0.08}]}}, b, tl, next, system: {sources: [{name: 'x', status: 'fresh'}]}});
  assert.ok(br.sentences.length >= 4 && br.sentences.length <= 7);
  for (const s of br.sentences) {
    const text = s.parts.join('');
    assert.match(text, /\d/, text);
    assert.doesNotMatch(text, /\b(mixed|notable|some|several|various)\b/i, text);
  }
  assert.ok(br.sentences.filter(s => s.cites.length).length >= br.sentences.length - 1);
  const ids = new Set([...b.rows.map(r => r.id), ...b.groups.map(g => g.id), ...tl.map(x => x.id), ...next.map(x => x.id), 'regime-link']);
  for (const c of br.cites) assert.ok(ids.has(c.id), `citation ${c.n} points at ${c.id}, which is not on the page`);
  const all = br.sentences.map(s => s.parts.join('')).join(' ');
  assert.match(all, /1 error in this window, the latest at 03:05/);
  assert.doesNotMatch(all, /Watch VNQ/);  // the analyst's words never enter the facts
  const html = DV.briefingPanel(br) + DV.aiPanel(D.aiAnalyst(d));
  assert.doesNotMatch(DV.briefingPanel(br), /class="bf-src"|>Holding<|>Moved<|>Next<\/b>/);
  assert.match(html, /class="v-panel d-ai"[\s\S]*AI analyst[\s\S]*opinion/);
  const blot = DV.blotterPanel(b, b.groups);
  assert.match(blot, /OKX demo<\/span>[\s\S]*Demo account — not counted in results/);
  assert.match(blot, /data-sort="value"/);
});

// ---------------------------------------------------------------- review fixes on #93 (QA e1e7908, risk 2d8d3bf)
import {readFileSync} from 'node:fs';
const css = readFileSync(new URL('./desk.css', import.meta.url), 'utf8');

test('#93 review 1: no cut text: blotter names, strategies, group and total labels and Next wrap; the demo tag is a badge; times fit', () => {
  // The cells that held cut text wrap instead of an ellipsis.
  assert.match(css, /\.blot td\.c-name, \.blot td\.c-strat, \.blot td\.c-next \{ white-space: normal;/);
  assert.match(css, /\.blot \.nmb \.nm, \.blot \.nmb \.g-l \{ overflow: visible; white-space: normal; text-overflow: clip;/);
  // The demo group's tag is the leading badge (full label from 1024 px, "demo" on a phone), never shrunk.
  const b = D.blotter(desk()), html = DV.blotterPanel(b, b.groups);
  assert.match(html.match(/<tr class="gsum[^"]*" id="grp-okx">[\s\S]*?<\/tr>/)[0], /<i class="nev lead" title="[^"]*"><span class="nev-l">Demo account — not counted in results<\/span><span class="nev-s">demo<\/span><\/i>/);
  // Next retains a readable wrapped column inside the scrollable portfolio table.
  assert.match(html, /<th class="p1 c-next" title="[^"]*" aria-sort/);
  assert.doesNotMatch(html, /data-w=/, 'no inline pixel widths: the table lays itself out');
  assert.match(html, /class="tbl-wrap desk-position-scroll" data-desk-scroll="positions" tabindex="0" role="region"/);
  // A timeline time is its day and clock parts; the column fits "02 Oct 15:29" and stacks on a phone.
});

test('#93 review 2: the briefing says why Kalshi orders did not fill, from each order\'s own status', () => {
  const orders = [
    {filled: 10, status: 'filled 10/10'},
    ...Array.from({length: 3}, () => ({filled: 0, status: 'cancelled after 3 min, filled 0/10'})),
    {filled: 0, status: 'cancelled after 10 min, filled 0/10'},
    ...Array.from({length: 4}, () => ({filled: 0, status: 'cancelled: crypto_fair may not trade now (inconclusive), filled 0/10'})),
    {filled: 0, status: 'resting, filled 0/10'},
  ];
  assert.deepEqual(D.unfilledSummary(orders), {n: 9, text: '4 cancelled unfilled after 3–10 min, 4 cancelled because crypto_fair may not trade now (inconclusive), 1 still resting'});
  assert.deepEqual(D.unfilledSummary([{filled: 0, status: 'cancelled after 3 min, filled 0/6'}]), {n: 1, text: '1 cancelled unfilled after 3 min'});
  // In the briefing: no fixed "3–10 min" when no order timed out.
  const d = desk(), ko = [{...korders[0]}, {at: '2026-09-26T00:30:00Z', kind: 'entry', scanner: 'crypto_fair', ticker: 'KXBTC-26SEP2519-B83850', side: 'no', contracts: 10, limit_price: 0.71, filled: 0,
    status: 'cancelled: crypto_fair may not trade now (inconclusive), filled 0/10', reason: 'bid', edge: 0.05}];
  const b = D.blotter(d), tl = D.timeline({desk: d, orders, korders: ko}), next = D.nextActions(d, null, b);
  const did = D.briefing({desk: d, b, tl, next}).sentences.find(s => s.k === 'Bot did').parts.join('');
  assert.match(did, /sent 2 orders, of which 1 filled \(45 contracts\); 1 cancelled because crypto_fair may not trade now \(inconclusive\)/);
  assert.doesNotMatch(did, /3–10 min/);
});

test('#93 review 3: a bad analyst source link is dropped on its own and never blanks the Desk', () => {
  const d = desk();
  d.ai_ideas = {open: Object.values(d.accounts.ai_ideas.ideas)}; // served analyst summary, separate from the booked-position contract
  d.analyst.ideas = {at: '2026-09-25T20:42:23Z', summary: 's', items: [{symbol: 'NVDA', sources: ['not a url', 'javascript:alert(1)', 'https://www.example.com/b']}]};
  const ai = D.aiAnalyst(d);
  assert.deepEqual(ai.sources.map(s => s.url), ['https://www.example.com/b', 'https://example.com/a']);
  assert.equal(ai.sources[0].title, 'NVDA: example.com');
  assert.doesNotThrow(() => DV.deskPage(d, {activity: [], orders: [], korders: []}));
});

test('#93 review 4: Book\'s attention checks (orphan, kill rule, gap to target) are flagged and cited on the Desk', () => {
  const d = desk();
  d.accounts.positions_index.push({symbol: 'XYZ', asset_class: 'us_equity', side: 'long', qty: 3, market_value: 30, unrealized_pl: -1, owners: [], current_price: 10});
  Object.assign(d.accounts.positions_index[0],{qty:12,target:17,market_value:12*771.35});
  d.accounts.positions_index[0].review = 'held 12 vs target 17: the reconciler buys 5 at the open';
  d.alphas = [{id: 'crypto-trend', name: 'BTC/ETH trend', risk: {drawdown: -0.21, kill: -0.25, used: 0.84}}, ...['crypto-trend-basket', 'etf-sma-trend', 'ai-ideas', 'cross_venue'].map(id => ({id, name: id, risk: null}))];
  d.kalshi_trading = {sources: {'KXPAYROLLS-26SEP-T100000': 'cross_venue'}};
  const b = D.blotter(d);
  assert.equal(b.rows.find(r => r.symbol === 'XYZ').flag, 'ORPHAN');
  assert.equal(b.rows.find(r => r.symbol === 'SPY').flag, 'GAP');
  const html = DV.blotterPanel(b, b.groups);
  assert.match(html, /id="pos-alpaca-xyz"[\s\S]*?<b class="st st-warn" tabindex="0" data-tip="No strategy owns this position">ORPHAN<\/b>/);
  assert.match(html, /id="pos-alpaca-spy"[\s\S]*?<b class="st st-warn" tabindex="0" data-tip="held 12 vs target 17[^"]*">GAP<\/b>/);
  const br = D.briefing({desk: d, b, tl: D.timeline({desk: d}), next: D.nextActions(d, null, b)});
  const att = br.sentences.find(s => s.k === 'Attention'), text = att.parts.join('');
  assert.match(text, /XYZ: no strategy owner/);
  assert.match(text, /BTC\/ETH trend: 84% of −25% loss limit/);
  assert.match(text, /SPY: held 12 vs target 17 · gap age unknown/);
  assert.doesNotMatch(text, /reconciler buys/, 'a review sentence is not a verified next order');
  const ids = att.cites.map(n => br.cites.find(c => c.n === n).id);
  assert.ok(ids.includes('pos-alpaca-xyz') && ids.includes('pos-alpaca-spy') && ids.includes(M.routeFor('alpha', 'crypto-trend')), ids.join(' '));
  // The Book page and its answer are gone.
  assert.equal(typeof M.bookAnswer, 'undefined'); assert.equal(typeof M.bookAlphas, 'undefined');
});

test('#758 uncovered target gaps remain decisions; only matching future order direction and size cover them',()=>{
  const d=desk(),raw=d.accounts.positions_index[0];
  Object.assign(raw,{qty:5,target:17,market_value:5*771.35,review:'held 5 vs target 17: the reconciler buys 12 at the open'});
  const order=d.plan.value.orders[0];
  const gap=()=>{const b=D.blotter(d);return {row:b.rows.find(r=>r.symbol==='SPY'),entries:D.riskEntries(d,b,null).filter(e=>e.position==='alpaca|SPY')};};
  for(const [side,qty,covered] of [['sell',12,false],['buy',3,false],['buy',12,true],['buy',30,false]]) {
    Object.assign(order,{side,qty});const result=gap();
    assert.equal(result.entries.length,covered ? 0 : 1,`${side} ${qty}`);assert.equal(result.row.exception,!covered);
  }
  Object.assign(order,{side:'buy',qty:12});
  for(const at of [null,'invalid','2026-09-25T13:30:00Z']) {
    d.plan.value.session_at=at;assert.equal(gap().entries.length,1,'missing or past timing never proves scheduled coverage');
  }
  d.plan.value.session_at='2026-09-28T14:00:00Z';d.plan.restored={ok_at:now};
  assert.equal(gap().entries.length,1,'restored matching orders retain the gap');delete d.plan.restored;
  delete raw.target;assert.equal(gap().entries.length,1,'legacy review without numeric target retains unknown coverage');
  raw.target=-5;raw.review='held 5 vs target -5';Object.assign(order,{side:'sell',qty:10});
  assert.equal(gap().entries.length,0,'a current planned flip covers its saved share gap');
  assert.match(gap().row.next.text,/planned sell 10/);
  raw.target=0;raw.review='held 5 vs target 0';order.qty=5;
  assert.equal(gap().entries.length,0,'a current planned exit stays in Next');
  raw.target=5.5;raw.review='held 5 vs target 5.5';d.plan.value.orders=[];
  assert.equal(gap().entries.length,0,'sub-share review rounding is below the reconciler threshold');
});

test('#758 crypto target coverage uses dollars and aged target evidence is not double-counted',()=>{
  const d=desk();d.accounts.kalshi_demo.positions=[];
  d.accounts.positions_index=[{symbol:'SOLUSD',asset_class:'crypto',side:'long',qty:5,market_value:500,current_price:100,target:1000,owners:['crypto-trend-basket'],review:'below target by 50%: next session re-sizes'}];
  const order={symbol:'SOL/USD',side:'buy',notional:500};d.plan.value.crypto.orders=[order];
  const entries=()=>D.riskEntries(d,D.blotter(d),null);
  assert.equal(entries().length,0);
  order.notional=100;assert.match(entries()[0].text,/SOL: below target by 50% · gap age unknown/);
  delete order.notional;order.qty=5;assert.equal(entries().length,0,'quantity converts at a usable broker mark');
  d.accounts.positions_index[0].stale_quote={reason:'no fresh trade'};
  assert.ok(entries().some(e=>/below target/.test(e.text)),'a stale mark cannot establish notional coverage');
  d.plan.value.crypto.orders=[];
  d.accounts.sleeves={'crypto-trend-basket':{unit:'usd',unfilled:[{symbol:'SOL/USD',target:1000,sessions_unfilled:3}]}};
  let es=entries();assert.equal(es.length,1);assert.match(es[0].text,/below target by 50% · target unfilled for 3 sessions/);
  assert.equal(es[0].id,'pos-alpaca-solusd');
  d.accounts.sleeves['crypto-trend-basket'].unfilled.push({symbol:'ADA/USD',target:100,sessions_unfilled:2});
  es=entries();assert.equal(es.length,2);assert.match(es.find(e=>e.key==='unfilled:crypto-trend-basket').text,/1 target.*ADA/);
});

test('#93 review 5: a one-position group shows no second copy of its row\'s figures; group % keeps the row\'s precision', () => {
  const b = D.blotter(desk()), html = DV.blotterPanel(b, b.groups);
  const kal = html.match(/<tr class="gsum[^"]*\bone" id="grp-kalshi">[\s\S]*?<\/tr>/)[0];
  assert.doesNotMatch(kal, /\$2\.70|−\$14\.85|%/);
  // one copy in the table; the phone-only line under the name (hidden from 641 px, aria-hidden) repeats the row's own
  assert.equal((html.replace(/<small class="desk-mobile-money"[\s\S]*?<\/small>/g, '').match(/−\$14\.85/g) || []).length, 1);
  // A group of several keeps its totals, its % with the rows' precision (0.3%, never "0%").
  const d = desk();
  d.accounts.kalshi_demo.positions.push({...d.accounts.kalshi_demo.positions[0], ticker: 'KXU3-26SEP-T4.0', value: 0.05, pnl: -1});
  const b2 = D.blotter(d), kal2 = DV.blotterPanel(b2, b2.groups).match(/<tr class="gsum[^"]*" id="grp-kalshi">[\s\S]*?<\/tr>/)[0];
  assert.match(kal2, /Gross \$2\.75 \(0\.3%\) · Net \$2\.75 \(0\.3%\)/);
});

test('#93 review 6: the AI panel names a reviewed position (Kalshi question, perp coin), never a raw ticker', () => {
  assert.equal(D.reviewName({venue: 'kalshi_perps', symbol: 'KXETHPERP1'}), 'ETH perp (Kalshi demo, retired)');
  assert.equal(D.reviewName({venue: 'kalshi_demo', symbol: 'KXBTCD-26SEP2517-T83999.99'}), 'Bitcoin above $84,000 at 5pm ET, Sep 25');
  assert.equal(D.reviewName({venue: 'alpaca', symbol: 'YFIUSD'}), 'YFI');
  const d = desk();
  d.analyst.reviews.items.push({venue: 'kalshi_perps', symbol: 'KXETHPERP1', verdict: 'exit', why: 'flatten'});
  const html = DV.aiPanel(D.aiAnalyst(d));
  assert.match(html, /<i class="vc v-kalshi"[^>]*>KAL<\/i><b class="sym" title="KXETHPERP1">ETH perp \(Kalshi demo, retired\)<\/b>/);
  assert.doesNotMatch(html, />KXETHPERP1</);
});

test('#538: account groups remain separate and the mixed paper/demo total is absent', () => {
  const d = desk();
  d.accounts.binance_testnet = {env: 'testnet', at: now, equity: null, baseline_pl: 1, keys: true, positions: [{symbol: 'BTCUSDT', side: 'long', qty: 0.01, avg: 84000, mark: 84100, value: 841, pnl: 1, owners: ['crypto-trend']}]};
  const b = D.blotter(d);
  const bin = b.groups.find(g => g.venue === 'binance');
  assert.ok(bin && !bin.inTotal && !bin.demo);
  assert.equal(b.total, undefined, 'no cross-account total is computed');
  assert.deepEqual(b.groups.filter(g => g.inTotal).map(g => g.label), ['Alpaca paper', 'Kalshi demo']);
  assert.deepEqual(b.groups.filter(g => !g.inTotal).map(g => g.label), ['OKX demo', 'Binance testnet']);
  const html = DV.blotterPanel(b, b.groups);
  assert.match(html, /id="grp-binance">[\s\S]*?testnet/);
  assert.doesNotMatch(html, /<tfoot>|Total ·|of \$100/);
});

test('account details say how much equity the allocation caps leave in cash (#100)', () => {
  const cash = d => { const b = D.blotter(d), k = D.briefing({desk: d, b, tl: D.timeline({desk: d}), next: D.nextActions(d, null, b)}).kpis; delete k.cashParts; return DV.accountFigures(k); };
  const d = desk();
  d.plan.value.limits = {max_sleeve_share: 0.7, cash_share: {share: 0.14, reason: '70% single-sleeve cap binds; freed by the etf-tsmom-ls cap'}};
  assert.deepEqual(D.capCash(d), {share: 0.14, reason: '70% single-sleeve cap binds; freed by the etf-tsmom-ls cap'});
  assert.match(cash(d), /Cash: 14% planned under caps · cash breakdown unavailable/);
  d.plan.value.limits.cash_share.share = 0.001;  // below 0.5%: rounding, not a decision
  assert.equal(D.capCash(d), null);
  assert.doesNotMatch(cash(d), /planned under caps/);
  delete d.plan.value.limits;  // an older plan without the field
  assert.equal(D.capCash(d), null);
  assert.doesNotMatch(cash(d), /planned under caps/);
});

test('ordinary empty ownership remains orphan while unloaded order records stay unknown (#178)', () => {
  const d = desk();
  d.accounts.positions_index[0].owners = [];
  const b = D.blotter(d);
  assert.equal(b.rows.find(r => r.symbol === 'SPY').flag, 'ORPHAN');
  const br = D.briefing({desk: d, b, tl: [], next: []});
  assert.match(br.sentences.find(s => s.k === 'Bot did').parts[0], /Order records unavailable or still loading; activity since .* is unknown/);
  assert.ok(br.sentences.some(s => s.parts.join('').includes('no strategy owner')));
});

test('Desk claims no recorded orders only after every contributing list loads (#582)', () => {
  const loaded = {activity: [], orders: [], korders: []};
  const complete = deskAndHomes(desk(), loaded);
  assert.match(complete, /No orders recorded since /);
  assert.doesNotMatch(complete, /activity since .* is unknown|Loading activity/);
  for (const list of Object.keys(loaded)) for (const value of [undefined, null]) {
    const html = deskAndHomes(desk(), {...loaded, [list]: value});
    assert.match(html, /Order records unavailable or still loading; activity since .* is unknown/, `${list}: ${value}`);
    assert.doesNotMatch(html, /No orders recorded since /, `${list}: ${value}`);
  }
});

test('Desk keeps recorded orders and activity visible while another list loads (#582)', () => {
  const withOrders = deskAndHomes(desk(), {orders, korders: [], activity: null});
  assert.match(withOrders, /broker orders 2\/3 filled \(observed\); attempts unknown/);
  assert.doesNotMatch(withOrders, /No orders recorded since /);
});

test('the analyst\'s Friday post reads "not scheduled" over the weekend, not stale', () => {
  const d = desk();
  d.analyst.ideas = {at: '2026-09-25T20:42:23Z', summary: 's', items: []};                  // Friday evening UTC
  d.analyst.reviews = null; d.brief = null;
  const at = s => Date.parse(s);
  const sat = D.aiAnalyst(d, at('2026-09-26T20:00:00Z')), mon = D.aiAnalyst(d, at('2026-09-28T07:00:00Z'));
  for (const ai of [sat, mon]) { assert.equal(ai.stale, true); assert.equal(ai.off_schedule, true); }
  assert.match(DV.aiPanel(sat), /Not scheduled \(weekend\)/);
  assert.doesNotMatch(DV.aiPanel(sat), /more than 12 hours old/);
  // Monday after the morning run is due, or a weekend whose last post is older than Friday: stale
  const late = D.aiAnalyst(d, at('2026-09-28T10:00:00Z'));
  assert.equal(late.off_schedule, false); assert.match(DV.aiPanel(late), /more than 12 hours old/);
  d.analyst.ideas.at = '2026-09-24T20:42:23Z';                                                 // Thursday
  assert.equal(D.aiAnalyst(d, at('2026-09-26T20:00:00Z')).off_schedule, false);
  // fresh: neither
  d.analyst.ideas.at = '2026-09-26T19:00:00Z';
  assert.deepEqual([D.aiAnalyst(d, at('2026-09-26T20:00:00Z')).stale, D.aiAnalyst(d, at('2026-09-26T20:00:00Z')).off_schedule], [false, false]);
});


test('broker sorting follows aggregate metric with unknowns last and leaves account totals untouched', () => {
  const groups = [
    {label: 'Alpaca paper', rows: [{value: 100}, {value: -200}], pnl: -8, day: 10},
    {label: 'OKX demo', rows: [{value: 500}], pnl: 20, day: null, demo: true},
    {label: 'Kalshi demo', rows: [{value: null}], pnl: null, day: null},
  ];
  const before = structuredClone(groups);
  assert.deepEqual(D.sortGroups(groups, {key: 'value', dir: 'desc'}).map(g => g.label), ['OKX demo', 'Alpaca paper', 'Kalshi demo']);
  assert.deepEqual(D.sortGroups(groups, {key: 'pnl', dir: 'asc'}).map(g => g.label), ['Alpaca paper', 'OKX demo', 'Kalshi demo']);
  assert.deepEqual(D.sortGroups(groups, {key: 'pnl', dir: 'desc'}).map(g => g.label), ['OKX demo', 'Alpaca paper', 'Kalshi demo']);
  assert.deepEqual(D.sortGroups(groups, {key: 'name', dir: 'asc'}).map(g => g.label), ['Alpaca paper', 'Kalshi demo', 'OKX demo']);
  assert.deepEqual(D.sortGroups(groups, {key: 'mark', dir: 'desc'}).map(g => g.label), ['Alpaca paper', 'Kalshi demo', 'OKX demo'], 'unlike instrument prices have no meaningful aggregate');
  assert.deepEqual(groups, before);
});

test('broker collapse controls preserve totals and rows while exposing native accessible state', () => {
  const d = desk(), b = D.blotter(d);
  const html = DV.blotterPanel(b, b.groups, {desk:d, collapsed:{'venue:grp-alpaca':true}});
  assert.match(html, /data-desk-group="venue:grp-alpaca" aria-expanded="false" aria-controls="rows-grp-alpaca" aria-label="Expand Alpaca paper positions"/);
  assert.match(html, /id="rows-grp-alpaca" hidden>/);
  assert.match(html, /data-desk-group="venue:grp-okx" aria-expanded="true"/);
  assert.match(html, /Demo account — not counted in results/);
  assert.doesNotMatch(html, /<tfoot>|Total ·/);
  const expanded = DV.blotterPanel(b, b.groups, {desk:d});
  assert.doesNotMatch(expanded, /id="rows-grp-alpaca" hidden/);
  assert.equal(html.match(/<tr class="row pos/g).length, expanded.match(/<tr class="row pos/g).length);
  assert.equal(html.slice(html.indexOf('<tfoot>'),html.indexOf('</tfoot>')), expanded.slice(expanded.indexOf('<tfoot>'),expanded.indexOf('</tfoot>')));
});

test('current job failures appear once in Attention; in-flight jobs are not errors (#538)', () => {
  const at = '2026-09-26T09:50:00Z';
  const sources = [{name: 'Market read', status: 'running', updatedAt: at, cadence: 'every 5 min', error: null},
    {name: 'Hedge', status: 'error', updatedAt: at, cadence: 'every 1 min', error: 'HTTPError: 502'},
    {name: 'Vetoes', status: 'stale', updatedAt: at, cadence: 'every 60 min', error: null}];
  assert.deepEqual(D.timeline({system: {sources}}), []);
  const d = desk(), b = D.blotter(d);
  const br = D.briefing({desk:d, b, tl:[], next:[], system:{sources}});
  const html = DV.briefingPanel(br);
  assert.match(html, /2 jobs not fresh \(Hedge: error, Vetoes: stale\)/);
  assert.doesNotMatch(html, /Market read: error|3 errors today|tl-job/);
  assert.match(html, /href="#system"/);
});


test('Desk concentration keeps holdings and risk exceptions while linking to the canonical market read', () => {
  const d = desk();
  d.alphas = [{id:'trend', name:'Trend', risk:{drawdown:-0.19, kill:-0.2, used: 0.95}}];
  d.plan.value.limits = {cash_share:{share:0.14}};
  const html = deskAndHomes(d, {orders, korders, activity, system:{sources:[{name:'Trader',status:'error',error:'ReadFailed'}]}}, {view: 'full'});
  assert.match(html, /href="#markets">Market context &amp; analyst read/);
  assert.doesNotMatch(html, /market-strip|session-lead|class="bf-src"|>Holding<|>Moved<|>Next<\/b>|<tfoot>/);
  // The analyst's decisions have their own panel (owner, 2026-10-23); its market commentary stays on Markets.
  assert.match(html, /id="ai-analyst"[\s\S]*AI analyst · decisions/);
  assert.match(html, /\$20.6k \(21%\), all long/);
  assert.match(html, /Trader: error/);
  assert.match(html, /95% of −20% loss limit/);
  assert.match(html, /data-pos="alpaca:MSFT"|data-id="MSFT"/);
  assert.match(html, /Open day P&amp;L/);
});

test('all-unavailable columns collapse, but zero is data and group collapse leaves columns stable', () => {
  const d = desk(), b = D.blotter(d);
  for (const row of b.rows) { row.target = null; row.stop = null; row.stops = []; row.day = null; row.trendExit = false; row.rules = []; }
  const html = DV.blotterPanel(b, b.groups, {desk:d});
  assert.doesNotMatch(html, /data-sort="target"|data-sort="stop"|data-sort="day"/);
  b.rows[0].day = 0;
  const shown = DV.blotterPanel(b, b.groups, {desk:d, collapsed:{'venue:grp-alpaca':true}});
  assert.match(shown, /data-sort="day"/);
  assert.match(shown, /id="rows-grp-alpaca" hidden/);
});


test('concentration preserves unavailable-plan, cap and reviewed-position exceptions', () => {
  const d = desk();
  d.plan = {error:'ReadFailed', value:null};
  d.accounts.positions_index=[];
  const failed = deskAndHomes(d, {orders:[], korders:[], activity:[], system:{sources:[{name:'Account',status:'fresh'}]}});
  assert.match(failed, /Execution preview unavailable; next orders are unknown/);
  assert.match(failed, /href="#execution"/);
  d.plan = {value:{limits:{cash_share:{share:0.14}}}};
  d.accounts.alpaca_strategy.equity=null;
  const br = D.briefing({desk:d,b:D.blotter(d),tl:[],next:[],system:{sources:[{name:'Alerts',status:'disabled',error:'disabled: no key'}]}});
  const html = DV.briefingPanel(br);
  assert.match(html, /14% planned under caps/);
  assert.match(html, /Paging off · owner decision/);
  assert.doesNotMatch(html, /Alerts: error/);
  const review = DV.reviewExceptions(D.aiAnalyst(d));
  assert.match(review, /data-session-disclosure="desk-reviews"/);
  assert.match(review, /VNQ.*watch.*below its SMA/s);
  assert.match(review, /Opinion, not order authority · review snapshot/);
});

test('#687 stop risk separates crossed long/short, stopped previews and nearest unbreached quotes', () => {
  const d = desk();
  delete d.ai_ideas;
  d.accounts.positions_index = [
    {symbol:'LONG', side:'long', sl:100, current_price:90, market_value:90, owners:['crypto-trend']},
    {symbol:'SHORT', side:'short', sl:100, current_price:110, market_value:-110, owners:['crypto-trend']},
    {symbol:'STOPPED', side:'long', sl:95, current_price:100, market_value:100, owners:['crypto-trend']},
    {symbol:'NEAR', side:'short', sl:101, current_price:100, market_value:-100, owners:['crypto-trend'], stale_quote:{last_trade_at:'2026-09-26T08:00:00Z', reason:'no trade for 2 h'}},
  ];
  d.plan.value.sleeves = {trend:{stopped:['STOPPED']}};
  d.plan.value.orders = [{symbol:'STOPPED', side:'sell', qty:1}];
  const b = D.blotter(d), br = D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b)});
  const text = br.sentences.find(s => s.k === 'Attention').parts[0];
  assert.match(text, /LONG.*through[\s\S]*SHORT.*through|SHORT.*through[\s\S]*LONG.*through/);
  assert.doesNotMatch(text, /STOPPED: stop exit in preview/, 'scheduled preview is not a decision');
  assert.doesNotMatch(text, /NEAR/, 'a stale print without a fresh reference cannot establish a close decision');
  assert.doesNotMatch(text, /−[\d.]+% below/);
  assert.ok(D.stopDistance(b.rows[0]) < 0 && D.stopDistance(b.rows[1]) < 0);
  const html = DV.blotterPanel(b,b.groups,{desk:d});
  assert.match(html, /class="p1 n c-stop"/);
  assert.match(html, /11\.1% through/);
  assert.match(html, /quote-age warn/);
  assert.match(html, /quote age unknown/);
  d.plan.error = 'read failed';
  assert.equal(D.stoppedBySymbol(d).size, 0, 'failed previews cannot establish a stop decision');
});

test('#687 gross and net use long/short notionals and retain incomplete values', () => {
  const x = D.exposureTotals([{value:57223.07,side:'long'}, {value:7003.53,side:'short'}],99032.75);
  assert.equal(x.gross, 64226.6);
  assert.equal(x.net, 50219.54);
  assert.match(D.exposureText(x), /Gross \$64.2k \(65%\) · Net \$50.2k \(51%\)/);
  assert.deepEqual(D.exposureTotals([{value:57223.07,side:'long'}, {value:-7003.53,side:'short'}],99032.75),x);
  assert.equal(D.exposureTotals([{value:100}, {value:null}]).gross,null);
  assert.equal(D.exposureTotals([{value:100}],null).netPct,null);
});

test('#687 KPI account change, open-position result and risk times remain independent', () => {
  const d = desk();
  d.accounts.alpaca_strategy.cash = 30000;
  d.alphas = [{id:'wide',risk:{drawdown:-0.10,kill:-0.25, used: 0.4}}, {id:'near',risk:{drawdown:-0.09,kill:-0.10, used: 0.9}}, {id:'unknown',risk:{drawdown:-0.99,kill:null}}];
  const pulse = {at:'2026-09-26T09:59:00Z', totals:{alpaca:{day_pl:9999}}, positions:[{venue:'alpaca',symbol:'SPY',day_pl:10}]};
  const b = D.blotter(d,pulse), br = D.briefing({desk:d,pulse,b,tl:[],next:D.nextActions(d,pulse,b)});
  assert.equal(br.kpis.day,-31.5);
  assert.equal(br.kpis.openDay,8.94);
  assert.equal(br.kpis.accountAt,now);
  assert.equal(br.kpis.openDayAt,null);
  assert.equal(br.kpis.openDayPulseAt,pulse.at);
  assert.equal(br.kpis.openDayMixed,true);
  assert.equal(br.kpis.risk.id,'near');
  const html = DV.briefingPanel(br);
  assert.match(html,/Account day P&amp;L[\s\S]*−\$31.50[\s\S]*Open marks \+\$8.94/);
  assert.match(html,/90% of −10% loss limit · −9\.0% drawdown · 1\.0 pp left[\s\S]*2\/2 rules read/);
  assert.match(html,/Closest loss limit\nbasis[^\"]*\nas of time unknown\nsource: risk/);
  assert.doesNotMatch(html,/9,999/,'account change and its provenance stay consistent in the detail text');
  assert.ok(html.indexOf('id="desk-attention"') < html.indexOf('Source health'));
  d.accounts.alpaca_strategy.status = 'error';
  const bad = D.briefing({desk:d,b:D.blotter(d),tl:[],next:[]});
  assert.equal(bad.kpis.equity,null);
  assert.equal(bad.kpis.day,null);
  assert.equal(bad.kpis.cash,null);
});

test('#687 complete and mixed pulse day figures label response time separately from source read', () => {
  for (const count of [0,1,3]) {
    const d = desk(), servedAt = '2026-09-26T10:02:00Z';
    const pulse = {at:servedAt,positions:d.accounts.positions_index.slice(0,count).map(p=>({venue:'alpaca',symbol:p.symbol,day_pl:7}))};
    const b = D.blotter(d,pulse), br = D.briefing({desk:d,pulse,b,tl:[],next:[]});
    const html = DV.accountFigures(br.kpis);
    assert.equal(br.kpis.accountAt,now);
    assert.equal(br.kpis.openDayAt,count ? null : now);
    assert.equal(br.kpis.openDayFromPulse,count > 0);
    if (count) {
      assert.match(html,/pulse source read unknown/);
      assert.match(html,/pulse source read unknown/);
      assert.doesNotMatch(html,/positions read 13:02 IL/);
    } else {
      assert.match(html,/positions read: 2026-09-26T10:00:00Z/);
      assert.doesNotMatch(html,/pulse served/);
    }
    assert.equal(html.includes('mixed account / pulse values'),count===1);
    assert.match(html,/class="desk-stamp" title="2026-09-26T10:00:00Z">account read 13:00 IL/);
  }
});

// #711 known-answer contracts from the 2026-10-08 backend slices; values remain USD, rounded to cents.
function riskDesk711() {
  const d = desk();
  d.at = '2026-10-08T06:44:00Z';
  d.accounts.alpaca_strategy = {status:'current',equity:98895.28,cash:34000,dayChangeUSD:-922.38,asOf:d.at,
    day_parts:{total:-922.38,etf_open:-21.50,crypto_open:-170.74,unattributed:-730.14,since:'2026-10-07T20:00:00Z',crypto_basis:'Alpaca crypto day',unattributed_note:'Different cutoffs; cause not attributed'}};
  const row = (symbol, qty, mark, owners, stops, extra={}) => ({symbol,qty,current_price:mark,market_value:qty*mark,side:qty<0?'short':'long',asset_class:'crypto',owners,stops,sl:99999,...extra});
  const stop = (sleeve,level,trigger,share_usd) => ({sleeve,level,trigger,share_usd,blocked:false});
  d.accounts.positions_index = [
    row('BTCUSD',.0686,82562,['crypto-trend','crypto-trend-basket'],[stop('crypto-trend-basket',81854.85,'daily_close',665.29),stop('crypto-trend',79379.4,'intraday',5045.53)]),
    row('ETHUSD',2.142,2549,['crypto-trend','crypto-trend-basket'],[stop('crypto-trend',2490.64,'intraday',4859.51),stop('crypto-trend-basket',2548.41,'daily_close',640.77)]),
    row('ARBUSD',594,.15,['crypto-trend-basket'],[stop('crypto-trend-basket',.151,'daily_close',89.7)],{stop_state:'through',stale_quote:{last_trade_at:'2026-10-08T04:00:00Z'}}),
    row('VNQ',111,88.69,['etf-sma-trend','etf-tsmom-ls'],[],{asset_class:'us_equity'}),
    row('ADAUSD',100,.2,['crypto-trend-basket'],[stop('crypto-trend-basket',.15,'daily_close',20)]),
    row('BMY',-34,59.7,['ai-ideas'],[],{asset_class:'us_equity'}),
  ];
  d.accounts.ai_ideas = {ideas:{bmy:{symbol:'BMY',venue:'alpaca',status:'open',side:'short',entry_price:58.58,stop_pct:6,target_pct:10,flatten_by:'2026-10-12T15:00:00Z'}}};
  d.alphas = [
    {id:'crypto-trend-basket',risk:{drawdown:-.05,kill:-.25, used: 0.2,kill_basis:'rule',used:.20,as_of:d.at}},
    {id:'crypto-trend',risk:{drawdown:-.0475,kill:-.25, used: 0.19,kill_basis:'rule',used:.19,as_of:d.at}},
    {id:'ai-ideas',risk:{drawdown:-.003,kill:-.15, used: 0.02,kill_basis:'rule',used:.02}},
    {id:'etf-sma-trend',risk:{drawdown:-.01,kill:-.20, used: 0.05,kill_basis:'rule'},leanings:[{asset:'VNQ',signal:'out',held_side:'long',held_qty:102,pending:'exit',next_rebalance:'2026-10-14'}]},
    {id:'etf-tsmom-ls',risk:{drawdown:-.01,kill:-.25, used: 0.04,kill_basis:'rule'},leanings:[{asset:'VNQ',signal:'short',held_side:'long',held_qty:9,pending:'flip',next_rebalance:null}]},
    {id:'scanner',risk:{drawdown:null,kill:null,kill_basis:'unavailable'}},
  ];
  d.book.classes = [{asset_class:'Crypto',paper_usd:17052.12,demo_usd:535.07}];
  d.plan = {value:{computed_at:d.at,session_at:'2026-10-08T14:00:00Z',orders:[],crypto:{session_at:'2026-10-09T00:10:00Z',
    bar:{complete:false,data_through:'2026-10-08',closes_at:'2026-10-09T00:00:00Z'},
    sleeves:{'crypto-trend-basket':{stopped:['ARB/USD','ETH/USD']}},
    orders:[{symbol:'ARB/USD',side:'sell',qty:594},{symbol:'ETH/USD',side:'sell',qty:.238423445,sleeves:[{name:'crypto-trend',target:4851.9,unit:'usd'}]}]}}};
  return d;
}
const at711 = f => { M.setNow(() => Date.parse('2026-10-08T06:44:00Z')); try { f(); } finally { M.setNow(() => Date.parse(now)); } };

test('#711 split stops retain trigger, share and authoritative empty arrays; intraday dollars lead Attention', () => at711(() => {
  const d=riskDesk711(), b=D.blotter(d), br=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b)});
  const btc=b.rows.find(r=>r.symbol==='BTCUSD'), eth=b.rows.find(r=>r.symbol==='ETHUSD');
  assert.equal(btc.stops.length,2); assert.equal(eth.stops.length,2);
  assert.equal(b.rows.find(r=>r.symbol==='VNQ').stop,null);
  assert.equal(b.rows.find(r=>r.symbol==='BMY').stop,58.58*1.06,'empty sleeve stops retain the sole matching open AI idea stop');
  const attention=br.sentences.find(s=>s.k==='Attention').parts[0];
  assert.match(attention,/Coin basket:.*close stops.*1 stale marks behind market orders/);
  assert.doesNotMatch(attention,/VNQ/, 'scheduled ETF exits are in Next');
  const html=DV.blotterPanel(b,b.groups,{desk:d});
  assert.match(html,/81,855 close/);assert.match(html,/79,379 minute/);assert.match(html,/2.3 bp to stop/);
  assert.doesNotMatch(html,/99,999/);
  assert.ok(br.attention.some(e => e.key === 'close:crypto-trend-basket'));
}));

test('#711 provisional partial exit gives its quantity and held share without calling the mark a triggered fill', () => at711(() => {
  const d=riskDesk711(),b=D.blotter(d), eth=b.rows.find(r=>r.symbol==='ETHUSD'),arb=b.rows.find(r=>r.symbol==='ARBUSD');
  assert.match(eth.next.text,/planned net sell 0.238.*\(11% of holding\)/);
  assert.match(eth.next.condition,/preview stopped ETH; evaluated stop unknown · bar price unknown · bar \(completion unknown\) date unknown; in-force stop 2,548.41 \(mark 2.3 bp above\); daily bar final at 00:00 UTC/);
  assert.equal(arb.stopState,'through'); assert.equal(arb.stopped.provisional,true);
  const html=DV.blotterPanel(b,b.groups,{desk:d});
  assert.match(html,/THROUGH/); assert.doesNotMatch(html,/stopped preview|closed trades and fees|last trade &lt; 30 min/);
  assert.match(b.rows.find(r=>r.symbol==='BMY').next.text,/buys back 34 to cover/);
  d.plan.value.crypto.bar.complete=true;
  const legacy=D.blotter(d).rows.find(r=>r.symbol==='ETHUSD');
  assert.match(legacy.next.condition,/evaluated stop unknown.*completion unknown/);
  assert.equal(legacy.stopped.provisional,false,'the complete legacy session does not establish missing per-coin evaluation evidence');
}));

function stopEvalDesk743() {
  const d=riskDesk711();
  d.accounts.positions_index.push({symbol:'SOLUSD',qty:2,side:'long',asset_class:'crypto',current_price:112.195,market_value:224.39,
    owners:['crypto-trend-basket'],sl:111.803,stops:[{sleeve:'crypto-trend-basket',side:'long',level:111.803,trigger:'daily_close',share_usd:224.39,blocked:false}]});
  const s=d.plan.value.crypto.sleeves['crypto-trend-basket'];
  s.stopped.push('SOL/USD');
  s.stop_eval={'SOL/USD':{level:112.47,close:112.39,atr:2.19,running_high:116.85,data_through:'2026-10-08',complete:false}};
  d.plan.value.crypto.orders.push({symbol:'SOL/USD',side:'sell',qty:2});
  return d;
}
const sol743=d => D.blotter(d).rows.find(r=>r.symbol==='SOLUSD');

test('#743 partial preview evaluation stays separate from the in-force stop, mark and order session', () => at711(() => {
  const d=stopEvalDesk743(), r=sol743(d), before=D.blotter(d);
  assert.match(r.next.condition,/Coin basket preview stopped SOL; evaluated stop 112\.47 · bar price 112\.39 · partial bar Oct 8; in-force stop 111\.80 \(mark 0\.3% above\)/);
  assert.match(r.next.condition,/daily bar final at 00:00 UTC; preview only, execution unconfirmed/);
  assert.equal(r.next.at,'2026-10-09T00:10:00Z');
  assert.equal(r.next.text,'planned net sell 2');
  assert.equal(r.mark,112.195);assert.equal(r.stops[0].level,111.803);assert.ok(r.stops[0].distance>0);
  assert.doesNotMatch(r.next.condition,/stays below|stays above|today|new active|filled/);
  const html=DV.blotterPanel(before,before.groups,{desk:d});
  assert.match(html,/111\.80 close/);
  delete d.plan.value.crypto.sleeves['crypto-trend-basket'].stop_eval;
  const after=D.blotter(d);
  assert.deepEqual(after.rows.find(x=>x.symbol==='SOLUSD').stops,r.stops);
  const rank=b => b.rows.flatMap(r=>D.stopDecisions(r)).map(x=>[x.r.symbol,x.s.sleeve,x.s.level,x.d,x.score]);
  assert.deepEqual(rank(after),rank(before),'display evidence never changes stop ranking');
}));

test('#743 completion is per evaluated bar and never inferred from session aggregation or browser time', () => at711(() => {
  const d=stopEvalDesk743(), ev=d.plan.value.crypto.sleeves['crypto-trend-basket'].stop_eval['SOL/USD'];
  ev.complete=true;ev.data_through='2026-10-07';
  let r=sol743(d);
  assert.match(r.next.condition,/complete bar Oct 7/);assert.equal(r.stopped.provisional,false);
  assert.match(r.next.condition,/in-force stop 111\.80/);
  assert.doesNotMatch(r.next.condition,/partial bar|filled|new active|today/);
  d.plan.value.crypto.bar.complete=true;ev.complete=false;
  r=sol743(d);
  assert.match(r.next.condition,/partial bar Oct 7/);assert.equal(r.stopped.provisional,true,'a saved partial computation does not become final as time passes');
  for (const complete of [undefined,null,0,1,'false','true',{},[]]) {
    ev.complete=complete;
    assert.match(sol743(d).next.condition,/evaluated stop 112\.47 · bar price 112\.39 · bar \(completion unknown\) Oct 7/);
  }
}));

test('#743 malformed or absent evaluation records retain the preview with explicit unknown evidence', () => at711(() => {
  const d=stopEvalDesk743(), s=d.plan.value.crypto.sleeves['crypto-trend-basket'];
  for (const raw of [undefined,null,'bad',[],{}]) {
    s.stop_eval={'SOL/USD':raw};
    const r=sol743(d);
    assert.match(r.next.condition,/evaluated stop unknown · bar price unknown · bar \(completion unknown\) date unknown/);
    assert.match(r.next.condition,/in-force stop 111\.80/);
    assert.equal(r.stopped.provisional,true,'the separate partial session warning remains for legacy records');
  }
  for (const records of [undefined,null,'bad',[]]) {
    s.stop_eval=records;
    assert.match(sol743(d).next.condition,/evaluated stop unknown · bar price unknown/);
  }
}));

test('#743 evaluation values, dates and completion fail independently without ATR reconstruction', () => at711(() => {
  const d=stopEvalDesk743(), ev=d.plan.value.crypto.sleeves['crypto-trend-basket'].stop_eval['SOL/USD'];
  for (const bad of [undefined,null,0,-1,NaN,Infinity,'112.47',true]) {
    ev.level=bad;ev.close=112.39;
    assert.match(sol743(d).next.condition,/evaluated stop unknown · bar price 112\.39 · partial bar Oct 8/);
    ev.level=112.47;ev.close=bad;
    assert.match(sol743(d).next.condition,/evaluated stop 112\.47 · bar price unknown · partial bar Oct 8/);
  }
  ev.close=112.39;
  for (const date of [undefined,null,'invalid','2026-02-30','2026-10-32','2026-10-08T00:00:00Z',20261008]) {
    ev.data_through=date;
    assert.match(sol743(d).next.condition,/evaluated stop 112\.47 · bar price 112\.39 · partial bar date unknown/);
  }
  ev.data_through='2024-02-29';
  assert.match(sol743(d).next.condition,/partial bar Feb 29/);
}));

test('#743 evaluations match both normalized symbol and sleeve on shared and opposing holdings', () => at711(() => {
  const d=riskDesk711(), c=d.plan.value.crypto, basket=c.sleeves['crypto-trend-basket'];
  basket.stopped.push('BTC/USD');
  basket.stop_eval={'btc/usd':{level:82000,close:81900,data_through:'2026-10-08',complete:false},
    ETHUSD:{level:2550,close:2540,data_through:'2026-10-08',complete:false}};
  c.sleeves['crypto-trend']={stopped:['eth/usd'],stop_eval:{'ETH/USD':{level:2610,close:2611,data_through:'2026-10-07',complete:true}}};
  c.orders.push({symbol:'BTCUSD',side:'sell',qty:.001});
  const raw=d.accounts.positions_index.find(x=>x.symbol==='ETHUSD');
  Object.assign(raw.stops.find(s=>s.sleeve==='crypto-trend'),{side:'short',level:2600});
  let b=D.blotter(d), eth=b.rows.find(r=>r.symbol==='ETHUSD'), btc=b.rows.find(r=>r.symbol==='BTCUSD');
  assert.match(btc.next.condition,/evaluated stop 82,000 · bar price 81,900 · partial bar Oct 8/);
  assert.doesNotMatch(btc.next.condition,/2,550|2,610/);
  assert.match(eth.next.condition,/Coin basket preview stopped ETH; evaluated stop 2,550.00 · bar price 2,540.00 · partial bar Oct 8; in-force stop 2,548.41/);
  assert.match(eth.next.condition,/evaluated stop 2,610.00 · bar price 2,611.00 · complete bar Oct 7; in-force stop 2,600.00 \(mark 2.0% below\)/);
  assert.equal(eth.stops.find(s=>s.sleeve==='crypto-trend').side,'short');
  delete basket.stop_eval.ETHUSD;
  eth=D.blotter(d).rows.find(r=>r.symbol==='ETHUSD');
  assert.match(eth.next.condition,/Coin basket preview stopped ETH; evaluated stop unknown · bar price unknown/);
  assert.match(eth.next.condition,/evaluated stop 2,610.00/);
  basket.stop_eval.BTCUSD={level:83000,close:82900,data_through:'2026-10-08',complete:false};
  btc=D.blotter(d).rows.find(r=>r.symbol==='BTCUSD');
  assert.match(btc.next.condition,/evaluated stop unknown/,'conflicting normalized records do not pick an arbitrary level');
}));

test('#743 restored and expired evaluated previews preserve their date and unknown execution outcome', () => at711(() => {
  const d=stopEvalDesk743();
  d.plan.value.restored={ok_at:'2026-10-07T22:00:00Z',source:'saved-build'};
  d.plan.value.crypto.sleeves['crypto-trend-basket'].stop_eval['SOL/USD'].data_through='2026-10-07';
  let r=sol743(d);
  assert.match(r.next.text,/restored plan net sell 2/);
  assert.match(r.next.condition,/partial bar Oct 7/);assert.doesNotMatch(r.next.condition,/today/);
  d.plan.value.crypto.session_at='2026-10-08T00:10:00Z';
  r=sol743(d);
  assert.equal(r.next.text,'past preview (restored) · outcome unknown');assert.equal(r.next.condition,null);
  assert.match(r.next.why,/evaluated stop 112\.47.*execution outcome unknown/);
}));

test('#713 stop labels reuse only a sole matching strategy and keep shared or mismatched attribution', () => at711(() => {
  const d=riskDesk711(), b=D.blotter(d);
  const row = symbol => {
    const html=DV.blotterPanel(b,b.groups,{desk:d});
    return html.match(new RegExp(`<tr[^>]*data-id="${symbol}"[\\s\\S]*?<\\/tr>`))[0];
  };
  const arb=row('ARBUSD');
  assert.match(arb,/href="#research\/sleeve%3Acrypto-trend-basket"/);
  assert.doesNotMatch(arb,/class="stop-owner"/);
  assert.match(arb,/0\.151 close/);
  assert.match(arb,/through · stale mark · \$89\.70/);
  const btc=row('BTCUSD');
  assert.equal((btc.match(/class="stop-owner"/g)||[]).length,2);
  assert.match(btc,/class="stop-owner">BTC\/ETH trend/);
  assert.match(btc,/class="stop-owner">Coin basket/);
  b.rows.find(r=>r.symbol==='ARBUSD').owners=['crypto-trend'];
  assert.match(row('ARBUSD'),/class="stop-owner">Coin basket/);
}));

test('#711 day bridge is USD to the cent, kill sorts by used share, and Next skips empty sessions and scanners', () => at711(() => {
  const d=riskDesk711(),b=D.blotter(d), pulse={now:{next:[{kind:'bot',what:'scanner every minute',at:'2026-10-08T06:45:00Z'},{kind:'macro',what:'CPI',at:'2026-10-14T12:30:00Z'}]}};
  const next=D.nextActions(d,pulse,b),br=D.briefing({desk:d,b,tl:[],next});
  assert.equal(br.kpis.next.id,'nx-crypto');assert.equal(br.kpis.risk.id,'crypto-trend-basket');assert.equal(br.kpis.riskTotal,5);
  assert.equal(br.kpis.dayParts.etf_open+br.kpis.dayParts.crypto_open+br.kpis.dayParts.unattributed,-922.38);
  assert.ok(!next.some(n=>/scanner/.test(n.text)));
  const html=DV.accountFigures(br.kpis);
  assert.match(html,/−\$922.38/); assert.match(html,/Stocks\/ETFs −\$21.50 · crypto −\$170.74.*unattributed −\$730.14/);
  assert.match(html,/20% of −25% loss limit/);assert.match(html,/5\/5 rules read/);assert.match(html,/US 10:00 ET: no orders/);
  assert.equal((html.match(/class="desk-stamp"/g)||[]).length,1);
  delete d.accounts.alpaca_strategy.day_parts;
  assert.equal(D.dayBridge(d.accounts.alpaca_strategy),null);
  assert.match(DV.accountFigures(D.briefing({desk:d,b,tl:[],next}).kpis),/bridge unavailable/);
}));

test('#788 ordinary basket holdings open by default while exceptions lead and explicit collapse survives', () => at711(() => {
  const d=riskDesk711(),b=D.blotter(d),html=DV.blotterPanel(b,b.groups,{desk:d});
  const ada=b.rows.find(r=>r.symbol==='ADAUSD'); assert.equal(ada.exception,false);
  assert.match(html,/Coin basket · 2 holdings/);assert.match(html,/id="rows-grp-alpaca-basket">/);
  assert.ok(html.indexOf('data-id="ARBUSD"')<html.indexOf('data-id="ADAUSD"'));
  assert.doesNotMatch(html,/no order planned|plan unavailable/);
  assert.match(html,/quote age unknown/);assert.doesNotMatch(html,/last trade &lt; 30/);
  const collapsed=DV.blotterPanel(b,b.groups,{desk:d,collapsed:{'venue:grp-alpaca:basket':true}});
  assert.match(collapsed,/id="rows-grp-alpaca-basket" hidden/);
  const expanded=DV.blotterPanel(b,b.groups,{desk:d,collapsed:{'venue:grp-alpaca:basket':false}});
  assert.match(expanded,/id="rows-grp-alpaca-basket">/);
  d.accounts.positions_index.find(r=>r.symbol==='ADAUSD').stale_quote={last_trade_at:'2026-10-08T03:00:00Z'};
  assert.equal(D.blotter(d).rows.find(r=>r.symbol==='ADAUSD').exception,false,'a stale mark without a market order does not create a risk exception');
}));

test('#711 review: a stopped sleeve and a net buy never become an allocated sleeve sell or retained quantity', () => at711(() => {
  const d=riskDesk711();
  d.plan.value.crypto.orders[1]={symbol:'ETH/USD',side:'buy',notional:400,sleeves:[{name:'crypto-trend',target:6200,unit:'usd'}]};
  const b=D.blotter(d),eth=b.rows.find(r=>r.symbol==='ETHUSD');
  assert.equal(eth.next.text,'planned net buy $400.00');
  assert.match(eth.next.condition,/Coin basket preview stopped/);
  assert.doesNotMatch(eth.next.text+' '+eth.next.condition,/sells|keeps|buys back/);
  d.plan.value.crypto.orders[1]={symbol:'ETH/USD',side:'sell',qty:0.238423445,sleeves:[{name:'crypto-trend',target:4851.9,unit:'usd'}]};
  const sell=D.blotter(d).rows.find(r=>r.symbol==='ETHUSD');
  assert.match(sell.next.text,/net sell.*11% of holding/);
  assert.doesNotMatch(sell.next.text,/basket|trend|keeps/i,'no execution allocation is inferred from targets');
}));

test('#711 review: earlier calendar rows cannot hide the first session with orders', () => at711(() => {
  const d=riskDesk711(),b=D.blotter(d);
  const pulse={now:{next:Array.from({length:10},(_,i)=>({kind:'macro',what:`Event ${i}`,at:`2026-10-08T${String(7+i).padStart(2,'0')}:00:00Z`}))}};
  const next=D.nextActions(d,pulse,b),br=D.briefing({desk:d,b,tl:[],next});
  assert.ok(next.findIndex(n=>n.id==='nx-crypto')>8);
  assert.equal(br.kpis.next.id,'nx-crypto');
  assert.match(DV.accountFigures(br.kpis),/sell 594 ARB, 0.238 ETH/);
}));

test('#711 review: expired stopped preview retains unknown outcome in both row and Attention', () => at711(() => {
  const d=riskDesk711(); d.plan.value.crypto.session_at='2026-10-08T00:10:00Z';
  const b=D.blotter(d),eth=b.rows.find(r=>r.symbol==='ETHUSD');
  assert.equal(eth.next.text,'past preview · outcome unknown');assert.equal(eth.next.condition,null);
  assert.match(eth.next.why,/execution outcome unknown/);
  const text=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b)}).sentences.find(s=>s.k==='Attention').parts[0];
  assert.match(DV.blotterPanel(b,b.groups,{desk:d}),/past preview · outcome unknown/);assert.doesNotMatch(text,/past stop preview/);assert.doesNotMatch(text,/await the UTC close/);
  assert.ok(!DV.exitPlan(eth,d).some(l=>/outcome unknown/.test(l.text)),'a past preview is history, not an exit plan line (#2606)');
  assert.match(DV.exitHistory(eth),/^Past preview \S.* · outcome unknown$/,'the time dates the preview, then the unknown outcome; it stays in the hover');
}));

test('#711/#712 every position, including demo perps without charts, exposes a keyboard identity', () => {
  const b=D.blotter(desk()),html=DV.blotterPanel(b,b.groups);
  for (const r of b.rows) assert.ok(html.includes(`data-position-key="${r.key}"`));
  const okx=html.match(/<tr[^>]*data-position-key="okx\|BTC-USDT-SWAP"[^>]*>/)[0];
  assert.doesNotMatch(okx,/data-pos=/);assert.match(okx,/nochart/);
});

test('#713 responsive basket span participates in the shared visible-column fitting contract', () => at711(() => {
  const d=riskDesk711(),b=D.blotter(d),html=DV.blotterPanel(b,b.groups,{desk:d});
  const summary=html.match(/<tr class="[^"]*desk-basket-summary"[\s\S]*?<\/tr>/)[0];
  assert.match(summary,/<tr class="exp desk-basket-summary"><td colspan="\d+">/);
  const shell=readFileSync(new URL('./v2.js',import.meta.url),'utf8');
  assert.match(shell,/querySelectorAll\('tr.exp > td, tr.grp-h > th'\)/);
  assert.match(shell,/getComputedStyle\(c\).display !== 'none'/);
  assert.match(summary,/Coin basket · 2 holdings/);
  // A count of zero says nothing; the label names exceptions only when some are shown above.
  assert.doesNotMatch(summary,/0 exceptions|shown above/);
}));

test('#713 full provisional conditions are accessible disclosures while qualifiers and stale exceptions remain visible', () => at711(() => {
  const d=riskDesk711(),b=D.blotter(d),html=DV.blotterPanel(b,b.groups,{desk:d});
  assert.match(html,/<details class="nx-condition warn" data-session-disclosure="desk-condition-alpaca\|ETHUSD"><summary>Provisional stop exit<\/summary><p>Coin basket preview stopped/);
  assert.doesNotMatch(html,/<details class="nx-condition warn"[^>]* open/);
  assert.match(html,/class="desk-mobile-stale warn"[^>]*>stale 3h<\/small>/);
  assert.doesNotMatch(html,/data-id="ARBUSD"[^>]*data-desk-exception="true"/);assert.match(D.riskEntries(d,b,null).find(x=>x.key==='close:crypto-trend-basket').text,/stale marks behind market orders/);
}));

test('#713 group figures span visible columns and preserve separate account labels and totals', () => {
  const d=desk(),b=D.blotter(d),html=DV.blotterPanel(b,b.groups,{desk:d});
  for (const g of b.groups) {
    const row=html.match(new RegExp(`<tr class="gsum exp[^\\"]*" id="${g.id}">[\\s\\S]*?<\\/tr>`))[0];
    assert.match(row,/<td colspan="\d+"><div class="desk-group-summary">/);
    assert.equal((row.match(/<td /g)||[]).length,1);
    assert.ok(row.includes(g.label));
    if(g.rows.length>1) { assert.match(row,/Gross .*Net/);assert.match(row,/Open P&amp;L/); }
  }
  assert.match(html,/OKX demo[\s\S]*Demo account — not counted in results/);
});

test('#727 AI fallback is narrow, served AI stops win, and trader pass is a known trigger', () => at711(() => {
  const d=riskDesk711(), raw=d.accounts.positions_index.find(p=>p.symbol==='BMY');
  let b=D.blotter(d), r=b.rows.find(p=>p.symbol==='BMY');
  assert.equal(r.stops.length,1); assert.equal(r.stops[0].trigger,'trader_pass');
  assert.match(DV.blotterPanel(b,b.groups,{desk:d}),/62.09 · AI 6% · trader pass/);
  raw.stops=[{sleeve:'ai-ideas',level:63,trigger:'trader_pass',rule:'AI idea stop 7%',blocked:false,share_usd:2000}];
  r=D.blotter(d).rows.find(p=>p.symbol==='BMY'); assert.equal(r.stops.length,1); assert.equal(r.stop,63);
  raw.stops=[];raw.owners.push('etf-tsmom-ls');
  r=D.blotter(d).rows.find(p=>p.symbol==='BMY'); assert.equal(r.stops.length,0); assert.equal(r.stop,null);
  raw.owners=['ai-ideas'];d.accounts.ai_ideas.ideas.bmy.status='closed';
  assert.equal(D.blotter(d).rows.find(p=>p.symbol==='BMY').stops.length,0);
}));

test('#727 partial-bar stop wording never claims the mark remains below a different evaluated stop', () => at711(() => {
  const d=riskDesk711(), raw=d.accounts.positions_index.find(p=>p.symbol==='ARBUSD');
  raw.current_price=.184627;raw.stops[0].level=.18293;
  d.plan.value.crypto.sleeves['crypto-trend-basket'].explain={'ARB/USD':{close:.1823}};
  const r=D.blotter(d).rows.find(p=>p.symbol==='ARBUSD');
  assert.match(r.next.condition,/rule price 0.1823.*through/);
  assert.doesNotMatch(r.next.condition,/stays below|stays above/);
  assert.ok(r.stops[0].distance>0,'the stale mark and preview close remain different facts');
}));

test('#727 dollar session summary keeps stop and signal reasons, second session, and rule-only provisional scope', () => at711(() => {
  const d=riskDesk711();d.plan.value.bar={complete:false};
  d.plan.value.orders=[{symbol:'VNQ',side:'sell',qty:18,drivers:[{sleeve:'etf-tsmom-ls',held:9,planned:-9,delta:-18,unit:'shares'}]}];
  d.plan.value.session_at='2026-10-09T14:00:00Z';
  d.plan.value.crypto.orders.push({symbol:'BTC/USD',side:'buy',notional:124});
  d.plan.value.crypto.sleeves['crypto-trend-basket'].explain={'ARB/USD':{close:.15}};
  const b=D.blotter(d),next=D.nextActions(d,null,b),br=D.briefing({desk:d,b,tl:[],next});
  const html=DV.accountFigures(br.kpis);
  assert.equal(br.kpis.next.id,'nx-crypto');assert.equal(br.kpis.following[0].id,'nx-us');
  assert.match(html,/sell ≈.*2 stop exits/);assert.match(html,/buy \$124/);
  assert.match(html,/then Fri 17:00 IL VNQ −18 ≈\$1,596 \(momentum flip\) · provisional/);
  assert.equal(D.plannedBySymbol(d).get('VNQ').provisional,true);
  for(const sleeves of [[{name:'ai-ideas'}],[]]) assert.equal(D.etfProvisional({sleeves},d.plan.value),false);
  assert.equal(D.etfProvisional({drivers:[{sleeve:'ai-ideas',delta:-10}],sleeves:[{name:'etf-sma-trend'}]},d.plan.value),false);
  d.plan.value.orders[0].drivers=[{sleeve:'ai-ideas',held:10,planned:0,delta:-10}];
  assert.equal(D.nextActions(d,null,D.blotter(d)).find(n=>n.id==='nx-us').provisional,false);
}));

test('#727 each ETF trigger uses its own rule and fractional leaning units', () => at711(() => {
  const d=riskDesk711(), p=d.accounts.positions_index.find(p=>p.symbol==='VNQ');
  d.alphas.find(a=>a.id==='etf-sma-trend').leanings=[{asset:'VNQ',signal:'in',distance_pct:.064,band:.02}];
  d.alphas.find(a=>a.id==='etf-tsmom-ls').leanings=[{asset:'VNQ',momentum:.023}];
  let r=D.blotter(d).rows.find(r=>r.symbol==='VNQ');
  assert.deepEqual(r.rules.map(r=>r.text),['150d +6.4% · exit −2.0%','mom +2.3% · flips at 0']);
  p.owners=['etf-tsmom-ls'];r=D.blotter(d).rows.find(r=>r.symbol==='VNQ');
  assert.equal(r.rules.length,1); assert.doesNotMatch(r.rules[0].text,/trend/);
  delete d.alphas.find(a=>a.id==='etf-tsmom-ls').leanings;
  assert.equal(D.blotter(d).rows.find(r=>r.symbol==='VNQ').rules[0].text,'momentum rule · level unavailable');
}));

test('#727 review: each served stop protects its own side rather than the net position side', () => at711(() => {
  const raw={symbol:'SPY',asset_class:'us_equity',side:'long',qty:10,current_price:100,market_value:1000,owners:['etf-sma-trend','ai-ideas'],
    stops:[{sleeve:'etf-sma-trend',side:'long',level:90,trigger:'intraday',share_usd:2000,blocked:false},
      {sleeve:'ai-ideas',side:'short',level:106,trigger:'trader_pass',share_usd:1000,blocked:false}]};
  const d={accounts:{positions_index:[raw]},plan:{value:{orders:[],session_at:'2026-10-09T14:00:00Z'}},
    book:{risk:{status:'current',ok_at:'2026-10-08T06:40:00Z',positions:[{symbol:'SPY',atr_pct:.02}]}}};
  for (const mark of [100,110]) {
    raw.current_price=mark;
    const b=D.blotter(d),r=b.rows[0],short=r.stops.find(s=>s.side==='short'),long=r.stops.find(s=>s.side==='long');
    assert.equal(short.distance,(106-mark)/mark);assert.equal(long.distance,(mark-90)/mark);
    assert.equal(r.exception,mark===110);
    assert.equal(D.SORTS.stop(r),short.distance,'sorting reads the most exposed sleeve stop');
    const html=DV.blotterPanel(b,b.groups,{desk:d});
    assert.match(html,/protects: short/);
    if(mark===100) assert.doesNotMatch(html,/6.0% through/);
    else assert.match(html,/3.6% through/);
    const preview={...r,next:{side:'buy'},stopped:{sleeves:['ai-ideas'],provisional:true,bar:{data_through:'2026-10-08'}}};
    assert.match(D.previewExit(preview),mark===100 ? /106.00 \(mark 6.0% below\)/ : /106.00 \(mark 3.6% through\)/);
    preview.quoteStale=true;preview.stopped.rulePrices={'ai-ideas':100};
    assert.match(D.previewExit(preview),/rule price 100.00 6.0% below/,'rule price uses the protected short leg as well');
  }
  const stop={level:106,side:'invalid',trigger:'trader_pass'};
  assert.equal(D.positionStops({stops:[stop]},{mark:100,side:'short'})[0].distance,.06,'legacy invalid stop side falls back to valid row side');
  const unknown=D.positionStops({stops:[stop]},{mark:100,side:'flat'})[0];
  assert.equal(unknown.side,null);assert.equal(unknown.distance,null);
  assert.equal(D.stopDecisions({side:'flat',stops:[unknown]})[0].actionable,false);
}));

// #754 round-four contracts: synthetic records exercise independent backend fields and legacy fallbacks.
const at754 = fn => { M.setNow(()=>Date.parse('2026-10-08T21:32:50Z')); try { fn(); } finally { M.setNow(()=>Date.parse(now)); } };
const desk754 = () => {
  const d=riskDesk711(); d.at='2026-10-08T21:32:50Z';
  d.accounts.alpaca_strategy.dayChangeUSD=-601.37;
  d.accounts.alpaca_strategy.day_parts={total:-601.37,etf_open:112.18,crypto_open:-531.72,unattributed:-181.83,since:'2026-10-07T20:00:00Z'};
  d.alphas[0].risk={kill_basis:'rule',kill:-.25,drawdown:-.051072,used:.2043,as_of:'2026-10-08T00:10:24Z',live:{used_est:.375,drawdown_est:-.093748,at:'2026-10-08T21:31:41Z',basis:'paper mark estimate'}};
  d.book.risk={status:'current',ok_at:d.at,book:{var95_1d_usd:679.65},classes:[{asset_class:'Crypto',share:.7679}],sleeves:[{sleeve:'crypto-trend-basket',capital_usd:9905.04,var95_1d_usd:384.64}],positions:[]};
  d.plan.value.session_at='2026-10-09T14:00:00Z';
  d.plan.value.orders=[{symbol:'VNQ',side:'sell',qty:18,drivers:[{sleeve:'etf-tsmom-ls',held:9,planned:-9,delta:-18}]}];
  return d;
};
test('#754 the larger kill reading leads all summaries with drawdown, fraction headroom and VaR units',()=>at754(()=>{
  const d=desk754(),b=D.blotter(d),br=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b)}),k=br.kpis;
  assert.equal(k.risk.reading.estimated,true); assert.equal(k.risk.used,.375);
  assert.ok(Math.abs(k.risk.margin-.156252)<1e-9); assert.ok(Math.abs(k.risk.headroomVar-4.0237)<.001);
  const html=DV.accountFigures(k);
  assert.match(html,/≈38% of −25% loss limit · est\. −9\.4% drawdown · 15\.6 pp left/);
  assert.match(html,/rule 20% of loss limit \(−5\.1% drawdown\).*03:10 IL/);
  assert.match(html,/4.0× strategy 1-day VaR95 \$385/);
  assert.match(br.answer,/^Coin basket: ≈38% of −25% loss limit used · Next /); assert.match(br.answer,/VNQ −18.*momentum flip/);
  d.alphas[0].demo_usd=0; d.alphas[0].gross_usd=1000;
  assert.match(DV.blotterPanel(b,D.blotterByStrategy(d,null,b),{desk:d,group:'strategy'}),/≈38% of −25% loss limit/);
  d.alphas[0].risk.live={used_est:.6,drawdown_est:-.15,pp_left:.1};
  assert.match(D.riskEntries(d,D.blotter(d),null).find(x=>x.key.startsWith('kill:')).text,/≈60% of −25% loss limit.*10\.0 pp left/);
  assert.equal(D.killReading({...d.alphas[0].risk,live:{used_est:0,drawdown_est:0}}).estimated,false);
}));
test('#754 close decisions group by sleeve, ignore planned exits and wait until the close decision window',()=>at754(()=>{
  const d=desk754(),row=d.accounts.positions_index.find(r=>r.symbol==='ADAUSD');
  row.stops[0].level=.201; d.book.risk.positions=[{symbol:'ADAUSD',atr_pct:.03}];
  const b=D.blotter(d),entries=D.riskEntries(d,b,null);
  assert.ok(entries.some(e=>e.key==='close:crypto-trend-basket' && /ADA no planned exit/.test(e.text)));
  assert.ok(!entries.some(e=>/VNQ/.test(e.text)),'the scheduled momentum flip is not an exception');
  assert.equal(b.rows.find(r=>r.symbol==='ARBUSD').exception,false,'scheduled basket exit folds under its sleeve warning');
  row.current_price=.202; row.stops[0].level=.201;
  let r=D.blotter(d).rows.find(r=>r.symbol==='ADAUSD');
  assert.equal(D.stopDecisions(r).find(x=>x.close).actionable,false,'2.5 hours before close is outside the window');
  assert.equal(D.stopDecisions(r,Date.parse('2026-10-08T23:00:00Z')).find(x=>x.close).actionable,true);
  const br=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b),system:{sources:[{name:'Account',status:'fresh'}]},ordersComplete:true});
  assert.equal(br.kpis.exceptions,br.attention.length); assert.ok(br.attention.length<=5);
}));
test('#758 ordinary basket close-stop proximity remains quiet after target-gap restoration',()=>at754(()=>{
  const d=desk754(),raw=d.accounts.positions_index.find(r=>r.symbol==='ADAUSD');
  raw.current_price=.205;raw.stops[0].level=.201;raw.review='on target';
  d.accounts.positions_index=[raw];d.accounts.kalshi_demo.positions=[];d.plan.value.crypto.orders=[];
  d.book.risk.positions=[{symbol:'ADAUSD',atr_pct:.03}];
  const b=D.blotter(d),time=Date.parse('2026-10-08T23:00:00Z'),decision=D.stopDecisions(b.rows[0],time)[0];
  assert.ok(decision.atr>.25 && decision.atr<1);assert.equal(decision.actionable,false);
  assert.equal(b.rows[0].exception,false);assert.deepEqual(D.riskEntries(d,b,null,[],time),[]);
}));
test('#754 quote references change stop distance, badge and judgement together without changing crypto valuation',()=>at754(()=>{
  const d=desk754(),raw=d.accounts.positions_index.find(r=>r.symbol==='ADAUSD');
  raw.current_price=.2;raw.stops[0].level=.195;raw.stop_state=null;raw.stale_quote={last_trade_at:'2026-10-08T17:00:00Z'};
  raw.stop_ref={price:.19,at:'2026-10-08T21:32:00Z',state:'through',basis:'quote_mid',label:'alpaca quote mid'};
  raw.stops[0].distance_pct_ref=(.19-.195)/.19;
  let b=D.blotter(d),r=b.rows.find(r=>r.symbol==='ADAUSD');
  assert.equal(r.mark,.2);assert.equal(r.value,20);assert.equal(r.stopState,'through');
  assert.equal(r.stops[0].distance,raw.stops[0].distance_pct_ref);assert.equal(r.exception,true);
  assert.match(DV.blotterPanel(b,b.groups,{desk:d}),/quote mid/);
  assert.match(D.riskEntries(d,b,null).find(x=>x.key.startsWith('close:')).text,/quote mid where served/);
  raw.stop_ref.at='2026-10-08T19:00:00Z'; b=D.blotter(d);r=b.rows.find(r=>r.symbol==='ADAUSD');
  assert.equal(r.stopReference,undefined);assert.equal(r.stopState,null);assert.ok(r.stops[0].distance>0);
  assert.equal(D.stopDecisions(r)[0].d,null,'stale broker prints do not establish a fresh stop decision');
}));
test('#754 after-hours ETF display and day bridge separate session marks, account-read AH prints and closed-sale amounts',()=>at754(()=>{
  const d=desk754(),raw=d.accounts.positions_index.find(r=>r.symbol==='VNQ');
  raw.current_price=89.61;raw.market_value=111*89.61;raw.unrealized_intraday_pl=102.12;
  raw.session_close={price:89.33,session:'2026-10-08',basis:'sip'};raw.ext_change_usd=111*(89.61-89.33);raw.mark_at=d.at;
  Object.assign(d.accounts.alpaca_strategy.day_parts,{etf_session:81.10,etf_after_hours:31.08,closed_since:[{symbol:'ETH/USD',side:'sell',at:'2026-10-08T15:21:24Z',usd:4693.25}]});
  const b=D.blotter(d),r=b.rows.find(r=>r.symbol==='VNQ'),br=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b)});
  assert.equal(r.mark,89.33);assert.equal(r.value,111*89.33);assert.ok(Math.abs(r.day-(102.12-31.08))<1e-8);
  assert.equal(br.kpis.day,-632.45);assert.equal(br.kpis.sessionDay,true);
  const html=DV.blotterPanel(b,b.groups,{desk:d});assert.match(html,/89.61[\s\S]*account mark · 00:32 IL read/);
  assert.equal(D.portfolioPrice(r),89.61);assert.equal(D.portfolioValue(r),111*89.61);
  assert.equal(br.kpis.accountDay,-601.37);
  assert.match(DV.accountFigures(br.kpis),/closed\/cut since close: ETH sell \$4,693.*sale amounts, not P&amp;L attribution/);
  assert.equal(D.outsideUSHours(Date.parse('2026-10-08T15:00:00Z')),false);
}));
test('#788 overnight risk retains horizon fallbacks secondarily while portfolio facts remain primary',()=>at754(()=>{
  const d=desk754();Object.assign(d.book.risk,{horizons:{to_us_open:{crypto_var95_usd:420,crypto_var95_post_plan_usd:290}},post_plan:{var95_1d_usd:500},scenarios:[{name:'Crypto −10%',pnl_usd:-100,by_class:[{asset_class:'Crypto',pnl_usd:-100},{asset_class:'US equities',pnl_usd:0}]}]});
  const b=D.blotter(d),br=D.briefing({desk:d,b,tl:[],next:[]}),html=DV.accountFigures(br.kpis),primary=html.split('aria-label="Alpaca paper portfolio summary">')[1].split('</dl>')[0];
  assert.deepEqual([...primary.matchAll(/data-stat="(\w+)"/g)].map(m=>m[1]),['equity','cash','invested','day']);
  assert.doesNotMatch(primary,/crypto 77%|risk|kill/);
  assert.match(html,/crypto 77% of risk · crypto to US open \$420 · after plan \$290/);
  assert.match(html,/Crypto −10%.*Crypto −\$100.*US equities \$0/s);
  delete d.book.risk.horizons;const fallback=DV.accountFigures(D.briefing({desk:d,b,tl:[],next:[]}).kpis);
  assert.match(fallback,/crypto to US open unknown · after plan unknown/);
}));
test('#754 recap crosses Israel midnight, separates minute stops and does not diff crypto-only events as whole plans',()=>at754(()=>{
  const d=desk754(),submitted=[{symbol:'BTC/USD',side:'buy',filled_qty:'1',filled_avg_price:'100',status:'filled',asset_class:'crypto',submitted_at:'2026-10-08T00:11:00Z',ref:'lab-2026-10-08-crypto-BTC'},
    {symbol:'ETH/USD',side:'sell',filled_qty:'1',filled_avg_price:'90',status:'filled',asset_class:'crypto',submitted_at:'2026-10-08T15:21:00Z',ref:'lab-stop-202610081521-crypto-trend-ETHUSD'}];
  const newPlan='New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 15 orders';
  const delta='Crypto plan changed for 2026-10-09T00:10:00Z: +buy DOT; −sell ADA (14 orders)';
  const activity=[{id:1,kind:'plan',at:'2026-10-08T19:00:00Z',message:newPlan},{id:2,kind:'plan',at:'2026-10-08T20:00:00Z',message:delta},{id:3,kind:'plan',at:'2026-10-08T21:00:00Z',message:newPlan}];
  const tl=D.timeline({desk:d,orders:submitted,activity}),sessions=tl.filter(x=>x.session);
  assert.deepEqual(sessions.map(x=>x.session.kind),['stop','session']);assert.equal(tl.filter(x=>x.who==='planner').length,2);
  assert.ok(tl.some(x=>x.text===delta));assert.equal(D.tradingWindow(d).label,'since Wed 23:00 IL');
  const b=D.blotter(d),br=D.briefing({desk:d,b,tl,next:[],ordersComplete:true});
  assert.match(br.sentences.find(s=>s.k==='Bot did').parts[0],/since Wed 23:00 IL: 18:21 IL a stop sold ETH \$90\.00 · 03:11 IL crypto session 1\/1 filled$/);
}));
test('#758 typed crypto plans remain planner operations without changing the US plan diff',()=>at754(()=>{
  const d=desk754(),whole='New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 15 orders';
  const typed='Crypto plan changed for 2026-10-09T00:10:00Z: +buy DOT; −sell ADA (14 orders)';
  const legacy='Crypto plan changed for 2026-10-09T00:10:00Z: +buy SOL (15 orders)',usNote='US plan unchanged: waiting for the next session';
  const activity=[
    {id:1,kind:'plan',at:'2026-10-08T19:00:00Z',message:whole},
    {id:2,kind:'crypto_plan',at:'2026-10-08T19:30:00Z',message:typed},
    {id:3,kind:'plan',at:'2026-10-08T20:00:00Z',message:legacy},
    {id:4,kind:'plan',at:'2026-10-08T20:30:00Z',message:whole},
    {id:5,kind:'plan',at:'2026-10-08T21:00:00Z',message:usNote},
    {id:6,kind:'plan',at:'2026-10-08T21:15:00Z',message:whole.replace('18 VNQ','19 VNQ')}
  ];
  const tl=D.timeline({desk:d,activity});
  assert.equal(tl.length,5);assert.ok(tl.every(x=>x.who==='planner'));
  for(const [id,text] of [[2,typed],[3,legacy],[5,usNote]]) {
    const event=tl.find(x=>x.id===`tl-plan-${id}`);assert.equal(event.text,text);assert.equal(event.full,text);
  }
  assert.equal(tl.find(x=>x.id==='tl-plan-6').text,'Plan changed: US session 1 → 1 orders (+ sell 19 VNQ)');
  assert.ok(!tl.some(x=>x.id==='tl-plan-4'));
}));
test('#754 nonpositive preview prices fall back to labelled broker marks and cover/flip drivers survive',()=>at754(()=>{
  const d=desk754();d.accounts.positions_index=[{symbol:'PEPEUSD',asset_class:'crypto',qty:100000000,current_price:.000003,market_value:300,side:'long',owners:['crypto-trend-basket'],stale_quote:{last_trade_at:'2026-10-08T17:00:00Z'},stops:[]}];
  d.plan.value.crypto.orders=[{symbol:'PEPE/USD',side:'sell',qty:'100000000'}];d.plan.value.crypto.sleeves['crypto-trend-basket'].explain={'PEPE/USD':{close:0}};
  let nx=D.nextActions(d,null,D.blotter(d)).find(x=>x.crypto);
  assert.equal(nx.sellUsd,300);assert.match(nx.detail,/stale broker marks included/);assert.match(D.actionTime(nx),/03:10 IL \(00:10 UTC\)/);
  d.accounts.positions_index[0].current_price=0;nx=D.nextActions(d,null,D.blotter(d)).find(x=>x.crypto);assert.equal(nx.sellUsd,null);
  d.plan.value.orders=[{symbol:'IEF',side:'buy',qty:1,position_effect:'buy_to_cover',drivers:[{sleeve:'etf-tsmom-ls',held:-22,planned:-21,delta:1}]}];
  assert.match(D.nextActions(d,null,D.blotter(d)).find(x=>x.et).detail,/cover value unknown/);
}));
test('#840 a sell the served drift row makes is a trim to target, never an other sell, and drift is no flip, exit or rule',()=>at754(()=>{
  // the product critic's BTC sell of 0.001021: crypto-trend +$3.34 alone, the broker's $5,168 against the sleeve's $5,052 the rest
  const d=desk754();d.plan.value.crypto.sleeves['crypto-trend-basket'].stopped=[];
  const drift=(held,planned,unit='usd')=>({sleeve:'drift',held,planned,delta:+(planned-held).toFixed(2),unit});
  d.plan.value.crypto.orders=[{symbol:'BTC/USD',side:'sell',qty:'0.001021',drivers:[drift(5168,5052.12),{sleeve:'crypto-trend',held:5052.12,planned:5055.46,delta:3.34,unit:'usd'}]}];
  let nx=D.nextActions(d,null,D.blotter(d)).find(x=>x.crypto);
  assert.match(nx.detail,/^sell ≈\$8\d\S* \(1 trim to target\)$/,nx.detail);  // 0.001021 × the $82,562 mark; 'other sell' before
  assert.doesNotMatch(nx.single,/flip/);
  // a sleeve's exit beside a drift row stays a signal exit; two drift sells count as trims to target
  d.plan.value.crypto.orders.push({symbol:'ETH/USD',side:'sell',qty:.2178839,drivers:[{sleeve:'crypto-trend-basket',held:640.77,planned:0,delta:-640.77,unit:'usd'},drift(5397.6,5500.28)]});
  assert.match(D.nextActions(d,null,D.blotter(d)).find(x=>x.crypto).detail,/\(1 signal exit, 1 trim to target\)/);
  d.plan.value.crypto.orders[1]={symbol:'ADA/USD',side:'sell',qty:10,drivers:[{sleeve:'crypto-trend-basket',held:20,planned:20,delta:0,unit:'usd'},drift(22,20)]};
  assert.match(D.nextActions(d,null,D.blotter(d)).find(x=>x.crypto).detail,/\(2 trims to target\)/);
  // a US drift sell through zero (no leaning against it, unlike VNQ's) is no sleeve's flip and qualifies nothing on the unfinished bar
  d.plan.value.bar={complete:false};
  d.plan.value.orders=[{symbol:'IWM',side:'sell',qty:5,drivers:[{sleeve:'etf-tsmom-ls',held:-2,planned:-2,delta:0,unit:'shares'},drift(3,-2,'shares')]}];
  nx=D.nextActions(d,null,D.blotter(d)).find(x=>x.et);
  assert.match(nx.detail,/\(1 trim to target\)/);assert.doesNotMatch(nx.single,/flip/);assert.equal(nx.provisional,false);
}));
test('#754 AI duplicate rule reviews fold, backend supersession stands, disabled paging is configuration',()=>at754(()=>{
  const d=desk754();d.analyst.reviews={at:d.at,items:[{symbol:'ADAUSD',verdict:'watch',why:'basket by rule; remains out'},{symbol:'DOTUSD',verdict:'watch',why:'basket by rule; remains out'},{symbol:'VNQ',verdict:'watch',why:'distinct rate risk'}]};
  const ai=D.aiAnalyst(d,M.NOW(),[],{today:{analyst_superseded:{plan_at:'2026-10-08T20:00:00Z',changes:['crypto changed']}}});
  assert.equal(ai.reviews.superseded,true);assert.equal(ai.reviews.visibleFlagged.length,1);assert.equal(ai.reviews.folded[0].n,2);
  const reviews=DV.reviewExceptions(ai);assert.match(reviews,/3 watch · 2 rule-only coin reviews/);assert.match(reviews,/distinct rate risk/);assert.doesNotMatch(reviews,/flagged/);
  const b=D.blotter(d),system={sources:[{name:'Production alerts (ops/jobs/alerts.py)',status:'disabled',error:'disabled: token absent'},{name:'Preview',status:'running'}]};
  let br=D.briefing({desk:d,b,tl:[],next:[],system});assert.equal(br.healthWarn,false);assert.equal(br.pagingOff,true);assert.match(DV.briefingPanel(br),/Paging off · owner decision/);
  system.sources.push({name:'Risk',status:'stale'});br=D.briefing({desk:d,b,tl:[],next:[],system});assert.equal(br.healthWarn,true);assert.ok(br.attention.some(x=>/Risk: job stale/.test(x.text)));
}));


test('#754 stale close decisions require a current dated preview and a valid quote reference contract',()=>at754(()=>{
  const d=desk754(),raw=d.accounts.positions_index.find(r=>r.symbol==='ADAUSD');
  raw.current_price=.21;raw.stops[0].level=.205;raw.stale_quote={last_trade_at:'2026-10-08T17:00:00Z'};
  const sleeve=d.plan.value.crypto.sleeves['crypto-trend-basket'];sleeve.explain={'ADA/USD':{close:.2}};
  const decision=()=>D.stopDecisions(D.blotter(d).rows.find(r=>r.symbol==='ADAUSD'))[0];
  assert.equal(decision().actionable,true);assert.equal(decision().basis,'preview bar price');
  d.plan.value.crypto.bar.data_through='2026-10-07';assert.equal(decision().d,null);
  d.plan.value.crypto.bar.data_through='2026-10-08';d.plan.restored={ok_at:'2026-10-08T12:00:00Z'};assert.equal(decision().d,null);
  delete d.plan.restored;sleeve.explain['ADA/USD'].close=0;assert.equal(decision().d,null);
  for (const patch of [{basis:'unknown'},{state:undefined},{at:'bad date'},{price:0}]) {
    raw.stop_ref={price:.2,basis:'quote_mid',state:'through',at:'2026-10-08T21:32:00Z',...patch};
    assert.equal(D.blotter(d).rows.find(r=>r.symbol==='ADAUSD').stopReference,undefined);
  }
}));

test('#754 review: opposing sleeve legs remove their signed after-hours share for either net account side',()=>at754(()=>{
  for (const net of [1,-1]) {
    const d=desk754(),longQty=net===1 ? 10 : 9,shortQty=net===1 ? 9 : 10;
    d.accounts.positions_index=[{symbol:'SPY',asset_class:'us_equity',side:net===1 ? 'long' : 'short',qty:net,current_price:110,market_value:net*110,unrealized_intraday_pl:net*10,unrealized_pl:net*10,owners:['long-rule','short-rule'],stops:[],session_close:{price:100,session:'2026-10-08',basis:'sip'},ext_change_usd:net*10,mark_at:d.at}];
    d.book.exposure=[{underlying:'US equities',legs:[{symbol:'SPY',venue:'alpaca',alpha:'long-rule',usd:longQty*110},{symbol:'SPY',venue:'alpaca',alpha:'short-rule',usd:-shortQty*110}]}];
    d.alphas=[{id:'long-rule',demo_usd:0,gross_usd:longQty*110,today_pl:longQty*10,open_pl:longQty*10},{id:'short-rule',demo_usd:0,gross_usd:shortQty*110,today_pl:-shortQty*10,open_pl:-shortQty*10}];
    const b=D.blotter(d),groups=D.blotterByStrategy(d,null,b),long=groups.find(g=>g.title==='long-rule').rows[0],short=groups.find(g=>g.title==='short-rule').rows[0];
    assert.equal(long.side,'long');assert.equal(short.side,'short');assert.equal(long.qty,longQty);assert.equal(short.qty,shortQty);
    assert.equal(long.day,0);assert.equal(short.day,0,'a short share of AH gains is removed with its negative sign');
    assert.equal(long.value,longQty*100);assert.equal(short.value,-shortQty*100);
    assert.equal(D.portfolioPrice(long),110);assert.equal(D.portfolioPrice(short),110);
    assert.equal(D.portfolioValue(long),longQty*110);assert.equal(D.portfolioValue(short),-shortQty*110);
    assert.equal(long.value+short.value,b.rows[0].value);assert.equal(b.rows[0].value,net*100);
    const html=DV.blotterPanel(b,groups,{desk:d,group:'strategy'});
    assert.match(html,/ETF day: session close/);assert.match(html,/Open day · broker marks/);assert.match(html,/Open P&amp;L · broker marks/);
    assert.match(html,new RegExp(`Paper \\(broker marks\\) \\$${(longQty*110).toLocaleString('en-US')}`));
    assert.equal(groups.find(g=>g.title==='short-rule').money.today_pl,-shortQty*10,'canonical alpha day remains the served broker-mark figure');
  }
}));

test('#754 review: served closes govern Risk, day and ETF rows on NYSE early closes and holidays',()=>{
  try {
    for (const [at,session,basis] of [['2026-11-27T19:00:00Z','2026-11-27','iex'],['2026-11-26T19:00:00Z','2026-11-25','sip']]) {
      M.setNow(()=>Date.parse(at));const d=desk754();d.at=at;
      d.accounts.positions_index=[{symbol:'SPY',asset_class:'us_equity',side:'long',qty:1,current_price:110,market_value:110,unrealized_intraday_pl:10,owners:['etf-sma-trend'],stops:[],session_close:{price:100,session,basis},ext_change_usd:10,mark_hours:'extended',mark_at:at}];
      Object.assign(d.accounts.alpaca_strategy,{asOf:at,dayChangeUSD:10,day_parts:{total:10,etf_open:10,etf_session:0,etf_after_hours:10,crypto_open:0,unattributed:0}});
      assert.equal(D.outsideUSHours(),false,'the weekday fallback alone cannot know this NYSE closure');
      assert.equal(D.usSessionClosed(d),true,'a valid served close establishes the actual closed-session context');
      const sameAsClose={...d.accounts.positions_index[0],current_price:100,market_value:100,unrealized_intraday_pl:0,ext_change_usd:0,mark_hours:'regular'};
      assert.equal(D.usSessionClosed({accounts:{positions_index:[sameAsClose]}}),true,'a broker mark equal to the close is still outside the NYSE session');
      const b=D.blotter(d),br=D.briefing({desk:d,b,tl:[],next:[]});
      assert.equal(b.rows[0].mark,100);assert.equal(b.rows[0].value,100);assert.equal(b.rows[0].day,0);
      assert.equal(br.kpis.overnight,true);assert.equal(br.kpis.day,0);assert.equal(br.kpis.sessionDay,true);
      const primary=DV.accountFigures(br.kpis).split('aria-label="Alpaca paper portfolio summary">')[1].split('</dl>')[0];
      assert.match(primary,/data-stat="equity"/);assert.match(primary,/Account day P&amp;L/);assert.doesNotMatch(primary,/data-stat="(risk|kill)"|exceptions/);
      d.accounts.positions_index[0].session_close=null;assert.equal(D.usSessionClosed(d),false,'legacy or unavailable closes retain the labelled clock fallback');
      assert.equal(D.blotter(d).rows[0].mark,110);
      for (const close of [{price:0,session,basis},{price:100,session:'2026-02-30',basis},{price:100,session:'2027-01-01',basis},{price:100,session,basis:'unknown'}]) {
        d.accounts.positions_index[0].session_close=close;assert.equal(D.usSessionClosed(d),false,'malformed/future close records do not establish closed-session context');
      }
    }
  } finally { M.setNow(()=>Date.parse(now)); }
});


test('#788 core position columns remain present when every reported value is unknown',()=>{
  const d=desk(),b=D.blotter(d);
  for (const r of b.rows) Object.assign(r,{qty:null,avg:null,mark:null,value:null,pnl:null,brokerMark:null,brokerValue:null});
  const html=DV.blotterPanel(b,b.groups,{desk:d});
  for (const key of ['name','side','qty','entry','mark','value','pnl']) {
    assert.match(html,new RegExp(`<th class="p1[^"\\n]*"[^>]*><button[^>]*data-sort="${key}"`));
  }
  assert.match(html,/Avg entry/);assert.match(html,/Open P&amp;L is unrealized/);
  const row=html.match(/<tr[^>]*data-position-key="alpaca\|SPY"[^>]*>[\s\S]*?<\/tr>/)[0];
  assert.match(row,/<td class="p1 n c-val is-empty" data-label="Value"><span>—<\/span>/);
  assert.match(row,/<td class="p1 n c-pnl is-empty" data-label="Open P&amp;L"><span class="na">—<\/span>/);
});

test('#788 primary portfolio uses only current Alpaca figures and keeps account day distinct from open P&L',()=>{
  const d=desk();d.accounts.alpaca_strategy.cash=79000;
  // Invested is served (lab/desk/book.py invested), never summed from the rows: at risk leads, the buffer and the gross beside it.
  d.accounts.alpaca_strategy.invested={gross_usd:20591,gross_pct:0.20591,ex_cash_usd:20591,ex_cash_pct:0.20591,cash_equivalent_usd:0,cash_equivalents:['BIL'],equity_usd:100000,as_of:d.accounts.alpaca_strategy.asOf,source:'Alpaca paper account read',basis:'gross',reason:null};
  const render=()=>{const b=D.blotter(d);return D.briefing({desk:d,b,tl:[],next:[]});};
  let br=render(),html=DV.accountFigures(br.kpis),primary=html.split('<details')[0];
  assert.equal(br.kpis.accountDay,-31.5);assert.equal(br.kpis.portfolioExposure.gross,20591);
  assert.match(primary,/Alpaca · strategy paper account/);assert.match(primary,/Account equity[\s\S]*\$100,000/);
  assert.match(primary,/Cash[\s\S]*\$79,000/);assert.match(primary,/Invested[\s\S]*\$20,591/);
  assert.match(primary,/Account day P&amp;L[\s\S]*−\$31.50/);
  assert.doesNotMatch(primary,/Closest kill|closed\/cut|unattributed|scenarios/);
  for(const status of ['stale','restored','failed']) {
    d.accounts.alpaca_strategy.status=status;br=render();primary=DV.accountFigures(br.kpis).split('<details')[0];
    assert.equal(br.kpis.accountDay,null);assert.equal(br.kpis.portfolioExposure.gross,null);
    assert.match(primary,/figures unknown/);assert.doesNotMatch(primary,/\$100,000|\$79,000|\$20,591|−\$31.50/);
  }
  d.accounts.alpaca_strategy.status='current';d.accounts.alpaca_strategy.error='timeout';
  assert.equal(render().kpis.accountDay,null);
});

test('#788 overnight displayed prices and values sort by broker facts, never fall back to a session close',()=>{
  const rows=[{name:'A',sessionClose:{price:100},mark:100,value:200,brokerMark:90,brokerValue:180},
    {name:'B',sessionClose:{price:50},mark:50,value:100,brokerMark:110,brokerValue:220},
    {name:'Unknown',sessionClose:{price:500},mark:500,value:500,brokerMark:null,brokerValue:null}];
  assert.deepEqual(D.sortRows(rows,{key:'value',dir:'desc'}).map(r=>r.name),['B','A','Unknown']);
  assert.deepEqual(D.sortRows(rows,{key:'mark',dir:'asc'}).map(r=>r.name),['A','B','Unknown']);
  assert.equal(D.portfolioPrice(rows[2]),null);assert.equal(D.portfolioValue(rows[2]),null);
  assert.equal(D.portfolioExposure(rows).gross,null);
});


test('#788 a confirmed empty account is zero invested; missing or incomplete position reads stay unknown',()=>{
  const d=desk();const k=()=>D.briefing({desk:d,b:D.blotter(d),tl:[],next:[]}).kpis;
  d.accounts.positions_index=[];
  assert.equal(k().portfolioExposure.gross,0);assert.equal(k().portfolioExposure.grossPct,0);
  d.accounts.alpaca_strategy.invested={gross_usd:0,gross_pct:0,ex_cash_usd:0,ex_cash_pct:0,cash_equivalent_usd:0,cash_equivalents:['BIL'],equity_usd:100000,as_of:null,source:'Alpaca paper account read',basis:'gross',reason:null};
  assert.match(DV.accountFigures(k()).split('<details')[0],/Invested<\/dt><dd class="stat-v[^"]*"[^>]*>\$0<\/dd>/, 'a served zero is $0, not a dash');
  d.accounts.alpaca_strategy.invested={ex_cash_usd:null,reason:'no market value for SPY',cash_equivalents:['BIL']};
  assert.match(DV.accountFigures(k()).split('<details')[0],/data-stat="invested" data-tip="[^"]*no market value for SPY[^"]*" tabindex="0"><dt>Invested<\/dt><dd class="stat-v[^"]*"><span class="stat-na">—<\/span>/, 'the served reason is the dash\'s');
  delete d.accounts.positions_index;assert.equal(k().portfolioExposure.gross,null);
  d.accounts.positions_index=[{symbol:'SPY',asset_class:'us_equity',side:'long',qty:1,current_price:100,market_value:null,owners:['etf-sma-trend']}];
  assert.equal(k().portfolioExposure.gross,null);
  d.accounts.positions_index=[];d.accounts.alpaca_strategy.status='failed';assert.equal(k().portfolioExposure.gross,null);
  assert.doesNotMatch(D.deskAnswer({day:-632,accountDay:-601,next:{at:now,orderCount:1}}),/day|632|601/,'the action answer must not duplicate a different daily P&L');
  assert.equal(D.deskAnswer({accountDay:0}), 'Execution preview and risk estimates unavailable');
});

// ---------------------------------------------------------------- audit follow-ups (#758)
const groupHead = (html, id) => html.match(new RegExp(`<tr class="gsum[^"]*" id="${id}">[\\s\\S]*?</tr>`))[0].replace(/<[^>]*>/g,' ').replace(/&amp;/g,'&').replace(/\s+/g,' ').trim();
test('audit: No strategy headers sum their rows; sleeve-money text only for served sleeves',()=>at754(()=>{
  const d=desk754(), row=(symbol,owners,extra={})=>({symbol,asset_class:'crypto',side:'long',qty:1,current_price:100,market_value:100,unrealized_intraday_pl:2,unrealized_pl:-5,owners,stops:[],...extra});
  // Production serves owners ['unassigned'] for coins no strategy owns: an orphan, not a sleeve called "unassigned".
  d.accounts.positions_index=[row('PEPEUSD',['unassigned'],{market_value:245.97,unrealized_intraday_pl:3.05,unrealized_pl:-24.9}),row('SHIBUSD',[],{market_value:0,unrealized_intraday_pl:0,unrealized_pl:0}),
    row('BTCUSD',['crypto-trend']),row('ETHUSD',['no-money-sleeve'])];
  d.alphas=[{id:'crypto-trend',demo_usd:0,gross_usd:100,today_pl:2,open_pl:-5,risk:null},{id:'no-money-sleeve',risk:null}];
  delete d.accounts.kalshi_demo;  // Alpaca rows only
  let b=D.blotter(d),groups=D.blotterByStrategy(d,null,b),html=DV.blotterPanel(b,groups,{desk:d,group:'strategy'});
  assert.ok(!groups.some(g=>g.title==='unassigned'),'an unserved owner is not a strategy group');
  const none=groups.find(g=>g.id==='grp-none');
  assert.deepEqual(none.rows.map(r=>r.symbol).sort(),['PEPEUSD','SHIBUSD']);
  assert.equal(none.day,3.05);assert.ok(Math.abs(none.pnl+24.9)<1e-9);assert.ok(Math.abs(none.value-245.97)<1e-9);
  const head=groupHead(html,'grp-none');
  assert.match(head,/No strategy 2 ORPHAN Gross \$246 · Net \$246 Open day \+\$3\.05 Open P&L −\$24\.90/);
  assert.doesNotMatch(head,/sleeve money|—/);
  // A served sleeve without sleeve money still says so; a single-row group shows no header figures.
  assert.match(DV.blotterPanel(b,groups.map(g=>g.title==='no-money-sleeve' ? {...g,rows:[...g.rows,g.rows[0]]} : g),{desk:d,group:'strategy'}),/Paper strategy money unavailable/);
  // Partly known: the known rows' sum, marked partial; none known: a dash.
  d.accounts.positions_index[1].unrealized_intraday_pl=null;
  b=D.blotter(d);groups=D.blotterByStrategy(d,null,b);
  assert.equal(groups.find(g=>g.id==='grp-none').day,null);
  assert.deepEqual(groups.find(g=>g.id==='grp-none').partial.day,{value:3.05,known:1,n:2});
  assert.match(groupHead(DV.blotterPanel(b,groups,{desk:d,group:'strategy'}),'grp-none'),/Open day \+\$3\.05 partial · 1 of 2 Open P&L −\$24\.90/);
  d.accounts.positions_index[0].unrealized_intraday_pl=null;
  b=D.blotter(d);groups=D.blotterByStrategy(d,null,b);
  assert.match(groupHead(DV.blotterPanel(b,groups,{desk:d,group:'strategy'}),'grp-none'),/Open day — Open P&L/);
}));

test('audit: % eq is the share of the broker value the Value column shows, also outside US hours',()=>at754(()=>{
  const d=desk754();d.accounts.alpaca_strategy.equity=10000;
  d.accounts.positions_index=[{symbol:'SPY',asset_class:'us_equity',side:'long',qty:10,current_price:110,market_value:1100,unrealized_intraday_pl:100,unrealized_pl:100,owners:['etf-sma-trend'],stops:[],session_close:{price:100,session:'2026-10-08',basis:'sip'},ext_change_usd:100,mark_at:d.at}];
  const b=D.blotter(d),r=b.rows[0];
  assert.ok(r.sessionClose,'the session-close context applies');
  assert.equal(D.portfolioValue(r),1100);assert.equal(r.value,1000,'the session-close value stays for day/risk context');
  assert.equal(r.pct,0.11);
  const row=DV.blotterPanel(b,b.groups,{desk:d}).match(/<tr[^>]*data-position-key="alpaca\|SPY"[^>]*>[\s\S]*?<\/tr>/)[0];
  assert.match(row,/c-val" data-label="Value"><span>\$1,100</);assert.match(row,/>11%</);
  assert.equal(D.blotterByStrategy(d,null,b).find(g=>g.title==='etf-sma-trend').rows[0].pct,0.11);
}));

test('audit: a split day bridge names after-hours itself; only the session-close line says what the account day includes',()=>at754(()=>{
  const d=desk754();
  d.accounts.positions_index=[{symbol:'SPY',asset_class:'us_equity',side:'long',qty:1,current_price:110,market_value:110,unrealized_intraday_pl:10,owners:['etf-sma-trend'],stops:[],session_close:{price:100,session:'2026-10-08',basis:'sip'},ext_change_usd:10,mark_at:d.at}];
  Object.assign(d.accounts.alpaca_strategy,{dayChangeUSD:10,day_parts:{total:10,etf_open:10,etf_session:0,etf_after_hours:10,crypto_open:0,unattributed:0}});
  const html=DV.accountFigures(D.briefing({desk:d,b:D.blotter(d),tl:[],next:[]}).kpis);
  const day=html.match(/Day P&amp;L: [^<]*/)[0];
  assert.match(day,/Stocks\/ETFs session \$0\.00 · AH \+\$10\.00/);
  assert.doesNotMatch(day,/after-hours prints/);
  assert.match(html,/US session close \+ crypto day: \$0\.00; account day above includes ETF after-hours prints\./);
  delete d.accounts.alpaca_strategy.day_parts.etf_after_hours;delete d.accounts.alpaca_strategy.day_parts.etf_session;
  assert.match(DV.accountFigures(D.briefing({desk:d,b:D.blotter(d),tl:[],next:[]}).kpis),/Day P&amp;L: Stocks\/ETFs \+\$10\.00[^<]*marks include after-hours prints/);
}));

test('audit: removed dead outputs stay removed',()=>{
  const d=desk(),b=D.blotter(d),br=D.briefing({desk:d,b,tl:[],next:[]});
  for (const name of ['stopRisks','todayIL','marketConditions','marketReferences']) assert.equal(D[name],undefined,name);
  assert.equal(b.total,undefined);assert.ok(b.rows.every(r=>!('afterHours' in r)));
  for (const key of ['crypto','exposure','servedAt']) assert.ok(!(key in br.kpis),key);
  for (const key of ['conditions','references','held']) assert.ok(!(key in br),key);
  assert.ok(!br.sentences.some(s=>['Holding','Moved'].includes(s.k)));
});

// #850: the Desk stops flooding the reader (critic 2026-10-13, ranks 6 and 9).
test('#850 probe legs leave the closed/cut list as one count; strategy fills stay',()=>at754(()=>{
  const d=desk754();
  const leg=(symbol,side,at,usd,tag)=>({symbol,side,at,usd,tag});
  Object.assign(d.accounts.alpaca_strategy.day_parts,{etf_session:81.10,etf_after_hours:31.08,closed_since:[
    leg('ETH/USD','sell','2026-10-08T15:21:24Z',4693.25,'strategy'),leg('BTC/USD','sell','2026-10-08T12:01:00Z',20,'probe'),leg('BTC/USD','buy','2026-10-08T12:00:00Z',20,'probe'),
    leg('BTC/USD','sell','2026-10-08T13:01:00Z',20,'probe'),leg('BMY','sell','2026-10-08T14:00:00Z',97.78,null)]});
  const br=D.dayBridge(d.accounts.alpaca_strategy);
  assert.equal(br.probes,3);
  assert.match(br.text,/closed\/cut since close: ETH sell \$4,693 18:21 IL; BMY sell \$97.78 17:00 IL \(sale amounts, not P&L attribution; 3 test-order legs not listed \(cost checks\)\)$/,br.text);
  assert.doesNotMatch(br.text,/BTC/);
  d.accounts.alpaca_strategy.day_parts.closed_since=[leg('BTC/USD','sell','2026-10-08T12:01:00Z',20,'probe')];
  assert.match(D.dayBridge(d.accounts.alpaca_strategy).text,/closed\/cut since close: none; 1 test-order leg not listed/);
  d.accounts.alpaca_strategy.day_parts.closed_since=[];
  assert.doesNotMatch(D.dayBridge(d.accounts.alpaca_strategy).text,/closed\/cut/);
}));
test('#850 a sleeve out of more than three names is a count with the names in the hover',()=>{
  const d=desk();
  d.accounts.alpaca_strategy.cash_parts={sleeves_out:[{sleeve:'crypto-trend-basket',symbols:['AAVE/USD','ADA/USD','AVAX/USD','BAT/USD','BONK/USD'],usd:8314},{sleeve:'etf-sma-trend',symbols:['VNQ','TLT'],usd:1200}],caps_usd:5000,short_proceeds:0,residual:12};
  const b=D.blotter(d),k=D.briefing({desk:d,b,tl:D.timeline({desk:d}),next:D.nextActions(d,null,b)}).kpis;
  const html=DV.accountFigures(k);
  assert.match(html,/Coin basket out <span title="AAVE\/USD, ADA\/USD, AVAX\/USD, BAT\/USD, BONK\/USD">\(5 names\)<\/span> \$8,314/,html.match(/Cash: [^<]*<[^>]*>[^<]*<\/span>[^<]*/)?.[0]);
  assert.match(html,/out \(VNQ, TLT\) \$1,200/);
  assert.doesNotMatch(html,/Cash: [^<]*AVAX/);
});
test('#850 a no-owner position worth under a dollar is dust: no Attention row and no exception flag',()=>{
  const d=desk();
  d.accounts.positions_index.push({symbol:'SHIBUSD',asset_class:'crypto',side:'long',qty:1,market_value:0,cost_basis:0.01,unrealized_pl:-0.01,unrealized_intraday_pl:0,owners:[],current_price:0.00001});
  d.accounts.positions_index.push({symbol:'XYZ',asset_class:'us_equity',side:'long',qty:2,market_value:40,cost_basis:41,unrealized_pl:-1,unrealized_intraday_pl:0,owners:[],current_price:20});
  const b=D.blotter(d),shib=b.rows.find(r=>r.symbol==='SHIBUSD'),xyz=b.rows.find(r=>r.symbol==='XYZ');
  assert.equal(shib.flag,'ORPHAN');assert.equal(shib.exception,false);assert.equal(xyz.exception,true);
  const texts=D.riskEntries(d,b,null).map(e=>e.text);
  assert.ok(texts.some(t=>/^XYZ: no strategy owner/.test(t)),texts.join(' | '));
  assert.ok(!texts.some(t=>/SHIB/.test(t)),texts.join(' | '));
});
test('#850 a target gap row says whether an order comes',()=>{
  const d=desk();
  d.accounts.positions_index=[{symbol:'BATUSD',asset_class:'crypto',side:'long',qty:1000,market_value:181.3,current_price:.1813,target:139.5,owners:['crypto-trend-basket'],review:'above target by 30% (price drift)'}];
  d.plan.value.crypto.orders=[];
  const entries=()=>D.riskEntries(d,D.blotter(d),null);
  const bat=()=>entries().filter(e=>e.position==='alpaca|BATUSD');
  assert.match(bat()[0].text,/^BAT: above target by 30% \(price drift\) · gap age unknown · no order planned$/,bat()[0].text);
  d.plan.value.crypto.orders=[{symbol:'BAT/USD',side:'sell',notional:5}];  // a sell that leaves the gap
  assert.match(bat()[0].text,/· planned sell .*leaves the gap$/,bat()[0].text);
  d.plan.value.crypto.orders=[{symbol:'BAT/USD',side:'sell',notional:41.8}];  // a sell that closes it: no row
  assert.equal(bat().length,0);
});
test('machine text carries one provenance line: the AI analyst panel and the Watch next disclosure', () => {
  const d = desk();
  d.brief = {source: 'analyst', model: 'Claude (desk analyst routine)', at: '2026-10-14T03:30:00Z', headline: 'Equities rose 1.7% on 41 stocks', points: [{title: 'Rates', detail: 'Ten-year at 4.32%'}], sources: [],
    watch: [{when: '2026-10-15T12:30:00Z', what: 'CPI', why: 'inflation 3.1%'}]};
  const ai = DV.aiPanel(D.aiAnalyst(d));
  const line = 'Desk analyst routine · Claude (desk analyst routine) · run 14 Oct 03:30 UTC · 06:30 IL · prompt unknown';
  assert.match(ai, /<div class="v-body"><p class="provenance"[^>]*>Desk analyst routine/);
  assert.ok(ai.includes(line));
  assert.match(ai, /AI · opinion<\/span>/);
  assert.doesNotMatch(ai, /Claude routine ·/);
  const br = D.briefing({desk: d, pulse: null, read: null, b: D.blotter(d), tl: [], next: []});
  const watch = DV.briefingPanel(br);
  assert.ok(watch.includes(line));
  assert.match(watch, /Watch next \(AI\)[\s\S]*class="provenance"/);
  // The line restates no number from the brief.
  for (const text of [ai, watch]) for (const p of text.match(/<p class="provenance"[^>]*>[^<]*<\/p>/g)) assert.doesNotMatch(p.replace(/run [^·]*·[^·]*IL/, ''), /1\.7|41|4\.32|3\.1/);
  // No model served: the line says so, and a non-analyst brief gives the panel no model.
  d.brief.model = undefined;
  assert.match(DV.aiPanel(D.aiAnalyst(d)), /Desk analyst routine · model unknown · run 14 Oct/);
  d.brief = {source: 'data', headline: 'Neutral'};
  assert.match(DV.aiPanel(D.aiAnalyst(d)), /model unknown · run 25 Sep\w* 20:42 UTC/);
  // No analyst brief but the newest analyst document carries its own model and prompt version: the panel uses them.
  d.analyst.reviews.model = 'claude-sonnet-5-5'; d.analyst.reviews.prompt_version = 'abc1234';
  assert.match(DV.aiPanel(D.aiAnalyst(d)), /Desk analyst routine · Claude Sonnet 5\.5 · run 25 Sep\w* 20:42 UTC · [^·]*IL · prompt abc1234/);
});

test('the chart drawer AI forecast carries a forecaster provenance line apart from the facts', () => {
  const html = chartFactsMarkup({kind: 'kalshi', symbol: 'KXFOO'}, {forecast: {probability: 0.62, low: 0.5, high: 0.7, review_by: '2026-10-20', thesis: 'Because', updated_at: '2026-10-13T14:05:00Z'}});
  assert.match(html, /<\/dl><p class="facts-note">Because<\/p><p class="provenance"[^>]*>Forecaster routine · model unknown · run 13 Oct 14:05 UTC · 17:05 IL · prompt unknown<\/p>/);
  assert.match(chartFactsMarkup({kind: 'kalshi', symbol: 'KXFOO'}, {forecast: {probability: 0.6, thesis: 't'}}), /run time unknown/);
});

test('a recorded failure reads as the job and its error type, and stops warning once no source is failing', () => at754(() => {
  assert.equal(D.errorGist('Brief failed: TypeError: unsupported format string passed to NoneType.__format__ (repeated 5× since last reported)'), 'Brief failed (TypeError)');
  assert.equal(D.errorGist('Kalshi execution probe failed: timeout'), 'Kalshi execution probe failed: timeout');
  const d=desk754(), b=D.blotter(d), tl=[{id:'e1',at:d.at,level:'error',text:'Brief failed: TypeError: bad format'}];
  const failures=system=>D.briefing({desk:d,b,tl,next:D.nextActions(d,null,b),system}).sentences.find(s=>s.k === 'Recorded failures');
  const calm=failures({sources:[{name:'brief',status:'ok'}]});
  assert.match(calm.parts[0], /: Brief failed \(TypeError\); no source is failing now$/); assert.equal(calm.warn, false);
  const live=failures({sources:[{name:'brief',status:'failed',error:'x'}]});
  assert.match(live.parts[0], /current source state below$/); assert.equal(live.warn, true);
  assert.equal(failures(undefined).warn, true);
}));

test('Desk risk: the worst crisis replay, its classes in the title; a partial one says how much it covers', () => {
  assert.equal(D.worstReplay(undefined), null); assert.equal(D.worstReplay([{name: 'X', pnl_usd: null, covered_pnl_usd: null}]), null);
  const reps = [
    {name: 'Covid crash', date: '2020-03-16', pnl_usd: -4210.4, covered_pnl_usd: -4210.4, covered_share: 1, by_class: [{asset_class: 'US equity', pnl_usd: -3100}, {asset_class: 'Crypto', pnl_usd: -1110.4}], uncovered: []},
    {name: 'CPI shock', date: '2022-09-13', pnl_usd: -1800, covered_pnl_usd: -1800, covered_share: 1, by_class: [], uncovered: []},
  ];
  const w = D.worstReplay(reps);
  assert.equal(w.text, 'Worst replay: Covid crash −$4,210'); assert.match(w.title, /^Covid crash \(2020-03-16\) on today's positions\nUS equity: −\$3,100/);
  const part = D.worstReplay([{name: 'Tariff shock', date: '2025-04-04', pnl_usd: null, covered_pnl_usd: -900, covered_share: 0.82, by_class: [], uncovered: ['PEPE']}]);
  assert.equal(part.text, 'Worst replay: Tariff shock −$900 on 82% covered'); assert.match(part.title, /no bar that day: PEPE/);
  const gains = D.worstReplay([{name: 'Covid crash', date: '2020-03-16', pnl_usd: -100, by_class: [{asset_class: 'Credit', pnl_usd: 86}, {asset_class: 'Gold', pnl_usd: 15.4}]}]);
  assert.match(gains.title, /\nCredit: \+\$86\nGold: \+\$15$/);
});

test('The answer line opens on the next action and what it trades; the kill leads only once a quarter of it is used', () => {
  const at = '2026-10-26T00:10:00Z', risk = used => ({id: 'etf-tsmom-ls', reading: {used}, risk: {kill: -.25}});
  const next = {at, single: 'PEPE −64.7M ≈$291', legs: [{side: 'sell', symbol: 'PEPE', amount: '≈$291', reason: 'no sleeve owns it'}]};
  const following = [{at: '2026-10-26T14:00:00Z', orderCount: 2, legs: [{side: 'buy', symbol: 'BIL', amount: '≈$22.4k'}, {side: 'buy', symbol: 'SPY', amount: '≈$760'}]}];
  const quiet = D.deskAnswer({risk: risk(.09), next, following});
  assert.match(quiet, /^Next .+? IL: PEPE −64\.7M ≈\$291 \(no sleeve owns it\) · then .+? IL: buy BIL ≈\$22\.4k, SPY ≈\$760$/);
  assert.match(D.deskAnswer({risk: risk(.3), next, following}), /^ETF momentum L\/S: .* used · Next /);
  assert.match(D.deskAnswer({risk: risk(null), next}), /^ETF momentum L\/S: /, 'an unknown kill reading still leads');
  const mixed = D.deskAnswer({next: {at, orderCount: 3, legs: [{side: 'sell', symbol: 'QQQ', amount: '≈$1.2k'}, {side: 'buy', symbol: 'SPY'}, {side: 'buy', symbol: 'BIL'}]}});
  assert.match(mixed, /: sell QQQ ≈\$1\.2k, buy SPY \+1 more$/);
});
