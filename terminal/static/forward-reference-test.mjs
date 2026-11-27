// BENCH311 production-shaped contract. All records below are synthetic; no account/provider reads.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as DV from './desk-view.js';
import * as W from './workspace.js';

const summary = () => ({schema:1,label:'context, not a gate',basis_check:'unverified',
  epoch:{inception:'2026-10-05T13:20:00Z',config_hash:'config-v1'},
  declared:{symbol:'SPY',file:'lab/experiments/etf-sma-trend.toml',file_sha256:'declaration-hash'},
  reference:{provider:'alpaca',feed:'sip',quote_currency:'USD',basis:'price return',adjustment:'split',cost_basis:'gross, no trading costs',read_at:'2026-10-09T07:00:00Z',retrieved_at:'2026-10-09T06:59:00Z',through:'2026-10-08',source_last:'2026-10-08'},
  fill:{state:'partial',reason:'expired orders; inception anchor unavailable',basis:'modelled',basis_reason:'seeded holdings; estimated fees',start:'2026-10-06',end:'2026-10-08',sleeve_return:.01960784,reference_return:.01980198,difference_pp:null,matched:3,expected:4,gaps:1,inception_covered:false,maturity:'early'},
  model:{state:'partial',reason:'sleeve mark adjustment basis unverified',basis:'modelled',basis_reason:'model target holdings',start:'2026-10-05',end:'2026-10-08',sleeve_return:.036,reference_return:.03,difference_pp:null,matched:4,expected:4,gaps:0,inception_covered:true,maturity:'early'},
  secondary:{provider:'yahoo',feed:'chart',quote_currency:'USD',basis:'adjusted total-return proxy',adjustment:'split and dividend',cost_basis:'gross, no trading costs',return:.02176063,cache_sha256:'frame-fingerprint',file_sha256:'bytes-fingerprint',receipt:'receipt-id',receipt_status:'receipt_rotated',provenance_reason:'only matching index entry remains'},
  fill_minus_model_pp:null,meta:{as_of:'2026-10-08T00:00:00Z',source:'valuations.jsonl + declared reference',env:'paper',basis:'modelled',status:'ok'},job:{status:'current',ok_at:'2026-10-09T07:00:00Z'}});
const sleeve = (s=summary(), id='etf-sma-trend') => ({id,name:id,venues:[{id:'alpaca',role:'execute'}],state:'PASS',gate:[],forward:{unit:'return',basis:'model',n:4},forward_benchmark:s});
const detail = a => ({kind:'forward_benchmark',sleeve:a.id,summary:structuredClone(a.forward_benchmark),series:{columns:['date','session','fill_nav','model_nav','reference_close','status','capital_flow'],rows:[['2026-10-05','us',null,1,100,'unavailable',0],['2026-10-08','us',1.04,1.036,103,'reconciled',null]],undated_records:1,truncated:false}});
const entry = a => ({version:M.forwardReferenceVersion(a.forward_benchmark),status:'loaded',detail:detail(a)});
const plain = html => html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ');
const pending = () => {let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};

test('each recorded leg keeps its own exact anchors and evidence; reference returns are neutral context', () => {
  const a=sleeve(),html=V.forwardReferenceHtml(a,entry(a)),text=plain(html);
  assert.match(text,/Recorded fill return Return \+1\.96% · modelled · seeded holdings; estimated fees Reference SPY \+1\.98% · same-date reference context Anchors 2026-10-06 → 2026-10-08/);
  assert.match(text,/Recorded model return Return \+3\.60%.*Reference SPY \+3\.00%.*Anchors 2026-10-05 → 2026-10-08/);
  assert.match(text,/3 \/ 4 sessions · 1 gaps · inception not covered/);
  assert.match(text,/Additional reference context Return SPY \+2\.18% · fill anchors 2026-10-06 → 2026-10-08/);
  for (const phrase of ['basis unverified','dividends are not credited','ex-date drops','early','expired orders','split and dividend','gross, no trading costs','receipt_rotated','only matching index entry remains','frame-fingerprint / bytes-fingerprint','declaration-hash','config-v1','undated 1','full retained epoch']) assert.ok(text.includes(phrase),phrase);
  assert.doesNotMatch(html,/class="(?:up|down|pos|neg|st-pass)"|outperform|underperform|difference_pp/);
  assert.match(html,/data-research-disclosure="reference:etf-sma-trend"/);
  assert.match(html,/<td>unavailable<\/td>/); // null fill NAV remains null, distinct from the zero capital flow
  assert.match(html,/<td>0<\/td>/);
});

test('future numeric comparison and verified labels do not enable a new comparison contract', () => {
  const a=sleeve(); a.forward_benchmark.basis_check='verified';a.forward_benchmark.fill.difference_pp=9876.54;a.forward_benchmark.fill_minus_model_pp=5432.1;
  const html=V.forwardReferenceHtml(a,entry(a));
  assert.match(html,/Strategy mark basis unverified/);assert.doesNotMatch(html,/9876|5432|outperform|underperform/);
});

