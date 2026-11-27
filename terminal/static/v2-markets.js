// Trader room v2: page 3, Markets (the market read, boards, movers, news, the instrument panel).
// Split out of v2-views.js (ADR 0024); v2-views.js re-exports everything here.
import * as M from './v2-model.js';
import {marketsLens} from './ai-lens.js';
import {assetIdentity} from './asset-identities.js';
import {marketMoveState, marketObservationText, sessionDay, treasuryObservation} from './session-summary.js';
import {moodModel, moodGloss, moodReadingRows, rangeBar, readingWhen} from './mood.js';
import {createSources} from './sources.js';
import {analystCall, analystCallHtml} from './analyst-view.js';
import {aiLens, panel, muted, failLine, nsLine, num, key, vcode, segmented, spark, table, statStrip, liveCols, notReportingLine, collapseSame} from './v2-ui.js';
import {plainRead} from './terms.js';

const {esc, finite} = M;

// ---------------------------------------------------------------- 3 Markets
// A market time in words: a session close, a date only, or "13 Nov 14:37 IL".
export const marketTime = at => /^\d{4}-\d{2}-\d{2} close$/.test(String(at || '')) ? `${at} (session)` : /^\d{4}-\d{2}-\d{2}$/.test(String(at || '')) ? `${at} (date only)` : Number.isFinite(Date.parse(at)) ? `${M.dayIL(at)} ${M.hmIL(at)} IL` : 'time unavailable';
const marketPercent = value => M.sPctFromPercent(value);
// A story's own publication time, UTC first and then the page's local clock (IL): "published 17:23 UTC · 20:23 IL".
// Only a full ISO time counts; a missing or date-only value is "time unknown", and a collection time is never passed in.
const newsUtcDay = new Intl.DateTimeFormat('en-GB',{timeZone:'UTC',day:'2-digit',month:'short'});
const newsUtcHm = new Intl.DateTimeFormat('en-GB',{timeZone:'UTC',hour:'2-digit',minute:'2-digit'});
const newsPublished = at => {
  const t = typeof at === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(at) ? Date.parse(at) : NaN;
  if (!Number.isFinite(t)) return 'time unknown';
  const sameDay = newsUtcDay.format(t) === M.dayIL(at);
  return `<time datetime="${esc(at)}" title="${esc(at)}">published ${newsUtcDay.format(t)} ${newsUtcHm.format(t)} UTC · ${sameDay ? '' : `${esc(M.dayIL(at))} `}${esc(M.hmIL(at))} IL</time>`;
};
// Exposure as served by /api/market_read: exposure_usd (null = unknown, 0 = nothing held in it) and exposure_symbols.
const newsExposure = n => {
  const usd = n.exposure_usd, symbols = (Array.isArray(n.exposure_symbols) ? n.exposure_symbols : []).filter(x => typeof x === 'string' && x).map(esc);
  return typeof usd !== 'number' || !Number.isFinite(usd) ? 'exposure unknown' : usd > 0 ? `exposure ${M.kUsd(usd)}${symbols.length ? ` in ${symbols.join(', ')}` : ''}` : 'no held exposure';
};
const metricCaption = m => {
  if (!m) return 'Field provenance unavailable';
  return `${m.status || 'status unavailable'} · ${m.source || 'source unavailable'} · ${marketObservationText(m, marketTime)}`;
};
const metricCoverage = m => {
  const c = m?.coverage;
  return Number.isInteger(c?.have) && Number.isInteger(c?.need) && c.have >= 0 && c.need > 0 && c.have <= c.need
    ? `${c.have} of ${c.need}` : null;
};
const fieldEvidence = m => `${metricCaption(m)}${metricCoverage(m) ? ` · history/input coverage ${metricCoverage(m)}` : ''}`;
const regimeContributor = (c, r) => c.scored === true && finite(c.z) && (!Object.hasOwn(c,'in_score') || c.in_score === true)
  && !marketRecords(r?.metric?.excluded_components).some(e => e.key === c.key);
const regimeCoverage = r => {
  if (r?.metric && Object.hasOwn(r.metric,'score_coverage')) {
    const counted = metricCoverage({coverage:r.metric.score_coverage});
    return counted ? `${counted} declared score inputs counted` : 'Declared score-input coverage unavailable';
  }
  const returned = marketRecords(r?.components).filter(c => c.scored === true);
  return metricCoverage(r?.metric) ? `${metricCoverage(r.metric)} declared score inputs available`
    : `${returned.filter(c => regimeContributor(c,r)).length} of ${returned.length} returned scored inputs available · declared coverage unavailable`;
};
export function cryptoMarketRibbon(rows) {
  if (!Array.isArray(rows) || !rows.length) return '';
  const btc = rows.find(r => r.symbol === 'BTC');
  const eth = rows.find(r => r.symbol === 'ETH');
  const dislocs = rows.map(r => r.dislocation_bps).filter(finite);
  const maxDisloc = dislocs.length ? Math.max(...dislocs) : null;
  const activeVenues = new Set();
  for (const r of rows) {
    if (finite(r.ref_mid)) activeVenues.add('coinbase');
    if (r.quotes && typeof r.quotes === 'object') {
      for (const [v, q] of Object.entries(r.quotes)) {
        if (q && !q.blocked && !q.error) activeVenues.add(v);
      }
    }
  }
  const vCount = activeVenues.size;
  const items = [];
  if (btc && finite(btc.ref_mid)) {
    const d = finite(btc.change_24h) ? ` ${num(btc.change_24h, M.sPct(btc.change_24h))}` : '';
    items.push(`<span class="ribbon-item"><span class="ribbon-label">BTC</span> <span class="ribbon-val">${M.price(btc.ref_mid)}</span>${d}</span>`);
  }
  if (eth && finite(eth.ref_mid)) {
    const d = finite(eth.change_24h) ? ` ${num(eth.change_24h, M.sPct(eth.change_24h))}` : '';
    items.push(`<span class="ribbon-item"><span class="ribbon-label">ETH</span> <span class="ribbon-val">${M.price(eth.ref_mid)}</span>${d}</span>`);
  }
  if (finite(maxDisloc)) {
    items.push(`<span class="ribbon-item"><span class="ribbon-label">Max Disloc</span> <span class="ribbon-val">${M.bp(maxDisloc)} bp</span></span>`);
  }
  if (vCount > 0) {
    items.push(`<span class="ribbon-item"><span class="ribbon-label">Venues</span> <span class="ribbon-val">${vCount} active</span></span>`);
  }
  if (!items.length) return '';
  return `<div class="market-ribbon" role="region" aria-label="Crypto market structure">${items.join('')}</div>`;
}

export function cryptoBoard(cv, ui) {
  // Served but null: the market-data job has not written a snapshot yet (it is a read, not a missing feature).
  if (cv === null) return muted('No market-data snapshot yet: the job writes one every minute.');
  if (!Array.isArray(cv?.rows)) return nsLine(M.NS.cross);
  const rows = cv.rows;
  const cols = [
    {h: 'Symbol', p: 1, cell: r => `<span class="nm">${esc(r.symbol)}</span>`},
    {h: 'Mid (CB)', p: 1, n: 1, cell: r => M.price(r.ref_mid)},
    {h: '24h', p: 2, n: 1, cell: r => num(r.change_24h, M.sPct(r.change_24h))},
    {h: 'Disloc. bp', p: 2, n: 1, title: 'Max − min mid across venues, basis points', cell: r => M.bp(r.dislocation_bps)},
    {h: '', p: 3, cell: r => spark(r.spark, 'neutral')},
    ...M.PERPS.map(v => ({h: `${M.code(v)} fund`, p: 3, n: 1, title: `${M.venueName(v)} perp funding, annualised`, cell: r => {
      const q = r.quotes?.[v], f = q?.funding_ann, hi = r.best?.short === v, lo = r.best?.long === v;
      if (!finite(f) && q?.blocked) return `<span class="muted" title="${esc(q.error || 'blocked')}">blocked</span>`;
      return `<span class="${hi ? 'hi' : lo ? 'lo' : ''}"${q?.error ? ` title="${esc(q.error)}"` : ''}>${finite(f) ? M.num(f * 100, 1) : '—'}</span>`;
    }})),
    {h: 'Basis bp', p: 3, n: 1, title: 'Perp over spot, median across venues', cell: r => {
      const b = M.PERPS.map(v => r.quotes?.[v]?.basis_bps).filter(finite).sort((x, y) => x - y);
      return b.length ? M.bp(b[Math.floor(b.length / 2)]) : '—';
    }},
    {h: 'Best pair', p: 2, cell: r => r.best ? `<span title="${esc(r.best.kind)}: long ${esc(M.venueName(r.best.long))}, short ${esc(M.venueName(r.best.short))}">L ${vcode(r.best.long)} S ${vcode(r.best.short)}</span>` : '—'},
    {h: 'Scenario net', p: 1, n: 1, title: 'Model scenario: spot gap or funding carry minus stressed costs; not earned profit', cell: r => r.best ? `<span class="${r.best.tradeable ? 'up' : 'muted'}" title="${esc(r.best.kind || 'Scenario')} · ${esc(r.best.why || '')}: gross ${M.bp(r.best.gross_bps)} − fees ${M.bp(r.best.fees_bps)} − spread ${M.bp(r.best.spread_bps)}">${M.sBp(r.best.net_bps)}</span>` : '—'},
  ];
  return cryptoMarketRibbon(rows) + table(cols, rows, {id: 'cross-table', rowAttrs: r => `data-id="${esc(r.symbol)}"`, expand: {isOpen: r => ui.open === r.symbol, body: () => ''}, empty: 'No cross-venue rows.'});
}
export function eventsBoard(cv, desk = null) {
  if (cv === null) return muted('No market-data snapshot yet: the job writes one every minute.');
  if (!Array.isArray(cv?.events)) return nsLine(M.NS.events);
  // Quotes the service does not call live go (audit #3, #3350); a quote from an edge that trades nothing says "not
  // traded", never a green net as if we would take it.
  const fresh = cv.events.filter(M.eventLive), hidden = cv.events.filter(e => !M.eventLive(e)), stale = hidden.length;
  const shadow = e => !M.eventTraded(e, desk);
  const cols = [
    {h: 'Question', p: 1, cell: e => `<span title="${esc(e.question)}${M.quoteAge(e.freshness?.age_min) ? ` · quote ${esc(M.quoteAge(e.freshness.age_min))} old` : ''}">${esc(e.question)}</span>`},
    {h: 'KAL', p: 1, n: 1, cell: e => M.cents(e.kalshi?.mid, 1)},
    {h: 'PM', p: 2, n: 1, cell: e => M.cents(e.polymarket?.mid, 1)},
    {h: 'Books', p: 3, n: 1, title: 'De-vigged sharp sportsbook consensus', cell: e => e.sportsbook ? M.cents(e.sportsbook.mid, 1) : '<span class="muted">—</span>'},
    {h: 'Gap ¢', p: 2, n: 1, cell: e => M.sNum(e.gap_c, 1)},
    {h: 'Fee ¢', p: 3, n: 1, cell: e => M.num(e.fee_c, 1)},
    {h: 'Net ¢', p: 1, n: 1, cell: e => `<span class="${e.tradeable && !shadow(e) ? 'up' : 'muted'}"${shadow(e) ? ' title="Its edge trades nothing: tracked, not traded"' : ''}>${M.sNum(e.net_c, 1)}</span>`},
    {h: 'Alpha', p: 2, cell: e => `<span class="nmb"><a class="nm" href="${esc(M.routeFor('alpha', e.alpha))}">${esc(e.alpha)}</a>${shadow(e) ? `<b class="st st-shadow" title="${esc(M.alphaOf(desk, e.alpha)?.state || '')}: scored, not traded">NOT TRADED</b>` : ''}</span>`},
  ];
  const note = stale ? `<p class="v-empty ns">${stale} quote${stale === 1 ? '' : 's'} hidden, not current prices: ${esc(M.eventsHidden(hidden))}</p>` : '';
  return (cv.events_error ? failLine('cross_venue.events', cv.events_error) : '') + note + table(cols, fresh, {empty: stale ? 'No live quote.' : 'No matched events.'});
}
// `detail` is the symbol's /api/markets/cross payload: undefined or 'loading' while it loads, null when the endpoint
// does not serve the new series yet.
export function marketDetail(desk, sym, detail, read) {
  const r = (desk?.cross_venue?.rows || []).find(x => x.symbol === sym);
  if (!r) return '';
  const loading = detail === undefined || detail === 'loading';
  const legend = `<div class="legend">${['coinbase', ...M.PERPS].map(v => `<span>${key(v)}${esc(M.code(v))}</span>`).join('')}</div>`;
  // A pane draws only with recorded history; an empty history (the first minutes after a deploy) is one line.
  const priceChart = `<div class="chart ch-cross" data-chart="cross" data-id="${esc(sym)}"></div><p class="cap">Top: Coinbase mid (1D). Below: each venue's mid minus Coinbase, in bp.</p>`;
  const fundChart = `<div class="chart ch-fund" data-chart="funding" data-id="${esc(sym)}"></div><p class="cap">Perp funding by venue, annualised % (7D).</p>`;
  const body = detail === null ? nsLine(M.NS.crossSeries) : loading ? `${legend}${priceChart}${fundChart}`
    : !detail.hasPrices && !detail.hasFunding ? muted(`No ${sym} history recorded yet: the market-data job adds a point every minute.`)
    : `${legend}${detail.hasPrices ? priceChart : muted(`No ${sym} price history recorded yet.`)}${detail.hasFunding ? fundChart : detail.funding7d === null ? nsLine('/api/markets/cross?range=7D funding') : muted(`No ${sym} funding history recorded yet.`)}`;
  const charts = panel(`${sym} across venues`, body, {fixture: !loading && M.isFixture(detail), tag: loading ? 'loading' : '', id: 'detail'});
  const br = loading || !detail ? [] : detail.brackets || [];
  const brackets = detail === null ? nsLine('/api/markets/cross brackets') : loading ? muted('Loading…')
    : detail.brackets === null ? `<p class="v-empty ns">${esc(M.clip(detail.brackets_note || 'not served yet: /api/markets/cross brackets', 200))}</p>` : br.length ? table([
    {h: 'Strike', p: 1, n: 1, cell: b => M.price(b.strike)},
    {h: 'KAL', p: 1, n: 1, cell: b => M.cents(b.kalshi_p, 1)},
    {h: 'Perps', p: 1, n: 1, title: 'Probability implied by the perp price', cell: b => M.cents(b.perp_p, 1)},
    {h: 'Gap ¢', p: 1, n: 1, title: 'Bold when the gap exceeds the fee', cell: b => `<span class="${Math.abs(b.gap_c) > b.fee_c ? 'hi' : ''}">${M.sNum(b.gap_c, 1)}</span>`},
    {h: 'Fee ¢', p: 2, n: 1, cell: b => M.num(b.fee_c, 0)},
  ], br) : muted(`No Kalshi brackets for ${sym}.`);
  return charts + (br.length ? panel('Event probabilities', brackets, {tag: 'Kalshi 5pm ET', fixture: !loading && M.isFixture(detail)}) : '');
}

