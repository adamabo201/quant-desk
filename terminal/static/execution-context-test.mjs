import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as V from './v2-views.js';

// What a sighted phone reader sees (no hover) and what assistive technology reads, from executionStatus's markup.
const visibleStatus = html => html.replace(/<span class="sr-only">[\s\S]*?<\/span>/,'').replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').trim();
const srStatus = html => html.match(/<span class="sr-only">([\s\S]*?)<\/span>/)?.[1] ?? '';

test('last session excludes minute stops, reconcile and untagged probes and retains later stop dollars', () => {
  const now=Date.parse('2026-10-08T21:32:50Z');
  const orders=['BTC','ETH','LINK','SHIB','SKY','UNI','XRP'].map((s,i)=>({ref:`lab-2026-10-08-crypto-0010-${s}USD`,symbol:`${s}/USD`,asset_class:'crypto',status:'filled',submitted_at:`2026-10-08T00:11:0${i}Z`}));
  orders.push({ref:'lab-stop-202610081521-crypto-trend-ETHUSD',symbol:'ETH/USD',asset_class:'crypto',status:'filled',submitted_at:'2026-10-08T15:21:24Z',filled_at:'2026-10-08T15:21:24Z',filled_qty:1.887818844,filled_avg_price:2486.07},
    {ref:'lab-rec-2026-10-08-1530-SPY',asset_class:'us_equity',submitted_at:'2026-10-08T15:30:00Z',status:'filled'},
    {ref:'probe-equity-1234-sell',asset_class:'us_equity',submitted_at:'2026-10-08T15:31:00Z',status:'filled'});
  const d={accounts:{alpaca_orders:orders},venues:[{id:'alpaca',quality:{n:141,median_slip_bps:1.23,fee_actual_bps:null,fee_model_bps:6.73}}]};
  const answer=M.executionAnswer(d,now);
  assert.equal(answer[0].text,'Last crypto session 03:11 IL: 7/7 filled · since then 1 minute stop (ETH $4.69k, 18:21 IL)');
  assert.match(answer[0].title,/Capped broker order list; session coverage may be incomplete/);
  assert.equal(answer[1].text,'141 fills: median +1.2 bp worse than mid');
  assert.match(answer[1].title,/^broker fees not reported; stressed model: crypto 25 bp\/side, ETFs 0\./);
  assert.doesNotMatch(answer[1].text,/fees|6.7/);
  d.accounts.alpaca_orders=orders.slice(7);
  assert.equal(M.executionAnswer(d,now)[0].text,'Last session outcome unavailable');
});

test('session identity survives delayed orders while explicit unknown references do not become sessions', () => {
  const orders=[
    {ref:'lab-2026-10-08-crypto-0010-BTCUSD',asset_class:'crypto',status:'filled',submitted_at:'2026-10-08T00:11:00Z'},
    {ref:'lab-2026-10-08-crypto-0017-ETHUSD',asset_class:'crypto',status:'accepted',submitted_at:'2026-10-08T00:17:00Z'},
    {ref:'user-123',asset_class:'crypto',status:'filled',submitted_at:'2026-10-08T01:00:00Z'}];
  assert.match(M.executionAnswer({accounts:{alpaca_orders:orders}},Date.parse('2026-10-08T21:32:50Z'))[0].text,/1\/2 filled/);
});

test('working sizes reject nonpositive marks and preserve exact quantity and status meaning', () => {
  const d={plan:{value:{orders:[],crypto:{session_at:'2026-10-09T00:10:00Z',bar:{complete:false},orders:[{symbol:'ETH/USD',side:'sell',qty:1.887818844,type:'market',stale_quote:{reason:'old trade'}}]}}},accounts:{positions_index:[{symbol:'ETHUSD',current_price:2486.07}]}};
  const [row]=M.workingOrders(d,Date.parse('2026-10-08T21:32:50Z'));
  assert.equal(row.size,'≈ $4,693');assert.match(row.sizeTitle,/1.887818844 coins/);
  const status=V.executionStatus(row);
  assert.equal(visibleStatus(status),'PLAN MKT provisional STALE');
  assert.match(srStatus(status),/^planned preview, not a submitted order · provisional until 00:00 UTC · stale quote · market order$/);
  assert.doesNotMatch(status,/<small|aria-label/);
  assert.match(M.displayTime(row.when,'crypto').title,/00:10 UTC/);
  for (const mark of [0,-1,null,NaN]) {
    d.accounts.positions_index[0].current_price=mark;
    assert.equal(M.workingOrders(d)[0].size,'unpriced');
  }
  d.plan.value.crypto.orders[0].notional=321;
  assert.equal(M.workingOrders(d)[0].size,'≈ $321');
});


