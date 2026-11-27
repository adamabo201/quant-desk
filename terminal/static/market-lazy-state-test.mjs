import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {parseSymbol, chartSymbol} from './market.js';

const source = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
const helpers = source.slice(source.indexOf('function marketViewOptions()'), source.indexOf('function restorePageDisclosures('));
function harness(open = false) {
  const calls = [], body = {innerHTML:''};
  const detail = {open, dataset:{marketDisclosure:'more-context'}, querySelector:()=>body};
  const page = {querySelector:()=>detail};
  const env = {ui:{page:'markets',open:{},priceSymbol:'VNQ'},data:{desk:{},read:{},cross:{},marketPrices:{},marketFills:{}},
    $:()=>page, selectedPrice:()=> 'VNQ',priceKey:()=> 'VNQ:1D:candles',
    E:{econSections:()=>({})},
    V:{marketsMoreContext:(desk,read,ui)=>{calls.push(['hydrate',ui.priceSymbol]);return '<section>secondary</section>';}},
    W:{restoreDisclosures:(root,state)=>calls.push(['restore', [...state.open]])}};
  runInNewContext(helpers+';this.hydrate=hydrateMarketContext;',env);
  return {calls,body,detail,env};
}

test('closed secondary context does not build HTML; opening builds once with the selected instrument', () => {
  const h=harness();
  assert.equal(h.env.hydrate(),false); assert.equal(h.body.innerHTML,''); assert.deepEqual(h.calls,[]);
  h.detail.open=true;
  assert.equal(h.env.hydrate(),true); assert.match(h.body.innerHTML,/secondary/);
  assert.deepEqual(h.calls,[['hydrate','VNQ']]);
  assert.equal(h.env.hydrate(),false); assert.equal(h.calls.length,1);
});

test('closed context retains nested choices until reopening, then hydrates before restoring them', () => {
  const h=harness();
  const saved={kind:'market',open:new Map([['more-context',false],['standout:NVDA',true]]),focus:'standout:NVDA'};
  h.env.hydrate([saved]);
  assert.equal(h.body.innerHTML,''); assert.equal(h.detail.pendingContextDisclosures.open.get('standout:NVDA'),true);
  saved.open.set('standout:NVDA',false);
  assert.equal(h.detail.pendingContextDisclosures.open.get('standout:NVDA'),true,'deferred state is its own snapshot');
  h.detail.open=true; h.env.hydrate();
  assert.deepEqual(h.calls.map(x=>x[0]),['hydrate','restore']);
  assert.equal(h.detail.pendingContextDisclosures,undefined);
});

test('history can restore an open context even when the previous view had it closed', () => {
  const h=harness();
  h.env.hydrate([{kind:'market',open:new Map([['more-context',true],['rates',true]])}]);
  assert.equal(h.detail.open,true); assert.equal(h.env.ui.moreContext,true);
  assert.deepEqual(h.calls.map(x=>x[0]),['hydrate','restore']);
});

test('a refresh captures deferred nested choices without replacing a newer visible choice', () => {
  const capture=source.slice(source.indexOf('function capturePageDisclosure('),source.indexOf('// Build secondary Markets'));
  const detail={pendingContextDisclosures:{open:new Map([['rates',true],['sectors',false]])}};
  const env={document:{activeElement:null},$:()=>({querySelector:selector=>selector==='.market-more-context'?detail:null}),
    W:{captureDisclosures:()=>({kind:'market',open:new Map([['more-context',false],['rates',false]])})}};
  runInNewContext(capture+';this.state=capturePageDisclosure("market");',env);
  assert.equal(env.state.open.get('rates'),false); assert.equal(env.state.open.get('sectors'),false);
});

test('price requests stay dormant while the secondary price chart is absent', async () => {
  const body=source.slice(source.indexOf('async function loadMarketPrice()'),source.indexOf('async function equityOf('));
  let selected=0;
  const env={ui:{page:'markets'},document:{hidden:false},$:()=>({querySelector:()=>null}),selectedPrice:()=>{selected++;throw Error('not lazy');}};
  runInNewContext(body+';this.result=loadMarketPrice();',env); await env.result;
  assert.equal(selected,0);
});

