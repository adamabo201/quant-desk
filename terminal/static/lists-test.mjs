import test from 'node:test';
import assert from 'node:assert/strict';
import {positionSide, sideBadge} from './lists.js';

test('sides: LONG/SHORT from Alpaca (side, or negative qty/value), YES/NO from Kalshi', () => {
  assert.equal(positionSide({side: 'short', qty: -3}), 'short');
  assert.equal(positionSide({qty: -3}), 'short'); assert.equal(positionSide({market_value: -10}), 'short'); assert.equal(positionSide({qty: 2}), 'long');
  assert.equal(positionSide({side: 'YES'}), 'yes');
  assert.match(sideBadge('short'), /class="side-badge side-short"[^>]*>SHORT</); assert.match(sideBadge('LONG'), />LONG</);
  assert.match(sideBadge('no'), /side-no[^>]*>NO</); assert.equal(sideBadge(null), '—'); assert.ok(!sideBadge('<x>').includes('<x>'));
  assert.match(sideBadge('open short'), />SELL SHORT</); assert.match(sideBadge('cover short'), />BUY TO COVER</);
});
