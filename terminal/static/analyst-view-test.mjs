// Test suite for the AI analyst view (issue #1781, ADR 0033).
// Verifies that the panel links to the market read (written once, on Markets) and leads with shadow ideas (#1762),
// while older ideas (posts older than the current day/session window) are
// folded away and explicitly dated with their age and date.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as A from './analyst-view.js';

const desk = (over = {}) => ({
  alphas: [{id: 'ai-ideas', forward: {n: 12, pnl: -14.2, unit: 'USD'}}],
  forecasts: [{outcome: {brier_ai: 0.18}}],
  ...over,
});

test('regression test: panel fails if a post older than its window is shown as current', () => {
  const now = Date.parse('2026-11-04T15:00:00Z');
  const ai = {
    model: 'claude-sonnet-5-5',
    ranAt: '2026-11-04T14:31:00Z',
    ideas: {
      at: '2026-10-29T14:49:00Z',
      model: 'claude-sonnet',
      approved: [{name: 'MA', side: 'long', thesis: 'Payment processing volume acceleration'}],
      passed: [],
    },
    open: [],
  };
  const d = desk({
    brief: {
      source: 'analyst',
      at: '2026-11-04T14:30:00Z',
      headline: 'Tech leads market rebound after earnings beat',
      summary: 'Strong results across semi-conductors bolster risk appetite.',
      points: [{title: 'Earnings', detail: 'Semiconductor beats support momentum.'}],
      sentiment: 'Risk-on',
    },
    analyst: {
      runs: {
        runs: [{at: '2026-11-04T14:30:00Z', status: 'acted', model: 'vertex:google/gemini-3.5-flash'}],
        next_run_at: '2026-11-04T20:30:00Z',
        error: null,
      },
      shadow: {
        n: 2,
        open: 2,
        scored: 0,
        wins: 0,
        rows: [
          {symbol: 'AMD', side: 'long', verdict: 'approve', thesis: 'Wedbush reiterated Outperform', status: 'open'},
          {symbol: 'SHOP', side: 'long', verdict: 'approve', thesis: 'Wedbush reiterated Outperform', status: 'open'},
        ],
      },
    },
  });

  const v = A.analystView(ai, d, now);
  assert.equal(v.ideasOld, true, 'ideas from 2026-10-29 must be flagged as old relative to 2026-11-04');

  const html = A.analystViewHtml(v);

  // Must have the older ideas fold
  assert.ok(html.includes('<details class="av-older-ideas"'), 'older ideas must be folded away inside details.av-older-ideas');
  const [topLevel, folded] = html.split('<details class="av-older-ideas"');

  // Top level must NOT display the old ideas table as current
  assert.doesNotMatch(topLevel, /<table class="tbl av-table">[\s\S]*MA[\s\S]*<\/table>/, 'older ideas must not be shown in top-level table as current');
  assert.doesNotMatch(topLevel, />MA</, 'older idea ticker must not appear in top-level current view');

  // The fold must explicitly date the older post with its date and age
  assert.match(folded, /Older ideas from 29 Oct 16:49 IL \(6d old\) · 1 idea/);
  assert.match(folded, /These ideas are 6d old\. The scheduled brief writes no ideas, so none are new\./);
  assert.match(folded, />MA</, 'older ideas table must be inside folded details');
});

