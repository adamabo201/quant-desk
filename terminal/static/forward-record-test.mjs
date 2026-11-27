// Forward record (Alpha, #124/#137 fields), decision journal (System, /api/system `journal`) and the entity routes
// (SYNC-20260926-C12 on #122): rendering rules from docs/product/ui-spec.md.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as V from './v2-views.js';
import * as DV from './desk-view.js';
import * as D from './desk-model.js';
import {toData} from './v2-charts.js';
import * as C from './v2-charts.js';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
// The strategy list with one row open: the only place a sleeve's detail renders.
const sleeves = (d, ui = {}) => V.sleevesPanel(d, {...ui, open: ui.open ? M.sleeveKey(ui.open) : ui.open});

const at = '2026-09-26T16:00:00Z';
M.setNow(() => Date.parse(at));
const d1 = '2026-09-23T20:05:00Z', d2 = '2026-09-24T20:05:00Z', d3 = '2026-09-25T20:05:00Z';
const meta = (over = {}) => ({as_of: d3, source: 'valuations.jsonl (lab/fill_nav.py)', env: 'paper', basis: 'broker-confirmed', status: 'ok', ...over});
const sleeve = (ff = {}, over = {}) => ({
  id: 'etf-sma-trend', name: 'ETF trend', family: 'trend', edge: 'ETFs', hypothesis: 'h', venues: [{id: 'alpaca', role: 'execute'}], structure: 'single',
  state: 'PASS', allocation: 0.5, risk: {drawdown: -0.031, kill: -0.2, used: 0.155},
  forward: {n: 3, pnl: 0.021, t: 1.1, since: '2026-09-20T13:31:00Z', unit: 'return', basis: 'model', series: [[d1, 0], [d2, 0.01], [d3, 0.021]],
    meta: {as_of: d3, source: 'state.json runs (lab/live.py)', env: 'paper', basis: 'modelled', status: 'ok'}},
  forward_fill: {basis: 'fill', n: 3, available_n: 2, pnl: 0.012, pnl_at: d3, t: null, since: d1, unit: 'return', status: 'reconciled', reason: null,
    fees_total: 3.2, series: [[d1, 0], [d2, null], [d3, 0.012]], fill_nav: [[d1, 1], [d2, null], [d3, 1.012]], model_nav: [[d1, 1.0], [d2, 1.01], [d3, 1.021]], meta: meta(), ...ff},
  divergence: {latest: 0.009, unit: 'nav', series: [[d1, 0], [d2, null], [d3, 0.009]], meta: meta({basis: 'modelled'})},
  backtest: {holdout_sharpe: 0.9, t: 2, dsr: 0.9, expected: null}, gate: [], next: {text: 'rebalance'}, experiment: 'etf-sma-trend', ...over});
const desk = alphas => ({at, alphas, accounts: {alpaca_positions: [{symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 10, current_price: 500, market_value: 5000, unrealized_pl: 12, owners: ['etf-sma-trend']}]}});

test('an unavailable day is a gap: null stays null in every series and in the chart data, never 0 or the model value', () => {
  const s = M.fillChartSeries(sleeve());
  assert.deepEqual(s.fill, [[d1, 1], [d2, null], [d3, 1.012]]);
  assert.deepEqual(s.divergence, [[d1, 0], [d2, null], [d3, 0.009]]);
  assert.deepEqual(s.model, [[d1, 1.0], [d2, 1.01], [d3, 1.021]]);
  const data = toData(s.fill);
  assert.equal(data.length, 3);
  assert.deepEqual(Object.keys(data[1]), ['time']);  // whitespace: Lightweight Charts breaks the line here
  assert.equal(data[2].value, 1.012);
  assert.ok(M.useFillChart(sleeve()));
  // A leading unavailable day draws nothing (no point invented before the first real one).
  assert.deepEqual(toData([[d1, null], [d2, 1]]).map(p => 'value' in p), [true]);
});