test('failed, unrun, stale, missing and unknown source states suppress even erroneously retained numbers', () => {
  for (const [job,meta,label] of [['failed','ok','failed'],[null,'missing','unrun'],['current','stale','stale'],['current','missing','missing'],['current','failed','failed'],['mystery','ok','unknown'],['current',undefined,'unknown']]) {
    const a=sleeve();a.forward_benchmark.job.status=job;a.forward_benchmark.meta.status=meta;
    const html=V.forwardReferenceHtml(a,entry(a));
    assert.match(html,new RegExp(`Reference context · ${label} · basis unverified`));
    assert.doesNotMatch(html,/\+1\.96%|\+3\.60%|\+2\.18%|<td>1\.04<\/td>/);
    assert.match(html,/Dated records unavailable/);
  }
  const missing=sleeve(null);assert.match(V.forwardReferenceHtml(missing),/unavailable · basis unverified/);
  assert.match(V.forwardReferenceHtml(sleeve(),entry(sleeve()),{readFailed:true}),/read failed · basis unverified/);
  assert.doesNotMatch(V.forwardReferenceHtml(sleeve(),entry(sleeve()),{readFailed:true}),/\+1\.96%/);
});

test('restored and ended evidence is explicit, maturity neutral, missing returns never become zero', () => {
  const a=sleeve();a.forward_benchmark.job.status='restored';a.forward_benchmark.fill.state='ended';a.forward_benchmark.fill.reason='killed';a.forward_benchmark.fill.sleeve_return=null;a.forward_benchmark.model.sleeve_return=0;
  const text=plain(V.forwardReferenceHtml(a,entry(a)));
  assert.match(text,/Reference context · restored · basis unverified/);
  assert.match(text,/Recorded fill return Return unavailable/);assert.match(text,/Coverage ended/);
  assert.match(text,/Recorded model return Return (?:\+)?0\.00%/);
  a.forward_benchmark.secondary.error='cache unreadable';
  assert.match(plain(V.forwardReferenceHtml(a,entry(a))),/Additional reference context Return SPY unavailable/);
});

test('reference failure is separate from existing six forward facts and chart; non-sleeves are excluded', () => {
  const a=sleeve();a.forward_benchmark.job.status='failed';a.forward_fill={status:'reconciled',pnl:.123,pnl_at:'2026-10-08',n:3,available_n:3,series:[['2026-10-06',0],['2026-10-07',.1],['2026-10-08',.123]],model_nav:[]};a.forward.series=[['2026-10-06',0],['2026-10-07',.1],['2026-10-08',.15]];
  const facts=V.forwardRecordFacts(a),html=V.researchWorkspacePage({alphas:[a],accounts:{}},null,{open:M.sleeveKey(a.id),venue:'all',state:'all',stage:'all'});
  assert.equal((facts.match(/<dt>/g)||[]).length,6);assert.match(html,/\+12\.30%/);assert.match(html,/data-chart="alpha"/);assert.match(html,/Reference context · failed/);
  assert.equal(V.forwardReferenceHtml({...a,id:'ai-ideas',family:'ai'}),'');assert.equal(V.forwardReferenceHtml({...a,venues:[{id:'kalshi',role:'execute'}]}),'');
  const experiment=V.researchWorkspacePage({alphas:[a],accounts:{}},null,{open:a.id,venue:'all',state:'all',stage:'all'});
  assert.doesNotMatch(experiment,/data-forward-reference=/);
});

test('the Desk reference link is a typed status-only sibling of the collapse button', () => {
  const a=sleeve(),row={id:'p',key:'alpaca|SPY',symbol:'SPY',name:'SPY',venue:'alpaca',value:100,qty:1,owners:[a.id]};
  const group={id:'grp-trend',title:a.id,label:'ETF trend',rows:[row],money:a,venue:null};
  const html=DV.blotterPanel({rows:[row],groups:[group]},[group],{group:'strategy',desk:{alphas:[a],accounts:{alpaca_strategy:{status:'current'}}}});
  assert.match(html,/<\/button><a class="desk-reference-link" data-req href="#research\/sleeve%3Aetf-sma-trend"[^>]*>Reference · partial<\/a>/);
  const link=html.match(/<a class="desk-reference-link".*?<\/a>/)[0];assert.doesNotMatch(plain(link),/%|[0-9]\.[0-9]/);assert.doesNotMatch(link,/data-desk-group/);
});

test('reader loads the dedicated endpoint once per active publication and reuses completed caches only', async () => {
  const calls=[],a=sleeve(),reader=M.createForwardReferenceReader(async path=>{calls.push(path);return detail(a);});
  assert.equal(await reader.load(a),false);assert.equal(calls.length,0);
  reader.select(a);assert.equal(await reader.load(a),true);assert.equal(await reader.load(a),false);
  reader.select(null);reader.select(a);assert.equal(await reader.load(a),false);
  assert.deepEqual(calls,['/api/detail?kind=forward_benchmark&name=etf-sma-trend']);
  assert.equal(reader.entries[M.sleeveKey(a.id)].status,'loaded');assert.equal(reader.entries[a.id],undefined);
});

