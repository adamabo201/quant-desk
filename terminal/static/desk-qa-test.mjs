// QA regressions for the Desk (PR #93): totals add up, the demo perps stay out, the analyst never feeds a fact,
// sorting and grouping keep every dollar, the timeline drops simulated money, and routing lands on the Desk.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';

const now = '2026-09-26T10:00:00Z';  // 13:00 in Israel
M.setNow(() => Date.parse(now));
const near = (a, b, msg) => assert.ok(Math.abs(a - b) < 1e-6, `${msg}: ${a} != ${b}`);
test('#687 idle trader heartbeat is omitted while failures, trade notes and neutral holdings news survive', () => {
  const activity = [
    {id:'idle',at:now,kind:'trader',message:'Trader: in_line'},
    {id:'raw-idle',at:now,kind:'trader',message:'in_line'},
    {id:'error',at:now,kind:'error',message:'Trader: in_line but account read failed'},
    {id:'note',at:now,kind:'trader',message:'Position mismatch requires reconciliation'},
    {id:'news',at:now,kind:'alert',message:'SPY: news on a holding',data:{venue:'alpaca',category:'news',symbols:['SPY']}},
  ];
  const tl = D.timeline({activity});
  assert.deepEqual(tl.map(x=>x.id),['tl-act-error','tl-act-note','tl-act-news']);
  assert.match(tl.find(x=>x.id==='tl-act-note').text,/Position mismatch requires reconciliation/);
});
test('#687 operational and unknown alerts remain visible warnings without inventing a risk classification', () => {
  const messages = [
    'Crypto session for 2026-09-26 has not executed by 01:10 UTC (last executed: 2026-09-25); the trader retries every minute',
    'Perps (OKX demo): BTC-USDT-SWAP reports no notional: only reducing orders until it does (the cap cannot count it)',
    'Perps (OKX demo): BTC-USDT-SWAP has no usable price: only reducing orders until valued',
    'Unknown alert producer',
  ];
  for (const message of messages) {
    const tl = D.timeline({activity:[{id:'operational',at:now,kind:'alert',message}]});
    assert.equal(tl[0].news,false);
    assert.equal(tl[0].level,'warn');
    const d = {accounts:{alpaca_strategy:{status:'current',equity:1000,asOf:now},positions_index:[]}};
    const br = D.briefing({desk:d,b:D.blotter(d),tl,next:[],system:{sources:[{name:'Account',status:'fresh'}]}});
    assert.equal(br.kpis.exceptions,0);
    assert.match(br.sentences.find(s=>s.k==='Attention').parts[0],/No material exceptions/);
  }
  for (const data of [undefined,{category:'news'},{category:'unexpected',venue:'alpaca',symbols:['SPY']}]) {
    assert.equal(D.timeline({activity:[{id:'unknown',at:now,kind:'alert',message:'SPY headline',data}]})[0].level,'warn');
  }
});
const desk = () => ({
  at: now,
  accounts: {
    alpaca_strategy: {status: 'current', asOf: now, equity: 100000, dayChangeUSD: -31.5},
    positions_index: [
      {symbol: 'SPY', asset_class: 'us_equity', side: 'long', qty: 17, market_value: 13113, cost_basis: 13055, unrealized_pl: 58, unrealized_intraday_pl: 4, owners: ['etf-sma-trend'], sl: null, current_price: 771.35},
      {symbol: 'BTCUSD', asset_class: 'crypto', side: 'long', qty: 0.07, market_value: 5929, cost_basis: 5966, unrealized_pl: -37, unrealized_intraday_pl: -1.06, owners: ['crypto-trend', 'crypto-trend-basket'], sl: 79379, current_price: 84056},
      {symbol: 'MSFT', asset_class: 'us_equity', side: 'long', qty: 3, market_value: 1549, cost_basis: 1549.32, unrealized_pl: -0.81, unrealized_intraday_pl: 0, owners: ['ai-ideas'], sl: null, current_price: 516.17},
    ],
    kalshi_demo: {at: now, balance: {total_usd: 861.93}, positions: [{ticker: 'KXPAYROLLS-26SEP-T100000', name: 'Will above 100000 jobs be added?', side: 'YES', contracts: 45, avg_price: 0.39, mark: 0.06, value: 2.7, pnl: -14.85, close_time: '2026-10-02T12:29:00Z'}]},
    okx_demo: {env: 'demo', at: now, equity: 5000, day_pl: null, open_pl: -0.4, keys: true, positions: [
      {symbol: 'BTC-USDT-SWAP', side: 'long', qty: 0.0035, avg: 83919.9, mark: 83980, value: 293.9, pnl: 0.21, owners: ['crypto-trend', 'crypto-trend-basket']},
      {symbol: 'ETH-USDT-SWAP', side: 'long', qty: 0.096, avg: 2687.02, mark: 2686.99, value: 257.95, pnl: -0.01, owners: ['crypto-trend']}]},
    ai_ideas: {ideas: {msft: {symbol: 'MSFT', venue: 'alpaca', status: 'open', side: 'long', entry_price: 516.44, stop_pct: 4, target_pct: 7, horizon_days: 10, horizon_from: '2026-09-25T15:16:10Z', thesis: 'news drift', sources: ['https://example.com/a']}}},
  },
  book: {exposure: [{underlying: 'BTC', net_usd: 6220, legs: [{venue: 'alpaca', alpha: 'crypto-trend', instrument: 'spot', usd: 5307}, {venue: 'alpaca', alpha: 'crypto-trend-basket', instrument: 'spot', usd: 622},
    {venue: 'okx', alpha: 'crypto-trend', instrument: 'perp', usd: 263}, {venue: 'okx', alpha: 'crypto-trend-basket', instrument: 'perp', usd: 31}]}]},
  ledger: {open: [{venue: 'alpaca', symbol: 'SPY', opened_at: '2026-09-25T14:41:40Z'}]},
  plan: {value: {session_at: '2026-09-28T10:00:00-04:00', orders: [{symbol: 'SPY', qty: '3', side: 'sell', sleeves: [{name: 'etf-sma-trend'}], why: 'trend'}],
    crypto: {session_at: '2026-09-27T00:10:00+00:00', orders: [{symbol: 'BTC/USD', side: 'buy', notional: '799.63', sleeves: [{name: 'crypto-trend'}], why: 'momentum'}]}}},
  kalshi_trading: {sources: {'KXPAYROLLS-26SEP-T100000': 'cross_venue'}},
  brief: {source: 'data', headline: 'Neutral'},
});
const analystOn = d => ({...d,
  analyst: {reviews: {at: '2026-09-26T06:00:00Z', summary: 'SELL EVERYTHING 999', items: [{symbol: 'SPY', verdict: 'exit', why: 'analyst opinion 12345'}]},
    ideas: {at: '2026-09-26T06:00:00Z', summary: 'Buy 777 NVDA', items: [{symbol: 'NVDA', sources: ['https://example.org/n']}]}},
  brief: {source: 'analyst', at: '2026-09-26T06:00:00Z', headline: 'Risk-off 4242', points: [{title: 'x', detail: 'opinion 31337'}], sources: [{url: 'https://example.net/s', headline: 'h'}]}});