test('preview rows always show PLAN or PAST beside MKT/provisional, with outcome and time qualifiers visible', () => {
  const base={planState:'planned',status:'planned',type:'market order'};
  // #756: a planned market order once rendered only MKT and read as a live broker order.
  assert.equal(visibleStatus(V.executionStatus(base)),'PLAN MKT');
  // Phones hide only the MKT chip (class mkt; Action names any non-market type), never PLAN/PAST or the qualifier.
  assert.match(V.executionStatus(base),/class="execution-status-chip mkt"[^>]*>MKT</);
  assert.equal(visibleStatus(V.executionStatus({...base,provisional:true,provisionalText:'provisional until 16:00 ET'})),'PLAN MKT provisional');
  assert.match(srStatus(V.executionStatus({...base,provisional:true,provisionalText:'provisional until 16:00 ET'})),/provisional until 16:00 ET/);
  const past=V.executionStatus({...base,planState:'past',status:'past plan'});
  assert.equal(visibleStatus(past),'PAST MKT outcome unknown');
  assert.match(srStatus(past),/^past plan · outcome unknown · market order$/);
  const unknown=V.executionStatus({...base,type:null,planState:'unknown',status:'plan time unknown',sourceFailed:true,restored:true});
  assert.equal(visibleStatus(unknown),'PLAN time unknown FAIL RSTR');
  assert.match(srStatus(unknown),/plan time unknown · outcome unknown · source failed · restored preview/);
  for (const html of [past,unknown]) {
    assert.match(html,/<span class="sr-only">/); assert.doesNotMatch(html,/aria-label/);
    assert.match(html,/class="execution-status-visual" aria-hidden="true"/);
  }
  // A Kalshi working order is a broker record, never labelled as a plan.
  assert.doesNotMatch(V.executionStatus({status:'resting'}),/PLAN|PAST/);
});

const at = '2026-09-27T12:00:00Z';
M.setNow(() => Date.parse(at));
const order = (symbol = 'SPY') => ({symbol, side: 'buy', qty: 3, sleeves: [{name: 'etf-sma-trend'}], why: 'served target reason'});
const desk = () => ({plan: {at, value: {status: 'preview', computed_at: at, session_at: '2026-09-28T13:20:00Z', orders: [order()]}}});

test('execution switch is not a submission receipt, including crypto', () => {
  const d = desk();
  d.plan.value.executed = true;
  d.plan.value.crypto = {orders: [order('BTCUSD')], session_at: '2026-09-28T00:10:00Z'};
  assert.deepEqual(M.workingOrders(d).map(o => o.status), ['planned', 'planned']);
});

test('grouped plan rows preserve distinct equity and crypto sessions', () => {
  const d = desk();
  d.plan.value.orders = ['A','B','C'].map(order);
  d.plan.value.crypto = {orders: ['D','E','F'].map(order), session_at: '2026-09-28T00:10:00Z'};
  assert.equal(M.workingOrders(d).length, 6);
});

test('rationale and skips are exact served text and escaped, with missing rationale explicit', () => {
  const d = desk();
  d.plan.value.orders.push({...order('QQQ'), why: null});
  d.plan.value.orders[0].why = '<script>unsafe</script>';
  d.plan.value.sleeves = {'etf-sma-trend': {skipped: 'stale_data', symbols: ['SPY'], shorts_skipped: {QQQ: 'not borrowable'}}};
  const html = V.executionPlanContext(d);
  assert.match(html, /&lt;script&gt;unsafe&lt;\/script&gt;/);
  assert.match(html, /Rationale not served/);
  assert.match(html, /recorded skip: stale_data \(SPY\)/);
  assert.match(html, /short skipped: not borrowable/);
  assert.match(html, /href="#research\/sleeve%3Aetf-sma-trend"/);
  assert.doesNotMatch(html, /<script>/);
});

test('missing, failed and expired previews do not claim current intent or completed checks', () => {
  assert.match(V.executionPlanContext({}), /intended actions and blockers are unknown/);
  const d = desk();
  d.plan.error = 'timeout';
  d.plan.value.session_at = '2026-09-26T13:20:00Z';
  d.plan.value.orders = [];
  const html = V.executionPlanContext(d);
  assert.match(html, /Previously loaded plan; current intent and blockers are unknown/);
  assert.match(html, /execution outcome is unknown/);
  assert.match(html, /does not confirm that every check passed/);
});

