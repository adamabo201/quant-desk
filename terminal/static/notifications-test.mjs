import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {createSessionAccess, SessionEndedError} from './session-access.js';
import {parseNotificationPage, notificationKey, notificationTarget, createNotificationState, createNotificationController, notificationPanelHtml, mountNotifications} from './notifications.js';

const time = '2026-09-28T15:00:00Z';
const event = (overrides = {}) => ({id:'ledger:alpaca-strategy:fill-1', category:'orders', type:'fill', severity:'info',
  occurred_at:time, observed_at:time, time_basis:'source', source_id:'ledger:alpaca-strategy', service_env:'production', execution_env:'paper',
  account_key:'alpaca:strategy', venue:'alpaca', symbol:'SPY', side:'buy', strategy:'etf-sma-trend', message:'A fill was recorded.',
  order_ref:'order-abc', status:'partially_filled', qty:'0.4', filled_qty:null, incident_id:null, incident_state:null,
  target:{tab:'execution', anchor:'order-abc'}, ...overrides});
const page = (items = [event()], overrides = {}) => ({contract:'notify-1', generated_at:time, items, next_cursor:null,
  sources:[{id:'ledger:alpaca-strategy',status:'ok',as_of:time,error_code:null}], coverage:{since:time,truncated:false}, ...overrides});
const storage = () => { const values = new Map(); return {getItem:k=>values.get(k) ?? null,setItem:(k,v)=>values.set(k,v),values}; };
const makeState = (extra = {}) => createNotificationState({origin:'https://desk.example',storage:storage(),...extra});
const response = value => ({ok:true,status:200,json:async()=>value});
const turn = () => new Promise(resolve => setImmediate(resolve));
function timers() {
  const pending = new Map(); let n = 0;
  return {pending, setTimer(fn, ms) { pending.set(++n,{fn,ms}); return n; }, clearTimer(id) { pending.delete(id); },
    async fire(ms) { const match = [...pending].find(([,v])=>v.ms===ms); assert.ok(match, `timer ${ms} exists`); pending.delete(match[0]); match[1].fn(); await turn(); }};
}

test('notify-1 rejects unsupported and malformed payloads before replacing history', () => {
  assert.equal(parseNotificationPage(page()).items[0].qty, '0.4');
  for (const bad of [page([], {contract:'notify-2'}), page([], {coverage:null}), page([], {sources:[{id:'jobs',status:'healthy'}]}),
    page([event({type:''})]), page([event({category:'system'})]), page([event({severity:'urgent'})]),
    page([event({time_basis:'source', occurred_at:null})]), page([event({id:'other:fill'})]),
    page([event({qty:'1e6'})]), page([event({observed_at:'yesterday'})]), page([event({execution_env:'live'})]),
    page([event({target:{tab:'https://evil.test',anchor:null}})]), page([], {next_cursor:42})]) assert.throws(()=>parseNotificationPage(bad));
});

test('read state is scoped to origin, service and account; marking unknown IDs cannot pre-read history', () => {
  const saved = storage(), a = makeState({storage:saved}), first = event();
  a.ingest(page([first])); a.markRead([notificationKey(first), notificationKey(event({id:first.source_id+':future'}))]);
  const same = makeState({storage:saved}); same.ingest(page([first])); assert.equal(same.snapshot().unread,0);
  for (const [origin, change] of [['https://staging.example',{}],['https://desk.example',{service_env:'staging'}],['https://desk.example',{account_key:'alpaca:explore'}]]) {
    const other = makeState({origin, storage:saved}); other.ingest(page([event(change)])); assert.equal(other.snapshot().unread,1);
  }
  a.ingest(page([event({id:first.source_id+':future'})])); assert.equal(a.snapshot().unread,1);
});

test('partial executions deduplicate only immutable scoped event IDs, never order references', () => {
  const s = makeState(), first = event(), second = event({id:first.source_id+':fill-2',qty:'0.6',filled_qty:null});
  s.ingest(page([first,second])); s.ingest(page([first,second]));
  assert.equal(s.snapshot().items.length,2);
  assert.deepEqual(s.snapshot().items.map(e=>e.qty).sort(),['0.4','0.6']);
  s.ingest(page([event({message:'An attempted rewrite',qty:'99'})]));
  assert.equal(s.snapshot().items.find(e=>e.id===first.id).qty,'0.4');
});

test('fractional event chronology outranks IDs across overlapping pages and the 500-row cache', () => {
  const s=makeState();
  // Newer timestamps deliberately have smaller IDs; all 503 rows share one millisecond.
  const rows=Array.from({length:503},(_,i)=>event({id:`ledger:alpaca-strategy:${String(503-i).padStart(3,'0')}`,
    observed_at:`2026-09-28T15:00:00.${String(i+1).padStart(6,'0')}Z`})).reverse();
  s.ingest(parseNotificationPage(page(rows.slice(0,2))));
  assert.deepEqual(s.snapshot().items.map(e=>e.id),rows.slice(0,2).map(e=>e.id));
  for(let start=0;start<rows.length;start+=149) {
    s.ingest(parseNotificationPage(page(rows.slice(start,start+150),{next_cursor:'older'})),{older:start>0});
  }
  const loaded=s.snapshot();
  assert.deepEqual(loaded.items.map(e=>e.id),rows.slice(0,500).map(e=>e.id));
  assert.equal(loaded.items[0].observed_at,rows[0].observed_at,'keep the original timestamp representation');
  assert.equal(loaded.capped,true); assert.equal(loaded.nextCursor,null);
  s.ingest(page([{...rows[0],observed_at:'2026-09-28T14:00:00Z'}]));
  assert.equal(s.snapshot().items[0].observed_at,rows[0].observed_at,'overlap cannot rewrite an immutable timestamp');
});