const orders = [
  {symbol: 'BTC/USD', side: 'buy', status: 'filled', filled_qty: '0.0023', filled_avg_price: '84063', submitted_at: '2026-09-26T00:11:03Z', asset_class: 'crypto', tag: 'strategy'},
  {symbol: 'XTZ/USD', side: 'sell', status: 'filled', filled_qty: '228.7', filled_avg_price: '0.33', submitted_at: '2026-09-26T00:11:06Z', asset_class: 'crypto', tag: 'strategy'},
  {symbol: 'SPY', side: 'buy', status: 'filled', filled_qty: '1', filled_avg_price: '700', submitted_at: '2026-09-26T00:11:07Z', asset_class: 'us_equity', tag: 'probe'},  // probes are not sessions
];
const kord = (i, extra = {}) => ({at: `2026-09-26T07:3${i}:00Z`, kind: 'entry', scanner: 'crypto_fair', ticker: `KXBTC-26SEP2618-B8${i}000`, side: 'yes', contracts: 10, limit_price: 0.05, filled: 0, status: 'cancelled after 3 min, filled 0/10', edge: 0.03 + i / 1000, ...extra});
const activity = [
  {id: 's1', at: '2026-09-26T05:00:00Z', kind: 'sim', message: 'Paper book: bought 100 contracts, balance $12,345'},
  {id: 'c1', at: '2026-09-26T05:01:00Z', kind: 'scan', message: 'Scanned 400 markets'},
  {id: 'l1', at: '2026-09-26T05:02:00Z', kind: 'ledger', message: 'ledger sync'},
  {id: 'a1', at: '2026-09-26T05:03:00Z', kind: 'alert', message: 'BTC moved 5% in an hour'},
  {id: 'e1', at: '2026-09-26T05:04:00Z', kind: 'error', message: 'alpaca: order rejected'},
];

