// The April 2027 test strip (ADR 0025): progress read from served fields, one mechanical status word, never a guess.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as D from './desk-model.js';
import * as DV from './desk-view.js';
import * as V from './v2-views.js';
import {NOW, fullDesk, fullData, emptyDesk, emptyData, fullResearch, fullRead} from './desk-budget-fixture.mjs';

M.setNow(() => Date.parse(NOW));
const at = iso => Date.parse(iso);
const desk = (ff, id = 'etf-sma-trend') => ({alphas: [{id, forward_fill: ff}]});
const fill = (n, pnl, extra = {}) => ({status: 'reconciled', n, available_n: n, pnl, since: '2026-09-25', meta: {as_of: '2026-11-02T09:00:00Z'}, ...extra});
const books = (done, of = 4) => ({reconciliation: {clean_weeks_in_a_row: done, target: of, recorded: 20}});
const run = (d, s, now = at('2026-11-02T10:00:00Z')) => D.aprilTest({desk: d, system: s, now});

test('status: on track, behind, cannot finish in time, met, unread', () => {
  assert.equal(run(desk(fill(20, 0.004)), books(1)).status, 'on track');
  assert.equal(run(desk(fill(20, -0.001)), books(1)).status, 'behind', 'the test needs a positive fill NAV');
  assert.equal(run(desk(fill(20, 0)), books(1)).status, 'behind', 'zero is not positive');
  assert.equal(run(desk(fill(126, 0.01)), books(2)).status, 'on track', 'the sessions are in, the weeks can still close');
  assert.equal(run(desk(fill(126, -0.01)), books(4)).status, 'behind');
  assert.equal(run(desk(fill(126, 0.01)), books(4)).status, 'met');
  assert.equal(run(desk(fill(20, 0.004)), books(1), ).status, 'on track');
  // Too few weekdays left for the sessions still needed, however well it goes.
  assert.equal(run(desk(fill(20, 0.004)), books(1), at('2027-03-10T10:00:00Z')).status, 'cannot finish in time');
  // Too few Sundays left for the clean weeks still needed (2027-03-28 is the last Sunday before the deadline).
  assert.equal(run(desk(fill(126, 0.004)), books(0), at('2027-03-23T10:00:00Z')).status, 'cannot finish in time');
  assert.equal(run(desk(fill(126, 0.004)), books(3), at('2027-03-23T10:00:00Z')).status, 'on track');
  assert.equal(run(desk(fill(126, 0.004)), books(2), at('2027-03-23T10:00:00Z')).status, 'cannot finish in time');
  // Unserved inputs are unread, never a verdict; an unavailable fill NAV has sessions but no sign.
  assert.equal(run(null, books(1)).status, 'unread');
  assert.equal(run(desk(fill(20, 0.004)), null).status, 'unread');
  assert.equal(run(desk(fill(20, 0.004), 'etf-tsmom-ls'), books(1)).status, 'unread', 'only etf-sma-trend is the test');
  const none = run(desk({status: 'unavailable', n: 0, available_n: 0, pnl: null}), books(0));
  assert.deepEqual([none.status, none.sessions, none.result], ['cannot finish in time', 0, null], 'no record at all with too few weekdays left');
  assert.equal(run(desk({status: 'unavailable', n: 0, available_n: 0, pnl: null}), books(0), at('2026-09-26T10:00:00Z')).status, 'unread', 'sessions with no sign yet say nothing');
  assert.equal(run(desk({status: 'partial', n: 30, available_n: 30, pnl: 0.02}), books(1)).result, null, 'a fill NAV that is not reconciled is not a result');
});

test('days left count to 2027-04-01, never negative', () => {
  assert.equal(run(desk(fill(1, 0.1)), books(0), at('2027-03-31T10:00:00Z')).daysLeft, 1);
  assert.equal(run(desk(fill(1, 0.1)), books(0), at('2027-04-05T10:00:00Z')).daysLeft, 0);
  assert.equal(run(desk(fill(1, 0.1)), books(0), at('2026-11-02T10:00:00Z')).daysLeft, 150);
});

