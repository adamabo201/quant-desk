import test from 'node:test';
import assert from 'node:assert/strict';
import {calendarRows, econCalendar, venueCompare, fedPath, oddsRows, oddsExpired, questionEnds, econOdds, econDriverLines, econSections, driverText, driverLines, ECON_SOURCES} from './economy.js';

// Trimmed from the live reads of 2026-10-23 (lab/macro/nowcasts.py, fed.py, board.py with lab/macro/drivers.py).
const econ = {
  nowcasts: {inflation: {status: 'ok', pending: [{month: '2026-10', as_of: '2026-10-22', cpi: {mom: 0.253, yoy: 3.754}}],
    last_release: {month: '2026-09', released: '2026-10-14', cpi: {mom: {actual: 0.649, nowcast: 0.531}}}}, gdp: {status: 'ok', quarter: '2026-Q3', saar_pct: 3.5}},
  fed: {fomc: {statement_at: '2026-10-28T18:00+00:00', meeting: 'Meeting of October 27-28', days_to_statement: 5, in_blackout: true}},
  macro: {at: '2026-10-23T06:23:00Z', drivers: [{sleeve: 'credit-spread-equity-filter', label: 'Credit spread', risky: 'SPY', safe: 'BIL', wants: 'SPY',
    reading: {date: '2026-10-19', value: 1.46, median: 1.65, before: 1.44, flip_at: 1.65, state: 'on', stale: false, lag_sessions: 2}, text: 'Credit spread 1.46% (2026-10-19) is below 1.65% ...'}],
    flags: ['Highs of the past year: 2-year Treasury 4.81% (rates)', 'CPI +0.65% m/m (Sep 2026): hot (prints)', 'WTI crude +13.1% this week (dollar)'],
    health: {sources: 73, ok: 72, problems: [{section: 'Labor market', name: 'JOLTS', problem: 'error'}]},
    sections: [{key: 'prints', title: 'Latest official prints', lines: ['CPI <hot>'], sources: [{name: 'CPI', url: 'https://fred.stlouisfed.org/series/CPIAUCSL', date: '2026-09-01', status: 'ok'}]}]},
};
const now = Date.parse('2026-10-23T07:00:00Z');
const calendar = [
  {at: '2026-10-28T18:00:00Z', label: 'Fed decision', importance: 3, time_basis: 'official schedule', reference: 'Meeting of October 27-28', source: 'Federal Reserve', source_url: 'https://www.federalreserve.gov/json/calendar.json', central: 'Fed maintains rate', estimates: []},
  {at: '2026-10-29T12:30:00Z', label: 'GDP', importance: 2, time_basis: 'official schedule', reference: 'GDP (Advance Estimate), 3rd Quarter 2026', source: 'BEA', central: null, estimates: []},
];
const desk = {intel: {calendar, release_table: {status: 'ok'}}, forecasts: [
  {id: 'fed', market: 'KXFEDDECISION-26OCT-H25', question: 'Will the Fed hike 25bp on October 28, 2026?', probability: 0.175, low: 0.1, high: 0.28, status: 'active', outcome: null,
    marks: [{observed_at: '2026-10-23T06:40:00Z', ai_p: 0.12, low: 0.06, high: 0.2, bid: 0.08, ask: 0.1, ext_p: 0.085}]},
  {id: 'gas', market: 'KXAAAGASM-26SEP30-4.50', question: 'Gas above $4.50?', probability: 0.01, status: 'active', outcome: {y: 0}, marks: []},
  {id: 'btc', market: 'KXBTC-26OCT', question: 'BTC above 100k?', probability: 0.5, status: 'active', marks: []}]};
const read = {today: {catalysts: [{event: 'Fed decision', time: '2026-10-28T18:00:00Z', time_basis: 'official schedule', source: 'Federal Reserve', importance: 3,
  hits: [{symbol: 'TLT', sleeve: 'etf-sma-trend', usd: 8240.5}], near_sessions: [{sleeve: 'etf-sma-trend', at: '2026-10-28T19:55:00Z', what: 'TLT exit', usd: 8240.5, basis: 'estimated'}]}]}};

