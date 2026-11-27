import test from 'node:test';
import assert from 'node:assert/strict';
import {researchPage} from './v2-views.js';
import {researchForwardAnswer, researchSentence} from './v2-model.js';
import * as M from './v2-model.js';
import {graveyardPanel} from './v2-research.js';

const forwardSleeve=(id,state,pnl,n,t,percentile,verdict='in_range')=>({id,state,forward:{unit:'return',pnl:99},forward_fill:{status:'reconciled',pnl,n,t,pnl_at:'2026-10-08T00:10:00Z',meta:{status:'ok',basis_reason:'Fees estimated where not reported'}},backtest:{range:{days:14,windows:435,percentile,p5:-.03,p50:.004,verdict}}});
test('Research verdict is computed from separate live tiers, matching fill/expected observations and AI sample', () => {
  const d={alphas:[forwardSleeve('crypto-trend','INCUBATE',-.0299,12,-.64,31),forwardSleeve('basket','INCUBATE',-.0241,12,-.43,33),
    forwardSleeve('trend','PASS',-.0081,9,-.86,22),forwardSleeve('momentum','PASS',-.0006,9,-.11,40),
    {id:'scanner',forward:{unit:'USD per contract',events:1249,mean:-.001,t:-.03}},
    {id:'ai-ideas',forward:{unit:'USD',n_closed:1,n_open:1}}]};
  const clauses=researchForwardAnswer(d),text=clauses.map(c=>c.text).join(' · ');
  assert.equal(clauses.length,4);
  assert.match(text,/Live: 2 PASS, 2 on trial/);
  assert.match(text,/all inside backtest range \(paper fills −3.0% to −0.1% over 9–12 sessions\)/);
  assert.match(text,/no scanner promising · AI ideas: 1 closed, too few to judge/);
  assert.doesNotMatch(text,/qualified|9900/);
  assert.match(clauses[1].title,/Fees estimated where not reported/);
  assert.match(clauses[1].title,/fill −2.99% over 14 days is the 31st percentile of 435 unseen-data windows \(median \+0.4%, 5th −3.0%\): in range/);
  assert.equal(clauses[1].tone,'');
  d.alphas[0].backtest.range.verdict='below';d.alphas[1].backtest.range.verdict='watch';
  const mixed=researchForwardAnswer(d)[1];
  assert.match(mixed.text,/^2 of 4 inside backtest range; 1 below it; 1 to watch/);assert.equal(mixed.tone,'warn');
  for (const a of d.alphas.slice(0,4)) a.backtest.range.verdict='too_early';
  assert.match(researchForwardAnswer(d)[1].text,/^Too early to compare with the backtest/);
});

test('Research cannot call incomplete, stale or unranged comparisons all inside range', () => {
  const a=forwardSleeve('trend','PASS',-.01,9,-.5,30),b=forwardSleeve('basket','INCUBATE',-.02,12,-.5,30),d={alphas:[a,b]};
  for (const status of ['stale','failed','missing',undefined]) {
    b.forward_fill.meta.status=status;
    const text=researchForwardAnswer(d)[1].text;
    assert.match(text,/1 of 2 inside.*1 has no current fill/);assert.doesNotMatch(text,/all inside/);
  }
  b.forward_fill.meta.status='ok';b.backtest.range=null;
  assert.match(researchForwardAnswer(d)[1].text,/1 of 2 inside/);
  a.forward_fill.status='unavailable';
  assert.equal(researchForwardAnswer(d)[1].text,'Fill/backtest comparison unavailable');
  assert.equal(researchForwardAnswer(d).at(-1).text,'AI ideas: sample unavailable');
});

test('scanner promising answer uses settled events and its signal scorecard, not contracts or demo profits', () => {
  const scanner={id:'scanner',forward:{unit:'USD per contract',n:1000,events:2,mean:.03,t:3,fills:{trades:100,net_usd:100}}};
  const d={alphas:[scanner]};
  assert.equal(researchForwardAnswer(d)[2].text,'no scanner promising');
  scanner.forward.signals={events:50,mean:.01,t:2};
  assert.equal(researchForwardAnswer(d)[2].text,'1 scanner promising');
  for (const status of ['failed','stale','missing']) for (const source of [scanner.forward,scanner.forward.signals]) {
    source.meta={status};
    assert.equal(researchForwardAnswer(d)[2].text,'no scanner promising; 1 unknown');
    delete source.meta;
  }
  scanner.forward.signals.mean=null;
  assert.match(researchForwardAnswer(d)[2].text,/unknown/);
});

