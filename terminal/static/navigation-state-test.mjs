import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
// Pure helper block lives in the already-served shell; no new runtime module/allowlist or browser boot.
const source = readFileSync(new URL('./v2.js', import.meta.url), 'utf8');
const block = source.split('// BEGIN navigation-state helpers')[1].split('// END navigation-state helpers.')[0];
const helpers = new Function(block.slice(block.indexOf('\n')) + '\nreturn {navigationEntry,navigationSnapshot,navigationView,navigationRouteHref,navigationWaiting};')();
const {navigationEntry,navigationSnapshot,navigationView,navigationRouteHref,navigationWaiting} = helpers;

test('each history entry retains its own filters, detail selection and disclosure state', () => {
  const view={page:'markets',id:null,stockFilter:'up',stockSort:'volume',priceSymbol:'TLT',open:{markets:null},sel:{markets:'BTC'},venue:'alpaca'};
  const disclosures=[{kind:'market',open:new Map([['gauge:stocks',true]]),focus:'gauge:stocks'}];
  const snapshot=navigationSnapshot(view,713,disclosures,{href:'#alpha/trend'});
  view.stockFilter='all'; view.open.markets='ETH'; disclosures[0].open.set('gauge:stocks',false);
  const back=navigationView(snapshot,'markets');
  assert.equal(back.stockFilter,'up'); assert.equal(back.stockSort,'volume'); assert.equal(back.priceSymbol,'TLT');
  assert.equal(back.open.markets,null); assert.equal(snapshot.scroll,713);
  assert.equal(snapshot.disclosures[0].open.get('gauge:stocks'),true);
  back.open.markets='SOL'; assert.equal(snapshot.view.open.markets,null);
});

test('Markets Alpha Research round-trip snapshots do not leak a destination filter into a source', () => {
  const entries=[['#markets',{page:'markets',stockFilter:'unusual',stockSort:'move'},940],['#alpha/trend',{page:'alpha',venue:'alpaca',state:'pass',open:{alpha:'trend'}},260],['#research/experiment',{page:'research',stage:'holdout',open:{research:'experiment'}},120]].map(([hash,view,scroll],i) => ({deskNavigation:{version:1,key:String(i),hash,previous:i?{hash:'#markets',key:'0'}:null,snapshot:navigationSnapshot(view,scroll)}}));
  const alpha=navigationEntry(entries[1],'#alpha/trend');
  assert.equal(navigationView(alpha.snapshot,'alpha').venue,'alpaca'); assert.equal(alpha.snapshot.scroll,260);
  const markets=navigationEntry(entries[0],'#markets');
  assert.equal(navigationView(markets.snapshot,'markets').stockFilter,'unusual'); assert.equal(markets.snapshot.scroll,940);
  assert.equal(navigationView(markets.snapshot,'research'),null);
});

test('unmanaged deep links and mismatched browser state use route fallback, not a foreign snapshot', () => {
  assert.equal(navigationEntry(null,'#research/x'),null);
  assert.equal(navigationEntry({deskNavigation:{version:1,key:'a',hash:'#markets'}},'#research/x'),null);
  assert.equal(navigationView(null,'research'),null);
  assert.equal(navigationSnapshot({page:'desk'},NaN).scroll,0);
});


test('only registered app routes are intercepted; native skip and citation targets stay native', () => {
  const pages=[{id:'markets'},{id:'alpha'},{id:'research'}];
  assert.equal(navigationRouteHref('#markets',pages,{}),true);
  assert.equal(navigationRouteHref('#alpha/trend',pages,{}),true);
  assert.equal(navigationRouteHref('#page',pages,{}),false);
  assert.equal(navigationRouteHref('#citation-7',pages,{}),false);
  assert.equal(navigationRouteHref('https://example.test/#markets',pages,{}),false);
});