test('late identity, epoch and source-state responses cannot replace the newly selected context', async () => {
  for(const change of ['identity','epoch','failure']) {
    const first=pending(),second=pending(),a=sleeve();let n=0;
    const reader=M.createForwardReferenceReader(()=>[first,second][n++].promise);
    reader.select(a);const old=reader.load(a);const b=structuredClone(a);
    if(change==='identity')b.id='other';if(change==='epoch')b.forward_benchmark.epoch.config_hash='v2';if(change==='failure')b.forward_benchmark.job.status='failed';
    reader.select(b);const fresh=reader.load(b);first.resolve(detail(a));assert.equal(await old,false);
    assert.equal(reader.entries[M.sleeveKey(b.id)].status,'loading');second.resolve(detail(b));assert.equal(await fresh,true);
    assert.equal(reader.entries[M.sleeveKey(b.id)].detail.sleeve,b.id);
  }
});

test('late responses after leaving are discarded and a later return issues its own read', async () => {
  const q=pending(),a=sleeve(),reader=M.createForwardReferenceReader(()=>q.promise);
  reader.select(a);const result=reader.load(a);reader.select(null);q.resolve(detail(a));assert.equal(await result,false);assert.equal(reader.entries[M.sleeveKey(a.id)],undefined);
});

test('mismatched detail identity/epoch fails explicitly; retry succeeds without an automatic loop', async () => {
  for(const mismatch of ['kind','sleeve','epoch','shape']) {
    const a=sleeve(),bad=detail(a);if(mismatch==='kind')bad.kind='experiment';if(mismatch==='sleeve')bad.sleeve='other';if(mismatch==='epoch')bad.summary.epoch.config_hash='old';if(mismatch==='shape')bad.series={};
    let n=0;const reader=M.createForwardReferenceReader(async()=>n++ ? detail(a) : bad);reader.select(a);
    assert.equal(await reader.load(a),true);assert.equal(reader.entries[M.sleeveKey(a.id)].status,'failed');
    assert.match(V.forwardReferenceHtml(a,reader.entries[M.sleeveKey(a.id)]),/Reference context · dated read failed/);
    assert.match(V.forwardReferenceHtml(a,reader.entries[M.sleeveKey(a.id)]),/<button type="button" class="btn btn-secondary btn-sm" id="forward-reference-retry" data-forward-reference-retry>/);
    assert.equal(await reader.load(a),false);assert.equal(n,1);assert.equal(await reader.load(a,true),true);assert.equal(n,2);
    assert.equal(reader.entries[M.sleeveKey(a.id)].status,'loaded');
  }
});

test('JSON key order does not create a false new publication; old publication rows never render', () => {
  const a=sleeve(),ordered=Object.fromEntries(Object.entries(a.forward_benchmark).reverse());
  assert.equal(M.forwardReferenceVersion(ordered),M.forwardReferenceVersion(a.forward_benchmark));
  const cached=entry(a);a.forward_benchmark.epoch.config_hash='next';
  assert.doesNotMatch(V.forwardReferenceHtml(a,cached),/<td>1\.04<\/td>/);
});

test('shell dispatch is lazy, retry explicit, and existing research disclosure persistence keeps focus', async () => {
  const source=readFileSync(new URL('./v2.js',import.meta.url),'utf8');
  const block=source.slice(source.indexOf('function activeForwardReference()'),source.indexOf('// ---------------------------------------------------------------- render'));
  const a=sleeve(),q=pending();let calls=0,renders=0,open=false;
  const reader=M.createForwardReferenceReader(()=>{calls++;return q.promise;});
  const env={M,ui:{page:'research',open:{research:M.sleeveKey(a.id)}},data:{desk:{alphas:[a]}},forwardReferenceReader:reader,$:()=>({querySelector:()=>open?{}:null}),render:()=>renders++,sessionAccess:{ended:false}};
  runInNewContext(block+'\nloadForwardReference();',env);assert.equal(calls,0);
  open=true;runInNewContext('loadForwardReference();loadForwardReference();',env);assert.equal(calls,1);assert.equal(renders,1);
  q.resolve(detail(a));await new Promise(resolve=>setImmediate(resolve));assert.equal(renders,2);
  env.ui.open.research=a.id;runInNewContext('loadForwardReference();',env);assert.equal(calls,1); // experiment route never requests sleeve data
  const make=()=>{const node={dataset:{researchDisclosure:`reference:${a.id}`},open:true};node.summary={focus(){node.focused=true;}};node.querySelector=()=>node.summary;return node;};
  const first=make(),saved=W.captureDisclosures({querySelectorAll:()=>[first]},first.summary,'research'),replacement=make();replacement.open=false;
  W.restoreDisclosures({querySelectorAll:()=>[replacement]},saved);assert.equal(replacement.open,true);assert.equal(replacement.focused,true);
});