test('event ordering keeps accepted fractional precision and compares UTC instants across offsets', () => {
  const pairs=[
    ['2026-09-28T15:00:00.0000000000000000002Z','2026-09-28T15:00:00.0000000000000000001Z'],
    ['2026-09-28T18:00:00.000002+03:00','2026-09-28T10:00:00.000001-05:00'],
    ['2026-09-28T15:00:00Z','2026-09-28T23:59:59.999999+12:00'],
    ['1969-12-31T23:59:59.999999Z','1969-12-31T23:59:59.999998Z'],
  ];
  for(const [newer,older] of pairs) {
    const s=makeState();
    s.ingest(parseNotificationPage(page([event({id:'ledger:alpaca-strategy:z',observed_at:older}),
      event({id:'ledger:alpaca-strategy:a',observed_at:newer})])));
    assert.deepEqual(s.snapshot().items.map(e=>e.observed_at),[newer,older]);
  }
  const s=makeState();
  s.ingest(parseNotificationPage(page([
    event({id:'ledger:alpaca-strategy:a',observed_at:'2026-09-28T15:00:00.100000Z'}),
    event({id:'ledger:alpaca-strategy:z',observed_at:'2026-09-29T02:00:00.1+11:00'}),
  ])));
  assert.deepEqual(s.snapshot().items.map(e=>e.id),['ledger:alpaca-strategy:z','ledger:alpaca-strategy:a'],
    'equivalent fractions and offsets remain a true tie, resolved by the existing ID order');
});

test('same-millisecond source and coverage snapshots advance only at a later instant', () => {
  const s=makeState();
  s.ingest(parseNotificationPage(page([],{generated_at:'2026-09-28T18:00:00.000001+03:00'})));
  const degraded=page([],{generated_at:'2026-09-28T15:00:00.000002Z',
    sources:[{id:'ledger:alpaca-strategy',status:'error',as_of:time,error_code:'read_failed'}],
    coverage:{since:null,truncated:true}});
  s.ingest(parseNotificationPage(degraded),{older:true});
  for(const generated_at of ['2026-09-28T10:00:00.0000015-05:00','2026-09-28T15:00:00.0000020+00:00']) {
    s.ingest(parseNotificationPage(page([],{generated_at})));
    assert.deepEqual(s.snapshot().metadata,{generated_at:degraded.generated_at,sources:degraded.sources,coverage:degraded.coverage});
  }
});

test('incident snapshot ordering rejects older same-millisecond resolutions without mutating the event', () => {
  const s=makeState(), incident=event({incident_id:'job:scan',incident_state:'open',severity:'actionable'});
  s.ingest(page([incident],{generated_at:'2026-09-28T15:00:00.000004Z'}));
  s.markRead([notificationKey(incident)]);
  const resolve={...incident,incident_state:'resolved',message:'attempted rewrite'};
  assert.deepEqual(s.ingest(page([resolve],{generated_at:'2026-09-28T15:00:00.000003Z'}),{older:true}),[]);
  assert.equal(s.snapshot().items[0].incident_state,'open');
  s.ingest(page([incident],{generated_at:'2026-09-28T15:00:00.000005Z'}));
  s.ingest(page([resolve],{generated_at:'2026-09-28T15:00:00.0000049Z'}),{older:true});
  assert.equal(s.snapshot().items[0].incident_state,'open');
  assert.deepEqual(s.ingest(page([resolve],{generated_at:'2026-09-28T18:00:00.0000050+03:00'}),{older:true}),[]);
  const row=s.snapshot().items[0];
  assert.equal(row.incident_state,'resolved'); assert.equal(row.read,true); assert.equal(row.message,incident.message);
});

test('sub-millisecond backfills stay silent under both response and observed attention cutoffs', () => {
  for(const cutoff of ['response','observed']) {
    const s=makeState(), newer='2026-09-28T15:00:00.000002Z', older='2026-09-28T15:00:00.000001Z';
    assert.deepEqual(s.ingest(page(cutoff==='observed'?[event({observed_at:newer})]:[],
      {generated_at:cutoff==='response'?newer:older})),[]);
    assert.deepEqual(s.ingest(page([event({id:'ledger:alpaca-strategy:backfill',severity:'critical',observed_at:older})],
      {generated_at:older})),[]);
    const fresh=event({id:'ledger:alpaca-strategy:fresh',severity:'critical',observed_at:'2026-09-28T10:00:00.000003-05:00'});
    assert.deepEqual(s.ingest(parseNotificationPage(page([fresh],{generated_at:newer}))).map(e=>e.id),[fresh.id]);
    assert.deepEqual(s.ingest(page([fresh],{generated_at:newer})),[]);
  }
});

test('first load, old backfill, repeated incidents and pagination never generate historical attention', () => {
  const s=makeState(); const incident=event({severity:'critical'});
  assert.deepEqual(s.ingest(page([incident])),[]);
  assert.deepEqual(s.ingest(page([incident])),[]);
  assert.deepEqual(s.ingest(page([event({id:incident.source_id+':old',severity:'critical',observed_at:'2026-09-27T15:00:00Z'})])),[]);
  assert.deepEqual(s.ingest(page([event({id:incident.source_id+':older-page',severity:'critical',observed_at:'2026-09-29T15:00:00Z'})]),{older:true}),[]);
  const fresh=event({id:incident.source_id+':new',severity:'actionable',observed_at:'2026-09-28T15:01:00Z'});
  assert.deepEqual(s.ingest(page([fresh])).map(e=>e.id),[fresh.id]);
  assert.deepEqual(s.ingest(page([fresh])),[]);
});

