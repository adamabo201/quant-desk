// Human-readable names for Kalshi contracts, derived from the ticker itself
// ("KXBTCD-26SEP2517-T80499.99" → "Bitcoin above $80,500 at 5pm ET, Sep 25").
// Pure functions: no DOM, safe under `node --test`.

const MONTHS = {JAN: 'Jan', FEB: 'Feb', MAR: 'Mar', APR: 'Apr', MAY: 'May', JUN: 'Jun', JUL: 'Jul', AUG: 'Aug', SEP: 'Sep', OCT: 'Oct', NOV: 'Nov', DEC: 'Dec'};
// Series prefix → [label, strike unit]. Unit '$' prints dollars, '%' a percentage, '' a plain number.
export const SERIES = {
  KXBTCD: ['Bitcoin', '$'], KXBTC: ['Bitcoin', '$'], KXBTCMAXY: ['Bitcoin yearly high', '$'], KXETHD: ['Ethereum', '$'], KXETH: ['Ethereum', '$'],
  KXSOLD: ['Solana', '$'], KXSOL: ['Solana', '$'], KXXRPD: ['XRP', '$'], KXDOGED: ['Dogecoin', '$'],
  KXINX: ['S&P 500', ''], KXINXU: ['S&P 500', ''], KXNASDAQ100: ['Nasdaq-100', ''], KXNASDAQ100U: ['Nasdaq-100', ''],
  KXFEDDECISION: ['Fed decision', 'fed'], KXFED: ['Fed funds upper bound', '%'], KXCPI: ['CPI m/m', '%'], KXCPIYOY: ['CPI y/y', '%'],
  KXCPICORE: ['Core CPI m/m', '%'], KXGDP: ['Real GDP (annualized)', '%'], KXAAAGASM: ['US gas price (AAA)', '$'], KXAAAGASW: ['US gas price (AAA)', '$'],
  KXPAYROLLS: ['Nonfarm payrolls', ''], KXU3: ['Unemployment rate', '%'], KXJOBLESS: ['Jobless claims', ''],
};

const hour = h => h === 0 ? '12am' : h < 12 ? `${h}am` : h === 12 ? '12pm' : `${h - 12}pm`;
const number = (v, unit) => {
  if (unit === '$') return '$' + v.toLocaleString('en-US', {maximumFractionDigits: v < 10 ? 2 : 0, minimumFractionDigits: v < 10 ? 2 : 0});
  if (unit === '%') return `${v}%`;
  return v.toLocaleString('en-US', {maximumFractionDigits: 2});
};

// "26SEP2517" → {date: 'Sep 25', time: '5pm ET'}; "26OCT" → {date: 'Oct 2026'}; "26OCT30" → {date: 'Oct 30'}.
export function kalshiDate(part) {
  const m = String(part ?? '').match(/^(\d{2})([A-Z]{3})(\d{2})?(\d{2})?$/);
  if (!m || !MONTHS[m[2]]) return null;
  const [, yy, mon, dd, hh] = m;
  if (!dd) return {date: `${MONTHS[mon]} 20${yy}`};
  return {date: `${MONTHS[mon]} ${Number(dd)}`, time: hh != null && Number(hh) < 24 ? `${hour(Number(hh))} ET` : null};
}

// A name derived from the ticker alone, or null when the series is unknown.
export function kalshiTickerName(ticker) {
  const parts = String(ticker ?? '').toUpperCase().split('-');
  const series = SERIES[parts[0]];
  if (!series || parts.length < 2) return null;
  const [label, unit] = series, when = kalshiDate(parts[1]), strike = parts[2] || '';
  let what = '';
  if (unit === 'fed') {
    const f = strike.match(/^([HC])(\d+)$/);
    what = f ? (Number(f[2]) === 0 ? ': hold' : `: ${f[1] === 'H' ? 'hike' : 'cut'} ${f[2]}bp`) : strike ? `: ${strike}` : '';
  } else {
    const t = strike.match(/^([TB])?(-?\d+(?:\.\d+)?)$/);
    if (t) {
      let v = Number(t[2]);
      // Thresholds are quoted one cent under the round number ("T80499.99" means above $80,500).
      if (t[1] !== 'B' && unit === '$' && Math.abs(v * 100 - Math.round(v * 100)) < 1e-6 && Math.round(v * 100) % 100 === 99) v = Math.round(v * 100 + 1) / 100;
      what = t[1] === 'B' ? ` in the ${number(v, unit)} range` : ` above ${number(v, unit)}`;
    } else if (strike) what = ` ${strike}`;
  }
  const time = when?.time ? ` at ${when.time}, ${when.date}` : when ? `, ${when.date}` : '';
  return `${label}${what}${time}`;
}
