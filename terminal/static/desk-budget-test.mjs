// The Desk's budgets and the shell's reduction (docs/product/ui-spec.md "Tidy rules"), counted on rendered markup from fixtures.
// Owner, 2026-11-02: "tidy, relevant, and not overloaded". A panel added must replace one; this test is what says so.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as W from './workspace.js';
import {sourcesFooter} from './sources.js';
import * as V from './v2-views.js';
import * as E from './economy.js';
import {NOW, budgetOf, parseBudgets, SPEC_PATH, fullDesk, fullData, emptyDesk, emptyData, visibleHtml, visibleWords, blocks, fullRead, fullBars, fullFills, fullResearch, fullSystem, fullErrors, pages} from './desk-budget-fixture.mjs';

M.setNow(() => Date.parse(NOW));
const read = f => readFileSync(new URL(f, import.meta.url), 'utf8');

test('budgets come from the spec: one "Page budgets" table with exactly the five pages, and a malformed row fails loudly', () => {
  assert.deepEqual(Object.keys(parseBudgets(read(SPEC_PATH.href))).sort(), ['desk', 'markets', 'research', 'system', 'trades']);
  assert.deepEqual(budgetOf('desk', '### Page budgets\n| Page | Blocks | Words | Shows |\n|---|---|---|---|\n| Desk | 1 | 2 | x |\n'), {blocks: 1, words: 2});
  assert.throws(() => budgetOf('desk', '### Page budgets\n| Desk | four | 250 | x |\n'), /line 2/);
  assert.throws(() => budgetOf('desk', '## nothing'), /no "Page budgets" heading/);
});
test('budget: the Desk stays inside its table row before any expansion, full and empty', () => {
  for (const [name, desk, data] of [['full', fullDesk(), fullData()], ['empty', emptyDesk(), emptyData()]]) {
    const html = DV.deskPage(desk, data, {});
    const budget = budgetOf('desk'), words = visibleWords(html);
    assert.ok(blocks(html) <= budget.blocks, `${name}: ${blocks(html)} blocks (budget ${budget.blocks})`);
    assert.ok(words.length <= budget.words, `${name}: ${words.length} words (budget ${budget.words})`);
  }
  // The counter sees through nothing it should not: closed disclosures count their summary only.
  assert.deepEqual(visibleWords('<details><summary>Show more</summary><p>hidden words</p></details><p>Seen</p>'), ['Show', 'more', 'Seen']);
  assert.deepEqual(visibleWords('<details open><summary>Open</summary><p>kept</p></details>'), ['Open', 'kept']);
});

test('the first line answers the question: the book, today and what needs the owner', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  assert.ok(html.startsWith('<section class="answer"'), 'the TL;DR block comes first');
  assert.match(html, /<span class="answer-t">\$98,563, down \$156 today\. Nothing needs you\. 2 to watch\.<\/span>/);
  assert.match(html, /Alpaca paper · as of 12:00 IL/);
  assert.equal(DV.deskSentence({equity: 98563, accountDay: 156.4, exceptionsComplete: true}), '$98,563, up $156 today. Nothing needs you.');
  assert.equal(DV.deskSentence({equity: 98563, accountDay: 0.2, exceptionsComplete: true}, [{}]), '$98,563, flat today. 1 thing needs you.');
  assert.equal(DV.deskSentence({equity: 98563, accountDay: 420, exceptionsComplete: true}, [], [{}]), '$98,563, up $420 today. Nothing needs you. 1 to watch.');
  // Never "nothing" before the records that could disprove it have loaded; never a figure the account did not serve.
  assert.equal(DV.deskSentence({equity: 98563, accountDay: -31.5}), '$98,563, down $32 today. No exceptions in the records read so far.');
  assert.match(DV.deskSentence({}), /^Account figures unavailable\./);
  assert.match(DV.deskStats({accountDay: -31.5}), /−\$32/, 'the stat and the sentence round the same way');
});