const row = extra => ({experiment: 'test-trend', strategy: 'sma_trend', hypothesis: 'Trend persists',
  verdict: 'PASS', selected: {window: 150}, reasons: ['Passed stressed costs'], stale: false,
  holdout_start: '2018-01-01', holdout_end: '2026-09-25', benchmark: 'SPY', trials: 8,
  dev_dsr: 0.95, holdout_sharpe: 0.8, holdout_cagr: 0.04, holdout_t: 1.7,
  holdout_max_dd: -0.085, holdout_alpha: 0, holdout_beta: 0.6, benchmark_sharpe: 0.7, ...extra});
const render = e => researchPage({leaderboard: {experiments: [e], generated_at: '2026-09-26T12:00:00Z'}},
  {open: e.experiment, stage: 'all'}, {});

test('test universe is escaped and paper permission does not turn a failed experiment into execution evidence', () => {
  const html = render(row({universe: ['SPY', 'TLT', '<img src=x>'], live: true, verdict: 'FAIL'}));
  assert.match(html, /SPY · TLT · &lt;img src=x&gt;/);
  assert.doesNotMatch(html, /<img|>LIVE</);
  assert.match(html, /Paper eligible only when its research and risk gates permit/);
  assert.match(html, /does not establish current holdings, fills or forward profitability/);
  for (const universe of [undefined, [], ['SPY', null], 'SPY']) {
    assert.match(render(row({universe})), /Tested universe<\/dt><dd><span class="muted">Unavailable/);
  }
  assert.match(render(row({live: false})), /Validation only/);
});

test('opened research row exposes exact config, every reason, windows and risk evidence', () => {
  const html = render(row({selected: {window: 150, exit_sma: 3, nested: {disabled: false}},
    reasons: Array.from({length: 9}, (_, i) => `Gate reason ${i + 1}`), notes: 'Economic rationale'}));
  for (const text of ['Selected config', 'exit_sma', 'disabled', 'false', 'Gate reason 9', '2018-01-01',
    '2026-09-25', 'Max drawdown', 'Annual alpha', 'Benchmark Sharpe', 'Economic rationale']) assert.ok(html.includes(text), text);
  assert.match(html, /Annual alpha<\/dt><dd>0\.0%/);
  assert.match(html, /\/lab\/experiments\/test-trend\.toml/);
  assert.match(html, /\/lab\/results\/test-trend\.json/);
  assert.match(html, /Current repository files on main; not pinned to this evaluation/);
  assert.match(html, /not the experiment run time/);
  assert.doesNotMatch(html, /No holdout yet/); // no curve does not imply no evaluation
});

test('missing evidence is explicit; an empty selected config and zero metrics remain valid', () => {
  const html = render(row({selected: {}, dev_dsr: 0, holdout_t: 0, holdout_beta: null,
    holdout_end: null, stale: undefined, reasons: []}));
  assert.match(html, /<code>\{\}<\/code>/);
  assert.match(html, /Dev luck-adjusted Sharpe<\/dt><dd>0\.00/);
  assert.match(html, /Unseen-data t<\/dt><dd>0\.00/);
  assert.match(html, /Beta<\/dt><dd><span class="muted">Unavailable/);
  assert.match(html, /Unseen-data end<\/dt><dd><span class="muted">Unavailable/);
  assert.match(html, /Evidence freshness unavailable/);
  assert.match(html, /Verdict reasons unavailable/);
  assert.match(render(row({selected: null})), /Selected configuration unavailable/);
});

test('stale evidence warns without rewriting the served verdict', () => {
  const html = render(row({stale: true}));
  assert.match(html, /Stale or contaminated evidence/);
  assert.match(html, />PASS<\/b>/);
  assert.doesNotMatch(html, /No stale flag reported/);
});