test('blotter: each venue total is the sum of its rows; no cross-account total is computed', () => {
  const b = D.blotter(desk());
  for (const g of b.groups) {
    near(g.value, g.rows.reduce((s, r) => s + r.value, 0), `${g.venue} value`);
    near(g.pnl, g.rows.reduce((s, r) => s + r.pnl, 0), `${g.venue} pnl`);
  }
  const okx = b.groups.find(g => g.venue === 'okx');
  assert.ok(okx.demo && okx.rows.length === 2);
  const real = b.groups.filter(g => !g.demo);
  assert.deepEqual(real.map(g => g.venue), ['alpaca', 'kalshi']);
  assert.ok(real.every(g => g.inTotal) && !okx.inTotal);
  assert.equal(b.total, undefined);
  assert.deepEqual(real.map(g => g.day), [4 - 1.06, null], 'Kalshi reports no day P&L: never a partial sum');
  // The OKX % of equity is of the demo USDT equity, never a total that mixes accounts.
  near(okx.size, 5000, 'okx size');
});

test('blotter view: the demo group is tagged, mixed totals are absent, Kalshi shows its question, MSFT shows stop and target', () => {
  const b = D.blotter(desk()), html = DV.blotterPanel(b, b.groups);
  const okxBody = html.match(/<tbody class="grp demo">[\s\S]*?<\/tbody><tbody class="grp desk-group-rows demo" id="rows-grp-okx">[\s\S]*?<\/tbody>/)[0];
  assert.match(okxBody, /OKX demo<\/span>[\s\S]*Demo account — not counted in results/);
  assert.equal((okxBody.match(/class="row pos nochart"/g) || []).length, 2, 'demo perps rows have no chart');
  assert.doesNotMatch(okxBody, /data-pos=/);
  assert.doesNotMatch(html, /<tfoot>|Total · Alpaca paper/);
  assert.match(html, /id="grp-alpaca"/);
  assert.match(html, /id="grp-kalshi"/);
  // Alpaca and Kalshi rows open the chart drawer.
  for (const r of b.rows.filter(x => !x.demo)) assert.match(html, new RegExp(`id="${r.id}" data-pos="${r.key.replace(/[|]/g, '\\|')}"`), r.id);
  const kal = b.rows.find(r => r.venue === 'kalshi');
  assert.match(kal.name, /Nonfarm payrolls above 100,000/);
  assert.doesNotMatch(kal.name, /KXPAYROLLS/);
  const kalRow = html.match(new RegExp(`<tr[^>]*id="${kal.id}"[\\s\\S]*?</tr>`))[0];
  assert.match(kalRow, /Nonfarm payrolls above 100,000/);
  assert.match(kalRow, /39¢/); assert.match(kalRow, /6\.0¢/);
  const msftRow = html.match(/<tr[^>]*id="pos-alpaca-msft"[\s\S]*?<\/tr>/)[0];
  assert.match(msftRow, new RegExp(M.price(516.44 * 0.96).replace('.', '\\.')));
  assert.match(msftRow, new RegExp(M.price(516.44 * 1.07).replace('.', '\\.')));
  assert.match(msftRow, />exit</);
});