// Locally drawn identity marks; unknown assets use their ticker, never a guessed remote logo URL.
const assetMark = symbol => assetIdentity(symbol);
export function marketPricePanel(desk, ui, state, read = null) {
  const symbols = M.marketChartSymbols(desk, read), selected = symbols.includes(ui.priceSymbol) ? ui.priceSymbol : symbols.includes('SPY') ? 'SPY' : symbols[0];
  if (!selected) return panel('Market prices', muted('No price instruments supplied by the market-data service.'));
  const range = ui.priceRange === '7D' ? '7D' : '1D', candles = ui.priceMode === 'candles', crypto = M.isCryptoMarket(selected), bars = M.marketCandleBars(state?.payload), points = crypto ? M.marketPricePoints(state?.payload) : bars.map(b => [new Date(b.time * 1000).toISOString(), b.close]);
  const tools = segmented('price-mode', [['line', crypto ? 'Midpoint line' : 'Daily close'], ['candles', 'Trade candles']], candles ? 'candles' : 'line', {size: 'sm'}) + segmented('price-range', crypto ? [['1D', '1D'], ['7D', '7D']] : [['1D', '63 daily bars'], ['7D', '252 daily bars']], range, {size: 'sm'});
  const quoteRows = desk?.cross_venue?.rows || [];
  const picker = `<label class="market-picker">Context instrument<select id="market-chart-symbol">${symbols.map(s => `<option value="${esc(s)}"${s === selected ? ' selected' : ''}>${esc(s)} · ${esc((read?.today?.leanings || []).find(r => r.asset === s)?.name || (read?.sectors || []).find(r => r.symbol === s)?.name || M.MARKET_NAMES[s] || (M.isCryptoMarket(s) ? 'Crypto spot' : 'ETF / equity'))}</option>`).join('')}</select></label>`;
  const cards = (crypto ? [selected] : []).map(symbol => quoteRows.find(r => r.symbol === symbol) || {symbol}).map(r => `<button type="button" class="market-quote ${r.symbol === selected ? 'selected' : ''}" data-price-symbol="${esc(r.symbol)}" aria-pressed="${r.symbol === selected}">${assetMark(r.symbol)}<span class="quote-name"><b>${esc(r.symbol)}</b><small>${esc(M.MARKET_NAMES[r.symbol] || r.symbol)}</small></span><span class="quote-price">${finite(r.ref_mid) ? M.price(r.ref_mid) : 'Quote unavailable'}<small class="${M.tone(r.change_24h)}">${finite(r.change_24h) ? `${M.sPct(r.change_24h)} · 24h` : '24h unavailable'}</small></span></button>`).join('');
  const n = candles ? bars.length : points.length, stale = state?.error || state?.payload?.stale;
  const status = stale ? muted(`Price-history request failed. ${n ? 'Previously loaded history retained; not current.' : 'No price history available.'}`) : !state || state.loading ? muted('Loading recorded prices…') : '';
  const chart = n >= (candles ? 1 : 2) ? `<div class="chart ch-market-price" data-chart="market-price" data-id="${esc(selected)}"></div>` : state?.payload ? muted(candles ? crypto ? 'No valid OHLC bars supplied. Midpoint line remains available with its separate source.' : 'No valid daily OHLC bars supplied. No equity candles or closing-price line can be drawn.' : n ? 'Only one recorded price: a trend cannot yet be drawn.' : 'No recorded history in this range.') : '';
  const stamp = i => candles ? new Date(bars[i].time * 1000).toISOString() : points[i][0];
  const coverageTime = i => !crypto ? `${stamp(i).slice(0,10)} session` : marketTime(stamp(i));
  const coverage = n ? `<p class="market-caption">${n} recorded ${candles ? 'bars' : 'points'} · ${esc(coverageTime(0))} → ${esc(coverageTime(n - 1))} · latest ${M.price(candles ? bars.at(-1).close : points.at(-1)[1])}${crypto ? ` · last recorded ${esc(M.ago(stamp(n - 1)))}` : ''}</p>` : '';
  const fillView = M.marketFillView(ui.fills?.items, selected, M.marketPriceTimes(bars, points, candles), M.marketFillInterval(selected, range));
  const fillCaption = n >= (candles ? 1 : 2) ? `<p class="market-caption" data-fills-caption>${esc(M.marketFillCaption(ui.fills, fillView, selected))}</p>` : '';
  const req = M.marketCandleRequest(selected, range);
  const source = candles || !crypto ? `${esc(String(state?.payload?.feed || 'Alpaca trade-bar feed (awaiting response)').replace(/\s+through \d+ \w+ ago/, ''))} · ${esc(req.symbol)} · ${esc(state?.payload?.tf || req.tf)} ${candles ? 'OHLC' : 'closing prices'} · ${req.limit} bars requested · UTC chart axis. ${candles ? 'White up / dark down.' : 'Daily close line from the same bar feed.'} ${crypto ? 'USD spot, not a perpetual.' : 'Daily equity bars are session observations; a closed market is not a source failure.'}` : `Coinbase spot midpoint · USD · requested ${range} · ${range === '1D' ? '5-minute' : 'hourly'} recording buckets · UTC chart axis. Market data, not an executable quote.`;
  const rejected = candles && Array.isArray(state?.payload?.bars) ? state.payload.bars.length - bars.length : 0;
  return panel(`${selected} price`, `${picker}${crypto ? `<div class="market-quotes" role="group" aria-label="Price instrument">${cards}</div><p class="market-caption">Quote card: Coinbase USD midpoint; change uses the recorded 24h reference. ${candles ? 'Chart uses a separate Alpaca OHLC source.' : ''}</p>` : ''}<p class="market-caption">${source}${M.isFixture(state?.payload) || desk?._fixture_detail ? ' Fixture / saved history.' : ''}</p>${status}${chart}${coverage}${fillCaption}${rejected ? muted(`${rejected} invalid or duplicate bars omitted.`) : ''}<details class="market-disclosure" data-market-disclosure="price-method"><summary>Method</summary><p>Chart selection is market context, not a holding or an instruction to trade. History may cover less than the requested range. Active instrument refreshes at most every 5 minutes while this page is visible.</p></details>`, {tools, cls: 'wide', id: 'market-prices'});
}
// DESIGN-30: compact source-backed overview. Screeners without listing validation stay out.
export const marketRecords = value => Array.isArray(value) ? value.filter(x => x && typeof x === 'object' && !Array.isArray(x)) : [];
const marketText = value => typeof value === 'string' ? value : '';
const marketHttps = (url, label) => {
  try { const u = new URL(url); if (u.protocol === 'https:' && !u.username && !u.password) return `<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>`; } catch {}
  return `<span>${esc(label)}</span>`;
};
export function treasuryCurveSvg(rates) {
  const curve = marketRecords(rates?.curve).filter(p => finite(p.yield_pct));
  const tenors = ['1M','3M','6M','1Y','2Y','5Y','10Y','30Y'];
  const pts = tenors.map((t, i) => {
    const pt = curve.find(p => p.tenor === t);
    return pt ? {tenor: t, yield_pct: pt.yield_pct, idx: i} : null;
  }).filter(Boolean);
  if (pts.length < 2) return '';
  const yields = pts.map(p => p.yield_pct);
  const minYield = Math.min(...yields), maxYield = Math.max(...yields);
  const span = maxYield > minYield ? maxYield - minYield : 1;
  const w = 280, h = 64, padL = 18, padR = 18, padT = 16, padB = 20;
  const plotW = w - padL - padR, plotH = h - padT - padB;

  const getX = idx => Math.round(padL + (idx / 7) * plotW);
  const getY = y => Math.round(padT + plotH - ((y - minYield) / span) * plotH);

  const coords = pts.map(p => ({x: getX(p.idx), y: getY(p.yield_pct), tenor: p.tenor, yield_pct: p.yield_pct}));
  const pathD = coords.map((c, i) => `${i === 0 ? 'M' : 'L'} ${c.x} ${c.y}`).join(' ');

  const circles = coords.map(c => `<circle cx="${c.x}" cy="${c.y}" r="2.5" class="curve-pt"><title>${esc(c.tenor)}: ${M.num(c.yield_pct, 2)}%</title></circle>`).join('');
  const tenorLabels = coords.map(c => `<text x="${c.x}" y="${h - 6}" text-anchor="middle" class="curve-tenor">${esc(c.tenor)}</text>`).join('');

  const spreads = rates?.spreads || {};
  const is2s10sInv = finite(spreads['2s10s_bp']) && spreads['2s10s_bp'] < 0;
  const is3m10yInv = finite(spreads['3m10y_bp']) && spreads['3m10y_bp'] < 0;
  let invBadge = '';
  if (is2s10sInv || is3m10yInv) {
    const invLabel = is2s10sInv ? `INVERTED 2s10s ${M.sNum(spreads['2s10s_bp'], 1)} bp` : `INVERTED 3m10y ${M.sNum(spreads['3m10y_bp'], 1)} bp`;
    invBadge = `<g class="curve-inv-warn"><rect x="85" y="2" width="110" height="12" rx="2" class="inv-badge"/><text x="140" y="10.5" text-anchor="middle" class="inv-text">${esc(invLabel)}</text></g>`;
  }

  return `<div class="treasury-curve-svg"><svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" role="img" aria-label="US Treasury yield curve"><path d="${pathD}" class="curve-line"/>${circles}${tenorLabels}${invBadge}</svg></div>`;
}