test('driver lines: the series a live sleeve trades on, and nothing the calendar or the regime already says', () => {
  const html = econDriverLines(econ, Date.parse('2026-10-21T14:00:00Z'));  // two sessions after the reading: inside its lag
  assert.match(html, /^<dl class="econ-lines"><div><dt>Trades on<\/dt><dd class="econ-driver" title="Credit spread 1\.46% \(2026-10-19\) is below 1\.65% \.\.\.">Credit spread 1\.46% \(19 Oct\), below 1\.65%: Credit filter wants SPY; BIL at 1\.65% or above\.<\/dd><\/div><\/dl>$/);
  // The next release and the exposure riding on it are the calendar's (CAL); the regime is its own panel (RGM).
  assert.doesNotMatch(html, /<dt>(Next|Our book|Regime)<\/dt>/);
  // The display-only macro flags are off the page; the analyst still reads them on /api/macro.
  assert.doesNotMatch(html, /Highs of the past year|unusual read/);
  assert.match(econDriverLines({macro: {drivers: []}}), /No live strategy trades on economic data today/);
  assert.match(econDriverLines({}), /Reading the credit spread…/);
  assert.match(econDriverLines({macro: null}), /class="econ-driver warn" role="status">Unavailable: Economic signals \(no response\)\./);
  assert.match(econDriverLines({macro: {flags: []}}), /class="econ-driver warn">The live economic signals are not served/);  // unknown is not none
});

test('driver text: the leg the rule wants and the level that flips it, both ways; a stale read holds the safe leg, in amber', () => {
  const r = econ.macro.drivers[0];
  assert.equal(driverText({...r, reading: {...r.reading, value: 1.7, state: 'off'}}), 'Credit spread 1.70% (19 Oct), at or above 1.65%: Credit filter wants BIL; SPY again below 1.65%.');
  assert.equal(driverText({...r, reading: {...r.reading, state: 'unknown', stale: true}}), 'Credit spread 1.46% (19 Oct): stale, so Credit filter holds BIL.');
  assert.deepEqual(driverLines({drivers: [{...r, reading: {state: 'unknown'}}]}).map(d => d.warn), [true]);
  assert.deepEqual(Object.keys(ECON_SOURCES), ['macro', 'nowcasts', 'fed']);  // display-only reads are no longer fetched
  assert.match(econCalendar({}, {intel: {release_table: {status: 'expired'}}}, now), /Official release times unavailable/);
});