test('an empty first page still establishes a history cutoff for later backfills', () => {
  const s=makeState(); s.ingest(page([]));
  assert.deepEqual(s.ingest(page([event({severity:'critical',observed_at:'2026-09-27T15:00:00Z'})])),[]);
});

test('older paging cursor survives head polling and explicit refresh restarts it', () => {
  const s=makeState(); s.ingest(page([], {next_cursor:'page-2'}));
  s.ingest(page([], {next_cursor:'page-3'}),{older:true});
  s.ingest(page([], {next_cursor:'new-head-page-2'})); assert.equal(s.snapshot().nextCursor,'page-3');
  s.ingest(page([], {next_cursor:'new-head-page-2'}),{reset:true}); assert.equal(s.snapshot().nextCursor,'new-head-page-2');
});

// A fake immutable cursor walks actual event IDs, so a stale tail loses rows in
// this test rather than merely differing from an expected cursor string.
function feed(size) {
  return Array.from({length:size},(_,i)=>event({id:`ledger:alpaca-strategy:sequence-${i+1}`,
    observed_at:new Date(Date.parse(time)+(i+1)*1000).toISOString()})).reverse();
}
function feedPage(events, cursor=null) {
  const start=cursor===null?0:events.findIndex(e=>e.id===cursor)+1;
  assert.ok(start>=0);
  const rows=events.slice(start,start+50);
  return page(rows,{generated_at:new Date(Date.parse(time)+events.length*1000).toISOString(),
    next_cursor:start+rows.length<events.length?rows.at(-1).id:null});
}
async function catchUpScenario(initial, later, initialPages) {
  const clock=timers(), s=makeState(); let retained=feed(initial);
  const c=createNotificationController({state:s,...clock,fetcher:async url=>response(feedPage(retained,new URL(url,'https://desk.example').searchParams.get('cursor')))});
  try {
    c.start(); await turn();
    for(let i=1;i<initialPages;i++) await c.refresh({older:true});
    retained=feed(later); await c.refresh();
    let pages=0;
    while(c.snapshot().nextCursor && pages++<12) {
      await c.refresh({older:true});
      // Background polling between clicks must preserve catch-up progress.
      await c.refresh();
    }
    assert.ok(pages<=10,'paging terminates within the bounded window');
    assert.deepEqual(new Set(c.snapshot().items.map(e=>e.id)),new Set(retained.slice(0,500).map(e=>e.id)));
  } finally { c.stop(); }
}

test('more than one page arriving between polls leaves every retained event reachable', async () => {
  await catchUpScenario(150,250,2); // 50 head + 50 older, then 100 new events.
});

test('a previously full cache can catch up across a new gap within the latest 500 events', async () => {
  await catchUpScenario(550,650,10);
});

test('newer older-page coverage warns after a successful fetch; old snapshots cannot clear it', async () => {
  const clock=timers(), s=makeState(), alerts=[]; let next=response(page([event()],{next_cursor:'older-1'}));
  const c=createNotificationController({state:s,...clock,fetcher:async()=>next,onAttention:events=>alerts.push(...events)});
  try {
    c.start(); await turn();
    next={ok:false,status:503}; await c.refresh(); assert.equal(c.snapshot().error,'http');
    const degraded=page([event({id:'ledger:alpaca-strategy:older',observed_at:'2026-09-27T15:00:00Z'})],{
      generated_at:'2026-09-28T15:02:00Z',next_cursor:'older-2',
      sources:[{id:'ledger:alpaca-strategy',status:'error',as_of:time,error_code:'read_failed'}],
      coverage:{since:'2026-09-27T15:00:00Z',truncated:true}});
    next=response(degraded); await c.refresh({older:true});
    assert.equal(c.snapshot().error,null);
    for(const expected of [/1 of 1 source has gaps/,/History truncated/,/read failed/]) assert.match(notificationPanelHtml(c.snapshot()),expected);
    next=response(page([],{generated_at:'2026-09-28T15:01:00Z',next_cursor:'older-3'})); await c.refresh({older:true});
    next=response(page([event()],{generated_at:time})); await c.refresh();
    assert.equal(c.snapshot().metadata.generated_at,degraded.generated_at);
    assert.match(notificationPanelHtml(c.snapshot()),/read failed/);
    // A pagination snapshot must not advance the attention cutoff.
    next=response(page([event({id:'ledger:alpaca-strategy:fresh',severity:'actionable',observed_at:'2026-09-28T15:01:00Z'})],{generated_at:'2026-09-28T15:03:00Z'}));
    await c.refresh(); assert.equal(alerts.length,1);
  } finally { c.stop(); }
});

test('storage exceptions keep local read state useful and disclose non-persistence', () => {
  for (const broken of [{getItem(){throw Error('blocked');}}, {getItem(){return '[]';},setItem(){throw Error('quota');}}, null]) {
    const s=makeState({storage:broken}); const e=event(); s.ingest(page([e])); s.markRead([notificationKey(e)]);
    const snap=s.snapshot(); assert.equal(snap.unread,0); assert.equal(snap.persistent,false);
    assert.match(notificationPanelHtml(snap),/only for this session/);
  }
});

