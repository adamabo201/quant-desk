// Asset identity tiles: one round or rounded-square tile per asset, drawn from vendored geometry; provenance in
// vendor/asset-identities/README.md. No remote requests, market data or guessed identity.
//   company  round tile in the brand's own colour with its mark (Simple Icons path data, company-glyphs.js)
//   crypto   the vendored coin marks (already round, in the coin's colour)
//   fund     rounded-square tile in the issuer's colour with an issuer monogram and a small exposure cue
//   unknown  no tile in the bundle: a plain muted ticker tile drawn by the stylesheet, never a brand colour
import {ICONS} from './vendor/asset-identities/icons.js';
import {COMPANY_GLYPHS, COMPANY_SYMBOLS} from './vendor/asset-identities/company-glyphs.js';
import {esc} from './units.js';

const CRYPTO = Object.freeze({BTC:'btc', ETH:'eth', SOL:'sol', XRP:'xrp', DOGE:'doge', LTC:'ltc', LINK:'link', AVAX:'avax', ADA:'ada', AAVE:'aave', BAT:'bat', BCH:'bch', DOT:'dot', FIL:'fil', GRT:'grt', UNI:'uni', XTZ:'xtz', YFI:'yfi', CRV:'crv', SUSHI:'sushi'});
const MICROSOFT = Object.freeze({name:'Microsoft', icon:'microsoft', bg:'FFFFFF', fg:null});
const UNDERLYINGS = Object.freeze({
  SPY: {name:'State Street SPDR S&P 500 ETF Trust', exposure:'US500 / S&P 500'},
  QQQ: {name:'Invesco QQQ Trust', exposure:'Nasdaq-100'},
  GLD: {name:'SPDR Gold Shares', exposure:'Gold'},
  UUP: {name:'Invesco DB US Dollar Index Bullish Fund', exposure:'USD / U.S. dollar'},
});
// Issuer tile colours are chosen for recognition and 4.5:1 contrast with the white monogram; they are not official brand values.
export const ISSUER_TILES = Object.freeze({
  'State Street SPDR': {bg:'0B2A5B', mono:'SP', short:'SPDR'},
  iShares: {bg:'26272B', mono:'iS', short:'iShares'},
  Vanguard: {bg:'96151D', mono:'V', short:'Vanguard'},
  Invesco: {bg:'1F5FBF', mono:'IN', short:'Invesco'},
  VanEck: {bg:'006B68', mono:'VE', short:'VanEck'},
  ProShares: {bg:'5B2C83', mono:'PS', short:'ProShares'},
  USCF: {bg:'B31B34', mono:'US', short:'USCF'},
  Fidelity: {bg:'2F7A24', mono:'F', short:'Fidelity'},
  Grayscale: {bg:'3D3D45', mono:'G', short:'Grayscale'},
});
// issuer -> [symbol, exposure cue] pairs. A cue is a small pictogram for the asset class or sector; none where none is honest.
const BY_ISSUER = {
  'State Street SPDR': [['SPY','equity'], ['DIA','equity'], ['GLD','metal'], ['XLK','tech'], ['XLF','money'], ['XLE','oil'], ['XLV','health'], ['XLU','power'], ['XLRE','home'],
    ['XLB',null], ['XLC',null], ['XLI',null], ['XLP',null], ['XLY',null], ['KBE','money'], ['XME',null], ['XOP','oil'], ['BIL','bond']],
  iShares: [['IWM','equity'], ['IJR','equity'], ['EFA','globe'], ['EEM','globe'], ['INDA','globe'], ['FXI','globe'], ['IEF','bond'], ['TLT','bond'], ['SHY','bond'], ['LQD','bond'], ['HYG','bond'],
    ['TIP','bond'], ['AGG','bond'], ['IAU','metal'], ['SLV','metal'], ['MTUM','equity'], ['QUAL','equity'], ['SIZE','equity'], ['USMV','equity'], ['VLUE','equity'], ['IBIT','crypto'], ['ETHA','crypto'],
    ...['EWA','EWC','EWD','EWG','EWH','EWI','EWJ','EWL','EWN','EWP','EWQ','EWS','EWT','EWU','EWW','EWY','EWZ'].map(s => [s, 'globe'])],
  Vanguard: [['VNQ','home'], ['VTI','equity'], ['VOO','equity'], ['VEA','globe'], ['VWO','globe'], ['BND','bond']],
  Invesco: [['QQQ','equity'], ['UUP','money'], ['RSP','equity'], ['DBC','metal'], ['DBB','metal'], ['DBA',null], ...['FXA','FXB','FXC','FXE','FXF','FXY'].map(s => [s, 'money'])],
  VanEck: [['GDX','metal']],
  ProShares: [['SVXY','pulse'], ['VIXY','pulse'], ['BITO','crypto']],
  USCF: [['USO','oil'], ['UNG','oil'], ['USL','oil'], ['UNL','oil'], ['CPER','metal']],
  Fidelity: [['FBTC','crypto'], ['FETH','crypto']],
  Grayscale: [['GBTC','crypto'], ['ETHE','crypto']],
};
const FUNDS = Object.freeze(Object.fromEntries(Object.entries(BY_ISSUER).flatMap(([issuer, list]) => list.map(([symbol, cue]) => [symbol, [issuer, cue]]))));