test('working status remains visible on mobile and evidence uses only a served ref', () => {
  const d = desk();
  d.accounts = {alpaca_orders: [{symbol: 'SPY', side: 'buy', status: 'rejected', ref: 'o-abc123'}, {symbol: 'QQQ', id: 'not-a-served-ref', status: 'filled'}]};
  const html = V.executionPage(d, [], {});
  assert.match(html, /<th class="p1 c-status">Status<\/th>/);  // fluid column: no pixel width (#2142 b2)
  assert.match(html, /data-evidence-id="o-abc123"/);
  assert.match(html, /href="#execution\/order%3Ao-abc123"/);
  assert.match(html, /buy · rejected/);
  assert.doesNotMatch(html, /not-a-served-ref/);
});

test('plan computation time stays unknown when only the job read time is served', () => {
  const d = desk();
  delete d.plan.value.computed_at;
  assert.match(V.executionPlanContext(d), /computed time unknown/);
});

test('Execution answer counts planned orders before display grouping', () => {
  const d = desk();
  d.plan.value.orders = ['SPY', 'QQQ', 'IWM', 'TLT', 'GLD'].map(order);
  assert.equal(M.workingOrders(d)[0].members, 5);
  assert.equal(M.executionAnswer(d)[0].text, 'Last session outcome unavailable');
  assert.match(M.executionAnswer(d).at(-1).text, /Next .*planned/);
  assert.equal(M.executionAnswer(d).at(-1).href, '#trades');
  assert.match(M.executionAnswer(d).at(-1).text, /5 planned/);
});

test('Execution answer labels missing preview while broker refs remain separate evidence', () => {
  const d = {accounts: {alpaca_orders: [{symbol: 'SPY', status: 'accepted', ref: 'o-served-broker'}]}};
  assert.deepEqual(M.executionAnswer(d).map(c => c.text), ['Last session outcome unavailable', 'Alpaca preview unavailable']);
  const html = V.executionPage(d, [], {});
  assert.match(html, /data-evidence-id="o-served-broker"/);
  assert.match(html, /accepted/);
  assert.doesNotMatch(html, /0 orders working or planned/);
  assert.deepEqual(M.executionAnswer({plan: {value: {}}}).map(c => c.text), ['Last session outcome unavailable', 'Alpaca preview unavailable']);
});

test('Execution answer labels failed preview with retained rows without duplicating venue metrics', () => {
  const d = desk();
  d.plan.error = 'timeout';
  d.venues = [{id: 'alpaca', name: 'Alpaca', readiness: {stage: 'demo'}, quality: {median_slip_bps: 1}}];
  d.accounts = {alpaca_orders: [{symbol: 'QQQ', status: 'rejected', ref: 'o-rejected-broker'}]};
  const answer = M.executionAnswer(d);
  assert.match(answer[1].text,/^Fills: median /);
  assert.equal(answer.at(-1).text, 'Alpaca preview read failed');
  assert.equal(answer.at(-1).tone, 'warn');
  assert.match(V.executionPage(d, [], {}), /data-evidence-id="o-rejected-broker"/);
  delete d.plan.value;
  assert.equal(M.executionAnswer(d).at(-1).text, 'Alpaca preview read failed');
});

test('empty served preview only describes rows shown; a Kalshi working row remains counted', () => {
  const d = desk();
  d.plan.value.orders = [];
  assert.equal(M.executionAnswer(d).at(-1).text, 'No orders in served preview');
  d.kalshi_trading = {orders: [{status: 'resting', ticker: 'SYNTHETIC', side: 'YES', contracts: 1, limit: 0.5}]};
  assert.equal(M.executionAnswer(d)[0].text, 'Last session outcome unavailable');
  assert.ok(M.executionAnswer(d).some(c=>c.text === '1 Kalshi demo bid still unfilled'));
});

test('Execution concentrates primary panels and keeps manual lookup behind stable disclosures', () => {
  const d = desk();
  d.accounts = {alpaca_orders: [{symbol:'SPY',side:'buy',status:'accepted',ref:'o-served-e1'}]};
  d.venues = [{id:'alpaca',name:'Alpaca',env:'paper',keys:true,connected:true,fills_n:4,
    quality:{median_slip_bps:0.5,series:[[at,0.5]]},readiness:{stage:'demo',checks:[]}}];
  d.probes = {value:{crypto:{probes:1,avg_actual_cost_bps:2,model_cost_bps:5}}};
  const html = V.executionPage(d, [], {});
  assert.deepEqual([...html.matchAll(/<h2>(.*?)<\/h2>/g)].map(m => m[1]), ['Orders and fills']);
  assert.match(html, /<details class="execution-evidence" data-execution-disclosure="decision-evidence"><summary>Why the bot traded <span>1 served order reference · Alpaca paper account/);
  assert.match(html, /data-execution-disclosure="served-orders"/);
  assert.match(html, /data-execution-disclosure="plan-rationale"/);
  assert.ok(html.indexOf('<div id="decision-evidence">') > html.indexOf('data-execution-disclosure="decision-evidence"'));
  assert.doesNotMatch(html, /data-chart="slip"|<th[^>]*>(Keys|Readiness|Stage)</);
  assert.match(V.venuesPanel(d, {open:'alpaca'}), /data-chart="slip-venue"/);
  assert.match(V.venuesPanel(d, {open:'alpaca'}), /Keys: present · Account: connected · Stage: demo/);
  assert.equal(M.executionAnswer(d)[0].text, 'Last session outcome unavailable');
  assert.match(M.executionAnswer(d).at(-1).text, /Next .*planned/);
});

