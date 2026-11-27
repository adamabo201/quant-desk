import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import {bundledAssetIconEntries, assetIdentity, assetIdentityInfo, assetMark, ISSUER_TILES} from './asset-identities.js';
import {ICONS} from './vendor/asset-identities/icons.js';
import {COMPANY_GLYPHS, COMPANY_SYMBOLS} from './vendor/asset-identities/company-glyphs.js';

// Conservative checks for this authored bundle's passive-content contract, not an external SVG sanitizer.
const forbidden = [
  ['script element', /<\s*(?:[\w.-]+:)?script\b/i],
  ['event-handler attribute', /\bon[^\s=/>]*\s*=/i],
  ['href attribute', /\bhref\s*=/i],
  ['foreignObject element', /<\s*(?:[\w.-]+:)?foreignObject\b/i],
  ['CSS url()', /\burl\s*\(/i],
  ['image element', /<\s*(?:[\w.-]+:)?image\b/i],
  ['style element or attribute', /<\s*style\b|\bstyle\s*=/i],
  ['text or font element', /<\s*(?:text|font)\b/i],
  ['external reference', /https?:|\/\/|\bxlink\b/i],
  ['id attribute', /\bid\s*=/i],
];

function assertPassiveSvg(name, svg) {
  assert.equal(typeof svg, 'string', `${name}: artwork must be an SVG string`);
  for (const [construct, pattern] of forbidden) {
    assert.doesNotMatch(svg, pattern, `${name}: forbidden ${construct}`);
  }
}

const icons = bundledAssetIconEntries();
test(`all ${icons.length} bundled asset SVGs and tiles contain no active or linked content`, () => {
  assert.ok(icons.length > 100, 'the actual icon bundle must not be empty');
  for (const [name, svg] of icons) assertPassiveSvg(name, svg);
});

test('the bundle guard rejects forbidden constructs and case/whitespace variants', async t => {
  const fixtures = [
    ['script', '<svg><script>alert(1)</script></svg>'],
    ['mixed-case script', '<svg><\nScRiPt\t>alert(1)</ScRiPt></svg>'],
    ['event handler', '<svg onload="alert(1)"></svg>'],
    ['mixed-case event handler', '<svg\nOnPoInTeReNtEr\t = "alert(1)"></svg>'],
    ['slash-delimited event handler', '<svg/onfocus="alert(1)"></svg>'],
    ['href', '<svg><a href="#target"/></svg>'],
    ['mixed-case href', '<svg><a\nHrEf\t = "#target"/></svg>'],
    ['namespaced href', '<svg><use xlink:href="#target"/></svg>'],
    ['mixed-case namespaced href', '<svg><use\nXLINK:HrEf\t = "#target"/></svg>'],
    ['foreignObject', '<svg><foreignObject/></svg>'],
    ['mixed-case foreignObject', '<svg><\nFoReIgNoBjEcT\t/></svg>'],
    ['CSS url()', '<svg><path fill="url(#paint)"/></svg>'],
    ['mixed-case CSS url()', '<svg style="fill:UrL\t\n (#paint)"></svg>'],
    ['image', '<svg><image/></svg>'],
    ['mixed-case image', '<svg><\nImAgE\t/></svg>'],
    ['style element', '<svg><style>*{fill:red}</style></svg>'],
    ['text', '<svg><text>x</text></svg>'],
    ['remote reference', '<svg><path d="M0 0" data-x="https://example.test/a"/></svg>'],
    ['id', '<svg><path id="a" d="M0 0"/></svg>'],
  ];
  for (const [name, svg] of fixtures) {
    await t.test(name, () => {
      assert.throws(() => assertPassiveSvg(name, svg), {code:'ERR_ASSERTION'});
    });
  }
});

test('the brand path data lives in the vendor data modules; the identity module holds logic only (#1965)', () => {
  const source = readFileSync(new URL('./asset-identities.js', import.meta.url), 'utf8');
  for (const [slug, glyph] of Object.entries(COMPANY_GLYPHS)) assert.ok(!source.includes(glyph.d), `${slug}: path data belongs in company-glyphs.js`);
  for (const svg of Object.values(ICONS)) assert.ok(!source.includes(svg.slice(0, 80)), 'coin marks belong in icons.js');
  assert.deepEqual(bundledAssetIconEntries().slice(0, Object.keys(ICONS).length), Object.entries(ICONS));
});

// WCAG 2 contrast on sRGB hex strings without '#'.
const lum = hex => [0, 2, 4].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((n, v, i) => n + v * [.2126, .7152, .0722][i], 0);
const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + .05) / (y + .05); };
const theme = readFileSync(new URL('./theme.css', import.meta.url), 'utf8');
const pages = {dark: theme.match(/--bg: #([0-9a-f]{3,6});/i)[1], light: theme.match(/html\[data-theme="light"\][^{]*\{[^}]*--bg: #([0-9a-f]{6})/i)[1]};
const six = h => h.length === 3 ? h.split('').map(c => c + c).join('') : h;

test('every tile mark is legible on its own colour, and a tile is told apart from the page in both themes', () => {
  const tiles = [];
  for (const [slug, g] of Object.entries(COMPANY_GLYPHS)) tiles.push([`company ${slug}`, g.hex, g.fg, 3]);
  for (const [issuer, t] of Object.entries(ISSUER_TILES)) tiles.push([`issuer ${issuer}`, t.bg, 'FFFFFF', 4.5]);
  assert.ok(tiles.length > 60);
  for (const [name, bg, fg, min] of tiles) assert.ok(contrast(bg, fg) >= min, `${name}: mark ${fg} on ${bg} is ${contrast(bg, fg).toFixed(2)}:1, needs ${min}:1`);
  // A black or white brand tile can match a page exactly; the hairline ring is what keeps its edge on either theme.
  for (const [name, svg] of bundledAssetIconEntries().filter(([n]) => /^(company|issuer):/.test(n))) {
    assert.match(svg, /stroke="#808080" stroke-opacity="\.4"/, `${name}: hairline ring`);
    assert.match(svg, /^<svg viewBox="0 0 32 32" aria-hidden="true" focusable="false">/, `${name}: one tile geometry`);
  }
  const ring = [0, 2, 4].map(i => Math.round(.4 * 0x80 + .6 * parseInt(six(pages.dark).slice(i, i + 2), 16)).toString(16).padStart(2, '0')).join('');
  assert.ok(contrast(ring, six(pages.dark)) > 1.5, 'the ring itself is visible on the dark page');
  const onLight = [0, 2, 4].map(i => Math.round(.4 * 0x80 + .6 * parseInt(six(pages.light).slice(i, i + 2), 16)).toString(16).padStart(2, '0')).join('');
  assert.ok(contrast(onLight, six(pages.light)) > 1.5, 'the ring itself is visible on the light page');
  const same = tiles.filter(([, bg]) => contrast(bg, six(pages.dark)) < 1.2 || contrast(bg, six(pages.light)) < 1.2).map(([n]) => n);
  assert.ok(same.length < 12, `tiles that rely on the ring alone: ${same.join(', ')}`);
});

// Every symbol a strategy or an explore sleeve trades, from the experiment files themselves.
const repo = new URL('../../', import.meta.url);
const universe = new Set();
for (const dir of ['lab/experiments/', 'lab/explore/']) {
  for (const file of readdirSync(new URL(dir, repo)).filter(f => f.endsWith('.toml'))) {
    for (const [, list] of readFileSync(new URL(dir + file, repo), 'utf8').matchAll(/^\s*(?:universe|signal_symbols)\s*=\s*\[([^\]]*)\]/gm)) {
      for (const [, sym] of list.matchAll(/"([^"]+)"/g)) if (/^[A-Z]{1,5}$/.test(sym)) universe.add(sym);
    }
  }
}
// ETFs the desk shows: the experiment universes plus the Markets boards (lab/desk/markets/movers.py, lab/desk/regime.py).
const FUNDS = ['SPY', 'QQQ', 'IWM', 'DIA', 'EFA', 'EEM', 'RSP', 'IJR', 'INDA', 'FXI', 'XLB', 'XLC', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLRE', 'XLU', 'XLV', 'XLY', 'KBE', 'XME', 'XOP',
  'SHY', 'IEF', 'TLT', 'LQD', 'HYG', 'TIP', 'AGG', 'BIL', 'UUP', 'FXA', 'FXB', 'FXC', 'FXE', 'FXF', 'FXY', 'GLD', 'IAU', 'SLV', 'GDX', 'DBC', 'DBB', 'DBA', 'USO', 'UNG', 'USL', 'UNL', 'CPER',
  'VNQ', 'VTI', 'VOO', 'VEA', 'VWO', 'BND', 'MTUM', 'QUAL', 'SIZE', 'USMV', 'VLUE', 'SVXY', 'VIXY', 'IBIT', 'ETHA', 'FBTC', 'FETH', 'GBTC', 'ETHE', 'BITO',
  'EWA', 'EWC', 'EWD', 'EWG', 'EWH', 'EWI', 'EWJ', 'EWL', 'EWN', 'EWP', 'EWQ', 'EWS', 'EWT', 'EWU', 'EWW', 'EWY', 'EWZ'];

test('every ETF the desk shows gets its issuer tile, labelled as the issuer and never as a fund logo', () => {
  assert.deepEqual(FUNDS.filter(s => !['issuer', 'underlying'].includes(assetIdentityInfo(s).kind)), []);
  for (const symbol of FUNDS) {
    const info = assetIdentityInfo(symbol), html = assetIdentity(symbol);
    assert.match(html, /<svg viewBox="0 0 32 32"/, symbol);
    assert.match(html, /asset-identity--tile/, symbol);
    assert.match(info.label, info.kind === 'issuer' ? /issuer identity for .*; not a fund-specific logo/ : /original illustration, not an official logo/, symbol);
    assert.match(assetMark(symbol), /asset-mark--tile/, symbol);
  }
  assert.notEqual(assetIdentity('SPY'), assetIdentity('GLD'), 'the exposure cue tells SPDR funds apart');
  assert.notEqual(assetIdentity('IEF'), assetIdentity('IWM'));
});

test('every stock and ETF symbol the strategies trade resolves to a tile: a brand mark, an issuer tile or the plain ticker tile', () => {
  assert.ok(universe.size > 150, `read ${universe.size} symbols from the experiment files`);
  for (const symbol of universe) {
    const html = assetIdentity(symbol), info = assetIdentityInfo(symbol);
    if (info.kind === 'unknown') {
      assert.match(html, /asset-identity--generic/, symbol);
      assert.doesNotMatch(html, /<svg/, `${symbol}: a plain ticker tile carries no brand artwork`);
      assert.match(info.label, /verified logo unavailable/);
    } else assert.match(html, /<svg/, symbol);
  }
  const marked = [...universe].filter(s => assetIdentityInfo(s).kind === 'company');
  assert.ok(marked.length >= 45, `${marked.length} universe stocks carry their brand mark`);
});

test('company marks: the brand-colour tile, the exact company named, share classes share one mark', () => {
  assert.equal(assetIdentityInfo('GOOG').icon, assetIdentityInfo('GOOGL').icon);
  assert.equal(assetIdentityInfo('AAPL').label, 'Apple company logo');
  assert.equal(assetIdentityInfo('MSFT').kind, 'company');
  assert.match(assetIdentity('AAPL'), /<circle cx="16" cy="16" r="16" fill="#000000"\/>/);
  assert.match(assetIdentity('NVDA'), /fill="#76B900"/);
  for (const symbol of Object.keys(COMPANY_SYMBOLS)) assert.ok(COMPANY_GLYPHS[COMPANY_SYMBOLS[symbol]], symbol);
  assert.equal(assetIdentityInfo('JPM').kind, 'unknown', 'no pinned source carries a JPMorgan mark: no guess');
});

test('a ticker without a mark gets the plain tile of its first letters, and a hostile string never becomes markup', () => {
  const html = assetIdentity('AMGN');
  assert.match(html, /asset-identity--unknown asset-identity--compact asset-identity--fallback asset-identity--generic/);
  assert.match(html, /<span class="asset-identity-fallback" aria-hidden="true">AM<\/span>/);
  assert.match(html, /aria-label="AMGN; verified logo unavailable"/);
  assert.doesNotMatch(assetIdentity('<b>x</b>'), /asset-identity--generic|<b>/);
  assert.doesNotMatch(assetIdentity('KXHIGHNY'), /asset-identity--generic/, 'contract tickers get no tile');
});

test('a ticker with no mark gets a stable tint class from its letters, the same on every tile (#2588)', async () => {
  const {tintOf, TINTS} = await import('./asset-identities.js');
  assert.equal(tintOf('ZZZ'), tintOf('ZZZ'));
  assert.ok(['QQQQ', 'ZZY', 'AB', 'XYZ'].every(s => tintOf(s) >= 0 && tintOf(s) < TINTS));
  assert.ok(new Set(['AB', 'ZZY', 'XYZ', 'QQQQ', 'LMNO', 'DEF']).size > 1 && new Set(['AB', 'ZZY', 'XYZ', 'QQQQ', 'LMNO', 'DEF'].map(tintOf)).size > 2, 'tints spread');
  const cls = `asset-tint-${tintOf('ZZZZ')}`;
  assert.match(assetIdentity('ZZZZ'), new RegExp(cls));
  assert.match(assetMark('ZZZZ'), new RegExp(cls));
  assert.doesNotMatch(assetIdentity('SPY'), /asset-tint/, 'a bundled tile keeps its own colours');
  assert.doesNotMatch(assetIdentity('ZZZZ') + assetMark('ZZZZ'), /style=/);
});