export function treasuryPanel(read) {
  const r = read?.rates || read?.session_summary?.rates || {}, curve = marketRecords(r.curve).filter(p => finite(p.yield_pct));
  const tenors = ['1M','3M','6M','1Y','2Y','5Y','10Y','30Y'];
  const rows = tenors.map(t => curve.find(p => p.tenor === t)).filter(Boolean);
  const bp = n => finite(n) ? `${n > 0 ? '+' : ''}${M.num(n,1)} bp` : '—';
  const grid = rows.map(p => `<div><dt>${esc(p.tenor)}</dt><dd>${M.num(p.yield_pct,2)}%</dd><small class="${M.tone(r.previous?.change_bp?.[p.tenor])}">${bp(r.previous?.change_bp?.[p.tenor])}</small></div>`).join('');
  const observation = treasuryObservation(r);
  const svgCurve = treasuryCurveSvg(r);
  return panel('US Treasury curve', `${rows.length ? `<details data-market-disclosure="treasury-curve"><summary class="treasury-curve-summary"><span class="treasury-summary-title">Full curve &amp; maturity spreads</span>${svgCurve}</summary><p class="market-caption">${esc(observation.observed)} · ${esc(observation.comparison)} · ${esc(observation.status)}. Daily observations, not live quotes.</p><dl class="treasury-curve">${grid}</dl><p class="market-caption">10Y − 2Y: ${bp(r.spreads?.['2s10s_bp'])} · 10Y − 3M: ${bp(r.spreads?.['3m10y_bp'])}.</p></details>` : '<p class="mo-empty">The official yield curve is not available in this snapshot.</p>'}<details data-market-disclosure="treasury-source"><summary>Method</summary><p>${marketHttps(r.source_url, r.source_name || 'U.S. Treasury')} · ${esc(r.basis || 'par yield, end of day')}. Yield changes compare the supplied dated records in basis points, not bond-price returns. ETF holdings such as TLT remain separate trading instruments. Context only; not scored as a strategy signal.</p>${observation.reason ? `<p>Status reason: ${esc(observation.reason)}</p>` : ''}${observation.retrievedAt ? `<p>Retrieved ${esc(marketTime(observation.retrievedAt))}; retrieval time is separate from the observation date.</p>` : ''}${observation.error ? `<p>${r.retrieval_error ? 'Retrieval error' : 'Source error'}: ${esc(observation.error)}. Any displayed numbers retain their original observation date.</p>` : ''}</details>`, {cls:'wide',id:'x-treasury-yields'});
}
const MOVER_BASES = {
  session_vs_prior_close: {label:'Regular vs prior close', short:'Prior close', segment:'regular'},
  premarket_vs_prior_close: {label:'Premarket vs prior close', short:'Premarket / prior close', segment:'pre'},
  postmarket_vs_prior_close: {label:'After-hours vs prior close', short:'After-hours / prior close', segment:'after'},
  postmarket_vs_session_close: {label:'After-hours vs session close', short:'After-hours / same close', segment:'after'},
};
const moverDate = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0,10) === value;
const moverInstant = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value));
const moverDateFormat = new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'});
const moverNyDate = value => {
  const parts = moverDateFormat.formatToParts(new Date(value));
  return ['year','month','day'].map(type => parts.find(p => p.type === type).value).join('-');
};
const moverTime = value => moverInstant(value) ? `<time datetime="${esc(value)}" title="${esc(value)}">${esc(marketTime(value))} · ${esc(new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}).format(new Date(value)))} ET</time>` : esc(marketText(value) || 'Not supplied');
// Consume the supplied calendar decision; do not derive sessions, reference closes or returns here.
export function moverPair(r) {
  const basis = Object.hasOwn(MOVER_BASES, r.change_basis) ? MOVER_BASES[r.change_basis] : null;
  const reasons = {
    missing_price:'Price or price time is missing.', missing_reference:'Reference close or reference-bar time is missing.',
    outside_calendar:'The source calendar does not cover this pair.', invalid_reference:'The reference is not a valid session close.',
    invalid_price:'The source rejected the price observation.', price_before_reference:'The price predates its reference close.',
    price_after_expected:'The price session is later than the expected session at collection.',
    stale_reference:'The reference is stale for this price session.', stale_price:'The price is stale for the collection phase.',
    unverifiable:'The source cannot verify this comparison pair.',
  };
  let reason = '';
  if (r.pair_status !== 'valid') reason = Object.hasOwn(reasons, r.pair_status) ? reasons[r.pair_status] : r.pair_status ? 'Unknown pair status; excluded from ranking.' : 'Session-pair metadata was not supplied.';
  else if (!basis || !['pre','regular','after','closed'].includes(r.session_phase)) reason = 'Comparison basis or collection phase is unknown.';
  else if (![r.price_session,r.ref_session,r.expected_session].every(moverDate) || ![r.price_at,r.ref_at,r.collected_at].every(moverInstant) || !finite(r.ref_close) || r.ref_close <= 0 || !finite(r.price) || r.price <= 0 || !finite(r.change_pct)) reason = 'The comparison contract is incomplete or has an unusable value.';
  else if (moverNyDate(r.price_at) !== r.price_session || moverNyDate(r.ref_at) !== r.ref_session) reason = 'Timestamp New York dates conflict with the supplied price or reference session.';
  else if ([0,6].includes(new Date(r.expected_session).getUTCDay())) reason = 'The expected session falls on a weekend.';
  else if (r.expected_session > moverNyDate(r.collected_at)) reason = 'The expected session is later than the New York collection date.';
  else if (r.session_phase !== 'closed' && r.expected_session !== moverNyDate(r.collected_at)) reason = 'Active collection phase conflicts with the expected New York date.';
  else if (r.price_session !== r.expected_session) reason = 'Price session differs from the expected session at collection.';
  else if (r.price_segment !== basis.segment || (r.session_phase !== 'pre' && r.price_segment === 'pre')) reason = 'Price segment conflicts with the supplied basis or collection phase.';
  else if (r.change_basis === 'postmarket_vs_session_close' ? r.ref_session !== r.price_session : r.ref_session >= r.price_session) reason = 'Reference session conflicts with the comparison basis.';
  else if (Date.parse(r.price_at) < Date.parse(r.ref_at) || Date.parse(r.price_at) > Date.parse(r.collected_at) + 5 * 60000 || Date.parse(r.ref_at) > Date.parse(r.collected_at)) reason = 'Observation times conflict with the reference or collection time.';
  const valid = !reason;
  return {valid, reason, basis, key:valid ? JSON.stringify([r.expected_session,r.ref_session,r.change_basis]) : 'unranked'};
}
export function marketNews(read, desk) {
  // The served selection carries its own published_at (null when unknown); only the raw intel fallback has the wire's
  // creation time, which is the publication time, in `at`. A served row's `at` can be the snapshot's time and is never shown.
  const rows = M.newsRows(read, desk).slice(0, 3);
  const body = rows.map(n => `<li><h3>${M.newsHeld(n) ? '<b class="st st-warn" title="A name we hold">Held</b> ' : ''}${marketHttps(n.url, marketText(n.headline) || 'Headline unavailable')}</h3><small>${esc(marketText(n.source) || 'Publisher unavailable')} · ${newsPublished(n.published_at)} · ${newsExposure(n)}</small>${n.why ? `<details data-market-disclosure="story:${esc(n.url || n.headline)}"><summary>Why it matters</summary><p>${esc(n.why)}</p></details>` : ''}</li>`).join('');
  return panel('News', `<ul class="mo-news">${body || '<li class="mo-empty">No reporting in this snapshot.</li>'}</ul>${sourcesMethod('news','<p>Up to three stories from the served selection. Publication times remain distinct from collection times; no causal explanation is inferred.</p>')}`, {cls: 'mo-reporting',id:'market-news'});
}

// #686: each primary fact has one home; optional context is created on demand.
const sourcesMethod = (key, body) => `<details class="market-method" data-market-disclosure="method:${esc(key)}"><summary>Method</summary>${body}</details>`;