test('collapsed venues keep account and readiness failures primary with unknowns and fill coverage', () => {
  const d = desk();
  d.ledger = {fills_by_venue:{alpaca:9,kalshi:12}};
  d.venues = [{id:'alpaca',name:'Alpaca',env:'paper',keys:false,connected:false,fills_n:4,
    quality:{median_slip_bps:0.5},readiness:{stage:'ready',error:'<read failed>',checks:[]}},
    {id:'kalshi',name:'Kalshi',env:'demo',connected:null,fills_n:0,quality:{unit:'c',median_slip_c:0.4},readiness:{}}];
  const html = V.venuesPanel(d, {}), tableAt = html.indexOf('id="venue-table"');
  for (const text of ['account disconnected','keys not configured','readiness failed: &lt;read failed&gt;','Kalshi demo: account state unknown · readiness unknown']) {
    assert.ok(html.indexOf(text) > 0 && html.indexOf(text) < tableAt, text);
  }
  assert.match(html, /4 <small>of 9<\/small>/);
  assert.match(html, /0 <small>of 12<\/small>/);
  assert.match(html, /\+0\.5 <small>bp<\/small>/);
  assert.match(html, /\+0\.4 <small>¢<\/small>/);
  assert.doesNotMatch(html, /production-ready|<read failed>/);
  d.venues.push({id:'okx',name:'OKX',env:'demo',connected:null,readiness:{}});
  assert.match(V.venuesPanel(d, {}), /Kalshi demo, OKX demo: account state unknown · readiness unknown<\/p>/);  // shared gaps, one line
  d.venues_error = 'coverage read failed';
  assert.match(V.venuesPanel(d, {}), /venues\[\] failed: coverage read failed/);
  assert.match(V.venuesPanel(d, {}), /Previously loaded venue rows; current coverage is unknown/);
  d.venues = null;
  assert.match(V.venuesPanel(d, {}), /venues\[\] failed: coverage read failed/);
  assert.doesNotMatch(V.venuesPanel(d, {}), /id="venue-table"|No venues/);
});

test('preview state crosses only a strictly past session boundary, without inferring a broker outcome', () => {
  const d = desk(), boundary = Date.parse(at);
  d.plan.value.session_at = at;
  d.plan.value.executed = true;
  for (const [now, expected] of [[boundary-1,'planned'],[boundary,'planned'],[boundary+1,'past plan']]) {
    const [row] = M.workingOrders(d, now);
    assert.equal(row.status, expected);
    assert.equal(row.symbol, 'SPY');
    assert.equal(row.when, at);
    assert.doesNotMatch(row.status, /filled|cancelled|executed|^expired$/);
  }
  assert.equal(M.planSessionState('2026-09-27T14:00:00+02:00', boundary), 'planned');
  assert.equal(M.planSessionState('2026-09-27T14:00:00.000000+02:00', boundary+1), 'past');
});

test('equity and crypto preview clocks are independent in either direction', () => {
  const d = desk(), now = Date.parse(at);
  d.plan.value.session_at = '2026-09-26T12:00:00Z';
  d.plan.value.crypto = {session_at:'2026-09-28T12:00:00Z',executed:true,orders:[order('BTCUSD')]};
  assert.deepEqual(M.workingOrders(d,now).map(o=>[o.planChannel,o.status]), [['equity','past plan'],['crypto','planned']]);
  [d.plan.value.session_at,d.plan.value.crypto.session_at] = [d.plan.value.crypto.session_at,d.plan.value.session_at];
  assert.deepEqual(M.workingOrders(d,now).map(o=>[o.planChannel,o.status]), [['crypto','past plan'],['equity','planned']]);
});