test('layout: the TL;DR block, five stats in order, the chart beside Needs you and Next, then one positions table', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  const labels = [...html.slice(0, html.indexOf('data-block="equity"')).matchAll(/data-stat="[^"]+"[^>]*><dt>([^<]+)/g)].map(m => m[1]);
  assert.deepEqual(labels, ['Equity', 'Day P&amp;L', 'Invested', 'Cash', 'ETF trend drawdown']);
  const answer = html.slice(0, html.indexOf('</section>') + 10);
  assert.ok((answer.match(/<li class="pt/g) || []).length <= 3, 'at most three takeaways');
  assert.doesNotMatch(answer, /can lose another/, 'headroom is the drawdown stat line; only a passed limit is a takeaway');
  const risk = (dd) => ({equity: 100000, accountDay: 0, risk: {id: 'etf-sma-trend', name: 'ETF trend', risk: {kill: -0.12}, reading: {drawdown: dd, used: Math.abs(dd) / 0.12}}});
  assert.match(DV.deskAnswer(risk(-0.15)), /ETF trend is 3\.0 pp past its −12% loss limit/);
  assert.match(DV.deskAnswer(risk(-0.15)), /<a class="src-chip" href="#system\/health"[^>]*>2<\/a>/, 'numbered source chips open the source');
  assert.doesNotMatch(DV.deskAnswer(risk(-0.09)), /past its|can lose another/);
  assert.deepEqual([...answer.matchAll(/<a class="pill" href="([^"]+)"/g)].map(m => m[1]), ['#research/strategies', '#trades', '#system/health'], 'follow-ups are links to the detail');
  assert.match(html, /<svg class="spark dk-spark"/, 'Equity carries its sparkline when a curve exists');
  assert.doesNotMatch(DV.deskPage(emptyDesk(), emptyData()), /dk-spark/);
  const order = ['data-block="figures"', 'data-block="equity"', 'data-block="next"', 'data-block="april"', 'data-block="strategies"', 'data-block="positions"'].map(s => html.indexOf(s));
  assert.ok(order.every((at, i) => at >= 0 && (!i || at > order[i - 1])), order.join());
  for (const gone of ['id="briefing"', 'id="ai-analyst"', 'id="closed"', 'id="bot"', 'class="q ', 'desk-kpi', 'mood-line']) assert.ok(!html.includes(gone), gone);
});

test('Needs you is only an owner action; what the bot handles is Watching, in plain words, at most three lines then a disclosure', () => {
  const rows = [{id: 'pos-alpaca-spy', symbol: 'SPY'}];
  const many = ['a', 'b', 'c', 'd'].map(k => ({key: k, id: '#system', text: `${k} first clause · second clause`}));
  const items = DV.attentionItems(many, rows);
  assert.deepEqual(items.needs, [], 'an unclassified exception never needs the owner');
  assert.deepEqual(items.watching.map(i => i.text), ['a first clause', 'b first clause', 'c first clause', 'd first clause'], 'every exception, once');
  assert.equal(DV.needsHome({id: 'pos-alpaca-spy'}, rows), '#desk/SPY');
  assert.equal(DV.needsHome({id: 'tl-act-1'}, rows), '#trades');
  assert.equal(DV.needsHome({id: 'something-else'}, rows), '#system/health');
  assert.equal(DV.needsHome({id: '#research/sleeve%3Ax'}, rows), '#research/sleeve%3Ax');
  const job = (name, error) => ({key: `job:${name}`, id: '#system', name, text: `${name}: ${error}`, facts: [{kind: 'job', error}]});
  const owner = DV.attentionItems([job('Alpaca account', 'HTTP 401 unauthorized'), job('Quotes', 'billing: quota exceeded'), job('Brief', 'TimeoutError'), ...many], rows);
  assert.deepEqual(owner.needs.map(i => i.action), ['Renew the credential', 'Check the paid plan'], 'credentials and paid plans are the owner\'s');
  assert.equal(owner.needs[0].text, "Renew the Alpaca account credential");
  assert.equal(owner.watching.length, 5, 'a timeout is retried by the bot: it is information');
  const full = DV.deskPage(fullDesk(), fullData());
  assert.doesNotMatch(full, /<h2 class="dk-attn">/, 'a stop or a kill nearing is not an owner action');
  assert.match(full, /<h2 class="dk-watch-h">Watching · 2<\/h2>/);
  const calm = DV.deskPage(emptyDesk(), emptyData());
  assert.doesNotMatch(calm, /Needs you<\/h2>|Watching/);
  assert.match(calm, /class="v-empty dk-next">Nothing planned in the latest preview\./);
  const side = full.match(/id="desk-side"[\s\S]*?<\/section>/)[0];
  assert.equal((side.match(/<li>/g) || []).length, 2);
  assert.doesNotMatch(side, /<h2>Next<\/h2>|dk-more-line/);
  // The reading is words, not the model's jargon: "0.4 ATR to trader pass stop" became a sentence with a distance.
  const stop = D.plainEntry({name: 'CRWD', facts: [{kind: 'stop', sleeve: 'AI ideas', distance: 0.018, atr: 0.4, trigger: 'trader_pass', price: '$412.00'}]}, '#x');
  assert.equal(stop.short, 'CRWD is 1.8% above the AI ideas stop');
  assert.match(stop.full, /If it trades down to it, the bot sells\. The bot checks it during US market hours\. Nothing to do\./);
  assert.doesNotMatch(stop.short + stop.full, /\bATR\b|trader pass/);
  assert.match(D.plainEntry({name: 'CRWD', facts: [{kind: 'stop', sleeve: 'AI ideas', distance: -0.004, trigger: 'intraday'}]}, '#x').short, /through the AI ideas stop/);
  assert.match(D.plainEntry({name: 'Credit filter', facts: [{kind: 'kill', used: 0.6, margin: 0.1, kill: -0.25}]}, '#x').full, /has used 60% of its −25% loss limit \(10\.0 pp of loss left\)\. At the limit the bot closes it by itself\./);
});

test('Next: the plan lives on Trades; the Desk keeps one chip with the time and the order count', () => {
  const desk = fullDesk(), next = D.nextActions(desk, null, D.blotter(desk)), chip = DV.nextChip(next);
  assert.match(chip.text, /^Next .* IL · \d+ orders?$/); assert.equal(chip.href, '#trades');
  const side = DV.deskPage(desk, fullData()).match(/id="desk-side"[\s\S]*?<\/section>/)[0];
  assert.equal((side.match(/class="dk-next"/g) || []).length, 1, 'one chip, not a list');
  assert.match(side, /<p class="dk-next"><a href="#trades"/);
  assert.equal(DV.nextChip([]), null);
  assert.match(DV.nextChip([{at: '2026-11-03T00:00:00Z', text: 'Calendar'}]).text, /Calendar$/);
  assert.equal(DV.nextChip([{at: '2026-11-03T00:00:00Z', pending: true, plan: true, orderCount: 0, text: 'x'}]).text.endsWith('crypto plan pending'), true);
});

test('Positions: top eight by value, "Show all 12", and a linked row outside the eight is never hidden', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  const tickers = [...html.matchAll(/<td class="dk-ticker">[\s\S]*?<a class="nm"[^>]*>([^<]+)/g)].map(m => m[1]);
  assert.equal(tickers.length, 8);
  assert.deepEqual(tickers.slice(0, 2), ['SPY', 'BIL']);
  assert.match(html, /<button type="button" class="btn btn-secondary btn-sm" data-desk-all aria-expanded="false"><span class="btn-t">Show all 12<\/span><\/button>/);
  const all = DV.deskPage(fullDesk(), fullData(), {all: true});
  assert.equal((all.match(/<td class="dk-ticker">/g) || []).length, 12);
  assert.match(all, /data-desk-all aria-expanded="true"><span class="btn-t">Show top 8/);
  const linked = DV.deskPage(fullDesk(), fullData(), {id: 'AVAX/USD'});
  assert.equal((linked.match(/<td class="dk-ticker">/g) || []).length, 12);
  // The row and its ticker open the shared drawer (subject.js, #1664); the ticker is the keyboard path.
  assert.match(html, /<tr class="row pos" id="pos-alpaca-spy" data-pos="alpaca\|SPY"/);
  assert.match(html, /<a class="nm" href="#desk\/SPY" data-subject="asset:alpaca\|SPY"/);
  assert.equal((html.match(/data-sort="/g) || []).length, 4);
  // "All details" keeps the full table and its controls; Simple comes back to this one.
  const full = DV.deskPage(fullDesk(), fullData(), {view: 'full'});
  assert.match(full, /Avg entry/);
  assert.match(full, /data-dview="simple"/);
  assert.doesNotMatch(full, /dk-table" id="blotter"/);
});

test('net exposure is one line under the table with the full table behind Show more; accounts live there too', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  assert.match(html, /<p class="dk-expo"[^>]*>Net exposure: \$76\.3k \(77%\), all long<\/p>/);
  const more = html.slice(html.indexOf('<details class="dk-more"'));
  assert.match(more, /^<details class="dk-more" data-session-disclosure="desk-more"><summary>Show more<\/summary>/);
  assert.match(more, /id="exposure"/);
  assert.match(more, /<h3 class="dk-sub-h">Accounts<\/h3>/);
  assert.match(more, /Alpaca paper<\/span><b class="n">\$98,563/);
  assert.doesNotMatch(visibleHtml(html), /id="exposure"/);
});

test('every moved panel has one home, with a one-line link from the Desk', () => {
  const d = fullDesk(), data = {...fullData(), trades: []};
  assert.doesNotMatch(DV.researchHomes(d, data), /id="strategies"/, 'the sleeves are the Research sleeve monitor, not a second list');
  assert.deepEqual(M.parseHash('#research/strategies'), {page: 'research', id: 'section:sleeves'}, 'the old Strategies link lands on the sleeve monitor');
  assert.match(DV.researchHomes(d, data), /id="ai-analyst"/);
  assert.equal(DV.tradesHomes, undefined, 'bot activity is part of the Trades blotter');
  assert.equal(DV.closedPanel, undefined, 'the Journal is the one home of closed trades');
  assert.match(DV.systemHomes(d, data), /id="briefing"/);
  assert.match(DV.systemHomes(d, data), /<dl class="stat-strip" aria-label="Alpaca paper portfolio summary">/, 'the System fold figures are the v3 statStrip');
  assert.equal(DV.kpiStrip, undefined, 'kpiStrip is gone (#2025)');
  assert.doesNotMatch(DV.systemHomes(d, data), /desk-kpi/);
  assert.doesNotMatch(DV.systemHomes(d, data), /id="desk-attention"|data-risk-key/, 'exceptions that need the owner live in Needs you only');
  const page = DV.deskPage(d, data);
  for (const link of ['#research/strategies', '#trades', '#system/health']) assert.ok(page.includes(`href="${link}"`), link);
  for (const [old, moved] of [['#desk/strategies', '#research/strategies'], ['#desk/ai-analyst', '#research/ai-analyst'], ['#desk/bot', '#trades'], ['#desk/closed', '#trades/journal'], ['#desk/briefing', '#system/briefing']]) assert.equal(M.legacyRedirect(old), moved, old);
  assert.equal(M.legacyRedirect('#desk/positions'), null, 'positions stay');
  for (const [page, id] of [['research', 'ai-analyst'], ['execution', 'orders'], ['system', 'health'], ['system', 'briefing']]) assert.ok(W.isSectionTarget(page, id), id);
  const shell = read('./v2.js');
  for (const fn of ['DV.researchHomes', 'DV.systemHomes']) assert.ok(shell.includes(fn), fn);
  assert.match(shell, /\['desk', 'execution', 'research', 'system'\]\.includes\(ui\.page\)\) deskFeeds\(\)/, 'their pages read the lists they show');
});

test('Rule 1: one top bar, no tape, mood, account values or clock; the dot speaks only when something is wrong', () => {
  const html = read('./index.html');
  const bar = html.slice(html.indexOf('<header class="v-head">'), html.indexOf('</header>'));
  for (const id of ['brand', 'tabs', 'cmd', 'notifications', 'heartbeat']) assert.ok(bar.includes(`id="${id}"`), id);
  assert.match(bar, /class="envhead"[^>]*>Paper · Demo</);
  for (const gone of ['id="tape"', 'id="accounts"', 'id="regime"', 'id="clock"', 'workspace-rail', 'id="account-link" class="req-foot"', 'section-select']) assert.ok(!html.includes(gone), gone);
  const ok = W.headerStatus({beat: NOW, age: 30, now: new Date(NOW)});
  assert.deepEqual([ok.cls, ok.text], ['live', '']);
  assert.match(ok.title, /Last bot action 12:00 IL · 12:00 IL · 05:00 ET/, 'the clocks live in the tooltip');
  assert.deepEqual([W.headerStatus({beat: NOW, age: 30, failedReads: 2}).cls, W.headerStatus({beat: NOW, age: 30, failedReads: 2}).text], ['stale', '2 reads failed']);
  assert.match(W.headerStatus({beat: '2026-11-02T09:00:00Z', age: 3600}).text, /^Bot stalled /);
  assert.equal(W.headerStatus({age: NaN}).text, 'No heartbeat');
  assert.equal(W.headerStatus({beat: NOW, age: 9999, snapshot: 'Staging'}).text, 'Staging');
});

test('Rule 2: one title and one sentence; the question, guide and tools are out of the page heading', () => {
  const html = read('./index.html');
  const heading = html.slice(html.indexOf('<header class="workspace-context">'), html.indexOf('<main id="page"'));
  assert.match(heading, /<h1 id="workspace-title">/);
  for (const gone of ['workspace-sources', 'account-link', 'select', 'kicker']) assert.ok(!heading.includes(gone), gone);
  assert.ok(html.indexOf('id="account-link"') > html.indexOf('id="appearance"'), 'the account link lives in the brand menu');
  assert.ok(html.indexOf('id="workspace-sources"') > html.indexOf('<footer class="v-foot">'), 'read times live in the footer');
  assert.doesNotMatch(read('./v2.js').match(/function pageHtml\(\) \{[\s\S]*?\n\}/)[0], /pageGuideHtml/);
  assert.match(read('./v2.js'), /V\.setHtml\(\$\('help-guide'\), W\.pageGuideHtml\(ui\.page\)\)/, 'the reading guide opens from Keys');
  const chip = sourcesFooter([{n: 1, key: 'a', name: 'A', state: 'ok'}, {n: 2, key: 'b', name: 'B', state: 'ok'}]);
  assert.match(chip, /^<details class="sources" id="sources" data-sources-footer data-session-disclosure="page-sources"><summary>2 sources<\/summary><ol>/);
  assert.equal(visibleWords(chip).length, 2);
});

test('Rule 3: one card, three content sizes, one font; amber for attention, blue for links, nothing else colours', () => {
  const css = read('./theme.css');
  assert.match(css, /--t-1: clamp\(13px, [^)]*\); --t-2: clamp\(15px, [^)]*\); --t-3: clamp\(22px, /);  // 13, 15 and 22 px minimums, fluid (#2142)
  assert.match(css, /--mono: var\(--sans\);/);
  assert.match(css, /--amber-2: var\(--text-2\);/);
  assert.match(css, /--violet: var\(--text-2\);/);
  assert.match(css, /\.v2 \.v-panel \{ background: var\(--surface-1\); border: 1px solid var\(--sep\); border-radius: var\(--r-md\); \}/);
  for (const f of ['style.css', 'v2.css', 'desk.css', 'journal.css', 'economy.css', 'notifications.css', 'theme.css']) {
    const sheet = read(`./${f}`);
    assert.doesNotMatch(sheet, /text-transform:\s*uppercase/, `${f}: no small all-caps labels`);
    assert.doesNotMatch(sheet, /\bfont(?:-size)?:\s*(?:[0-9]{3}\s+)?(?:[0-9]|1[01])(?:\.\d+)?px/, `${f}: nothing under 12 px`);
  }
  // The Desk's own rules use the three sizes only.
  const desk = read('./desk.css'); const own = desk.slice(desk.indexOf('Desk: the sentence, four figures'));
  assert.doesNotMatch(own, /font(?:-size)?:[^;]*\b\d+px/);
  assert.doesNotMatch(own, /#[0-9a-f]{3,8}\b/i, 'tokens only');
});

test('Rule 5: motion and smoothing on tabs, drawers and folds, respecting reduced motion', () => {
  const css = read('./theme.css');
  assert.match(css, /body\.v2 \.tab-pill \{ transition: transform var\(--dur-2\) var\(--ease-out\), width var\(--dur-2\) var\(--ease-out\); \}/);
  assert.match(css, /\.pg-fold > summary::after \{ transition: transform var\(--dur-2\) var\(--ease-out\); \}/);
  assert.match(css, /\.drawer:not\(\[hidden\]\) \.drawer-panel, \.v2 \.ev-dialog:not\(\[hidden\]\) \.ev-panel \{ animation: drawer-in/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{/);
  assert.match(css, /animation-duration: 1ms !important;/);
  // Nothing may wait on an animation that no longer runs: skeletons are visible at once.
  assert.doesNotMatch(css, /\.skeleton \{[^}]*opacity: 0/);
});

// ---------------------------------------------------------------- Markets, Trades, Research, System (issue #1685)
const now = Date.parse(NOW);
test('budgets: each page stays inside its row of the Page budgets table before any expansion, full and empty', () => {
  for (const [name, page] of Object.entries(pages)) for (const [state, desk, full] of [['full', fullDesk(), true], ['empty', emptyDesk(), false]]) {
    const html = page(desk, full), words = visibleWords(html).length;
    const {blocks: maxBlocks, words: maxWords} = budgetOf(name);
    assert.ok(blocks(html) <= maxBlocks, `${name} ${state}: ${blocks(html)} blocks (budget ${maxBlocks})`);
    assert.ok(words <= maxWords, `${name} ${state}: ${words} words (budget ${maxWords})`);
    // Every page opens with the v3 answer block (phase 2, #2006): headline, takeaways, sources.
    // Markets opens with the analyst's call (its own block); every other page with the v3 answer block.
    const lead = name === 'markets' ? 'id="analyst-call"' : 'class="answer"';
    assert.ok(html.includes(lead), `${name} ${state}: one sentence`);
    assert.equal(html.split(lead).length - 1, 1, `${name} ${state}: only one`);
  }
});
test('Markets: the analyst call and its reasons first; the index strip, regime, drivers, catalysts and sectors below; movers and the rest under Show more', () => {
  const desk = fullDesk(), html = pages.markets(desk, true), first = visibleHtml(html);
  assert.ok(html.startsWith('<div class="markets-concentrated"><section class="answer ac" id="analyst-call"'), 'the analyst call comes first');
  assert.ok(html.indexOf('id="analyst-call"') < html.indexOf('class="mk-indexes"'), 'the raw state is below the call');
  assert.deepEqual([...html.matchAll(/data-stat="(\w+)"/g)].map(m => m[1]), ['SPY', 'QQQ', 'BTC', 'VIX', 'REGIME']);
  assert.match(html, /data-stat="REGIME"[\s\S]*?data-tick="REGIME">−19<[\s\S]*?neutral[\s\S]*?6 pts from risk-off/, 'the fifth cell is the regime: score, label and the distance to the nearest flip');
  assert.doesNotMatch(html, /dk-card|dk-fig|dk-note|page-answer|mk-today|class="answer"/, 'the page uses none of the retired classes');
  assert.match(html, /data-stat="BTC"[\s\S]*?<dd class="stat-v "><a class="stat-link" href="#desk\/BTC" data-tick="BTC">92,015/);
  assert.match(html, /data-stat="BTC"[\s\S]*?basis: Coinbase USD midpoint/);
  // #2360: one mark and one basis per tile: the read's price and its move, labelled with what they are measured against.
  assert.match(html, /data-stat="SPY"[\s\S]*?data-tick="SPY">99\.58<[\s\S]*?<dd class="stat-d down">−0\.4% <small>vs prior close<\/small><\/dd>[\s\S]*?<svg class="spark down"/, 'the move and the price are the read\'s, the line the bars\'');
  assert.match(html, /data-stat="SPY"[\s\S]*?basis: latest trade(?!,)/, 'the payload names no feed: none is printed');
  assert.match(html, /data-stat="VIX"[\s\S]*?<dd class="stat-v " data-tick="VIX">19\.40/);
  assert.doesNotMatch(html.match(/data-stat="VIX".*?<\/div>/s)[0], /<svg/, 'VIX has no bars: no invented line');
  assert.equal((html.match(/<li><details class="ac-step"><summary><p class="ac-pt">/g) || []).length, 4, 'each served point is one step of the chain, one row until opened');
  assert.match(html, /<b>Rates are the story\.<\/b>/);
  assert.match(first, /The 10-year yield rose 6 basis points after a firm ISM print/);
  assert.match(html, /<a class="src-link" href="https:\/\/www\.ismworld\.org"[^>]*>ISM Report ↗<\/a>/);
  assert.equal((first.match(/data-block="/g) || []).length, 5, 'the call, regime, drivers, calendar and sectors; movers are folded');
  assert.match(html, /<p class="ac-who">Analyst read, written [^<]*IL/);
  assert.deepEqual([...html.matchAll(/class="v-mn"[^>]*>(\w+)</g)].map(m => m[1]).slice(0, 5), ['RGM', 'DRV', 'CAL', 'SECT', 'MOV']);
  for (const visible of ['id="market-sectors"', 'id="regime-drivers-panel"', 'id="catalysts"']) {
    assert.ok(first.includes(visible), `${visible} should be on the first view`);
  }
  assert.ok(!first.includes('id="market-movers"') && html.includes('id="market-movers"'), 'movers sit under Show more, still reachable');
  assert.equal((first.match(/<li class="econ-cal-row/g) || []).length, 3, 'the next three releases; the rest of the week is one line');
  assert.match(first, /<summary>1 more this week<\/summary>/);
  assert.doesNotMatch(first, /id="market-next"/);
  for (const hidden of ['market-instruments-panel', 'id="econ-odds"', 'id="mood-readings"']) {
    assert.ok(!first.includes(hidden), `${hidden} should remain under Show more`);
  }
  assert.match(html, /<details class="dk-more mk-more market-more-context" data-market-disclosure="more-context"><summary>Show more<\/summary>/);
  assert.equal((first.match(/class="sources"/g) || []).length <= 1, true);
  // Empty: dashes and plain words, never a claim.
  const empty = pages.markets(emptyDesk(), false);
  assert.match(empty, /<h2 class="ac-call">Market read unavailable\.<\/h2>/);
  assert.match(empty, /No market read is served yet/);
  assert.match(empty, /stat-na/);
  // Without a stored analyst brief the rules read stands in, and says it is not the analyst.
  assert.match(V.marketsPage({}, {answer: {clauses: [{text: 'SPY −0.4%'}]}}, {}), /No analyst read is stored: this is the desk&#39;s rules read, not the analyst/);
});
test('the regime chart: small, labels never collide, and its axis names the time when the range is short', () => {
  const read = fullRead(), hist = V.regimeHistory(read.regime), svg = V.regimeChartSvg(hist, read.regime);
  assert.match(svg, /viewBox="0 0 420 132"/);
  const labels = [...svg.matchAll(/<text class="rg-lbl[^"]*" x="[\d.]+" y="([\d.]+)" dominant-baseline="middle">([^<]+)/g)].map(m => ({y: Number(m[1]), text: m[2]}));
  assert.ok(labels.some(l => l.text === 'Now −19'), JSON.stringify(labels));
  const ys = labels.map(l => l.y).sort((a, b) => a - b);
  ys.slice(1).forEach((y, i) => assert.ok(y - ys[i] >= 16.9, `labels ${JSON.stringify(labels)}`));
  // Under two days: both ends carry a time and differ. "02 Nov" at both ends was the bug.
  const ends = [...svg.matchAll(/<text class="rg-lbl" x="[\d.]+" y="127"(?: text-anchor="end")?>([^<]+)/g)].map(m => m[1]);
  assert.equal(ends.length, 2); assert.notEqual(ends[0], ends[1]);
  for (const end of ends) assert.match(end, /\d\d:\d\d$/);
  assert.equal(V.regimeHistoryNote(hist), `History since ${M.dayIL(hist[0].at)}.`);
  const long = [{t: now - 90 * 86400e3, at: new Date(now - 90 * 86400e3).toISOString(), score: 1}, {t: now, at: NOW, score: 2}];
  assert.equal(V.regimeHistoryNote(long), '');
  assert.doesNotMatch(V.regimeAxis(long).from, /:/);
  // Spreading keeps Now where it is and moves the threshold.
  const spread = V.spreadLabels([{y: 90, text: 'off'}, {y: 96, text: 'now', now: true}], 10, 120);
  assert.equal(spread.find(l => l.now).y, 96); assert.equal(spread.find(l => !l.now).y, 79);
});
test('Trades: one blotter with a status filter; plan context and the rest collapsed; no activity panel, no closed-trades panel', () => {
  const desk = fullDesk(), html = pages.trades(desk, true), first = visibleHtml(html);
  assert.equal(V.BLOTTER_SHOWN, 6);
  assert.deepEqual([...html.matchAll(/data-block="(\w+)"/g)].map(m => m[1]), ['figures', 'orders']);
  assert.deepEqual([...html.matchAll(/data-tfilter="(\w+)"/g)].map(m => m[1]), ['all', 'working', 'filled', 'rejected']);
  assert.doesNotMatch(html, /What the bot is doing|id="bot"|id="closed"|id="working"|id="fills"|Closed positions/);
  assert.ok(first.includes('href="#trades/journal"') && !html.includes('Every closed trade, by day'), 'the Journal is the answer block\'s pill, not a second line');
  assert.match(M.tradesSentence([{text: 'Last US session 16:30 IL: 2 of 2 filled'}, {text: 'x'}, {text: 'Next 16:30 IL: 2 planned'}]), /^Last US session 16:30 IL: 2 of 2 filled; next 16:30 IL: 2 planned\.$/);
  assert.equal(M.tradesSentence([]), 'Execution records unavailable.');
});
test('Research: one detailed table of seven columns (issue #1780), one filter menu, the rest collapsed and still reachable', () => {
  const desk = fullDesk(), html = pages.research(desk, true), first = visibleHtml(html);
  assert.deepEqual([...first.match(/<table class="tbl dk-table rs-table"[^>]*>[\s\S]*?<\/thead>/)[0].matchAll(/<th[^>]*>([^<]+)/g)].map(m => m[1]), ['Name', 'Verdict', 'What it trades', 'Why', 'Record', 'Drawdown / loss limit', 'Next action']);
  assert.match(first, /<select id="research-filter">/);
  assert.equal((first.match(/class="vseg"/g) || []).length, 0, 'no filter chips');
  assert.match(html, /<tr class="row" data-sleeve="etf-sma-trend">/);
  assert.match(first, /\+1\.\d\d pp/, 'live minus T-bills');
  assert.match(html, /6 tracked or research edges · not trading/);
  for (const summary of ['Owner decisions', 'Saved experiments', 'AI analyst']) assert.ok(first.includes(`<span class="pg-fold-t">${summary}</span>`), summary);
  assert.match(first, /<span class="warn">1 waiting<\/span>/, 'a decision waiting says so while collapsed');
  for (const gone of ['Full sleeve records', 'Strategies and the road to real money', 'id="alpha-table"', 'id="strategies"', 'research-records', 'research-strategies']) assert.ok(!html.includes(gone), `${gone} is the sleeve monitor now`);
  assert.equal((html.match(/id="section:sleeves"/g) || []).length, 1, 'one sleeve monitor');
  for (const hidden of ['id="research-table"', 'id="ai-analyst"']) { assert.ok(!first.includes(hidden), hidden); assert.ok(html.includes(hidden), `${hidden} reachable`); }
  // A deep link opens its home.
  assert.match(V.researchWorkspacePage(desk, fullResearch(), {venue: 'all', state: 'all', open: 'sleeve:etf-sma-trend'}), /<tr class="row open" data-sleeve="etf-sma-trend"[^>]*aria-expanded="true">[\s\S]*Road to real money/);
  assert.match(V.researchWorkspacePage(desk, fullResearch(), {venue: 'all', state: 'all', open: 'etf-sma-trend'}), /data-session-disclosure="research-experiments" open/);
  // One menu: each choice replaces the other.
  assert.deepEqual(V.sleeveFilterValue('state:PASS'), {state: 'PASS', venue: 'all'});
  assert.deepEqual(V.sleeveFilterValue('venue:kalshi'), {state: 'all', venue: 'kalshi'});
  assert.deepEqual(V.sleeveFilterValue('all'), {state: 'all', venue: 'all'});
  const filtered = V.sleevesPanel(desk, {venue: 'all', state: 'PASS'});
  assert.match(filtered, /<option value="state:PASS" selected>/);
  assert.equal((filtered.match(/<tr class="row"/g) || []).length, 1);
});
test('System: one sentence, what is watched with what it means, errors at most five newest first, venues and the rest collapsed', () => {
  const desk = fullDesk(), html = pages.system(desk, true), first = visibleHtml(html);
  assert.match(first, /<span class="answer-t">Running, but 2 jobs are failing, 7 error kinds unreviewed\. The desk retries on its own; nothing needs you\.<\/span>/);
  assert.match(first, /<h2>Watching<\/h2><span class="v-tag">\d+ of \d+ items<\/span>/);
  assert.match(first, /<th class="p1">State<\/th><th class="p1 c-why">Why<\/th>/);
  assert.match(first, /Trading-critical <span>ok<\/span>[\s\S]*Recorders and support <span>2 need attention<\/span>/, 'the trading-critical group says at a glance that it is fine');
  assert.ok(first.includes('<span class="pg-fold-t">Venues</span>') && !first.includes('id="venues"'), 'venues sit in a fold, one line while all is well');
  assert.equal((first.match(/<h2>/g) || []).filter(Boolean).length, 2, 'watching and errors: venues, jobs, sources and machine sit in folds');
  const errs = first.match(/id="errors"[\s\S]*?<\/section>/)[0];
  assert.equal((errs.match(/<li>/g) || []).length, 5);
  assert.match(errs, /<summary>2 more kinds<\/summary>/);
  assert.ok(errs.indexOf('Backup failed') < errs.indexOf('Alert sink down'), 'newest first');
  for (const summary of ['Data sources', 'Processes and deploy', 'Books against the broker', 'Decision log', 'Risk and account detail']) assert.ok(first.includes(`<span class="pg-fold-t">${summary}</span>`), summary);
  for (const hidden of ['id="venues"', 'id="freshness-ok"', 'id="mainnet"', 'id="machine"', 'id="reconciliation"', 'id="journal"', 'id="briefing"']) { assert.ok(!first.includes(hidden), hidden); assert.ok(html.includes(hidden), `${hidden} reachable`); }
  for (const id of ['health', 'reconciliation', 'venues', 'journal', 'briefing', 'jobs', 'mainnet', 'machine']) assert.ok(W.isSectionTarget('system', id), id);
});
test('tape.js is gone with its service entry', () => {
  assert.doesNotMatch(readFileSync(new URL('../service.py', import.meta.url), 'utf8'), /tape\.js/);
});

// The 2026-11-12 UI review (rows 9, 13, 14) and the page-focus folds.
test('Desk: what the bot watches is listed once, and net exposure and the export line sit under Show more', () => {
  const html = DV.deskPage(fullDesk(), fullData(), {}), first = visibleHtml(html);
  assert.doesNotMatch(first, /class="pt[^"]*"[^>]*><a[^>]*>Watching:/, 'no takeaway repeats the Watching list');
  assert.equal((first.match(/Coin basket has used 60% of its loss limit/g) || []).length, 1, 'the watched item is named once');
  assert.match(first, /<h2 class="dk-watch-h">Watching · 2<\/h2>/);
  const more = html.match(/<details class="dk-more" data-session-disclosure="desk-more">[\s\S]*?<\/details>/)[0];
  assert.match(more, /Net exposure: /);
  assert.match(more, /id="dk-blotter-export"/);
  assert.doesNotMatch(first, /Net exposure|Export CSV/, 'neither is on the first screen');
});
test('Research: a strategy\'s "Why" is a one-line thesis with the whole hypothesis under it (row 9)', () => {
  const credit = 'Credit spreads carry information about future equity returns and risk (Fama & French 1989 \'Business Conditions and Expected Returns on Stocks and Bonds\'; Gilchrist & Zakrajsek 2012 \'Credit Spreads and Business Cycle Fluctuations\', the excess bond premium): holding the S&P 500 (SPY) while the FRED Moody\'s Baa minus 10-year Treasury spread (BAA10Y) as published is below its trailing 252-observation median earns at least 2%/yr over the 13-week T-bill after stressed costs.';
  assert.equal(V.thesis(credit), 'Credit spreads carry information about future equity returns and risk');
  assert.ok(V.thesis(credit).length <= 72);
  assert.equal(V.thesis('Faber GTAA: holding each asset class only above its long moving average keeps most of the return.').length <= 72, true);
  assert.equal(V.thesis('Short and plain.'), 'Short and plain.', 'a short text is itself');
  assert.equal(V.thesis(''), '');
  const d = fullDesk(); d.alphas[0].hypothesis = credit;
  const html = pages.research(d, true), first = visibleHtml(html);
  assert.ok(first.includes('<summary class="rs-cell">Credit spreads carry information about future equity returns and risk</summary>'));
  assert.ok(!first.includes('Gilchrist') && html.includes('Gilchrist'), 'the citations fold, and stay reachable');
});
test('Research: "Real money" is one fold with its count; the loss-limit takeaway is the strip\'s', () => {
  const html = pages.research(fullDesk(), true), first = visibleHtml(html);
  assert.match(first, /<details class="rm"[^>]*><summary class="rm-head"[^>]*><b>Real money: \d of \d met<\/b><\/summary>/);
  assert.doesNotMatch(first, /Books unread|Costs unread/, 'the seven chips are under the fold');
  assert.ok(html.includes('Books unread') || html.includes('Books'), 'and still reachable');
});