test('actual router restores a saved Back entry without resetting filters or scrolling to a deep-link target', async () => {
  const {runInNewContext} = await import('node:vm');
  const routeSource=source.slice(source.indexOf('function route() {'),source.indexOf('\nfunction feeds()'));
  const saved=navigationSnapshot({page:'markets',id:null,stockFilter:'unusual',stockSort:'volume',open:{markets:null},sel:{markets:'BTC'},cursor:{}},684);
  let reveals=0, renders=0;
  const scrolls=[];
  const env={sessionAccess:{ended:false},navigationEntry,navigationView,navigationHash:null,navigationRestore:null,navigationCurrentKey:null,navigationKey:()=> 'new-entry',
    history:{state:{deskNavigation:{version:1,key:'markets-entry',hash:'#markets',snapshot:saved}},replaceState(next){this.state=next;}},
    location:{hash:'#markets',href:'https://desk.test/#markets'},ui:{page:'research',id:'exp',stockFilter:'all',stockSort:'name',open:{research:'exp'},sel:{},cursor:{}},
    W:{parseRoute:hash=>({page:hash.slice(1).split('/')[0],id:hash.split('/')[1]||null}),parseEvidenceRoute:()=>null,revealFilters:()=>{reveals++;return {stockFilter:'all'};},isSectionTarget:()=>false},
    M:{LEGACY_PAGES:{},legacyRedirect:()=>null,viewOf:id=>({id,title:id}),PAGES:[{id:'markets',title:'Markets'},{id:'research',title:'Research'}]},
    $:()=>({hidden:true}),document:{body:{classList:{contains:()=>false}}},window:{scrollTo:(...args)=>scrolls.push(args)},
    fixtureDetail:()=>false,feeds:()=>{},onOpen:()=>{},render:()=>{renders++;},rememberNavigation:()=>{},pendingTarget:null};
  runInNewContext(routeSource+'\nroute();',env);
  assert.equal(env.ui.page,'markets'); assert.equal(env.ui.stockFilter,'unusual'); assert.equal(env.ui.stockSort,'volume');
  assert.equal(env.pendingTarget,null); assert.equal(env.navigationRestore.scroll,684);
  assert.equal(reveals,0); assert.equal(renders,1); assert.equal(scrolls.length,0);
  // An unmanaged direct link still reveals its actual row rather than applying a different page's snapshot.
  env.location.hash='#research/exp'; env.history.state=null;
  runInNewContext(routeSource+'\nroute();',env);
  assert.equal(env.ui.page,'research'); assert.equal(env.ui.open.research,'exp'); assert.equal(env.pendingTarget,'exp');
  assert.equal(reveals,1); assert.equal(scrolls.length,1);
});


test('page composition passes the active disclosure controls into Markets', () => {
  const start=source.indexOf('function pageBody('), end=source.indexOf('\nfunction sourcePlaceholder',start);
  const options=source.slice(source.indexOf('function marketViewOptions('),source.indexOf('function hydrateMarketContext('));
  const render=new Function('ui','V','data','selectedPrice','priceKey','E', options+source.slice(start,end)+';return pageBody({},null);');
  const state={page:'markets',open:{markets:null},moreContext:true};
  const received=render(state,{marketsPage:(_desk,_read,view)=>view},{read:{},marketPrices:{},marketFills:{}},()=> 'SPY',()=> 'key',{econSections:()=>({grid:'econ'})});
  assert.equal(received.moreContext,true);
  assert.equal(received.econ.grid,'econ');  // the economy sections ride along (Economy joined Markets)
});


test('return control layout settles before restoring the saved scroll position', () => {
  const render=source.slice(source.indexOf('function render()'),source.indexOf('function renderWorkspace()'));
  assert.ok(render.indexOf('navigationButton();') < render.indexOf('restoreNavigationContext();'));
});


test('broker collapse state survives navigation snapshots independently of later changes', () => {
  const view = {page:'desk', dgroup:'venue', deskCollapsed:{'venue:grp-alpaca':true}, deskSort:{key:'pnl',dir:'asc'}};
  const saved = navigationSnapshot(view,480);
  view.deskCollapsed['venue:grp-alpaca'] = false;
  const restored = navigationView(saved,'desk');
  assert.equal(restored.deskCollapsed['venue:grp-alpaca'],true);
  assert.deepEqual(restored.deskSort,{key:'pnl',dir:'asc'});
  assert.equal(saved.scroll,480);
});