test('by strategy: a shared position splits into parts that add back to the whole; no dollar is lost or double counted', () => {
  const d = desk(), b = D.blotter(d), g = D.blotterByStrategy(d, null, b);
  const real = g.filter(x => !x.demo);
  near(real.reduce((s, x) => s + x.value, 0), b.groups.filter(x => x.inTotal).reduce((s, x) => s + x.value, 0), 'strategy groups add to the real venues');
  const btc = real.flatMap(x => x.rows).filter(r => r.symbol === 'BTCUSD');
  assert.equal(btc.length, 2);
  assert.ok(btc.every(r => r.part));
  near(btc.reduce((s, r) => s + r.value, 0), 5929, 'BTC parts');
  assert.ok(btc.every(r => r.pct == null), 'a part carries no % of equity of the whole');
  assert.equal(g.at(-1).venue, 'okx');
  assert.ok(g.at(-1).rows.every(r => r.demo));
  const html = DV.blotterPanel(b, g, {group: 'strategy'});
  assert.match(html, /data-dgroup="strategy" aria-pressed="true"/);
  assert.match(html, /class="part"/);
  // A position no strategy owns is its own flagged group, not dropped.
  const d2 = desk(); delete d2.kalshi_trading;
  const g2 = D.blotterByStrategy(d2, null, D.blotter(d2));
  assert.ok(g2.find(x => x.orphan).rows.some(r => r.venue === 'kalshi'));
});

test('sorting: every column sorts both ways and missing values stay last', () => {
  const b = D.blotter(desk()), rows = b.rows.filter(r => !r.demo);
  for (const key of Object.keys(D.SORTS)) for (const dir of ['asc', 'desc']) {
    const out = D.sortRows(rows, {key, dir});
    assert.equal(out.length, rows.length, `${key} ${dir}`);
    const vals = out.map(D.SORTS[key]);
    const firstNull = vals.findIndex(v => v == null);
    if (firstNull >= 0) assert.ok(vals.slice(firstNull).every(v => v == null), `${key} ${dir}: nulls last`);
    const known = vals.filter(v => v != null);
    for (let i = 1; i < known.length; i++) {
      const c = typeof known[i] === 'string' ? known[i - 1].localeCompare(known[i]) : known[i - 1] - known[i];
      assert.ok(dir === 'asc' ? c <= 0 : c >= 0, `${key} ${dir} order`);
    }
  }
  assert.deepEqual(D.sortRows(rows, {key: 'stop', dir: 'asc'}).slice(0, 2).map(r => r.symbol), ['MSFT', 'BTCUSD']);  // nearest stop first
  const html = DV.blotterPanel(b, b.groups, {sort: {key: 'pnl', dir: 'asc'}});
  assert.match(html, /aria-sort="ascending"><button type="button" class="sort on" data-sort="pnl">/);
});

