// Trade direction: the LONG/SHORT (Alpaca) and YES/NO (Kalshi) badges. Pure helpers, tested under `node --test`.
import {esc} from './units.js';

// LONG or SHORT for an Alpaca position (Alpaca reports shorts with negative qty and market value), YES or NO for Kalshi.
export function positionSide(p) {
  const s = String(p?.side ?? '').toLowerCase();
  if (['long', 'short', 'yes', 'no'].includes(s)) return s;
  return Number(p?.qty) < 0 || Number(p?.market_value) < 0 ? 'short' : 'long';
}

const SIDE_TEXT = {long: 'LONG', short: 'SHORT', yes: 'YES', no: 'NO', buy: 'BUY', sell: 'SELL', 'open short': 'SELL SHORT', 'cover short': 'BUY TO COVER', 'open long': 'BUY', 'close long': 'SELL'};
const SIDE_CLASS = {long: 'long', short: 'short', yes: 'yes', no: 'no', buy: 'buy', sell: 'sell', 'open short': 'short', 'cover short': 'cover', 'open long': 'buy', 'close long': 'sell'};
const SIDE_TITLE = {long: 'Long: profits when the price rises', short: 'Short: profits when the price falls', yes: 'Holds YES: pays $1 if the event happens',
  no: 'Holds NO: pays $1 if the event does not happen', 'open short': 'Sell that opens (or adds to) a short position', 'cover short': 'Buy that closes a short position'};

export function sideBadge(side) {
  const s = String(side ?? '').toLowerCase();
  if (!SIDE_TEXT[s]) return s ? `<span class="side-badge">${esc(String(side).toUpperCase())}</span>` : '—';
  return `<span class="side-badge side-${SIDE_CLASS[s]}"${SIDE_TITLE[s] ? ` title="${esc(SIDE_TITLE[s])}"` : ''}>${SIDE_TEXT[s]}</span>`;
}
