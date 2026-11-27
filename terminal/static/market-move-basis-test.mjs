import test from 'node:test';
import assert from 'node:assert/strict';

test('displayed percentage and tone share decimal rounding and cannot produce directional zero', async () => {
  const {sPct,sPctFromPercent,tone}=await import('./v2-model.js');
  for (const x of [-.00049,-.0001,0,.00049]) {
    assert.equal(sPct(x),'0.0%'); assert.equal(tone(x),'');
  }
  assert.equal(sPct(-.0025),'−0.3%'); assert.equal(sPct(.0035),'+0.4%');
  assert.equal(sPctFromPercent(.35),'+0.4%'); assert.equal(sPctFromPercent(-4.85),'−4.9%');
  assert.equal(sPct(-.0485),'−4.9%'); assert.equal(tone(-.0005),'down');
  assert.equal(tone(-.04,1,1),''); assert.equal(tone(.05,1,1),'up');
});
