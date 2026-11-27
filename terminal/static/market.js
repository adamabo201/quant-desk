// Live-market helpers for the terminal: symbols, prices, the world session chips and the command bar. Pure functions (no DOM) so they run under `node --test`.
import {finite} from './units.js';

export const TZ = 'Asia/Jerusalem';  // the terminal's display timezone
// Bases we treat as crypto when typed without a quote currency ("sol" → SOL/USD).
export const CRYPTO = new Set(['BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'DOT', 'LTC', 'BCH', 'UNI', 'AAVE', 'SHIB', 'PEPE',
  'BONK', 'WIF', 'TRUMP', 'HYPE', 'ONDO', 'RENDER', 'ARB', 'POL', 'FIL', 'GRT', 'LDO', 'CRV', 'SUSHI', 'YFI', 'XTZ', 'BAT', 'SKY', 'USDC', 'USDT']);

// ------------------------------------------------------------------ symbols

// Alpaca positions report crypto as "AAVEUSD"; market data wants "AAVE/USD".
export function chartSymbol(symbol, assetClass) {
  const s = String(symbol ?? '').trim().toUpperCase();
  if (!s || s.includes('/')) return s;
  if (assetClass === 'crypto') { const m = s.match(/^([A-Z0-9]+?)(USD|USDT|USDC)$/); if (m) return `${m[1]}/${m[2]}`; }
  return s;
}

// What a typed string refers to: a Kalshi ticker, a crypto pair or a stock. Null when it cannot be a symbol.
export function parseSymbol(text) {
  const s = String(text ?? '').trim().toUpperCase().replace(/\s+/g, '');
  if (!s) return null;
  if (s.includes('-')) return /^[A-Z0-9][A-Z0-9.\-]{2,79}$/.test(s) ? {kind: 'kalshi', ticker: s} : null;
  if (s.includes('/')) return /^[A-Z0-9]{1,10}\/(USD|USDT|USDC|BTC)$/.test(s) ? {kind: 'alpaca', symbol: s, cls: 'crypto'} : null;
  const pair = s.match(/^([A-Z0-9]+?)(USD|USDT|USDC)$/);
  if (pair && CRYPTO.has(pair[1])) return {kind: 'alpaca', symbol: `${pair[1]}/${pair[2]}`, cls: 'crypto'};
  if (CRYPTO.has(s)) return {kind: 'alpaca', symbol: `${s}/USD`, cls: 'crypto'};
  return /^[A-Z]{1,6}(\.[A-Z]{1,2})?$/.test(s) ? {kind: 'alpaca', symbol: s, cls: 'us_equity'} : null;
}

// ------------------------------------------------------------------ formatting

// Four significant digits below ordinary cent precision keep tiny marks and
// nearby stops distinct. The chart tick and visible price use the same precision.
export function priceFormat(v) {
  const a = Math.abs(v);
  const precision = finite(v) && a > 0 ? Math.max(2, Math.min(20, 3 - Math.floor(Math.log10(a)))) : 2;
  return {type: 'price', precision, minMove: 10 ** -precision};
}
export function fmtPrice(v) {
  if (!finite(v)) return '—';
  const a = Math.abs(v), legacy = a >= 1 ? 2 : a >= 0.01 ? 4 : a >= 0.0001 ? 6 : 8;
  const digits = Math.max(legacy, priceFormat(v).precision);
  return v.toLocaleString('en-US', {minimumFractionDigits: legacy, maximumFractionDigits: digits});
}
export const signedPct = (v, digits = 2) => finite(v) ? `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v * 100).toFixed(digits)}%` : '—';
export const cents = v => { if (!finite(v)) return "—"; const c = Math.round(v * 1000) / 10; return `${Number.isInteger(c) ? c : c.toFixed(1)}¢`; };

// ------------------------------------------------------------------ time zones

const FORMATTERS = new Map();
function zoned(ms, tz) {
  let f = FORMATTERS.get(tz);
  if (!f) FORMATTERS.set(tz, f = new Intl.DateTimeFormat('en-US', {timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', weekday: 'short'}));
  const o = {};
  for (const p of f.formatToParts(new Date(ms))) o[p.type] = p.value;
  return {y: +o.year, mo: +o.month, d: +o.day, h: +o.hour % 24, mi: +o.minute, s: +o.second, wd: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].indexOf(o.weekday)};
}
const offsetMs = (ms, tz) => { const p = zoned(ms, tz); return Date.UTC(p.y, p.mo - 1, p.d, p.h, p.mi, p.s) - Math.floor(ms / 1000) * 1000; };

// Lightweight Charts draws timestamps as UTC; shift them so the axis reads Israel time.
export const chartTime = (sec, tz = TZ) => Math.round(sec + offsetMs(sec * 1000, tz) / 1000);

export function countdown(ms) {
  if (!finite(ms)) return '—';
  const m = Math.max(0, Math.round(ms / 60000)), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60), mi = m % 60;
  return d ? `${d}d ${h}h` : h ? `${h}h ${String(mi).padStart(2, '0')}m` : `${mi}m`;
}