test('missing and malformed preview times stay unknown without coercion or cross-channel fallback', () => {
  const invalid = [undefined,null,'','nonsense',0,1,true,[],{},'0','2026-09-27','2026-09-27T12:00:00',
    '2026-02-30T12:00:00Z','2026-09-27T24:00:00Z','2026-09-27T12:60:00Z'];
  for (const session of invalid) {
    const d = desk();
    d.plan.value.session_at = '2026-09-26T12:00:00Z';
    d.plan.value.crypto = {session_at:session,orders:[order('BTCUSD')]};
    let rows = M.workingOrders(d);
    assert.equal(rows[0].status,'past plan');
    assert.equal(rows[1].status,'plan time unknown',JSON.stringify(session));
    const html = V.executionPage(d,[],{});
    const crypto = html.match(/<tr class="row" data-state="working" data-plan-state="unknown" data-plan-channel="crypto">([\s\S]*?)<\/tr>/)?.[1];
    assert.ok(crypto,JSON.stringify(session));
    assert.match(crypto,/Planned session time missing or invalid/);
    assert.match(crypto,/plan time unknown.*outcome unknown/);
    assert.doesNotMatch(crypto,/past plan|Invalid Date/);
    d.plan.value.session_at=session;
    rows=M.workingOrders(d);
    assert.deepEqual(rows.map(o=>o.planState),['unknown','unknown']);
  }
});

test('past and unknown grouped previews retain all members in the inclusive evidence count', () => {
  const d=desk();
  d.plan.value.session_at='2026-09-26T12:00:00Z';
  d.plan.value.orders=['A','B','C','D','E'].map(order);
  d.plan.value.crypto={orders:['F','G','H','I','J'].map(order)};
  let rows=M.workingOrders(d);
  assert.deepEqual(rows.map(o=>[o.status,o.members]),[['past plan',5],['plan time unknown',5]]);
  assert.deepEqual(rows.map(o=>o.name),['A, B, C, D, E','F, G, H, I, J']);
  assert.equal(M.executionAnswer(d).at(-1).text,'5 planned; session time unknown');
  delete d.plan.value.session_at;
  rows=M.workingOrders(d);
  assert.deepEqual(rows.map(o=>o.members),[5,5], 'undated channels never collapse together');
  d.plan.value.session_at=d.plan.value.crypto.session_at=at;
  assert.deepEqual(M.workingOrders(d).map(o=>o.members),[5,5], 'equal timestamps retain separate channel provenance');
});