test('calendar: day seven included, day eight not; consensus from Kalshi; holdings and near sessions; market closes unverified', () => {
  const at = Date.parse('2026-10-08T06:44:17Z');
  const html = econCalendar({today: {catalysts: [
    {event: 'Claims', time: '2026-10-08T12:30:00Z', time_basis: 'official schedule', source: 'DOL'},
    {event: 'Late day seven', time: '2026-10-16T03:59:00Z', time_basis: 'market close', source: 'Kalshi'},
    {event: 'Day eight', time: '2026-10-16T04:00:00Z', time_basis: 'official schedule', source: 'BLS'}]}}, {}, at);
  assert.match(html, /DOL · official/); assert.match(html, /Late day seven/); assert.doesNotMatch(html, /Day eight/);
  assert.equal((html.match(/release time unverified/g) || []).length, 1);
  assert.match(html, /1 remaining today/);
  const full = econCalendar(read, desk, now);
  assert.match(full, /<b>Fed maintains rate<\/b><small>Kalshi central strike<\/small>/);
  assert.match(full, /GDP<\/b>/); assert.match(full, /no market prices it/);  // the calendar row the catalysts left out
  assert.match(full, /catalyst-hit" href="#desk\/TLT"/); assert.match(full, /TLT exit ≈\$8,241/);
  assert.match(full, /econ-major/); assert.match(full, /importance 3 of 3/);
  assert.equal(calendarRows(read, desk, now).rows.length, 2);
  // served odds win over the central strike
  const odds = econCalendar({}, {intel: {calendar: [{...calendar[0], estimates: [{odds: [{outcome: 'Hold', p: 0.86}, {outcome: 'Hike 25', p: 0.1}]}]}]}}, now);
  assert.match(odds, /<b>Hold: 86% chance<\/b><small>Kalshi market<\/small>/);
  assert.match(econCalendar({}, {}, now), /No scheduled releases supplied for the next 7 days\./);
  assert.doesNotMatch(econCalendar({}, {}, now), /remaining today/);
  assert.match(econCalendar({}, {intel: {release_table: {status: 'expired'}}}, now), /Official release times unavailable/);
});

test('odds: open macro forecasts only, forecaster beside the Kalshi mid and Polymarket in cents; the FOMC clock', () => {
  const rows = oddsRows(desk, now);
  assert.deepEqual(rows.map(r => r.id), ['fed']);  // settled and non-macro markets stay out
  assert.ok(Math.abs(rows[0].gap - 3) < 1e-9);
  const html = econOdds(desk, econ, now);
  assert.match(html, /12¢<small>6¢–20¢<\/small>/); assert.match(html, /title="bid 8¢ · ask 10¢">9¢</); assert.match(html, /<td class="n p2">9¢<\/td><td class="n">\+3<\/td>/);
  assert.match(html, /marked 20m ago/);
  assert.match(html, /Meeting of October 27-28 · statement .* · in 5 days · <span class="econ-flag">blackout<\/span>/);
  assert.match(html, /Cleveland Fed CPI Oct 2026: 0\.25% m\/m/);
  assert.match(html, /beat the public nowcasts on Brier in 7 of 8 tests/);
  assert.match(econOdds({}, {fed: {fomc: {}, implied: {cut: 0.02, hold: 0.86, hike: 0.12, source: 'Kalshi KXFED', as_of: '2026-10-23T06:00:00Z'}}}, now), /<small>hold<\/small>86<\/span>/);
  assert.match(econOdds({}, {}, now), /No open macro forecasts/);
});

test('the Markets sections: drivers, calendar and odds up front; the curve as detail; no tiles, prints or macro board', () => {
  const x = econSections(desk, read, econ, now);
  assert.deepEqual(Object.keys(x), ['drivers', 'calendar', 'odds', 'soon', 'detail']);
  assert.match(x.calendar, /id="catalysts"/); assert.match(x.calendar, /v-mn[^>]*>CAL</); assert.ok(Array.isArray(x.soon) && x.soon.length <= 3 && x.soon.every(s => s.event && s.when && Date.parse(s.time) >= now)); assert.match(x.odds, /id="econ-odds"/); assert.match(x.detail, /x-treasury-yields/);
  for (const html of Object.values(x).filter(v => typeof v === 'string')) assert.doesNotMatch(html, /econ-grid|econ-prints|econ-board/);
  for (const html of Object.values(x).filter(v => typeof v === 'string')) assert.doesNotMatch(html, /style=|undefined|NaN|\[object|data-econ-disclosure/);
  for (const html of Object.values(econSections(null, null, {}, now)).filter(v => typeof v === 'string')) assert.doesNotMatch(html, /undefined|NaN/);
});

test('Kalshi beside Polymarket: the Fed path per meeting and each release, marked where the venues disagree', () => {
  const pm = (hold, cut, hike) => ({hold, cut, hike, url: 'https://polymarket.com/event/fed-decision-in-december', as_of: '2026-10-23T12:00:00Z'});
  const fed = {fomc: {}, implied: null, implied_path: [
    {meeting: 'Fed decision in Oct 2026?', close_at: '2026-10-28T17:55:00Z', hold: 0.93, cut: 0.02, hike: 0.05, source: 'Kalshi KXFEDDECISION', as_of: '2026-10-23T12:00:00Z', polymarket: pm(0.94, 0.02, 0.04)},
    {meeting: 'Fed decision in Dec 2026?', close_at: '2026-12-09T18:55:00Z', hold: 0.30, cut: 0.0, hike: 0.70, polymarket: pm(0.20, 0.0, 0.80)},
    {meeting: 'Fed decision in Jan 2027?', close_at: '2027-01-27T18:55:00Z', hold: 0.5, cut: 0.1, hike: 0.4, polymarket: null}]};
  const path = fedPath(fed, now);
  assert.deepEqual(path.map(r => r.disagree), [false, true, null]);  // 1 point apart, 10 points apart, not listed
  const html = econOdds({}, {fed}, now);
  assert.match(html, /data-venues="agree">agree/); assert.match(html, /data-venues="disagree">disagree/);
  assert.match(html, /<b>Oct 2026<\/b>/);  // "Fed decision in Oct 2026?" reads as its month
  assert.match(html, /<span>not listed<\/span>/);
  assert.equal(fedPath({implied: {hold: 0.9, cut: 0.1, hike: 0}}, now).length, 1);  // an older read with the next meeting only
  assert.deepEqual(fedPath({}, now), []);
  // A release: both medians in Kalshi's units, one bucket apart or more is a disagreement.
  const cpi = venueCompare({series: 'KXCPI', central_value: 0.3, polymarket: {central: 0.3, url: 'https://polymarket.com/event/cpi'}});
  assert.equal(cpi.disagree, false); assert.equal(cpi.value, '0.3%');
  const jobs = venueCompare({estimates: [{series: 'KXPAYROLLS', central_value: 40000, polymarket: {central: 110000}}]});
  assert.equal(jobs.disagree, true); assert.equal(jobs.value, '+110k'); assert.equal(jobs.kalshi, '+40k');
  assert.equal(venueCompare({series: 'KXCPI', polymarket: null}), null);
  assert.equal(venueCompare({series: 'KXGDP', polymarket: {outcome: '2.5-3.0%', p: 0.41}}).value, '2.5-3.0% 41%');
  const row = {at: '2026-10-29T12:30:00Z', label: 'GDP', importance: 2, time_basis: 'official schedule', source: 'BEA', central: 'Above 3.0%',
    estimates: [{series: 'KXGDP', central_value: 3.1, polymarket: {central: 2.2, url: 'https://polymarket.com/event/gdp'}}]};
  const cal = econCalendar({}, {intel: {calendar: [row], release_table: {status: 'ok'}}}, now);
  assert.match(cal, /<span>Polymarket<\/span><b>2\.2%<\/b>/); assert.match(cal, /median 3\.1%/); assert.match(cal, /venues disagree/);
  assert.doesNotMatch(cal + html, /undefined|NaN|style=/);
});

test('implied odds: Kalshi, Polymarket and gap columns go when no forecast is marked yet', () => {
  const unmarked = {forecasts: [{id: 'x', market: 'KXCPI-26OCT', question: 'CPI above 0.3%?', probability: 0.6, status: 'active', marks: []}]};
  const html = econOdds(unmarked, {}, now);
  assert.doesNotMatch(html, />Kalshi<\/th>|>Polymarket<\/th>|>Gap<\/th>/);
  assert.match(html, /No market price on these forecasts yet/);
  assert.match(econOdds(desk, econ, now), />Kalshi<\/th>.*>Polymarket<\/th>.*>Gap<\/th>/);
});

test('calendar: the same release named with other seconds, case or punctuation is one row, not two', () => {
  const at = Date.parse('2026-10-08T06:44:17Z');
  const read = {today: {catalysts: [{event: 'CPI m/m', time: '2026-10-08T12:30:00Z', time_basis: 'official schedule', source: 'BLS', hits: [{symbol: 'TLT', sleeve: 'etf-sma-trend', usd: 8241}]},
    {event: 'cpi M/M.', time: '2026-10-08T12:30:20Z', time_basis: 'official schedule', source: 'BLS'}]}};
  const desk = {intel: {calendar: [{label: 'CPI  m/m', at: '2026-10-08T12:30:00.000Z', reference: 'BLS'}, {label: 'Core CPI m/m', at: '2026-10-08T12:30:00Z'}]}};
  const {rows, total} = calendarRows(read, desk, at);
  assert.deepEqual(rows.map(r => r.event), ['CPI m/m', 'Core CPI m/m'], 'near-duplicates collapse; a different release at the same minute stays');
  assert.equal(total, 2);
  assert.equal(rows[0].hits.length, 1, 'the first row keeps its holdings');
  assert.equal((econCalendar(read, desk, at).match(/<b[^>]*>CPI m\/m<\/b>/gi) || []).length, 1);
});

test('a failed economy read says what failed and why, with one retry; a read still loading or served shows none', () => {
  const failed = {macro: null, nowcasts: null, fed: econ.fed, errors: {macro: 'HTTP 502', nowcasts: 'no response'}};
  const lines = econDriverLines(failed);
  assert.match(lines, /<dd class="econ-driver warn" role="status">Unavailable: Economic signals \(HTTP 502\)\. <button[^>]*data-retry="econ"[^>]*>/);
  assert.doesNotMatch(lines, /Inflation nowcast/, 'each read is reported where its figures would be');
  const odds = econOdds(desk, failed, now);
  assert.match(odds, /Unavailable: Inflation nowcast \(no response\)\. <button[^>]*data-retry="econ"/);
  assert.doesNotMatch(odds, /Economic signals|Fed odds/);
  for (const html of [econDriverLines(econ), econDriverLines({}), econOdds(desk, econ, now)]) assert.doesNotMatch(html, /Unavailable:|data-retry/);
});

test('calendar: a large IPO names its source and says the listing day has no published time (#3054)', () => {
  const ipo = {at: '2026-10-23T13:30:00Z', label: 'IPO: Anthropic, PBC (ANT)', importance: 3, kind: 'ipo', time_basis: 'expected listing day',
    reference: '$81.3bn expected at $83.00 a share on NASDAQ Global Select', source: 'Nasdaq IPO calendar (EDGAR Online)',
    source_url: 'https://www.nasdaq.com/market-activity/ipos', central: null, estimates: []};
  const html = econCalendar({}, {intel: {calendar: [ipo]}}, now);
  assert.match(html, /IPO: Anthropic, PBC \(ANT\)/);
  assert.match(html, /Nasdaq IPO calendar \(EDGAR Online\) · listing day, time not published/);
  assert.doesNotMatch(html, /source unavailable/);
});

test('an ended question is not live odds: hidden and counted, a closed Fed meeting leaves the path, the forecast age shows', () => {
  assert.equal(questionEnds({question: 'Will the Fed hike 25bp on October 28, 2026?', market: 'KXFEDDECISION-26OCT-H25'}), Date.UTC(2026, 9, 29));
  assert.equal(questionEnds({question: 'Gas above $4.50?', market: 'KXAAAGASM-26SEP30-4.50'}), Date.UTC(2026, 9, 1));
  assert.equal(questionEnds({question: 'Will September 2026 CPI print above 0.5%?', market: 'KXCPI-26SEP-T0.5'}), null);  // a month alone is never guessed
  const later = Date.parse('2026-10-29T08:00:00Z');  // the day after the Fed question, still "active" in the forecasts
  assert.deepEqual(oddsRows(desk, later), []);
  assert.equal(oddsExpired(desk, later), 1);
  const html = econOdds(desk, econ, later);
  assert.doesNotMatch(html, /October 28/);
  assert.match(html, /data-odds-expired>1 ended question is hidden: its day has passed and it is not settled yet\./);
  assert.equal(oddsExpired(desk, now), 0);
  const fed = {implied_path: [{meeting: 'Fed decision in Oct 2026?', close_at: '2026-10-28T17:55:00Z', hold: 0.9, cut: 0.05, hike: 0.05},
    {meeting: 'Fed decision in Dec 2026?', close_at: '2026-12-09T18:55:00Z', hold: 0.3, cut: 0, hike: 0.7}]};
  assert.deepEqual(fedPath(fed, later).map(r => r.meeting), ['Dec 2026']);
  const aged = {forecasts: [{...desk.forecasts[0], updated_at: '2026-10-22T07:00:00Z'}]};
  assert.match(econOdds(aged, econ, now), /marked 20m ago · forecast written 24h ago/);
  assert.match(econOdds(desk, econ, now), /marked 20m ago · forecast age unknown/);
});
