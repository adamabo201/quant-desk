import test from 'node:test';
import assert from 'node:assert/strict';
import * as D from './desk-model.js';
import * as V from './desk-view.js';
import {executionPage} from './v2-execution.js';
import * as M from './v2-model.js';
M.setNow(() => Date.parse('2026-09-27T10:00:00Z'));
const read = {at: '2026-09-27T09:00:00Z', regime: {label: 'neutral', score: 3, metric: {status: 'partial'}, components: [{key: 'crypto', change: 12}]}, today: {leanings: [
  {asset: 'SPY', direction: 'bullish', signals: {sma_window: 150, traded_by: ['trend', 'unknown']}, metric: {status: 'stale', source: 'Alpaca daily', horizon: '150d', observed_session: '2026-09-25'}},
  {asset: 'BTC/USD', direction: 'bearish', signals: {sma_window: 100}, metric: {status: 'missing'}}]}};
const empty = () => ({accounts: {positions_index: []}, alphas: [{id: 'trend'}]});
const brief = (desk, r = read) => D.briefing({desk, read: r, b: D.blotter(desk), tl: [], next: []});
test('Desk links to the canonical Markets context instead of repeating references', () => {
  const br = brief(empty());
  const html = V.briefingPanel(br);
  assert.match(html, /href="#markets">Market context &amp; analyst read/);
  assert.doesNotMatch(html, /Cross-asset references|href="#alpha\/trend"|bitcoin.*on the day|12%/i);
  assert.equal(br.conditions, undefined, 'market conditions have one home, on Markets');
});
test('missing or failed plans never establish hold or planned orders', () => {
  const d = {accounts: {alpaca_strategy: {equity: 1000}, positions_index: [{symbol: 'SPY', asset_class: 'us_equity', qty: 1, market_value: 100, owners: ['trend']} ]}};
  for (const plan of [undefined, {error: 'timeout', value: {orders: [{symbol: 'SPY', side: 'sell', qty: 1}], session_at: '2026-09-28T14:00:00Z'}}, {value: {session_at: '2026-09-28T14:00:00Z'}}]) {
    d.plan = plan;
    const b = D.blotter(d);
    assert.equal(b.rows[0].next.text, 'plan unavailable');
    assert.equal(D.nextActions(d, null, b).filter(x => x.plan).length, 0);
  }
  assert.match(brief(d).sentences.find(s => s.k === 'Bot did').parts[0], /unknown/);
});

test('per-session errors and missing arrays do not become zero crypto orders', () => {
  for (const crypto of [{error: 'failed', orders: [], session_at: '2026-09-28T00:10:00Z'}, {session_at: '2026-09-28T00:10:00Z'}]) {
    const d = {accounts: {positions_index: [{symbol: 'BTCUSD', asset_class: 'crypto', owners: []}]}, plan: {value: {orders: [], crypto}}};
    const b = D.blotter(d);
    assert.equal(b.rows[0].next.text, 'plan unavailable');
    assert.equal(D.nextActions(d, null, b).filter(x => x.plan).length, 0);
  }
});

test('legacy provenance, past previews and failed mirror previews remain unknown', () => {
  const d = {accounts: {positions_index: [{symbol: 'SPY', asset_class: 'us_equity', owners: []}], okx_demo: {env: 'demo', positions: [{symbol: 'BTC-USDT-SWAP', qty: 1, side: 'long'}]}},
    plan: {value: {orders: [], session_at: '2026-09-26T14:00:00Z', crypto: {error: 'timeout', orders: [], session_at: '2026-09-28T00:10:00Z'}}}};
  const b = D.blotter(d);
  assert.equal(b.rows.find(r => r.symbol === 'SPY').next.text, 'past preview · outcome unknown');
  assert.match(b.rows.find(r => r.symbol === 'SPY').next.why, /execution outcome unknown/);
  assert.equal(b.rows.find(r => r.venue === 'okx').next.text, 'plan unavailable');
  assert.equal(D.nextActions(d, null, b).length, 0);
});