test('memory is bounded and cannot keep paging beyond its visible retained limit', () => {
  const s=makeState();
  for (let p=0;p<4;p++) s.ingest(page(Array.from({length:150},(_,i)=>event({id:`ledger:alpaca-strategy:${p*150+i}`})),{next_cursor:'older'}),{older:p>0});
  assert.equal(s.snapshot().items.length,500); assert.equal(s.snapshot().nextCursor,null); assert.equal(s.snapshot().capped,true);
});

test('rendering escapes text and links, preserves source time and never derives order completion', () => {
  const s=makeState(); s.ingest(page([event({message:'<img src=x onerror=alert(1)>',symbol:'<SPY>',qty:'2',filled_qty:null,execution_env:'simulated',target:{tab:'execution',anchor:'x/" onclick="bad'}}),
    event({id:'ledger:alpaca-strategy:uncertain',type:'order_uncertain',status:'timeout',occurred_at:null,time_basis:'observed'}),
    event({id:'ledger:alpaca-strategy:cancel',type:'cancel_requested',status:'cancel_requested'})], {sources:[{id:'jobs<script>',status:'unavailable',as_of:null,error_code:'not_supplied'}],coverage:{since:null,truncated:true}}));
  const html=notificationPanelHtml(s.snapshot());
  assert.match(html,/Bought 2 · &lt;SPY&gt;/); assert.match(html,/Execution quantity/); assert.match(html,/simulated/);
  assert.match(html,/Order uncertain/); assert.match(html,/Cancellation requested/); assert.doesNotMatch(html,/Cancellation confirmed|Order filled|broker-confirmed/);
  assert.match(html,/&lt;img/); assert.doesNotMatch(html,/<img|<script/); assert.match(html,/%2F%22/);
  assert.match(html,/Source time/); assert.match(html,/Observed time/); assert.match(html,/1 of 1 source has gaps/); assert.match(html,/History truncated/);
  assert.match(html,/Coverage start not supplied\./); assert.match(html,/No as-of time · not supplied/); assert.doesNotMatch(html,/As of Not supplied|not_supplied/);
  assert.equal(notificationTarget({tab:'javascript:alert(1)',anchor:null}),null);
});

test('filter rendering and read operations retain unseen categories unread', () => {
  const s=makeState(), system=event({id:'jobs:one',source_id:'jobs',category:'system',type:'job_failing',message:'Job failing.'});
  s.ingest(page([event(),system])); const snap=s.snapshot();
  const html=notificationPanelHtml(snap,'orders'); assert.doesNotMatch(html,/Job failing/); assert.match(html,/2 unread/);
  s.markRead(snap.items.filter(e=>e.category==='orders').map(e=>e.key)); assert.equal(s.snapshot().unread,1);
});

test('controller serializes head and older requests, uses bounded GETs, and accepts recovery only from events', async () => {
  const clock=timers(), calls=[]; let resolve;
  const s=makeState();
  const c=createNotificationController({state:s,...clock,fetcher:(url,options)=>{calls.push({url,options}); return new Promise(r=>{resolve=r;});}});
  c.start(); await c.refresh(); await c.refresh({older:true}); assert.equal(calls.length,1);
  assert.equal(calls[0].options.method,'GET'); assert.match(calls[0].url,/limit=50&category=any/);
  resolve(response(page([], {next_cursor:'opaque+/cursor'}))); await turn();
  const p=c.refresh({older:true}); assert.equal(calls.length,2); assert.match(calls[1].url,/cursor=opaque%2B%2Fcursor/);
  resolve(response(page([], {next_cursor:null}))); await p;
  assert.equal(c.snapshot().items.length,0); assert.equal(clock.pending.size,1); c.stop(); assert.equal(clock.pending.size,0);
});

test('malformed and unavailable reads preserve prior evidence; retries back off without venue-outage fiction', async () => {
  const clock=timers(), s=makeState(); let next=response(page());
  const c=createNotificationController({state:s,...clock,fetcher:async()=>next}); c.start(); await turn();
  next={ok:false,status:404}; await c.refresh(); assert.equal(c.snapshot().error,'unavailable'); assert.equal(c.snapshot().items.length,1);
  assert.match(notificationPanelHtml(c.snapshot()),/Previously loaded history remains/);
  assert.ok([...clock.pending.values()].some(t=>t.ms===60000));
  next=response(page([], {contract:'notify-2'})); await clock.fire(60000); assert.equal(c.snapshot().error,'contract');
  next=response(page([event({qty:'NaN'})])); await clock.fire(120000); assert.equal(c.snapshot().error,'malformed');
  assert.equal(c.snapshot().items.length,1);
  next={ok:false,status:401}; await c.refresh(); assert.equal(c.snapshot().error,'auth');
  assert.match(notificationPanelHtml(c.snapshot()),/Desk access is required/);
  assert.equal(c.snapshot().ended,true); assert.equal(clock.pending.size,0);
  c.start(); await c.refresh(); assert.equal(clock.pending.size,0);
  assert.equal(c.snapshot().items.length,1); c.stop();
});

test('timeouts release the request slot, stopping aborts it, hidden pages do not poll', async () => {
  const clock=timers(), s=makeState(); let visible=true,calls=0;
  const c=createNotificationController({state:s,...clock,isVisible:()=>visible,fetcher:async(_url,{signal})=>{calls++; return new Promise((_resolve,reject)=>signal.addEventListener('abort',()=>reject(new Error('aborted'))));}});
  c.start(); await clock.fire(10000); assert.equal(c.snapshot().busy,false); assert.equal(c.snapshot().error,'connection');
  assert.match(notificationPanelHtml(c.snapshot()),/Cannot reach the desk/);
  visible=false; c.visibilityChanged(); assert.equal(clock.pending.size,0); await c.refresh(); assert.equal(calls,1);
  visible=true; c.visibilityChanged(); assert.equal(calls,2); c.stop(); await turn(); assert.equal(clock.pending.size,0);
});