test('panel leads with today\'s brief and shadow ideas ahead of record and folded ideas', () => {
  const now = Date.parse('2026-11-04T15:00:00Z');
  const ai = {
    model: 'gemini',
    ranAt: '2026-11-04T14:31:00Z',
    ideas: {
      at: '2026-10-29T14:49:00Z',
      model: 'claude-sonnet',
      approved: [{name: 'MA', side: 'long', thesis: 'Payment volume'}],
      passed: [],
    },
    open: [],
  };
  const d = desk({
    brief: {
      source: 'analyst',
      at: '2026-11-04T14:30:00Z',
      headline: 'Tech leads market rebound',
      summary: 'Earnings optimism in tech.',
      points: [{title: 'Semis', detail: 'AMD and NVDA strength.'}],
      sentiment: 'Risk-on',
    },
    analyst: {
      runs: {runs: [{at: '2026-11-04T14:30:00Z', status: 'acted', model: 'vertex:google/gemini-3.5-flash'}]},
      shadow: {
        n: 2,
        open: 2,
        scored: 0,
        wins: 0,
        rows: [
          {symbol: 'AMD', side: 'long', verdict: 'approve', thesis: 'Wedbush Outperform', status: 'open'},
          {symbol: 'SHOP', side: 'long', verdict: 'approve', thesis: 'Q3 beat', status: 'open'},
        ],
      },
    },
  });

  const v = A.analystView(ai, d, now);
  const html = A.analystViewHtml(v);

  // The market read has one home, Markets (Today): this view links to it and never prints the brief.
  assert.match(html, /<a href="#markets">The analyst&#39;s market read, and what it rests on, is at the top of Markets →<\/a>/);
  assert.doesNotMatch(html, /Today's brief|Tech leads market rebound|Earnings optimism|AMD and NVDA strength|av-brief/);
  assert.equal(v.brief, undefined);

  // Leads with shadow ideas (#1762, ADR 0033)
  assert.match(html, /<h3>Tracked ideas<\/h3>/);
  assert.match(html, />AMD</);
  assert.match(html, />SHOP</);

  // Verification of visual hierarchy order
  const idxLead = html.indexOf('class="av-lead"');
  const idxBrief = html.indexOf('market read, and what it rests on');
  const idxShadow = html.indexOf("Tracked ideas");
  const idxRecord = html.indexOf("Its record");
  const idxOlder = html.indexOf("av-older-ideas");

  assert.ok(idxLead >= 0, 'lead sentence present');
  assert.ok(idxBrief > idxLead, 'the link to the market read follows the lead');
  assert.ok(idxShadow > idxBrief, 'tracked ideas follow the link');
  assert.ok(idxRecord > idxShadow, "record follows shadow ideas");
  assert.ok(idxOlder > idxRecord, "older ideas are folded below the record");
});

test('fresh ideas within current window are rendered directly as current and not folded', () => {
  const now = Date.parse('2026-11-04T15:00:00Z');
  const ai = {
    model: 'gemini-3.5-flash',
    at: '2026-11-04T14:30:00Z',
    open: [{symbol: 'NVDA', side: 'long'}],
    ideas: {
      at: '2026-11-04T14:00:00Z',
      model: 'gemini-3.5-flash',
      approved: [{name: 'NVDA', side: 'long', thesis: 'Fresh AI momentum', conviction: 0.8}],
      passed: [],
    },
  };
  const d = desk({
    brief: {
      source: 'analyst',
      at: '2026-11-04T14:30:00Z',
      headline: 'Fresh session update',
    },
    analyst: {
      runs: {runs: [{at: '2026-11-04T14:30:00Z', status: 'acted', model: 'vertex:google/gemini-3.5-flash'}]},
    },
  });

  const v = A.analystView(ai, d, now);
  assert.equal(v.ideasOld, false);

  const html = A.analystViewHtml(v);
  assert.doesNotMatch(html, /av-older-ideas/, 'fresh ideas must not be in av-older-ideas fold');
  assert.doesNotMatch(html, /These ideas are .* old/);
  assert.match(html, /<table class="tbl av-table">[\s\S]*NVDA[\s\S]*Filled[\s\S]*<\/table>/, 'fresh ideas shown directly in table');
});

// Row 13 of the 2026-11-12 UI review: the cited sources read 2, 4, 9, 5, 8, 6, the brief's own numbers with gaps.
test('cited sources are numbered 1, 2, 3 in the order the page shows them', () => {
  const src = n => ({n, headline: `Story ${n}`, url: `https://example.com/${n}`, source: 'Wire', at: '2026-11-11T10:00:00Z'});
  const read = {session_summary: {analyst: {headline: 'H', summary: 'S', accepted_at: '2026-11-11T10:00:00Z', freshness: 'fresh', sources: [1, 2, 3, 4, 5, 6, 7, 8, 9].map(src),
    points: [{title: 'A', detail: 'a', refs: [2]}, {title: 'B', detail: 'b', refs: [4, 9]}, {title: 'C', detail: 'c', refs: [5, 8]}, {title: 'D', detail: 'd', refs: [2, 6]}]}}};
  const call = A.analystCall(read, Date.parse('2026-11-11T12:00:00Z'));
  assert.deepEqual(call.points.map(p => p.evidence.map(e => e.n)), [[1], [2, 3], [4, 5], [1, 6]], 'the same story keeps one number');
  assert.equal(call.points[1].evidence[1].headline, 'Story 9', 'the story behind a number does not change');
});

test('#2521: tracked ideas show the ideas whose horizon spans an earnings report apart from the rest', () => {
  const base = {n: 3, open: 0, scored: 3, wins: 1, mean_return_pct: 0.5, mean_excess_pct: 0.1, rows: [
    {symbol: 'AMAT', side: 'long', verdict: 'approve', status: 'scored', return_pct: 4.2, spans_earnings: true},
    {symbol: 'MSFT', side: 'long', verdict: 'approve', status: 'scored', return_pct: -1.0, spans_earnings: false},
    {symbol: 'NVDA', side: 'long', verdict: 'approve', status: 'scored', return_pct: -1.7},
  ]};
  const html = A.shadowHtml({...base, by_earnings: {
    spanning: {scored: 1, wins: 1, mean_return_pct: 4.2}, not_spanning: {scored: 1, wins: 0, mean_return_pct: -1.0},
    unknown: {scored: 1, wins: 0, mean_return_pct: -1.7}}});
  assert.match(html, /Across an earnings report: 1 of 1 made money, mean \+4\.2[^;]*; without one: 0 of 1 made money, mean [−-]1\.0[^;]*; 1 not tagged\./);
  assert.equal((html.match(/across earnings/g) || []).length, 1, 'only the tagged idea carries the mark; untagged is unknown, not "no report"');
  assert.doesNotMatch(A.shadowHtml(base), /Across an earnings report/, 'a payload without the split says nothing about it');
});