test('saved Alpha history migrates into Research without losing selection, filters, scroll or disclosures', () => {
  const view = {page:'alpha', id:'etf-sma-trend', venue:'alpaca', state:'PASS', stage:'fail', open:{alpha:'etf-sma-trend', research:'another-experiment'},
    sel:{alpha:'etf-sma-trend'}, cursor:{alpha:'etf-sma-trend'}};
  const snap = navigationSnapshot(view,517,[{kind:'guide',open:new Map([['purpose',true]]),focus:'purpose'}],{href:'#desk/SPY'});
  const migrated = navigationView(snap,'research');
  assert.equal(migrated.page,'research'); assert.equal(migrated.id,'sleeve:etf-sma-trend');
  assert.equal(migrated.open.research,'sleeve:etf-sma-trend'); assert.equal(migrated.sel.research,'sleeve:etf-sma-trend');
  assert.equal(migrated.cursor.research,'sleeve:etf-sma-trend'); assert.equal(migrated.venue,'alpaca');
  assert.equal(migrated.state,'PASS'); assert.equal(migrated.stage,'fail');
  assert.equal(snap.scroll,517); assert.equal(snap.disclosures[0].open.get('purpose'),true);
  assert.equal(snap.view.page,'alpha'); assert.equal(snap.view.open.research,'another-experiment');
});


test('loaded Research settles after a definitive Desk failure and releases actual Back/Forward restoration', async () => {
  const {runInNewContext} = await import('node:vm');
  const records = {desk:null,research:{leaderboard:{experiments:[]}}}, failed = {desk:{failedAt:'2026-10-05T10:00:00Z'}};
  const busy = navigationWaiting('research',records,failed,new Set(['fills']));
  assert.equal(busy,false,'failed Desk is settled; unrelated fills do not delay Research');
  assert.equal(navigationWaiting('research',records,{},new Set()),true,'first Desk attempt is still unresolved');
  assert.equal(navigationWaiting('research',records,failed,new Set(['desk'])),true,'an active retry may affect this layout');
  assert.equal(navigationWaiting('research',{desk:{},research:null},{research:{failedAt:failed.desk.failedAt}},new Set()),false);
  const body=source.slice(source.indexOf('function restoreNavigationContext() {'),source.indexOf('function navigateHistory('));
  const scrolls=[], remembered=[];
  const env={navigationRestore:{scroll:713,disclosures:[],focus:null},navigationFocus:null,
    restorePageDisclosures:()=>{},$:(id)=>({getAttribute:()=>String(busy)}),
    window:{scrollTo:(...args)=>scrolls.push(args)},document:{activeElement:{id:'page'}},
    pending:new Set(['fills']),rememberNavigation:(target)=>remembered.push(target)};
  runInNewContext(body+';restoreNavigationContext();',env);
  assert.deepEqual(scrolls,[[0,713]]);
  assert.equal(env.navigationRestore,null); assert.equal(env.navigationFocus,null);
  assert.equal(remembered.length,1,'the settled entry can resume saving navigation');
  runInNewContext(body+';restoreNavigationContext();',env);
  assert.equal(scrolls.length,1,'later refreshes cannot snap back to the saved scroll');
  assert.equal(failed.desk.failedAt,'2026-10-05T10:00:00Z','readiness must not clear the source error');
});


test('explicit section and row targets open all ancestor disclosures before scrolling', async () => {
  const {runInNewContext}=await import('node:vm');
  const body=source.slice(source.indexOf('function openTargetAncestors('),source.indexOf('// An expanded row or group header'));
  const page={contains:()=>true,querySelector:()=>target};
  const outer={tagName:'DETAILS',open:false,parentElement:page},inner={tagName:'DETAILS',open:false,parentElement:outer};
  const actions=[];
  const target={parentElement:inner,tabIndex:0,focus:()=>{assert.equal(outer.open,true);assert.equal(inner.open,true);actions.push('focus');},
    scrollIntoView:()=>{assert.equal(outer.open,true);assert.equal(inner.open,true);actions.push('scroll');},classList:{remove:()=>{},add:()=>{}},offsetWidth:10};
  const revealed=[];
  const opened=[];
  const W=await import('./workspace.js');
  const env={$:()=>page,document:{getElementById:()=>target},revealMarketContext:id=>revealed.push(id),pendingTarget:'target',CSS:{escape:value=>value},
    W,ui:{page:'research'},openPosition:key=>opened.push(key)};
  runInNewContext(body+';revealTarget();',env);
  assert.deepEqual(actions,['scroll']);assert.equal(env.pendingTarget,null);
  assert.deepEqual(revealed,['target']);
  assert.deepEqual(opened,[],'a non-Desk target only scrolls');
});