// Cue pictograms drawn around 0,0 inside a white badge of radius 6.5: [fill paths, stroke paths].
const CUES = Object.freeze({
  equity: ['M-4.5 4.5h2.4V.5h-2.4zM-1.2 4.5h2.4V-2h-2.4zM2.1 4.5h2.4V-5H2.1z', ''],
  metal: ['M-4.6 3.6l1.4-6h6.4l1.4 6z', ''],
  oil: ['M0-4.8C2.6-1.8 3.8-.2 3.8 1.5a3.8 3.8 0 0 1-7.6 0C-3.8-.2-2.6-1.8 0-4.8z', ''],
  power: ['M1.3-5L-3 .7h2.7L-1.3 5 3-.9H.3z', ''],
  health: ['M-1.2-4.5h2.4v3.3h3.3v2.4H1.2v3.3h-2.4V1.2h-3.3v-2.4h3.3z', ''],
  home: ['M0-4.6l4.6 4.2v4.6h-9.2v-4.6z', ''],
  tech: ['M-2.6-2.6h5.2v5.2h-5.2z', 'M-1.3-4.4v1.8M1.3-4.4v1.8M-1.3 2.6v1.8M1.3 2.6v1.8M-4.4-1.3h1.8M-4.4 1.3h1.8M2.6-1.3h1.8M2.6 1.3h1.8'],
  bond: ['', 'M3.6-4L-3.6 4M-2.6-4a1.4 1.4 0 1 0 .01 0M2.6 1.2a1.4 1.4 0 1 0 .01 0'],
  money: ['', 'M2.6-2.6C2-3.8.8-4 0-4-1.6-4-2.6-3.2-2.6-2.2c0 1.1 1 1.6 2.6 2.2s2.6 1.2 2.6 2.4C2.6 3.5 1.6 4.2 0 4.2c-1 0-2.3-.4-2.8-1.6M0-5.2v10.4'],
  globe: ['', 'M-4.4 0h8.8M0-4.4v8.8M-4.4 0a4.4 4.4 0 1 0 8.8 0 4.4 4.4 0 1 0-8.8 0M-1.8 0a1.8 4.4 0 1 0 3.6 0 1.8 4.4 0 1 0-3.6 0'],
  pulse: ['', 'M-4.8 0h2.6l1.2-3.6L1 3.6 2.2 0h2.6'],
  crypto: ['', 'M-2-4V4h3.2Q3.4 4 3.4 2T1.2 0H-2M-2-4h2.8Q3-4 3-2T.8 0M-.6-5.4V-4M-.6 4v1.4M1.2-5.4V-4M1.2 4v1.4'],
});
// Monogram letters in an 8 x 12 box (the narrow I and i stems are 2 wide), stroked: font-free, so the tile is the same everywhere.
const LETTERS = Object.freeze({
  S:{w:8, d:'M7 1H3.2Q1 1 1 3.2V3.8Q1 6 3.2 6H4.8Q7 6 7 8.2V8.8Q7 11 4.8 11H1'},
  P:{w:8, d:'M1 11V1H4.6Q7 1 7 3.6T4.6 6.2H1'},
  V:{w:8, d:'M1 1L4 11L7 1'},
  N:{w:8, d:'M1 11V1L7 11V1'},
  I:{w:2, d:'M1 1V11'},
  i:{w:2, d:'M1 5V11M1 1.4v.1'},
  E:{w:8, d:'M7 1H1V11H7M1 6H5.5'},
  U:{w:8, d:'M1 1V8Q1 11 4 11T7 8V1'},
  F:{w:8, d:'M7 1H1V11M1 6H5.5'},
  G:{w:8, d:'M7 3.4Q6.5 1 4 1Q1 1 1 6T4 11Q7 11 7 7H4.2'},
});

// A fresh entry list lets the bundle contract test inspect every icon, each tile included, without exposing the registries.
export function bundledAssetIconEntries() {
  const tiles = [
    ...Object.keys(COMPANY_GLYPHS).map(slug => [`company:${slug}`, companyTile(COMPANY_GLYPHS[slug])]),
    ['company:microsoft', microsoftTile()],
    ...Object.entries(ISSUER_TILES).flatMap(([issuer, t]) => [[`issuer:${issuer}`, fundTile(issuer, null)], ...[...new Set(Object.keys(CUES))].map(c => [`issuer:${issuer}+${c}`, fundTile(issuer, c)])]),
  ];
  return [...Object.entries(ICONS), ...tiles];
}