test('the AI analyst never feeds the briefing: the same payload with and without analyst text gives the same facts', () => {
  const run = d => {
    const b = D.blotter(d), tl = D.timeline({desk: d, activity, orders, korders: []}), next = D.nextActions(d, null, b);
    return D.briefing({desk: d, pulse: null, read: null, b, tl, next, system: {sources: [{name: 'x', status: 'fresh'}]}});
  };
  const plain = run(desk()), withAi = run(analystOn(desk()));
  assert.deepEqual(withAi, plain);
  const text = withAi.sentences.map(s => s.parts.join('')).join(' ');
  for (const w of ['999', '12345', '777', '4242', '31337', 'NVDA', 'SELL EVERYTHING', 'Risk-off']) assert.ok(!text.includes(w), w);
  // It shows in its own labelled panel instead.
  const ai = D.aiAnalyst(analystOn(desk()));
  assert.equal(ai.headline, 'Risk-off 4242');
  assert.deepEqual(ai.reviews.flagged.map(f => f.verdict), ['exit']);
  assert.match(DV.aiPanel(ai), /AI analyst[\s\S]*opinion/);
  assert.equal(D.aiAnalyst(desk()), null);
});

test('briefing: every sentence has a number outside its citations, and the figures are the blotter\'s', () => {
  const d = desk(), b = D.blotter(d), tl = D.timeline({desk: d, activity, orders, korders: [kord(1), kord(2)]}), next = D.nextActions(d, null, b);
  const br = D.briefing({desk: d, pulse: null, read: null, b, tl, next, system: {sources: []}});
  for (const s of br.sentences.filter(s => s.k !== 'Attention')) assert.match(s.parts.join(''), /\d/, s.parts.join(''));
  const all = br.sentences.map(s => s.parts.join('')).join(' ');
  const alp = b.groups.find(g => g.venue === 'alpaca');
  assert.ok(!br.attention.some(e => e.position === 'alpaca|MSFT'),'a stop more than 1% away is not a risk exception without ATR');
  assert.ok(all.includes('on Kalshi demo it sent 2 orders, none filled'));
  assert.ok(all.includes('1 error in this window'));
  // Each citation's number is in order and points at a unique id.
  assert.deepEqual(br.cites.map(c => c.n), br.cites.map((_, i) => i + 1));
  assert.equal(new Set(br.cites.map(c => c.id)).size, br.cites.length);
  // The rendered briefing has no sentence without a number (the cite badges excluded).
  const html = DV.briefingPanel(br);
  for (const s of html.match(/<span class="bf-s[^"]*">[^<]*/g)) assert.match(s.replace(/<[^>]*>/, ''), /\d/);
});

test('timeline: no simulated money, no scans; unclassified alerts warn, errors error; probes are not sessions; big Kalshi batches are capped', () => {
  const ks = [1, 2, 3, 4, 5, 6].map(i => kord(i, i === 2 ? {filled: 10, avg_price: 0.05, status: 'filled 10/10'} : {}));
  const tl = D.timeline({desk: desk(), activity, orders, korders: ks});
  const text = tl.map(x => `${x.text} ${x.why}`).join('\n');
  assert.doesNotMatch(text, /Paper book|\$12,345|Scanned|ledger sync/);
  assert.equal(tl.find(x => x.id === 'tl-act-a1').level, 'warn');
  assert.equal(tl.find(x => x.id === 'tl-act-e1').level, 'error');
  const ses = tl.filter(x => x.session);
  assert.equal(ses.length, 1);
  assert.equal(ses[0].session.sent, 2, 'the probe order is not part of the session');
  const batch = tl.find(x => x.id.startsWith('tl-kal-'));
  assert.equal(batch.kalshi.sent, 6); assert.equal(batch.kalshi.filled, 1); assert.equal(batch.kalshi.contracts, 10);
  assert.equal(batch.detail.length, 5);
  assert.match(batch.detail[0], /filled 10\/10/, 'filled orders are listed first');
  assert.equal(batch.detail[4], '+2 more unfilled (Execution)');
});

test('next: past items drop out, the plan is not listed twice, and times over 6 days away carry a date', () => {
  const d = desk(), b = D.blotter(d);
  const pulse = {now: {next: [
    {what: 'Crypto rebalance: 1 order', at: '2026-09-27T00:10:00+00:00', kind: 'bot'},
    {what: 'US open session: 1 order', at: '2026-09-28T14:00:00Z', kind: 'bot'},
    {what: '1 Kalshi event bet settle', at: '2026-10-02T12:29:00Z', kind: 'bot'},
    {what: 'Old macro', at: '2026-09-25T12:00:00Z', kind: 'macro'},
    {what: 'Core PCE', at: '2026-09-30T14:00:00Z', kind: 'macro'}]}};
  const next = D.nextActions(d, pulse, b);
  assert.deepEqual(next.map(n => n.id), ['nx-crypto', 'nx-okx', 'nx-us', 'nx-core-pce', 'nx-pos-kalshi-kxpayrolls-26sep-t100000', 'nx-pos-alpaca-msft']);
  assert.ok(next.every(n => Date.parse(n.at) >= Date.parse(now) - 60e3));
  assert.ok(next.find(n => n.id === 'nx-okx').demo);
  assert.equal(D.whenAt('2026-10-05T15:16:10Z'), 'Oct 5 18:16');
  assert.doesNotMatch(D.whenAt('2026-09-27T00:10:00Z'), /Oct|Sep/);
});

test('helpers: the reason split keeps nested parentheses, API errors lose their request dump', () => {
  assert.deepEqual(D.splitWhy('Filled buy 1 BTC (mid 2 (est), -0.1 bp)'), ['Filled buy 1 BTC', 'mid 2 (est), -0.1 bp']);
  assert.deepEqual(D.splitWhy('no reason'), ['no reason', '']);
  assert.deepEqual(D.splitWhy('f(x)'), ['f(x)', '']);
  assert.equal(D.cleanError('Kalshi demo: transfer $1 failed: kalshi demo POST /portfolio/x -> 400: {"error":{"code":"insufficient_balance"}}'),
    'Kalshi demo: transfer $1 failed: insufficient_balance (HTTP 400)');
  assert.equal(D.cleanError('plain failure'), 'plain failure');
});

test('routing: legacy book pages open Desk, Alpha opens Research, and current pages keep their hashes', () => {
  for (const h of ['#book', '#positions', '#portfolio', '#desk', '', '#nope', '#book/etf-sma-trend']) assert.equal(M.parseHash(h).page, 'desk', h);
  for (const p of ['markets', 'execution', 'research', 'system', 'settings']) assert.equal(M.parseHash(`#${p}`).page, p);
  assert.deepEqual(M.parseHash('#alpha'), {page: 'research', id: 'section:sleeves'});
  assert.deepEqual(M.parseHash('#alpha/etf-sma-trend'), {page: 'research', id: 'sleeve:etf-sma-trend'});
  assert.equal(M.PAGES[0].id, 'desk');
  assert.equal(M.keyAction({key: '1'}, M.parseHash('#alpha').page).page, 'desk');
});

test('#727 risk-only exceptions equal the complete Attention cited set and rank by ATR dollars', () => {
  const d=desk();d.accounts.kalshi_demo.positions=[];d.accounts.okx_demo.positions=[];
  const row=(symbol,mark,value,stop,extra={})=>({symbol,asset_class:'crypto',side:'long',qty:value/mark,current_price:mark,market_value:value,owners:['crypto-trend'],stops:[{sleeve:'crypto-trend',level:stop,trigger:'intraday',share_usd:value,blocked:false}],...extra});
  d.accounts.positions_index=[row('BTCUSD',100,5000,97),row('ETHUSD',100,4900,98),row('STALEUSD',100,50,80,{stale_quote:{last_trade_at:'2026-09-20T10:00:00Z'}}),row('BUYUSD',100,50,80)];
  d.book.risk={status:'current',ok_at:now,positions:[{symbol:'BTCUSD',atr_pct:.02},{symbol:'ETHUSD',atr_pct:.05}]};
  d.plan.value.orders=[];d.plan.value.crypto.orders=[{symbol:'BUY/USD',side:'buy',notional:5}];
  d.accounts.sleeves={'crypto-trend-basket':{unit:'usd',unfilled:[{symbol:'LDO/USD',target:246,sessions_unfilled:2},{symbol:'WIF/USD',target:238,sessions_unfilled:2}]}};
  d.alphas=[{id:'crypto-trend',risk:{kill_basis:'rule',drawdown:-.1,kill:-.25,used:.4,live:{used_est:.82}}}];
  const sources=[{job:'preview',name:'Preview',status:'restored'},{name:'Read',status:'running'},{name:'Late',status:'stale'},{job:'failed',name:'Failed',status:'error',error:'timeout'}];
  const b=D.blotter(d), br=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b),system:{sources},ordersComplete:true});
  assert.equal(br.kpis.exceptions,5);assert.equal(br.attention.length,5);
  assert.equal(br.kpis.stale,1);assert.equal(br.kpis.scheduled,1);
  assert.equal(br.attention[0].position,'alpaca|ETHUSD');
  assert.ok(br.attention.some(e=>e.text.includes('2 targets unfilled for more than one session ($484.00): LDO, WIF')));
  assert.deepEqual(new Set(br.attention.filter(e=>e.position).map(e=>e.position)),new Set(b.rows.filter(r=>r.exception).map(r=>r.key)));
  assert.deepEqual(new Set(br.sentences.find(s=>s.k==='Attention').cites),new Set(br.attention.flatMap(e=>e.cites)));
  const items=DV.attentionItems(br.attention,b.rows), page=DV.deskPage(d,{activity:[],orders:[],korders:[]});
  assert.equal(items.needs.length,0,'a stop, a stale mark, a kill, an unfilled target and a timeout are the bot\'s to handle');
  assert.equal(items.watching.length,5);
  assert.doesNotMatch(items.watching.map(i=>i.text+i.full).join(' '),/\bATR\b|trader pass/,'no jargon on the Desk lines');
  assert.match(page,/today\. 3 to watch\./,'nothing is claimed before the order and job records have loaded');
  assert.doesNotMatch(br.attention.map(e=>e.text).join(' '),/STALE|BUY|Preview|Read:/);
});