test('every fill status renders as a chip, and the fill P&L never appears without its status and date', () => {
  for (const [status, label] of [['inception', 'INCEPTION'], ['reconciled', 'RECONCILED'], ['unavailable', 'UNAVAILABLE']]) {
    const r = M.forwardRecord(sleeve({status, reason: status === 'reconciled' ? null : `why ${status}`}));
    assert.equal(r.statusLabel, label);
    const html = V.forwardRecordFacts(sleeve({status, reason: status === 'reconciled' ? null : `why ${status}`}));
    const dd = html.match(/<dt>Actual value<\/dt><dd>(.*?)<\/dd>/s)[1];
    assert.match(dd, new RegExp(`<b class="st [^"]+"[^>]*>${label}</b>`));
    assert.match(dd, /\+1\.20%/);
    assert.match(dd, /on 25 Sept?</);
    if (status !== 'reconciled') assert.match(html, new RegExp(`<dt>Why</dt><dd[^>]*>why ${status}</dd>`));
  }
  // The latest day unavailable: the last available P&L reads as "last reconciled … on <its date>".
  assert.match(V.forwardRecordFacts(sleeve({status: 'unavailable', reason: 'order c1 still new', pnl_at: d1, pnl: 0})), /UNAVAILABLE<\/b> last reconciled .*0\.00%.*on 23 Sept?</s);
  // No reconciled day: no number at all.
  const none = V.forwardRecordFacts(sleeve({status: 'unavailable', pnl: null, pnl_at: null, available_n: 0, series: [[d1, null]], reason: 'no valuation records yet'}));
  assert.match(none, /UNAVAILABLE<\/b> <span class="muted">no reconciled day yet<\/span>/);
  // Anywhere the fill P&L shows, its status chip is in the same cell.
  const html = sleeves(desk([sleeve()]), {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  const cells = (html.match(/<dd>.*?<\/dd>/gs) || []).filter(c => c.includes('+1.20%'));
  assert.ok(cells.length >= 1);
  for (const c of cells) assert.match(c, /RECONCILED/);
  assert.match(html, /data-stat="fill" data-tip="Actual value[^"]*as of 25 Sept/);  // the sheet's cell: reconciled values only, with their date
});

test('days live, the kill rule and the distance to it on the model NAV', () => {
  const r = M.forwardRecord(sleeve());
  assert.equal(r.daysLive, 6);
  assert.equal(r.toKill.toFixed(3), '0.169');
  const html = V.forwardRecordFacts(sleeve());
  assert.match(html, /<dt>Live<\/dt><dd>6 days <small>since 20 Sept?<\/small>/);
  assert.match(html, /<dt>Loss limit<\/dt><dd>−20% drawdown · <span class="">16\.9 pts away<\/span> <small>model −3\.1%<\/small>/);
  assert.match(V.forwardRecordFacts(sleeve({}, {risk: {drawdown: -0.17, kill: -0.2, used: 0.85}})), /<span class="warn">3\.0 pts away/);
  // Missing PASS risk data cannot claim the rule is absent or supply a distance.
  assert.match(V.forwardRecordFacts(sleeve({}, {risk: {drawdown: -0.03, kill: null}})), /loss limit unavailable/);
  assert.match(V.forwardRecordFacts(sleeve()), /<dt>Records<\/dt><dd>2 of 3 reconciled <small>1 day unavailable \(gaps\)<\/small>/);
});

test('Kill basis: a forward record shows none only when proven and never invents a distance', () => {
  for (const [risk, expected] of [
    [{drawdown: -0.03, kill: null, kill_basis: 'none'}, 'none'],
    [{drawdown: -0.03, kill: null, kill_basis: 'rule'}, 'loss limit unavailable'],
    [{drawdown: -0.03, kill: null, kill_basis: 'unavailable'}, 'loss limit unavailable'],
    [{drawdown: -0.03, kill: '-0.2', kill_basis: 'none'}, 'loss limit unavailable'],
  ]) {
    const html = V.forwardRecordFacts(sleeve({}, {risk}));
    assert.ok(html.includes(`<dt>Loss limit</dt><dd>${expected}</dd>`));
    assert.doesNotMatch(html, /pts away/);
    assert.match(html, /drives the loss limit/);
  }
  const known = V.forwardRecordFacts(sleeve({}, {risk: {drawdown: -0.03, kill: -0.2, used: 0.15, kill_basis: 'rule'}}));
  assert.match(known, /−20% drawdown.*17\.0 pts away.*model −3\.0%/);
});

test('meta lines: freshness and failure come from meta only; every status is shown', () => {
  const ok = V.metaNote('fill NAV', meta());
  assert.match(ok, /^<p class="v-empty">fill NAV: paper · broker-confirmed · valuations\.jsonl \(lab\/fill_nav\.py\) · as of 25 Sept? 23:05 IL \(20h ago\)<\/p>$/);
  for (const status of ['stale', 'failed', 'missing']) {
    const html = V.metaNote('fill NAV', meta({status, reason: `r-${status}`}));
    assert.match(html, /class="v-empty warn-line"/);
    assert.match(html, new RegExp(`${status}: r-${status}`));
  }
  assert.match(V.metaNote('x', null), /warn-line.*no meta served/);
  // An estimated input (a scheduled fee, a pro-rata seed) is said on the line: the basis is never read as confirmed.
  const est = V.metaNote('fill NAV', meta({basis: 'modelled', basis_reason: 'fees estimated (schedule 25 bp) on 2 valuations: the account reported none'}));
  assert.match(est, /fill NAV: paper · modelled \(fees estimated \(schedule 25 bp\) on 2 valuations: the account reported none\) · valuations/);
  assert.doesNotMatch(est, /broker-confirmed/);
  const failed = sleeves(desk([sleeve({meta: meta({status: 'failed', reason: 'valuation records unreadable: OSError'})})]), {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  assert.match(failed, /warn-line"[^>]*>actual value: .*failed: valuation records unreadable: OSError/);
});

test('the open sleeve draws the model-vs-fill chart; other alphas keep the forward P&L chart and no record block', () => {
  const html = sleeves(desk([sleeve()]), {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  assert.match(html, /class="chart ch-cross" data-chart="alpha" data-id="etf-sma-trend"/);
  assert.match(html, /<h3>Forward record<\/h3>/);
  assert.match(html, /a gap is a day that could not be reconciled, never 0\./);
  assert.equal((html.match(/<dt>Rule<\/dt>/g) || []).length, 1);  // one home: the sheet's loss limit block
  assert.equal((html.match(/<dt>Loss limit<\/dt>/g) || []).length, 0);
  const scanner = sleeve({}, {id: 'crypto_fair', state: 'DEMO', forward_fill: null, divergence: null,
    forward: {n: 5, pnl: 1, unit: 'USD per contract', series: [[d1, 0], [d2, 1], [d3, 1]]}});
  const s = sleeves(desk([scanner]), {open: 'crypto_fair', venue: 'all', state: 'all'});
  assert.doesNotMatch(s, /<h3>Forward record<\/h3>|ch-cross/);
  assert.match(s, /class="chart ch-alpha"/);
  assert.equal(M.forwardRecord(scanner), null);
});

test('the Alpha row links each position to its Desk row (#desk/<symbol>)', () => {
  const html = sleeves(desk([sleeve()]), {open: 'etf-sma-trend', venue: 'all', state: 'all'});
  assert.match(html, /<a href="#desk\/SPY" title="SPY on Alpaca: its row on Desk">SPY → Desk<\/a>/);
  const many = Array.from({length: 8}, (_, i) => ({symbol: `S${i}`, venue: 'alpaca'}));
  const links = V.positionLinks(many);
  assert.equal((links.match(/href="#desk\/S\d"/g) || []).length, V.POSITION_LINKS);
  assert.match(links, /\+2 more → Desk/);
  assert.equal(V.positionLinks([]), '');
});

test('routes: canonical #page/id, ids encoded and decoded by the parser', () => {
  assert.equal(M.routeFor('alpha', 'etf-tsmom-ls'), '#research/sleeve%3Aetf-tsmom-ls');
  assert.equal(M.routeFor('position', 'BTC/USD'), '#desk/BTC%2FUSD');
  assert.equal(M.routeFor('journal'), '#trades/journal');
  assert.equal(M.routeFor('alpha', ''), null);
  assert.deepEqual(M.parseHash(M.routeFor('position', 'BTC/USD')), {page: 'desk', id: 'BTC/USD'});
  assert.deepEqual(M.parseHash(M.routeFor('alpha', 'crypto_fair')), {page: 'research', id: 'sleeve:crypto_fair'});
  assert.deepEqual(M.parseHash('#system/journal'), {page: 'pnl', id: null});  // the Journal moved to Trades
  assert.equal(M.legacyRedirect('#system/journal'), '#trades/journal');
  assert.deepEqual(M.parseHash('#positions'), {page: 'desk', id: null});  // a v1 bookmark still lands
});

test('Desk: the strategy cell links each owner to Alpha; the row carries its route id', () => {
  const html = DV.ownerLinks({owners: ['etf-sma-trend', 'etf-tsmom-ls'], strategy: 'x'});
  assert.match(html, /<a href="#research\/sleeve%3Aetf-sma-trend" data-req title="etf-sma-trend: its record on Research">/);
  assert.match(html, /<a href="#research\/sleeve%3Aetf-tsmom-ls" data-req/);
  assert.match(DV.ownerLinks({owners: [], strategy: 'none', orphan: true}), /^<span class="warn"[^>]*>none<\/span>$/);
  const page = DV.deskPage(desk([sleeve()]), {pulse: null, activity: [], orders: [], korders: []}, {});
  assert.match(page, /<tr class="row pos[^"]*" id="pos-alpaca-spy"[^>]* data-id="SPY"(?:\s[^>]*)?>/);
  assert.match(page, /href="#research\/sleeve%3Aetf-sma-trend" data-req/);
});

const system = (journal, extra = {}) => ({sources: [], marketdata: {health: []}, journal, ...extra});
const entry = (kind, as_of, over = {}) => ({kind, text: `${kind} ${as_of}`, detail: `detail ${kind}`, related: null,
  meta: {as_of, source: 'src', basis: 'observed', status: 'ok', link: 'https://github.com/example-owner/polymarket-research-desk/blob/main/AGENTS.md#L36'}, ...over});

test('journal: one dated line per entry with its evidence and record; minor rows and repeated releases fold; failures are said', () => {
  const entries = [entry('decision', '2026-09-26', {related: {kind: 'alpha', id: 'etf-tsmom-ls'}}), entry('kill', '2026-09-26T00:10:00Z', {related: {kind: 'alpha', id: 'crypto-trend'}}),
    entry('release', '2026-09-26T15:51:00Z'), entry('rule', null, {meta: {as_of: null, source: 'lab/trading/live.py', basis: 'observed', status: 'missing', reason: 'the rule carries no decision date'}}),
    ...Array.from({length: 11}, (_, i) => entry('release', `2026-09-2${i % 5}T10:00:00Z`))];
  const html = V.journalPanel(system({meta: {as_of: at, source: 'lab/desk/journal.py', basis: 'observed', status: 'ok'}, parts: {kills: {status: 'failed', reason: 'OSError: state'}}, entries}));
  assert.match(html, /id="journal"/);
  assert.match(html, /<b class="st st-k-decision">DECISION<\/b><span class="ev" title="detail decision">Decision 2026-09-26<\/span><a href="#research\/sleeve%3Aetf-tsmom-ls">record<\/a><a href="https:\/\/github\.com\/[^"]+AGENTS\.md#L36" target="_blank" rel="noopener"/);
  assert.match(html, /<span class="t"[^>]*>26 Sept?<\/span>/);  // a decision is a date
  assert.match(html, /<span class="t"[^>]*>26 Sept? 03:10<\/span><b class="st st-kill">LOSS LIMIT<\/b>/);  // Israel time
  assert.match(html, /<b class="st st-warn" title="the rule carries no decision date">MISSING<\/b>/);
  assert.match(html, /<span class="t" title="the rule carries no decision date">no time<\/span>/);
  assert.match(html, /<details class="sys-more"><summary class="muted">5 minor hidden — show<\/summary>/);
  assert.equal((html.split('<details')[0].match(/RELEASE/g) || []).length, 1);  // only the newest release leads
  assert.match(html, /warn-line">journal kills failed: OSError: state/);
  assert.match(html, /journal: observed · lab\/desk\/journal\.py · as of 26 Sept? 19:00 IL/);
  const released = V.journalPanel(system({meta: {status: 'ok'}, parts: {}, entries: [entry('release', '2026-10-23T17:15:00Z', {text: 'Release 2026-10-23 17:15: 26 PRs'})]}));
  assert.match(released, /<b class="st st-pass">RELEASE<\/b><span class="ev"[^>]*>26 PRs<\/span>/);  // the IL row time stands alone
  assert.match(released, /<li class="short">/);
  assert.match(V.journalPanel(system(undefined)), /not served yet: <code>journal<\/code>/);
  assert.match(V.journalPanel(system({meta: {status: 'ok'}, parts: {}, entries: []})), /No decisions, loss limits or releases recorded\./);
  assert.match(V.journalPanel(system({meta: {as_of: at, source: 'lab/desk/journal.py', status: 'failed', reason: 'boom'}, parts: {}, entries: []})), /warn-line"[^>]*>journal: lab\/desk\/journal\.py · failed: boom/);
  assert.match(V.systemPage(system({meta: {status: 'ok'}, parts: {}, entries})), /<section class="v-panel wide" id="journal">/);
});

test('roster uses reconciled fill NAV and labels model fallback, scanner mean and AI net separately', () => {
  const a=sleeve({status:'reconciled',pnl:-.0299,pnl_at:d3});
  assert.equal(M.forwardHeadline(a).text,'−2.99% fill');assert.match(M.forwardHeadline(a).title,/Planned value \+2.10% drives loss limits/);
  a.forward_fill.status='unavailable';assert.equal(M.forwardHeadline(a).text,'+2.10% model');
  const scanner={id:'crypto_fair',forward:{pnl:-34.86,n:7160,t:-2.5,unit:'USD per contract'}};
  assert.equal(M.forwardHeadline(scanner,{scorecards:{crypto_fair:{mean_pnl:-.0049}}}).text,'−0.49¢/ct · — events / 7160 ct');
  scanner.forward.mean=null;assert.equal(M.forwardHeadline(scanner,{scorecards:{crypto_fair:{mean_pnl:-.0049}}}).text,'mean unavailable · — events / 7160 ct');
  const ai={id:'ai-ideas',family:'ai',forward:{unit:'return',pnl:-.0025,return_basis:'net P&L over today’s budget',usd:{gross:30,costs:4.21,realized:25.79,open:-38,net:-12.21,budget:4872.34}}};
  assert.equal(M.forwardHeadline(ai).text,'−0.25% · −$12.21 net');
  assert.equal(M.forwardHeadline(ai).secondary,'Closed +$30.00 − costs $4.21 = +$25.79 realized; open −$38.00; net −$12.21 on a $4,872 budget');
  ai.forward.usd.net=null;ai.forward.usd.open=null;ai.forward.pnl=null;assert.match(M.forwardHeadline(ai).text,/return unavailable · net unavailable/);assert.match(M.forwardHeadline(ai).secondary,/open unavailable; net unavailable/);
});


test('Research roster preserves open-only AI money while the answer stays compact', () => {
  const usd=(open,net)=>({gross:0,costs:0,realized:0,open,net,budget:5000});
  const ai={id:'ai-ideas',family:'ai',name:'AI ideas',state:'AI',forward:{unit:'return',n:0,n_closed:0,n_open:1,pnl:-.0076,usd:usd(-38,-38)}};
  assert.match(M.forwardHeadline(ai).text,/−0\.76% · −\$38.00 net/);
  assert.equal(M.researchForwardAnswer({alphas:[ai]}).at(-1).text,'AI ideas: 0 closed, too few to judge');
  ai.forward.pnl=null;ai.forward.usd=usd(null,null);
  assert.equal(M.forwardHeadline(ai).value,null);assert.match(M.forwardHeadline(ai).title,/net unavailable/);
  ai.forward.pnl=0;ai.forward.usd=usd(0,0);assert.equal(M.forwardHeadline(ai).value,0);
});


test('the forward headline keeps the fill amount and its own valuation date whatever the source freshness', () => {
  for (const [source, , amount] of [
    [meta({status:'stale',reason:'latest record 13 days old'}),'STALE','+1.20% fill','latest record 13 days old'],
    [meta({status:'failed',reason:'valuation read failed <OSError>'}),'SOURCE FAILED','+2.10% model','valuation read failed &lt;OSError&gt;'],
    [meta({status:'missing',reason:'valuation file absent'}),'SOURCE MISSING','+1.20% fill','valuation file absent'],
    [null,'FRESHNESS UNKNOWN','+1.20% fill','no freshness status served'],
    [{},'FRESHNESS UNKNOWN','+1.20% fill','no freshness status served'],
  ]) {
    const a=sleeve({meta:source});
    const f=M.forwardHeadline(a);
    assert.equal(f.text,amount);assert.equal(f.fillAt,d3);assert.equal(f.degraded,true);
  }
});

test('an unavailable fill record falls back to the model amount and keeps its last valuation date', () => {
  const f=M.forwardHeadline(sleeve({status:'unavailable',pnl_at:d1,reason:'latest session could not reconcile'}));
  assert.equal(f.text,'+2.10% model');assert.equal(f.fillAt,d1);assert.equal(f.degraded,true);
});

test('scanner demo fills lead, with event/contract signal sample and no sub-ten-event t', () => {
  const a={id:'test-scanner',name:'Test scanner',state:'DEMO',venues:[],forward:{unit:'USD per contract',pnl:7.4,mean:.024,n:34,events:9,t:8,
    signals:{n:34,events:9,mean:.024,t:8},fills:{trades:8,net_usd:-22.14,fees_usd:1.2}}};
  const f=M.forwardHeadline(a); assert.equal(f.text,'−$22.14 on 8 demo trades');
  assert.match(f.secondary,/Signals: \+2\.40¢\/ct · 9 events \/ 34 ct/); assert.match(f.title,/insufficient events for t/);
  assert.doesNotMatch(sleeves({alphas:[a]},{open:'test-scanner',venue:'all',state:'all'}),/<dt>t-stat<\/dt>/);
  a.forward.events=10;a.forward.signals.events=10;
  assert.match(sleeves({alphas:[a]},{open:'test-scanner',venue:'all',state:'all'}),/<dt>t-stat<\/dt><dd>\+8\.0 /);
  assert.equal(M.fwdPnl({unit:'USD per $1 set',pnl:120,mean:.02}),'+$0.02/set');
  assert.equal(M.fwdPnl({unit:'return per $1 notional',pnl:120,mean:.02}),'+2.0%/$1');
  assert.equal(M.fwdPnl({unit:'return per $1 notional',pnl:120}),'mean unavailable');
});

test('known demo trades with unavailable net never fall back to a signal-profit headline', () => {
  const a={id:'scanner',forward:{unit:'USD per contract',mean:.4,n:100,events:20,fills:{trades:8,net_usd:null}}};
  const f=M.forwardHeadline(a); assert.equal(f.text,'Net unavailable on 8 demo trades');assert.equal(f.value,null);
  assert.match(f.secondary,/Signals: \+40\.00¢\/ct/);assert.doesNotMatch(f.text,/40|¢/);
});


// #764 current journal/risk references, independent of the dated fill/model history.
const killDesk = () => {
  const a=sleeve({}, {risk:{drawdown:Math.round((1.10/1.20-1)*1e6)/1e6,kill:-.20,kill_level:.96,kill_basis:'rule',as_of:d3}});
  const d=desk([a]);d.accounts.alpaca_strategy={status:'current',asOf:at};
  d.bot={...d.bot,liveness:{basis:[{job:'account',status:'fresh',last_ok_at:at}]}};
  d.accounts.sleeves={[a.id]:{nav:1.10,peak:1.20,updated:d3,nav_basis:'model'}};
  return d;
};
const killRef=d=>M.modelKillReference(d.alphas[0],d);

test('#764 current model kill uses the saved peak, never the drawdown fraction or truncated chart peak',()=>{
  const d=killDesk(),ref=killRef(d);
  assert.equal(ref.status,'available');assert.ok(Math.abs(ref.level-.96)<1e-12);assert.ok(Math.abs(ref.cumulative+.04)<1e-12);
  assert.equal(ref.at,d3);assert.match(ref.label,/Current planned-value loss limit.*2026-09-25/);
  d.alphas[0].forward.meta.as_of=d1;
  assert.equal(killRef(d).status,'available','history and account journal reads can have different timestamps');
  d.alphas[0].risk.as_of='2026-09-25T20:05:00+00:00';
  assert.equal(killRef(d).status,'available','equivalent instants match');
  d.alphas[0].risk.kill_level=1;
  assert.equal(killRef(d).cumulative,0,'a zero cumulative boundary is a valid value');
});

test('#2363 the loss limit and the fill line are read from the served fields, never recomputed from the journal or the return',()=>{
  const d=killDesk();
  d.accounts.sleeves['etf-sma-trend'].peak=9;d.accounts.sleeves['etf-sma-trend'].nav=9;d.alphas[0].risk.drawdown=-.5;
  assert.ok(Math.abs(killRef(d).level-.96)<1e-12,'risk.kill_level is the one source of the boundary');
  const a=sleeve({series:[[d1,0],[d2,0.5],[d3,0.7]]});
  assert.deepEqual(M.fillChartSeries(a).fill,[[d1,1],[d2,null],[d3,1.012]],'the NAV level is forward_fill.fill_nav, not 1 + series');
  assert.equal(D.killUsed({drawdown:-.05,kill:-.25}),null,'the share used is risk.used, never drawdown / kill');assert.equal(D.killUsed({used:.2}),.2);
  const src=readFileSync(new URL('./v2-model.js',import.meta.url),'utf8');
  assert.doesNotMatch(src,/journal\.peak|journal\.nav\s*\/|1\s*\+\s*v\b/);
});

test('#764 invalid or unreadable model/rule inputs keep an explicit unavailable reason',()=>{
  const bad=[
    d=>delete d.accounts.sleeves,
    d=>d.accounts.sleeves['etf-sma-trend'].nav_basis='fills',
    d=>d.alphas[0].risk.kill_level=null,
    d=>d.alphas[0].risk.kill_level='.96',
    d=>d.alphas[0].risk.kill_level=0,
    d=>d.accounts.sleeves['etf-sma-trend'].updated='2026-02-30T20:05:00Z',
    d=>d.alphas[0].risk.as_of=d2,
    d=>d.alphas[0].risk.kill_basis='unavailable',
    d=>d.alphas[0].risk.kill=-1,
    d=>d.alphas[0].risk.kill=0,
    d=>d.alphas[0].risk.kill='-.20',
    d=>d.accounts.alpaca_strategy.status='failed',
    d=>d.accounts.alpaca_strategy.error='read failed',
    d=>d.accounts.alpaca_strategy.restored={ok_at:d3},
    d=>delete d.bot.liveness,
    d=>d.bot.liveness.basis=[],
    d=>d.bot.liveness.basis[0].status='stale',
    d=>d.bot.liveness.basis[0].status='error',
    d=>d.bot.liveness.basis.push({...d.bot.liveness.basis[0]}),
    d=>delete d.accounts.alpaca_strategy.asOf,
    d=>d.accounts.alpaca_strategy.asOf=d1,
    d=>d.accounts.sleeves['etf-sma-trend'].updated=d.alphas[0].risk.as_of='2027-01-01T00:00:00Z',
    d=>d.alphas[0].forward.basis='fills',
    d=>d.alphas[0].forward.meta.status='failed',
    d=>d.alphas[0].forward.meta.as_of='2027-01-01T00:00:00Z',
  ];
  for(const mutate of bad){const d=killDesk();mutate(d);const ref=killRef(d);assert.equal(ref.status,'unavailable',String(mutate));assert.ok(ref.reason);assert.equal(ref.level,null);}
  const d=killDesk();
  assert.equal(M.modelKillReference(d.alphas[0],d,{readFailed:true}).status,'unavailable');
  d.bot.liveness.basis[0].status='running';
  assert.equal(killRef(d).status,'available','a current in-flight account read retains its valid served basis');
});

const withKillCharts=fn=>{
  const oldL=globalThis.LightweightCharts,oldRAF=globalThis.requestAnimationFrame,charts=[];
  globalThis.requestAnimationFrame=f=>f();
  globalThis.LightweightCharts={LineSeries:'line',BaselineSeries:'baseline',createChart:(el,opts)=>{
    const c={el,opts,series:[],removed:false,remove(){this.removed=true;},timeScale:()=>({fitContent(){}}),panes:()=>[]};
    c.addSeries=(type,options,pane=0)=>{
      const s={type,options,pane,priceLines:[],setData(data){this.data=data;},applyOptions(o){Object.assign(this.options,o);},createPriceLine(o){this.priceLines.push(o);return o;}};
      c.series.push(s);return s;
    };charts.push(c);return c;
  }};
  try{fn(charts);}finally{C.destroyCharts();globalThis.LightweightCharts=oldL;globalThis.requestAnimationFrame=oldRAF;}
};
const killLines=c=>c.series.flatMap(s=>s.priceLines.filter(l=>l.title.startsWith('Current planned-value loss limit')).map(line=>({s,line})));

test('#764 model boundary stays in the main pane and its autoscale preserves fill gaps and divergence',()=>withKillCharts(charts=>{
  const d=killDesk(),a=d.alphas[0];C.alphaChart({},a,d);
  const c=charts.at(-1),[{s,line}]=killLines(c);
  assert.equal(s.options.title,'model');assert.equal(s.pane,0);assert.ok(Math.abs(line.price-.96)<1e-12);
  assert.equal(c.series.find(s=>s.options.title==='fill').data[1].value,undefined);
  assert.equal(c.series.find(s=>s.options.title==='model − fill').data[1].value,undefined);
  assert.equal(c.series.find(s=>s.pane===1).priceLines.filter(l=>l.title).length,0);
  const bounds=s.options.autoscaleInfoProvider(()=>({priceRange:{minValue:1,maxValue:1.03}}));
  assert.ok(Math.abs(bounds.priceRange.minValue-.96)<1e-12);assert.equal(bounds.priceRange.maxValue,1.03);
  delete a.forward_fill;delete a.divergence;C.destroyCharts();C.alphaChart({},a,d);
  assert.ok(Math.abs(killLines(charts.at(-1))[0].line.price+.04)<1e-12,'return fallback is NAV minus one');
}));

test('#764 non-model charts never acquire a kill boundary; supported charts disclose missing evidence',()=>withKillCharts(charts=>{
  for(const [id,unit,basis] of [['ai-ideas','return','fills'],['crypto_fair','USD per contract','scorecard']]) {
    const d=killDesk(),a=d.alphas[0];Object.assign(a,{id,forward_fill:null,family:id==='ai-ideas'?'ai':a.family});Object.assign(a.forward,{unit,basis});
    C.alphaChart({},a,d);assert.equal(killLines(charts.at(-1)).length,0);
    assert.doesNotMatch(sleeves(d,{open:id,venue:'all',state:'all'}),/Loss limit line/);
  }
  C.equityChart({}, {points:[[d1,100],[d3,110]]});assert.equal(killLines(charts.at(-1)).length,0);
  C.researchChart({}, {equity:[[d1,1],[d3,1.1]],benchmark_equity:[[d1,1],[d3,1.05]]});assert.equal(killLines(charts.at(-1)).length,0);
  const d=killDesk();let html=sleeves(d,{open:'etf-sma-trend',venue:'all',state:'all'});
  assert.match(html,/Loss limit line: 0\.960 planned value/s);assert.match(html,/not drawn back in time.*broker/s);assert.match(html,/as of <span title="[^"]+">\d+ \w+ \d\d:\d\d IL<\/span>/);
  assert.match(sleeves(d,{open:'etf-sma-trend',venue:'all',state:'all',chartContext:{readFailed:true}}),/Loss limit line unavailable: current account read unavailable/);
  delete d.accounts.sleeves;html=sleeves(d,{open:'etf-sma-trend',venue:'all',state:'all'});
  assert.match(html,/Loss limit line unavailable/);assert.match(html,/a gap is a day that could not be reconciled/);
}));

test('#764 actual Research chart caller passes source context and refresh/navigation discard old references',()=>withKillCharts(charts=>{
  const source=readFileSync(new URL('./v2.js',import.meta.url),'utf8');
  const mount=source.slice(source.indexOf('function alphaChartContext()'),source.indexOf('// ---------------------------------------------------------------- selection and rows'));
  const render=source.slice(source.indexOf('function render() {'),source.indexOf('function markSecondaryFailures()'));
  const d=killDesk(),ui={page:'research',id:null,open:{research:'sleeve:etf-sma-trend'}},noop=()=>{};
  let element={dataset:{chart:'alpha',id:'etf-sma-trend'}},enabled=true;
  const page={set innerHTML(v){element={dataset:{chart:'alpha',id:'etf-sma-trend'}};},setAttribute:noop,querySelectorAll:s=>s==='[data-chart]'&&enabled?[element]:[]};
  const env={M,C,ui,data:{desk:d},failures:{},$:id=>id==='page'?page:{hidden:true},document:{querySelectorAll:()=>[],activeElement:null},window:{scrollY:240,scrollTo:noop},
    sessionAccess:{ended:false},location:{hash:'#research/sleeve%3Aetf-sma-trend'},signInHref:()=>'/login',renderHeader:noop,readEvidenceLookupDraft:()=>null,
    W:{disclosureContext:()=>null,captureDisclosures:noop,restoreDisclosures:noop},renderedDisclosureKey:null,renderedGuidePage:'research',pageHtml:()=>'',
    restorePageDisclosures:noop,refreshMarketContext:noop,restoreEvidenceLookupDraft:noop,navigationWaiting:()=>false,pending:new Set(),fitSpans:noop,applySelection:noop,renderWorkspace:noop,
    markSecondaryFailures:noop,loadMarketPrice:noop,loadMarketPanel:noop,chartIsOpen:()=>false,revealTarget:noop,navigationButton:noop,restoreNavigationContext:noop,rememberNavigation:noop,forwardReferenceReader:{select:noop},activeForwardReference:()=>null,loadForwardReference:noop,moveTabPill:noop,renderedView:null,Motion:{mountSegments:noop,tickNumbers:noop,pageEnter:noop},console:{error:e=>{throw e;}}};
  runInNewContext(mount+render+';render();',env);assert.ok(Math.abs(killLines(charts.at(-1))[0].line.price-.96)<1e-12);
  d.bot.liveness.basis[0].status='stale';runInNewContext('render();',env);
  assert.equal(killLines(charts.at(-1)).length,0,'direct Research uses the current payload account freshness');
  d.bot.liveness.basis=[];runInNewContext('render();',env);
  assert.equal(killLines(charts.at(-1)).length,0,'missing account basis is unavailable');
  d.bot.liveness.basis=[{job:'account',status:'error'}];runInNewContext('render();',env);
  assert.equal(killLines(charts.at(-1)).length,0);
  env.data.sources={sources:[{job:'account',status:'error',error:'old cached read'}]};
  env.data.system={sources:[{job:'account',status:'stale'}]};
  d.bot.liveness.basis=[{job:'account',status:'fresh',last_ok_at:at}];runInNewContext('render();',env);
  assert.ok(Math.abs(killLines(charts.at(-1))[0].line.price-.96)<1e-12,'a fresh Desk poll restores the boundary without leaving Research');
  d.alphas[0].risk.kill=-.25;d.alphas[0].risk.kill_level=.9;runInNewContext('render();',env);
  assert.ok(charts[0].removed);assert.ok(Math.abs(killLines(charts.at(-1))[0].line.price-.90)<1e-12);
  env.failures.desk='offline';runInNewContext('render();',env);assert.equal(killLines(charts.at(-1)).length,0);assert.ok(charts.at(-2).removed);
  delete env.failures.desk;delete d.accounts.sleeves;runInNewContext('render();',env);assert.equal(killLines(charts.at(-1)).length,0);
  enabled=false;ui.page='markets';runInNewContext('render();',env);assert.ok(charts.every(c=>c.removed));
}));


test('isPaused follows the venue-aware alpha pause, not the plan list of every venue (#2749)', () => {
  const desk = {plan: {value: {limits: {sleeve_pauses: {'crypto-trend': {venue: 'alpaca'}}}}}};
  assert.equal(M.isPaused({id: 'crypto-trend', paused: null}, desk), false);
  assert.equal(M.isPaused({id: 'crypto-trend', paused: {by: 'user'}}, desk), true);
  assert.equal(M.isPaused({id: 'x', state: 'paused'}, desk), true);
});