test('first context open requests prices before a data-chart element can exist', async () => {
  const body=source.slice(source.indexOf('async function loadMarketPrice()'),source.indexOf('async function equityOf('));
  let requests=0, renders=0;
  const env={ui:{page:'markets',priceMode:'candles'},document:{hidden:false},data:{marketPrices:{}},
    $:()=>({querySelector:selector=>selector==='.market-more-context[open] #market-prices'?{}:null}),
    selectedPrice:()=> 'SPY',priceKey:()=> 'SPY:1D:candles',fixtureDetail:()=>null,
    M:{marketCandleRequest:()=>({symbol:'SPY',tf:'1Day',limit:63})},
    get:async()=>{requests++;return {symbol:'SPY',tf:'1Day',bars:[]};},render:()=>renders++};
  runInNewContext(body+';this.result=loadMarketPrice();',env); await env.result;
  assert.equal(requests,1); assert.equal(renders,1);
  assert.equal(env.data.marketPrices['SPY:1D:candles'].error,false);
});

test('instrument drawer works for an unheld sleeve ETF and keeps held-position context when present', () => {
  const body=source.slice(source.indexOf('function openMarketInstrument('),source.indexOf('// ---------------------------------------------------------------- events'));
  const calls=[];
  const env={parseSymbol,chartSymbol,data:{desk:{},pulse:{}},chartPositionKey:'alpaca|OLD',renderPositionContext:()=>calls.push('clear'),
    M:{allPositions:()=>[]},openChart:target=>calls.push(target),openPosition:key=>calls.push(key)};
  runInNewContext(body+';openMarketInstrument("VNQ");',env);
  assert.equal(env.chartPositionKey,null); assert.deepEqual(calls,['clear',{kind:'alpaca',symbol:'VNQ',cls:'us_equity'}]);
  calls.length=0; env.M.allPositions=()=>[{venue:'alpaca',symbol:'BTCUSD',cls:'crypto'}];
  runInNewContext(body+';openMarketInstrument("BTC");',env);
  assert.deepEqual(calls,['alpaca|BTCUSD']);
});

test('row and keyboard actions preserve a served crypto pair and open the basket as a disclosure', () => {
  const body=source.slice(source.indexOf('function openMarketRow('),source.indexOf('function openMarketInstrument('));
  const calls=[], basket={open:false};
  const env={openMarketInstrument:symbol=>calls.push(symbol),row:{dataset:{instrumentSymbol:'NEAR'},querySelector:selector=>selector==='[data-instrument-chart]'?{dataset:{instrumentChart:'NEAR/USD'}}:null}};
  runInNewContext(body+';openMarketRow(row);',env);
  assert.deepEqual(calls,['NEAR/USD']);
  env.row={querySelector:()=>basket};
  runInNewContext(body+';openMarketRow(row);',env);
  assert.equal(basket.open,true); assert.equal(calls.length,1);
});

test('native basket summary clicks never navigate to a fake instrument venue row', () => {
  const body=source.slice(source.indexOf('function onClick(e)'),source.indexOf('function tick()'));
  const row={dataset:{id:'instrument:crypto-basket'}}, summary={closest:selector=>{
    if (selector==='tr.row[data-id]') return row;
    if (selector.split(',').map(x=>x.trim()).some(x=>x==='summary'||x==='details')) return summary;
    return null;
  }};
  let toggles=0;
  const env={sessionAccess:{ended:false},e:{target:summary,preventDefault:()=>{throw Error('native disclosure intercepted');}},
    $:()=>({open:false,contains:()=>true}),toggle:()=>toggles++};
  runInNewContext(body+';onClick(e);',env);
  assert.equal(toggles,0);
});

test('an unheld instrument has no stale or invented position context after a refresh', () => {
  const body=source.slice(source.indexOf('function renderPositionContext()'),source.indexOf('function openPosition('));
  const host={innerHTML:'old held position',hidden:false};
  runInNewContext(body+';renderPositionContext();',{chartPositionKey:null,$:()=>host});
  assert.equal(host.innerHTML,''); assert.equal(host.hidden,true);
});