test('#687 reference folding requires explicit Binance spot testnet provenance, never only zero orders', () => {
  const d = {accounts:{positions_index:[], binance_testnet:{env:'testnet',positions:[{symbol:'REF/USDT',side:'short',value:-50,owners:[]}]},
    bybit_demo:{env:'demo',positions:[{symbol:'UNKNOWN',side:'long',value:10,owners:[]}]}},
    venues:[{id:'binance',env:'testnet',role:'execute',orders_24h:0,fills_n:0,instruments:['spot'],readiness:{checks:[]}}],
    book:{exposure:[{underlying:'REF',net_usd:-50,legs:[{venue:'binance',usd:-50}]}, {underlying:'MIX',net_usd:40,legs:[{venue:'binance',usd:-20},{venue:'alpaca',usd:60}]}]}};
  assert.equal(D.referenceOnlyBinance(d),false);
  assert.equal(D.blotter(d).rows[0].flag,'ORPHAN');
  d.venues[0].readiness.checks.push({id:'kill_switch',detail:'kill_switch: none: this venue has no production order path yet'});
  assert.equal(D.referenceOnlyBinance(d),true);
  const b = D.blotter(d), row = b.rows.find(r => r.venue === 'binance');
  assert.equal(row.flag,null);
  assert.equal(row.next.text,'reference only');
  const html = V.blotterPanel(b,b.groups,{desk:d});
  assert.match(html,/<details class="desk-references" data-session-disclosure="desk-reference-binance">/);
  assert.match(html,/Binance testnet · 1 reference balance · no order path/);
  assert.match(html,/data-id="REF\/USDT"/);
  const grouped = D.blotterByStrategy(d,null,b);
  assert.ok(grouped.some(g => g.referenceOnly && g.rows.includes(row)));
  const exposure = D.deskExposure(d);
  assert.deepEqual(exposure.book.exposure,[{underlying:'MIX',net_usd:60,legs:[{venue:'alpaca',usd:60}]}]);
  assert.equal(d.book.exposure[0].net_usd,-50,'original payload is never mutated');
  d.accounts.binance_testnet.error='timeout';
  const brief = D.briefing({desk:d,b:D.blotter(d),tl:[],next:[]});
  assert.match(brief.sentences.find(s => s.k==='Attention').parts[0],/binance_testnet: account read failed \(timeout\)/);
  d.accounts.binance_testnet.positions[0].owners=['unknown-owner'];
  assert.equal(D.referenceOnlyBinance(d),false);
  d.accounts.binance_testnet.positions[0].owners=null;
  assert.equal(D.referenceOnlyBinance(d),false);
});

test('#687 no ETF stop, quote timestamp or exit order is invented for unknown data', () => {
  const d = {accounts:{positions_index:[{symbol:'SPY',asset_class:'us_equity',owners:['etf-sma-trend'],current_price:100,market_value:100}]},
    plan:{value:{orders:[],sleeves:{trend:{stopped:['SPY']}}}}};
  let b = D.blotter(d);
  const html = V.blotterPanel(b,b.groups,{desk:d});
  assert.match(html,/trend rule · level unavailable/);
  assert.match(html,/quote age unknown/);
  assert.doesNotMatch(html,/0.0% to stop/);
  assert.equal(D.previewExit(b.rows[0]),'stop in preview · no exit order shown');
  assert.equal(D.briefing({desk:d,b,tl:[],next:[]}).kpis.exceptions,0,'a preview alone without an exit or a known near stop is not a risk exception');
  d.accounts.positions_index[0].owners=['unrecognised'];
  b = D.blotter(d);
  assert.doesNotMatch(V.blotterPanel(b,b.groups,{desk:d}),/trend rule · level unavailable/);
});