test('pagination rejects repeated cursors instead of looping', async () => {
  const clock=timers(), s=makeState(); const c=createNotificationController({state:s,...clock,fetcher:async()=>response(page([], {next_cursor:'same'}))});
  c.start(); await turn(); await c.refresh({older:true}); assert.equal(c.snapshot().error,'cursor'); c.stop();
});

test('history lists have category names and simulated/shadow activity is explicit in the headline', () => {
  const s=makeState(); s.ingest(page(['paper','demo','simulated','shadow'].map(execution_env=>event({id:`ledger:alpaca-strategy:${execution_env}`,execution_env}))));
  const html=notificationPanelHtml(s.snapshot());
  assert.match(html,/<ol class="nt-list" aria-label="Loaded notifications">/);
  for (const category of ['orders','system']) assert.match(notificationPanelHtml(s.snapshot(),category),new RegExp(`aria-label="Loaded ${category} notifications"`));
  const headlines=[...html.matchAll(/<strong>(.*?)<\/strong>/g)].map(match=>match[1]);
  assert.deepEqual(headlines.sort(),['Bought 0.4 · SPY','Bought 0.4 · SPY','Tracked · Bought 0.4 · SPY','Simulated · Bought 0.4 · SPY'].sort());
});

// Small DOM boundary for mounting/lifecycle tests; event filtering and polling
// use the real state/controller, while browser QA covers layout and native focus.
function mountDocument({staging = false} = {}) {
  function node(tagName) {
    const attrs=new Map(), queries=new Map(), listeners=new Map();
    return {tagName,children:[],hidden:false,open:false,textContent:'',innerHTML:'',scrollTop:0,listeners,
      classList:{add(){},toggle(){},contains:name=>tagName==='body' && name==='staging' && staging},
      setAttribute(k,v){attrs.set(k,v);},getAttribute(k){return attrs.get(k)??null;},
      addEventListener(k,fn){listeners.set(k,fn);},removeEventListener(k){listeners.delete(k);},
      append(...children){for(const child of children){child.parentNode=this;this.children.push(child);}},
      remove(){if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(child=>child!==this);},
      replaceChildren(){this.children=[];},
      contains(child){return !!child && (child===this || this.contains(child.parentNode));},
      querySelector(selector){if(!queries.has(selector)){const child=node(selector);child.parentNode=this;queries.set(selector,child);}return queries.get(selector);},
      querySelectorAll(){return [];},get firstElementChild(){return this.querySelector('button');},
      showModal(){this.open=true;},close(){this.open=false;},focus(){doc.activeElement=this;}};
  }
  const doc={body:node('body'),hidden:false,activeElement:null,createElement:node,addEventListener(){},removeEventListener(){}};
  return doc;
}

test('staging scope stays visible with an empty or failed feed and labels new-event attention', async () => {
  const doc=mountDocument({staging:true}), host=doc.createElement('div');
  let next=response(page([]));
  const component=mountNotifications({host,document:doc,window:{addEventListener(){},removeEventListener(){}},origin:'https://staging.example',storage:null,fetcher:async()=>next});
  try {
    const dialog=doc.body.children.find(node=>node.tagName==='dialog'), body=dialog.querySelector('.nt-body');
    assert.match(body.innerHTML,/Staging activity/,'scope is known before any notification response');
    await turn();
    assert.match(body.innerHTML,/Production notifications are not replayed here/);
    assert.match(body.innerHTML,/No events in loaded history/);
    next={ok:false,status:503,json:async()=>({error:'unavailable'})}; await component.refresh();
    assert.match(body.innerHTML,/Production notifications are not replayed here/);
    assert.match(body.innerHTML,/could not serve notifications/);
    next=response(page([event({service_env:'staging',severity:'critical',observed_at:'2026-09-28T15:01:00Z'})]));
    await component.refresh();
    const notice=doc.body.children.find(node=>node.tagName==='aside');
    const live=doc.body.children.find(node=>node.getAttribute('role')==='status');
    assert.equal(notice.querySelector('p').textContent,'Staging activity: 1 new alert from the desk, 1 needs you.');
    assert.equal(live.textContent,notice.querySelector('p').textContent);
    assert.match(host.firstElementChild.getAttribute('aria-label'),/^Staging notifications,/);
  } finally { component.destroy(); }
  assert.doesNotMatch(notificationPanelHtml(makeState().snapshot()),/Staging activity|Production activity/,
    'absence of the server staging marker does not invent a service environment');
});

