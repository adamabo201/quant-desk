// #3277: the Research sleeve dollar line and the Execution overnight move. Display only; both fields are served (#3009, #3195).
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as R from './v2-research.js';
import {overnightMove} from './v2-execution.js';

const line = (extra = {}) => ({allocation: 34154.58, realized: 120.4, unrealized: 310.22, fees: 1.1, nav_usd: 34584.1, identity_gap: null, fills: 12, held: 3, status: 'whole', unmarked: [], ...extra});
const sd = (l, extra = {}) => ({as_of: '2026-11-20T21:00:00Z', sleeves: {'etf-sma-trend': l}, ...extra});

test('the dollar line reads as the spec words it, with its fill count and as_of', () => {
  const html = R.sleeveDollarsHtml(sd(line()), 'etf-sma-trend');
  assert.match(html, /allocation \$34,154\.58 \+ realized \$120\.40 \+ unrealized \$310\.22 − fees \$1\.10 = NAV \$34,584\.10/);
  assert.match(html, /12 fills · as of 20 Nov 23:00 IL/);
  assert.doesNotMatch(html, /identity-gap/);
});
test('a negative realized or unrealized term reads as a subtraction', () => {
  assert.match(R.sleeveDollarsHtml(sd(line({realized: -50, unrealized: -2})), 'etf-sma-trend'), /− realized \$50\.00 − unrealized \$2\.00/);
});
test('a non-null identity gap is amber and says what it differs from', () => {
  const html = R.sleeveDollarsHtml(sd(line({identity_gap: -12.5})), 'etf-sma-trend');
  assert.match(html, /<small class="warn" data-identity-gap>differs from the fill NAV by \$12\.50<\/small>/);
});
test('a partial line names its unmarked symbols and shows no NAV', () => {
  const html = R.sleeveDollarsHtml(sd(line({status: 'partial', nav_usd: null, unmarked: ['SPY', 'QQQ']})), 'etf-sma-trend');
  assert.match(html, /no NAV: SPY, QQQ unmarked/);
  assert.doesNotMatch(html, /= NAV/);
});
test('an error is a dash with its reason; a sleeve without a line shows nothing', () => {
  assert.match(R.sleeveDollarsHtml({as_of: 'x', error: 'ledger unreadable'}, 'a'), /data-sleeve-dollars="a">— <small>ledger unreadable/);
  assert.equal(R.sleeveDollarsHtml(sd(line()), 'crypto-x'), '');
  assert.equal(R.sleeveDollarsHtml(undefined, 'a'), '');
});

const move = (extra = {}) => ({overnight: {gap_bp: -85, bp: 85, venue: 'bybit', token: 'AAPLXUSDT', close_date: '2026-11-19', as_of: '2026-11-20T05:55:00Z', stale: false, ...extra}});
test('the overnight move shows the signed bp, close, venue and time', () => {
  const html = overnightMove(move());
  assert.match(html, /24\/7 \+85 bp vs the 19 Nov close \(Bybit, 07:55 IL\)/);
  assert.match(html, /data-overnight="live"/);
  assert.doesNotMatch(html, /warn/);
});
test('a stale move is amber and says so; a null bp shows its reason, never 0', () => {
  const stale = overnightMove(move({stale: true}));
  assert.match(stale, /class="exec-why warn"[^>]*data-overnight="stale"/);
  assert.match(stale, /, stale\)/);
  const none = overnightMove({overnight: {bp: null, reason: 'not tokenized'}});
  assert.match(none, /24\/7: not tokenized/);
  assert.doesNotMatch(none, /\b0 bp/);
  assert.equal(overnightMove({}), '');
});
test('a plan order carries its overnight into the working-order row', () => {
  const desk = {plan: {value: {session_at: '2099-01-01T14:30:00Z', orders: [{symbol: 'AAPL', side: 'buy', qty: 2, type: 'market', ...move()}]}}};
  assert.equal(M.workingOrders(desk).find(r => r.symbol === 'AAPL').overnight.bp, 85);
});