test('the panel reads the served figures: actual value, sessions of 126, clean weeks of the target, days left, a plain sentence', () => {
  const html = DV.aprilTestBody(run(desk(fill(20, 0.0042, {vs: 1})), books(1)));
  assert.match(html, /<b class="apr-s ">On track:<\/b> the actual value is \+0\.42% after 20 of 126 sessions; 106 sessions and 3 clean weeks to go\./);
  assert.match(html, /<dt>Actual value<\/dt><dd class="stat-v up"[^>]*>\+0\.42%<\/dd>/);
  assert.match(html, /<dt>Sessions<\/dt><dd class="stat-v "[^>]*>20 of 126<\/dd>/);
  assert.match(html, /<dt>Clean weeks<\/dt><dd class="stat-v "[^>]*>1 of 4<\/dd>/);
  assert.match(html, /<dt>Days left<\/dt><dd class="stat-v "[^>]*>150<\/dd>/);
  assert.equal((html.match(/<progress class="stat-meter/g) || []).length, 2, 'sessions and clean weeks carry a meter');
  assert.match(html, /<progress class="stat-meter " max="1" value="0\.1587/);
  assert.match(html, /href="#research\/sleeve%3Aetf-sma-trend"/);
  assert.match(html, /Return band \(ADR 0041\): not served yet · fill record as of /);
  assert.doesNotMatch(html, /<h3/, 'the Desk panel names itself; Research asks for the title');
  assert.match(DV.aprilTestBody(run(desk(fill(20, 0.004)), books(1)), {title: true}), /<h3 class="apr-h">April test<\/h3>/);
  const bad = DV.aprilTestBody(run(desk(fill(20, -0.002)), books(0)));
  assert.match(bad, /<b class="apr-s warn">Not yet:<\/b> the actual value is −0\.20%; the test needs it above zero after 126 sessions\./);
  assert.match(bad, /<dd class="stat-v down"[^>]*>−0\.20%<\/dd>/);
  const late = DV.aprilTestBody(run(desk(fill(20, 0.004)), books(1), at('2027-03-10T10:00:00Z')));
  assert.match(late, /<b class="apr-s warn">Cannot finish in time:<\/b> 106 sessions and 3 clean weeks still needed, more than 22 days allow\./);
  const met = DV.aprilTestBody(run(desk(fill(126, 0.03)), books(4)));
  assert.match(met, /<b class="apr-s up">Met:<\/b> the actual value is up 3\.00% after 126 sessions and the books are clean 4 weeks running\./);
  assert.equal(DV.aprilTestBody(null), '');
  assert.equal(DV.aprilTestPanel(null), '');
});

test('an unserved input is a dash with its reason and a sentence that names it, never a zero', () => {
  const unread = DV.aprilTestBody(run(null, null));
  assert.match(unread, /<b class="apr-s ">Unread:<\/b> no fill record is served and the books record is not served\./);
  assert.match(unread, /<dd class="stat-v "><span class="stat-na">—<\/span><\/dd>/);
  assert.match(unread, /<div class="stat is-missing" data-stat="april-return" data-tip="Actual value\n[^"]*no reconciled fill record is served/);
  assert.match(unread, /data-stat="april-sessions" data-tip="Sessions\n[^"]*no fill record is served/);
  assert.match(unread, /data-stat="april-weeks" data-tip="Clean weeks\n[^"]*the books record is not served/);
  assert.doesNotMatch(unread, /<progress/, 'no meter without a reading');
  assert.doesNotMatch(unread, /0 of (126|4)/);
  assert.match(unread, /Days left<\/dt><dd class="stat-v "[^>]*>150</, 'the calendar is always known');
  const unrec = DV.aprilTestBody(run(desk({status: 'partial', n: 30, available_n: 30, pnl: 0.02}), books(1)));
  assert.match(unrec, /Unread:<\/b> the actual value is not reconciled\./);
  assert.match(unrec, /<dt>Sessions<\/dt><dd class="stat-v "[^>]*>30 of 126/);
});

test('the Desk carries the panel once, a block of its own after the side card; Research shows the same component', () => {
  const html = DV.deskPage(fullDesk(), fullData());
  assert.equal((html.match(/id="april-test"/g) || []).length, 1);
  assert.ok(html.indexOf('id="april"') > html.indexOf('id="desk-side"'));
  assert.match(html, /<section data-block="april" class="v-panel dk-april" id="april"><header class="v-bar"><h2>April test<\/h2>/);
  assert.match(html, /On track:<\/b> the actual value is \+2\.10% after 62 of 126 sessions; 64 sessions and 3 clean weeks to go\./, 'the full fixture reads served fields');
  assert.doesNotMatch(DV.deskPage(emptyDesk(), emptyData()), /0 of 126|0 of 4/, 'an empty desk invents no zero');
  assert.match(DV.deskPage(emptyDesk(), emptyData()), /Unread:<\/b> no fill record is served and the books record is not served\./);
  const research = V.researchWorkspacePage(fullDesk(), fullResearch(), {venue: 'all', state: 'all', read: fullRead(), system: fullData().system});
  assert.equal((research.match(/id="april-test"/g) || []).length, 1);
  assert.match(research, /<h3 class="apr-h">April test<\/h3>/);
  assert.ok(research.indexOf('id="april-test"') < research.indexOf('id="section:sleeves-real-money"'), 'the road to real money opens with it');
});