test('new attention updates a persistent live region outside the hidden notice and clears it on dismissal', async () => {
  const doc=mountDocument(), host=doc.createElement('div');
  let next=page([event({severity:'critical'})]);
  const component=mountNotifications({host,document:doc,window:{addEventListener(){},removeEventListener(){}},origin:'https://desk.example',storage:null,fetcher:async()=>response(next)});
  try {
    const live=doc.body.children.find(node=>node.getAttribute('role')==='status');
    const notice=doc.body.children.find(node=>node.tagName==='aside');
    assert.ok(live,'live region exists before an event arrives');
    assert.equal(live.getAttribute('aria-live'),'polite'); assert.equal(live.hidden,false);
    assert.equal(live.parentNode,doc.body); assert.equal(notice.hidden,true);
    await turn(); assert.equal(live.textContent,'','initial history is silent');
    next=page([event({id:'ledger:alpaca-strategy:new',severity:'critical',observed_at:'2026-09-28T15:01:00Z'})]);
    await component.refresh(); assert.equal(live.textContent,'1 new alert from the desk, 1 needs you.'); assert.equal(notice.hidden,false);
    notice.listeners.get('click')({stopPropagation(){},target:{closest:selector=>selector==='[data-nt-dismiss]'?{}:null}});
    assert.equal(live.textContent,''); assert.equal(notice.hidden,true); assert.equal(live.hidden,false);
    assert.ok(doc.body.children.includes(live),'dismissing the notice retains the announcement region');
    next=page([event({id:'ledger:alpaca-strategy:newer',severity:'critical',observed_at:'2026-09-28T15:02:00Z'})]);
    await component.refresh(); assert.equal(live.textContent,'1 new alert from the desk, 1 needs you.');
    component.open(); assert.equal(live.textContent,''); assert.equal(notice.hidden,true);
  } finally { component.destroy(); }
  assert.deepEqual(doc.body.children,[],'destroy removes the persistent announcement too');
});

test('notification initialization failure cannot stop Desk rendering, data reads or refresh scheduling', async () => {
  const source=readFileSync(new URL('./v2.js',import.meta.url),'utf8').replace(/^import .+;\n/gm,'').replace(/\nboot\(\);\s*$/,'\n');
  const nodes=new Map(), calls=[], intervals=[], doc=mountDocument();
  doc.getElementById=id=>{if(!nodes.has(id))nodes.set(id,doc.createElement('div'));return nodes.get(id);};
  const context=vm.createContext({document:doc,window:{addEventListener(){}},history:{},location:{hash:'#desk',search:''},
    sessionAccess:{ended:false,onEnd(){}}, V:{HELP:[],setHtml(el,h){el.innerHTML=h;}},W:{navigationHtml:()=>''},M:{createForwardReferenceReader:()=>({}),eqFromSearch:()=>null,eqDefault:()=>'1M'},console:{warn:message=>calls.push(message)},
    matchMedia:()=>({addEventListener(){}}),initDrawer(){},setInterval:(_fn,ms)=>intervals.push(ms),
    mountNotifications(){throw Error('component initialization failed');},calls,segmented:()=>'',
    Motion:{mountTips(){},tickNumbers(){},applyDensity:()=>'comfortable',applyAppearance(){},mountSegments(){},APPEARANCES:[],DENSITIES:[],appearance:()=>'dark',density:()=>'comfortable',popoverOpen:()=>false}});
  vm.runInContext(source+`\ntick=()=>calls.push('clock'); render=()=>calls.push('render'); route=()=>calls.push('route');
    load=async(_key,url)=>calls.push(url); refreshMarketRead=async()=>calls.push('/api/market-read'); boot();`,context);
  await turn();
  for(const expected of ['clock','render','route','/api/desk?view=core','/api/pulse','/api/market-read'])assert.ok(calls.includes(expected),`${expected} continues`);
  assert.deepEqual(intervals,[20000,30000]);
  assert.match(nodes.get('notifications').innerHTML,/aria-label="Notifications unavailable"/);
  assert.match(nodes.get('notifications').innerHTML,/disabled/);
});


test('a newer server resolution updates a loaded incident without changing its payload, read state or attention', () => {
  const s=makeState();
  const incident=event({id:'jobs:failure',source_id:'jobs',category:'system',type:'job_failing',severity:'actionable',incident_id:'job:scan',incident_state:'open'});
  s.ingest(page([incident])); s.markRead([notificationKey(incident)]);
  const resolved={...incident,incident_state:'resolved',message:'attempted payload rewrite',qty:'99'};
  const alerts=s.ingest(page([resolved],{generated_at:'2026-09-28T15:01:00Z'}));
  const row=s.snapshot().items[0];
  assert.equal(row.incident_state,'resolved'); assert.equal(row.message,incident.message); assert.equal(row.qty,incident.qty);
  assert.equal(row.read,true); assert.deepEqual(alerts,[]); assert.equal(s.snapshot().items.length,1);
  assert.match(notificationPanelHtml(s.snapshot()),/<dt>Incident<\/dt><dd>resolved<\/dd>/);
  s.ingest(page([incident],{generated_at:'2026-09-28T15:02:00Z'}));
  assert.equal(s.snapshot().items[0].incident_state,'resolved','a resolved immutable incident cannot reopen');
});

test('older snapshots and unrelated incident IDs cannot rewrite an incident projection', () => {
  const s=makeState(); const incident=event({incident_id:'job:scan',incident_state:'open'});
  s.ingest(page([incident],{generated_at:'2026-09-28T15:02:00Z'}));
  s.ingest(page([{...incident,incident_state:'resolved'}],{generated_at:'2026-09-28T15:01:00Z'}),{older:true});
  s.ingest(page([{...incident,incident_id:'job:other',incident_state:'resolved'}],{generated_at:'2026-09-28T15:03:00Z'}));
  assert.equal(s.snapshot().items[0].incident_state,'open');
});

test('a notification-only 401 ends shared access once, aborts other reads and prevents later polling', async () => {
  const clock=timers(), s=makeState(), requests=[], ended=[];
  const access=createSessionAccess({fetchImpl:(url,init)=>new Promise(resolve=>requests.push({url,init,resolve}))});
  access.onEnd(()=>ended.push('ended'));
  const desk=access.json('/api/desk'); const rejected=assert.rejects(desk,SessionEndedError);
  const c=createNotificationController({state:s,access,...clock});
  try {
    c.start(); assert.equal(requests.length,2);
    requests[1].resolve({ok:false,status:401}); await turn();
    assert.equal(access.ended,true); assert.deepEqual(ended,['ended']);
    assert.ok(requests.every(r=>r.init.signal.aborted));
    requests[0].resolve(response({old:'account'})); await rejected;
    assert.equal(c.snapshot().error,'auth'); assert.equal(c.snapshot().busy,false); assert.equal(clock.pending.size,0);
    c.start(); c.visibilityChanged(); await c.refresh({reset:true}); assert.equal(requests.length,2);
  } finally { c.destroy(); }
});

