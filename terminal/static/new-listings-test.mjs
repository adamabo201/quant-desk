// intel.new_listings on the Markets page (#3059): the first-day move is written against its basis; no rows, no panel.
import test from 'node:test';
import assert from 'node:assert/strict';
import {marketNewListings, listingMoveWords} from './v2-markets.js';

const row = o => ({symbol: 'NEWC', name: 'Newco Inc', price: 118.2, price_at: '2026-11-20T15:10:00Z', open: 111.5, offer_price: 83,
  move_pct: 42.4, move_basis: 'vs offer price', dollar_volume: 12400000, volume_basis: 'full market, Alpaca most-actives',
  listing: 'listed', headline: {headline: 'Newco prices IPO above range'}, headline_status: 'found', ...o});

test('a first-day row names its basis in words and shows the percent as served', () => {
  const html = marketNewListings({intel: {new_listings: [row(), row({symbol: 'OPEN', offer_price: null, move_pct: 6, move_basis: "vs today's open", headline: null, headline_status: 'none today'})]}});
  assert.match(html, /New listings/);
  assert.match(html, /\+42\.4% vs \$83\.00 offer/);
  assert.match(html, /\+6\.0% vs today&#39;s open/);
  assert.match(html, /\$12\.4M/);
  assert.match(html, /Newco prices IPO above range/);
  assert.match(html, /none today/);
});

test('no first-day rows render nothing, and a name not listed is left out', () => {
  assert.equal(marketNewListings({intel: {new_listings: []}}), '');
  assert.equal(marketNewListings({intel: {}}), '');
  assert.equal(marketNewListings({intel: {new_listings: [row({listing: 'not_listed'})]}}), '');
  assert.equal(listingMoveWords(row({move_pct: null, move_basis: null})), 'no offer price or open to compare');
});