test('study result source uses the served study stem, not the experiment name', () => {
  const html = render(row({experiment: 'kalshi-example', kind: 'kalshi_study', study: 'kalshi_example_study'}));
  assert.match(html, /\/lab\/experiments\/kalshi-example\.toml/);
  assert.match(html, /\/lab\/results\/kalshi_example_study\.json/);
  assert.doesNotMatch(html, /\/lab\/results\/kalshi-example\.json/);
  assert.match(html, /Study-specific units and costs/);
  assert.match(render(row({kind: 'kalshi_study', study: null})), /Saved result link unavailable/);
});

test('unrun, malformed and fixture records do not invent saved-result links', () => {
  for (const verdict of ['NOT_RUN', 'ERROR', 'IDEA']) {
    assert.doesNotMatch(render(row({verdict})), /href="[^"]*\/lab\/results\//);
  }
  for (const experiment of ['../secrets', 'bad/name', 'fx-synthetic']) {
    assert.doesNotMatch(render(row({experiment})), /href="[^"]*\/lab\/(results|experiments)\//);
  }
});

test('evidence escapes markup and stays collapsed until selected', () => {
  const e = row({hypothesis: '<script>bad()</script>', selected: {text: '<img src=x onerror=bad()>'},
    reasons: ['<svg onload=bad()>'], notes: '<iframe src=x>'});
  const html = render(e);
  assert.doesNotMatch(html, /<(script|img|svg|iframe)\b/);
  assert.match(html, /&lt;script/);
  const closed = researchPage({leaderboard: {experiments: [e]}}, {open: null, stage: 'all'}, {});
  assert.doesNotMatch(closed, /research-evidence-grid/);
  assert.match(html, /data-id="test-trend" aria-expanded="true"/);
});

const evidence = extra => ({status: 'partial', sample: {unit: 'daily return observations',
  dev: {window: ['2000-01-01', '2017-12-31'], days: 4200}, holdout: {window: ['2018-01-01', null], days: 0}},
  costs: {unit: 'bp per side', basis: 'saved development assumption', holdout_verified: false, base: 0, stress: 25,
    holdout_cost_drag_per_year: {basis: 'realized in the saved holdout', unit: 'fraction per year', base: 0, stress: 0.0125}, turnover_per_year: 0},
  provenance: {developed_at: '2026-09-20T12:00:00Z', holdout_at: '2026-09-21T12:00:00Z', data_version: 0, looks: 0,
    previous_holdouts: 0, evaluation_revision: null}, missing: ['provenance.evaluation_revision'], ...extra});

test('saved partial evidence keeps zero observations, open end, cost basis and annual drag distinct', () => {
  const html = render(row({evidence: evidence()}));
  for (const text of ['Saved evidence · partial', 'daily return observations', 'not independent samples',
    '2000-01-01 → 2017-12-31', 'open end (data end)', 'saved development assumption',
    'Not verified against the saved unseen-data test', '1.25% / year', 'realized in the saved holdout', '1 saved field unavailable']) assert.ok(html.includes(text), text);
  for (const label of ['Unseen-data observations', 'Data version', 'Unseen-data looks', 'Previous unseen-data tests']) assert.match(html, new RegExp(`${label}</dt><dd>0</dd>`));
  assert.match(html, /Unseen-data end<\/dt><dd>2026-09-25<\/dd>/);
  assert.match(html, /Requested unseen-data window<\/dt><dd>2018-01-01 → open end \(data end\)/);
  assert.match(html, /data-research-disclosure="saved"/);
  assert.match(html, /data-research-disclosure="missing"/);
  assert.match(html, /Base assumption<\/dt><dd>0\.00 bp per side/);
  assert.match(html, /Stress assumption<\/dt><dd>25\.00 bp per side/);
  assert.match(html, /Base cost drag<\/dt><dd>0\.00% \/ year/);
  assert.match(html, /Stressed turnover<\/dt><dd>0\.00 \/ year/);
  assert.match(html, /Evaluation revision<\/dt><dd><span class="muted">Unavailable/);
});