test('an independent API 401 discards a late notification page and retains only previously loaded evidence', async () => {
  const clock=timers(), s=makeState(), calls=[]; let later;
  const access=createSessionAccess({fetchImpl:async url=>{
    calls.push(url);
    if(url==='/api/desk')return {ok:false,status:401};
    return calls.length===1?response(page()):new Promise(resolve=>{later=resolve;});
  }});
  const c=createNotificationController({state:s,access,...clock});
  try {
    c.start(); await turn(); const pending=c.refresh();
    await assert.rejects(access.json('/api/desk'),SessionEndedError);
    later(response(page([event({id:'ledger:alpaca-strategy:late',severity:'critical'})]))); await pending;
    assert.equal(c.snapshot().items.length,1); assert.equal(c.snapshot().items[0].id,event().id);
    assert.equal(c.snapshot().error,'auth'); assert.equal(clock.pending.size,0);
  } finally { c.destroy(); }
});

test('shared access forwards notification timeout and pagehide cancellation without ending the session', async () => {
  const clock=timers(), signals=[];
  const access=createSessionAccess({fetchImpl:async(_url,{signal})=>{
    signals.push(signal); return new Promise((_resolve,reject)=>signal.addEventListener('abort',()=>reject(signal.reason)));
  }});
  const c=createNotificationController({state:makeState(),access,...clock});
  try {
    c.start(); await clock.fire(10000);
    assert.equal(signals[0].aborted,true); assert.equal(c.snapshot().busy,false); assert.equal(c.snapshot().error,'connection');
    assert.equal(access.ended,false);
    const pending=c.refresh(); c.stop(); await pending;
    assert.equal(signals[1].aborted,true); assert.equal(access.ended,false); assert.equal(clock.pending.size,0);
  } finally { c.destroy(); }
});

test('shared expiry closes a mounted modal and disables reopening, including after pageshow', async () => {
  const doc=mountDocument(), host=doc.createElement('div'), windowEvents=new Map();
  const access=createSessionAccess({fetchImpl:async url=>url==='/api/desk'?{ok:false,status:401}:response(page())});
  const component=mountNotifications({host,access,document:doc,window:{addEventListener:(name,fn)=>windowEvents.set(name,fn),removeEventListener:name=>windowEvents.delete(name)},origin:'https://desk.example',storage:null});
  try {
    await turn(); component.open(); assert.equal(component.isOpen(),true);
    await assert.rejects(access.json('/api/desk'),SessionEndedError);
    assert.equal(component.isOpen(),false); assert.equal(host.firstElementChild.disabled,true);
    component.open(); windowEvents.get('pageshow')(); await component.refresh(); assert.equal(component.isOpen(),false);
  } finally { component.destroy(); }
});


test('a resolved incident on page two updates after page one advances global metadata to the same snapshot', () => {
  const s=makeState(), incident=event({incident_id:'job:scan',incident_state:'open'});
  s.ingest(page([incident])); s.markRead([notificationKey(incident)]);
  const generated_at='2026-09-28T15:02:00Z';
  s.ingest(page([event({id:'ledger:alpaca-strategy:new'})],{generated_at,next_cursor:'page2'}));
  const attention=s.ingest(page([{...incident,incident_state:'resolved'}],{generated_at}),{older:true});
  const row=s.snapshot().items.find(e=>e.id===incident.id);
  assert.equal(row.incident_state,'resolved'); assert.equal(row.read,true); assert.deepEqual(attention,[]);
  s.ingest(page([incident],{generated_at:'2026-09-28T15:01:00Z'}),{older:true});
  assert.equal(s.snapshot().items.find(e=>e.id===incident.id).incident_state,'resolved');
});

test('new position incident kinds validate with their category and unknown kinds stay generic', () => {
  for (const type of ['stop_near', 'stop_through', 'kill_near', 'plan_change_held', 'stale_market_order', 'target_unfilled', 'future_kind', '__proto__']) {
    const e = event({type, category: 'positions', severity: 'critical', target: {tab: 'desk', anchor: 'positions'}});
    assert.equal(parseNotificationPage(page([e])).items[0].type, type);
    const s = makeState(); s.ingest(page([e])); const html = notificationPanelHtml(s.snapshot(), 'positions');
    assert.match(html, /Needs you/); assert.match(html, /href="#desk\/positions"/);
    if (['future_kind', '__proto__'].includes(type)) assert.match(html, /Recorded event/);
  }
  assert.throws(() => parseNotificationPage(page([event({type: 'stop_near', category: 'orders'})])));
});

test('the badge says who clears it: Needs you only for critical, Heads-up for actionable, none for info (#2214)', () => {
  const badge = severity => {
    const s = makeState(); s.ingest(page([event({severity})]));
    return notificationPanelHtml(s.snapshot()).match(/<span class="nt-event-time">(.*?)<small>/)[1];
  };
  assert.equal(badge('critical'), '<b title="Only you can clear this">Needs you</b>');
  assert.equal(badge('actionable'), '<b title="The bot is handling this">Heads-up</b>');
  assert.equal(badge('info'), '');
  for (const severity of ['critical', 'actionable', 'info']) assert.doesNotMatch(badge(severity), /Critical/);
});