test('#708 restored jobs show one warming line with saved-source provenance and retain genuine failures', () => {
  const d={accounts:{positions_index:[]},plan:{restored:{ok_at:'2026-09-27T09:50:00Z',source:'old1234',at:'2026-09-27T09:59:00Z'},value:{orders:[],session_at:'2026-09-28T14:00:00Z'}}};
  const sys={sources:[{name:'preview',status:'restored',restored:d.plan.restored},{name:'alerts',status:'disabled',error:'disabled'}]};
  const text=D.warmup(d,null,sys);
  assert.match(text,/Restored display data; warming up at 12:59 IL · plan from 12:50 IL \(saved build old1234\)/);
  assert.doesNotMatch(text,/deploy old1234/,'the prior computed build is not the deployed build');
  const page=V.systemHomes(d,{system:sys,activity:[],orders:[],korders:[]});
  assert.equal((page.match(/class="desk-warming"/g)||[]).length,1);
  assert.match(page,/Paging off · owner decision/);assert.doesNotMatch(page,/preview: restored|Served jobs are fresh/);
  d.plan.error='read failed';
  assert.equal(D.nextActions(d,null,D.blotter(d)).length,0);
  assert.match(V.systemHomes(d,{system:sys,activity:[],orders:[],korders:[]}),/Execution preview unavailable/);
  const restart=[{kind:'system',message:'Bot started (source new5678)',at:'2026-09-27T09:59:00Z'}];
  assert.equal(D.warmup({},null,null,restart),null,'a recent restart does not establish a pending source read');
  assert.equal(D.warmup({},null,null,[],Date.parse('2026-09-27T10:00:00Z')),null);
  assert.match(D.warmup({plan:{value:{restored:{ok_at:'2026-09-27T09:00:00Z',source:'old1234'}}}},null,null),/source status unknown · plan from 12:00/);
});

function restoredDesk708() {
  const saved={ok_at:'2026-09-27T09:50:00Z',source:'old1234'};
  const d={accounts:{positions_index:[
    {symbol:'SPY',asset_class:'us_equity',qty:2,current_price:100,market_value:200,side:'long',owners:['etf-sma-trend']},
    {symbol:'BTCUSD',asset_class:'crypto',qty:1,current_price:100,market_value:100,side:'long',owners:['crypto-trend']}]},
    plan:{at:null,ok_at:null,restored:{...saved,at:'2026-09-27T09:59:00Z'},value:{restored:{...saved},computed_at:'2026-09-27T08:00:00Z',
      session_at:'2026-09-28T14:00:00Z',orders:[{symbol:'SPY',side:'sell',qty:1}],
      crypto:{session_at:'2026-09-28T00:10:00Z',orders:[{symbol:'BTC/USD',side:'buy',notional:20}]}}}};
  const system={sources:[{job:'preview',name:'Next-session preview',status:'restored',restored:d.plan.restored,updatedAt:null}]};
  const activity=[{kind:'system',message:'Bot started (source new5678)',at:'2026-09-27T09:59:00Z'}];
  return {d,system,activity};
}
const render708 = ({d,system,activity=[]}) => V.deskPage(d,{system,activity,orders:[],korders:[]},{view:'full'})+V.systemHomes(d,{system,activity,orders:[],korders:[]});
const briefing708 = ({d,system,activity=[]}) => {
  const b=D.blotter(d),next=D.nextActions(d,null,b);
  return D.briefing({desk:d,system,activity,b,next,tl:[]});
};

test('#708 restored Next, position and timeline previews retain the saved time and never imply submission', () => {
  const f=restoredDesk708(),b=D.blotter(f.d),next=D.nextActions(f.d,null,b),br=briefing708(f);
  assert.equal(br.kpis.planAt,'2026-09-27T09:50:00Z');
  assert.equal(br.kpis.next.restored.source,'old1234');
  for (const r of b.rows) {
    assert.match(r.next.text,/restored plan/);
    assert.equal(r.next.planAt,'2026-09-27T09:50:00Z');
    assert.match(D.restoredPlanNote(r.next),/12:50 IL.*saved build old1234.*not submitted orders or fills/);
  }
  assert.ok(next.filter(n=>n.plan).every(n=>/\(restored\)/.test(n.text)));
  const html=render708(f);
  const trades=executionPage(f.d,[],{open:null});
  assert.match(trades,/restored preview/);
  assert.match(trades,/RSTR</);
  assert.equal((html.match(/warming up/gi)||[]).length,1,'the source-health line owns warm-up wording');
  assert.equal((html.match(/Source health<\/a>/g)||[]).length,1);
  assert.match(html,/Warming up after deploy new5678 at 12:59 IL.*plan from 12:50 IL \(saved build old1234\)/);
  delete f.d.plan.value.restored;
  assert.equal(briefing708(f).kpis.planAt,'2026-09-27T09:50:00Z','job-level metadata is the supported fallback');
  delete f.d.plan.restored.ok_at;
  assert.equal(briefing708(f).kpis.planAt,null,'missing saved time does not fall back to computed_at');
});

