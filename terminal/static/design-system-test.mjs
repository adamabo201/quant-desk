// Design system v3 (docs/product/ui-spec.md "Design system v3", owner 2026-11-09): the shared components' markup and the command
// bar's matching, so phase-2 pages can build on them without reading the CSS.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import * as U from './v2-ui.js';
import * as W from './workspace.js';
import * as M from './v2-model.js';
import * as M2 from './motion.js';

const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');
const count = (s, re) => (s.match(re) || []).length;

test('answer: one headline, at most three takeaways, numbered source chips, at most three follow-ups', () => {
  const sources = [{label: 'Account read', href: '#system/health', asof: '12:00 IL'}, {label: 'Filing', href: 'https://example.com/f'}];
  const html = U.answer({headline: 'Equity $98,563, down $156 today.', asof: 'as of 12:00 IL', takeaways: [
    {text: 'One', cites: [1]}, {text: 'Two', tone: 'warn', href: '#system', cites: [1, 2]}, {text: 'Three'}, {text: 'Four is cut'}], sources,
  follow: [{label: 'A', href: '#a'}, {label: 'B', href: '#b'}, {label: 'C', href: '#c'}, {label: 'D', href: '#d'}]});
  assert.match(html, /^<section class="answer" aria-label="Summary"><p class="answer-h"><span class="answer-t">Equity \$98,563, down \$156 today\.<\/span><span class="answer-asof">as of 12:00 IL<\/span><\/p>/);
  assert.equal(count(html, /<li class="pt/g), 3);
  assert.doesNotMatch(html, /Four is cut/);
  assert.match(html, /<li class="pt pt-warn"><a href="#system">Two<\/a><span class="src-chips"><a class="src-chip" href="#system\/health"[^>]*>1<\/a><a class="src-chip" href="https:\/\/example.com\/f" target="_blank" rel="noopener noreferrer"[^>]*>2<\/a>/);
  assert.equal(count(html, /class="pill"/g), 3, 'follow-ups stop at three');
  assert.match(html, /<nav class="follow" aria-label="Go deeper">/);
  // Stale turns the time amber.
  assert.match(U.answer({headline: 'x', asof: 'as of 09:00', stale: true}), /class="answer-asof warn"/);
  assert.match(U.answer({headline: '<b>x</b>'}), /&lt;b&gt;x&lt;\/b&gt;/, 'text is escaped');
});

test('statStrip: label, value, delta, basis; a missing value is a dash that says why', () => {
  const html = U.statStrip([
    {key: 'equity', label: 'Equity', value: '$98,563', delta: U.delta(-156, '−0.2%', 'vs prior close'), basis: 'Alpaca paper', asof: '12:00 IL', href: '#desk/positions'},
    {key: 'cash', label: 'Cash', value: null, why: 'Not in this account read'},
    {key: 'kill', label: 'Drawdown vs kill', value: '−4.2%', meter: {value: 1.4, tone: 'warn', label: 'Kill used'}, warn: true},
  ], {label: 'Account figures'});
  assert.match(html, /^<dl class="stat-strip" aria-label="Account figures">/);
  assert.match(html, /data-stat="equity"[^>]*><dt>Equity<\/dt><dd class="stat-v "><a class="stat-link" href="#desk\/positions" data-tick="equity">\$98,563<\/a><\/dd><dd class="stat-d down">−0\.2% <small>vs prior close<\/small><\/dd><dd class="stat-b">Alpaca paper<\/dd>/);
  assert.match(html, /data-tip="Equity\nbasis: Alpaca paper\nas of 12:00 IL"/, 'basis and as-of are in the hover tip');
  assert.match(html, /<div class="stat is-missing" data-stat="cash" data-tip="Cash\nNot in this account read" tabindex="0"><dt>Cash<\/dt><dd class="stat-v "><span class="stat-na">—<\/span><\/dd><\/div>/);
  assert.match(html, /<div class="stat is-warn" data-stat="kill"/);
  assert.match(html, /<progress class="stat-meter warn" max="1" value="1" aria-label="Kill used"><\/progress>/, 'the meter is clamped to 0..1');
  assert.equal(U.delta(0, '0.0%').tone, '');
  assert.equal(U.delta(3, '+3').tone, 'up');
});

test('panel: a header strip with the mnemonic, the title and its own as-of; the old markup is unchanged without them', () => {
  const html = U.panel('Positions', '<p>x</p>', {mn: 'POS', asof: 'as of 12:00 IL', tools: '<i>t</i>', id: 'positions'});
  assert.match(html, /<header class="v-bar"><span class="v-mn" title="[^"]*POS[^"]*">POS<\/span><h2>Positions<\/h2><span class="v-asof">as of 12:00 IL<\/span><div class="v-tools"><i>t<\/i><\/div><\/header>/);
  assert.match(U.panel('Equity', '', {asof: 'as of 09:00', stale: true}), /class="v-asof warn"/);
  assert.equal(U.panel('Plain', 'b'), '<section class="v-panel "><header class="v-bar"><h2>Plain</h2></header><div class="v-body">b</div></section>');
});

test('every panel mnemonic the Desk uses is a function code of the command bar', () => {
  const codes = new Set(W.FUNCTIONS.map(f => f.code));
  for (const mn of ['EQ', 'POS']) assert.ok(codes.has(mn), mn);
  for (const f of W.FUNCTIONS) assert.ok(M.viewOf(W.parseRoute(f.href).page), `${f.code} opens a real view`);
  for (const code of ['DESK', 'MKT', 'TRD', 'RSC', 'SYS', 'FILLS', 'RISK']) assert.ok(codes.has(code), code);
  assert.equal(new Set(W.FUNCTIONS.map(f => f.code)).size, W.FUNCTIONS.length, 'codes are unique');
});

test('every panel mnemonic any page emits opens that panel from the command bar', () => {
  const dir = new URL('.', import.meta.url), seen = new Set();
  for (const file of readdirSync(dir).filter(f => /^(desk-view|economy|v2-[a-z]+)\.js$/.test(f))) {
    for (const m of readFileSync(new URL(file, dir), 'utf8').matchAll(/mn: ?'([A-Z]+)'/g)) seen.add(m[1]);
  }
  const byCode = new Map(W.FUNCTIONS.map(f => [f.code, f]));
  for (const mn of seen) assert.ok(byCode.has(mn), `${mn} is a function code`);
  const deep = {JOB: ['system', 'jobs'], VEN: ['system', 'venues'], REC: ['system', 'reconciliation'], SLV: ['research', 'section:sleeves'],
    GATE: ['research', 'section:experiments'], AI: ['research', 'ai-analyst'], RGM: ['markets', 'regime'],
    DRV: ['markets', 'regime-drivers-panel'], CAL: ['markets', 'catalysts'], SECT: ['markets', 'market-sectors'], MOV: ['markets', 'market-movers']};
  for (const [code, [page, id]] of Object.entries(deep)) {
    const route = W.parseRoute(byCode.get(code).href);
    assert.equal(M.viewOf(route.page).id, page, `${code} opens ${page}`);
    assert.equal(route.id, id, `${code} targets ${id}`);
    assert.ok(W.isSectionTarget(page, id), `${code} scrolls to its panel instead of opening a record`);
  }
});

test('button: variants, sizes, icon, key hint, disabled and loading; a link when it has a destination', () => {
  assert.equal(U.button('Open'), '<button type="button" class="btn btn-secondary btn-md"><span class="btn-t">Open</span></button>');
  const full = U.button('Refresh', {variant: 'primary', size: 'sm', icon: 'refresh', kbd: 'R', attrs: 'data-retry', title: 'Read again'});
  assert.match(full, /^<button type="button" class="btn btn-primary btn-sm" title="Read again" data-retry><svg class="ico"/);
  assert.match(full, /<span class="btn-t">Refresh<\/span><span class="btn-k"><kbd>R<\/kbd><\/span><\/button>$/);
  assert.match(U.button('Sell', {variant: 'danger', disabled: true}), /class="btn btn-danger btn-md" disabled>/);
  assert.match(U.button('Load', {loading: true}), /is-loading" aria-busy="true"><span class="btn-t">Load<\/span><span class="btn-spin" aria-hidden="true"><\/span>/);
  assert.match(U.button('Go', {href: '#markets', variant: 'ghost'}), /^<a href="#markets" class="btn btn-ghost btn-md">/);
  assert.match(U.button('Go', {href: '#markets', disabled: true}), /^<button type="button"/, 'a disabled link is a disabled button');
  assert.match(U.button('Close', {iconOnly: true, icon: 'close'}), /aria-label="Close"><svg/);
  assert.match(U.button('Pin', {pressed: true}), /aria-pressed="true"/);
  assert.equal(U.kbd('Ctrl', 'K'), '<kbd>Ctrl</kbd><kbd>K</kbd>');
});

test('segmented: sm size, pressed state and the sliding thumb', () => {
  const html = U.segmented('range', [['1d', '1D'], ['1m', '1M']], '1m', {size: 'sm', label: 'Range'});
  assert.match(html, /^<div class="seg-ctl seg-sm" role="group" aria-label="Range">/);
  assert.match(html, /data-range="1m" aria-pressed="true"/);
  assert.match(html, /<span class="seg-thumb" aria-hidden="true"><\/span><\/div>$/);
});

test('command bar matching: exact code, prefix, substring, then in-order letters; nothing for a miss', () => {
  assert.equal(W.fuzzyScore('desk', 'DESK'), 1000);
  assert.ok(W.fuzzyScore('de', 'desk') > W.fuzzyScore('es', 'desk'), 'prefix beats substring');
  assert.ok(W.fuzzyScore('es', 'desk') > W.fuzzyScore('dk', 'desk'), 'substring beats in-order letters');
  assert.ok(W.fuzzyScore('dk', 'desk') > 0);
  assert.equal(W.fuzzyScore('kd', 'desk'), -1, 'letters must stay in order');
  assert.ok(W.fuzzyScore('etf sma', 'etf-sma-trend') > 0, 'spaces are ignored');
  assert.equal(W.fuzzyScore('', 'anything'), 0);
  assert.deepEqual(W.matchCommands(W.FUNCTIONS, 'mkt').map(f => f.code).slice(0, 1), ['MKT']);
  assert.deepEqual(W.matchCommands(W.FUNCTIONS, 'zzz'), []);
  assert.equal(W.matchCommands(W.FUNCTIONS, '').length, W.FUNCTIONS.length);
});

test('command bar: ? lists every code with its page; the last five opened come first and a closed record never returns', () => {
  const records = [{kind: 'Position', scope: 'position', label: 'SPY · SPDR S&P 500', href: '#desk/SPY', keys: 'SPY', hint: 'ALP', description: 'd', source: 's', basis: 'b'}];
  const help = W.commandResults(records, '?');
  assert.equal(help.length, W.FUNCTIONS.length, 'every code, no records');
  assert.deepEqual(help.map(i => i.code).sort(), W.FUNCTIONS.map(f => f.code).sort());
  assert.match(help.find(i => i.code === 'COST').hint, /^Trades · /, 'each row names the page it opens');
  assert.match(help.find(i => i.code === 'RGM').hint, /^Markets · /);
  const order = help.map(i => i.hint.split(' · ')[0]);
  assert.deepEqual(order, [...order].sort((a, b) => ['Desk', 'Markets', 'Trades', 'Research', 'System'].indexOf(a) - ['Desk', 'Markets', 'Trades', 'Research', 'System'].indexOf(b)), 'in the order of the tabs');
  assert.deepEqual(W.commandResults(records, '?', 'position'), [], 'a scope that is not pages keeps its own list');
  const recents = [{href: '#desk/SPY', label: 'SPY · SPDR S&P 500'}, {href: '#desk/GONE', label: 'GONE'}, {href: '#markets', label: 'Markets'}];
  const list = W.commandResults(records, '', 'all', recents);
  assert.deepEqual(list.slice(0, 2).map(i => i.label), ['SPY · SPDR S&P 500', 'Markets'], 'recent first, newest first; a record that is gone is dropped');
  assert.ok(list[0].recent && /^recent · /.test(list[0].hint));
  assert.equal(list.filter(i => i.href === '#desk/SPY').length, 1, 'a recent is not listed twice');
  assert.equal(W.commandResults(records, '', 'page', recents).some(i => i.recent), false, 'recents only in the all list');
  const m = M2.pushRecent([], {href: '#a', label: 'A', code: 'A'});
  assert.deepEqual(M2.pushRecent(M2.pushRecent(m, {href: '#b', label: 'B'}), {href: '#a', label: 'A'}).map(r => r.label), ['A', 'B'], 'reopening moves it to the front, once');
  assert.equal(Array.from({length: 9}, (_, i) => i).reduce((l, i) => M2.pushRecent(l, {href: '#' + i, label: 'L' + i}), []).length, 5, 'five at most');
  assert.deepEqual(M2.pushRecent([], {href: '', label: 'x'}), [], 'a row without a target is never saved');
});
test('hover detail: the lines of a tip, one per fact', () => {
  assert.deepEqual(M2.tipLines('Equity\nbasis: Alpaca paper\n\nas of 12:00 IL '), ['Equity', 'basis: Alpaca paper', 'as of 12:00 IL']);
  assert.deepEqual(M2.tipLines(null), []);
});
test('command bar results: functions first with no query, an exact code first, then records, then fuzzy records', () => {
  const records = [
    {kind: 'Position', scope: 'position', label: 'SPY · SPDR S&P 500', href: '#desk/SPY', keys: 'SPY alpaca', hint: 'ALP'},
    {kind: 'Alpha', scope: 'alpha', label: 'etf-sma-trend', href: '#research/sleeve%3Aetf-sma-trend', keys: 'etf sma trend'},
    {kind: 'Market', scope: 'market', label: 'BTC cross-venue', href: '#markets/BTC', keys: 'BTC'},
  ];
  const none = W.commandResults(records, '');
  assert.deepEqual(none.slice(0, W.FUNCTIONS.length).map(i => i.code), W.FUNCTIONS.map(f => f.code));
  assert.equal(none.length, W.FUNCTIONS.length + records.length);
  assert.equal(W.commandResults(records, 'desk')[0].code, 'DESK', 'a code and Enter opens its page');
  assert.equal(W.commandResults(records, 'SYS')[0].href, '#system');
  assert.equal(W.commandResults(records, 'risk')[0].href, '#system/briefing');
  assert.equal(W.commandResults(records, 'spy')[0].href, '#desk/SPY', 'a ticker opens its position');
  assert.ok(W.commandResults(records, 'esa').some(i => i.label === 'etf-sma-trend'), 'in-order letters find a strategy');
  assert.deepEqual(W.commandResults(records, 'zzzz'), []);
  assert.deepEqual(W.commandResults(records, 'spy', 'alpha'), [], 'a scope keeps to its kind');
  assert.ok(W.commandResults(records, '', 'page').every(i => i.kind === 'Function'));
  const hrefs = W.commandResults(records, 'sma').map(i => i.href);
  assert.equal(new Set(hrefs).size, hrefs.length, 'no row twice');
  assert.match(W.previewHtml(W.FUNCTIONS[0]), /Open page/, 'a function previews like a page');
});

test('command bar row: the code or kind, the label and the hint; the option is selectable', () => {
  const html = U.commandRow({code: 'MKT', kind: 'Function', label: 'Markets', hint: 'Movers'}, {i: 2, selected: true});
  assert.equal(html, '<li id="palette-option-2" role="option" aria-selected="true" data-palette-index="2" title="Markets · Movers"><small class="cmd-code">MKT</small><span>Markets</span><em>Movers</em></li>');
  assert.match(U.commandRow({kind: 'Position', label: 'SPY'}), /<small>Position<\/small>/);
});

test('the shell wires it: / and Ctrl+K open the command bar, which shows its keys and fits the sheet rules', () => {
  assert.equal(M.keyAction({key: '/'}, 'desk').type, 'palette');
  assert.equal(M.keyAction({key: 'k', ctrlKey: true}, 'desk').type, 'palette');
  const html = read('./index.html');
  assert.match(html, /id="cmd"[^>]*aria-keyshortcuts="\/ Control\+K Meta\+K"/);
  assert.match(html, /<span class="cmd-keys" aria-hidden="true"><kbd>\/<\/kbd><kbd>Ctrl K<\/kbd><\/span>/);
  assert.match(html, /<footer class="navigator-footer"><span><kbd>&uarr;<\/kbd><kbd>&darr;<\/kbd> select<\/span><span><kbd>Enter<\/kbd> open<\/span><span><kbd>Esc<\/kbd> close<\/span>/);
  assert.match(read('./v2.js'), /W\.commandResults\(W\.recordItems\(data, failures\), query, paletteScope, Motion\.recentCommands\(\)\)/);
});

test('tokens: true-black surfaces, the 12 px label, a data font, TradingView colours and the light theme survive', () => {
  const css = read('./theme.css');
  assert.match(css, /--bg: #000;/);
  assert.match(css, /--t-0: clamp\(12px, [^)]*\); --t-1: clamp\(13px, [^)]*\); --t-2: clamp\(15px, [^)]*\); --t-3: clamp\(22px, /);  // fluid from 1024 px (#2142)
  assert.match(css, /--num: "JetBrains Mono Desk"/);
  assert.match(css, /--up: #22ab94; --down: #f7525f;/);
  assert.match(css, /html\[data-theme="light"\]/);
  assert.match(css, /--up: #067c68; --down: #d62030;/);  // darkened for 4.5:1 on the light page (chart-theme-test.mjs computes it)
  for (const sel of ['.btn-primary', '.btn-secondary', '.btn-ghost', '.btn-danger', '.btn-sm', '.btn-md', '.btn:disabled', '.btn.is-loading', '.stat-strip', '.answer', '.src-chip', '.pill', '.v-mn', '.v-asof', '.cmdk']) assert.ok(css.includes(sel), sel);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)/);
});