test('the new-event notice counts only critical events as needing the owner (#2214)', async () => {
  const doc=mountDocument(), host=doc.createElement('div');
  let next=page([event({severity:'critical'})]);
  const component=mountNotifications({host,document:doc,window:{addEventListener(){},removeEventListener(){}},origin:'https://desk.example',storage:null,fetcher:async()=>response(next)});
  try {
    const notice=doc.body.children.find(node=>node.tagName==='aside');
    await turn();
    next=page([event({id:'ledger:alpaca-strategy:a',severity:'actionable',observed_at:'2026-09-28T15:01:00Z'})]);
    await component.refresh(); assert.equal(notice.querySelector('p').textContent,'1 new alert from the desk.');
    next=page([event({id:'ledger:alpaca-strategy:b',severity:'actionable',observed_at:'2026-09-28T15:02:00Z'}),
      event({id:'ledger:alpaca-strategy:c',severity:'critical',observed_at:'2026-09-28T15:02:00Z'})]);
    await component.refresh(); assert.equal(notice.querySelector('p').textContent,'3 new alerts from the desk, 1 needs you.');
    notice.listeners.get('click')({stopPropagation(){},target:{closest:selector=>selector==='[data-nt-dismiss]'?{}:null}});
    next=page([event({id:'ledger:alpaca-strategy:d',severity:'critical',observed_at:'2026-09-28T15:03:00Z'}),
      event({id:'ledger:alpaca-strategy:e',severity:'critical',observed_at:'2026-09-28T15:03:00Z'})]);
    await component.refresh(); assert.equal(notice.querySelector('p').textContent,'2 new alerts from the desk, 2 need you.');
  } finally { component.destroy(); }
});

test('any notification category falls back only on the legacy bad_category response', async () => {
  const urls = [], t = timers();
  const c = createNotificationController({state: makeState(), ...t, fetcher: async url => {
    urls.push(url); return url.includes('category=any') ? {ok: false, status: 400, json: async () => ({error: 'bad_category'})} : response(page());
  }});
  c.start(); await turn(); await c.refresh(); c.stop();
  assert.equal(c.snapshot().positionsSupported, false);
  assert.match(notificationPanelHtml(c.snapshot()), /Position incidents are not served/);
  assert.equal(urls.length, 3); assert.match(urls[0], /category=any/);
  assert.ok(urls.slice(1).every(url => url.includes('category=all')));
  const failedUrls = [], bad = createNotificationController({state: makeState(), ...timers(), fetcher: async url => {
    failedUrls.push(url); return {ok: false, status: 500, json: async () => ({error: 'unavailable'})};
  }});
  bad.start(); await turn(); assert.equal(bad.snapshot().error, 'http'); bad.stop(); assert.equal(failedUrls.length, 1);
});

test('grouped stops and kill estimates accept the additive notify-1 shape without rewriting immutable stories', () => {
  const stop = event({id: 'positions:group', source_id: 'positions', type: 'stop_through', category: 'positions',
    symbol: null, strategy: 'crypto-trend-basket', incident_id: 'pos:stop_through:daily:crypto-trend-basket', incident_state: 'open',
    message: '13 of 22 coins through daily-close stops; BONK stale mark, last trade 4 h ago'});
  const estimate = event({id: 'positions:estimate', source_id: 'positions', type: 'kill_near', category: 'positions', symbol: null,
    strategy: 'crypto-trend-basket', status: 'estimate', severity: 'critical', incident_id: 'pos:kill_est:basket:80:session', incident_state: 'open',
    message: 'estimated drawdown has used 85% of its kill; estimate at 21:31 UTC'});
  const s = makeState(); s.ingest(parseNotificationPage(page([stop, estimate])));
  const html = notificationPanelHtml(s.snapshot(), 'positions');
  assert.match(html, /Strategy stops through/); assert.match(html, /Loss limit near · estimate/);
  assert.match(html, /21:31 UTC/); assert.match(html, /BONK stale mark, last trade 4 h ago/);
  assert.doesNotMatch(html, /Source status<\/dt><dd>estimate/);
  s.markRead([notificationKey(stop)]);
  const alerts = s.ingest(page([{...stop, message: 'new story must not overwrite', incident_state: 'resolved'}], {generated_at: '2026-09-28T15:05:00Z'}));
  assert.deepEqual(alerts, []);
  const loaded = s.snapshot().items.find(e => e.id === stop.id);
  assert.equal(loaded.message, stop.message); assert.equal(loaded.incident_state, 'resolved'); assert.equal(loaded.read, true);
});

test('an empty history says so once: no "0 events · 0 unread" count and no "End of supplied history" footer', () => {
  const s = makeState(); s.ingest(page([]));
  const html = notificationPanelHtml(s.snapshot());
  assert.match(html, /No events in loaded history\./);
  assert.doesNotMatch(html, /0 events · 0 unread|End of supplied history|nt-paging/);
  assert.doesNotMatch(html, /not an all-clear/);
  const gap = makeState(); gap.ingest(page([], {sources:[{id:'jobs',status:'unavailable',as_of:null,error_code:null}]}));
  assert.match(notificationPanelHtml(gap.snapshot()), /No events in loaded history\. No source is fully reporting, so this is not an all-clear\./);
  const one = makeState(); one.ingest(page([event()]));
  assert.match(notificationPanelHtml(one.snapshot()), /1 event · 1 unread[\s\S]*End of supplied history/);
});