test('#708 dropped crypto is pending while restored equity orders and their original session remain visible', () => {
  const f=restoredDesk708();
  delete f.d.plan.value.crypto;
  f.d.plan.value.restored.dropped=['crypto'];
  const b=D.blotter(f.d),next=D.nextActions(f.d,null,b),br=briefing708(f);
  assert.equal(b.rows.find(r=>r.symbol==='BTCUSD').next.text,'crypto plan pending');
  assert.equal(b.rows.find(r=>r.symbol==='BTCUSD').next.at,null);
  assert.match(b.rows.find(r=>r.symbol==='SPY').next.text,/restored plan sell 1/);
  assert.equal(br.kpis.next.id,'nx-us');
  assert.equal(br.kpis.next.at,'2026-09-28T14:00:00Z');
  assert.equal(br.kpis.cryptoPending,true);
  const pending=next.find(n=>n.id==='nx-crypto-pending');
  assert.equal(pending.at,null);assert.equal(pending.orderCount,null);
  const html=render708(f);
  assert.match(html,/Crypto plan pending/);assert.match(html,/US open session \(restored\): 1 order/);
  assert.doesNotMatch(html,/Crypto rebalance: no orders|Order timing unavailable|Execution preview unavailable/);
  f.d.plan.value.orders=[];
  assert.match(V.accountFigures(briefing708(f).kpis),/data-stat="next"[^>]*>[\s\S]*?<dd class="stat-v[^"]*"[^>]*>Pending<\/dd>/);
  delete f.d.plan.value.restored.dropped;
  f.d.plan.restored.dropped=['crypto'];
  assert.equal(briefing708(f).kpis.cryptoPending,true);
});

test('#708 missing or failed crypto previews do not become pending without the explicit restore drop', () => {
  const f=restoredDesk708();
  delete f.d.plan.value.crypto;
  assert.equal(briefing708(f).kpis.cryptoPending,false);
  assert.equal(D.blotter(f.d).rows.find(r=>r.symbol==='BTCUSD').next.text,'plan unavailable');
  f.d.plan.value.restored.dropped=['crypto'];
  f.d.plan.value.crypto={error:'crypto fetch failed'};
  assert.equal(briefing708(f).kpis.cryptoPending,false,'a served failure takes precedence over the drop marker');
  delete f.d.plan.value.crypto;
  f.d.plan.error='preview failed';
  assert.equal(briefing708(f).kpis.cryptoPending,false);
  assert.equal(D.nextActions(f.d,null,D.blotter(f.d)).filter(n=>n.plan).length,0);
  assert.match(render708(f),/Execution preview unavailable/);
});

test('#708 stale, failed and unknown restored sources preserve provenance without claiming healthy warm-up', () => {
  for (const [status,error,qualifier] of [['stale',null,'refresh stale'],['restored','undated failure','refresh failed'],['missing',null,'source status unknown'],[undefined,null,'source status unknown']]) {
    const f=restoredDesk708();
    Object.assign(f.system.sources[0],{status,error});
    const html=render708(f);
    assert.ok(html.includes(qualifier));
    assert.doesNotMatch(html,/warming up|Served jobs are fresh/i);
    assert.match(html,/plan from 12:50 IL \(saved build old1234\)/);
    if (status === 'stale') assert.match(html,/1 job not fresh/); else assert.doesNotMatch(html,/1 job not fresh/);
  }
  const f=restoredDesk708();
  f.d.plan.error='read failed'; // System can still be an older, restored response.
  assert.match(render708(f),/refresh failed/);assert.doesNotMatch(render708(f),/warming up/i);
  f.d.plan.error=null; f.system=null;
  assert.match(render708(f),/source status unknown/);assert.doesNotMatch(render708(f),/warming up/i);
});

