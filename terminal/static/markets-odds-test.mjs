// Implied odds on the recorded Markets payload (fixtures/markets-2026-11-14/, plan step O of #2835): one Fed time from
// the Fed's own calendar, a forecast far from both venues flagged with its age and review date, and the contract's
// exact wording beside its price.
import {readFileSync} from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import * as M from './v2-model.js';
import * as E from './economy.js';

const DIR = new URL('./fixtures/markets-2026-11-14/', import.meta.url);
const fixture = name => JSON.parse(readFileSync(new URL(`${name}.json`, DIR), 'utf8'));
const NOW = Date.parse('2026-11-14T20:41:00Z');
M.setNow(() => NOW);
const desk = fixture('desk'), fed = fixture('fed');
const html = E.econOdds(desk, {fed, nowcasts: fixture('nowcasts'), errors: {}}, NOW);
const text = h => h.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

test('the Fed time is the statement time once: the header says it, the rows carry only a market close date', () => {
  assert.match(text(html), /statement Wed 21:00 IL/);
  assert.doesNotMatch(text(html), /20:59|19:59/);
  assert.match(text(html), /market closes 9 Dec/);
});

test('a forecast 30 points or more from both venues is labelled with its age and review date', () => {
  assert.match(text(html), /far from the market: forecast written 31h ago, review was due 3 Nov/);
  const rows = E.oddsRows(desk);
  assert.equal(E.farFromMarket({p: 0.25, kalshi: 0.89, poly: 0.88, updatedAt: '2026-11-13T13:46:07Z', reviewBy: '2026-11-20T00:00:00Z'}, NOW),
    'far from the market: forecast written 31h ago, review due 20 Nov');
  assert.equal(E.farFromMarket({p: 0.25, kalshi: 0.89, poly: 0.4}, NOW), '');  // one venue within 30 points
  assert.equal(E.farFromMarket({p: 0.25, kalshi: 0.5, poly: null}, NOW), '');  // 25 points
  assert.ok(rows.every(r => r.updatedAt !== undefined));
});

test('the contract wording sits by its price and the caption says what "hike" sums', () => {
  assert.equal(E.contractWording('KXFEDDECISION-26DEC-H25', fed), 'Hike 25bps');
  assert.equal(E.contractWording('KXCPI-26OCT', fed), '');
  assert.match(text(html), /Kalshi contract: "Hike 25bps" only/);
  assert.match(text(html), /"hike" adds every hike outcome \(25bp and larger\)/);
});