// Failed market sources in plain words, each once: "stocks: RuntimeError: …; crypto: URLError: …" (several reads can carry
// the same failure) reads "Market sources failed: stock movers, crypto movers." The raw errors are in the line's title.
const SOURCE_NAMES = {cboe_history:'VIX history',cboe_quotes:'VIX quotes',fng_crypto:'crypto fear & greed',fng_stocks:'stock fear & greed',stocks:'stock movers',crypto:'crypto movers'};
const failureParts = failures => [...new Set(failures.flatMap(f => String(f).split(/;\s*/)).filter(Boolean))];
export function failedSourcesLine(failures) {
  const names = [...new Set(failureParts(failures).map(part => {
    const key = /^([a-z][a-z0-9_]{1,30}):\s/i.exec(part.trim())?.[1];
    return key ? SOURCE_NAMES[key] || key.replaceAll('_', ' ') : 'market read';
  }))];
  return `Market ${names.length === 1 ? 'source' : 'sources'} failed: ${names.join(', ')}.`;
}
// The regime's move since the prior session's score, as served (`regime.score_change`, lab/desk/regime.py): a page never
// subtracts two scores itself (terminal/figures.json, #2360). Empty when the read serves no change.
export const scoreChange = r => finite(r?.score_change) ? `${r.score_change === 0 ? 'unchanged' : `${M.sNum(r.score_change, 0)} pts`} since the ${r.score_prev_session ? `${M.dayIL(r.score_prev_session)} ` : 'prior '}session` : '';
// ---------------------------------------------------------------- trend regime (#1648 C5)
// The question: is the market risk-on, and how close is it to flipping? Answer first (one sentence from the served
// threshold_distance), then the score over time against its two thresholds, then what drives it, largest first.
const regimeWord = l => { const k = String(l || '').toLowerCase().replace(/[\s_]+/g, '-'); return k === 'risk-on' || k === 'risk-off' || k === 'neutral' ? k : null; };
const pts = M.regimeScore;  // the one regime-score formatter: strip, headline, chart and the table's total row print alike
const levelOf = (score, ron, roff) => score >= ron ? 'risk-on' : score <= roff ? 'risk-off' : 'neutral';
export function regimeHistory(r) {
  const rows = marketRecords(r?.score_history).filter(p => finite(p.score) && Number.isFinite(Date.parse(p.at))).map(p => ({t: Date.parse(p.at), at: p.at, score: p.score}));
  // Without a served history the chart still shows the two scores the read does carry: the prior session and now.
  if (rows.length < 2 && finite(r?.score) && finite(r?.score_prev)) {
    const now = Date.parse(r.computed_at || r.metric?.computed_at), prev = Date.parse(r.score_prev_session);
    if (Number.isFinite(now) && Number.isFinite(prev) && prev < now) return [{t: prev, at: r.score_prev_session, score: r.score_prev}, {t: now, at: r.computed_at || r.metric.computed_at, score: r.score}];
  }
  const from = rows.length ? rows[rows.length - 1].t - REGIME_FULL_DAYS * 86400e3 : 0;
  return rows.filter(p => p.t >= from);
}
const EDGE_PTS = 5;  // this close to a line, the label can flip on an ordinary day's noise: the sentence says so
// What the number is, in words: the label with its score and how close the line is. What moves it is the Market state table.
export function regimeSentence(r) {
  const word = regimeWord(r?.label), td = r?.threshold_distance, on = td?.risk_on?.threshold, off = td?.risk_off?.threshold;
  if (!word || !finite(r?.score) || !finite(on) || !finite(off)) return word ? `${word[0].toUpperCase()}${word.slice(1)}; distance to the thresholds not served.` : 'Risk regime unavailable.';
  const edge = word === 'neutral' ? (on - r.score <= EDGE_PTS ? ', close to risk-on' : r.score - off <= EDGE_PTS ? ', close to risk-off' : '')
    : (word === 'risk-on' ? r.score - on : off - r.score) <= EDGE_PTS ? ', close to neutral' : '';
  return `${word[0].toUpperCase()}${word.slice(1)} at ${pts(r.score)}${edge}.`;
}

// Gutter labels never overlap: each keeps its order and moves the least it can, inside the plot's height. `Now` is placed
// first, so a threshold label moves for it, never the other way round.
export function spreadLabels(labels, top, bottom, gap = 17) {
  const fixed = [...labels].sort((a, b) => a.y - b.y).map(l => ({...l}));
  for (let round = 0; round < 8; round++) {
    for (let i = 1; i < fixed.length; i++) {
      const lack = gap - (fixed[i].y - fixed[i - 1].y);
      if (lack <= 0) continue;
      if (fixed[i - 1].now) fixed[i].y += lack;
      else if (fixed[i].now) fixed[i - 1].y -= lack;
      else { fixed[i - 1].y -= lack / 2; fixed[i].y += lack / 2; }
    }
    const over = fixed[fixed.length - 1].y - bottom, under = top - fixed[0].y;
    if (over > 0) for (const l of fixed) l.y -= over;
    else if (under > 0) for (const l of fixed) l.y += under;
  }
  return fixed;
}
// The chart's ends: a range under two days names the time as well, so the two ends never read the same.
export function regimeAxis(hist) {
  const first = hist[0], last = hist[hist.length - 1], short = last.t - first.t < 2 * 86400e3;
  const stamp = p => short ? `${M.dayIL(p.at)} ${M.hmIL(p.at)}` : M.dayIL(p.at);
  return {from: stamp(first), to: stamp(last), short};
}
const REGIME_FULL_DAYS = 90;  // the chart's window; a shorter served history says where it starts
export const regimeHistoryNote = hist => hist.length > 1 && hist[hist.length - 1].t - hist[0].t < REGIME_FULL_DAYS * 86400e3 ? `History since ${M.dayIL(hist[0].at)}.` : '';
// The score over time with its thresholds drawn and labelled. Fixed viewBox, small; the right gutter holds the labels.
export function regimeChartSvg(hist, r) {
  const on = r?.threshold_distance?.risk_on?.threshold, off = r?.threshold_distance?.risk_off?.threshold;
  if (hist.length < 2 || !finite(on) || !finite(off)) return '<p class="v-empty">Score history builds up as the read refreshes; the thresholds are +25 and −25.</p>';
  const W = 420, H = 132, L = 4, R = 124, T = 10, B = 24, w = W - L - R, h = H - T - B;
  const sc = hist.map(p => p.score), lo = Math.min(off - 6, ...sc) - 2, hi = Math.max(on + 6, ...sc) + 2;
  const t0 = hist[0].t, t1 = hist[hist.length - 1].t, x = t => (L + (t1 > t0 ? (t - t0) / (t1 - t0) : 1) * w).toFixed(1), y = v => T + (hi - v) / (hi - lo) * h;
  const path = hist.map((p, i) => `${i ? 'L' : 'M'}${x(p.t)} ${y(p.score).toFixed(1)}`).join('');
  const last = hist[hist.length - 1], word = levelOf(last.score, on, off), tone = word === 'risk-on' ? 'up' : word === 'risk-off' ? 'down' : '';
  const zone = (y0, y1, cls) => `<rect class="${cls}" x="${L}" y="${y0.toFixed(1)}" width="${w}" height="${(y1 - y0).toFixed(1)}"/>`;
  const rule = (v, cls) => `<line class="${cls}" x1="${L}" x2="${L + w}" y1="${y(v).toFixed(1)}" y2="${y(v).toFixed(1)}"/>`;
  const raw = [{y: y(on), text: `Risk-on ${pts(on)}`, cls: ''}, {y: y(off), text: `Risk-off ${pts(off)}`, cls: ''}, {y: y(last.score), text: `Now ${pts(last.score)}`, cls: `rg-now ${tone}`, now: true}];
  // The zero label only where it is free: the line itself is enough otherwise.
  if ([on, off, last.score].every(v => Math.abs(y(0) - y(v)) >= 17)) raw.push({y: y(0), text: '0', cls: ''});
  const labels = spreadLabels(raw, T + 6, T + h - 6).map(l => `<text class="rg-lbl ${l.cls}" x="${L + w + 8}" y="${l.y.toFixed(1)}" dominant-baseline="middle">${esc(l.text)}</text>`).join('');
  const axis = regimeAxis(hist);
  return `<svg class="regime-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Trend regime score ${axis.from} to ${axis.to}: now ${pts(last.score)}`)}">`
    + zone(T, y(on), 'rg-zone-on') + zone(y(off), T + h, 'rg-zone-off') + rule(on, 'rg-th') + rule(off, 'rg-th') + rule(0, 'rg-zero')
    + `<path class="rg-line" d="${path}"/><circle class="rg-dot ${tone}" cx="${x(last.t)}" cy="${y(last.score).toFixed(1)}" r="3.5"/>${labels}`
    + `<text class="rg-lbl" x="${L}" y="${H - 5}">${esc(axis.from)}</text><text class="rg-lbl" x="${L + w}" y="${H - 5}" text-anchor="end">${esc(axis.to)}</text></svg>`;
}