test('verified costs and evaluation revision do not pin mutable saved-result links', () => {
  const ev = evidence(), revision = 'a'.repeat(40);
  ev.status = 'ok'; ev.missing = [];
  ev.costs.basis = 'holdout record'; ev.costs.holdout_verified = true;
  ev.provenance.evaluation_revision = revision;
  const html = render(row({evidence: ev}));
  assert.match(html, /unseen-data test record · Verified in the saved unseen-data test record/);
  assert.ok(html.includes(`<code>${revision}</code>`));
  assert.match(html, /\/blob\/main\/lab\/results\/test-trend\.json/);
  assert.doesNotMatch(html, new RegExp(`/blob/${revision}/`));
  assert.match(html, /Field coverage only; not a new test or a confidence rating/);
  assert.match(html, /Developed at<\/dt><dd><time[^>]*>20 Sept? 2026 15:00 IL/);
  assert.match(html, /Unseen-data evaluated<\/dt><dd><time[^>]*>21 Sept? 2026 15:00 IL/);
  assert.match(html, /Leaderboard generated:.*not the experiment run time/);
});

test('legacy, partial and unavailable projections do not invent cost verification or provenance', () => {
  assert.match(render(row({})), /Saved sample, costs and run provenance unavailable in this response/);
  const html = render(row({evidence: {status: 'unavailable', sample: null, costs: null, provenance: null,
    reason: 'study_row', missing: ['costs.base']}}));
  assert.match(html, /Saved evidence · unavailable/);
  assert.match(html, /Verification unavailable/);
  assert.match(html, /Base assumption<\/dt><dd><span class="muted">Unavailable/);
  assert.match(html, /Unseen-data looks<\/dt><dd><span class="muted">Unavailable/);
  assert.doesNotMatch(html, /Verified in the saved holdout record/);
});

test('saved evidence text is escaped, revision validated and closed rows add no drawer', () => {
  const ev = evidence();
  ev.costs.basis = '<img src=x>'; ev.sample.unit = '<svg onload=x>';
  ev.sample.dev.window = ['<script>x</script>', null];
  ev.reason = '<iframe src=x>'; ev.missing = ['<img onerror=x>'];
  ev.provenance.evaluation_revision = 'abcdef1"><script>x</script>';
  const e = row({evidence: ev}), html = render(e);
  assert.doesNotMatch(html, /<(script|img|svg|iframe)\b/);
  assert.match(html, /&lt;img src=x&gt;/);
  assert.match(html, /&lt;script&gt;x&lt;\/script&gt; → open end \(data end\)/);
  assert.match(html, /Evaluation revision<\/dt><dd><span class="muted">Unavailable/);
  ev.provenance.evaluation_revision = 'a'.repeat(41);
  assert.match(render(e), /Evaluation revision<\/dt><dd><span class="muted">Unavailable/);
  assert.doesNotMatch(researchPage({leaderboard: {experiments: [e]}}, {open: null, stage: 'all'}, {}), /research-saved/);
});

