// Units, signs and times, in one place, so every screen says the same thing the same way.
//
// Conventions (checked against the backend):
//   * money is USD; a minus sign is U+2212 (−); P&L always carries its sign; balances do not;
//   * fractions everywhere in the terminal (0.075 = 7.5%); lab.desk.intel's percent is converted once on the
//     server (`units: 'fraction'`), the AI-ideas book's `return_pct`/`stop_pct`/`target_pct` are percent
//     (7.5 = 7.5%) and are converted here with `fromPercent`;
//   * Kalshi prices and per-contract P&L are dollars per contract, shown in cents (0.41 → 41¢);
//   * a short shows its size unsigned with a SHORT badge; its market value stays negative (Alpaca's convention);
//   * times are Israel time; where US market hours matter the New York time follows ("16:31 IL · 9:31am ET").
// Pure functions, tested under `node --test`.
export const finite = v => typeof v === 'number' && Number.isFinite(v);  // (no imports: lab-view.js imports this module)

// The one HTML escape: text and attribute values (the backtick too, for markdown output).
export const esc = value => String(value ?? '').replace(/[&<>"'`]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '`': '&#96;'}[c]));

const MINUS = '−';
const sign = v => v > 0 ? '+' : v < 0 ? MINUS : '';

// Round a served decimal once, half away from zero. Decimal shifting preserves ties
// such as 1.005 that binary multiplication would otherwise place below the midpoint.
export function roundHalfAway(v, digits = 0, scale = 1) {
  if (!finite(v)) return null;
  const [coefficient, exponent = '0'] = String(Math.abs(v)).toLowerCase().split('e');
  const [whole, fraction = ''] = coefficient.split('.');
  const integer = BigInt(whole + fraction), shift = Number(exponent) - fraction.length + Math.log10(scale) + digits;
  if (!Number.isInteger(shift)) return roundHalfAway(v * scale, digits);
  const divisor = shift < 0 ? 10n ** BigInt(-shift) : 1n;
  const rounded = shift >= 0 ? integer * 10n ** BigInt(shift)
    : integer / divisor + (integer % divisor * 2n >= divisor ? 1n : 0n);
  const magnitude = Number(rounded) / 10 ** digits;
  return magnitude === 0 ? 0 : v < 0 ? -magnitude : magnitude;
}
export function num(v, digits = 2, {signed = false, scale = 1} = {}) {
  const rounded = roundHalfAway(v, digits, scale);
  return rounded === null ? '—' : `${signed ? sign(rounded) : rounded < 0 ? MINUS : ''}${Math.abs(rounded).toFixed(digits)}`;
}

// $1,234 (whole dollars from $1,000), $12.34, $0.0403 (sub-dime amounts keep 4 decimals: fees).
// Every dollar formatter rounds once through roundHalfAway, so a tiny negative never prints "−$0.00" (#692).
const signOf = (rounded, signed) => signed ? sign(rounded) : rounded < 0 ? MINUS : '';
export function usd(v, {signed = false, whole = false} = {}) {
  if (!finite(v)) return '—';
  const a = Math.abs(v), digits = whole || a >= 1000 ? 0 : a > 0 && a < 0.1 ? 4 : 2;
  const r = roundHalfAway(v, digits), m = Math.abs(r);
  return `${signOf(r, signed)}$${digits ? m.toFixed(digits) : m.toLocaleString('en-US')}`;
}
// P&L always carries its sign and reads in cents ("−$0.09", not "−$0.0900"); only a sub-cent amount keeps 4 decimals.
export const pnl = v => { const r = roundHalfAway(v, 2); return r !== null && Math.abs(r) >= 0.01 && Math.abs(v) < 1000 ? `${sign(r)}$${Math.abs(r).toFixed(2)}` : usd(v, {signed: true}); };

// Compact dollars for chart axes and tight cells: $99.9k, $1.2M, $850, $12.50.
export function usdShort(v, {signed = false} = {}) {
  if (!finite(v)) return '—';
  const a = Math.abs(v);
  const part = (value, digits, suffix = '') => { const r = roundHalfAway(value, digits); return `${signOf(r, signed)}$${Math.abs(r).toFixed(digits)}${suffix}`; };
  if (a >= 1e6) return part(v / 1e6, a >= 1e7 ? 1 : 2, 'M');
  if (a >= 1e4) return part(v / 1e3, a >= 1e5 ? 0 : 1, 'k');
  if (a >= 100) { const r = roundHalfAway(v, 0); return `${signOf(r, signed)}$${Math.abs(r).toLocaleString('en-US')}`; }
  return part(v, 2);
}

// A fraction as a percent: 0.075 → "7.5%"; `signed` adds + / −.
export function pct(v, digits = 1, {signed = false} = {}) {
  return finite(v) ? `${num(v, digits, {signed, scale: 100})}%` : '—';
}
export const signedPct = (v, digits = 2) => pct(v, digits, {signed: true});
// Percent-unit backend fields (7.5 = 7.5%) to the terminal's fractions.
export const fromPercent = v => finite(v) ? v / 100 : null;
// Probability points between two probabilities: 0.62 − 0.55 → "+7 pts".
export const points = (a, b) => finite(a) && finite(b) ? `${sign(a - b)}${Math.abs((a - b) * 100).toFixed(0)} pts` : '—';

// ------------------------------------------------------------------ times

export const TZ = 'Asia/Jerusalem', NY = 'America/New_York';
const parts = (t, tz, opts) => new Intl.DateTimeFormat('en-GB', {timeZone: tz, ...opts}).format(new Date(t));

// "25 Sep, 16:31 IL"; with `{day: false}` just "16:31 IL".
export function ilTime(at, {day = true} = {}) {
  const t = Date.parse(at);
  if (!Number.isFinite(t)) return '—';
  return parts(t, TZ, day ? {day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit'} : {hour: '2-digit', minute: '2-digit'}) + ' IL';
}
// "9:31am ET".
export function etTime(at) {
  const t = Date.parse(at);
  if (!Number.isFinite(t)) return '—';
  const [h, m] = parts(t, NY, {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}).split(':').map(Number);
  return `${h % 12 || 12}${m ? ':' + String(m).padStart(2, '0') : ''}${h < 12 ? 'am' : 'pm'} ET`;
}
// Israel time with New York time for anything tied to US market hours: "Mon 28 Sep, 16:31 IL · 9:31am ET".
export function marketTime(at) {
  const t = Date.parse(at);
  if (!Number.isFinite(t)) return '—';
  return `${parts(t, TZ, {weekday: 'short'})} ${ilTime(at)} · ${etTime(at)}`;
}

// How long ago, as a bare duration: "45s", "5m", "3h", "2d" (never negative: a clock a few seconds ahead reads "0s").
export function age(at, now = Date.now()) {
  const t = Date.parse(at);
  if (!Number.isFinite(t)) return '—';
  const s = Math.max(0, (now - t) / 1000);
  return s < 90 ? `${Math.round(s)}s` : s < 5400 ? `${Math.round(s / 60)}m` : s < 172800 ? `${Math.round(s / 3600)}h` : `${Math.round(s / 86400)}d`;
}
// "3m ago", "5h ago", "2d ago"; "in 4h 10m" for the future (a minute of clock skew still reads "0s ago").
export function ago(at, now = Date.now()) {
  const t = Date.parse(at);
  if (!Number.isFinite(t)) return '—';
  return t - now > 60000 ? 'in ' + span(t - now) : `${age(at, now)} ago`;
}
export function span(ms) {
  if (!Number.isFinite(ms)) return '—';
  const m = Math.max(0, Math.round(ms / 60000)), d = Math.floor(m / 1440), h = Math.floor((m % 1440) / 60), mm = m % 60;
  return d ? `${d}d ${h}h` : h ? `${h}h ${mm}m` : `${mm}m`;
}