test('a Desk deep link to a held position opens its drawer after scrolling to the row (owner, 2026-11-09)', async () => {
  // #desk/SPY (the position href, the command bar's ticker result, a bookmark, Back) used to scroll to the row only,
  // so the Desk seemed to open itself again instead of the asset.
  const {runInNewContext}=await import('node:vm');
  const W=await import('./workspace.js');
  const body=source.slice(source.indexOf('function openTargetAncestors('),source.indexOf('// An expanded row or group header'));
  const page={contains:()=>true};
  const row=(pos)=>({parentElement:page,dataset:pos?{pos,id:'SPY'}:{id:'SPY'},scrollIntoView:()=>{},classList:{add:()=>{}}});
  for (const [dataset,want] of [['alpaca|SPY',['alpaca|SPY']],[null,[]]]) {
    const target=row(dataset),opened=[];
    page.querySelector=()=>target;
    const env={$:()=>page,document:{getElementById:()=>null},revealMarketContext:()=>{},pendingTarget:'SPY',CSS:{escape:v=>v},
      W,ui:{page:'desk'},openPosition:key=>opened.push(key)};
    runInNewContext(body+';revealTarget();',env);
    assert.deepEqual(opened,want,dataset?'a chartable held row opens its drawer':'a row without a chart stays a scroll target');
  }
});