// What the plain words mean, once. Conviction replaces the old "dispersion".
const CONVICTION = 'Conviction is how strongly the drivers lean, whichever way (average distance from normal, 0 to 2); a high score with low conviction is a weak call.';
const vixPhrase = v => `VIX ${M.num(v, 1)} is the market's expected size of S&P 500 swings over the next 30 days: above 20 is nervous, under 15 calm.`;
// Direction in one vocabulary: a regime component's own push when it is scored, else the mood reading's lean (greed is risk-on,
// fear is risk-off), else the aggregator's fear and greed word.
const LEAN_DIR = {greed: 'risk-on', fear: 'risk-off', neutral: 'neutral'};
const fngDir = label => /greed/i.test(label || '') ? 'risk-on' : /fear/i.test(label || '') ? 'risk-off' : 'neutral';
const dirCell = d => d === 'risk-on' ? '<span class="up">▲ risk-on</span>' : d === 'risk-off' ? '<span class="down">▼ risk-off</span>' : d === 'neutral' ? '<span class="muted">neutral</span>' : '<span class="muted">—</span>';
// Every input of the market state, once: the regime score's components, the mood's readings (joined to a component by key,
// so VIX, VIX term, credit, breadth and bitcoin are one row each) and the two fear and greed indices. `pts` is the input's
// share of the regime score; null for an input that is shown but not scored.
export function marketStateRows(read) {
  const r = read?.regime || {}, comps = marketRecords(r.components), declared = Array.isArray(r.metric?.scored_components) ? r.metric.scored_components.filter(k => typeof k === 'string') : null;
  const counted = c => declared ? declared.includes(c.key) : regimeContributor(c, r);
  const readings = new Map(moodReadingRows(read?.sentiment).map(x => [x.r.key || x.id, x.r]));
  const rows = [];
  for (const key of declared ? declared.filter(k => !comps.some(c => c.key === k)) : []) rows.push({key, name: key, scored: true, pts: null});
  for (const c of comps) {
    const rd = readings.get(c.key); readings.delete(c.key);
    const scored = counted(c);
    rows.push({key: c.key, name: c.name || c.key, comp: c, reading: rd, scored, pts: scored && finite(c.contribution_pts) ? c.contribution_pts : null,
      dir: scored && finite(c.contribution_pts) && c.contribution_pts !== 0 ? (c.contribution_pts > 0 ? 'risk-on' : 'risk-off') : rd ? LEAN_DIR[rd.lean] : null});
  }
  // The served 'trend' reading is the regime score again; the page already shows it as the headline and the total row.
  readings.delete('trend');
  for (const [key, rd] of readings) rows.push({key, name: rd.name || key, reading: rd, scored: false, pts: null, dir: LEAN_DIR[rd.lean] || null, market: rd.market});
  for (const [side, name] of [['stocks', 'Fear & greed, stocks (CNN)'], ['crypto', 'Fear & greed, crypto']]) {
    const g = read?.gauges?.fear_greed?.[side];
    if (g && finite(g.value)) rows.push({key: `fear_greed_${side}`, name, gauge: g, scored: false, pts: null, dir: fngDir(g.label)});
  }
  const rank = x => x.scored && finite(x.pts) ? 1e6 + Math.abs(x.pts) : x.reading && finite(x.reading.greed) ? Math.abs(x.reading.greed - 0.5) : -1;
  return rows.sort((a, b) => rank(b) - rank(a));
}
// `opts.lead: false` drops the mood's one-line gloss when the page's call already says it (no analyst brief: the call is the
// mood's headline). `opts.econ` is economy.js econDriverLines: the economic series our strategies trade on, in the For our book fold.
export function marketState(read, src = createSources(), opts = {}) {
  const r = read?.regime || {}, vix = read?.gauges?.vix?.level, rows = marketStateRows(read), gloss = moodGloss(read);
  const when = x => x.comp?.metric?.observed_at ? `${M.dayIL(x.comp.metric.observed_at)} ${M.hmIL(x.comp.metric.observed_at)}` : x.comp?.metric?.observed_session ? M.dayIL(x.comp.metric.observed_session)
    : x.reading?.as_of ? readingWhen(x.reading) : x.gauge?.as_of ? readingWhen(x.gauge) : 'time unknown';
  const stale = x => (x.comp?.metric?.status && x.comp.metric.status !== 'ok') || ['stale', 'missing', 'fallback'].includes(x.reading?.state) || ['stale', 'missing'].includes(x.gauge?.freshness?.status);
  const value = x => { const c = x.comp;
    return finite(c?.value) ? `${M.num(c.value, c.unit === 'ratio' ? 3 : 1)}${c.unit && c.unit !== 'ratio' ? ` <small>${esc(c.unit)}</small>` : ''}`
      : x.reading?.display && x.reading.display !== '—' ? esc(x.reading.display) : x.gauge ? `${M.num(x.gauge.value, 0)}${x.gauge.label ? ` <small>${esc(x.gauge.label)}</small>` : ''}` : '—'; };
  const points = x => x.scored ? (finite(x.pts) ? M.sNum(x.pts, 1) : '<span class="muted" title="Scored, but left out of the score right now">left out</span>')
    : '<span class="muted" title="Shown, not part of the regime score">not scored</span>';
  const mark = x => x.comp ? src.mark(x.comp.source_info || x.comp.metric?.source, {as_of: x.comp.metric?.observed_at || x.comp.metric?.observed_session, state: x.comp.metric?.status === 'ok' ? 'ok' : x.comp.metric?.status})
    : x.reading ? src.markReading(x.reading) : x.gauge ? src.mark(x.gauge.source_info || x.gauge.metric?.source || x.gauge.source, {as_of: x.gauge.as_of}) : '';
  // The total row is the sum of the points printed above it, to the same decimal; the headline score is that, rounded.
  const printed = rows.filter(x => x.scored && finite(x.pts)).map(x => Math.round(x.pts * 10) / 10), sum = printed.length ? Math.round(printed.reduce((a, b) => a + b, 0) * 10) / 10 : r.score;
  const total = finite(sum) ? `<tfoot><tr class="ms-total"><th scope="row" title="The points above add up to ${esc(M.sNum(sum, 1))}; the score is shown as the same whole number as the headline and the strip">Regime score</th><td class="n">${esc(M.regimeScore(sum))}</td><td colspan="4"></td></tr></tfoot>` : '';
  const cols = [
    {h: 'Input', p: 1, cls: 'c-name', cell: x => `<span class="nm">${esc(x.name)}</span>${x.market ? ` <small class="muted">${esc(x.market)}</small>` : ''}${mark(x)}`},
    {h: 'Value', p: 1, n: 1, cls: 'c-val', cell: value},
    {h: 'Direction', p: 2, cls: 'c-dir', cell: x => dirCell(x.dir)},
    {h: 'Points', p: 1, n: 1, cls: 'c-pts', title: 'Share of the regime score, in points; they add up to the score', cell: points},
    {h: 'Past year', p: 3, cls: 'c-past', title: 'Left: its most fearful day of the year. Right: its greediest. The mark is today.', cell: x => x.reading ? rangeBar(x.reading.greed) : ''},
    {h: 'As of', p: 3, n: 1, cls: 'c-asof', cell: x => `<span class="${stale(x) ? 'warn' : 'muted'}">${esc(when(x))}</span>`},
  ];
  const attrs = x => `data-state-input="${esc(x.key)}"`;
  // The score's inputs lead and add up to the verdict; what is only watched, never scored, is one line below.
  // A watched row with no value and no time is not drawn: one line counts and names it (the empty and stale rules, v2-ui.js).
  const silent = x => value(x) === '—' && when(x) === 'time unknown';
  const watched = rows.filter(x => !x.scored && !silent(x)), quiet = rows.filter(x => !x.scored && silent(x));
  const body = table(cols, rows.filter(x => x.scored), {id: 'market-state', rowAttrs: attrs, empty: 'No scored regime inputs served.', foot: total})
    + (watched.length ? `<details class="market-method" data-market-disclosure="state-watched"><summary>${M.plural(watched.length, 'input')} watched, not scored</summary>${table(cols, watched, {id: 'market-state-watched', rowAttrs: attrs})}${notReportingLine(quiet.map(x => x.name))}</details>` : notReportingLine(quiet.map(x => x.name)));
  const notes = `<p class="cap">${finite(r.conviction ?? r.dispersion) ? `Conviction ${M.num(r.conviction ?? r.dispersion, 2)}. ` : ''}${esc(CONVICTION)}</p>${finite(vix) ? `<p class="cap">${esc(vixPhrase(vix))}</p>` : ''}${gloss.src ? `<p class="mood-src">${gloss.src}</p>` : ''}`;
  return panel('Market state', `${opts.lead === false ? '' : gloss.lead}${body}<details class="market-method" data-market-disclosure="state-notes" open><summary>For our book, and how to read these numbers</summary>${opts.econ || ''}${notes}</details>`, {id: 'regime-drivers-panel', cls: 'market-regime', mn: 'DRV'});
}

