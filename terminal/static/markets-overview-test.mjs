import * as M from './v2-model.js';
import {parsePlanChange} from './analyst-view.js';
import {assetIdentity, assetIdentityInfo} from './asset-identities.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {failedSourcesLine, moverPair, marketsPage, marketNews, treasuryPanel, moodAgreement, marketRegimeCard, marketState, marketInstrumentPanel, marketRegularMovers, marketSectorRow, marketsMoreContext, systemPage} from './v2-views.js';

test('executed stops are final, while a legacy fill cannot donate sleeve price or future preview timing', () => {
  const leaning={asset:'ETH/USD',held_qty:0,held_basis:'journal',planned_qty:0,stopped:true,stop_status:'executed',stop_fill:{at:'2026-10-08T15:21:24Z',price:2486.07,qty:1.8878}};
  const d={alphas:[{id:'crypto-trend',leanings:[leaning]}],plan:{value:{crypto:{bar:{complete:false}}}},accounts:{alpaca_orders:[]}};
  let html=marketInstrumentPanel(d,{});
  assert.match(html,/stopped 18:21 IL @ 2,486 · re-entry needs a fresh signal/);
  assert.doesNotMatch(html,/date unavailable|\(provisional\)/);
  leaning.stop_fill=null;
  assert.match(marketInstrumentPanel(d,{}),/stopped \(executed\)/);
  delete leaning.stop_status;
  const stop={ref:'lab-stop-202610081521-crypto-trend-ETHUSD',symbol:'ETH/USD',status:'filled',filled_qty:1.8878,filled_avg_price:2486.07};
  d.accounts.alpaca_orders=[stop];
  html=marketInstrumentPanel(d,{});
  assert.match(html,/stopped \(executed\) · re-entry needs a fresh signal/);
  assert.doesNotMatch(html,/2,486|date unavailable|\(provisional\)/);
  for (const update of [{status:'accepted'},{symbol:'BTC/USD'},{ref:'probe-crypto-123-sell'},{filled_qty:0}]) {
    d.accounts.alpaca_orders=[{...stop,...update}];
    assert.match(marketInstrumentPanel(d,{}),/stop; date unavailable \(provisional\)/);
  }
  d.accounts.alpaca_orders=[stop];leaning.held_qty=2;
  assert.match(marketInstrumentPanel(d,{}),/stop; date unavailable/);
  leaning.held_qty=0;leaning.stop_status='preview';
  assert.match(marketInstrumentPanel(d,{}),/stop; date unavailable/);
});

test('#756: a stop marks only the sleeve its client id names; prefix-sharing sleeve ids never collide', () => {
  const full = (sleeve, sym='ETHUSD') => `lab-stop-20261008T1521Z-${sleeve}-${sym}`;
  assert.equal(M.stopRefOwner(full('crypto-trend'),'crypto-trend'),true);
  assert.equal(M.stopRefOwner(full('crypto-trend-basket'),'crypto-trend'),false);
  assert.equal(M.stopRefOwner(full('crypto-trend'),'crypto-trend-basket'),false);
  assert.equal(M.stopRefOwner(full('etf-sma-trend-volmanaged','SPY'),'etf-sma-trend'),false);
  assert.equal(M.stopRefOwner(full('etf-sma-trend','SPY'),'etf-sma-trend-volmanaged'),false);
  // Legacy truncated ids: only when no other known sleeve shares the 12-character prefix.
  const ids = ['crypto-trend','crypto-trend-basket','etf-sma-trend','etf-sma-trend-volmanaged','etf-tsmom-ls'];
  assert.equal(M.stopRefOwner('lab-stop-202610081521-crypto-trend-ETHUSD','crypto-trend',ids),false);
  assert.equal(M.stopRefOwner('lab-stop-202610081521-crypto-trend-ETHUSD','crypto-trend-basket',ids),false);
  assert.equal(M.stopRefOwner('lab-stop-202610081521-etf-sma-tren-SPY','etf-sma-trend',ids),false);
  assert.equal(M.stopRefOwner('lab-stop-202610081521-etf-tsmom-ls-SPY','etf-tsmom-ls',ids),true);
  assert.equal(M.stopRefOwner('lab-stop-202610081521-crypto-trend-ETHUSD','crypto-trend',['crypto-trend']),true);
  for (const ref of ['lab-2026-10-08-crypto-0010-ETHUSD','lab-stop-20261008-crypto-trend-ETHUSD',null]) assert.equal(M.stopRefOwner(ref,'crypto-trend',ids),false);

  // The panel: a basket stop fill on ETH never marks the BTC/ETH sleeve stopped (executed).
  const leaning = () => ({asset:'ETH/USD',held_qty:0,held_basis:'journal',planned_qty:0,stopped:true});
  const stop = ref => ({ref,symbol:'ETH/USD',status:'filled',filled_qty:1,filled_avg_price:2486.07});
  const d = {alphas:[{id:'crypto-trend',leanings:[leaning()]},{id:'crypto-trend-basket',leanings:[leaning()]}],
    plan:{value:{crypto:{bar:{complete:true}}}},accounts:{alpaca_orders:[stop(full('crypto-trend-basket'))]}};
  const owners = () => Object.fromEntries(M.marketInstruments(d,{},{foldCrypto:false}).find(r=>r.symbol === 'ETH').sleeves.map(s=>[s.id,s.legacyStopExecuted]));
  assert.deepEqual(owners(),{'crypto-trend':false,'crypto-trend-basket':true});
  d.accounts.alpaca_orders = [stop(full('crypto-trend'))];
  assert.deepEqual(owners(),{'crypto-trend':true,'crypto-trend-basket':false});
  d.accounts.alpaca_orders = [stop('lab-stop-202610081521-crypto-trend-ETHUSD')];  // ambiguous legacy id: neither
  assert.deepEqual(owners(),{'crypto-trend':false,'crypto-trend-basket':false});
});