test('Execution render and Back restore disclosures, focused summary, lookup draft and caret', async () => {
  const {runInNewContext} = await import('node:vm');
  const W = await import('./workspace.js');
  const helpers = source.slice(source.indexOf('function capturePageDisclosure('),source.indexOf('function restoreNavigationContext()'));
  const render = source.slice(source.indexOf('function render() {'),source.indexOf('function renderWorkspace()'));
  const lookup = source.slice(source.indexOf('function readEvidenceLookupDraft()'),source.indexOf('function boot()'));
  const restore = source.slice(source.indexOf('function restoreNavigationContext() {'),source.indexOf('function navigateHistory('));
  const doc = {activeElement:null,querySelectorAll:()=>[]};
  let nodes, form, fields, message;
  function rebuild() {
    nodes = ['plan-rationale','decision-evidence','served-orders'].map(key => {
      const summary = {focus:()=>{doc.activeElement=summary;}};
      return {dataset:{executionDisclosure:key},open:false,querySelector:()=>summary,summary};
    });
    fields = Object.fromEntries(['id','kind','inspect'].map(name => {
      const field = {value:name==='kind'?'order':'',selectionStart:0,selectionEnd:0,selectionDirection:'none',
        focus:()=>{doc.activeElement=field;},setSelectionRange(start,end,direction){Object.assign(this,{selectionStart:start,selectionEnd:end,selectionDirection:direction});}};
      return [name,field];
    }));
    message={textContent:''};
    form={elements:{namedItem:name=>fields[name]},querySelector:()=>message};
  }
  rebuild();
  const page = {querySelector:()=>null,querySelectorAll:selector=>selector==='details[data-execution-disclosure]'?nodes:[],
    set innerHTML(value){rebuild();},setAttribute:()=>{},getAttribute:()=> 'false'};
  doc.getElementById = id => id==='page'?page:id==='evidence-lookup'?form:null;
  const noop=()=>{},scrolls=[];
  const ui={page:'execution',id:null,open:{execution:null}};
  const env={refreshMarketContext:()=>{},W,ui,data:{desk:{}},document:doc,$:id=>id==='page'?page:{hidden:true},window:{scrollY:520,scrollTo:(...args)=>scrolls.push(args)},
    sessionAccess:{ended:false},location:{hash:'#execution'},signInHref:()=>'/login',renderHeader:noop,
    renderedDisclosureKey:W.disclosureContext(ui).key,renderedGuidePage:'execution',C:{destroyCharts:noop},pageHtml:()=> 'fresh page',
    navigationWaiting:()=>false,failures:{},lastOk:{},pending:new Set(),fitSpans:noop,applySelection:noop,mountCharts:noop,loadMarketPrice:noop,loadMarketPanel:noop,renderWorkspace:noop,
    chartIsOpen:()=>false,revealTarget:noop,navigationButton:noop,restoreNavigationContext:noop,rememberNavigation:noop,forwardReferenceReader:{select:noop},activeForwardReference:()=>null,loadForwardReference:noop,M:{tabFor:()=>({tab:'trades',segment:'today'})},moveTabPill:noop,renderedView:null,Motion:{mountSegments:noop,tickNumbers:noop,pageEnter:noop}};
  nodes[0].open=nodes[1].open=true;
  Object.assign(fields.id,{value:'dt-in-progress',selectionStart:3,selectionEnd:7,selectionDirection:'backward'});
  fields.kind.value='decision';message.textContent='keep validation';fields.id.focus();
  runInNewContext(helpers+lookup+render+';render();',env);
  assert.deepEqual(nodes.map(n=>n.open),[true,true,false]);
  assert.equal(fields.id.value,'dt-in-progress');assert.equal(fields.kind.value,'decision');
  assert.equal(message.textContent,'keep validation');assert.equal(doc.activeElement,fields.id);
  assert.deepEqual([fields.id.selectionStart,fields.id.selectionEnd,fields.id.selectionDirection],[3,7,'backward']);
  assert.deepEqual(scrolls,[[0,520]]);
  // A row selection does not reset page-level choices; summary focus is restored by its stable key.
  ui.open.execution='kalshi';nodes[0].summary.focus();env.render();
  assert.deepEqual(nodes.map(n=>n.open),[true,true,false]);assert.equal(doc.activeElement,nodes[0].summary);
  // A deliberately closed outer disclosure does not erase an open nested choice or reopen itself.
  nodes[1].open=false;nodes[2].open=true;env.render();
  assert.deepEqual(nodes.map(n=>n.open),[true,false,true]);
  nodes[1].open=true;fields.id.focus();
  const snapshot=navigationSnapshot(ui,520,[env.capturePageDisclosure('execution')],null,env.readEvidenceLookupDraft());
  fields.id.value='later draft';nodes[2].open=false;
  rebuild();
  env.navigationRestore=snapshot;env.navigationFocus=null;
  runInNewContext(restore+';restoreNavigationContext();',env);
  assert.deepEqual(nodes.map(n=>n.open),[true,true,true]);assert.equal(fields.id.value,'dt-in-progress');
  assert.equal(doc.activeElement,fields.id);assert.equal(fields.id.selectionStart,3);assert.equal(fields.id.selectionEnd,7);
  assert.equal(env.navigationRestore,null);
});

test('actual history capture includes Execution disclosures and an independent lookup draft', async () => {
  const {runInNewContext}=await import('node:vm');
  const capture=source.slice(source.indexOf('const navigationKinds ='),source.indexOf('function navigationButton()'));
  const draft={id:'dt-saved',kind:'decision',start:2,end:5,focused:'id'};
  const state={deskNavigation:{version:1,key:'execution-entry',hash:'#execution'}};
  const env={navigationEntry,navigationSnapshot,navigationHash:'#execution',navigationRestore:null,
    location:{hash:'#execution',href:'https://desk.test/#execution'},history:{state,replaceState(next){this.state=next;}},
    ui:{page:'execution'},window:{scrollY:760},document:{activeElement:null},
    capturePageDisclosure:kind=>({kind,open:new Map(kind==='execution'?[['decision-evidence',true],['served-orders',false]]:[]),focus:null}),
    readEvidenceLookupDraft:()=>draft};
  runInNewContext(capture+';rememberNavigation();',env);
  const saved=env.history.state.deskNavigation.snapshot;
  assert.equal(saved.disclosures.find(s=>s.kind==='execution').open.get('served-orders'),false);
  draft.id='changed';assert.equal(saved.lookup.id,'dt-saved');assert.equal(saved.lookup.start,2);assert.equal(saved.scroll,760);
});