test('#708 fresh jobs and fresh plans clear warm-up even beside a recent restart or retained older payload', () => {
  const f=restoredDesk708();
  f.system.sources[0]={job:'preview',name:'Next-session preview',status:'fresh',restored:null,updatedAt:'2026-09-27T10:00:00Z'};
  assert.doesNotMatch(render708(f),/warming up/i);
  assert.match(render708(f),/Restored display data; source jobs have refreshed/);
  assert.match(render708(f),/restored plan/,'independent Desk polling still retains its own provenance');
  delete f.d.plan.restored; delete f.d.plan.value.restored;
  f.d.plan.value.computed_at='2026-09-27T10:00:00Z';
  const html=render708(f);
  assert.doesNotMatch(html,/warming up|restored preview|Restored display data|restored plan/i);
  assert.doesNotMatch(html,/No failed or stale jobs|Source health/);  // the all-clear is System's
  assert.equal(briefing708(f).kpis.planAt,'2026-09-27T10:00:00Z');
  assert.equal(D.blotter(f.d).rows.find(r=>r.symbol==='SPY').next.text,'planned sell 1');
});

test('#711 AI review is superseded by later fills and contradictions compare an exit claim to current holdings', () => {
  const d={accounts:{positions_index:[{symbol:'ARBUSD',qty:594,asset_class:'crypto',owners:['crypto-trend-basket'],side:'long'}]},analyst:{reviews:{at:'2026-09-26T20:00:00Z',summary:'Plan exits ARB',items:[{symbol:'ARBUSD',venue:'alpaca',verdict:'watch',why:'The 00:10 plan sells it to zero.'}]}}};
  const orders=[{symbol:'BTC/USD',side:'buy',filled_qty:1,submitted_at:'2026-09-27T00:10:00Z'}];
  const ai=D.aiAnalyst(d,M.NOW(),orders);
  assert.equal(ai.reviews.superseded,true);assert.deepEqual(ai.reviews.contradictions,['ARB still held']);
  assert.match(V.reviewExceptions(ai),/superseded by later fill[\s\S]*ARB still held/);
  assert.equal(D.aiAnalyst(d,M.NOW(),[{...orders[0],filled_qty:0}]).reviews.superseded,false);
  assert.equal(D.aiAnalyst(d,M.NOW(),[]).reviews.superseded,false,'missing execution evidence proves no later session');
  d.accounts.positions_index=[];
  assert.deepEqual(D.aiAnalyst(d,M.NOW(),orders).reviews.contradictions,[]);
});

test('#711 review: later probe fills are labelled observed fills, never executed trading sessions', () => {
  const d={accounts:{positions_index:[]},analyst:{reviews:{at:'2026-09-26T20:00:00Z',items:[{symbol:'ARBUSD',venue:'alpaca',verdict:'watch',why:'Review'}]}}};
  const orders=[{tag:'probe',symbol:'BTC/USD',filled_qty:1,submitted_at:'2026-09-27T00:10:00Z'}];
  const ai=D.aiAnalyst(d,M.NOW(),orders),html=V.reviewExceptions(ai);
  assert.equal(ai.reviews.fillTimeBasis,'order submitted');assert.match(html,/later fill was observed.*order submitted/);
  assert.doesNotMatch(html,/session filled|later session/);
});

