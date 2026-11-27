// #538 slice S2: Settings concentration. The page keeps one line per setting (setting, value); the default, where it
// changes and the doc open in the row; code constants and settings that cannot take effect now sit behind one row that
// opens like every other row. The fixture has the shapes and values of production's /api/desk of 2026-10-05
// (33 settings since the daily loss limit, the per-order ceiling and the month's Claude spend and since the asset series row left with asset_fair on 2026-11-22, OKX the perps venue), trimmed to the fields the page reads.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as S from './settings.js';

const at = '2026-10-05T12:31:40Z';
M.setNow(() => Date.parse(at));
const risk = (kill, kill_basis = 'rule') => ({drawdown: 0, kill, kill_basis});
const desk = () => ({
  at, source: 'd65a7b4edaa8', bot: {execute: true},
  accounts: {perps: {venue: 'okx_demo', env: 'demo', mode: 'trading', budget_setting: 5000, equity_budget: 5000, leverage: 2},
    ai_ideas: {limits: {allocation: 0.05, max_idea_share: 0.4, kill_drawdown: -0.15}}},
  ai_ideas: {limits: {allocation: 0.05, max_idea_share: 0.4, kill_drawdown: -0.15}},
  hedge: {venue: 'okx_demo', limits: {band: 0.3, min_notional: 100, stop_before_settle_min: 15, equity_cap: 1}},
  kalshi_trading: {limits: {per_order: 0.02, per_event: 0.06, open: 0.5, kelly: 0.25}, rules: 'quarter-Kelly, ≤2% of the account per order'},
  plan: {value: {limits: {incubation: {allocation: 0.1, kill_drawdown: -0.25}, max_sleeve_share: 0.7,
    allocation_caps: {'etf-tsmom-ls': {max: 0.1, decided: '2026-09-26', by: 'user', reason: 'PBO 0.89', freed_to: ['etf-sma-trend'], kill: -0.25}},
    cash_share: {share: 0.14, reason: '70% single-sleeve cap binds; freed by the etf-tsmom-ls cap'}}}},
  settings: {env: {LAB_LIVE_EXECUTE: {value: true, default: false}, KALSHI_DEMO_TRADING: {value: true, default: true}, OKX_PERPS_TRADE: {value: true, default: false},
    BYBIT_PERPS_TRADE: {value: false, default: false}, KALSHI_PERPS_TRADE: {value: false, default: false}, KALSHI_PERPS_UNWIND: {value: true, default: true},
    PERPS_VENUE: {value: 'okx', default: 'okx'}, PERPS_MIRROR: {value: true, default: true}, PERPS_BUDGET_USD: {value: 5000, default: 1000}, PERPS_LEVERAGE: {value: 2, default: 2}, DAILY_LOSS_LIMIT_PCT: {value: 3, default: 3},
    MAX_ORDER_NOTIONAL_USD: {value: 25000, default: 25000}},
  earn_first: ['event_consensus', 'weather_fair', 'crypto_fair', 'asset_fair']},
  alphas: [
    {id: 'crypto-trend', state: 'INCUBATE', allocation: 0.1, risk: risk(-0.25), experiment: 'crypto-trend'},
    {id: 'crypto-trend-basket', state: 'INCUBATE', allocation: 0.1, risk: risk(-0.25), experiment: 'crypto-trend-basket'},
    {id: 'etf-sma-trend', state: 'PASS', allocation: 0.56, risk: risk(-0.2), experiment: 'etf-sma-trend'},
    {id: 'etf-tsmom-ls', state: 'PASS', allocation: 0.1, risk: risk(-0.25), experiment: 'etf-tsmom-ls'},
    {id: 'ai-ideas', state: 'AI', allocation: 0.05, risk: risk(-0.15), experiment: null},
  ],
});

