// Booked Alpaca AI ideas shared by the Desk and the position drawer. No proposal or
// summary feed may establish a held idea; each book key remains a distinct record.
import {finite} from './units.js';
const positivePrice = value => (typeof value === 'number' || typeof value === 'string' && value.trim() !== '')
  && Number.isFinite(Number(value)) && Number(value) > 0 ? Number(value) : null;
const sameSymbol = (a, b, cls) => {
  if (typeof a !== 'string' || !a || typeof b !== 'string' || !b) return false;
  const normalize = symbol => cls === 'crypto' ? symbol.toUpperCase().replaceAll('/', '') : symbol.toUpperCase();
  return normalize(a) === normalize(b);
};

export const aiOnly = owners => Array.isArray(owners) && owners.length === 1 && owners[0] === 'ai-ideas';

export function positionIdeas(desk, symbol, owners, side, cls) {
  if (!Array.isArray(owners) || !owners.includes('ai-ideas')) return [];
  const heldSide = typeof side === 'string' ? side.toLowerCase() : null;
  const book = desk?.accounts?.ai_ideas?.ideas;
  if (!['long', 'short'].includes(heldSide) || !book || typeof book !== 'object' || Array.isArray(book)) return [];
  return Object.entries(book).filter(([, idea]) => idea && sameSymbol(idea.symbol, symbol, cls)
    && idea.venue === 'alpaca' && idea.side === heldSide && ['open', 'exiting'].includes(idea.status))
    .map(([id, idea]) => ({...idea, id}));
}

// Count matches before checking fill prices: an incomplete second record still
// makes the position ambiguous. Its complete peer must not stand for both ideas.
export function positionIdea(desk, symbol, owners, side, cls) {
  if (!aiOnly(owners)) return null;
  const ideas = positionIdeas(desk, symbol, owners, side, cls);
  return ideas.length === 1 && positivePrice(ideas[0].entry_price) != null ? ideas[0] : null;
}

export function ideaLevels(idea) {
  const entry = positivePrice(idea?.entry_price);
  if (!['long', 'short'].includes(idea?.side) || entry == null) return {};
  const side = idea.side === 'short' ? -1 : 1;
  return {stop: finite(idea.stop_pct) && idea.stop_pct > 0 ? positivePrice(entry * (1 - side * idea.stop_pct / 100)) : null,
    target: finite(idea.target_pct) && idea.target_pct > 0 ? positivePrice(entry * (1 + side * idea.target_pct / 100)) : null};
}

export function ideaExitAt(idea) {
  if (!idea) return null;
  const start = Date.parse(idea.horizon_from || idea.entered_at);
  const exit = new Date(idea.flatten_by ? Date.parse(idea.flatten_by)
    : Number.isFinite(start) && finite(idea.horizon_days) && idea.horizon_days > 0 ? start + idea.horizon_days * 86400000 : NaN);
  return Number.isFinite(exit.getTime()) ? exit.toISOString() : null;
}

// Distances use the held mark, never a proposal quote. Signed distance distinguishes
// an unhit level from a mark already through it for both long and short ideas.
export function ideaDistances(idea, mark) {
  const price = positivePrice(mark), levels = ideaLevels(idea);
  if (price == null || !['long', 'short'].includes(idea?.side)) return {};
  const sign = idea.side === 'short' ? -1 : 1;
  return {stop: levels.stop ? sign * (price - levels.stop) / price * 100 : null,
    target: levels.target ? sign * (levels.target - price) / price * 100 : null};
}

export function ideaConviction(value) {
  if (!finite(value) || value < 0 || value > 1) return 'Unknown';
  return `${value < .4 ? 'low' : value < .7 ? 'medium' : 'high'} (${value} of 1)`;
}

export function ideaThesis(value) {
  const copy = typeof value === 'string' ? value.trim() : '';
  for (const boundary of copy.matchAll(/(?<=[.!?])\s+(?=[A-Z])/g)) {
    const token = (copy.slice(0, boundary.index).match(/\S+$/)?.[0] || '').replace(/^[\("'“‘]+/, '');
    if (/^(?:[A-Za-z]\.)+$/.test(token) || /^(?:vs|al|Mr|Mrs|Dr|Inc|Corp)\.$/i.test(token)) continue;
    return {lead: copy.slice(0, boundary.index), rest: copy.slice(boundary.index + boundary[0].length)};
  }
  return {lead: copy, rest: ''};
}