test('AI record separates recorded vetoes, approved rule skips and insufficient samples, and counts closed ideas once, from the scorecard', async () => {
  const {researchAIRecord}=await import('./v2-views.js');
  const d={alphas:[{id:'ai-ideas',forward:{n_closed:1,n_open:1}}],ai_ideas:{pending:[],veto_record:{status:'ok',analyst_vetoes:8,ideas:10,rule_skips:1,recorded_since:'2026-09-28T14:00:00Z'}}};
  const html=researchAIRecord(d);assert.match(html,/Vetoed 8 of 10 · approved but not traded 1/);
  assert.doesNotMatch(html,/Traded 2|Traded \d/,'the sleeve forward n_closed + n_open is not a second count of ideas');
  assert.match(html,/insufficient closed sample/);
  d.ai_ideas.veto_record={status:'failed',analyst_vetoes:0,ideas:0,rule_skips:0};
  assert.match(researchAIRecord(d),/Vetoed unknown · approved but not traded unknown/);
  d.ai_ideas.scorecard={all:{n:3,hit_rate:0.6667,return:{mean:1.33},alpha:{mean:0.85},excess_tbill:{mean:1.21}}};
  // The forward record against SPY is a stat strip of served scorecard fields (UI_SPEC "Research"), not a sentence.
  const strip=researchAIRecord(d), cell=key=>strip.match(new RegExp(`data-stat="${key}"[^>]*><dt>([^<]+)</dt><dd class="stat-v ([a-z]*)"[^>]*>([^<]+)</dd>`)).slice(1);
  assert.deepEqual(cell('ai-closed'),['Closed ideas','','3']);
  assert.deepEqual(cell('ai-hit'),['Hit rate','','66.7%']);
  assert.deepEqual(cell('ai-return'),['Mean return','up','+1.33%']);
  assert.deepEqual(cell('ai-alpha'),['Alpha vs SPY','up','+0.85%']);
  assert.deepEqual(cell('ai-bills'),['vs T-bills','up','+1.21%']);
  assert.match(strip,/class="v-mn"[^>]*>AI</);
  d.alphas[0].forward={n_closed:50,n_open:1};d.ai_ideas.scorecard.all.n=12;
  assert.match(researchAIRecord(d),/12 closed ideas; no proof of edge/,'the caption reads the scorecard count, not the sleeve forward record');
  d.ai_ideas.scorecard.all.n=3;
  delete d.ai_ideas.scorecard;
  // No scorecard: a dash with its reason in the hover, never a zero.
  assert.match(researchAIRecord(d),/class="stat is-missing" data-stat="ai-alpha" data-tip="Alpha vs SPY\n/);
  assert.match(researchAIRecord(d),/No closed idea has been scored yet/);
});

test('vs luck column shows a PASS or INCUBATE Sharpe over T-bills against its window luck hurdle, amber below it', () => {
  const page = e => researchPage({leaderboard: {experiments: [e]}}, {open: null, stage: 'all'}, {});
  const luck = {window: '2018-01-01..open', sharpe_excess: 0.61, hurdle: 0.69, hurdle_range: [0.6, 0.8], looks: 27, spa_p: 0.21, clears: false};
  const html = page(row({luck_hurdle: luck}));
  assert.match(html, />vs luck</);
  assert.match(html, /<span class="warn" title="Sharpe over T-bills 0\.61 vs 0\.69, the best of 27 looks at 2018-01-01\.\.open by luck; 0\.60 to 0\.80 for N from families to looks; window bootstrap p 0\.210">0\.61 \/ 0\.69</);
  assert.match(page(row({luck_hurdle: {...luck, sharpe_excess: 1.5, clears: true}})), /<span title="[^"]+">1\.50 \/ 0\.69</);
  assert.match(page(row({luck_hurdle: {reason: 'stale: the holdout changed'}})), /<span class="muted" title="stale: the holdout changed">—</);
  assert.doesNotMatch(page(row({luck_hurdle: null})), /0\.69|undefined|NaN/);
});

test('vs cash column shows the holdout excess over T-bills, signed, and a dash with the reason when null', () => {
  const page = e => researchPage({leaderboard: {experiments: [e]}}, {open: null, stage: 'all'}, {});
  const html = page(row({holdout_excess_cash: 0.032, holdout_ann_return: 0.07, cash_rate: 0.038}));
  assert.match(html, />vs cash</);
  assert.match(html, /title="CAGR 7\.0% vs cash 3\.8%">\+3\.2%</);
  assert.match(page(row({holdout_excess_cash: -0.0057})), />−0\.6%</);
  assert.match(page(row({holdout_excess_cash: null, cash_reason: 'no holdout CAGR saved'})), /<span class="muted" title="no holdout CAGR saved">—</);
  assert.doesNotMatch(page(row({})), /undefined|NaN/);
});

test('the leaderboard shows its age and the System sources row stale flag (#3027)', () => {
  const research = {leaderboard: {experiments: [{experiment: 'a', stage: 'fail'}], generated_at: '2026-09-26T12:00:00Z'}};
  const row = status => ({name: 'Research leaderboard', status, staleAfterHours: 72});
  const stale = researchPage(research, {embedded: true, stage: 'all', boardSource: row('stale')}, {});
  const fresh = researchPage(research, {embedded: true, stage: 'all', boardSource: row('fresh')}, {});
  assert.match(stale, /data-board-stale[^>]*>Stale: no new board for over 72 hours/);
  assert.doesNotMatch(fresh, /data-board-stale/);
  assert.match(fresh, /Generated: .* IL, /);
});

test('vs luck shows the desk-wide hurdle beside the window hurdle, amber when it is not cleared (#2929)', () => {
  const page = e => researchPage({leaderboard: {experiments: [e]}}, {open: null, stage: 'all'}, {});
  const luck = {window: '2018-01-01..open', sharpe_excess: 0.61, hurdle: 0.69, looks: 27, clears: false, desk_wide_hurdle: 0.82,
    desk_wide_looks: 140, clears_desk_wide: false, source: 'lab/results/desk_reality_check.json'};
  const html = page(row({luck_hurdle: luck}));
  assert.match(html, /<small class="warn" data-desk-wide title="[^"]*140 looks[^"]*lab\/results\/desk_reality_check\.json">desk-wide 0\.82</);
  assert.match(page(row({luck_hurdle: {...luck, clears_desk_wide: true}})), /<small class="muted" data-desk-wide/);
  const none = page(row({luck_hurdle: {...luck, desk_wide_hurdle: null}}));
  assert.doesNotMatch(none, /desk-wide|undefined|NaN/);
  assert.match(none, /0\.61 \/ 0\.69/);
});

test('the verdict line states each experiment\'s served verdict in words (#3093)', () => {
  const fail = {experiment: 'a', verdict: 'FAIL', reasons: ['holdout Sharpe 0.39 vs 0.4'], holdout_t: 0.3, trials: 4};
  assert.equal(M.verdictLine(fail), 'Failed on unseen data: holdout Sharpe 0.39 vs 0.4.');
  assert.equal(M.verdictLine({verdict: 'FAIL', reasons: ['FAIL at the develop bar: X; holdout not evaluated: dev DSR 0.00 vs 0.9']}), 'Failed on the development window: X; holdout not evaluated: dev DSR 0.00 vs 0.9.');
  assert.match(M.verdictLine({verdict: 'PASS', live: true}), /^Passed every gate and trades/);
  assert.match(M.verdictLine({verdict: 'INCUBATE', live: false}), /not trading/);
  assert.equal(M.verdictLine({verdict: 'NOT_RUN'}), 'Registered, not run yet.');
  const html = researchPage({leaderboard: {experiments: [fail]}}, {open: 'a', stage: 'all'}, {});
  assert.match(html, /<p class="research-verdict"><b>Failed on unseen data: holdout Sharpe 0\.39 vs 0\.4\.<\/b>/);
});

test('the graveyard lists every FAIL with its gate, and the funnel counts add up (#3093)', () => {
  const ex = [{experiment: 'a', verdict: 'FAIL', reasons: ['dev DSR 0.5 vs 0.9 (8 trials)'], trials: 8},
    {experiment: 'b', verdict: 'FAIL', reasons: ['holdout alpha t 0.2 vs 1.0'], holdout_t: 0.2, trials: 3},
    {experiment: 'c', verdict: 'PASS', holdout_t: 2.4, live: true}, {experiment: 'd', verdict: 'NOT_RUN'}, {experiment: 'e', verdict: 'DEVELOPED'}];
  const g = M.graveyard({experiments: ex});
  assert.deepEqual(g.map(r => [r.e.experiment, r.gate]), [['b', 'Unseen data'], ['a', 'Development']]);
  assert.deepEqual(M.funnel({experiments: ex}).map(x => x[1]), [5, 4, 2, 1, 1]);
  const html = graveyardPanel({leaderboard: {experiments: ex}});
  assert.match(html, /data-research-funnel/);
  assert.equal((html.match(/<tr class="row"/g) || []).length, 2);
  assert.equal(graveyardPanel({leaderboard: {experiments: [ex[2]]}}), '');
});

test('the Research headline drops a missing fill/backtest comparison and keeps it in the hover (#2606)', () => {
  const [live, pace] = [{text: 'Live: 1 PASS, 2 on trial'}, {text: 'Fill/backtest comparison unavailable', quiet: true}];
  assert.equal(researchSentence([live, pace, {text: 'no scanner promising'}]), 'Live: 1 PASS, 2 on trial; no scanner promising.');
  assert.equal(researchSentence([pace]), 'Fill/backtest comparison unavailable.');
  assert.equal(researchForwardAnswer({alphas: [{id: 'x', state: 'PASS'}]})[1].quiet, true);
});