const RING = '<{0} fill="none" stroke="#808080" stroke-opacity=".4"/>';
const wrap = inner => `<svg viewBox="0 0 32 32" aria-hidden="true" focusable="false">${inner}</svg>`;

// The mark is centred and as large as the circle allows: a square mark fills about 18 of 32, a wide wordmark up to 24.
function companyTile(g) {
  const [x, y, w, h] = g.box, k = Math.min(25.6 / Math.hypot(w, h), 24 / Math.max(w, h)), n = v => Number(v.toFixed(2));
  return wrap(`<circle cx="16" cy="16" r="16" fill="#${g.hex}"/><path transform="translate(${n(16 - k * (x + w / 2))} ${n(16 - k * (y + h / 2))}) scale(${n(k)})" fill="#${g.fg}" d="${g.d}"/>${RING.replace('{0}', 'circle cx="16" cy="16" r="15.5"')}`);
}
function microsoftTile() {
  const sq = (x, y, c) => `<rect x="${x}" y="${y}" width="6.6" height="6.6" fill="#${c}"/>`;
  return wrap(`<circle cx="16" cy="16" r="16" fill="#${MICROSOFT.bg}"/>${sq(8.7, 8.7, 'F25022')}${sq(16.7, 8.7, '7FBA00')}${sq(8.7, 16.7, '00A4EF')}${sq(16.7, 16.7, 'FFB900')}${RING.replace('{0}', 'circle cx="16" cy="16" r="15.5"')}`);
}
function monogram(text, cx, cy, room) {
  const letters = [...text].map(c => LETTERS[c]);
  const width = letters.reduce((n, l) => n + l.w, 0) + 3 * (letters.length - 1);
  const s = Math.min(letters.length === 1 ? 1.5 : 1.4, room / width);
  let x = 0, paths = '';
  for (const l of letters) { paths += `<path transform="translate(${x} 0)" d="${l.d}"/>`; x += l.w + 3; }
  const n = v => Number(v.toFixed(2));
  return `<g transform="translate(${n(cx - width * s / 2)} ${n(cy - 6 * s)}) scale(${n(s)})" fill="none" stroke="#FFF" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${paths}</g>`;
}
function fundTile(issuer, cue) {
  const t = ISSUER_TILES[issuer], c = CUES[cue];
  const badge = c ? `<circle cx="25" cy="25" r="6.5" fill="#FFF"/><g transform="translate(25 25)" fill="#${t.bg}" stroke="#${t.bg}" stroke-width="1.1" stroke-linecap="round" stroke-linejoin="round">${c[0] ? `<path stroke="none" d="${c[0]}"/>` : ''}${c[1] ? `<path fill="none" d="${c[1]}"/>` : ''}</g>` : '';
  const mark = c ? monogram(t.mono, 13, 12.5, 16) : monogram(t.mono, 16, 16, 18);
  return wrap(`<rect width="32" height="32" rx="8" fill="#${t.bg}"/>${mark}${badge}${RING.replace('{0}', 'rect x=".5" y=".5" width="31" height="31" rx="7.5"')}`);
}

// Only known crypto bases get quote-suffix normalization. Arbitrary stock symbols stay intact.
export function assetIdentityInfo(value) {
  const raw = String(value ?? '').trim().toUpperCase();
  let symbol = raw;
  for (const base of Object.keys(CRYPTO)) {
    if ([base, `${base}/USD`, `${base}USD`, `${base}/USDT`, `${base}USDT`, `${base}-USDT-SWAP`, `${base}-USD`].includes(raw)) { symbol = base; break; }
  }
  if (symbol === 'US-TREASURY') return {symbol, kind:'context', label:'U.S. Treasury yield context; government bond illustration', icon:'treasury', fallback:'US'};
  if (Object.hasOwn(CRYPTO, symbol)) return {symbol, kind:'crypto', label:`${symbol} asset logo`, icon:CRYPTO[symbol], fallback:symbol, tile:{shape:'circle'}};
  if (Object.hasOwn(COMPANY_SYMBOLS, symbol)) {
    const g = COMPANY_GLYPHS[COMPANY_SYMBOLS[symbol]];
    return {symbol, kind:'company', label:`${g.name} company logo`, icon:COMPANY_SYMBOLS[symbol], fallback:symbol, tile:{shape:'circle', bg:g.hex, fg:g.fg}};
  }
  if (symbol === 'MSFT') return {symbol, kind:'company', label:'Microsoft company logo', icon:'microsoft', fallback:'MSFT', tile:{shape:'circle', bg:MICROSOFT.bg, fg:MICROSOFT.fg}};
  if (Object.hasOwn(FUNDS, symbol)) {
    const [issuer, cue] = FUNDS[symbol], t = ISSUER_TILES[issuer];
    const tile = {shape:'square', bg:t.bg, fg:'FFFFFF', cue};
    if (Object.hasOwn(UNDERLYINGS, symbol)) {
      const underlying = UNDERLYINGS[symbol];
      return {symbol, kind:'underlying', issuer, label:`${symbol} · ${underlying.name}; underlying exposure: ${underlying.exposure}; original illustration, not an official logo`, icon:`${issuer}+${cue}`, fallback:symbol, tile};
    }
    return {symbol, kind:'issuer', issuer, label:`${issuer} issuer identity for ${symbol}; not a fund-specific logo`, icon:cue ? `${issuer}+${cue}` : issuer, fallback:t.short, tile};
  }
  return {symbol:raw, kind:'unknown', label:`${raw || 'Unknown asset'}; verified logo unavailable`, icon:null, fallback:raw || '?'};
}