test('#727 cash, live kill, and book risk read only served figures and preserve missing coverage', () => {
  const at='2026-09-27T09:00:00Z';
  const d={at,accounts:{positions_index:[],alpaca_strategy:{status:'current',asOf:at,equity:10000,cash:4000,cash_parts:{short_proceeds:500,sleeves_out:[{sleeve:'etf-sma-trend',usd:2000,symbols:['IEF','GLD']}],caps_usd:1000,residual:500}}},
    alphas:[{id:'crypto-trend-basket',risk:{kill_basis:'rule',drawdown:-.05,kill:-.25,used:.2,as_of:'2026-09-27T00:10:00Z',live:{used_est:.25,at,basis:'estimate; session rule reads closes'}}}],
    book:{risk:{status:'current',ok_at:at,as_of:at,book:{var95_1d_usd:320,top5_pct_equity:.45},classes:[{asset_class:'Crypto',share:.62}],coverage:{positions:10,with_bars:9,uncovered:[{symbol:'X'}]}}}};
  const html=V.accountFigures(brief(d).kpis);
  assert.match(html,/ETF trend out \(IEF, GLD\) \$2,000 · caps \$1,000 · short proceeds \$500.*other \$500/);
  assert.match(html,/rule 20% of loss limit \(−5\.0% drawdown\) at 03:10 IL.*est\. 25% of loss limit used \(drawdown unknown\) at 12:00 IL/);
  assert.match(html,/1-day VaR \$320.*top-5 45% · crypto 62% of risk · 9 \/ 10 covered/s);
  d.book.risk.book.var95_1d_usd=null;
  assert.match(V.accountFigures(brief(d).kpis),/1-day VaR —/);
  d.book.risk.error='risk job failed';
  assert.match(V.accountFigures(brief(d).kpis),/Risk · paper[\s\S]*Unavailable/);
  delete d.accounts.alpaca_strategy.cash_parts;delete d.alphas[0].risk.live;
  assert.match(V.accountFigures(brief(d).kpis),/cash breakdown unavailable/);
  assert.match(V.accountFigures(brief(d).kpis),/current estimate unavailable/);
});