test('source failures stay independent from expired preview timing, including nested failures', () => {
  for (const scope of ['job','plan','crypto']) {
    const d=desk();
    d.plan.value.session_at='2026-09-26T12:00:00Z';
    d.plan.value.crypto={session_at:'2026-09-26T00:10:00Z',orders:[order('BTCUSD')]};
    const source=scope==='job'?d.plan:scope==='plan'?d.plan.value:d.plan.value.crypto;
    source.error='<synthetic timeout>';
    const rows=M.workingOrders(d), html=V.executionPage(d,[],{});
    assert.deepEqual(rows.map(o=>o.status),['past plan','past plan']);
    assert.equal(rows.find(r=>r.planChannel==='crypto').sourceFailed,true);
    assert.equal(rows.find(r=>r.planChannel==='equity').sourceFailed,scope!=='crypto');
    assert.match(html,/failed: &lt;synthetic timeout&gt;/);
    assert.match(html,/title="Source failed; current intent and blockers unknown">FAIL/);
    assert.match(html,/current (?:crypto )?intent and blockers are unknown/);
    assert.match(html,/title="past plan · outcome unknown/);
    assert.equal(M.executionAnswer(d).at(-1).text,'Alpaca preview read failed');
    assert.doesNotMatch(html,/<synthetic timeout>/);
    d.plan.value.session_at=d.plan.value.crypto.session_at='2026-09-28T12:00:00Z';
    assert.deepEqual(M.workingOrders(d).map(o=>o.status),['planned','planned']);
    assert.equal(M.workingOrders(d)[1].sourceFailed,true);
  }
});

test('old broker working observations retain supplied statuses while past preview intent stays separate', () => {
  const d=desk(), old='2020-01-01T00:00:00Z';
  d.plan.value.session_at=old;
  d.kalshi_trading={orders:['resting','open','pending','filled'].map(status=>({at:old,status,ticker:`SYNTHETIC-${status}`,side:'YES',contracts:1,limit:0.5}))};
  d.accounts={alpaca_orders:[{ref:'o-old-broker',symbol:'SPY',side:'buy',status:'partially_filled'}]};
  const rows=M.workingOrders(d);
  assert.deepEqual(rows.map(o=>o.status),['past plan','resting','open','pending']);
  for (const row of rows.slice(1)) { assert.equal(row.when,old);assert.equal(row.planState,undefined); }
  const html=V.executionPage(d,[],{});
  assert.match(html,/buy · partially_filled/);
  assert.match(html,/data-evidence-id="o-old-broker"/);
  assert.equal((html.match(/data-plan-state="past"/g)||[]).length,1);
  assert.ok(M.executionAnswer(d).some(c=>c.text === '3 Kalshi demo bids still unfilled'));
});

test('rerendering a cached preview after clock advance changes its row state without changing panels or disclosures', () => {
  const d=desk(), boundary=Date.parse(at);
  d.plan.value.session_at=at;d.probes={value:{}};
  try {
    M.setNow(()=>boundary);
    const before=V.executionPage(d,[],{});
    M.setNow(()=>boundary+1);
    const after=V.executionPage(d,[],{});
    assert.match(before,/data-plan-state="planned"/);assert.doesNotMatch(before,/data-plan-state="past"/);
    assert.match(after,/data-plan-state="past"/);assert.match(after,/title="past plan · outcome unknown/);
    assert.equal(M.executionAnswer(d).at(-1).text,'Past preview only; execution outcome unknown');
    for (const html of [before,after]) {
      assert.deepEqual([...html.matchAll(/<h2>(.*?)<\/h2>/g)].map(m=>m[1]),['Orders and fills']);
      assert.match(html,/data-execution-disclosure="plan-rationale"/);
      assert.match(html,/data-execution-disclosure="decision-evidence"/);
    }
    assert.equal(d.plan.value.session_at,at);
  } finally { M.setNow(()=>boundary); }
});

test('restored provisional previews retain stale market-order flags and formatted quantity estimates', () => {
  const d=desk(); d.plan.value.orders=[];
  d.plan.value.restored={ok_at:at,source:'saved-build',dropped:['equity']};
  d.plan.value.crypto={session_at:'2026-09-28T00:10:00Z',bar:{complete:false,closes_at:'2026-09-28T00:00:00Z'},orders:[{...order('BTCUSD'),qty:.123456789,type:'market',stale_quote:{reason:'no prints'}}]};
  d.accounts={positions_index:[{symbol:'BTCUSD',current_price:80000}]};
  const [row]=M.workingOrders(d);assert.equal(row.size,'≈ $9,877');assert.match(row.sizeTitle,/0.123456789 coins/);assert.ok(Math.abs(row.estimate-9876.54312)<.000001);
  assert.equal(row.status,'planned (restored) · provisional until 00:00 UTC');assert.ok(row.staleQuote);
  assert.match(V.executionPage(d,[],{}),/stale quote · market order/);
  assert.match(V.executionPlanContext(d),/restored plan from/);
  delete d.plan.value.restored;delete d.plan.value.crypto.bar;delete d.plan.value.crypto.orders[0].stale_quote;
  const fresh=M.workingOrders(d)[0];assert.equal(fresh.status,'planned');assert.equal(fresh.staleQuote,undefined);
});

test('last observed session and fill-history quality never claim complete session coverage', () => {
  const d=desk(); d.accounts={alpaca_orders:[
    {ref:'lab-2026-09-27-crypto-0010-BTCUSD',submitted_at:at,status:'filled',filled_qty:2,asset_class:'crypto'},
    {ref:'lab-2026-09-27-crypto-0010-ETHUSD',submitted_at:at,status:'partially_filled',filled_qty:1,asset_class:'crypto'},
    {ref:'lab-2026-09-26-crypto-0010-BTCUSD',submitted_at:'2026-09-26T12:00:00Z',status:'filled',asset_class:'crypto'}]};
  d.venues=[{id:'alpaca',quality:{median_slip_bps:1.2,p90_slip_bps:4,stale_mid:2,since:'2026-09-20',n:4,fills:6}}];
  const a=M.executionAnswer(d);
  assert.match(a[0].text,/1\/2 filled \(observed\), 1 partial/);assert.match(a[0].title,/coverage may be incomplete/);
  assert.match(a[1].text,/^4 fills since 20 Sept: median \+1.2 bp worse than mid$/);assert.match(a[1].title,/not last-session slippage/);
});


test('undated orders and restored dropped channels cannot imply a confirmed empty preview', () => {
  for (const session of [undefined,null,'bad','2026-09-28T00:10:00']) {
    const d=desk(); d.plan.value.orders=[];
    d.plan.value.crypto={session_at:session,orders:[order('BTCUSD')]};
    assert.equal(M.executionAnswer(d).at(-1).text,'1 planned; session time unknown');
    d.plan.value.orders=[order()];
    assert.match(M.executionAnswer(d).at(-1).text,/Next .*1 planned · 1 planned; session time unknown/);
  }
  const d=desk(); d.plan.value.orders=[];
  d.plan.value.restored={ok_at:at,dropped:['crypto']};
  assert.equal(M.executionAnswer(d).at(-1).text,'Crypto preview pending');
  delete d.plan.value.restored;d.plan.value.crypto={orders:[]};
  assert.equal(M.executionAnswer(d).at(-1).text,'No orders in served preview');
  delete d.plan.value.crypto.orders;
  assert.equal(M.executionAnswer(d).at(-1).text,'Crypto preview unavailable');
});

test('execution driver owns the delta, US partial bar qualifies only rules, and stops cannot fold with signal exits', () => {
  const d={alphas:[{id:'etf-tsmom-ls'}],plan:{value:{session_at:'2026-10-09T14:00:00Z',bar:{complete:false,closes_at:'2026-10-08T20:00:00Z'},
    sleeves:{'etf-tsmom-ls':{},'etf-sma-trend':{},'ai-ideas':{}},orders:[
      {symbol:'VNQ',side:'sell',qty:18,sleeves:[{name:'etf-sma-trend'},{name:'etf-tsmom-ls'}],drivers:[{sleeve:'etf-sma-trend',delta:0},{sleeve:'etf-tsmom-ls',held:9,planned:-9,delta:-18,unit:'shares'}]},
      {symbol:'BMY',side:'buy',qty:2,drivers:[{sleeve:'ai-ideas',delta:2}]}, {symbol:'ORPHAN',side:'sell',qty:2}],
    crypto:{session_at:'2026-10-09T00:10:00Z',bar:{complete:false},sleeves:{basket:{stopped:['C0/USD']}},orders:Array.from({length:6},(_,i)=>({symbol:`C${i}/USD`,side:'sell',qty:1,drivers:[{sleeve:'basket',delta:-100,unit:'usd'}]}))}}}};
  const rows=M.workingOrders(d,Date.parse('2026-10-08T14:00:00Z'));
  const vnq=rows.find(r=>r.symbol==='VNQ'); assert.equal(vnq.alpha,'etf-tsmom-ls'); assert.equal(vnq.driver.delta,-18);
  assert.equal(vnq.provisional,true); assert.match(vnq.provisionalText,/until 16:00 ET/);
  assert.equal(rows.find(r=>r.symbol==='BMY').provisional,false); assert.equal(rows.find(r=>r.symbol==='ORPHAN').provisional,false);
  assert.equal(rows[0].planChannel,'crypto');
  assert.equal(rows.find(r=>r.symbol==='C0/USD').stopExit,true); assert.equal(rows.find(r=>r.symbol==='5 symbols').stopExit,false);
  assert.match(V.executionPage(d,[],{}),/ETF momentum L\/S −18/);
  // A qualified action (sell · stop) keeps its qualifier on a second line instead of truncating on phones.
  assert.match(V.executionPage(d,[],{}),/<span class="act" title="sell · stop[^"]*">sell<small>stop<\/small><\/span>/);
});

test('execution answer gives fill n, directional mid cost and independent fee model comparison', () => {
  const d={venues:[{id:'alpaca',quality:{n:49,median_slip_bps:4.2,fee_actual_bps:25,fee_model_bps:30}}]};
  assert.equal(M.executionAnswer(d)[1].text,'49 fills: median +4.2 bp worse than mid');
  assert.match(M.executionAnswer(d)[1].title,/broker fees: asset split unavailable; stressed model: crypto 25 bp\/side, ETFs 0/);
  d.venues[0].quality.median_slip_bps=-1;
  assert.match(M.executionAnswer(d)[1].text,/−1\.0 bp better than mid/);
});

test('a grouped multi-symbol order never displays the first member quantity as its aggregate delta', () => {
  const d={plan:{value:{session_at:'2026-10-09T14:00:00Z',orders:Array.from({length:5},(_,i)=>({symbol:`ETF${i}`,side:'buy',qty:i+2,drivers:[{sleeve:'trend',delta:i+2,unit:'shares'}]}))}},alphas:[{id:'trend'}]};
  const [group]=M.workingOrders(d);assert.equal(group.symbol,'5 symbols');assert.equal(group.driver,null);assert.deepEqual(group.drivers,[]);
  const html=V.executionPage(d,[],{});assert.doesNotMatch(html,/>trend \+2</);assert.match(html,/>trend<\/a>/);
});

test('a planned row carries its order receipt as one line under the status, the ladder in its title', async () => {
  const {checksLine} = await import('./v2-execution.js');
  const rung = (name, status, detail) => ({name, status, ...(detail ? {detail} : {})});
  const checks = {passed: 6, of: 7, ladder: [rung('switch', 'unchecked', 'preview'), ...['sleeve_kill', 'restore_fence', 'daily_loss', 'ceiling', 'allocation_cap', 'stale_quote'].map(n => rung(n, 'passed'))]};
  const d = {plan: {value: {orders: [], crypto: {session_at: '2026-10-09T00:10:00Z', bar: {complete: true}, orders: [{symbol: 'ETH/USD', side: 'buy', qty: 1, type: 'market', checks}]}}},
    accounts: {positions_index: [{symbol: 'ETHUSD', current_price: 2486}]}};
  const [row] = M.workingOrders(d, Date.parse('2026-10-08T21:32:50Z'));
  assert.deepEqual(row.checks, checks);
  const line = checksLine(row);
  assert.match(line, /^<small class="exec-checks" title="switch: unchecked · preview\nsleeve_kill: passed/);
  assert.match(line, />checks: 6 of 7 passed, switch at send<\/small>$/);
  assert.match(checksLine({checks: {passed: 0, of: 1, ladder: [rung('switch', 'withheld')]}}), /class="exec-checks muted"[^>]*>planned, not sent \(paper orders off\)</);
  assert.equal(checksLine({checks: null}), '');
  assert.equal(checksLine({}), '');
});

test('a fill row says why its order went and opens the decision behind it when the account serves the ref', () => {
  const d = desk();
  d.accounts = {alpaca_orders: [{id: 'b-1', ref: 'lab-stop-20261024T1516Z-crypto-trend-BTCUSD', symbol: 'BTC/USD', position_intent: 'sell_to_close'}]};
  const fills = [{id: 'f1', venue: 'alpaca', symbol: 'BTC/USD', side: 'sell', qty: 0.06, price: 79326.75, fee: 12.9, at: '2026-10-24T15:16:37Z', order_id: 'b-1', alpha: 'crypto-trend'},
    {id: 'f2', venue: 'okx', symbol: 'BTC-USDT-SWAP', side: 'buy', qty: 0.003, price: 79450, fee: 0.05, at: '2026-10-24T15:20:00Z', order_id: 'ok-9'}];
  const html = V.executionPage(d, fills, {});
  assert.match(html, /<a class="why" href="#execution\/order%3Alab-stop-20261024T1516Z-crypto-trend-BTCUSD" data-evidence-kind="order"[^>]*><span class="side short"[^>]*>[^<]+<\/span><small>stop<\/small><\/a>/);
  assert.equal((html.match(/class="why"/g) || []).length, 1);  // the perps fill has no served order: plain side, no link
});

test('Open and planned orders: each planned order says why it exists, and a symbol not held yet is priced at its rule close', () => {
  const d = {accounts: {positions_index: [{symbol: 'SPY', current_price: 760}]}, plan: {value: {session_at: '2026-10-26T13:30:00Z',
    sleeves: {treasury: {explain: {BIL: {close: 91.63}}}},
    orders: [{symbol: 'BIL', side: 'buy', qty: '245', type: 'market', sleeves: [{name: 'treasury'}], drivers: [{sleeve: 'treasury', held: 0, planned: 245, delta: 245}]},
      {symbol: 'SPY', side: 'buy', qty: '1', type: 'market', sleeves: [{name: 'credit-spread-equity-filter'}], drivers: [{sleeve: 'credit-spread-equity-filter', held: 12, planned: 13, delta: 1}, {sleeve: 'drift', held: 0, planned: 0, delta: 0}]}],
    crypto: {session_at: '2026-10-26T00:10:00Z', orders: [{symbol: 'PEPE/USD', side: 'sell', qty: '64727286', type: 'limit', sleeves: [], drivers: [], last_submit_error: {http: 422}}]}}}};
  const rows = M.workingOrders(d, Date.parse('2026-10-25T06:00:00Z'));
  assert.deepEqual(rows.map(r => [r.symbol, r.reason, r.rejected]), [['PEPE/USD', 'no strategy owns it; last try rejected', true], ['BIL', 'T-bill sweep enters', false], ['SPY', 'Credit filter 12→13', false]]);
  assert.equal(rows[1].size, '≈ $22.4k'); assert.match(rows[1].sizeTitle, /at the rule's close/);
  assert.equal(M.orderReason({side: 'sell', drivers: [{sleeve: 'etf-sma-trend', held: 12, planned: 0, delta: -12}]}, {stopExit: true}), 'stop exit');
  assert.equal(M.orderReason({side: 'sell', sleeves: [{name: 'x'}], drivers: [{sleeve: 'drift', held: 3, planned: 2, delta: -1}]}), 'trim to target');
});

test('the Trades headline leaves a missing outcome to the hover and says what is known (#2606)', () => {
  const clauses = [{text: 'Last session outcome unavailable', quiet: true}, {text: '12 fills since Nov 3: median 2.0 bp worse than mid'}, {text: 'Past preview only; execution outcome unknown', quiet: true}];
  assert.equal(M.tradesSentence(clauses), '12 fills since Nov 3: median 2.0 bp worse than mid.');
  assert.equal(M.tradesSentence([{text: 'Last session outcome unavailable', quiet: true}]), 'Last session outcome unavailable.');
});