test('crypto completed-close rule references require the correct momentum and SMA windows', () => {
  const d={plan:{value:{crypto:{bar:{complete:false},sleeves:{'crypto-trend':{explain:{'BTC/USD':{momentum:.281,lookback:112}}},
    'crypto-trend-basket':{explain:{'ETH/USD':{sma_window:50,distance_pct:-.03}}}}}}},alphas:[
    {id:'crypto-trend',leanings:[{asset:'BTC/USD',momentum:.281},{asset:'ETH/USD',momentum:.452}]},
    {id:'crypto-trend-basket',leanings:[{asset:'BTC/USD',distance_pct:.02},{asset:'ETH/USD',distance_pct:-.03}]}]};
  const r={today:{leanings:['BTC','ETH'].map(asset=>({asset,signals:{momentum_days:112,momentum_pct:29.2,sma_window:50,sma_distance_pct:3.74}}))}};
  const html=marketInstrumentPanel(d,r);
  assert.equal((html.match(/112-day momentum">mom \+29.2%/g)||[]).length,2);
  assert.equal((html.match(/50d \+3.7%/g)||[]).length,2);
  assert.match(html,/\+28.1% \/ \+2.0% · intraday · provisional/);
  for (const ref of r.today.leanings) {ref.signals.momentum_days=126;ref.signals.sma_window=150;}
  const wrong=marketInstrumentPanel(d,r);
  assert.match(wrong,/momentum">mom —/);assert.match(wrong,/SMA distance">50d —/);
  assert.doesNotMatch(wrong,/>mom \+29.2%|>50d \+3.7%/);
  // #730/#756: windows come from the served sleeve explain; without one the label says unknown and no reference is used.
  for (const ref of r.today.leanings) {ref.signals.momentum_days=112;ref.signals.sma_window=50;}
  delete d.plan.value.crypto.sleeves;
  const unknown=marketInstrumentPanel(d,r);
  assert.match(unknown,/>mom \(window unknown\) —/);assert.match(unknown,/>SMA \(window unknown\) —/);
  assert.doesNotMatch(unknown.match(/<tbody>[\s\S]*<\/tbody>/)[0],/112d|50d|\+29.2%|\+3.7%/);  // Sources & method keeps the reference's own days
});

test('#756: rule labels read the served window (a 200d SMA is never shown as 150d) and its reference must match it', () => {
  const d={plan:{value:{sleeves:{'etf-sma-trend':{explain:{SPY:{sma_window:200,distance_pct:.04}}},'etf-tsmom-ls':{explain:{SPY:{lookback:252,momentum:.12}}}}}},
    alphas:[{id:'etf-sma-trend',leanings:[{asset:'SPY',distance_pct:.04}]},{id:'etf-tsmom-ls',leanings:[{asset:'SPY',momentum:.12}]}]};
  const read=sma=>({today:{leanings:[{asset:'SPY',signals:{sma_window:sma,sma_distance_pct:4.1,momentum_days:252,momentum_pct:12.3}}]}});
  const html=marketInstrumentPanel(d,read(200));
  assert.match(html,/>200d \+4.1%/); assert.match(html,/252-day momentum">mom \+12.3%/); assert.doesNotMatch(html,/150d/);
  assert.match(marketInstrumentPanel(d,read(150)),/>200d \+4.0%/);  // a 150d reference is not this sleeve's: its own preview
  assert.deepEqual(M.sleeveRuleWindow(d,'etf-sma-trend','QQQ'),{kind:'sma',window:200});  // one window per sleeve
  assert.deepEqual(M.sleeveRuleWindow({},'etf-sma-trend','SPY'),{kind:'sma',window:null});
  assert.deepEqual(M.sleeveRuleWindow({},'crypto-trend','BTC/USD'),{kind:'momentum',window:null});
  assert.deepEqual(M.sleeveRuleWindow(d,'unassigned','SPY'),{kind:null,window:null});  // no rule: no rule cell
  const credit={plan:{value:{sleeves:{'credit-spread-equity-filter':{explain:{SPY:{close:760.3},BIL:{close:91.6}}}}}}};
  assert.deepEqual(M.sleeveRuleWindow(credit,'credit-spread-equity-filter','SPY'),{kind:null,window:null});  // closes only: no price window
});

const mover = (extra={}) => ({symbol:'MSFT',price:102.5,change_pct:.025,listing:'listed',
  ref_at:'2026-09-25T04:00:00Z',ref_session:'2026-09-25',ref_close:100,
  price_at:'2026-09-28T14:00:00Z',price_session:'2026-09-28',price_segment:'regular',
  change_basis:'session_vs_prior_close',pair_status:'valid',session_phase:'regular',
  expected_session:'2026-09-28',collected_at:'2026-09-28T14:05:00Z',...extra});
const moverDesk = rows => ({intel:{at:'2026-09-28T14:05:00Z',standouts:rows}});

test('an exiting AI idea retains its status without active derived stop or target levels', () => {
  const d = {accounts:{positions_index:[{symbol:'BMY',asset_class:'us_equity',side:'short',qty:34,current_price:59.41,owners:['ai-ideas'],stops:[]}],
    ai_ideas:{ideas:{bmy:{symbol:'BMY',venue:'alpaca',status:'exiting',side:'short',entry_price:58.58,stop_pct:6,target_pct:6}}}}};
  const row = M.marketInstruments(d, null, {foldCrypto:false}).find(r=>r.symbol === 'BMY');
  assert.equal(row.idea.status, 'exiting');
  assert.deepEqual([row.idea.stop,row.idea.target,row.idea.exitAt], [null,null,null]);
  const html = marketInstrumentPanel(d,null);
  assert.match(html,/href="#trades\/bot" title="AI short · exiting"/);
  assert.doesNotMatch(html,/stop 62\.09|target 55\.07/);
});

test('News shows each story\'s publish time in UTC and local, never the recording time, and "time unknown" without one', () => {
  const html = marketNews({today: {top_news: [servedStory(), servedStory({headline: 'No stamp', url: 'https://example.test/n', published_at: null}),
    servedStory({headline: 'Date only', url: 'https://example.test/d', published_at: '2026-10-08'})]}}, {});
  assert.match(html, /published 08 Oct 17:23 UTC · 20:23 IL/);
  assert.match(html, /<time datetime="2026-10-08T17:23:00Z"/);
  assert.equal((html.match(/time unknown/g) || []).length, 2, 'null and date-only publish times are unknown');
  assert.doesNotMatch(html, /recorded|09 Oct|11:00 IL/, 'the snapshot (at) time is never shown');
  const late = marketNews({today: {top_news: [servedStory({published_at: '2026-10-08T22:30:00Z'})]}}, {});
  assert.match(late, /published 08 Oct 22:30 UTC · 09 Oct 01:30 IL/, 'the local day is named when it differs');
});

test('News exposure reads the served exposure_usd and exposure_symbols, never held', () => {
  const html = marketNews({today: {top_news: [servedStory({held: true}),
    servedStory({headline: 'Nothing held', url: 'https://example.test/z', exposure_usd: 0, exposure_symbols: [], held: true}),
    servedStory({headline: 'No account', url: 'https://example.test/u', exposure_usd: null, exposure_symbols: []})]}}, {});
  assert.match(html, /exposure \$9,900 in DBC, XLE/);
  assert.match(html, /no held exposure/);
  assert.match(html, /exposure unknown/);
  assert.doesNotMatch(html, /held-name flag/);
  const flagOnly = marketNews({today: {top_news: [{headline: 'Flag only', url: 'https://example.test/f', held: true, published_at: '2026-10-08T17:23:00Z'}]}}, {});
  assert.match(flagOnly, /exposure unknown/, 'held alone says nothing about exposure');
  assert.doesNotMatch(flagOnly, /held-name flag|no held exposure/);
  const hostile = marketNews({today: {top_news: [servedStory({exposure_symbols: ['<img onerror=x>']})]}}, {});
  assert.doesNotMatch(hostile, /<img/);
});

test('the raw intel fallback list uses the wire\'s creation time as its publish time', () => {
  const html = marketNews({today: {top_news: []}}, {intel: {news: [{headline: 'Wire story', url: 'https://example.test/w', source: 'Benzinga', at: '2026-10-08T17:23:00Z'}]}});
  assert.match(html, /published 08 Oct 17:23 UTC · 20:23 IL/);
});

test('selected company marks are local geometry and missing identities retain honest fallback', () => {
  for (const symbol of ['AAPL','NVDA','GOOGL','GOOG','META','TSLA','NFLX','AMD','INTC','V','MA']) {
    const html=assetIdentity(symbol);
    assert.match(html,/<svg/); assert.doesNotMatch(html,/<img|src=|onerror|<script/);
  }
  assert.match(assetIdentity('UNKNOWN'),/verified logo unavailable/);
  assert.match(assetIdentity('TLT'),/issuer identity/);
});

test('four ETF badges name the instrument and its underlying exposure without claiming an official logo', () => {
  const expected = [
    ['SPY', 'State Street SPDR S&P 500 ETF Trust', 'US500 / S&P 500'],
    ['QQQ', 'Invesco QQQ Trust', 'Nasdaq-100'],
    ['GLD', 'SPDR Gold Shares', 'Gold'],
    ['UUP', 'Invesco DB US Dollar Index Bullish Fund', 'USD / U.S. dollar'],
  ];
  const artwork = new Set();
  for (const [symbol, name, exposure] of expected) {
    const info = assetIdentityInfo(symbol), html = assetIdentity(symbol);
    assert.equal(info.symbol, symbol);
    assert.equal(info.kind, 'underlying');
    assert.ok(info.label.includes(`${symbol} · ${name}`));
    assert.ok(info.label.includes(`underlying exposure: ${exposure}`));
    assert.match(info.label, /original illustration, not an official logo/);
    assert.match(html, /asset-identity--underlying/);
    assert.doesNotMatch(html, /asset-identity--issuer|asset-identity--fallback/);
    assert.equal(html.match(/aria-label="([^"]+)"/)[1], html.match(/title="([^"]+)"/)[1]);
    const svg = html.match(/<svg\b.*?<\/svg>/)?.[0];
    assert.ok(svg, `${symbol} has local geometry`);
    assert.match(svg, /aria-hidden="true" focusable="false"/);
    assert.doesNotMatch(svg, /<(?:img|image|use|script|foreignObject|style|text)\b|\b(?:src|href|id|on\w+)\s*=|url\s*\(|https?:/i);
    artwork.add(svg);
    assert.deepEqual(assetIdentityInfo(` ${symbol.toLowerCase()} `), info);
  }
  assert.equal(artwork.size, 4, 'each exposure has distinct artwork');
  assert.match(assetIdentity('SPY'), /SPDR S&amp;P 500 ETF Trust/);
});

test('underlying badges are exact instrument mappings, preserving ETF families and crypto alias boundaries', () => {
  for (const symbol of ['SPYUSD', 'QQQ/USDT', 'GLD-USD', 'UUP-USDT-SWAP', 'QQQM', 'US500', 'NDX', 'GOLD', 'USD']) {
    assert.equal(assetIdentityInfo(symbol).kind, 'unknown', symbol);
    assert.match(assetIdentity(symbol), /verified logo unavailable/);
    assert.doesNotMatch(assetIdentity(symbol), /<svg/);
  }
  for (const [symbol, issuer] of [['XLK','State Street SPDR'], ['DBC','Invesco'], ['IAU','iShares'], ['TLT','iShares'], ['VOO','Vanguard']]) {
    const info = assetIdentityInfo(symbol);
    assert.equal(info.kind, 'issuer');
    assert.equal(info.issuer, issuer);
  }
  for (const symbol of ['BTC', 'BTC/USD', 'BTCUSD', 'BTC/USDT', 'BTCUSDT', 'BTC-USDT-SWAP', 'BTC-USD']) {
    assert.deepEqual(assetIdentityInfo(symbol), assetIdentityInfo('BTC'));
    assert.equal(assetIdentityInfo(symbol).kind, 'crypto');
  }
  assert.equal(assetIdentityInfo('GOOG').icon, assetIdentityInfo('GOOGL').icon);
  assert.equal(assetIdentityInfo('MSFT').kind, 'company');
  assert.equal(assetIdentityInfo('US-TREASURY').kind, 'context');
});

test('unknown, absent and hostile instrument names keep escaped text fallback', () => {
  for (const value of [null, undefined, '']) {
    assert.match(assetIdentity(value), /Unknown asset; verified logo unavailable/);
    assert.match(assetIdentity(value), />\?<\/span>/);
    assert.doesNotMatch(assetIdentity(value), /<svg/);
  }
  const html = assetIdentity('SPY"><img src=x onerror="alert(1)">&\'');
  assert.match(html, /asset-identity--unknown/);
  assert.match(html, /SPY&quot;&gt;&lt;IMG/);
  assert.match(html, /&amp;&#39;/);
  assert.doesNotMatch(html, /<(?:img|svg|script)\b|\s(?:src|onerror)="/i);
});

test('Treasury panel uses actual yield percentages and bp', () => {
 const read={rates:{status:'stale',as_of:'2026-09-25',curve:[{tenor:'10Y',yield_pct:4.2},{tenor:'2Y',yield_pct:4.5}],previous:{as_of:'2026-09-24',change_bp:{'10Y':-2}},spreads:{'2s10s_bp':-30},source_url:'https://home.treasury.gov/'},today:{leanings:[{asset:'TLT',today_pct:1.2,today_metric:{status:'ok'}}]}};
 const panel=treasuryPanel(read);
 assert.match(panel,/stale/); assert.match(panel,/−30.0 bp/); assert.match(panel,/4.20%/);
 assert.match(treasuryPanel({}),/not available/); assert.doesNotMatch(treasuryPanel({}),/0.00%/);
});

test('the full maturity curve starts collapsed', () => {
 const read={rates:{curve:[{tenor:'2Y',yield_pct:4.1},{tenor:'10Y',yield_pct:4.5}]}};
 const html=treasuryPanel(read);
 const [lead,curve]=html.split('<details data-market-disclosure="treasury-curve"');
 assert.doesNotMatch(lead,/4.50%|4.10%|treasury-focus/);
 assert.match(curve,/4.10%/); assert.doesNotMatch(curve.slice(0,curve.indexOf('>')),/\bopen\b/);
});

test('Treasury retrieval failures and new date aliases cannot be hidden by cached values', () => {
  const read={rates:{status:'stale',error:null,retrieval_error:'Timeout <cached>',status_reason:'Latest retrieval failed; use prior observation.',
    observed_date:'2026-09-25',as_of:'2026-09-24',comparison_date:'2026-09-24',previous:{as_of:'2026-09-23',change_bp:{'10Y':-1}},
    period:'daily',intraday:false,publication:'latest published',retrieved_at:'2026-09-28T17:00:00Z',curve:[{tenor:'10Y',yield_pct:4.2}]}};
  const html=treasuryPanel(read);
  assert.match(html,/4.20%/); assert.match(html,/retrieval error · stale/);
  assert.match(html,/Observed 2026-09-25 · vs 2026-09-24 record/);
  assert.match(html,/Status reason: Latest retrieval failed/);
  assert.match(html,/Retrieved 28 Sept? 20:00 IL/);
  assert.match(html,/Retrieval error: Timeout &lt;cached&gt;/);
  assert.doesNotMatch(html,/Observed 2026-09-28/);
});

// Served shape of /api/market_read today.top_news[*] (lab/desk/regime.py top_news): at is the snapshot time for a standout,
// published_at the story's own time (null when unknown), exposure_usd null when the account was unreadable.
const servedStory = (over = {}) => ({headline: 'Oil jumps on supply cut', url: 'https://example.test/oil', source: 'Reuters', importance: 6,
  why: 'moves DBC $9.9k', symbols: ['XOM'], at: '2026-10-09T08:00:00Z', published_at: '2026-10-08T17:23:00Z', snapshot_at: '2026-10-09T08:00:00Z',
  exposure_usd: 9900, exposure_symbols: ['DBC', 'XLE'], cluster_n: 1, ...over});

test('unsafe or non-https reporting URLs cannot navigate from News', () => {
  const news = marketNews({today:{top_news:[{headline:'Safe',url:'https://example.test/story'},{headline:'Bad',url:'http://example.test/'},{headline:'Credentials',url:'https://user:pass@example.test/'}]}}, {});
  assert.match(news,/href="https:\/\/example.test\/story"/);
  assert.doesNotMatch(news,/href="http:|user:pass/);
  assert.match(news,/time unknown/);
  assert.doesNotMatch(news,/recorded/);
});

test('market provenance and explanatory text remain escaped, including error-bearing Treasury values', () => {
  const hostile = '<img src=x onerror="alert(1)">';
  const read = {regime:{score:40,label:hostile,method:hostile,metric:{status:hostile,missing_components:[hostile],score_coverage:{have:1,need:9},excluded_components:[{key:hostile,status:'stale',reason:hostile}]},
    components:[{key:hostile,name:hostile,why:hostile,unit:hostile,scored:true,z:1,read:'risk-on',z_metric:{status:hostile},score_note:hostile,excluded_inputs:[{id:hostile,reason:hostile}]}]},
    gauges:{fear_greed:{stocks:{value:10,label:hostile,meaning:hostile,metric:{status:hostile,source:hostile},freshness:{status:'stale',note:hostile}},crypto:{value:90,label:hostile}}},
    rates:{status:'ok',error:hostile,status_reason:hostile,as_of:'2026-09-25',curve:[{tenor:'10Y',yield_pct:4.2}],previous:{as_of:'2026-09-24'}}};
  for (const html of [marketRegimeCard(read)+marketState(read),treasuryPanel(read)]) {
    assert.match(html,/&lt;img/);
    assert.doesNotMatch(html,/<img| onerror="/);
  }
  assert.match(treasuryPanel(read),/source error · ok/);
  assert.match(treasuryPanel(read),/original observation date/);
});

// The session-pair rules behind Regular-session movers (#499): only a valid pair is ranked or coloured.
const pairReason = row => moverPair(row).reason;
test('session pairs: valid fixtures rank, including weekends read back and UTC dates that differ from New York', () => {
  assert.equal(moverPair(mover()).valid,true);
  assert.equal(moverPair(mover({price_at:'2026-09-28T14:10:00Z'})).valid,true,'same-session source clock tolerance remains five minutes');
  assert.equal(moverPair(mover({price_at:'2026-09-25T23:50:00Z',price_session:'2026-09-25',price_segment:'after',
    ref_at:'2026-09-24T04:00:00Z',ref_session:'2026-09-24',change_basis:'postmarket_vs_prior_close',
    session_phase:'closed',expected_session:'2026-09-25',collected_at:'2026-09-27T18:00:00Z'})).valid,true);
  assert.equal(moverPair(mover({price_at:'2026-09-26T00:00:00Z',price_session:'2026-09-25',price_segment:'after',
    ref_at:'2026-09-25T00:00:00Z',ref_session:'2026-09-24',change_basis:'postmarket_vs_prior_close',
    session_phase:'closed',expected_session:'2026-09-25',collected_at:'2026-09-26T01:00:00Z'})).valid,true);
  assert.equal(moverPair(mover({price_session:'2026-09-04',expected_session:'2026-09-04',price_at:'2026-09-04T15:00:00Z',
    ref_session:'2026-09-03',ref_at:'2026-09-03T04:00:00Z',session_phase:'closed',collected_at:'2026-09-07T15:00:00Z'})).valid,true,'a supplied closed phase can retain an earlier weekday');
});

test('session pairs: unknown, incomplete and contradictory metadata never rank', () => {
  const invalid=[{pair_status:'new_status'},{pair_status:123},{pair_status:'unverifiable'},{change_basis:'unknown'},{change_basis:'stale'},
    {session_phase:'lunch'},{price_segment:'pre'},{price_at:null},{collected_at:null},{ref_at:'bad-time'},{ref_close:0},
    {change_pct:NaN},{change_pct:Infinity},{change_pct:'0.25'},{price:0},{ref_session:'2026-02-30'},
    {price_session:'2026-09-25'},{ref_session:'2026-09-28'},{price_at:'2026-09-28T14:11:00Z'},
    {change_basis:'postmarket_vs_session_close',price_segment:'after',ref_session:'2026-09-25'},
    {price_segment:'pre',change_basis:'premarket_vs_prior_close',session_phase:'regular'}];
  for(const fields of invalid) assert.equal(moverPair(mover(fields)).valid,false,JSON.stringify(fields));
  assert.equal(pairReason({symbol:'LEGACY',change_pct:.07}),'Session-pair metadata was not supplied.');
  for(const pair_status of [undefined,null,'VALID','valid ',true,123,'future_status'])
    assert.equal(pairReason(mover({pair_status})),pair_status?'Unknown pair status; excluded from ranking.':'Session-pair metadata was not supplied.');
  const statuses={stale_price:'The price is stale for the collection phase.',
    price_after_expected:'The price session is later than the expected session at collection.',
    stale_reference:'The reference is stale for this price session.',
    price_before_reference:'The price predates its reference close.',
    invalid_price:'The source rejected the price observation.',
    invalid_reference:'The reference is not a valid session close.',
    missing_price:'Price or price time is missing.',
    missing_reference:'Reference close or reference-bar time is missing.',
    outside_calendar:'The source calendar does not cover this pair.',
    unverifiable:'The source cannot verify this comparison pair.'};
  for(const [pair_status,reason] of Object.entries(statuses)) assert.equal(pairReason(mover({pair_status})),reason);
});

test('session pairs: date contradictions fail without deriving an exchange calendar', () => {
  const conflict='Timestamp New York dates conflict with the supplied price or reference session.';
  assert.equal(pairReason(mover({price_at:'2026-09-25T18:00:00Z',ref_at:'2026-09-24T04:00:00Z',ref_session:'2026-09-24'})),conflict);
  assert.equal(pairReason(mover({ref_at:'2026-09-24T04:00:00Z'})),conflict);
  const cases=[
    [{price_session:'2026-09-26',price_at:'2026-09-26T16:00:00Z',expected_session:'2026-09-26',session_phase:'closed',collected_at:'2026-09-26T17:00:00Z'},'The expected session falls on a weekend.'],
    [{price_session:'2026-09-27',price_at:'2026-09-27T16:00:00Z',expected_session:'2026-09-27',session_phase:'closed',collected_at:'2026-09-27T17:00:00Z'},'The expected session falls on a weekend.'],
    [{price_session:'2026-09-29',price_at:'2026-09-29T14:00:00Z',expected_session:'2026-09-29',session_phase:'closed'},'The expected session is later than the New York collection date.'],
    [{collected_at:'2026-09-28T01:00:00Z',session_phase:'closed'},'The expected session is later than the New York collection date.'],
    ...['pre','regular','after'].map(session_phase=>[{price_session:'2026-09-25',expected_session:'2026-09-25',price_at:'2026-09-25T15:00:00Z',
      ref_session:'2026-09-24',ref_at:'2026-09-24T04:00:00Z',session_phase},'Active collection phase conflicts with the expected New York date.']),
  ];
  for(const [fields,reason] of cases) assert.equal(pairReason(mover(fields)),reason);
  const coherent=mover({expected_session:'2026-09-25',session_phase:'closed'});
  const boundary=mover({expected_session:'2026-09-25',session_phase:'closed',
    collected_at:'2026-09-28T07:59:00Z',price_at:'2026-09-28T08:01:00Z',price_segment:'pre',change_basis:'premarket_vs_prior_close',
    ref_at:'2026-09-24T04:00:00Z',ref_session:'2026-09-24'});
  for(const row of [coherent,boundary]) assert.equal(pairReason(row),'Price session differs from the expected session at collection.');
  assert.equal(moverPair({...coherent,expected_session:coherent.price_session}).valid,true,'changing only the expected session makes the otherwise coherent pair valid');
});

test('concentrated Markets orders its blocks, says each fact once and defers all optional context', () => {
  const read={today:{leanings:[]},rates:{status:'stale',error:'yield fetch failed'},
    session_summary:{facts:{status:'partial',computed_at:'2026-10-05T12:00:00Z'}}};
  const html=marketsPage({},read,{board:'crypto'});
  const blocks=['id="analyst-call"','mk-indexes','id="regime"','id="regime-drivers-panel"','id="market-sectors"','market-more-context'];
  for(let i=1;i<blocks.length;i++) assert.ok(html.indexOf(blocks[i-1])<html.indexOf(blocks[i]),blocks[i]);
  assert.doesNotMatch(html,/href="#economy"/);  // Economy joined Markets: no link away to it
  assert.doesNotMatch(html,/market-answer|What moved/);  // the old answer block repeated the call, the strip and the regime
  // The regime sits beside its inputs, the calendar beside the sectors; odds and movers open with the rest under one fold.
  const econ={drivers:'<dl class="econ-lines"><div><dt>Trades on</dt></div></dl>',calendar:'<section id="catalysts"></section>',odds:'<section id="econ-odds"></section>',detail:'<section id="x-treasury-yields"></section>'};
  const merged=marketsPage({},read,{board:'crypto',econ});
  assert.match(merged,/<div class="mk-grid mk-regime-row"><section data-block="regime"[^]*<section data-block="drivers"[^]*<\/div><div class="mk-grid"><section data-block="catalysts"[^]*<section data-block="sectors"/);
  const order=['id="regime"','econ-lines','id="catalysts"','id="market-sectors"','<summary>Show more</summary>','econ-odds','id="market-movers"','data-market-more-context'];
  for(let i=1;i<order.length;i++) assert.ok(merged.indexOf(order[i-1])<merged.indexOf(order[i]),order[i]);
  assert.match(merged,/data-market-disclosure="state-notes" open><summary>For our book, and how to read these numbers<\/summary><dl class="econ-lines">/);
  assert.equal((merged.match(/<details[^>]*data-market-disclosure="(show-more|more-context)"/g) || []).length, 1, 'one fold, never a fold inside a fold');
  assert.doesNotMatch(merged,/x-treasury-yields/);
  assert.match(marketsMoreContext({},read,{board:'crypto',econ}),/^<section id="x-treasury-yields">/);
  assert.match(html,/<div data-market-more-context><\/div>/);
  assert.doesNotMatch(html,/mo-overview|session-market-strip|session-moves|mo-portfolio-context|data-chart=|treasury-curve|mo-news/);
  const expanded=marketsMoreContext({intel:{error:'failed'}},read,{board:'crypto'});
  assert.doesNotMatch(expanded,/treasury-curve|x-treasury-yields/);  // the curve comes with the economy detail
  assert.match(treasuryPanel(read),/yield fetch failed/);
  assert.match(marketsPage({intel:{error:'failed'}},read,{board:'crypto'}),/Stock source failed/);
  assert.match(marketsPage({},read,{board:'crypto'}),/id="market-sectors"[\s\S]*No sector return is supplied yet/);  // no sector has a figure: one line, no table
  assert.match(marketsPage({},read,{moreContext:true}),/open data-hydrated="true"/);
});

test('sleeve instruments deduplicate crypto pair aliases, retain unknown rule state and include unheld ETFs', () => {
  const desk={alphas:[{id:'etf-sma-trend',leanings:[{asset:'VNQ',distance_pct:.02,momentum:.04,in:true}],next:{at:'2026-10-09T13:30:00Z'}},
    {id:'crypto-trend-basket',leanings:[{asset:'AAVE/USD',in:true},{asset:'BTC/USD',in:false}]}],
    accounts:{alpaca_strategy:{asOf:'2026-10-08T12:00:00Z'},positions_index:[{symbol:'AAVEUSD',asset_class:'crypto',current_price:90,owners:['crypto-trend-basket']}]}};
  const before=structuredClone(desk), rows=M.marketInstruments(desk,{});
  assert.deepEqual(rows.map(r=>r.symbol),['VNQ','crypto-basket']);
  assert.deepEqual(rows[1].members.map(r=>r.symbol),['AAVE','BTC']);
  assert.equal(rows[1].members[0].mark,90);
  const html=marketInstrumentPanel(desk,{});
  assert.equal((html.match(/<tr class="row"/g)||[]).length,2);
  assert.match(html,/holding unknown/); assert.match(html,/signal unavailable/); assert.doesNotMatch(html,/band unavailable/);
  assert.match(html,/data-instrument-chart="AAVE\/USD"/); assert.match(html,/VNQ/);
  assert.match(html,/\+2\.0%/); assert.match(html,/\+4\.0%/);
  assert.doesNotMatch(html,/\+200\.0%|\$|order planned/);
  assert.ok(M.marketChartSymbols(desk,{}).includes('VNQ'));
  assert.ok(M.marketChartSymbols(desk,{}).includes('AAVE/USD'));
  assert.deepEqual(M.marketCandleRequest('AAVE/USD','1D'),{symbol:'AAVE/USD',tf:'5Min',limit:288});
  assert.deepEqual(desk,before);
});

test('regular instrument cells never borrow an extended or stale move', () => {
  const read={today:{leanings:[{asset:'SPY',today_pct:9,today_basis:'extended',today_metric:{status:'ok'},signals:{traded_by:['trend']}}]}};
  const html=marketInstrumentPanel({},read);
  const row=html.match(/<tr class="row"[\s\S]*?<\/tr>/)[0];
  assert.doesNotMatch(row,/9\.0%|class="up"/);
  assert.match(html,/outside regular hours/);
  read.today.leanings[0].today_basis='session';
  assert.match(marketInstrumentPanel({},read).match(/<tr class="row"[\s\S]*?<\/tr>/)[0],/\+9\.0%/);
});

test('regular movers exclude larger after-hours pairs from their primary ranking', () => {
  const desk=moverDesk([mover({symbol:'REG',change_pct:.03}),mover({symbol:'LARGER',change_pct:.99,change_basis:'postmarket_vs_prior_close',price_segment:'after',session_phase:'after',price_at:'2026-09-28T20:30:00Z',collected_at:'2026-09-28T20:35:00Z'})]);
  const html=marketRegularMovers(desk), primary=html.split('data-market-disclosure="method:movers"')[0];
  assert.match(primary,/>REG</); assert.doesNotMatch(primary,/>LARGER</);
  assert.match(html,/LARGER/); assert.match(html,/postmarket_vs_prior_close/);
});

test('sectors: eleven rows with 1D, 1W, 1M and RS side by side, neutral displayed zero, a figure only when its metric is ok', () => {
  const html=marketSectorRow({sectors:[{symbol:'XLK',ret_1d:-.0004,ret_5d:.02,ret_21d:.05,vs_spy_21d:.01,metrics:{ret_1d:{status:'ok'},ret_5d:{status:'ok'},ret_21d:{status:'stale'},vs_spy_21d:{status:'ok'}}}]});
  assert.match(html,/v-mn[^>]*>SECT</);
  assert.deepEqual([...html.matchAll(/data-sort-key="(\w+)"/g)].map(m=>m[1]),['name','1d','5d','21d','rs']);
  const rows=html.match(/<tbody>[\s\S]*?<\/tbody>/)[0];
  assert.equal((rows.match(/<tr class="row"/g)||[]).length,11);
  const xlk=rows.match(/<tr class="row"[\s\S]*?Tech[\s\S]*?<\/tr>/)[0];
  assert.match(xlk,/>0\.0%</); assert.doesNotMatch(xlk,/class="down"|−0\.0%/);
  assert.match(xlk,/\+2\.0%/); assert.match(xlk,/\+1\.0%/);
  assert.doesNotMatch(xlk,/\+5\.0%/,'a stale 1M metric is a dash, not a figure');
  assert.doesNotMatch(html,/data-sector-period/);
});

test('book-truth reference-only Binance is omitted but unknown ownership never implies reference-only', () => {
  const desk={accounts:{binance_testnet:{status:'reference_only',env:'testnet',keys:true,positions:[],seed_drift:{usd:400}}}};
  assert.ok(!M.accountChips(desk).some(c=>c.venue==='binance'));
  delete desk.accounts.binance_testnet.status;
  desk.venues=[{id:'binance',orders_24h:0}];
  const legacy=M.accountChips(desk).find(c=>c.venue==='binance');
  assert.equal(legacy.idle,false); assert.equal(legacy.value,null);
  desk.accounts.binance_testnet.status='reference_only';desk.accounts.binance_testnet.error='read failed';
  assert.equal(M.accountChips(desk).find(c=>c.venue==='binance').error,'source failed');
});

test('rendered numeric homes contain one instrument row and one volatility contributor, without reference tiles', () => {
  const read={regime:{score:18,label:'neutral',metric:{scored_components:['vix']},components:[{key:'vix',name:'VIX',value:20,z:1,contribution_pts:18}]},
    today:{leanings:[{asset:'SPY',today_pct:1,today_basis:'session',today_metric:{status:'ok'},signals:{traded_by:['trend']}}]}};
  const html=marketsPage({},read,{});
  assert.equal((marketInstrumentPanel({},read).match(/data-instrument-symbol="SPY"/g)||[]).length,1);
  assert.doesNotMatch(html,/data-instrument-symbol/);  // Our instruments moved to Desk
  assert.equal((html.match(/data-state-input="vix"/g)||[]).length,1);
  assert.doesNotMatch(html,/mo-gauge|session-asset|session-facts/);
});

test('after-hours joins require the same expected, price and close-reference session as the regular row', () => {
  const regular=mover({symbol:'MATCH',change_pct:.03,price_session:'2026-10-07',expected_session:'2026-10-07',ref_session:'2026-10-06',price_at:'2026-10-07T19:55:00Z',ref_at:'2026-10-06T04:00:00Z',collected_at:'2026-10-07T20:35:00Z',session_phase:'after'});
  const after=date=>mover({symbol:'MATCH',change_pct:.08,change_basis:'postmarket_vs_session_close',price_segment:'after',session_phase:'after',price_session:date,ref_session:date,expected_session:date,price_at:date+'T20:30:00Z',ref_at:date+'T04:00:00Z',collected_at:date+'T20:35:00Z'});
  const row=html=>html.match(/<tr class="row"[\s\S]*?<\/tr>/)[0];
  const mismatched=marketRegularMovers(moverDesk([regular,after('2026-10-06')]));
  assert.doesNotMatch(row(mismatched),/\+8\.0%/);
  assert.match(mismatched,/\+8\.0%/,'original after-hours value remains in source evidence');
  assert.match(row(marketRegularMovers(moverDesk([regular,after('2026-10-06'),{...after('2026-10-07'),change_pct:.02}]))),/\+2\.0%/);
});

test('structured stale account marks retain the warning reason and independent last-trade time', () => {
  const desk={accounts:{alpaca_strategy:{status:'current',asOf:'2026-10-07T20:35:00Z'},positions_index:[{symbol:'BATUSD',asset_class:'crypto',current_price:.15,owners:['crypto-trend'],stale_quote:{last_trade_at:'2026-10-07T11:34:19.932927947Z',reason:'no Alpaca trade for 9 h'}}]}};
  const row=M.marketInstruments(desk,{})[0];
  assert.equal(row.markStale,true); assert.equal(row.markWarning.reason,'no Alpaca trade for 9 h');
  const html=marketInstrumentPanel(desk,{});
  assert.match(html,/stale account mark/); assert.match(html,/no Alpaca trade for 9 h/);
  assert.match(html,/last trade 07 Oct 14:34 IL/);
  assert.match(html,/data-instrument-symbol="BAT\/USD"/);
});

test('crypto session labels require served UTC calendar evidence and never imply NYSE regular hours', () => {
  const read={today:{leanings:[{asset:'BTC',symbol:'BTC/USD',today_pct:1,today_basis:'intraday',today_metric:{status:'ok',horizon:'1d',inputs:[{calendar:'utc'}]},signals:{traded_by:['crypto-trend']}}]}};
  const row=html=>html.match(/<tr class="row"[\s\S]*?<\/tr>/)[0];
  assert.match(row(marketInstrumentPanel({},read)),/UTC intraday/);
  delete read.today.leanings[0].today_metric.inputs;
  assert.doesNotMatch(row(marketInstrumentPanel({},read)),/UTC day|UTC intraday/);
  assert.match(row(marketInstrumentPanel({},read)),/intraday/);
});

// Recorded 2026-10-08 production values; additive fields below replay #703/#704 contracts.
// This checks presentation, not a live account or deployed backend.
const round2Desk = () => ({plan:{value:{sleeves:{'etf-sma-trend':{explain:{VNQ:{sma_window:150}}}}}},alphas:[
  {id:'etf-sma-trend',name:'ETF trend',leanings:[{asset:'VNQ',distance_pct:-.0571,signal:'out',held_side:'long',held_qty:88,held_unit:'shares',held_basis:'journal',planned_side:'long',planned_qty:88,pending:'exit',band:.02,next_rebalance:'2026-10-14'}]},
  {id:'etf-tsmom-ls',name:'ETF momentum L/S',leanings:[{asset:'VNQ',signal:'short',held_side:'long',held_qty:9,held_unit:'shares',held_basis:'journal',planned_side:'short',planned_qty:-9,pending:'flip',rebalance:5,next_rebalance:null}]},
  {id:'crypto-trend-basket',leanings:[{asset:'BCH/USD',signal:'in',held_side:'long',held_qty:300,held_unit:'usd',held_basis:'journal',planned_side:'long',planned_qty:300}]},
],accounts:{positions_index:[{symbol:'VNQ',asset_class:'us_equity',market_value:9844.59,owners:['etf-sma-trend','etf-tsmom-ls']},
  {symbol:'BCHUSD',asset_class:'crypto',current_price:296.51,side:'long',owners:['crypto-trend-basket'],stops:[{level:300.29,trigger:'daily_close',blocked:false}]}]}});

test('round-two rule cells separate the held long from OUT and short signals with served cadence', () => {
  const d=round2Desk(), html=marketInstrumentPanel(d,{});
  assert.match(html,/held long \+9 → planned short −9 · signal short/);
  assert.match(html,/signal OUT · exits ~Oct 14/); assert.match(html,/150d −5\.7%/);
  assert.match(html,/flips; date unavailable/);
  assert.match(html,/Next rebalance/); assert.doesNotMatch(html,/band unavailable/);
  assert.match(html,/1 of 1 in · 0 unknown · held 1 \/ universe 1/);
  const head=html.match(/<thead>(.*?)<\/thead>/s)[1];
  assert.match(head,/>Instrument<\/th><th class="p1 n">Rule/);
  assert.match(marketInstrumentPanel({alphas:[{id:'x',leanings:[{asset:'SPY'}],next:{at:'2026-10-09T14:00:00Z'}}]},{}),/Next session/);
});

test('rule flip proximity leads exposure; an explicit empty stops list suppresses stale legacy stops', () => {
  const d=round2Desk();d.alphas[0].leanings.push({asset:'EFA',distance_pct:.025,band:.02});
  assert.equal(M.marketInstruments(d,{})[0].symbol,'VNQ');
  d.accounts.positions_index[1].stops=[];d.accounts.positions_index[1].sl=300.29;
  assert.equal(M.marketInstruments(d,{}, {foldCrypto:false}).find(r=>r.symbol==='BCH').throughStop,false);
});

test('Markets ranks and discloses each protected stop side independently of the net holding', () => {
  const spy = {symbol:'SPY',asset_class:'us_equity',side:'long',current_price:100,owners:['etf-sma-trend','ai-ideas'],
    stops:[{level:90,side:'long',sleeve:'etf-sma-trend'},{level:110,side:'short',sleeve:'ai-ideas'}]};
  const d = {alphas:[{id:'etf-sma-trend',leanings:[{asset:'SPY',distance_pct:.10,band:.02},{asset:'QQQ',distance_pct:.03,band:.02}]}],
    accounts:{positions_index:[spy,{symbol:'QQQ',asset_class:'us_equity',side:'long',current_price:100,owners:['etf-sma-trend'],stops:[]}]}};
  let rows = M.marketInstruments(d,{}, {foldCrypto:false});
  assert.equal(rows.find(r=>r.symbol==='SPY').throughStop,false);
  assert.equal(rows[0].symbol,'QQQ');
  spy.current_price=111;
  rows=M.marketInstruments(d,{}, {foldCrypto:false});
  assert.equal(rows[0].symbol,'SPY');assert.equal(rows[0].throughStop,true);
  assert.equal(M.marketStopBreached({mark:89,heldSide:'long'},{level:90}),true,'legacy side fallback');
  assert.equal(M.marketStopBreached({mark:89},{level:90}),false,'unknown direction is not a confirmed breach');
  const basket={alphas:[{id:'crypto-trend-basket',leanings:[{asset:'ALGO/USD',signal:'in'}]}],accounts:{positions_index:[
    {symbol:'ALGOUSD',asset_class:'crypto',side:'long',current_price:110,owners:['crypto-trend-basket'],stops:[{level:105,side:'short'}]}]}};
  assert.match(marketInstrumentPanel(basket,{}),/mark 110(?:\.00)? ≥ stop 105(?:\.00)?/);
});

test('restored market reads remain labelled with original compute time, never a guessed deploy time', () => {
  const read={restored:{ok_at:'2026-10-08T06:40:00Z',source:'oldbuild'},regime:{score:2,label:'neutral'}};
  const html=marketsPage({},read,{});assert.match(html,/Warming up after deploy · restored market read from/);
  assert.doesNotMatch(html,/after deploy oldbuild/);
  delete read.restored;assert.doesNotMatch(marketsPage({},read,{}),/Warming up|restored market/);
});


test('the plan has one home, Trades: the instrument cell is one link there with the full plan in its hover', () => {
  const html=marketInstrumentPanel(round2Desk(),{});
  const table=html.split('data-market-disclosure="method:instruments"')[0];
  const rules=[...table.matchAll(/<a class="market-rule" href="#trades\/bot" title="([^"]*)">([^<]*)<\/a>/g)];
  assert.ok(rules.length >= 1, 'every sleeve row links to Trades');
  for (const [, , text] of rules) assert.equal(text, 'Held and planned on Trades →');
  assert.doesNotMatch(table,/Trend: \+88→same|Momentum: \+9→−9/, 'the plan is not printed here');
  assert.match(html,/title="ETF trend: held long \+88 → planned long \+88 · signal OUT/);
  assert.match(html,/flips; date unavailable/);
  assert.match(html,/>Plan<\/th>/); assert.doesNotMatch(html,/Held → planned/);
  assert.match(marketInstrumentPanel({alphas:[{id:'etf-sma-trend',leanings:[{asset:'SPY',held_qty:0}]}]},{}),/title="ETF trend: holding unknown → planned out/);
});

test('round three held/planned rollout preserves legacy plans and explicit unknown current holdings', () => {
  const d={alphas:[{id:'etf-tsmom-ls',leanings:[
    {asset:'VNQ',held_side:'long',held_qty:9,held_unit:'shares',held_basis:'journal',planned_side:'short',planned_qty:-9,pending:'flip',pending_at:'2026-10-09T14:00:00Z',momentum:-.023},
    {asset:'IWM',held_side:'long',held_qty:4,held_unit:'shares',momentum:.059},
    {asset:'EFA',held_side:null,held_qty:null,held_basis:null,planned_side:'long',planned_qty:3,held_unit:'shares'}]}]};
  const rows=M.marketInstruments(d,{}, {foldCrypto:false});
  assert.equal(rows[0].symbol,'VNQ');
  assert.equal(rows.find(r=>r.symbol==='IWM').sleeves[0].heldQty,null);
  assert.equal(rows.find(r=>r.symbol==='IWM').sleeves[0].plannedQty,4);
  assert.equal(rows.find(r=>r.symbol==='EFA').sleeves[0].heldQty,null);
  const html=marketInstrumentPanel(d,{});
  assert.match(html,/ETF momentum L\/S: held long \+9 → planned short −9 · [^"]*flips/);
  assert.match(html,/Fri 10:00 ET/); assert.match(html,/ETF momentum L\/S: held unknown → planned long \+3/);
  assert.match(html,/mom \+5\.9%/);
});

test('rule values separate completed closes from partial preview and reject unrelated SMA for momentum-only rows', () => {
  const d={plan:{value:{bar:{complete:false},sleeves:{'etf-tsmom-ls':{explain:{IWM:{lookback:126}}},'etf-sma-trend':{explain:{VNQ:{sma_window:150}}}}}},alphas:[
    {id:'etf-tsmom-ls',leanings:[{asset:'IWM',momentum:.059}]},
    {id:'etf-sma-trend',leanings:[{asset:'VNQ',distance_pct:-.064,band:.02,pending:'exit'}]}]};
  const read={today:{leanings:[{asset:'IWM',signals:{sma_window:150,sma_distance_pct:0.001,band_pct:2,momentum_days:126,momentum_pct:5.8}},
    {asset:'VNQ',signals:{sma_window:150,sma_distance_pct:-6.3,band_pct:2}}]}};
  const rows=M.marketInstruments(d,read,{foldCrypto:false}); assert.equal(rows[0].symbol,'VNQ');
  const html=marketInstrumentPanel(d,read), iwm=html.match(/data-id="instrument:IWM"[\s\S]*?<\/tr>/)[0];
  assert.match(iwm,/mom \+5\.8%/); assert.match(iwm,/\+5\.9% · intraday · provisional/);
  assert.doesNotMatch(iwm,/150d|±2|0\.001/);
  assert.match(html,/150d −6\.3%/); assert.match(html,/−6\.4% · intraday · provisional/);
  assert.match(html,/class="market-instruments-scroll"/);
});

test('basket breadth includes shared coins and separates unknown signals/current holdings', () => {
  const leanings=Array.from({length:30},(_,i)=>({asset:`C${String.fromCharCode(65+Math.floor(i/26))}${String.fromCharCode(65+i%26)}/USD`,signal:i===29?null:i<19?'in':'out',held_basis:'journal',held_qty:i<20?100:0,planned_qty:0,held_unit:'usd'}));
  const d={alphas:[{id:'crypto-trend-basket',leanings},{id:'crypto-trend',leanings:[{asset:'CAA/USD'}]}]};
  assert.match(marketInstrumentPanel(d,{}),/19 of 29 in · 1 unknown · held 20 \/ universe 30/);
  leanings[0].held_qty=null;
  assert.match(marketInstrumentPanel(d,{}),/held unknown \/ universe 30/);

  for (const l of leanings) l.signal=null;
  assert.match(marketInstrumentPanel(d,{}),/30 coins · signals not served · held unknown/);
});

test('a sleeve with no current holding and no planned size reads "plan not served", never "planned unknown"', () => {
  const html=marketInstrumentPanel({alphas:[{id:'etf-sma-trend',leanings:[{asset:'SPY'}]}]},{});
  assert.match(html,/ETF trend: holding unknown → plan not served/);
  assert.doesNotMatch(html,/planned unknown/);
});

test('plan changes since the analyst read are said in words and escaped, never as bare + and − markers', () => {
  const read = {today: {analyst_superseded: {changes: ['+ sell 18 VNQ', '− buy 28 NVDA', '<unsafe>'], regime_now: -3}}};
  const html = marketsPage({}, read);
  assert.match(html, /<b>Added to the plan<\/b> since the read: sell 18 <a class="src-link" href="#desk\/VNQ">VNQ<\/a>/);
  assert.match(html, /<b>Dropped from the plan<\/b> since the read: buy 28 <a class="src-link" href="#desk\/NVDA">NVDA<\/a>/);
  assert.match(html, /&lt;unsafe&gt;/);
  assert.doesNotMatch(html, /<unsafe>/);
  assert.doesNotMatch(html, /[+−] (buy|sell) \d/, 'no raw "+ buy 39 NVDA" marker reaches the page');
});

test('folded basket retains mark breaches and preview exits even without member market references', () => {
  const d={alphas:[{id:'crypto-trend-basket',leanings:[{asset:'BCH/USD',signal:'out',held_qty:641,held_basis:'journal',held_unit:'usd',planned_qty:0,pending:'exit',pending_at:'2026-10-09T00:10:00Z',stopped:true}]}],
    accounts:{alpaca_strategy:{status:'current'},positions_index:[{symbol:'BCHUSD',asset_class:'crypto',current_price:297.80,side:'long',owners:['crypto-trend-basket'],stops:[{sleeve:'crypto-trend-basket',level:300.2935,blocked:false}]}]},
    plan:{value:{crypto:{bar:{complete:false}}}}};
  const html=marketInstrumentPanel(d,{});
  assert.match(html,/<summary class="warn">1 at\/through stop · 1 pending exit\/stop<\/summary>/);
  assert.match(html,/mark 297\.80 ≤ stop 300\.29/); assert.match(html,/Coin basket: held \$641\.00 → planned out/);
  assert.match(html,/data-market-disclosure="crypto-risks"/); assert.match(html,/\(provisional\)/);
  assert.doesNotMatch(html,/31.*unavailable/);
});

test('cold-start stops require their own date while ordinary exits retain the rebalance fallback', () => {
  for (const [id,asset] of [['crypto-trend','BTC/USD'],['crypto-trend-basket','BCH/USD']]) {
    const leaning={asset,signal:'out',held_side:null,held_qty:null,held_basis:null,
      held_unit:'usd',planned_qty:0,pending:null,pending_at:null,stopped:true,next_rebalance:'2026-10-15'};
    const render=extra=>marketInstrumentPanel({alphas:[{id,leanings:[{...leaning,...extra}]}]},
      {today:{leanings:[{asset}]}});
    const unknown=render({});
    assert.match(unknown,/stop; date unavailable/);
    assert.match(unknown,/held unknown → planned out/);
    assert.doesNotMatch(unknown,/stop ~Oct 15/);

    const at='2026-10-09T00:10:00Z', explicit=render({pending:'exit',pending_at:at});
    assert.ok(explicit.includes(`stop ${M.displayTime(at,'crypto').text}`));
    assert.doesNotMatch(explicit,/stop; date unavailable|stop ~Oct 15/);
    assert.match(render({pending:'exit',stopped:false}),/exits ~Oct 15/);
  }
});

test('BTC/ETH trend uses its own momentum band rather than an unavailable SMA', () => {
  const d={alphas:[{id:'crypto-trend',leanings:[{asset:'BTC/USD',momentum:.3113,distance_pct:null,band:.02},{asset:'ETH/USD',momentum:.021,distance_pct:null,band:.02}]}]};
  const rows=M.marketInstruments(d,{}, {foldCrypto:false}); assert.equal(rows[0].symbol,'ETH');
  const html=marketInstrumentPanel(d,{}); assert.match(html,/mom \+31\.1%/); assert.doesNotMatch(html,/SMA —/);
  d.plan={value:{crypto:{bar:{complete:false}}}};
  assert.match(marketInstrumentPanel(d,{}),/\+31\.1% · intraday · provisional/);
});



test('System counts sources in plain English', () => {
  const now = Date.parse('2026-10-14T12:00:00Z');
  assert.match(systemPage({sources: []}, now, M.recentErrors([[]], now)), /No jobs or sources reported yet\./);
});



test('failed market sources read once each, in words, above the strip; the raw errors stay in the line\'s title', () => {
  const err = 'cboe_history: URLError: <urlopen error 403>; fng_crypto: URLError: x; stocks: RuntimeError: Alpaca keys not configured; crypto: URLError: y';
  assert.equal(failedSourcesLine([err, 'stocks: RuntimeError: Alpaca keys not configured; crypto: URLError: y']),
    'Market sources failed: VIX history, crypto fear & greed, stock movers, crypto movers.');
  assert.equal(failedSourcesLine(['timeout']), 'Market source failed: market read.');
  const html = marketsPage({intel: {error: err}}, {error: 'stocks: RuntimeError: Alpaca keys not configured'}, {});
  assert.equal((html.match(/<p class="warn-line"[^>]*>Market sources failed: stock movers, VIX history, crypto fear &amp; greed, crypto movers\.<\/p>/g) || []).length, 1);
  assert.equal((html.match(/Alpaca keys not configured/g) || []).length, 1);  // once, in the line's title
  assert.doesNotMatch(html.replace(/title="[^"]*"/g, ''), /URLError|RuntimeError/);
});

test('the analyst read has one home on Markets: its call, then each reason with its sources, then what the desk did', () => {
  const read = {regime: {score: 3, label: 'neutral', computed_at: '2026-10-07T15:30:00Z'},
    today: {analyst_superseded: {changes: ['+ buy 39 NVDA', '− sell 186 BIL'], regime_then: -13, regime_now: 3, plan_at: '2026-10-07T15:20:00Z'}},
    mood: {headline: 'Stocks cautious', stance: 'neutral', for_us: [{symbol: 'NVDA', text: 'NVDA stays long into earnings'}, {sleeve: 'etf-sma-trend', text: 'trend sleeve holds'}]},
    session_summary: {analyst: {headline: 'Rates lead', summary: 'Neutral regime persists at -13.', freshness: 'fresh', accepted_at: '2026-10-07T15:00:00Z', model: 'gemini-test',
      sources: [{n: 1, headline: 'Nvidia raises guidance', url: 'https://example.test/nvda', source: 'Reuters', at: '2026-10-07T13:00:00Z'},
        {n: 2, headline: 'Incoming administration plans', url: 'javascript:alert(1)', source: 'Old wire', at: '2026-01-05T13:00:00Z'}],
      points: [{title: 'Nvidia guided up', detail: 'NVDA rose on guidance.', refs: [1]}, {title: 'Policy', detail: 'Tariff talk.', refs: [2]}, {title: 'Uncited', detail: 'No ref.', refs: []}]}}};
  const html = marketsPage({}, read, {});
  assert.equal((html.match(/id="analyst-call"/g) || []).length, 1);
  assert.match(html, /<h2 class="ac-call">Rates lead<\/h2>/);
  assert.match(html, /<p class="ac-who">Analyst read, written [^<]*IL \([^)]*ago\) · Gemini Test<\/p>/);
  assert.match(html, /Frozen text: its numbers are as of [^<]* IL; the tiles below are live\. Regime score <b>−13<\/b> when written, <b>\+3<\/b> now/, 'the frozen figure and the live one are both said, with their times');
  assert.match(html, /href="https:\/\/example\.test\/nvda"[^>]*>Nvidia raises guidance ↗<\/a> <small>Reuters · /);
  assert.match(html, /<li class="ac-ev old">[\s\S]*?old story/, 'a cited story older than three days is marked old');
  assert.doesNotMatch(html, /javascript:/, 'a served link that is not https is never an href');
  assert.match(html, /No source is cited for this point\./);
  const nvdaStep = html.match(/<li><details class="ac-step"><summary><p class="ac-pt"><b>Nvidia guided up\.<\/b>[\s\S]*?<\/details><\/li>/)[0];
  assert.match(nvdaStep, /<span class="ac-cnt" title="Sources cited">1 source<\/span><span class="ac-cnt act">desk acted<\/span><\/summary>/, 'a reason is one row: its title, detail, source count and whether the desk acted');
  assert.match(nvdaStep, /<b>Added to the plan<\/b>: buy 39 <a class="src-link" href="#desk\/NVDA">NVDA<\/a>/, 'the trade is linked to the reason that names its ticker');
  assert.match(nvdaStep, /<a class="src-link" href="#desk\/NVDA">NVDA<\/a> stays long into earnings/);
  const did = html.match(/<h3 class="ac-h">Other desk actions<\/h3>[\s\S]*?<\/ul>/)[0];
  assert.match(did, /Dropped from the plan<\/b> since the read \(plan of [^)]*\): sell 186 <a class="src-link" href="#desk\/BIL">BIL<\/a>/, 'an action no reason names is still listed once');
  assert.doesNotMatch(did, /NVDA/, 'a linked action is not listed twice');
  for (const gone of ['market-analyst-fold', 'id="market-analyst"', 'data-market-disclosure="analyst-read"', 'mk-today']) assert.ok(!html.includes(gone), gone);
});

test('plan changes parse into an order and a direction, or stay as written', () => {
  assert.deepEqual(parsePlanChange('+ buy 39 NVDA'), {op: 'added', side: 'buy', qty: '39', symbol: 'NVDA', text: 'buy 39 NVDA'});
  assert.equal(parsePlanChange('− sell 186 BIL').op, 'removed');
  assert.equal(parsePlanChange('+ buy 0.5 BTC/USD').symbol, 'BTC');
  assert.deepEqual(parsePlanChange('regime moved'), {op: 'changed', text: 'regime moved', symbol: null});
});

test('sectors say when their session is behind SPY (DA-BAR-LAG)', () => {
  const sector = session => ({symbol: 'XLK', session, ret_1d: 0.01, metrics: {ret_1d: {status: 'ok'}}});
  const read = session => ({sectors: [sector(session)], today: {leanings: [{asset: 'SPY', today_metric: {observed_session: '2026-11-10'}}]}});
  assert.match(marketSectorRow(read('2026-11-09')), /data-sector-lag>Sectors are behind SPY: their latest session is 9 Nov, SPY's is 10 Nov\./);
  assert.doesNotMatch(marketSectorRow(read('2026-11-10')), /data-sector-lag/);
});

// Row 13 of the 2026-11-12 UI review: the sector header read "2026-11-11 session".
test('a trading day reads "11 Nov", never the raw ISO date, in the sector header and the lag line', () => {
  const sector = {symbol: 'XLK', session: '2026-11-11', ret_1d: 0.01, metrics: {ret_1d: {status: 'ok', observed_at_basis: 'snapshot', observed_session: '2026-11-11'}}};
  const html = marketSectorRow({sectors: [sector]});
  assert.match(html, /11 Nov session/);
  assert.doesNotMatch(html.match(/<header class="v-bar">[\s\S]*?<\/header>/)[0], /2026-11-11/);
});

test('the regime panel says whether the mood (positioning) agrees with the trend (prices); a disagreement is amber', () => {
  assert.equal(moodAgreement({mood: {stance: 'risk_off'}, regime: {label: 'risk-off'}}), '<p class="cap" data-agree="true" title="The mood reads positioning; the regime reads prices">Mood agrees.</p>');
  assert.equal(moodAgreement({mood: {stance: 'risk_off'}, regime: {label: 'risk-on'}}), '<p class="cap warn" data-agree="false" title="The mood reads positioning; the regime reads prices">Mood disagrees: risk-off.</p>');
  assert.equal(moodAgreement({mood: {stance: 'neutral'}, regime: {label: 'unknown'}}), '');  // one side missing: nothing claimed
  assert.equal(moodAgreement({}), '');
  assert.match(marketRegimeCard({mood: {stance: 'risk_on'}, regime: {label: 'risk-on', score: 30}}), /data-regime-answer>[^<]*<\/p><p class="cap" data-agree="true"/);
});