// The tile's SVG for an info record, or null when the bundle has none.
function tileArt(info) {
  if (info.kind === 'crypto') return ICONS[info.icon] || null;
  if (info.kind === 'company') return info.icon === 'microsoft' ? microsoftTile() : companyTile(COMPANY_GLYPHS[info.icon]);
  if (info.kind === 'issuer' || info.kind === 'underlying') return fundTile(info.issuer, info.tile.cue);
  return ICONS[info.icon] || null;
}

// A held asset's name from this bundle (companies and underlyings only), else null: the Desk's fallback when the
// server's positions_index row carries no name (it serves one from Alpaca's asset list and a coin map).
export function knownAssetName(value) {
  const symbol = String(value ?? '').trim().toUpperCase();
  if (symbol === 'MSFT') return MICROSOFT.name;
  const slug = COMPANY_SYMBOLS[Object.hasOwn(COMPANY_SYMBOLS, symbol) ? symbol : ''];
  return (slug && COMPANY_GLYPHS[slug].name) || UNDERLYINGS[symbol]?.name || null;
}

// Adjacent ticker/name stays visible in the consuming view. A ticker with no tile in the bundle is a plain muted tile of its
// first two letters (the stylesheet draws it; label: verified logo unavailable), never initials posing as a brand.
export function assetIdentity(symbol, {size = 'compact'} = {}) {
  const info = assetIdentityInfo(symbol);
  const compact = size === 'compact' ? ' asset-identity--compact' : '';
  const art = tileArt(info);
  const generic = !art && /^[A-Z]{1,5}$/.test(info.symbol) ? ' asset-identity--generic' : '';
  const text = generic ? info.fallback.slice(0, 2) : info.fallback;
  const inner = art || `<span class="asset-identity-fallback" aria-hidden="true">${esc(text)}</span>`;
  const tile = art && info.tile ? ' asset-identity--tile' : '';
  const hue = generic ? ` asset-tint-${tintOf(info.symbol)}` : '';
  return `<span class="asset-identity asset-identity--${info.kind}${compact}${tile}${art ? '' : ' asset-identity--fallback'}${generic}${hue}" role="img" aria-label="${esc(info.label)}" title="${esc(info.label)}">${inner}</span>`;
}

// A ticker with no mark gets a stable tint from its own letters (#2588): the same name is the same colour on every page, so a
// row is findable by eye. One of 6 tint classes (cool hues only: red, green and amber carry meaning here) (the CSP blocks style attributes); the letters stay the design system's.
export const TINTS = 6;
export const tintOf = symbol => { let h = 0; for (const c of String(symbol || '')) h = (h * 31 + c.charCodeAt(0)) % TINTS; return h; };

// The Desk's position mark: the bundled tile when there is one, else a neutral monogram of the ticker (grey, never a
// brand colour, and its label says no logo is on file). One fixed square for every row so the names line up.
export function assetMark(symbol, {mono = null} = {}) {
  const info = assetIdentityInfo(symbol), art = tileArt(info);
  const letters = String(mono ?? info.symbol).replace(/[^A-Z0-9]/gi, '').slice(0, 3).toUpperCase() || '?';
  const label = art ? info.label : `${info.symbol || 'Asset'}; no logo on file`;
  const tile = art && info.tile ? ' asset-mark--tile' : '';
  return `<span class="asset-mark asset-mark--${art ? info.kind : 'mono'}${tile}${art ? '' : ` asset-tint-${tintOf(info.symbol)}`}" role="img" aria-label="${esc(label)}" title="${esc(label)}">${art || `<span aria-hidden="true">${esc(letters)}</span>`}</span>`;
}