test('#788 portfolio facts lead the answer and visible risks; secondary details retain state keys', () => {
  const d=desk(),b=D.blotter(d),br=D.briefing({desk:d,b,tl:[],next:D.nextActions(d,null,b)}),html=DV.briefingPanel(br);
  assert.ok(html.indexOf('aria-label="Alpaca paper portfolio summary"')<html.indexOf('class="desk-answer"'));
  const primary=html.split('aria-label="Alpaca paper portfolio summary"')[1].split('</dl>')[0];
  assert.deepEqual([...primary.matchAll(/data-stat="(\w+)"/g)].map(m=>m[1]),['equity','cash','invested','day']);
  assert.match(html,/data-session-disclosure="desk-more-kpis"/);
  // Owner decision 2026-10-10: Next orders and Closest kill are open by default; a collapse keeps its session key.
  assert.match(html,/<details class="desk-more-kpis" data-session-disclosure="desk-more-kpis" open><summary>/);
  const opened=html.split('class="desk-more-kpis"')[1];
  assert.ok(opened.indexOf('data-stat="kill"')>0&&opened.indexOf('data-stat="next"')>0);
  assert.match(opened,/<details class="desk-cash-day" data-session-disclosure="desk-cash-day"><summary>Cash &amp; day P&amp;L breakdown<\/summary><p class="desk-detail">Cash:/);
  const page=DV.deskPage(d,{activity:[],orders:[],korders:[]});
  assert.match(page,/<details class="dk-more" data-session-disclosure="desk-more"><summary>Show more<\/summary>/);assert.match(page,/id="equity"/);
  assert.match(html,/Risk · paper[\s\S]*Unavailable[\s\S]*Paper book risk not served/);
  assert.match(DV.blotterPanel(b,b.groups,{desk:d}),/class="p1 n c-stop"/);
  assert.ok(br.answer.split(' · ').length<=4);assert.ok(br.answer.length<=155);
});