// The mood (positioning) against the trend regime (prices), when both are served: one line under the regime sentence. A
// disagreement is amber: the rule sleeves follow prices, so a mood against them is worth a look.
const STANCE_WORD = {risk_on: 'risk-on', neutral: 'neutral', risk_off: 'risk-off'};
export function moodAgreement(read) {
  const mood = STANCE_WORD[read?.mood?.stance], trend = regimeWord(read?.regime?.label);
  if (!mood || !trend) return '';
  const tip = 'title="The mood reads positioning; the regime reads prices"';
  return mood === trend ? `<p class="cap" data-agree="true" ${tip}>Mood agrees.</p>`
    : `<p class="cap warn" data-agree="false" ${tip}>Mood disagrees: ${esc(mood)}.</p>`;
}
// The first screen's regime: its sentence, whether the mood agrees, and a small chart. Its inputs are the panel beside it (DRV).
export function marketRegimeCard(read) {
  const r = read?.regime || {}, hist = regimeHistory(r);
  const unscored = r.metric?.status && r.metric.status !== 'ok' ? `<p class="cap warn">Score inputs ${esc(r.metric.status)}: ${esc(regimeCoverage(r))}.</p>` : '';
  const at = r.computed_at || r.metric?.computed_at;
  return blockOf('regime', panel('Risk regime', `<p class="regime-answer" data-regime-answer>${esc(regimeSentence(r))}</p>${moodAgreement(read)}${regimeChartSvg(hist, r)}${regimeHistoryNote(hist) ? `<p class="cap" data-regime-history>${esc(regimeHistoryNote(hist))}</p>` : ''}${unscored}`, {id: 'regime', cls: 'market-regime', mn: 'RGM', asof: Number.isFinite(Date.parse(at)) ? `as of ${M.whenIL(at)} IL` : '', stale: !!unscored}));
}
// ---------------------------------------------------------------- the first screen (docs/product/ui-spec.md "Markets")
const blockOf = (name, html) => html.replace('<section ', `<section data-block="${name}" `);
// The index strip (statStrip): SPY, QQQ, BTC and VIX with day change, basis, as-of and a line. The day's move is the market
// read's own (today_pct, so the answer and the strip print one figure); the price and the line come from the daily bars
// (`ui.index`, /api/bars) or, for Bitcoin, the Coinbase midpoint. VIX has no bars: its level and day change come from the
// gauge and it draws no line. A rise in VIX is drawn red.
// The feed a price came from, in plain words, only when the payload names a known one (`alpaca-sip` / `sip`, `alpaca-iex` / `iex`).
const FEED_WORDS = {sip: 'consolidated tape', iex: 'IEX'};
const withFeed = (what, id) => FEED_WORDS[String(id || '').replace(/^alpaca-/, '')] ? `${what}, ${FEED_WORDS[String(id).replace(/^alpaca-/, '')]}` : what;
export const INDEX_CARDS = [['SPY', 'S&P 500'], ['QQQ', 'Nasdaq 100'], ['BTC', 'Bitcoin'], ['VIX', 'VIX']];
export const INDEX_BAR_SYMBOLS = {SPY: 'SPY', QQQ: 'QQQ', BTC: 'BTC/USD'};
export function indexCard(symbol, read, desk, index = {}) {
  if (symbol === 'VIX') {
    const v = read?.gauges?.vix, level = v?.level, change = v?.change;
    // `change` is index points against the prior close (gauges.vix.metrics.change). While the quote source is down the level is the
    // last close, so the move is not today's: it keeps its date and says so, uncoloured.
    const down = failureParts(marketFailures(desk, read)).some(f => /^cboe_quotes:/i.test(f.trim())), session = v?.metric?.observed_session;
    const day = /^\d{4}-\d{2}-\d{2}$/.test(session || '') ? M.dayIL(`${session}T12:00:00Z`) : '';
    const basis = down ? `${day ? `${day} close` : 'last close'}, quote failed` : v?.intraday ? 'vs prior close' : `${day ? `${day} close` : 'last close'} vs prior`;
    return {price: finite(level) ? M.num(level, 2) : null, tone: finite(change) && !down ? (change > 0 ? 'down' : change < 0 ? 'up' : '') : '', change: finite(change) ? `${M.sNum(change, 2)} pts` : null, changeBasis: basis,
      points: null, source: 'CBOE VIX', asof: v?.as_of ? marketTime(v.as_of) : '', warn: down, title: 'Higher means more fear, so a rise is drawn red.'};
  }
  const lean = marketRecords(read?.today?.leanings).find(r => r.asset === symbol);
  const bars = index[symbol] ? M.marketCandleBars(index[symbol]) : [], closes = bars.map(b => b.close);
  const row = symbol === 'BTC' ? marketRecords(desk?.cross_venue?.rows).find(r => r.symbol === 'BTC') : null;
  const served = finite(lean?.today_pct) && lean.today_basis !== 'stale';
  // One mark and one basis per tile (#2360): the market read's move with the price it is measured at and its session
  // (`today_price`, `today_session`); without them, the last daily bar's close and its own move, both dated.
  const own = served && finite(lean.today_price) && lean.today_session;
  const price = finite(row?.ref_mid) ? row.ref_mid : own ? lean.today_price : closes.at(-1);
  const prior = closes.length > 1 ? closes.at(-1) / closes.at(-2) - 1 : null;
  const pct = finite(row?.ref_mid) ? (finite(row?.change_24h) ? row.change_24h : null) : own ? lean.today_pct / 100 : prior;
  const barAt = bars.at(-1)?.time, barDay = barAt ? new Date(barAt * 1000).toISOString().slice(0, 10) : null;
  const session = own ? lean.today_session : barDay, day = session ? M.dayIL(`${session}T12:00:00Z`) : '';
  const changeBasis = finite(row?.ref_mid) ? (finite(row?.change_24h) ? '24h' : '') : own && lean.today_basis === 'intraday' ? 'vs prior close'
    : finite(pct) && day ? `${day} session` : '';
  const points = closes.length > 1 ? closes : Array.isArray(row?.spark) ? row.spark : null;
  return {price: finite(price) ? M.price(price) : null, tone: finite(pct) ? M.tone(pct) : '', change: finite(pct) ? M.sPct(pct) : null, changeBasis, points,
    source: finite(row?.ref_mid) ? 'Coinbase USD midpoint' : own ? withFeed(lean.today_basis === 'intraday' ? 'latest trade' : 'session close', lean.today_metric?.source) : closes.length ? withFeed(`last of ${closes.length} daily bars`, index[symbol]?.feed_id) : 'price not served',
    asof: finite(row?.ref_mid) ? marketTime(desk?.cross_venue?.at) : own && lean.today_basis === 'intraday' ? marketTime(lean.today_metric?.observed_newest || lean.today_metric?.observed_at || read?.at) : day ? `${day} close` : '',
    title: own && !finite(row?.ref_mid) ? `Price and move from the market read (${lean.today_basis}); the line is the daily closes` : ''};
}
// The fifth cell: the risk regime's score, its label and how far it is from the nearest flip (a threshold distance the read serves).
export function regimeCell(read) {
  const r = read?.regime, score = r?.score, d = r?.threshold_distance || {};
  const near = [['risk-off', d.risk_off?.pts], ['risk-on', d.risk_on?.pts]].filter(([, p]) => finite(p)).sort((x, y) => x[1] - y[1])[0];
  // "N pts from risk-off" is false once the score is past that line (#3063): say how far past it, and that the other lines are further.
  const past = [['risk-off', d.risk_off?.threshold, score <= d.risk_off?.threshold], ['risk-on', d.risk_on?.threshold, score >= d.risk_on?.threshold]]
    .find(([, line, inside]) => finite(line) && finite(score) && inside);
  const basis = past ? `${M.num(Math.abs(score - past[1]), 0)} pts past the ${past[0]} line (${pts(past[1])})` : near ? `${M.num(near[1], 0)} pts from ${near[0]}` : 'score from −100 to +100';
  return {key: 'REGIME', label: 'Risk regime', value: finite(score) ? M.regimeScore(score) : null, why: 'regime score not served', href: '#markets/regime', src: 'market read, regime score',
    delta: finite(score) && r.label ? {text: String(r.label), tone: '', basis: scoreChange(r)} : null,
    basis, asof: r?.computed_at ? marketTime(r.computed_at) : ''};
}
export function indexStrip(read, desk, index = {}) {
  const items = INDEX_CARDS.map(([symbol, name]) => {
    const c = indexCard(symbol, read, desk, index);
    return {key: symbol, label: symbol === 'VIX' ? name : `${symbol} · ${name}`, value: c.price, why: `${symbol} price not served`,
      delta: c.change ? {text: c.change, tone: c.tone, basis: c.changeBasis} : null, basis: c.source, asof: c.asof, title: c.title,
      src: c.source, warn: c.warn, href: symbol === 'VIX' ? '' : M.routeFor('position', symbol), spark: c.points ? spark(c.points, c.tone) : ''};
  });
  return `<section class="mk-indexes" aria-label="Index levels and regime">${statStrip([...items, regimeCell(read)], {label: 'Index levels and regime'})}</section>`;
}
const TODAY_SHOWN = 5;
// Today: each item reads as a full sentence without a click, with the source linked.
// Without an accepted brief, the mood's drivers or the served answer's clauses stand in, labelled as rules.
export function marketTodayItems(read) {
  const analyst = read?.session_summary?.analyst;
  const sources = marketRecords(analyst?.sources);
  const sourceMap = new Map(sources.map(s => [s.n, s]));
  const points = marketRecords(analyst?.points).filter(p => typeof p.title === 'string' && p.title.trim());
  if (points.length) {
    return points.slice(0, TODAY_SHOWN).map(p => {
      const refs = (Array.isArray(p.refs) ? p.refs : []).map(r => sourceMap.get(r)).filter(Boolean);
      const url = p.url || p.source_url || refs.find(s => s.url)?.url || null;
      const srcName = p.source || refs.find(s => s.url)?.headline || (refs[0]?.headline ? refs[0].headline : refs[0]?.n ? `source [${refs[0].n}]` : null);
      return {
        title: plainRead(p.title.trim()),
        detail: plainRead(typeof p.detail === 'string' ? p.detail.trim() : ''),
        url,
        source: srcName,
      };
    });
  }
  const mood = moodModel(read);
  const drivers = mood?.drivers || [];
  if (drivers.length) {
    const defaultSrc = Array.isArray(mood?.sources) ? mood.sources[0] : null;
    return drivers.map(d => ({
      title: String(d.name || d.label || d.text || '').trim(),
      detail: String(d.why || d.text || '').trim(),
      url: d.url || null,
      source: d.source || defaultSrc || null,
    })).filter(i => i.title).slice(0, TODAY_SHOWN);
  }
  return marketRecords(read?.answer?.clauses).map(c => ({
    title: String(c.text || '').trim(),
    detail: String(c.basis || '').trim(),
    url: c.url || null,
    source: c.ref || null,
  })).filter(i => i.title).slice(0, TODAY_SHOWN);
}
// The headline: the mood's call (else the served answer's first clauses) with the regime score when the call carries no number.
export function marketHeadline(read) {
  const m = moodModel(read), r = read?.regime, word = regimeWord(r?.label);
  const what = m?.headline || marketRecords(read?.answer?.clauses).map(c => String(c.text || '').trim()).filter(Boolean).slice(0, 2).join(', ');
  const stop = t => /[.!?]$/.test(t) ? t : `${t}.`;
  if (!what) return word && finite(r?.score) ? `Regime ${word} at ${pts(r.score)}.` : 'Market read unavailable.';
  return `${stop(what)}${finite(r?.score) && !/\d/.test(what) ? ` Regime ${word || 'score'} ${pts(r.score)}.` : ''}`;
}
// What the regime means for the book, from served fields only: the mood's for-our-book rows (`mood.for_us`), the symbols that
// share a sentence together, each with the strategies that hold it now, else those that trade it (the desk's plan). Nothing
// served, nothing said; never a figure computed here.
export function marketBookLine(read, desk) {
  const rows = (moodModel(read)?.forUs || []).filter(r => r.symbol && r.text).slice(0, 3);
  if (!rows.length) return '';
  const owners = new Map(M.marketInstruments(desk, read, {foldCrypto: false}).flatMap(r => r.members || [r]).map(r => {
    const held = r.sleeves.filter(x => x.heldCurrent && finite(x.heldQty) && x.heldQty !== 0), names = list => list.map(x => esc(M.SHORT[x.id] || x.name || x.id)).join(', ');
    return [r.symbol, held.length ? ` (held by ${names(held)})` : r.sleeves.length ? ` (traded by ${names(r.sleeves)})` : ''];
  }));
  const groups = [...Map.groupBy(rows, r => r.text)];
  // A sentence that opens with its own ticker ("SPY stays long") does not say it twice.
  const said = (text, rs) => rs.length === 1 && text.startsWith(rs[0].symbol) ? text.slice(rs[0].symbol.length).trim() : text;
  const part = ([text, rs]) => `${rs.map(r => `${esc(r.symbol)}${owners.get(r.symbol) || ''}`).join(', ')} · ${esc(plainRead(said(text, rs)))}`;
  return `<p class="cap mk-book" data-book-line><b>For our book:</b> ${groups.map(part).join(' ')}</p>`;
}
const marketFailures = (desk, read) => [read?.error, read?.session_summary?.facts?.error, read?.rates?.error, read?.rates?.retrieval_error, desk?.intel?.error, ...marketRecords(read?.sources).map(s => s.error)].filter(Boolean);
const marketWarnings = (desk, read) => {
  const failures = marketFailures(desk, read);
  // Before the job's first read the service serves `pending` (why there is no read yet) in place of a read (#3667).
  return `${read?.pending ? `<p class="warn-line" data-read-pending>Market read ${esc(read.pending)}</p>` : ''}${read?.restored ? `<p class="warn-line">Warming up after deploy · restored market read from ${esc(marketTime(read.restored.ok_at))}</p>` : ''}${failures.length ? `<p class="warn-line" title="${esc(failureParts(failures).join('; '))}">${esc(failedSourcesLine(failures))}</p>` : ''}`;
};
export function marketInstrumentPanel(desk, read) {
  const rows = M.marketInstruments(desk,read);
  const symbolButton = r => `<button type="button" class="market-instrument-open" data-instrument-chart="${esc(r.chartSymbol || r.symbol)}">${esc(r.symbol)}</button>`;
  const label = s => M.SHORT[s.id] || s.name || s.id;
  const target = (side,quantity,unit,symbol) => finite(quantity) ? quantity === 0 ? 'out' : unit === 'usd' ? M.usd(quantity)
    : `${side || (quantity < 0 ? 'short' : 'long')} ${unit === 'shares' ? M.sNum(quantity,0) : M.sizeText(quantity,unit,symbol)}` : side || 'unknown';
  const holding = s => s.heldCurrent ? `held ${target(s.heldSide,s.heldQty,s.heldUnit,s.symbol)}` : 'holding unknown';
  const signal = s => s.signal ? `signal ${['in','out'].includes(s.signal) ? s.signal.toUpperCase() : s.signal}` : 'signal unavailable';
  const provisional = (s,r) => (r.crypto ? desk?.plan?.value?.crypto : desk?.plan?.value)?.bar?.complete === false && s.id !== 'ai-ideas';
  const pending = (s,r) => {
    if (s.stopStatus === 'executed' || s.legacyStopExecuted) {
      const fill=s.stopStatus === 'executed' ? s.stopFill : null;
      const when=Number.isFinite(Date.parse(fill?.at)) ? `${M.hmIL(fill.at)} IL` : null;
      return `stopped${when ? ` ${when}` : ' (executed)'}${finite(fill?.price) && fill.price>0 ? ` @ ${fill.price>=1000 ? Math.round(fill.price).toLocaleString('en-US') : M.price(fill.price)}` : ''} · re-entry needs a fresh signal`;
    }
    if (s.pending === 'unfilled') return 'unfilled';
    if (s.pending === 'below_one_share') return 'below one share';
    if (s.pending === 'short_skipped') return 'short skipped';
    if (!s.pending && !s.stopped) return '';
    const when=s.pendingAt || (s.stopped ? null : s.nextRebalance), isDate=/^\d{4}-\d{2}-\d{2}$/.test(when || '');
    const changed=finite(s.heldQty) && finite(s.plannedQty) && s.heldQty !== s.plannedQty;
    const verb = s.stopped ? 'stop' : {exit:changed ? (s.heldQty < 0 ? 'buys back' : 'sells') : 'exits',entry:'enters',flip:'flips'}[s.pending] || s.pending;
    return `${verb}${when ? ` ${isDate ? '~' : ''}${M.displayTime(when,r.crypto ? 'crypto' : 'equity').text}` : '; date unavailable'}${changed && s.heldUnit === 'shares' ? ` (${M.sNum(s.plannedQty-s.heldQty,0)})` : ''}${provisional(s,r) ? ' (provisional)' : ''}`;
  };
  const fullRule = (s,r) => `${label(s)}: ${holding(s)} → ${finite(s.plannedQty) || s.plannedSide ? `planned ${target(s.plannedSide,s.plannedQty,s.heldUnit,s.symbol)}` : 'plan not served'} · ${signal(s)}${finite(s.momentum) ? ` · mom ${M.sPct(s.momentum)}` : ''}${pending(s,r) ? ` · ${pending(s,r)}` : ''}${s.heldBasis ? ` · ${s.heldBasis}` : ''}${s.pendingAt ? ` · ${M.displayTime(s.pendingAt,r.crypto ? 'crypto' : 'equity').title}` : ''}`;
  const rules = r => r.sleeves.map(s => `<a href="${esc(M.routeFor('alpha',s.id))}" title="${esc(fullRule(s,r))}">${esc(fullRule(s,r))}</a>`).join(' / ') || 'Rule state unavailable';
  const regular = r => marketMoveState(r.reference).valid && ['session','intraday'].includes(r.reference?.today_basis);
  // `short` writes the session as "Oct 23" for the cell (its full ISO date stays in the title), so "· UTC intraday" fits.
  const returnDate = (r, short = false) => {
    const metric=r.reference?.today_metric || {}, inputs=marketRecords(metric.inputs);
    const utc=metric.horizon === '1d' && (metric.calendar === 'utc' || inputs.length && inputs.every(i=>i.calendar === 'utc'));
    const day=metric.observed_session, shown=short && /^\d{4}-\d\d-\d\d$/.test(day || '') ? M.displayTime(day).text : day;
    return `${shown || 'date unavailable'}${r.crypto && utc ? r.reference.today_basis === 'session' ? ' · UTC day' : ' · UTC intraday' : r.reference.today_basis === 'intraday' ? ' · intraday' : ''}`;
  };
  const returnDates=[...new Set(rows.filter(r=>!r.members && regular(r)).map(r=>r.reference?.today_metric?.observed_session))];
  const commonReturnDate=returnDates.length === 1 && returnDates[0] ? returnDates[0] : null;
  const rebalance = rows.flatMap(r=>r.members || [r]).some(r=>r.sleeves.some(s=>s.rebalanceServed));
  const bandCell = r => {
    if (r.members) return '—';
    const q = r.reference?.signals || {};
    const previews=[], completed=r.sleeves.filter(s=>s.id !== 'ai-ideas').map(s=> {
      // The sleeve's own window comes from its served plan explain; the market-read reference counts only when it was
      // computed with that same window, and a missing window reads "unknown", never a remembered 150d/50d. A sleeve
      // with no rule (unassigned holdings) has no rule cell.
      const own=M.sleeveRuleWindow(desk,s.id,r.chartSymbol || r.symbol), momentum=own.kind === 'momentum', known=finite(own.window);
      if (!own.kind) return '';
      const ref=!known ? null : momentum ? (q.momentum_days === own.window ? q.momentum_pct : null) : q.sma_window === own.window ? q.sma_distance_pct : null;
      const preview=momentum ? s.momentum : s.distance, rule=momentum ? known ? 'mom' : 'mom (window unknown)' : known ? `${own.window}d` : 'SMA (window unknown)';
      const what=known ? `${label(s)}: ${own.window}-day ${momentum ? 'momentum' : 'SMA distance'}` : `${label(s)}: ${momentum ? 'momentum' : 'SMA'} window unknown (the plan serves none)`;
      const partial=provisional(s,r), value=finite(ref) ? marketPercent(ref) : !partial && finite(preview) ? M.sPct(preview) : '—';
      if (partial && finite(preview)) previews.push({rule,value:M.sPct(preview)});
      return `<span title="${esc(what)}">${rule} ${value}</span>`;
    }).filter(Boolean);
    return (completed.join(' / ') || '—')+(previews.length ? `<small title="${esc(previews.map(p=>`${p.rule} ${p.value}`).join(' / '))}">${previews.map(p=>p.value).join(' / ')} · intraday · provisional</small>` : '');

  };
  // Breadth is the whole served basket universe, including BTC/ETH rows kept outside the fold.
  const basket = M.marketInstruments(desk,read,{foldCrypto:false}).flatMap(r=>r.sleeves.filter(s=>s.id === 'crypto-trend-basket'));
  const basketText = () => {
    const known=basket.filter(s=>['in','out'].includes(s.signal)), inside=known.filter(s=>s.signal === 'in').length;
    const held=basket.every(s=>s.heldCurrent && finite(s.heldQty)) ? basket.filter(s=>s.heldQty !== 0).length : 'unknown';
    if (!known.length) return `${M.plural(basket.length, 'coin')} · signals not served · held ${held}`;
    return `${inside} of ${known.length} in · ${basket.length-known.length} unknown · held ${held} / universe ${basket.length}`;
  };
  const basketRisks = r => {
    const breached=r.members.filter(m=>m.throughStop), preview=r.members.filter(m=>m.sleeves.some(s=>['exit','flip'].includes(s.pending) || s.stopped && (m.heldSide || finite(s.heldQty) && s.heldQty !== 0)));
    const urgent=r.members.filter(m=>breached.includes(m) || preview.includes(m));
    if (!urgent.length) return '';
    const summary=[breached.length && `${breached.length} at/through stop`,preview.length && `${M.plural(preview.length, 'pending exit/stop', 'pending exits/stops')}`].filter(Boolean).join(' · ');
    const details=urgent.map(m=> {
      const levels=(m.stops || []).filter(s=>M.marketStopBreached(m,s));
      return `<li>${symbolButton(m)}${levels.length ? ` · ${m.markStale ? 'stale ' : ''}${levels.map(s=>`mark ${M.price(m.mark)} ${M.marketStopSide(m,s) === 'short' ? '≥' : '≤'} stop ${M.price(s.level)}`).join(' / ')}` : ''}<br>${rules(m)}</li>`;
    }).join('');
    return `<details class="market-basket-risks" data-market-disclosure="crypto-risks"><summary class="warn">${esc(summary)}</summary><ul>${details}</ul></details>`;
  };
  const cells = [
    {h:'Instrument',cell:r => r.members ? `<details data-market-disclosure="crypto-members"><summary>Coin basket</summary>${r.members.map(symbolButton).join(' ')}</details>` : symbolButton(r)},
    {h:'Rule',n:1,cell:bandCell},
    {h:'Last',n:1,p:3,cell:r => r.members ? '—' : finite(r.mark) ? `<span title="${esc(r.markStatus)} · ${esc(marketTime(r.markAt))}">${M.price(r.mark)}<small>${r.markStale ? 'stale ' : ''}account mark</small></span>` : '—'},
    {h:commonReturnDate ? `1D · ${M.displayTime(commonReturnDate).text}` : '1D · session',n:1,p:2,cell:r => r.members ? '—' : `<span class="${regular(r) ? M.tone(r.reference.today_pct,1,1) : ''}">${regular(r) ? marketPercent(r.reference.today_pct) : '—'}</span>${regular(r) ? `<small title="${esc(returnDate(r))}">${esc(commonReturnDate ? `${r.crypto ? 'UTC · ' : ''}${r.reference.today_basis}` : returnDate(r, true))}</small>` : ''}`},
    // The plan has one home, Trades (Bot activity): the cell links there, with the plan in its hover.
    {h:'Plan',cell:r => r.members ? `<span class="market-rule">${esc(basketText())}</span>${basketRisks(r)}` : `<a class="market-rule" href="#trades/bot" title="${esc(r.idea ? `AI ${r.idea.side} · ${r.idea.status}` : r.sleeves.map(s => fullRule(s,r)).join(' / ') || 'Rule state unavailable')}">Held and planned on Trades →</a>`},
    {h:rebalance ? 'Next rebalance' : 'Next session',p:3,cell:r => {
      const sleeves=(r.members ? r.members.flatMap(m=>m.sleeves) : r.sleeves);
      const ats=[...new Set(sleeves.map(s=>rebalance ? s.nextRebalance : s.nextAt).filter(Boolean))];
      const weekly=sleeves.some(s=>s.pending === 'flip' && s.rebalance === 5 && !s.nextRebalance);
      return `${ats.length ? ats.map(at=>esc(rebalance ? `~${at}` : marketTime(at))).join(' / ') : '—'}${weekly ? '<small>flip at weekly rebalance</small>' : ''}`;
    }},
  ];
  const evidence = rows.flatMap(r => r.members || [r]).filter(r=>r.reference || r.markStale).map(r => `<li><b>${esc(r.symbol)}</b>: ${rules(r)}. Move ${esc(marketMoveState(r.reference).label)} · ${esc(fieldEvidence(r.reference?.today_metric))}; trend ${esc(fieldEvidence(r.reference?.metric))}. ${esc(r.reference?.why || '')}${finite(r.reference?.signals?.momentum_pct) ? ` Momentum ${marketPercent(r.reference.signals.momentum_pct)} · ${esc(r.reference.signals.momentum_days || 'unknown')}d.` : ''}${r.markStale ? ` Stale mark: ${esc(r.markWarning?.reason || 'account source stale')}; last trade ${esc(marketTime(r.markWarning?.lastTradeAt))}.` : ''}</li>`).join('');
  return panel('Our instruments', `<div class="market-instruments-scroll">${table(cells,rows,{id:'market-instruments',rowAttrs:r=>`data-id="instrument:${esc(r.symbol)}" data-instrument-symbol="${esc(r.chartSymbol || r.symbol)}" tabindex="0"`,empty:'Strategy instruments unavailable in this snapshot.'})}</div>${sourcesMethod('instruments', `<p>Pending flips, exits and stops first; then each owner's rule distance (trend band, absolute momentum or basket SMA), then exposure. Held is current journal attribution, checked against the broker when available; planned is the preview. Legacy held fields are labelled planned. A missing current holding stays unknown, never zero. Rule references use completed closes; partial-bar previews are labelled intraday and provisional. Basket breadth covers the full served universe, with unknown signals separate. Missing per-coin quote and observation provenance is unavailable for all members without a market reference.</p><ul>${evidence}</ul>`)}`,{id:'market-instruments-panel',cls:'market-instruments-panel'});

}

// The served `name` is the fund's long name ("Technology Select Sector SPDR ETF"); the page says the sector, with its ticker beside it.
const SECTOR_NAMES = {XLK: 'Technology', XLF: 'Financials', XLE: 'Energy', XLV: 'Health care', XLI: 'Industrials', XLY: 'Consumer discretionary', XLP: 'Consumer staples', XLU: 'Utilities', XLB: 'Materials', XLRE: 'Real estate', XLC: 'Communication'};
const SECTOR_FIELDS = [['1d', 'ret_1d', '1D', '1 completed session'], ['5d', 'ret_5d', '1W', '5 completed sessions'], ['21d', 'ret_21d', '1M', '21 completed sessions'], ['rs', 'vs_spy_21d', 'RS', '21-session return relative to the broad equity benchmark']];
// Sectors: one table, all four horizons side by side, strongest first. A cell is a figure only when its metric is ok.
// Identical per-symbol status lines are one line ("11 of 11 ok, alpaca-sip, 13 Nov session"); only the symbols that differ are listed.
function sectorStatus(rows) {
  const m = r => r.metrics?.ret_1d, {common, rest} = collapseSame(rows, r => fieldEvidence(m(r)));
  const cov = common && metricCoverage(m(common[0])), partial = cov && cov.split(' of ')[0] !== cov.split(' of ')[1];
  const sum = common ? `<li${m(common[0])?.status === 'ok' ? '' : ' class="warn"'}>${common.length} of ${rows.length} ${esc(metricCaption(m(common[0])).split(' · ').join(', '))}${partial ? `, coverage ${esc(cov)}` : ''}</li>` : '';
  return `<ul>${sum}${rest.map(r => `<li>${esc(r.symbol)}: ${esc(fieldEvidence(m(r)))}</li>`).join('')}</ul>`;
}
export function marketSectorRow(read) {
  const served = marketRecords(read?.sectors);
  const rows = Object.entries(SECTOR_NAMES).map(([symbol, name]) => ({...served.find(r => r.symbol === symbol), symbol, name}));
  const usable = (r, field) => r.metrics?.[field]?.status === 'ok' && finite(r[field]);
  const cols = [{h: 'Sector', p: 1, key: 'name', sortValue: r => r.name, cell: r => `<span class="nm">${esc(r.name)}</span> <small class="muted">· ${esc(r.symbol)}</small>`},
    ...SECTOR_FIELDS.map(([key, field, label, what]) => ({h: label, p: key === '21d' ? 2 : 1, n: 1, key, title: `${label}: ${what}`, sortValue: r => usable(r, field) ? r[field] : null,
      cell: r => `<span class="${usable(r, field) ? M.tone(r[field]) : 'muted'}" title="${esc(r.symbol)} · ${esc(metricCaption(r.metrics?.[field]))}">${usable(r, field) ? M.sPct(r[field]) : '—'}</span>`}))];
  const lead = rows.map(r => r.metrics?.ret_1d).find(m => m?.status === 'ok'), asof = lead ? marketObservationText(lead, marketTime) : '';
  // The sector bars can sit a session behind the quotes (backlog DA-BAR-LAG): say so against SPY's own observed session.
  const sectorSession = rows.map(r => r.session).filter(s => /^\d{4}-\d{2}-\d{2}/.test(String(s))).map(s => String(s).slice(0, 10)).sort().at(-1) || null;
  const spySession = marketRecords(read?.today?.leanings).find(r => r.asset === 'SPY')?.today_metric?.observed_session;
  const lag = sectorSession && /^\d{4}-\d{2}-\d{2}$/.test(String(spySession)) && sectorSession < spySession
    ? `<p class="warn-line" data-sector-lag>Sectors are behind SPY: their latest session is ${esc(sessionDay(sectorSession))}, SPY's is ${esc(sessionDay(spySession))}.</p>` : '';
  // No sector has a usable return: one muted line saying what is missing, never eleven rows of dashes (#2835).
  const none = !rows.some(r => SECTOR_FIELDS.some(([, field]) => usable(r, field)));
  if (none) return panel('Sectors', muted('No sector return is supplied yet, so none is shown.'), {id: 'market-sectors', mn: 'SECT'});
  return panel('Sectors', `${table(cols, rows, {id: 'sector-table', sortTable: 'sectors', defaultSort: {key: '1d', dir: 'desc'}, empty: 'No sector returns supplied.'})}${lag}${sourcesMethod('sectors', `<p>SPDR ETF proxies. 1D / 1W / 1M are 1 / 5 / 21 completed sessions; RS is the supplied 21-session return relative to the broad equity benchmark. Total returns, split/dividend adjusted. Values below 0.05% display neutral.</p>${sectorStatus(rows)}`)}`, {id: 'market-sectors', mn: 'SECT', asof});
}

export function marketRegularMovers(desk) {
  // The unusual movers among the big names (intel.standouts, in the 30 s poll); the full major-stocks table is the analyst's.
  const source=marketRecords(desk?.intel?.standouts).filter(r=>r.listing!=='not_listed');
  const rows=source.map(row=>({row,pair:moverPair(row)}));
  const regular=rows.filter(x=>x.pair.valid && x.row.change_basis==='session_vs_prior_close');
  // Different recorded sessions remain separate; magnitude ranks within a session.
  regular.sort((a,b)=>b.row.expected_session.localeCompare(a.row.expected_session) || b.row.ref_session.localeCompare(a.row.ref_session) || Math.abs(b.row.change_pct)-Math.abs(a.row.change_pct) || a.row.symbol.localeCompare(b.row.symbol));
  const shown=regular.slice(0,5);
  const extended=regular=>rows.find(x=>x.row.symbol===regular.symbol && x.pair.valid && x.row.change_basis==='postmarket_vs_session_close'
    && x.row.expected_session===regular.expected_session && x.row.price_session===regular.price_session && x.row.ref_session===regular.price_session);
  const sessions=[...new Set(shown.map(x=>x.row.expected_session))], asof=sessions.length === 1 ? `session ${sessions[0]}` : '';
  return panel('Regular-session movers', `${table(liveCols([{h:'Instrument',cell:x=>`<span class="nm">${esc(x.row.symbol)}</span>`},{h:'Price',n:1,p:2,cell:x=>M.price(x.row.price)},{h:'1D',n:1,cell:x=>`<span class="${M.tone(x.row.change_pct)}">${M.sPct(x.row.change_pct)}</span>`},{h:'After hours',n:1,cell:x=>extended(x.row) ? `<span class="${M.tone(extended(x.row).row.change_pct)}">${M.sPct(extended(x.row).row.change_pct)}</span>` : '—'},{h:'Session',p:3,cell:x=>esc(x.row.expected_session)}],shown),shown,{empty:'No verified regular-session pairs supplied. Extended and unverified observations remain in Method.'})}${desk?.intel?.error ? '<p class="warn-line">Stock source failed; retained observations may be stale.</p>' : ''}${sourcesMethod('movers', `<p>Top five absolute regular-session moves within each dated comparison group, newest groups first. After hours requires its own verified same-session close comparison; missing regular prices are never reconstructed. Collection validity does not establish freshness now.</p><ul>${rows.map(({row:r,pair})=>`<li><b>${esc(r.symbol)}</b>: ${finite(r.change_pct) ? M.sPct(r.change_pct) : 'unavailable'} · ${esc(r.change_basis || 'basis unavailable')} · ${esc(r.pair_status || 'unverified')}. ${esc(pair.reason)} Price ${M.price(r.price)} at ${moverTime(r.price_at)}; reference ${M.price(r.ref_close)} at ${moverTime(r.ref_at)}; collected ${moverTime(r.collected_at)}.</li>`).join('')}</ul>`)}`,{id:'market-movers',mn:'MOV',asof});
}

// First-day names (intel.new_listings, #3059): the move is written out against its basis, because a first-day move is
// against the offer or the open, never a daily change. `move_pct` is a percent as served (7.5 = +7.5%). No rows, no panel.
const listingMoney = v => !finite(v) ? '—' : v >= 1e9 ? `$${(v / 1e9).toFixed(1)}B` : v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : `$${Math.round(v / 1e3)}K`;
export function listingMoveWords(r) {
  if (!finite(r.move_pct) || !r.move_basis) return 'no offer price or open to compare';
  const against = r.move_basis === 'vs offer price' ? `vs ${finite(r.offer_price) ? `$${M.price(r.offer_price)} ` : ''}offer` : "vs today's open";
  return `${M.sPctFromPercent(r.move_pct)} ${against}`;
}
export function marketNewListings(desk) {
  const rows = marketRecords(desk?.intel?.new_listings).filter(r => r.listing !== 'not_listed' && r.symbol);
  if (!rows.length) return '';
  const cols = [{h: 'Name', p: 1, cell: r => `<span class="nm" title="${esc(r.name || r.symbol)}">${esc(r.symbol)}</span> <small class="muted">${esc(r.name || '')}</small>`},
    {h: 'Price', n: 1, p: 2, cell: r => M.price(r.price)},
    {h: 'First day', n: 1, p: 1, cell: r => `<span class="${finite(r.move_pct) ? M.tone(r.move_pct) : 'muted'}">${esc(listingMoveWords(r))}</span>`},
    {h: 'Volume', n: 1, p: 3, cell: r => `<span title="${esc(r.volume_basis || '')}">${listingMoney(r.dollar_volume)}</span>`},
    {h: 'Headline', p: 3, cell: r => r.headline_status === 'found' && r.headline?.headline ? esc(r.headline.headline) : `<span class="muted">${esc(r.headline_status || '—')}</span>`}];
  const at = rows.map(r => r.price_at).filter(Boolean).sort().at(-1);
  return panel('New listings', table(cols, rows, {id: 'new-listings-table'}), {tag: M.plural(rows.length, 'name'), asof: at ? `as of ${M.hmIL(at)} IL` : ''});
}

export function marketsMoreContext(desk, read, ui = {}, detail, priceState) {
  const cv=desk?.cross_venue;
  const board=ui.board==='events' ? eventsBoard(cv,desk) : cryptoBoard(cv,ui);
  // The economy's secondary read (the Treasury curve) opens here with the rest.
  return (ui.econ?.detail || '') + marketNews(read,desk)
    + marketPricePanel(desk,ui,priceState,read)
    + panel('Venue comparison', `${board}${ui.board==='crypto' && ui.open ? marketDetail(desk,ui.open,detail,read) : ''}${sourcesMethod('venues','<p>Public reference prices are separate from paper/demo execution. Modeled spot gaps and seven-day funding assumptions are not realized profit or permission to trade. Binance marked reference only has no order path; testnet seed drift is not P&amp;L.</p>')}`,{id:'board',tools:segmented('board',[['crypto','Crypto'],['events','Events']],ui.board,{size:'sm'}),fixture:M.isFixture(cv)});
}

// One page for markets and the economy (owner, 2026-11-02: "what changed and what does it mean for us?"), each fact once:
// the analyst's call; the index strip; the regime (RGM) beside the inputs that add up to it (DRV); the calendar (CAL) beside
// the sectors (SECT); then one Show more fold with the odds, the movers (MOV) and the lazy secondary context (curve, news,
// prices, venues). ``ui.econ`` is economy.js econSections; without it the market half renders alone.
export function marketsPage(desk, read, ui = {}, detail, priceState) {
  const opened=ui.moreContext || !!ui.open || ui.board==='events', econ=ui.econ || {};
  // Built in page order, so the source marks number in first-use order and the list closes the page.
  const src = createSources();
  const call = analystCall(read, M.NOW(), {headline: marketHeadline(read), items: marketTodayItems(read)});
  // Without a brief the call is the mood's own headline, so the market state does not repeat it.
  const drivers = marketState(read, src, {lead: call.has || !moodModel(read)?.headline, econ: econ.drivers || ''});
  const fold = `<details class="dk-more mk-more market-more-context" data-market-disclosure="more-context"${opened ? ' open data-hydrated="true"' : ''}>`
    + '<summary>Show more</summary>'
    + `${econ.odds || ''}${blockOf('movers', marketRegularMovers(desk))}${marketNewListings(desk) ? blockOf('listings', marketNewListings(desk)) : ''}<div data-market-more-context>${opened ? marketsMoreContext(desk,read,ui,detail,priceState) : ''}</div></details>`;
  return `<div class="markets-concentrated">${analystCallHtml(call)}${marketBookLine(read, desk)}${aiLens(marketsLens(desk, read))}${read ? marketWarnings(desk, read) : ''}${indexStrip(read, desk, ui.index)}`
    + `<div class="mk-grid mk-regime-row">${marketRegimeCard(read)}${blockOf('drivers', drivers)}</div>`
    + `<div class="mk-grid">${blockOf('catalysts', econ.calendar || '')}${blockOf('sectors', marketSectorRow(read))}</div>`
    + `${fold}${src.footer()}</div>`;
}