// The primary elements of the page with nothing open, counted from the rendered markup: the question, each answer
// clause, the panel heading and tag, every note or status line, the column headers, the group headers and the rows.
const primary = html => {
  const n = re => (html.match(re) || []).length;
  const c = {question: 0, clauses: n(/class="answer-t"/g) + n(/<li class="pt/g), heading: n(/<header class="v-bar"><h2>/g),
    tag: n(/<span class="v-tag">/g), lines: n(/<p class="v-empty/g), columns: n(/<th class="p\d/g), groups: n(/<tr class="grp-h">/g), rows: n(/<tr class="row/g)};
  const rowCells = (html.match(/<tr class="row[^>]*>(.*?)<\/tr>/s)?.[1].match(/<td /g) || []).length;
  return {...c, cellsPerRow: rowCells, total: c.question + c.clauses + c.heading + c.tag + c.lines + c.columns + c.groups + c.rows};
};
const ids = html => [...html.matchAll(/<tr class="row[^"]*" data-id="([^"]+)"/g)].map(m => m[1]);
const rowTag = (html, id) => html.match(new RegExp(`<tr class="row[^"]*" data-id="${id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}"[^>]*>`))?.[0];
const answerText = html => [...html.matchAll(/class="(?:answer-t|pt[ "])[^>]*>(.*?)<\/(?:span|li)>/gs)].map(m => m[1]).join(' ').replace(/<[^>]+>/g, '');
const FOLDED = ['kalshi.per_order', 'kalshi.per_event', 'kalshi.open', 'kalshi.kelly', 'hedge.band', 'hedge.min_notional', 'hedge.stop_before_settle_min', 'hedge.equity_cap',
  'BYBIT_PERPS_TRADE'];
const SWITCHES = ['LAB_LIVE_EXECUTE', 'KALSHI_DEMO_TRADING', 'OKX_PERPS_TRADE', 'KALSHI_PERPS_TRADE', 'PERPS_VENUE', 'PERPS_MIRROR', 'EARN_FIRST'];
const folded = d => S.settingsRows(d).filter(r => r.fold).map(r => r.id);

test('#538 S2: the primary page is two columns and 36 elements where it was 50 (34 before the Claude spend row, 34 before the daily loss limit and the per-order ceiling), and every setting is still served', () => {
  const d = desk(), html = S.settingsPage(d, {}), rows = S.settingsRows(d);
  // Measured on this fixture before the change (settings.js at origin/develop 254c0f8): 50 elements = 19 page-level (question 1,
  // answer clauses 4, heading 1, tag 1, note 1, column headers 5, group headers 6) + 31 rows of 5 cells each.
  assert.deepEqual(primary(html), {question: 0, clauses: 2, heading: 1, tag: 0, lines: 1, columns: 2, groups: 5, rows: 25, cellsPerRow: 2, total: 36});
  assert.equal(rows.length, 33);  // no setting left the page's data: the folded ones sit one step away
  assert.deepEqual(ids(html), [...SWITCHES.slice(0, -1), 'MAX_ORDER_NOTIONAL_USD', 'EARN_FIRST', 'PERPS_BUDGET_USD', 'PERPS_LEVERAGE', 'incubation.allocation', 'incubation.kill', 'DAILY_LOSS_LIMIT_PCT', 'max_sleeve_share', 'cap.etf-tsmom-ls', 'cash_share',
    'alloc.crypto-trend', 'alloc.crypto-trend-basket', 'alloc.etf-sma-trend', 'alloc.etf-tsmom-ls', 'ai.allocation', 'ai.max_idea_share', 'ai.kill', 'llm_spend', S.FOLD_ID]);
  assert.deepEqual(folded(d).sort(), [...FOLDED].sort());
  // The three columns that left the page: no header, no default text, no kind badge, no doc link in any primary row.
  assert.doesNotMatch(html, /<th[^>]*>(Default|Where it changes|Doc)<\/th>/);
  assert.doesNotMatch(html, /set in code|st-k-|ENV<|CODE<|TOML|DECISION|<a href="https:\/\/github\.com/);
  assert.match(html, /<th class="p1">Setting<\/th><th class="p1">Value<\/th>/);
  assert.doesNotMatch(html, /undefined|NaN|\[object|null/);
});

test('#538 S2: the default, where it changes and the doc open in the row', () => {
  const d = desk(), html = S.settingsPage(d, {open: 'OKX_PERPS_TRADE'});
  assert.equal(primary(html).rows, 25);  // opening a row adds a detail, never a row
  assert.match(html, /<dt>Default<\/dt><dd>off<\/dd>/);
  assert.match(html, /<dt>Changed in<\/dt><dd><b class="st st-k-env"[^>]*>ENV<\/b> <code>OKX_PERPS_TRADE<\/code>/);
  assert.match(html, /A service variable \(Secret Manager or desk-env\): changing it restarts the bot/);  // where the read-only clause's explanation went
  assert.match(html, /<dt>Doc<\/dt><dd><a href="https:\/\/github\.com\/example-owner\/polymarket-research-desk\/blob\/main\/AGENTS\.md#execution-safety"/);
  assert.match(html, /Request a change →/);
  const cap = S.settingsPage(d, {open: 'cap.etf-tsmom-ls'});
  assert.match(cap, /<dt>Decided<\/dt><dd>2026-09-26 \(user\)<\/dd>/); assert.match(cap, /DECISION/);
  assert.match(S.settingsPage(d, {open: 'incubation.kill'}), /A code constant: changed through a PR/);
});

test('#538 S2: one count clause, and one read-only, no secrets note', () => {
  const d = desk(), html = S.settingsPage(d, {});
  assert.deepEqual(S.settingsAnswer(d).map(c => c.text), ['33 settings', 'orders on: Alpaca paper, Kalshi demo, OKX demo perps', '4 scanners tracked-only']);
  assert.equal((answerText(html).match(/\d+ settings/g) || []).length, 1);
  assert.doesNotMatch(answerText(html), /read-only/i);
  assert.doesNotMatch(html, /class="v-tag"/);  // the panel tag repeated the count and said "no secrets"
  assert.equal((html.match(/no secrets/gi) || []).length, 1); assert.equal((html.match(/read-only/gi) || []).length, 1);
  assert.match(html, /<p class="v-empty set-note">Read-only, no secrets\. /);
  assert.doesNotMatch(html, /<input|<select|<textarea|<form|<button|type="submit"|contenteditable/i);
});

test('#538 S2: trading switches, shadow-only scanners, caps and kills stay on the page', () => {
  const d = desk(), html = S.settingsPage(d, {}), on = id => rowTag(html, id);
  for (const id of SWITCHES) assert.ok(on(id), `${id} is a primary row`);
  for (const id of ['cap.etf-tsmom-ls', 'incubation.allocation', 'incubation.kill', 'DAILY_LOSS_LIMIT_PCT', 'max_sleeve_share', 'cash_share', 'alloc.etf-sma-trend', 'alloc.etf-tsmom-ls', 'ai.allocation', 'ai.kill',
    'PERPS_BUDGET_USD', 'PERPS_LEVERAGE']) assert.ok(on(id), `${id} is a primary row`);
  assert.match(html, /title="on">on<\/span><\/td>/);
  for (const [label, value] of [['Send paper orders', 'on'], ['Kalshi demo orders', 'on'], ['OKX demo perps orders', 'on'], ['Kalshi demo perps hedge', 'off'], ['Perps venue', 'OKX'],
    ['Tracked-only scanners', 'Event consensus, Weather, Crypto fair value, Asset fair value'], ['ETF trend allocation', '56% · loss limit −20%'], ['ETF momentum L/S cap', '10% of equity'], ['AI strategy loss limit', '−15% drawdown']])
    assert.match(html, new RegExp(`<span class="nm"[^>]*>${label}</span></td><td class="p1"><span class="sv[^"]*" title="${value}">`), label);
  assert.deepEqual(S.settingsAnswer(d).map(c => [c.text, c.href]), [['33 settings', '#settings'], ['orders on: Alpaca paper, Kalshi demo, OKX demo perps', '#settings/LAB_LIVE_EXECUTE'], ['4 scanners tracked-only', '#settings/EARN_FIRST']]);
  // Every answer link lands on a primary row; no order switch can be off the page while it routes orders.
  for (const c of S.settingsAnswer(d)) assert.ok(c.href === '#settings' || on(decodeURIComponent(c.href.split('/')[1])), c.href);
  // No order is sent: said as a warning, with the switch row still primary.
  const off = desk(); off.settings.env.LAB_LIVE_EXECUTE.value = false; off.settings.env.KALSHI_DEMO_TRADING.value = false; off.bot.execute = false;
  const [, clause] = S.settingsAnswer(off); assert.deepEqual([clause.text, clause.tone], ['no orders are sent', 'warn']);
  assert.ok(rowTag(S.settingsPage(off, {}), 'LAB_LIVE_EXECUTE'));
});

test('#538 S2: the kill rule reads "no kill rule" only when the spec says none, else the number or "loss limit unavailable"', () => {
  const cases = [['missing risk', undefined, 'loss limit unavailable'], ['null risk', null, 'loss limit unavailable'], ['empty risk', {}, 'loss limit unavailable'], ['legacy null', {kill: null}, 'loss limit unavailable'],
    ['unavailable', {kill: null, kill_basis: 'unavailable'}, 'loss limit unavailable'], ['rule without a value', {kill: null, kill_basis: 'rule'}, 'loss limit unavailable'],
    ['NONE is not none', {kill: null, kill_basis: 'NONE'}, 'loss limit unavailable'], ['array basis', {kill: null, kill_basis: ['none']}, 'loss limit unavailable'],
    ['malformed kill', {kill: '-0.2', kill_basis: 'none'}, 'loss limit unavailable'],
    ['proven none', {kill: null, kill_basis: 'none'}, 'no loss limit'], ['proven none without a kill key', {kill_basis: 'none'}, 'no loss limit'],
    ['a number', {kill: -0.2, kill_basis: 'rule'}, 'loss limit −20%'], ['a number survives an unavailable basis', {kill: -0.2, kill_basis: 'unavailable'}, 'loss limit −20%']];
  for (const [name, r, kill] of cases) for (const state of ['PASS', 'INCUBATE']) {
    const d = desk(); d.alphas = [{id: 'basis-check', state, allocation: 0.56, risk: r, experiment: 'basis-check'}];
    const html = S.settingsPage(d, {});  // nothing open: the primary row says it
    assert.match(html, new RegExp(`<tr class="row" data-id="alloc\\.basis-check"[^>]*>.*?title="56% · ${kill}">`), `${name}, ${state}`);
  }
});

test('#538 S2: code constants and inactive settings sit behind one collapsed row with aria-expanded, and open in place', () => {
  const d = desk(), closed = S.settingsPage(d, {}), tag = rowTag(closed, S.FOLD_ID);
  assert.match(tag, /aria-expanded="false"/);
  assert.equal(S.FOLD_ID, 'code-constants');
  assert.match(closed, /<span class="nm" title="[^"]*">Constants &amp; inactive<\/span><\/td><td class="p1"><span class="muted-2">9 more<\/span>/);
  // Nothing folded is in the closed markup: no row, no label, no value, no detail row.
  for (const id of FOLDED) assert.equal(rowTag(closed, id), undefined, id);
  assert.doesNotMatch(closed, /Rebalance band|Min order|Stop before settle|Gross notional cap|Max per order|Max per event|Max open|Kelly fraction|Bybit demo perps orders|Not in effect now|Kalshi demo sizing|Perps hedge/);
  assert.doesNotMatch(closed, /<tr class="exp"|id="settings-folded"|<details/);
  assert.deepEqual([...closed.matchAll(/aria-expanded="(true|false)"/g)].map(m => m[1]), Array(25).fill('false'));
  // Opened by its own id (the keyboard and click path every row uses): the two groups, the inactive group, and each row closed.
  const open = S.settingsPage(d, {open: S.FOLD_ID});
  assert.match(rowTag(open, S.FOLD_ID), /aria-expanded="true"/);
  assert.match(open, /<table class="tbl" id="settings-folded">/);
  assert.deepEqual(ids(open).slice(-FOLDED.length), ['kalshi.per_order', 'kalshi.per_event', 'kalshi.open', 'kalshi.kelly', 'hedge.band', 'hedge.min_notional', 'hedge.stop_before_settle_min', 'hedge.equity_cap',
    'BYBIT_PERPS_TRADE']);
  assert.deepEqual([...open.matchAll(/<tr class="grp-h"><th colspan="2">(.*?) <span>(\d+)<\/span>/g)].slice(5).map(m => [m[1], m[2]]), [['Kalshi demo sizing', '4'], ['Perps hedge', '4'], ['Not in effect now', '1']]);
  assert.match(open, /Rebalance band/); assert.match(open, /2% of the account/);
  assert.equal([...open.matchAll(/aria-expanded="true"/g)].length, 1);
  // A link to a folded setting opens the row and shows that setting open inside it.
  const deep = S.settingsPage(d, {open: 'hedge.band'});
  assert.match(rowTag(deep, S.FOLD_ID), /aria-expanded="true"/); assert.match(rowTag(deep, 'hedge.band'), /aria-expanded="true"/);
  assert.match(deep, /The hedge trades only when the coin exposure drifts more than this from its target\./);
  assert.equal([...deep.matchAll(/aria-expanded="true"/g)].length, 2);
  const bybit = S.settingsPage(d, {open: 'BYBIT_PERPS_TRADE'});
  assert.match(bybit, /<dt>In effect<\/dt><dd>no: the perps venue is OKX, so this switch is not read<\/dd>/);
  // A primary row or an unknown id leaves the fold closed.
  assert.match(rowTag(S.settingsPage(d, {open: 'LAB_LIVE_EXECUTE'}), S.FOLD_ID), /aria-expanded="false"/);
  assert.match(rowTag(S.settingsPage(d, {open: 'nope'}), S.FOLD_ID), /aria-expanded="false"/);
  // Saved state is the route (`#settings/<id>`), not a native <details> a refresh would close: same input, same markup.
  assert.equal(S.settingsPage(d, {open: S.FOLD_ID}), open); assert.doesNotMatch(open, /<details/);
  // Every row, folded or not, is keyboard-addressable the way the app's other tables are: a data-id and an aria-expanded.
  for (const html of [closed, open, deep]) {
    const rows = html.match(/<tr class="row[^>]*>/g);
    assert.ok(rows.every(r => /data-id="[^"]+"/.test(r) && /aria-expanded="(true|false)"/.test(r)));
    assert.equal(new Set(ids(html)).size, ids(html).length);
  }
});

test('#538 S2: a setting is inactive only when it provably cannot take effect; an armed or unknown one stays on the page', () => {
  const sets = fn => { const d = desk(); fn(d); return d; };
  // Bybit: armed (on) stays primary; venue bybit stays primary; venue unknown stays primary; off while another venue is in use folds.
  assert.deepEqual(folded(desk()).filter(id => id === 'BYBIT_PERPS_TRADE'), ['BYBIT_PERPS_TRADE']);
  const armed = sets(d => { d.settings.env.BYBIT_PERPS_TRADE.value = true; });
  assert.ok(rowTag(S.settingsPage(armed, {}), 'BYBIT_PERPS_TRADE')); assert.ok(!folded(armed).includes('BYBIT_PERPS_TRADE'));
  const bybit = sets(d => { d.settings.env.PERPS_VENUE.value = 'bybit'; });
  assert.ok(rowTag(S.settingsPage(bybit, {}), 'BYBIT_PERPS_TRADE')); assert.ok(!folded(bybit).includes('BYBIT_PERPS_TRADE'));
  const noVenue = sets(d => { delete d.settings.env.PERPS_VENUE; delete d.hedge.venue; });
  assert.ok(!folded(noVenue).includes('BYBIT_PERPS_TRADE'));
  const unserved = sets(d => { delete d.settings.env.BYBIT_PERPS_TRADE; });
  assert.ok(!folded(unserved).includes('BYBIT_PERPS_TRADE'));  // not served: "—", not inactive
  // Nothing inactive: the row says code constants and counts only those.
  const none = sets(d => { d.settings.env.BYBIT_PERPS_TRADE.value = true; d.settings.earn_first = []; });
  assert.match(S.settingsPage(none, {}), /<span class="nm"[^>]*>Code constants<\/span><\/td><td class="p1"><span class="muted-2">8 more<\/span>/);
  assert.doesNotMatch(S.settingsPage(none, {open: S.FOLD_ID}), /Not in effect now/);
  // The answer still says which accounts get orders whatever is folded.
  assert.match(answerText(S.settingsPage(armed, {})), /orders on: Alpaca paper, Kalshi demo, OKX demo perps/);
});

// The perps venue is served by `perps.venue_id()` (settings.env.PERPS_VENUE: stripped, lower-cased, 'okx' by default, an unsupported
// value passed through as is and refused by the job, lab/trading/perps.py) and as `hedge.venue` ('okx_demo' or 'bybit_demo'). Only a string
// naming a supported venue other than Bybit proves the Bybit switch is not read; the server never sends the case and space variants
// below, so they are treated as unknown, the safe side: the switch stays on the page.
const MALFORMED_VENUES = [['unknown', 'unknown'], ['an empty string', ''], ['null', null], ['a number', 5], ['zero', 0], ['true', true], ['an object', {}],
  ['an object holding okx', {value: 'okx'}], ['an array holding okx', ['okx']], ['trailing space', 'bybit '], ['leading space', ' okx'], ['trailing space after okx', 'okx '],
  ['upper case', 'OKX'], ['mixed case', 'Okx'], ['an unsupported perps venue', 'binance'], ['a venue listed elsewhere in the app', 'hyperliquid'], ['a prototype key', 'constructor'],
  ['__proto__', '__proto__'], ['toString', 'toString']];
const bybitState = d => {
  const closed = S.settingsPage(d, {}), tag = rowTag(closed, 'BYBIT_PERPS_TRADE');
  return {primary: !!tag, folded: folded(d).includes('BYBIT_PERPS_TRADE'), detail: S.settingsPage(d, {open: 'BYBIT_PERPS_TRADE'}), closed};
};

test('#538 S2: an unknown or malformed perps venue keeps the Bybit switch on the page; only a supported alternate (OKX) folds it', () => {
  const served = (value, over = {}) => { const d = desk(); d.settings.env.PERPS_VENUE = {value, default: 'okx'}; Object.assign(d.settings.env.BYBIT_PERPS_TRADE, over); return d; };
  // Controls: OKX in use and the switch off folds it, with the reason; an armed switch or Bybit as the venue keeps it primary.
  const okx = bybitState(served('okx'));
  assert.deepEqual([okx.primary, okx.folded], [false, true]);
  assert.match(okx.detail, /<dt>In effect<\/dt><dd>no: the perps venue is OKX, so this switch is not read<\/dd>/);
  for (const [name, d] of [['armed with OKX in use', served('okx', {value: true})], ['Bybit in use and off', served('bybit')], ['Bybit in use and armed', served('bybit', {value: true})]]) {
    const b = bybitState(d); assert.deepEqual([b.primary, b.folded], [true, false], name); assert.doesNotMatch(b.detail, /<dt>In effect<\/dt>/, name);
  }
  // Every unknown or malformed value of the venue keeps the off Bybit switch primary, with no "not in effect" claim, and reads as unknown, never as a venue name.
  for (const [name, value] of MALFORMED_VENUES) {
    const d = served(value), b = bybitState(d);
    assert.deepEqual([b.primary, b.folded], [true, false], `${name}: the Bybit switch stays on the page`);
    assert.doesNotMatch(b.detail, /<dt>In effect<\/dt>|so this switch is not read/, name);
    assert.doesNotMatch(b.closed, /undefined|NaN|\[object/, name);
    const row = S.settingsRows(d).find(r => r.id === 'PERPS_VENUE');
    assert.ok(row.value == null || row.value === value, `${name}: the venue row is unserved or the raw string, never a looked-up name`);
    assert.ok(rowTag(b.closed, 'PERPS_VENUE'), `${name}: the venue row stays primary`);
  }
  assert.equal(S.settingsRows(served('constructor')).find(r => r.id === 'PERPS_VENUE').value, 'constructor');
  assert.equal(S.settingsRows(served({})).find(r => r.id === 'PERPS_VENUE').value, null);
  assert.equal(S.settingsRows(served(['okx'])).find(r => r.id === 'PERPS_VENUE').value, null);
  // #563 QA (delta at 696c231): nothing is stripped. A served PERPS_VENUE of 'okx_demo' or 'bybit_demo' is not an id the
  // backend accepts (lab/trading/perps.py refuses it), and a doubled hedge label is not a venue: both keep the Bybit switch primary.
  for (const value of ['okx_demo', 'bybit_demo']) {
    const b = bybitState(served(value));
    assert.deepEqual([b.primary, b.folded], [true, false], `PERPS_VENUE ${value}`);
    assert.equal(S.settingsRows(served(value)).find(r => r.id === 'PERPS_VENUE').value, value, `PERPS_VENUE ${value} reads as served`);
  }
  for (const value of ['okx_demo_demo', 'bybit_demo_demo', 'okx']) {
    const d = desk(); delete d.settings.env.PERPS_VENUE; d.hedge.venue = value; const b = bybitState(d);
    assert.deepEqual([b.primary, b.folded], [true, false], `hedge.venue ${value}`);
  }
  // The same when the venue is not in settings.env and comes from the hedge job's `hedge.venue`.
  const hedged = value => { const d = desk(); delete d.settings.env.PERPS_VENUE; d.hedge.venue = value; return d; };
  const control = bybitState(hedged('okx_demo')); assert.deepEqual([control.primary, control.folded], [false, true]);
  for (const [name, value] of [['unknown_demo', 'unknown_demo'], ['an empty string', ''], ['null', null], ['a number', 5], ['an object', {}], ['an array holding okx_demo', ['okx_demo']],
    ['upper case', 'OKX_DEMO'], ['trailing space', 'okx_demo '], ['binance_demo', 'binance_demo'], ['constructor', 'constructor_demo'], ['missing', undefined]]) {
    const b = bybitState(hedged(value));
    assert.deepEqual([b.primary, b.folded], [true, false], `hedge.venue ${name}`);
    assert.doesNotMatch(b.closed, /undefined|NaN|\[object/, `hedge.venue ${name}`);
  }
  // No venue anywhere, and the switch itself not served: both stay on the page ("—" for the unserved one).
  const none = desk(); delete none.settings.env.PERPS_VENUE; delete none.hedge.venue; assert.ok(bybitState(none).primary);
  const noSwitch = served('okx'); delete noSwitch.settings.env.BYBIT_PERPS_TRADE; assert.ok(bybitState(noSwitch).primary);
  // The answer is unchanged by the fold: orders on, whatever the venue value.
  for (const [, value] of MALFORMED_VENUES) assert.match(answerText(S.settingsPage(served(value), {})), /orders on: Alpaca paper, Kalshi demo/);
});

test('#538 orders answer: invalid served venue ids never become enabled routing or fall back to the hedge/account', () => {
  for (const [name, value] of [...MALFORMED_VENUES, ['undefined', undefined], ['OKX demo alias', 'okx_demo'], ['Bybit demo alias', 'bybit_demo'],
    ['double demo suffix', 'okx_demo_demo'], ['array holding Bybit', ['bybit']]]) {
    const d = desk(); d.settings.env.PERPS_VENUE.value = value; d.settings.env.BYBIT_PERPS_TRADE.value = true;
    assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable', name);
  }
  for (const row of [null, {}, {default: 'okx'}]) {
    const d = desk(); d.settings.env.PERPS_VENUE = row;
    assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable', `malformed venue row ${JSON.stringify(row)}`);
  }
});

test('#538 orders answer: exact env ids take precedence and use only their matching switch', () => {
  for (const [venue, label, other] of [['okx', 'OKX', 'bybit'], ['bybit', 'Bybit', 'okx']]) {
    const d = desk(); d.settings.env.PERPS_VENUE.value = venue;
    d.hedge.venue = `${other}_demo`; d.accounts.perps.venue = `${other}_demo`;
    d.settings.env.OKX_PERPS_TRADE.value = true; d.settings.env.BYBIT_PERPS_TRADE.value = true;
    assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo, ${label} demo perps`);
    assert.equal(S.settingsRows(d).find(r => r.id === 'PERPS_VENUE').value, label);
    d.settings.env[`${venue.toUpperCase()}_PERPS_TRADE`].value = false;
    assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo; off: ${label} demo perps`);
  }
});

test('#538 orders answer: only exact demo labels can supply a missing env venue, with hedge preceding account', () => {
  for (const [venue, label, other] of [['okx', 'OKX', 'bybit'], ['bybit', 'Bybit', 'okx']]) {
    const d = desk(); delete d.settings.env.PERPS_VENUE;
    d.settings.env.OKX_PERPS_TRADE.value = true; d.settings.env.BYBIT_PERPS_TRADE.value = true;
    d.hedge.venue = `${venue}_demo`; d.accounts.perps.venue = `${other}_demo`;
    assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo, ${label} demo perps`, 'hedge label takes precedence');
    delete d.hedge.venue;
    d.accounts.perps.venue = `${venue}_demo`;
    assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo, ${label} demo perps`, 'account label is the last fallback');
  }
});

test('#538 orders answer: malformed or null hedge venue cannot fall through to a valid account', () => {
  for (const [name, value] of [...MALFORMED_VENUES, ['raw OKX id', 'okx'], ['raw Bybit id', 'bybit'], ['double demo suffix', 'okx_demo_demo'],
    ['upper case label', 'OKX_DEMO'], ['label with space', 'okx_demo '], ['array holding label', ['okx_demo']], ['undefined', undefined]]) {
    const d = desk(); delete d.settings.env.PERPS_VENUE; d.hedge.venue = value;
    d.settings.env.BYBIT_PERPS_TRADE.value = true;
    assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable', name);
  }
});

test('#538 orders answer: missing or malformed account venue never invents the default routing', () => {
  for (const [name, value] of [...MALFORMED_VENUES, ['raw OKX id', 'okx'], ['raw Bybit id', 'bybit'], ['double demo suffix', 'okx_demo_demo'],
    ['upper case label', 'OKX_DEMO'], ['array holding label', ['okx_demo']], ['undefined', undefined]]) {
    const d = desk(); delete d.settings.env.PERPS_VENUE; delete d.hedge.venue; d.accounts.perps.venue = value;
    d.settings.env.BYBIT_PERPS_TRADE.value = true;
    assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable', name);
  }
  const d = desk(); delete d.settings.env.PERPS_VENUE; delete d.hedge; delete d.accounts.perps;
  assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable', 'no venue data');
});

test('#538 orders answer: a missing switch can use matching account mode, but a served unknown or false cannot', () => {
  for (const [venue, label, other] of [['okx', 'OKX', 'bybit'], ['bybit', 'Bybit', 'okx']]) {
    const d = desk(), switchName = `${venue.toUpperCase()}_PERPS_TRADE`;
    d.settings.env.PERPS_VENUE.value = venue; d.accounts.perps.venue = `${venue}_demo`;
    delete d.settings.env[switchName];
    assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo, ${label} demo perps`, `${venue} matching account mode`);
    for (const accountVenue of [`${other}_demo`, venue, `${venue}_demo_demo`, [venue], {}]) {
      d.accounts.perps.venue = accountVenue;
      assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable', `${venue} account mismatch ${JSON.stringify(accountVenue)}`);
    }
    d.accounts.perps.venue = `${venue}_demo`;
    for (const mode of ['dry-run', null, undefined, true, ['trading']]) {
      d.accounts.perps.mode = mode;
      assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo${mode === 'dry-run' ? `; off: ${label} demo perps` : ' · other status unavailable'}`, `${venue} mode ${JSON.stringify(mode)}`);
    }
    d.accounts.perps.mode = 'trading';
    for (const row of [{value: null}, {value: undefined}, {value: false}, {value: 'true'}, {value: 1}, {value: {}}, null, {}, {default: true}]) {
      d.settings.env[switchName] = row;
      assert.equal(S.settingsAnswer(d)[1].text, `orders on: Alpaca paper, Kalshi demo${row?.value === false ? `; off: ${label} demo perps` : ' · other status unavailable'}`, `${venue} served switch ${JSON.stringify(row)}`);
    }
  }
});

test('#538 orders answer: an explicitly unknown execution switch does not reuse the bot state', () => {
  const d = desk(); delete d.settings.env.LAB_LIVE_EXECUTE;
  assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper, Kalshi demo, OKX demo perps', 'missing switch uses the boolean bot state');
  for (const row of [{value: null}, {value: undefined}, {value: false}, {value: 'true'}, null, {}]) {
    d.settings.env.LAB_LIVE_EXECUTE = row;
    assert.equal(S.settingsAnswer(d)[1].text, `orders on: Kalshi demo${row?.value === false ? '; off: Alpaca paper, OKX demo perps' : ' · other status unavailable'}`, `served execution switch ${JSON.stringify(row)}`);
  }
});

test('#538 orders answer: unknown status never claims that all routes are off', () => {
  const d = desk(); d.settings.env.LAB_LIVE_EXECUTE.value = null; d.settings.env.KALSHI_DEMO_TRADING.value = false;
  const unknown = S.settingsAnswer(d)[1];
  assert.equal(unknown.text, 'order status unavailable');
  assert.equal(unknown.tone, 'warn');
  assert.match(unknown.title, /Alpaca paper/);
  assert.match(unknown.title, /OKX demo perps/);
  d.settings.env.LAB_LIVE_EXECUTE.value = false; d.settings.env.KALSHI_DEMO_TRADING.value = null;
  assert.equal(S.settingsAnswer(d)[1].text, 'order status unavailable', 'Kalshi unknown is independent of the paper/perps gate');
  assert.match(S.settingsAnswer(d)[1].title, /Kalshi demo/);
  assert.equal(S.settingsAnswer(null)[1].text, 'order status unavailable', 'no payload is not an all-off configuration');

  const mixed = desk(); mixed.settings.env.PERPS_VENUE.value = null;
  assert.equal(S.settingsAnswer(mixed)[1].text, 'orders on: Alpaca paper, Kalshi demo · other status unavailable');
  assert.match(S.settingsAnswer(mixed)[1].title, /Perps routing/);
  assert.equal(S.settingsAnswer(mixed).length, 3, 'unknown status stays in the existing clause');
  assert.equal(primary(S.settingsPage(mixed, {})).clauses, 3);
});

test('#538 orders answer: proven off gates remain off even when unrelated routing evidence is unknown', () => {
  const d = desk(); d.settings.env.LAB_LIVE_EXECUTE.value = false; d.settings.env.KALSHI_DEMO_TRADING.value = false;
  d.settings.env.PERPS_VENUE.value = null;
  d.settings.env.OKX_PERPS_TRADE.value = true; d.settings.env.BYBIT_PERPS_TRADE.value = true;
  assert.equal(S.settingsAnswer(d)[1].text, 'no orders are sent', 'the explicit execute gate disables Alpaca and perps');
  d.settings.env.LAB_LIVE_EXECUTE.value = true;
  d.settings.env.OKX_PERPS_TRADE.value = false; d.settings.env.BYBIT_PERPS_TRADE.value = false;
  assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper; off: Kalshi demo, Perps routing', 'both venue switches prove perps off without a known selection');
  d.settings.env.PERPS_VENUE.value = 'bybit'; d.settings.env.OKX_PERPS_TRADE.value = true;
  assert.equal(S.settingsAnswer(d)[1].text, 'orders on: Alpaca paper; off: Kalshi demo, Bybit demo perps', 'an armed unrelated switch does not make selected Bybit unknown');
});

test('#538 S2: a failed, unserved or unknown source stays on the page with the fold closed', () => {
  // The settings read failed: the failure is a line on the page and the rows fall back to what the jobs serve.
  const bad = desk(); bad.settings = {error: 'RuntimeError: boom'};
  const failed = S.settingsPage(bad, {});
  assert.match(failed, /<p class="v-empty ns warn-line">settings failed: RuntimeError: boom<\/p>/);
  assert.match(rowTag(failed, S.FOLD_ID), /aria-expanded="false"/);
  assert.ok(rowTag(failed, 'LAB_LIVE_EXECUTE')); assert.match(failed, /title="not served yet: settings\.env\.KALSHI_DEMO_TRADING">—/);
  // The settings view is not served at all.
  const old = desk(); delete old.settings;
  const missing = S.settingsPage(old, {});
  assert.match(missing, /<p class="v-empty ns">not served yet: <code>settings<\/code>/);
  assert.match(missing, /title="not served yet: settings\.earn_first">—/);
  assert.ok(rowTag(missing, 'EARN_FIRST'));  // the scanners row stays primary while its value is unserved
  // No desk payload at all: the page still renders and says so; it never invents a value or throws.
  const none = S.settingsPage(null, {});
  assert.match(none, /not served yet: <code>settings<\/code>/); assert.match(none, /No settings served|not served yet/); assert.doesNotMatch(none, /undefined|NaN|\[object/);
  // A failed hedge run: one line on the page, and the UNKNOWN badge on the hedge group when the fold is opened.
  const h = desk(); h.hedge = {status: 'error', venue: 'okx_demo', state: 'unknown', failed_source: 'hedge', error: 'timeout', failed_at: '2026-10-05T12:30:00Z', at: null, coins: [], trades: [], limits: h.hedge.limits};
  const unknown = S.settingsPage(h, {});
  assert.match(unknown, /<p class="v-empty">Hedge unknown: the hedge job failed at 15:30 IL \(08:30 ET\); nothing from the last good run is shown\.<\/p>/);
  assert.match(rowTag(unknown, S.FOLD_ID), /aria-expanded="false"/);
  assert.match(S.settingsPage(h, {open: S.FOLD_ID}), /Perps hedge <b class="st st-warn"[^>]*>UNKNOWN<\/b>/);
  const kalshiRead = desk(); kalshiRead.hedge = {...h.hedge, failed_source: 'kalshi'};
  assert.match(S.settingsPage(kalshiRead, {}), /Hedge unknown: the Kalshi read failed at 15:30 IL/);
  // Unserved values inside the fold are counted on the closed row and named when it opens: never zero, never hidden.
  const lim = desk(); delete lim.hedge.limits; delete lim.kalshi_trading.limits;
  const counted = S.settingsPage(lim, {});
  assert.match(counted, /<span class="muted-2">9 more<\/span> <b class="st st-warn" title="8 of the folded settings are not served yet">8 not served<\/b>/);
  const inside = S.settingsPage(lim, {open: S.FOLD_ID});
  assert.equal([...inside.matchAll(/title="not served yet: (hedge|kalshi_trading)\.limits">—/g)].length, 8);
  assert.match(S.settingsPage(lim, {open: 'hedge.band'}), /<small>not served yet: hedge\.limits<\/small>/);
  assert.doesNotMatch(S.settingsPage(desk(), {}), /not served<\/b>/);
  // Primary rows whose own source is missing say "—" too (plan limits), still on the page.
  const plan = desk(); delete plan.plan;
  const noPlan = S.settingsPage(plan, {});
  assert.match(noPlan, /title="not served yet: plan\.value\.limits\.incubation">—/);
});

test('#538 S2: no secret is ever shown, closed or open', () => {
  const d = desk();
  Object.assign(d.settings.env, {OKX_DEMO_SECRET: {value: 'hunter2', default: null}, ALPACA_SECRET_KEY: {value: 'sk-live-123', default: null}, DESK_ANALYST_TOKEN: {value: 'tok-abc', default: null}});
  d.settings.password = 'hunter2'; d.accounts.perps.api_key = 'key-xyz';
  const pages = [{}, {open: S.FOLD_ID}, {open: 'LAB_LIVE_EXECUTE'}, {open: 'hedge.band'}, {open: 'OKX_DEMO_SECRET'}].map(ui => S.settingsPage(d, ui));
  for (const html of pages) {
    assert.doesNotMatch(html, /hunter2|sk-live-123|tok-abc|key-xyz|OKX_DEMO_SECRET|ALPACA_SECRET_KEY|DESK_ANALYST_TOKEN/);
    assert.doesNotMatch(html, /<input|<textarea|<select|<form|type="password"/i);
  }
  assert.doesNotMatch(JSON.stringify(S.settingsRows(d)), /hunter2|sk-live-123|tok-abc|key-xyz|SECRET/);
  assert.equal(S.settingsRows(d).length, 33);  // an unknown variable adds no row
});

test('#3163: the month\'s Claude spend is one row against the monthly credit, unserved until settings.llm_spend is', () => {
  const d = desk(), row = id => S.settingsRows(d).find(r => r.id === id);
  assert.equal(row('llm_spend').value, null);
  assert.equal(row('llm_spend').missing, 'settings.llm_spend');
  d.settings.llm_spend = {month: '2026-11', usd: 12.345, credit_usd: 200,
    jobs: [{job: 'desk_ideas', usd: 4.2}, {job: 'forecaster', usd: 8.145}, {job: 'desk_analyst', usd: 0}]};
  const r = row('llm_spend');
  assert.equal(r.value, '$12.35 of $200.00');
  assert.equal(r.group, 'llm');
  assert.match(r.note, /\(2026-11\)/);
  assert.match(r.note, /By job: desk_ideas \$4\.20, forecaster \$8\.15\./);  // a job that spent nothing is not listed
  d.settings.llm_spend = {month: '2026-11', usd: 'n/a', credit_usd: 200, jobs: []};
  assert.equal(row('llm_spend').value, null);  // a malformed figure is unserved, never a guess
});