test('#740 Closest loss limit separates served estimate usage and drawdown from the rule reading', () => {
  const ruleAt='2026-10-08T00:10:24Z', liveAt='2026-10-08T21:31:41Z';
  const d={accounts:{positions_index:[]},alphas:[{id:'crypto-trend-basket',risk:{
    kill_basis:'rule',kill:-.25,drawdown:-.051072,used:.2043,as_of:ruleAt,
    live:{used_est:.375,drawdown_est:-.093748,at:liveAt,basis:'paper marks <estimated>; rule uses closes'},
  }}]};
  const html=V.accountFigures(brief(d).kpis);
  assert.match(html,/>≈38% of −25% loss limit · est\. −9\.4% drawdown · 15\.6 pp left<\/dd>/);
  assert.match(html,/rule 20% of loss limit \(−5\.1% drawdown\) at Oct 8 03:10 IL · est\. 38% of loss limit used \(−9\.4% drawdown\) at Oct 9 00:31 IL/);
  assert.match(html,/Closest loss limit\nbasis[^"]*\nas of Fri 00:31 IL\nsource: risk\npaper marks &lt;estimated&gt;; rule uses closes"/);
  assert.doesNotMatch(html,/~38%|−38%|38% drawdown/);
  d.alphas[0].risk.live={used_est:1.25,drawdown_est:-.3125,at:liveAt};
  assert.match(V.accountFigures(brief(d).kpis),/est\. 125% of loss limit used \(−31\.3% drawdown\)/,'a breach is not capped at 100%');
  assert.match(V.accountFigures(brief(d).kpis),/>≈125% of −25% loss limit · est\. −31\.3% drawdown · 6\.3 pp through<\/dd>/,'the larger estimate leads without capping breaches');
});

test('#740 missing or invalid kill estimates stay unknown independently and valid zeros survive', () => {
  const d={accounts:{positions_index:[]},alphas:[{id:'crypto-trend-basket',risk:{kill_basis:'rule',kill:-.25,drawdown:-.05,used:.2}}]};
  const render=live => {d.alphas[0].risk.live=live;return V.accountFigures(brief(d).kpis);};
  for (const bad of [undefined,null,NaN,Infinity,-Infinity,'0',true,{}]) {
    assert.match(render({used_est:bad,drawdown_est:-.093748}),/est\. loss-limit use unknown \(−9\.4% drawdown\) at time unknown/);
    assert.match(render({used_est:.375,drawdown_est:bad}),/est\. 38% of loss limit used \(drawdown unknown\) at time unknown/);
    assert.match(render({used_est:bad,drawdown_est:bad}),/current estimate unavailable/);
  }
  assert.match(render({used_est:-.375,drawdown_est:-.093748}),/loss-limit use unknown \(−9\.4% drawdown\)/);
  assert.match(render({used_est:.375,drawdown_est:.093748}),/38% of loss limit used \(drawdown unknown\)/);
  assert.match(render({used_est:0,drawdown_est:0}),/est\. 0% of loss limit used \(0\.0% drawdown\) at time unknown/);
  assert.match(render({used_est:0}),/est\. 0% of loss limit used \(drawdown unknown\)/);
  assert.match(render({drawdown_est:0}),/est\. loss-limit use unknown \(0\.0% drawdown\)/);
  for (const at of [undefined,null,'not a date']) {
    assert.match(render({used_est:.375,drawdown_est:-.093748,at}),/at time unknown/);
  }
  assert.match(render(null),/current estimate unavailable/);
  assert.match(V.accountFigures(brief({accounts:{positions_index:[]}}).kpis),/No usable drawdown \/ loss-limit pair/);
});

test('#727 plan change supersedes an AI review without requiring a fill and Watch next retains AI provenance and times', () => {
  const d={accounts:{positions_index:[]},analyst:{reviews:{at:'2026-09-27T08:00:00Z',items:[{symbol:'VNQ',verdict:'watch',why:'AI view'}]}},brief:{at:'2026-09-27T08:00:00Z',source:'analyst',watch:[{what:'Treasury auction',when:'2026-10-14T17:00:00Z',why:'AI rate view'}]}};
  const r={today:{analyst_superseded:{plan_at:'2026-09-27T09:00:00Z',changes:['+ sell 18 VNQ'],regime_now:-3}}};
  const ai=D.aiAnalyst(d,M.NOW(),[],r);
  assert.equal(ai.reviews.superseded,true);assert.equal(ai.reviews.fillAt,null);
  const html=V.researchHomes(d,{read:r,orders:[],korders:[],activity:[]})+V.systemHomes(d,{read:r,orders:[],korders:[],activity:[]});
  assert.match(html,/superseded by plan change[\s\S]*\+ sell 18 VNQ/);
  assert.doesNotMatch(html,/later fill was observed/);
  assert.match(html,/Watch next \(AI\)[\s\S]*Oct 14 20:00 IL[\s\S]*Treasury auction/);
  r.today.analyst_superseded.plan_at='2026-09-27T07:00:00Z';
  assert.equal(D.aiAnalyst(d,M.NOW(),[],r).reviews.superseded,true, 'backend supersession is authoritative even when the separate review read is newer');
});

test('#727 review: book risk lifecycle is visible and only current ATR ranks current stops', () => {
  const ok='2026-09-27T08:00:00Z', restoredAt='2026-09-27T09:59:00Z';
  const value={as_of:ok,ok_at:ok,book:{var95_1d_usd:320,top5_pct_equity:.45},classes:[{asset_class:'Crypto',share:.6}],coverage:{positions:1,with_bars:1},positions:[{symbol:'BTCUSD',atr_pct:.1}]};
  const d={accounts:{positions_index:[{symbol:'BTCUSD',side:'long',qty:1,current_price:100,market_value:100,asset_class:'crypto',owners:['crypto-trend'],stops:[{sleeve:'crypto-trend',side:'long',level:95,trigger:'intraday',share_usd:100}]}]},book:{}};
  for (const status of ['current','restored','failed',undefined]) {
    d.book.risk={...value,...(status ? {status} : {}),...(status==='restored' ? {restored:{ok_at:ok,source:'old-build',at:restoredAt}} : {})};
    const b=D.blotter(d),r=b.rows[0],html=V.accountFigures(D.briefing({desk:d,b,tl:[],next:[]}).kpis);
    assert.equal(r.atr,status==='current' ? .1 : null);
    assert.equal(r.exception,status==='current','a 5% stop is within 1 ATR only when the served ATR is current');
    assert.match(html,/last successful read 11:00 IL/);
    if (status==='current') assert.match(html,/current · last successful read/);
    if (status==='restored') {
      assert.match(html,/1-day VaR \$320 · restored/);
      assert.match(html,/saved data; ATR excluded from current ranking/);
      assert.doesNotMatch(html,/12:59 IL/,'the restore time is not the source success time');
    }
    if (status==='failed') {assert.match(html,/Risk job failed/);assert.doesNotMatch(html,/1-day VaR \$320/);}
    if (!status) assert.match(html,/provenance unknown; ATR excluded from current ranking/);
  }
  d.book.risk={...value,status:'current',error:'timeout'};
  assert.equal(D.blotter(d).rows[0].atr,null,'an explicit failure overrides a conflicting current flag');
  assert.match(V.accountFigures(brief(d).kpis),/Risk job failed[\s\S]*timeout/);
  d.book.risk={...value};delete d.book.risk.ok_at;
  assert.match(V.accountFigures(brief(d).kpis),/last successful read time unknown/);
});
test('the mood lives on Markets, not on the Desk; the briefing on System says a missing answer as a muted gap', () => {
  const d = empty(), withMood = {...read, mood: {stance: 'risk_off', headline: 'Rates up, breadth weak'}};
  assert.doesNotMatch(V.deskPage(d, {read: withMood}), /mood-line|Risk-off/);
  assert.match(V.systemHomes(d, {read: withMood}), /class="desk-answer na">Execution preview and risk estimates unavailable/);
});

test('Next: a planned session lists each order with the sleeve move behind it', () => {
  const d = {accounts: {positions_index: [{symbol: 'SPY', asset_class: 'us_equity', qty: 12, current_price: 760, market_value: 9120, side: 'long', owners: ['credit-spread-equity-filter']}]},
    plan: {at: '2026-09-27T09:00:00Z', ok_at: '2026-09-27T09:00:00Z', value: {session_at: '2026-09-28T14:00:00Z', orders: [
      {symbol: 'BIL', side: 'buy', qty: '245', sleeves: [{name: 'treasury'}], drivers: [{sleeve: 'treasury', held: 0, planned: 245, delta: 245}]},
      {symbol: 'SPY', side: 'buy', qty: '1', sleeves: [{name: 'credit-spread-equity-filter'}, {name: 'etf-sma-trend'}],
        drivers: [{sleeve: 'credit-spread-equity-filter', held: 12, planned: 13, delta: 1}, {sleeve: 'etf-sma-trend', held: 12, planned: 12, delta: 0}]},
      {symbol: 'QQQ', side: 'sell', qty: '3', sleeves: [{name: 'etf-tsmom-ls'}], drivers: [{sleeve: 'etf-tsmom-ls', held: 3, planned: 0, delta: -3}]},
      {symbol: 'IWM', side: 'sell', qty: '2', sleeves: [{name: 'etf-tsmom-ls'}], drivers: [{sleeve: 'etf-tsmom-ls', held: 2, planned: 0, delta: -2}]}],
      crypto: {session_at: '2026-09-28T00:10:00Z', orders: [{symbol: 'PEPE/USD', side: 'sell', qty: '64727286', sleeves: [], drivers: [], last_submit_error: {http: 422}}]}}}};
  const next = D.nextActions(d, null, D.blotter(d));
  const us = next.find(x => x.id === 'nx-us'), crypto = next.find(x => x.id === 'nx-crypto');
  assert.deepEqual(us.legs.map(l => [l.side, l.symbol, l.reason]), [['buy', 'BIL', 'T-bill sweep enters'], ['buy', 'SPY', 'Credit filter 12→13'],
    ['sell', 'QQQ', 'ETF momentum L/S exits'], ['sell', 'IWM', 'ETF momentum L/S exits']]);
  assert.equal(us.legs[1].amount, '≈$760');
  assert.deepEqual(crypto.legs.map(l => [l.symbol, l.reason, l.rejected]), [['PEPE', 'no strategy owns it; last try rejected', true]]);
  // The Desk keeps one chip for the plan; its home, with every order, is Trades.
  const chip = V.nextChip(next);
  assert.match(chip.text, /^Next .* IL · 1 order$/); assert.equal(chip.href, '#trades');
});
