"""Market intelligence for the desk: what is moving, what is trading heavily, and which news
matters, with alerts when any of it touches a name we hold.

Sources (all included in the plans we already have):
* Alpaca screener (full market): top gainers/losers (``movers``) and most active by volume.
  Outside regular hours the movers reflect pre-market or after-hours trading.
* Alpaca IEX snapshots: last price and previous close for the most-active names.
* Massive (formerly Polygon) grouped daily bars: every US ticker's full-market daily volume,
  cached per day, giving a 20-day average volume for relative volume (RVOL).
* Alpaca news (Benzinga): headlines, classified by keywords and VADER tone. A standout's ``story`` is a headline only
  when it plausibly explains the move (``causal_story``), else None with a ``story_status`` saying why (``STORY_STATUSES``).
* The macro calendar: official release times (BLS, BEA, the Fed, DOL claims; ``lab/calendars/release_calendar.json`` via
  ``lab.calendars.events.release_schedule``), with Kalshi's macro markets adding only their central estimate (``calendar``).
  ``release_table`` says whether those times are there: 'ok', 'expired' (past the table's ``covered_through``) or
  'unreadable'; in the last two every catalyst is a Kalshi market close.
* Nasdaq's IPO calendar (``lab.calendars.ipos``, tier 2, no key): deals of at least $1bn join ``calendar`` as
  ``kind: 'ipo'`` rows; ``ipo_calendar`` serves the read and its status. ``new_listings``: names in their first session,
  which the screeners drop (no prior close, no volume history), with their move against the offer price or today's open.

Liquidity: a name is shown only if it trades above $5 and averaged at least $100M a day over
the last 20 sessions (full-market volume from Massive). Thin names that jump 1,000%+ on a few
trades are dropped, and counted in ``filtered``.

Listing: the four screeners (gainers, losers, actives, unusual) keep only names the Alpaca asset list
(``/v2/assets``, read hourly from 04:00 ET to the close, else at most once a day; ``assets_ttl``) shows as active on a listed exchange; OTC, inactive and unknown names are
dropped, and counted in ``listing.dropped``. Each row carries its ``exchange`` and ``listing`` (``listed``). When the
asset list cannot be read the rows stay, each marked ``listing: 'unverified'``: they are never called listed unchecked.
Display only: BIG_NAMES, OVERVIEW (the AI sleeve's whitelist) and the standouts are not filtered by it.

Limits (honest): real-time full-market volume for any symbol needs a SIP feed (Alpaca Algo
Trader Plus, $99/mo). Without it, RVOL is computed for the most-active list (whose volume
comes from the screener) and movers carry no volume. The top-level ``session`` does not model exchange holidays.

Changes: a snapshot row's ``change_pct`` is its latest trade against ``prevDailyBar``, which is the last session's move
until Alpaca's daily bar rolls over. Every mover row also says which pair it holds and whether that pair is the current
NY session's, from the NYSE calendar (``change_pair``, ``CHANGE_PAIR_FIELDS``; #230). A stale pair is served unchanged
and labelled, never relabelled as today's.

Price check: every snapshot row (most-actives, big names, standouts) carries ``price_check``
(``lab.trading.pretrade.snapshot_check``): the latest trade against the row's own quote and daily bar, ``pass`` only when it
is the market's price, and the name's SEC Rule 201 state (``ssr``). Display only; it changes no row's price.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.trading import pretrade, safety
from lab.calendars import nyse as nyse_calendar
from lab.core import activity, fsio
from lab.data.loaders import CACHE

DATA = 'https://data.alpaca.markets'
MASSIVE = 'https://api.massive.com'
NY = ZoneInfo('America/New_York')
MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 100e6  # average daily $ volume: below this a name is too thin to matter to us
UNUSUAL_RVOL = 3.0
ASSETS_URL = safety.PAPER_API + '/v2/assets?status=active&asset_class=us_equity'  # reference data; no account field
ASSETS_TTL = 86400  # one asset-list read a day at most while it succeeds, outside the session
ASSETS_SESSION_TTL = 3600  # from 04:00 ET to the close, hourly: a name listed during the session is seen that day (#3054)
ADDED_KEEP = 10 * 86400  # a symbol new to the list stays a first-day candidate this long (Alpaca adds IPOs ahead of the open)
ADDED_MAX = 300  # more new symbols than this in one read is a reset of the list, not listings: none is recorded
ADDED_SHORT = 50  # a read this many symbols below the stored list is short: the read after it records nothing (#3080)
FUND_NAME = re.compile(r'\b(?:ETF|ETN|ETP|Exchange[- ]Traded|Fund)\b', re.I)  # Alpaca's assets carry no fund flag (#3080)
ASSETS_RETRY = 3600  # after a failed read, wait this long before the next try
ASSETS_MAX_AGE = 7 * 86400  # a last good list this old still verifies listings; older, the rows are 'unverified'
SYMBOL = re.compile(r'^[A-Z][A-Z0-9.]{0,9}$')  # a US equity ticker: anything else never reaches a URL or a prompt (#3069)
LISTED_EXCHANGES = frozenset({'NYSE', 'NASDAQ', 'ARCA', 'NYSEARCA', 'AMEX', 'BATS'})  # anything else (OTC, unknown) is not
# Alpaca's other us_equity exchange code. Every code /v2/assets serves must be in one of the two sets: the test against
# tests/fixtures/alpaca/assets_us_equity.json fails on a code in neither (#474). At run time such a code is still not
# listed (fail closed), so a new code narrows the screeners until it is classified; it never widens them.
NOT_LISTED_EXCHANGES = frozenset({'OTC'})
BIG_NAMES_MAX = 100  # rows of the major-stocks table (``big_names``)
# The news window (``news_since``): everything since the last regular-session close, at least 6 h, at most 4 days (a
# holiday weekend). Alpaca serves 50 stories a page: the market-wide feed reads up to NEWS_PAGES pages and the
# held-and-big-names feed up to WATCH_PAGES, so a busy Monday cannot crowd out Sunday's big-name story.
NEWS_MIN_HOURS, NEWS_MAX_HOURS, NEWS_PAGES, WATCH_PAGES = 6, 96, 4, 2
# The market-wide feed hits its NEWS_PAGES cap in every window (#3060: 42 of 42 replayed windows, 14 sessions at 09:00,
# 13:00 and 16:00 ET, 2026-11), so the day's movers (gainers, losers, actives) that are neither held nor big names get
# a feed of their own too: one page of 50, at most MOVER_SYMBOLS names, one request a cycle.
MOVER_PAGES, MOVER_SYMBOLS = 1, 40
NEWS_KEEP, NEWS_KEEP_OLDER = 40, 20  # the newest stories served, plus older held or notable big-name ones
# News categories. Headlines are matched lowercased; the first matching category wins.
#
# M&A: a company buying, merging with or taking a stake in another company or business, including bids, talks,
# regulatory steps and collapsed deals. "<company> to buy <company>" is the commonest deal headline, but "to buy" also
# writes rating changes ("Citigroup Upgrades Bank of New York Mellon to Buy", "From Hold To Buy"), advice ("3 Stocks
# To Buy Now", "Cramer Says To Buy Nvidia"), order-imbalance lists ("GE 96k Shares To Buy"), government and consumer
# purchases ("EU To Buy 180M Doses", "Legal Age To Buy Tobacco") and orders for goods ("Korean Air To Buy GE
# Engines"). A bare "to buy" is M&A only when none of those shapes is present and a business follows it.
# Decisions: a buyback is not M&A, it is a capital return (a company buying its own shares or debt; "buying back" a
# business it sold is a known miss). A company buying a sized stake ("buys 9.9% stake in", "to buy minority stake
# in") is M&A; a fund's portfolio position ("takes new stake in", "buys $5M stake") is not. Real headline shapes, with
# hand labels and the known misses, are pinned in tests/fixtures/news_mna_headlines.csv (issue #9).
RATING = (r'(strong[- ]buy|buy|sell|hold|neutral|outperform|overweight|underweight|underperform|equal[- ]weight|'
          r'(market|sector|peer)[- ]perform|accumulate)\b')
# what follows "to buy" when it ends a rating change or advice instead of naming what is bought
_NOT_OBJECT = (r'($|[^\w$\s\'"‘“]|(back|from|at|on|as|and|or|in|into|with|after|amid|citing|ahead|following|says|'
               r'saying|noting|pt|price|rating|list|by|the dip|dips?|more|now|today|here|the stock|stock|shares|it|'
               r'them|one)\b)')
RATING_CHANGE = (r'\b(upgrad|downgrad|assum)\w*\b[^;]*\bto ' + RATING
                 + r'|\b(rais|lift|mov|boost|bump|cut|lower)\w*\s+(?!to\b)\S[^;]*?\bto ' + RATING + r'(?=\s*'
                 + _NOT_OBJECT + r')'
                 r'|\bfrom ' + RATING + r'\s*to ' + RATING + r'|\bto ' + RATING + r'\s*from ' + RATING
                 + r'|\b(raised|lifted|moved|boosted|bumped|cut|lowered) to ' + RATING)
# a rating kept, not changed: routine (lab.desk.regime scores these 0), so not an analyst category of its own
RATING_KEPT = r'\b(maintain|reiterat)\w*\s+(an? |its |their )?' + RATING
# the word just before "to buy" in advice and shopping ("stocks to buy", "time to buy", "says to buy", "able to buy")
_ADVICE = (r'(stocks?|shares?|equities|etfs?|names|picks|plays|coins?|cryptos?|tokens?|time|day|reasons?|chance|'
           r'opportunity|narrative|blessing|trigger|way|ways|places?|level|price|you|want|wants|need|needs|needed|'
           r'should|good|great|best|right|cheap|hard|dips?|pullback|late|early|ready|wait|waiting|scared|afraid|'
           r'hesitant|continues?|where|what|how|why|when|whether|rush|rushing|looking|going|got|get|incentive|access|'
           r'allowed|able|easier|easy|safer|enough|age|21|hours|people|consumers|users|investors|clients|traders|buyers|'
           r'shoppers|customers|fans|staff|employees|discounts?|credit|loans?|says|say|tells|told|recommends|advises|'
           r'suggests|searching|refuses|still|now|it|them|one|not|unlikely|foolish)')
_GOVERNMENT = (r'(government|govt|administration|treasury|federal reserve|fed|central bank|ecb|boj|pentagon|ministry|'
               r'congress|white house|trump|biden|city of|europe|japan|saudi arabia|ukraine|india|china)')
# goods, commodities, securities and consumer purchases named within four words of "to buy"
_GOODS = (r'(planes|jets|aircraft|airplanes|dreamliners|helicopters?|engines|locomotives|motorcycles|vans|tanks|'
          r'weapons|missiles|f-35s?|radar|patriots|doses|vaccines|drugs|opioids|batteries|megapacks?|chips|wafers|gpus|'
          r'iphones?|phones|pcs|shoes|coffee|groceries|merchandise|guns|tobacco|cannabis|alcohol|bitcoin|btc|ether|'
          r'eth|crypto|cryptocurrenc\w+|dogecoin|cobalt|nickel|metal|natural gas|lng|clean energy|output|services|'
          r'copyrights|homes|land|office building|real[- ]estate|property|cars|vehicles|evs|trucks|tickets|bonds|'
          r'treasuries|loans|stock|stocks|shares|equity|equities|etfs?|dip)')
TO_BUY_DEAL = (r'^(?=.*\bto buy\b)'  # cheap gate first: the lookaheads below only run on "to buy" headlines
               r'(?!.*(' + RATING_CHANGE + '|' + RATING_KEPT + r'))(?!.*(imbalance|\?|\bbuy[- ]rat(ing|ed)\b))'
               r'(?!\W*\d+ )'  # listicles: "5 Stocks Near 52-Week High to Buy"
               r'(?!.*\b' + _ADVICE + r'[\'"’]?\s+to buy\b)'
               r'(?!.*\b(urges?|urged|calls? for|asks?|asked|encourag\w*|push\w*|telling|use|uses|used|using)\s+'
               r'(\S+\s+){0,3}to buy\b)'
               r'(?!.*\b' + _GOVERNMENT + r'\b(?![\'’]s)[^;]*\bto buy\b)'
               # an object follows "to buy": not the end of a rating change, not a count of goods or shares ("90
               # planes", "up to 40k shares"; a price such as "$37 billion credit firm" is fine), not "$50M worth of"
               r'.*\bto buy\s+(?!' + _NOT_OBJECT + r')'
               r'(?!(over |about |nearly |up to |another |~)?[\d.,]+\s*(k|m|mln|million|b|bn|billion)?\s+'
               r'(?!%|percent|stake))'
               r'(?![^;,—–]*?\$[\d.,]+\s*\w*(\s*-\s*\$?[\d.,]+\s*\w*)?\s+(worth|of)\b)'
               r'(?!(power|gas|energy|oil|crude|electricity)\s+(from|for|to|in|at|off|right|directly)\b)'
               r'(?!(\S+\s+){0,4}' + _GOODS + r'\b(?!\s+(co|company|companies|maker|makers|producer|business|firm|unit|'
               r'group|terminal|project|assets?|operations|plant)\b))')
# Governance, scandal and security news (2026-11-08: "Nvidia's Huang Admits Affair With Suspected Chinese Spy, Board
# Will Investigate" classified as nothing and scored 1). Each phrase names the event, never a bare word: "spy" alone is
# also the SPY ticker, "fraud" alone is fraud-detection product news, "affairs" is a ministry.
GOVERNANCE = (r'\b(espionage|spying|spies|spy (scare|probe|case|scandal|ring|links?|ties)|suspected [\w ]{0,20}spy|'
              r'(chinese|russian|foreign) (spy|intelligence|agent)|scandal|affair|whistle-?blower|subpoena\w*|'
              r'indict\w*|arrest(s|ed)?|charged with|accused of|(securities|accounting|wire) fraud|'
              r'fraud (charges?|probe|case|allegations?|scheme)|ousted|ouster|'
              r'(ceo|cfo|chief executive|founder|chairman) (is |was |has been )?(fired|ousted|out|exits?|departs?)|'
              r'board (will |to )?(investigate|probe|review)|'
              r'board (launches|initiates|opens|orders|commissions) [\w ]{0,30}(investigation|probe|review)|'
              r'(independent|internal) (investigation|probe|review)|'
              r'export (bans?|curbs?|controls?|restrictions?)|entity list|blacklist\w*)\b')
CATEGORIES = [  # importance: 3 = market-moving for the name, 2 = notable
    ('halt', 3, r'\bhalt(ed|s)?\b|trading paused'),
    ('bankruptcy', 3, r'bankrupt|chapter 11|delist'),
    ('M&A', 3, r'\bacquir|\bmerger\b|\bmerg(e|es|ing) with\b|\btalks to merge\b|takeover|buyout|deal to|'
     r'\boffers? to buy (all )?(the )?(outstanding )?shares of\b|'
     r'\b(buys|buying|purchases|purchasing) (an? )?([\d.]+% |majority |minority |controlling )stake in\b|' + TO_BUY_DEAL),
    ('FDA', 3, r'\bfda\b|approval|clinical|phase (1|2|3|i|ii|iii)'),
    ('guidance', 3, r'guidance|outlook|forecast (raise|cut)|raises .*forecast|cuts .*forecast'),
    ('governance', 3, GOVERNANCE),
    ('earnings', 2, r'earnings|\beps\b|revenue|quarter(ly)? results|q[1-4] (results|sales)'),
    ('offering', 2, r'offering|dilut|convertible|share sale|priced .* shares'),
    ('analyst', 2, r'upgrade|downgrade|price target|initiat(es|ed) coverage|' + RATING_CHANGE),
    ('legal', 2, r'\bsec\b|lawsuit|probe|investigat(e|es|ed|ing|ion|ions)\b|settle(s|ment)|antitrust|doj\b'),
    ('management', 2, r'\bceo\b|\bcfo\b|resign|steps down|appoint'),
    ('capital return', 1, r'buyback|\bbuy(s|ing)? back\b|repurchase|dividend'),
]


def session(now: datetime | None = None) -> str:
    """'pre', 'regular', 'after' or 'closed' from the NYSE calendar (``session_phase``): a holiday is closed and an
    early close ends the regular session at 13:00 ET, its after-hours at 17:00 (#500)."""
    return session_phase(now or datetime.now(timezone.utc))[0]


def tradable(symbol: str, price: float | None) -> bool:
    """Common stocks worth showing: no warrants/units/rights, no penny stocks."""
    if not symbol or '.' in symbol or (len(symbol) >= 5 and re.search(r'(W|WS|U|R)$', symbol)):
        return False
    return price is None or price >= MIN_PRICE


def _keep_held(rows: list[dict], n: int) -> list[dict]:
    """The first ``n`` rows, plus any held name ranked below them (held names are never hidden)."""
    return rows[:n] + [r for r in rows[n:] if r.get('held')]


ETF_TAGS = None


def about_names(headline: str, symbols: list[str], names: set[str]) -> bool:
    """Is a story really about one of ``names``? Wires tag macro headlines (rig counts, official posts) with
    index/commodity ETFs such as SPY or USO, and roundups tag a dozen tickers; neither is news about our
    holding. A story counts when it tags a single stock we care about in a short list (<= 3 tickers), or
    names the ETF itself in the headline ("SPY sees record outflows")."""
    global ETF_TAGS
    if ETF_TAGS is None:
        ETF_TAGS = {s.replace('/', '') for g in OVERVIEW.values() for s in g} | {'SPY', 'QQQ', 'IWM', 'DIA', 'USO', 'UNG', 'GLD', 'SLV'}
    tickers = [s.replace('/', '') for s in symbols]
    if len(tickers) > 3:
        return False
    return any(t in names and (t not in ETF_TAGS or re.search(rf'\b{re.escape(t)}\b', headline)) for t in tickers)


def classify(headline: str) -> tuple[str | None, int]:
    text = headline.lower()
    for name, importance, pattern in CATEGORIES:
        if re.search(pattern, text):
            return name, importance
    return None, 1


def _get(url: str, headers: dict | None = None, timeout: int = 20):
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-desk/intel', **(headers or {})}),
                                timeout=timeout) as r:
        return json.load(r)


def _alpaca_headers() -> dict | None:
    """Market-data headers: ALPACA_DATA_KEY/SECRET, else the strategy keys (lab.trading.safety.market_data_keys)."""
    return safety.market_data_headers()


def daily_volumes(day: date, key: str, cache: Path | None = None) -> dict[str, float] | None:
    """Full-market volume per ticker for one day (Massive grouped daily), cached compactly."""
    cache = cache or CACHE / 'intel'
    path = cache / f'volume-{day.isoformat()}.json'
    if path.exists():
        return json.loads(path.read_text())
    body = _get(f'{MASSIVE}/v2/aggs/grouped/locale/us/market/stocks/{day.isoformat()}?adjusted=true&apiKey={key}')
    vols = {r['T']: r['v'] for r in body.get('results') or [] if r.get('v')}
    cache.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(vols, separators=(',', ':')))  # holidays store {} so they are not refetched
    return vols


HISTORY = {'days': 0}  # sessions of full-market volume history available (20 = complete)


def average_volumes(symbols: list[str], today: date, key: str | None, days: int = 20, max_fetch: int = 3) -> dict[str, float]:
    """Mean daily volume over the last ``days`` sessions before ``today`` (fetches at most
    ``max_fetch`` uncached days per call, so the first day's backfill spreads over a few cycles)."""
    if not key:
        return {}
    totals, counts, fetched, d, seen = {}, {}, 0, today - timedelta(days=1), 0
    HISTORY['days'] = 0
    wanted = set(symbols)
    for _ in range(40):
        if seen >= days:
            break
        if d.weekday() < 5:
            cached = (CACHE / 'intel' / f'volume-{d.isoformat()}.json').exists()
            if cached or fetched < max_fetch:
                try:
                    vols = daily_volumes(d, key)
                    fetched += not cached
                except Exception:
                    vols = None
                if vols:
                    seen += 1
                    for s in wanted & vols.keys():
                        totals[s] = totals.get(s, 0.0) + vols[s]
                        counts[s] = counts.get(s, 0) + 1
        d -= timedelta(days=1)
    HISTORY['days'] = seen
    return {s: totals[s] / counts[s] for s in totals if counts[s] >= 5}


_ASSETS: dict = {}  # {'map': {symbol: {exchange, status, tradable}}, 'at': epoch of the read, 'failed_at': epoch,
#                     'added': {symbol: epoch of the first read that had it, when the stored list before it did not}}


def _load_assets(path: Path) -> None:
    """The cached asset list into memory after a restart (nothing when it is already there or unreadable)."""
    if 'map' not in _ASSETS and path.exists():
        try:
            doc = json.loads(path.read_text())
            _ASSETS.update(map=doc['map'], at=float(doc['at']), added=dict(doc.get('added') or {}), short=bool(doc.get('short')))
        except Exception:
            pass


def _named(amap: dict) -> bool:
    """Was this asset list kept with its names (any row has a 'name' key, even null)? Empty counts as named."""
    return not amap or any(isinstance(a, dict) and 'name' in a for a in amap.values())


# Crypto names for the coins Alpaca positions can hold (every coin in lab/experiments/*.toml's universes and the AI
# sleeve's), keyed by the base code. /v2/assets is read for us_equity only, so coins are named here.
COIN_NAMES = {
    'AAVE': 'Aave', 'ADA': 'Cardano', 'ARB': 'Arbitrum', 'AVAX': 'Avalanche', 'BAT': 'Basic Attention Token', 'BCH': 'Bitcoin Cash',
    'BONK': 'Bonk', 'BTC': 'Bitcoin', 'CRV': 'Curve DAO', 'DOGE': 'Dogecoin', 'DOT': 'Polkadot', 'ETH': 'Ethereum', 'FIL': 'Filecoin',
    'GRT': 'The Graph', 'HYPE': 'Hyperliquid', 'LDO': 'Lido DAO', 'LINK': 'Chainlink', 'LTC': 'Litecoin', 'MKR': 'Maker',
    'ONDO': 'Ondo', 'PEPE': 'Pepe', 'POL': 'Polygon', 'RENDER': 'Render', 'SHIB': 'Shiba Inu', 'SKY': 'Sky', 'SOL': 'Solana',
    'SUSHI': 'SushiSwap', 'TRUMP': 'Official Trump', 'UNI': 'Uniswap', 'USDC': 'USD Coin', 'USDT': 'Tether', 'WIF': 'dogwifhat',
    'XRP': 'XRP', 'XTZ': 'Tezos', 'YFI': 'yearn.finance',
}
# Alpaca's share-class boilerplate after a company name ("Apple Inc. Common Stock" -> "Apple Inc.")
_SHARE_SUFFIX = re.compile(r'\s+(?:Class [A-Z] )?(?:Common Stock|Ordinary Shares|Common Shares|American Depositary Shares)\b.*$')


def coin_of(symbol) -> str | None:
    """'BTCUSD', 'BTC/USD', 'BTC/USDT' -> 'BTC'; None for an empty symbol."""
    base = re.sub(r'(?:USDT|USDC|USD)$', '', str(symbol or '').upper().replace('/', '').replace('-', ''))
    return base or None


def asset_names() -> dict:
    """``{symbol: name}`` from the cached /v2/assets list (memory, else its file): never a broker call. Empty when no
    list was ever read; a row without a name is left out."""
    _load_assets(CACHE / 'intel' / 'assets.json')
    amap = _ASSETS.get('map') or {}
    return {s: a['name'] for s, a in amap.items() if isinstance(a, dict) and a.get('name')}


def asset_name(symbol, asset_class=None, names=None) -> str | None:
    """A held asset's human name: a coin's from ``COIN_NAMES``, a US equity's or ETF's from the cached asset list
    (``names``: ``asset_names()``, read once per payload), without the share-class boilerplate. None when unknown,
    never the ticker."""
    if not isinstance(symbol, str) or not symbol:
        return None
    if asset_class == 'crypto':
        return COIN_NAMES.get(coin_of(symbol))
    name = (asset_names() if names is None else names).get(symbol)
    if not name:
        return None
    return _SHARE_SUFFIX.sub('', name).strip() or name


def assets_ttl(now: datetime) -> int:
    """How old the asset list may be: ``ASSETS_SESSION_TTL`` in the pre-market and regular session, else ``ASSETS_TTL``."""
    return ASSETS_SESSION_TTL if session_phase(now)[0] in ('pre', 'regular') else ASSETS_TTL


def _added(old: dict | None, new: dict, kept: dict, t: float, old_short: bool = False) -> dict:
    """``{symbol: first seen}``: ``kept`` within ``ADDED_KEEP`` of ``t`` and still listed, plus every symbol of ``new``
    that the stored ``old`` list lacked. Nothing is added without an ``old`` list (the first read knows no difference),
    when ``old`` was a short read (``ADDED_SHORT``: what it lacked is a gap in that read, not listings) or when more
    than ``ADDED_MAX`` symbols are new at once (a reset of the list, not that many listings)."""
    out = {s: float(at) for s, at in kept.items() if isinstance(at, (int, float)) and t - at <= ADDED_KEEP and s in new}
    fresh = [s for s in new if s not in (old or {}) and s not in out]
    if old and not old_short and len(fresh) <= ADDED_MAX:
        out.update(dict.fromkeys(fresh, t))
    return out


def recent_listings(now: datetime) -> list[str]:
    """Symbols new to Alpaca's asset list within ``ADDED_KEEP`` that it now shows active and tradable on a listed
    exchange, newest first, at most 100 (one snapshot request): first-day candidates, whatever the screeners carry."""
    _load_assets(CACHE / 'intel' / 'assets.json')
    amap, t = _ASSETS.get('map') or {}, now.timestamp()
    rows = [(at, s) for s, at in (_ASSETS.get('added') or {}).items()
            if t - at <= ADDED_KEEP and listed(amap.get(s)) and amap[s].get('tradable') and SYMBOL.match(s)]
    return [s for _, s in sorted(rows, reverse=True)][:100]


def listings(headers: dict, now: datetime) -> tuple[dict | None, str | None]:
    """(``{symbol: {'exchange', 'status', 'tradable'}}``, as_of) from Alpaca's asset list, or (None, None) when no list
    at most ASSETS_MAX_AGE old can be had. Read at most once per ``assets_ttl`` (memory, then a file under the cache so a
    restart does not refetch); a failed read is retried after ASSETS_RETRY while the last good list is kept. Each read
    keeps the symbols the stored list lacked (``_added``, in the file too; ``recent_listings`` reads them)."""
    t = now.timestamp()
    path = CACHE / 'intel' / 'assets.json'
    _load_assets(path)
    # a list cached before names were kept (no 'name' key) is read again once, so held names get their names
    fresh = 'map' in _ASSETS and t - _ASSETS['at'] < assets_ttl(now) and _named(_ASSETS['map'])
    if not fresh and t - _ASSETS.get('failed_at', float('-inf')) >= ASSETS_RETRY:
        try:
            body = _get(ASSETS_URL, headers, timeout=30)
            if not isinstance(body, list) or not body:
                raise ValueError('asset list is not a non-empty list')
            amap = {a['symbol']: {'exchange': a.get('exchange'), 'status': a.get('status'), 'tradable': a.get('tradable'),
                                  'name': a.get('name') if isinstance(a.get('name'), str) and a['name'].strip() else None}
                    for a in body if isinstance(a, dict) and isinstance(a.get('symbol'), str)}
            stored = _ASSETS.get('map')
            added = _added(stored, amap, _ASSETS.get('added') or {}, t, bool(_ASSETS.get('short')))
            short = bool(stored) and len(amap) < len(stored) - ADDED_SHORT
            _ASSETS.update(map=amap, at=t, added=added, short=short)
            _ASSETS.pop('failed_at', None)
            fsio.write_atomic(path, json.dumps({'at': t, 'map': amap, 'added': added, 'short': short}, separators=(',', ':')))
        except Exception:
            _ASSETS['failed_at'] = t
    if 'map' not in _ASSETS or t - _ASSETS['at'] > ASSETS_MAX_AGE:
        return None, None
    return _ASSETS['map'], datetime.fromtimestamp(_ASSETS['at'], timezone.utc).isoformat(timespec='seconds')


def listed(asset: dict | None) -> bool:
    """Active on a listed exchange (not OTC, not inactive, not unknown)."""
    return bool(asset) and asset.get('status') == 'active' and asset.get('exchange') in LISTED_EXCHANGES


def news_since(now: datetime) -> datetime:
    """Where the news window starts: the last regular-session close (Friday's close on a Monday morning, the
    pre-holiday close after a holiday), but at least ``NEWS_MIN_HOURS`` and at most ``NEWS_MAX_HOURS`` back."""
    _, day = session_phase(now)
    close = _close_at(day).astimezone(timezone.utc)
    if close > now:
        close = _close_at(_prior_session(day)).astimezone(timezone.utc)
    return max(now - timedelta(hours=NEWS_MAX_HOURS), min(now - timedelta(hours=NEWS_MIN_HOURS), close))


def news_pages(headers: dict, start: datetime, pages: int, symbols: list[str] | None = None) -> tuple[list[dict], bool]:
    """Alpaca news since ``start``, newest first, up to ``pages`` pages of 50: (items, truncated). ``truncated`` says
    the cap was hit before the window was covered. A failed read raises (never an empty list)."""
    stamp = start.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    query = {'limit': 50, 'sort': 'desc', 'start': stamp, **({'symbols': ','.join(symbols)} if symbols else {})}
    items, token = [], None
    for _ in range(pages):
        body = _get(f'{DATA}/v1beta1/news?' + urllib.parse.urlencode({**query, **({'page_token': token} if token else {})}),
                    headers)
        items += [n for n in body.get('news') or [] if isinstance(n, dict)]
        token = body.get('next_page_token')
        if not token:
            return items, False
    return items, True


def _keep_news(rows: list[dict], movers: set[str] = frozenset()) -> list[dict]:
    """The ``NEWS_KEEP`` newest stories, plus up to ``NEWS_KEEP_OLDER`` older ones, newest first: those that touch a held
    name or are a notable (importance >= 2) story about a big name (a weekend story survives a busy Monday), then the
    newest story of each of today's ``movers`` that the kept rows do not already cover (#3060)."""
    big = set(BIG_NAMES)
    kept, older = rows[:NEWS_KEEP], rows[NEWS_KEEP:]
    first = [r for r in older if r.get('held') or (r.get('importance', 0) >= 2 and big & set(r.get('symbols') or []))]
    covered = {s for r in kept + first for s in r.get('symbols') or []}
    for r in older:
        hit = (movers & set(r.get('symbols') or [])) - covered
        if hit and r not in first:
            first.append(r)
            covered |= hit
    chosen = {id(r) for r in first[:NEWS_KEEP_OLDER]}
    return kept + [r for r in older if id(r) in chosen]


def run(held: list[str], now: datetime | None = None, seen=None, log_alert=None, tape: str = 'Unknown') -> dict:
    """One intelligence snapshot. ``held``: symbols we hold (Alpaca format, e.g. SPY, BTCUSD).
    ``seen(key) -> bool`` returns True the first time a key is seen (alerts fire once). ``log_alert(alert, snapshot)
    -> bool`` decides which alerts are written to the activity log (``terminal/scheduler.py`` ``alert_worthy``); None
    logs every alert, as before, and a filter that raises logs the alert. ``alerts`` keeps every alert either way; a
    news alert also carries the story's ``tags`` (all its symbols) and ``source``. ``tape`` is served as ``sentiment``:
    the regime label's word (``lab.desk.regime.tape``, the desk's one market verdict), never a rule of its own here."""
    now = now or datetime.now(timezone.utc)
    headers = _alpaca_headers()
    if not headers:
        return {'at': now.isoformat(timespec='seconds'), 'error': 'not_configured'}
    out = {'at': now.isoformat(timespec='seconds'), 'session': session(now), 'gainers': [], 'losers': [], 'actives': [],
           'unusual': [], 'news': [], 'alerts': []}
    held_set = {h.replace('/', '') for h in held}
    key, today = os.environ.get('MASSIVE_API_KEY'), now.astimezone(NY).date()
    out['filtered'] = {'thin': 0, 'price': 0}

    def liquid(row: dict, avg_volume: float | None) -> bool:
        """Attach liquidity and decide whether the name is worth showing."""
        row['avg_volume'] = avg_volume
        row['avg_dollar_volume'] = avg_volume * row['price'] if avg_volume and row.get('price') else None
        row['dollar_volume'] = row['volume'] * row['price'] if row.get('volume') and row.get('price') else None
        if row.get('held'):
            return True  # anything we hold is always shown, however thin
        if (row.get('price') or 0) < MIN_PRICE:
            out['filtered']['price'] += 1
            return False
        if key and (row['avg_dollar_volume'] or 0) < MIN_DOLLAR_VOLUME:  # without volume history we cannot judge
            out['filtered']['thin'] += 1
            return False
        return True
    assets, assets_at = listings(headers, now)
    out['listing'] = {'status': 'verified' if assets is not None else 'unverified', 'as_of': assets_at, 'dropped': 0,
                      'source': 'Alpaca /v2/assets'}
    unlisted = set()  # liquid names dropped only for their listing: still count as movers for news importance (as before)
    a, snaps = [], {}  # the most-actives screener and its snapshots, read again by ``new_listings``

    def on_exchange(row: dict) -> bool:
        """Attach ``exchange`` and ``listing``; False drops an OTC, inactive or unknown name (held names always stay).
        Runs after ``liquid``, so every other output (news importance, fetches, counters) is what it was before."""
        if assets is None:
            row.update(exchange=None, listing='unverified')
            return True
        asset = assets.get(row['symbol'])
        ok = listed(asset)
        row.update(exchange=(asset or {}).get('exchange'), listing='listed' if ok else 'not_listed')
        if ok or row.get('held'):
            return True
        out['listing']['dropped'] += 1
        unlisted.add(row['symbol'])
        return False
    try:
        m = _get(f'{DATA}/v1beta1/screener/stocks/movers?top=50', headers)
        candidates = {side: [x for x in m.get(side, []) if x['symbol'] in held_set or tradable(x['symbol'], None)] for side in ('gainers', 'losers')}
        avg = average_volumes([x['symbol'] for xs in candidates.values() for x in xs], today, key)
        for side, xs in candidates.items():
            for x in xs:
                row = {'symbol': x['symbol'], 'price': x.get('price'), 'change_pct': x.get('percent_change'), 'volume': None, 'rvol': None,
                       'held': x['symbol'] in held_set, **unverified_pair(now)}
                if liquid(row, avg.get(x['symbol'])) and on_exchange(row):
                    out[side].append(row)
            out[side] = _keep_held(out[side], 15)
    except Exception as e:
        out['movers_error'] = f'{type(e).__name__}'
    try:
        a = _get(f'{DATA}/v1beta1/screener/stocks/most-actives?by=volume&top=50', headers).get('most_actives', [])
        syms = [x['symbol'] for x in a if x['symbol'] in held_set or tradable(x['symbol'], None)][:40]
        snaps = _get(f'{DATA}/v2/stocks/snapshots?feed=iex&symbols={",".join(syms)}', headers) if syms else {}
        avg = average_volumes(syms, today, key)
        for x in a:
            s = x['symbol']
            if s not in syms:
                continue
            snap = snaps.get(s) or {}
            price = (snap.get('latestTrade') or {}).get('p')
            prev = (snap.get('prevDailyBar') or {}).get('c')
            row = {'symbol': s, 'price': price, 'change_pct': (price / prev - 1) * 100 if price and prev else None,
                   'volume': x.get('volume'), 'trade_count': x.get('trade_count'),
                   'rvol': x['volume'] / avg[s] if avg.get(s) else None, 'held': s in held_set, **change_pair(snap, now),
                   'price_check': pretrade.snapshot_check(snap, now)}
            if liquid(row, avg.get(s)) and on_exchange(row):
                out['actives'].append(row)
        out['actives'] = _keep_held(out['actives'], 25)
        out['unusual'] = sorted([r for r in out['actives'] if (r['rvol'] or 0) >= UNUSUAL_RVOL], key=lambda r: -r['rvol'])[:10]
    except Exception as e:
        out['actives_error'] = f'{type(e).__name__}'
    try:
        from lab.scanners.engine import sentiment
        start = news_since(now)
        items, truncated = news_pages(headers, start, NEWS_PAGES)
        out['news_window'] = {'start': start.isoformat(timespec='seconds'), 'market_items': len(items),
                              'market_truncated': truncated, 'watch_items': None, 'watch_truncated': None}
        try:  # held and big names on their own feed: market-wide volume cannot crowd them out
            watch, watch_truncated = news_pages(headers, start, WATCH_PAGES, sorted(held_set | set(BIG_NAMES)))
            out['news_window'].update(watch_items=len(watch), watch_truncated=watch_truncated)
            ids = {n.get('id') for n in items}
            items += [n for n in watch if n.get('id') not in ids]
        except Exception as e:
            out['news_watch_error'] = f'{type(e).__name__}'
        movers = {r['symbol'] for k in ('gainers', 'losers', 'actives') for r in out[k]} | unlisted
        own = sorted(s for s in movers - held_set - set(BIG_NAMES) if SYMBOL.match(s))[:MOVER_SYMBOLS]
        out['news_window'].update(mover_items=None, mover_truncated=None)
        if own:
            try:  # the day's movers on their own feed: the market-wide one is cut before its window ends (#3060)
                mover_news, mover_truncated = news_pages(headers, start, MOVER_PAGES, own)
                out['news_window'].update(mover_items=len(mover_news), mover_truncated=mover_truncated)
                ids = {n.get('id') for n in items}
                items += [n for n in mover_news if n.get('id') not in ids]
            except Exception as e:
                out['news_movers_error'] = f'{type(e).__name__}'
        for n in items:
            symbols = n.get('symbols') or []
            if len(symbols) > 3:
                continue  # market wraps and lists, not news about a name
            category, importance = classify(n.get('headline', ''))
            if re.search(r'transcript|halt status updated', n.get('headline', ''), re.I) and not (set(symbols) & (held_set | set(BIG_NAMES))):
                continue  # boilerplate (call transcripts, exchange halt notices) about names we neither hold nor watch
            touches_held = bool(held_set & set(symbols))
            touches_held = touches_held and about_names(n.get('headline', ''), symbols, held_set)
            importance = min(3, importance + (1 if touches_held else 0) + (1 if movers & set(symbols) and importance >= 2 else 0))
            item = {'id': n.get('id'), 'at': n.get('created_at'), 'headline': n.get('headline'), 'symbols': symbols,
                    'source': n.get('source'), 'url': n.get('url'), 'sentiment': round(sentiment(n.get('headline', '')), 2),
                    'category': category, 'importance': importance, 'held': touches_held}
            out['news'].append(item)
            if touches_held and importance >= 2 and (seen is None or seen(f"intel:news:{n.get('id')}")):
                out['alerts'].append({'at': item['at'], 'symbol': ','.join(sorted(held_set & set(symbols))), 'kind': category or 'news',
                                      'text': item['headline'], 'tags': list(symbols), 'source': item['source']})
        out['news'] = _keep_news(sorted(out['news'], key=lambda x: x['at'] or '', reverse=True), movers)
    except Exception as e:
        out['news_error'] = f'{type(e).__name__}'
    from lab.calendars import ipos
    try:
        out['ipo_calendar'] = ipos.read(now)
    except Exception as e:
        out['ipo_calendar_error'] = f'{type(e).__name__}'
    try:
        out['new_listings'] = new_listings(headers, now, a, snaps, out.get('ipo_calendar') or {}, held_set, assets, out['news'],
                                           recent_listings(now) if assets is not None else [])
    except Exception as e:
        out['new_listings_error'] = f'{type(e).__name__}'
    try:
        for r in held_moves(headers, now, out['gainers'] + out['losers'] + out['actives']):
            if seen is None or seen(f"intel:move:{r['symbol']}:{r['session']}"):
                out['alerts'].append({'at': out['at'], 'symbol': r['symbol'], 'kind': 'big move', 'text': r['text']})
    except Exception as e:
        out['big_move_error'] = f'{type(e).__name__}'
    big: list[dict] | Exception
    try:
        big = big_names(headers, now)  # one snapshot fetch serves the major-stocks table and the standouts
        out['big_names'] = big[:BIG_NAMES_MAX]
    except Exception as e:
        big = e
        out['big_names_error'] = f'{type(e).__name__}'

    def standout_rows():
        if isinstance(big, Exception):
            raise big  # the same failure, not a second fetch
        return standouts(headers, now, held_set, out['news'], big)
    for part, fn in (('overview', lambda: overview(headers, now)),
                     ('standouts', standout_rows),
                     ('calendar', lambda: calendar(now)),
                     ('release_table', lambda: release_table(now))):
        try:
            out[part] = fn()
        except Exception as e:
            out[f'{part}_error'] = f'{type(e).__name__}'
    out['sentiment'] = tape
    out['volume_history'] = {'days': HISTORY['days'], 'needed': 20,
                             'note': None if HISTORY['days'] >= 20 else f"volume history backfilling ({HISTORY['days']}/20 sessions); liquidity and RVOL fill in over the next cycles"}
    out['top_news'] = [n for n in out['news'] if n['importance'] >= 3][:8]
    for alert in out['alerts']:
        try:
            logged = log_alert is None or bool(log_alert(alert, out))
        except Exception:  # noqa: BLE001 - a failing filter never costs the snapshot or the alert
            logged = True
        if logged:
            activity.log('alert', f"{alert['symbol']}: {alert['text']}", venue='alpaca', category=alert['kind'],
                         symbols=alert['symbol'].split(','))
    return out


# ------------------------------------------------------------------ cross-asset overview, standouts, calendar

OVERVIEW = {  # ETF proxies (IEX snapshots, free) grouped the way a macro desk reads the tape
    'US indices': {'SPY': 'S&P 500', 'QQQ': 'Nasdaq 100', 'DIA': 'Dow 30', 'IWM': 'Russell 2000'},
    'World': {'EFA': 'Developed ex-US', 'EEM': 'Emerging', 'EWJ': 'Japan', 'EWG': 'Germany', 'EWU': 'UK', 'FXI': 'China',
              'INDA': 'India', 'EWZ': 'Brazil'},
    'Rates & credit': {'SHY': 'Treasuries 1-3y', 'IEF': 'Treasuries 7-10y', 'TLT': 'Treasuries 20y+', 'TIP': 'TIPS',
                       'LQD': 'Investment grade', 'HYG': 'High yield'},
    'Commodities': {'GLD': 'Gold', 'SLV': 'Silver', 'USO': 'Crude oil', 'UNG': 'Natural gas', 'CPER': 'Copper', 'DBA': 'Agriculture'},
    'Dollar & FX': {'UUP': 'US dollar', 'FXE': 'Euro', 'FXY': 'Yen', 'FXB': 'Pound'},
    'Volatility': {'VIXY': 'VIX futures'},
    'Sectors': {'XLK': 'Technology', 'XLF': 'Financials', 'XLE': 'Energy', 'XLV': 'Health care', 'XLY': 'Consumer disc.',
                'XLP': 'Staples', 'XLI': 'Industrials', 'XLU': 'Utilities', 'XLB': 'Materials', 'XLRE': 'Real estate', 'XLC': 'Communication'},
}
CRYPTO_OVERVIEW = {'BTC/USD': 'Bitcoin', 'ETH/USD': 'Ether', 'SOL/USD': 'Solana'}
# Big, liquid US names: the standouts universe (moves here matter; small caps do not).
BIG_NAMES = ('AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO JPM V MA LLY UNH XOM CVX JNJ PG HD COST WMT ABBV MRK KO PEP BAC WFC GS MS '
             'ORCL CRM ADBE AMD INTC QCOM TXN MU AMAT LRCX NFLX DIS CMCSA T VZ TMUS CSCO IBM NOW UBER PLTR PANW CRWD ANET '
             'MCD SBUX NKE LOW TJX BKNG CAT DE GE RTX BA LMT HON UPS UNP LIN NEE DUK SO PLD AMT TMO DHR ABT ISRG AMGN GILD PFE '
             'BMY CVS CI BLK SCHW AXP C SPGI COIN MSTR HOOD SMCI DELL ARM SNOW SHOP PYPL').split()
# What a headline calls each big name (critic round 4, rank 17): a mover's story must name it, by one of these words
# (matched as written, at word boundaries) or by its ticker (``names_symbol``). Benzinga writes the company, rarely the
# ticker: "Micron Analyst Sees Stock Nearly Tripling" names MU, not INTC, although the wire tagged both.
BIG_NAME_WORDS = {
    'AAPL': ('Apple',), 'MSFT': ('Microsoft',), 'NVDA': ('Nvidia', 'NVIDIA'), 'AMZN': ('Amazon',),
    'GOOGL': ('Alphabet', 'Google'), 'META': ('Meta', 'Facebook', 'Instagram'), 'TSLA': ('Tesla',), 'AVGO': ('Broadcom',),
    'JPM': ('JPMorgan', 'JP Morgan', 'J.P. Morgan'), 'V': ('Visa',), 'MA': ('Mastercard',), 'LLY': ('Eli Lilly', 'Lilly'),
    'UNH': ('UnitedHealth',), 'XOM': ('Exxon', 'ExxonMobil'), 'CVX': ('Chevron',), 'JNJ': ('Johnson & Johnson', 'J&J'),
    'PG': ('Procter & Gamble', 'P&G'), 'HD': ('Home Depot',), 'COST': ('Costco',), 'WMT': ('Walmart',),
    'ABBV': ('AbbVie',), 'MRK': ('Merck',), 'KO': ('Coca-Cola', 'Coke'), 'PEP': ('PepsiCo', 'Pepsi'),
    'BAC': ('Bank of America', 'BofA'), 'WFC': ('Wells Fargo',), 'GS': ('Goldman',), 'MS': ('Morgan Stanley',),
    'ORCL': ('Oracle',), 'CRM': ('Salesforce',), 'ADBE': ('Adobe',), 'AMD': ('Advanced Micro Devices',),
    'INTC': ('Intel',), 'QCOM': ('Qualcomm',), 'TXN': ('Texas Instruments',), 'MU': ('Micron',),
    'AMAT': ('Applied Materials',), 'LRCX': ('Lam Research',), 'NFLX': ('Netflix',), 'DIS': ('Disney',),
    'CMCSA': ('Comcast',), 'T': ('AT&T',), 'VZ': ('Verizon',), 'TMUS': ('T-Mobile',), 'CSCO': ('Cisco',), 'IBM': ('IBM',),
    'NOW': ('ServiceNow',), 'UBER': ('Uber',), 'PLTR': ('Palantir',), 'PANW': ('Palo Alto Networks', 'Palo Alto'),
    'CRWD': ('CrowdStrike',), 'ANET': ('Arista',), 'MCD': ("McDonald's", 'McDonald’s', 'McDonalds'),
    'SBUX': ('Starbucks',), 'NKE': ('Nike',), 'LOW': ("Lowe's", 'Lowe’s', 'Lowes'), 'TJX': ('TJX', 'T.J. Maxx', 'TJ Maxx'),
    'BKNG': ('Booking Holdings', 'Booking.com'), 'CAT': ('Caterpillar',), 'DE': ('Deere',), 'GE': ('GE Aerospace', 'General Electric'),
    'RTX': ('Raytheon',), 'BA': ('Boeing',), 'LMT': ('Lockheed',), 'HON': ('Honeywell',), 'UPS': ('UPS',),
    'UNP': ('Union Pacific',), 'LIN': ('Linde',), 'NEE': ('NextEra',), 'DUK': ('Duke Energy',),
    'SO': ('Southern Company', 'Southern Co'), 'PLD': ('Prologis',), 'AMT': ('American Tower',),
    'TMO': ('Thermo Fisher',), 'DHR': ('Danaher',), 'ABT': ('Abbott',), 'ISRG': ('Intuitive Surgical',),
    'AMGN': ('Amgen',), 'GILD': ('Gilead',), 'PFE': ('Pfizer',), 'BMY': ('Bristol-Myers', 'Bristol Myers', 'BMS'),
    'CVS': ('CVS',), 'CI': ('Cigna',), 'BLK': ('BlackRock',), 'SCHW': ('Schwab',), 'AXP': ('American Express', 'Amex'),
    'C': ('Citigroup', 'Citi'), 'SPGI': ('S&P Global',), 'COIN': ('Coinbase',), 'MSTR': ('MicroStrategy', 'Strategy'),
    'HOOD': ('Robinhood',), 'SMCI': ('Super Micro', 'Supermicro'), 'DELL': ('Dell',), 'ARM': ('Arm',),
    'SNOW': ('Snowflake',), 'SHOP': ('Shopify',), 'PYPL': ('PayPal',)}


def names_symbol(headline: str, symbol: str) -> bool:
    """Does ``headline`` name ``symbol``: one of its ``BIG_NAME_WORDS`` (as written, at word boundaries), or its ticker
    ('$T', '(T)', or a bare upper-case ticker of two letters or more as a word)? False for an empty headline or symbol."""
    text, sym = str(headline or ''), str(symbol or '').replace('/', '')
    if not (text and sym):
        return False
    if any(re.search(rf'(?<![\w&]){re.escape(w)}(?![\w&])', text) for w in BIG_NAME_WORDS.get(sym, ())):
        return True
    t = re.escape(sym)
    if re.search(rf'\${t}\b|\({t}\)', text):
        return True
    return len(sym) >= 2 and re.search(rf'(?<![\w$&.-]){t}(?![\w&-])', text) is not None


def story_tags(headline: str, symbols) -> list[str]:
    """A story's wire tags without the big names its headline does not name, once it names one of them (review of the
    critic round 4 slice: the Micron story the wire tagged AMD, INTC and MU is MU's, in ``intel.news`` as on a
    standout's row). A headline that names none of its tags keeps them all ('iPhone Sales Jump' tagged AAPL), and a tag
    without ``BIG_NAME_WORDS`` is kept: only its ticker could show it, so a headline without the ticker proves nothing."""
    tags = [s for s in symbols or [] if isinstance(s, str) and s]
    named = {s for s in tags if names_symbol(headline, s)}
    if not named:
        return tags
    return [s for s in tags if s in named or s.replace('/', '') not in BIG_NAME_WORDS]


MACRO_SERIES = {'KXCPI': 'CPI', 'KXPCECORE': 'Core PCE', 'KXPAYROLLS': 'Nonfarm payrolls', 'KXU3': 'Unemployment rate',
                'KXJOBLESSCLAIMS': 'Jobless claims', 'KXGDP': 'GDP', 'KXFEDDECISION': 'Fed decision'}
_IEX_AVG: dict = {}


def _snapshots(headers: dict, symbols: list[str]) -> dict:
    out = {}
    for i in range(0, len(symbols), 100):
        chunk = symbols[i:i + 100]
        out.update(_get(f'{DATA}/v2/stocks/snapshots?feed=iex&symbols={",".join(chunk)}', headers))
    return out


def _change(snap: dict) -> tuple[float | None, float | None]:
    price = (snap.get('latestTrade') or {}).get('p')
    prev = (snap.get('prevDailyBar') or {}).get('c')
    return price, ((price / prev - 1) * 100 if price and prev else None)


def premarket_change(snap: dict, pair: dict) -> float | None:
    """A pre-market trade against the last close, in percent, while the snapshot's ``dailyBar`` is still that close's
    session (#500): then ``change_pct`` pairs the trade with the close before it, two sessions back, and this is the
    move the pre-market is making. None otherwise (``change_pct`` already holds the current pair, or there is no trade)."""
    bar, price = snap.get('dailyBar') or {}, (snap.get('latestTrade') or {}).get('p')
    if pair.get('price_segment') != 'pre' or not (_positive(price) and _positive(bar.get('c'))) or not pair.get('price_session'):
        return None
    bar_t = _stamp(bar.get('t'))
    if not bar_t or bar_t.astimezone(NY).date() != _prior_session(date.fromisoformat(pair['price_session'])):
        return None
    return (price / bar['c'] - 1) * 100


BIG_MOVE = 5.0  # percent: a held name's move that always alerts (terminal/scheduler.py ``alert_worthy``)


def held_moves(headers: dict, now: datetime, rows: list[dict]) -> list[dict]:
    """The held names among ``rows`` (movers and most-active rows) making a ``BIG_MOVE`` in the current session (#500).
    The movers screener serves a bare change with no timestamps, so a held name's move is checked against its own
    snapshot (one request for all of them): ``fresh_change`` reads the pair, a stale pair is never today's move (a
    weekend screener still lists Friday's movers) and a pre-market trade before the bar rolls is measured against the
    last close. Each result: ``symbol``, ``change_pct`` (the fresh move), ``pair_status``, ``session`` (the NY session
    the move belongs to, which keys the once-only alert, so Friday's move does not alert again on Saturday's UTC date)
    and the alert ``text``."""
    names = sorted({r['symbol'] for r in rows if r.get('held')})
    if not names:
        return []
    snaps = _snapshots(headers, names)
    out = []
    for s in names:
        snap = snaps.get(s) or {}
        pair = change_pair(snap, now)
        row = {'change_pct': _change(snap)[1], **pair, 'premarket_change': premarket_change(snap, pair)}
        move = fresh_change(row)
        if move is None or abs(move) < BIG_MOVE:
            continue
        basis = ('pre-market, vs last close' if row['pair_status'] != 'valid'
                 else {'pre': 'pre-market', 'after': 'after hours'}.get(pair['price_segment'], 'regular session'))
        out.append({'symbol': s, 'change_pct': move, 'pair_status': pair['pair_status'], 'session': pair['price_session'],
                    'text': f'{s} {move:+.1f}% ({basis})'})
    return out


def fresh_change(row: dict) -> float | None:
    """The move a row makes in the current session: ``change_pct`` when its pair is valid (or the row carries no pair,
    as crypto rows do), else ``premarket_change`` when the pre-market supplies one, else None (a stale pair is never
    read as today's move)."""
    if 'pair_status' not in row or row['pair_status'] == 'valid':
        return row.get('change_pct')
    return row.get('premarket_change')


def overview(headers: dict, now: datetime | None = None) -> dict:
    """The cross-asset board: indices, world, rates, credit, commodities, FX, volatility, crypto, sectors. Each ETF row
    carries the change-pair fields (``change_pair``) and ``premarket_change`` (#500); crypto trades around the clock
    and keeps Alpaca's daily pair alone."""
    now = now or datetime.now(timezone.utc)
    symbols = [s for group in OVERVIEW.values() for s in group]
    snaps = _snapshots(headers, symbols)
    groups = []
    for name, members in OVERVIEW.items():
        rows = []
        for s, label in members.items():
            snap = snaps.get(s) or {}
            price, chg = _change(snap)
            pair = change_pair(snap, now)
            rows.append({'symbol': s, 'label': label, 'price': price, 'change_pct': chg, **pair,
                         'premarket_change': premarket_change(snap, pair)})
        groups.append({'name': name, 'rows': rows})
    try:
        c = _get(f'{DATA}/v1beta3/crypto/us/snapshots?symbols={",".join(CRYPTO_OVERVIEW)}', headers).get('snapshots', {})
        groups.insert(6, {'name': 'Crypto', 'rows': [{'symbol': s, 'label': label, 'price': _change(c.get(s) or {})[0],
                                                       'change_pct': _change(c.get(s) or {})[1]} for s, label in CRYPTO_OVERVIEW.items()]})
    except Exception:
        pass
    return {'groups': groups}


def _iex_average_volume(headers: dict, symbols: list[str], today: date) -> dict[str, float]:
    """20-session average IEX volume per symbol (same feed as today's IEX volume, so the ratio is fair)."""
    key = today.isoformat()
    if _IEX_AVG.get('day') != key:
        start = (today - timedelta(days=40)).isoformat()
        vols: dict[str, list[float]] = {}
        token = None
        for _ in range(10):
            q = {'symbols': ','.join(symbols), 'timeframe': '1Day', 'start': start, 'end': (today - timedelta(days=1)).isoformat(),
                 'feed': 'iex', 'limit': 10000, **({'page_token': token} if token else {})}
            body = _get(f'{DATA}/v2/stocks/bars?{urllib.parse.urlencode(q)}', headers)
            for s, bars in (body.get('bars') or {}).items():
                vols.setdefault(s, []).extend(b['v'] for b in bars)
            token = body.get('next_page_token')
            if not token:
                break
        _IEX_AVG.clear()
        _IEX_AVG.update(day=key, avg={s: sum(v[-20:]) / len(v[-20:]) for s, v in vols.items() if len(v) >= 10})
    return _IEX_AVG['avg']


def _trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in nyse_calendar.HOLIDAYS


def pace_basis(now: datetime) -> tuple[str | None, float | None, date | None]:
    """What ``volume_pace`` compares, from the NYSE calendar (holidays, 13:00 early closes):
    ('intraday', share of the session's volume expected by now, today) while a session is open; ('full_session', 1.0,
    the last session's date) after its close, overnight, on weekends and holidays; (None, None, None) pre-market."""
    local = now.astimezone(NY)
    d, minutes = local.date(), local.hour * 60 + local.minute
    if _trading_day(d):
        ch, cm = nyse_calendar.close_time(d)
        length = ch * 60 + cm - (9 * 60 + 30)
        if 4 * 60 <= minutes < 9 * 60 + 30:
            return None, None, None
        if 9 * 60 + 30 <= minutes < ch * 60 + cm:
            return 'intraday', 0.05 + 0.95 * (minutes - (9 * 60 + 30)) / length, d  # floored at 5% at the open
        if minutes >= ch * 60 + cm:
            return 'full_session', 1.0, d
    d -= timedelta(days=1)  # before 4:00 ET, or a closed day: the last session that ran in full
    while not _trading_day(d):
        d -= timedelta(days=1)
    return 'full_session', 1.0, d


def _bar_date(bar: dict) -> date | None:
    try:
        return datetime.fromisoformat(str(bar['t']).replace('Z', '+00:00')).astimezone(NY).date()
    except (KeyError, TypeError, ValueError):
        return None


# ------------------------------------------------------------------ what a row's change_pct is (#230, movers freshness)
# A snapshot change is latestTrade.p against prevDailyBar.c. Alpaca's prevDailyBar is the bar before the snapshot's
# dailyBar, not "the close before today": until a name's daily bar rolls to the new session (pre-market, before its
# first trade) the pair is the last session's move, and nothing in change_pct says so. These additive fields say which
# pair a row holds and whether it is the pair the collection time calls for. change_pct itself is never changed,
# recomputed or hidden: a pair that is not valid for the session is served as it is, with the status that says why.
CHANGE_PAIR_FIELDS = ('ref_at', 'ref_session', 'ref_close', 'price_at', 'price_session', 'price_segment', 'change_basis',
                      'pair_status', 'session_phase', 'expected_session', 'collected_at')
CHANGE_BASES = ('session_vs_prior_close', 'premarket_vs_prior_close', 'postmarket_vs_prior_close',
                'postmarket_vs_session_close', 'stale', 'unknown')
PAIR_STATUSES = ('valid', 'stale_price', 'price_after_expected', 'stale_reference', 'price_before_reference', 'invalid_price',
                 'invalid_reference', 'missing_price', 'missing_reference', 'outside_calendar', 'unverifiable')
OPEN_MIN, PRE_MIN, EXTENDED_MIN = 9 * 60 + 30, 4 * 60, 4 * 60  # 09:30 open, 04:00 pre-market, 4h after-hours window
FUTURE_TOLERANCE = timedelta(minutes=5)  # a trade stamped this far past the collection clock is not a real observation
_SEGMENT_RANK = {'pre': 0, 'regular': 1, 'after': 2}


def _prior_session(d: date) -> date:
    """The last NYSE session strictly before ``d``."""
    d -= timedelta(days=1)
    while not _trading_day(d):
        d -= timedelta(days=1)
    return d


def _close_at(d: date) -> datetime:
    """Session ``d``'s regular close (13:00 ET on a listed early close, else 16:00 ET)."""
    h, m = nyse_calendar.close_time(d)
    return datetime(d.year, d.month, d.day, h, m, tzinfo=NY)


def _stamp(value) -> datetime | None:
    """An aware UTC timestamp from an Alpaca RFC 3339 string, else None (absent, naive, unparseable or out of range)."""
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if t.tzinfo is None:
            return None
        t.astimezone(NY)  # a year-1 or year-9999 stamp overflows here, not later
        return t.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _positive(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and 0 < value < float('inf')


def session_phase(now: datetime) -> tuple[str, date]:
    """(phase, session) of the NY market at ``now``, from the NYSE calendar: ('pre', today) 04:00-09:30, ('regular',
    today) 09:30 to the close (13:00 on an early close), ('after', today) for four hours after the close, ('closed',
    today) after that; before 04:00 and on weekends and holidays ('closed', the last session that ran). The session is
    the one a current change belongs to: the one in progress, else the last one completed."""
    local = now.astimezone(NY)
    d, minutes = local.date(), local.hour * 60 + local.minute
    if _trading_day(d) and minutes >= PRE_MIN:
        ch, cm = nyse_calendar.close_time(d)
        close = ch * 60 + cm
        return ('pre' if minutes < OPEN_MIN else 'regular' if minutes < close else 'after' if minutes < close + EXTENDED_MIN
                else 'closed'), d
    return 'closed', _prior_session(d)


def _segment(t: datetime) -> tuple[date | None, str | None]:
    """(session, segment) a trade at ``t`` belongs to: its NY date's 'pre' (before 09:30), 'regular' (09:30 to the
    close) or 'after' (from the close). A trade on a weekend or holiday belongs to no session: (None, None)."""
    local = t.astimezone(NY)
    d = local.date()
    if not _trading_day(d):
        return None, None
    at_open = datetime(d.year, d.month, d.day, OPEN_MIN // 60, OPEN_MIN % 60, tzinfo=NY)
    return d, 'pre' if local < at_open else 'regular' if local < _close_at(d) else 'after'


def _pair_base(now: datetime) -> dict:
    phase, expected = session_phase(now)
    return {k: None for k in CHANGE_PAIR_FIELDS} | {
        'session_phase': phase, 'expected_session': expected.isoformat(),
        'collected_at': now.astimezone(timezone.utc).isoformat(timespec='seconds')}


def unverified_pair(now: datetime) -> dict:
    """The change-pair fields of a row whose source serves a change without its price and reference timestamps (the
    Alpaca movers screener): nothing to check, so ``unverifiable``."""
    return _pair_base(now) | {'change_basis': 'unknown', 'pair_status': 'unverifiable'}


def change_pair(snap: dict, now: datetime) -> dict:
    """What a snapshot row's ``change_pct`` (latestTrade.p against prevDailyBar.c) measures, collected at ``now``.

    ``ref_at``/``ref_session``/``ref_close``: prevDailyBar's timestamp (UTC), its NY session and close. ``price_at``/
    ``price_session``/``price_segment``: latestTrade's timestamp (UTC), its session and segment ('pre', 'regular',
    'after'). ``change_basis``: what the pair measures, 'session_vs_prior_close', 'premarket_vs_prior_close' or
    'postmarket_vs_prior_close' (a price in that segment of session S against the close of the session before S),
    'postmarket_vs_session_close' (an after-hours price against its own session's close), 'stale' (the reference is not
    the prior close of the price's session, or the price predates it) or 'unknown'. ``pair_status``: whether the pair is
    the one ``session_phase`` calls for: 'valid' (a coherent pair whose price belongs to ``expected_session`` itself, at
    or after its phase's segment), else the first failing check of 'missing_price', 'missing_reference',
    'outside_calendar' (a date outside lab.calendars.nyse's years), 'invalid_reference' (the bar's date is not a session),
    'invalid_price' (a trade on a closed day, or stamped past the collection clock), 'price_before_reference',
    'stale_reference', 'stale_price' (a coherent pair from an earlier session, or from before the expected session's
    current phase: e.g. last night's trade during pre-market), 'price_after_expected' (a coherent pair from a session
    after ``expected_session``: the clock tolerance reaches across 04:00 or midnight, and that trade is the next
    session's move, not the expected one's; #499 risk review)."""
    out = _pair_base(now)
    trade, ref = snap.get('latestTrade') or {}, snap.get('prevDailyBar') or {}
    price_t, ref_t = _stamp(trade.get('t')), _stamp(ref.get('t'))
    ref_day = ref_t.astimezone(NY).date() if ref_t else None
    session, segment = _segment(price_t) if price_t else (None, None)
    out.update(ref_at=ref_t.isoformat() if ref_t else None, ref_session=ref_day.isoformat() if ref_day else None,
               ref_close=ref.get('c') if _positive(ref.get('c')) else None, price_at=price_t.isoformat() if price_t else None,
               price_session=session.isoformat() if session else None, price_segment=segment)

    def verdict(status: str, basis: str = 'unknown') -> dict:
        return out | {'pair_status': status, 'change_basis': basis}
    if not (price_t and _positive(trade.get('p'))):
        return verdict('missing_price')
    if not (ref_t and out['ref_close'] is not None):
        return verdict('missing_reference')
    if not all(nyse_calendar.covers(d) for d in (now.astimezone(NY).date(), date.fromisoformat(out['expected_session']),
                                                 ref_day, price_t.astimezone(NY).date())):
        return verdict('outside_calendar')
    if not _trading_day(ref_day):
        return verdict('invalid_reference')
    if session is None or price_t > now + FUTURE_TOLERANCE:
        return verdict('invalid_price')
    if price_t < _close_at(ref_day):
        return verdict('price_before_reference', 'stale')
    if ref_day == session:  # after its own close, so an after-hours trade
        basis = 'postmarket_vs_session_close'
    elif ref_day == _prior_session(session):
        basis = {'pre': 'premarket_vs_prior_close', 'regular': 'session_vs_prior_close',
                 'after': 'postmarket_vs_prior_close'}[segment]
    else:
        return verdict('stale_reference', 'stale')
    # the session first: only a trade of the expected session itself can be its move (the clock tolerance can reach the
    # next session's first trades, #499 risk review); then its earliest current segment: the pre-market in 'pre', else
    # the regular hours (a later segment of the same session is fresher, not stale)
    expected = date.fromisoformat(out['expected_session'])
    if session != expected:
        return verdict('stale_price' if session < expected else 'price_after_expected', basis)
    floor = 0 if out['session_phase'] == 'pre' else 1
    return verdict('valid' if _SEGMENT_RANK[segment] >= floor else 'stale_price', basis)


# ------------------------------------------------------------------ first-day listings (#3054)
# A name in its first session has no previous daily bar, so ``change_pair`` has no reference and the liquidity filter no
# volume history: ``run`` drops it from every screener as thin (ANT, the largest IPO on record, on 2026-11-19). It is
# served here instead, its move measured against the offer price when the IPO calendar gives one, else today's open, and
# ``move_basis`` says which: never a change against a prior close that does not exist.
NEW_LISTINGS_MAX = 5
FOUND_BY = ('most-actives screener', 'IPO calendar', 'new to the asset list')
MOVE_BASES = ('vs offer price', "vs today's open")


def first_day(snap: dict | None, session_day: date) -> bool:
    """A snapshot of a name in its first session: a positive latest trade, a daily bar of ``session_day`` and no previous
    daily bar (a name can also lose its previous bar after a long halt; ``deal`` says when an IPO calendar confirms it)."""
    snap = snap if isinstance(snap, dict) else {}
    prev = snap.get('prevDailyBar') or {}
    return (_positive((snap.get('latestTrade') or {}).get('p')) and not _positive(prev.get('c'))
            and _bar_date(snap.get('dailyBar') or {}) == session_day)


def new_listings(headers: dict, now: datetime, actives: list[dict], snaps: dict, ipo: dict, held: set[str],
                 assets: dict | None, news: list[dict], recent: list[str] = ()) -> list[dict]:
    """Names trading in the current NY session with no previous daily bar (``first_day``), from three routes, each
    independent of the others: the most-actives screener's (``actives``, ``snaps``: its rows and snapshots this cycle),
    the IPO calendar's deals listing today (``ipo``: ``lab.calendars.ipos.read``) and the symbols new to Alpaca's asset
    list (``recent``: ``recent_listings``). The snapshots the screener did not bring are read here, one request; a symbol
    that is not a ticker (``SYMBOL``) is never read. A row is served when it is held, an IPO calendar deal, new to the
    asset list (a common stock above ``MIN_PRICE``: its volume is IEX's alone, so no volume floor; a fund by its asset
    name, ``FUND_NAME``, gets no such pass, since Alpaca lists new ETFs most weeks, #3080), or a common stock above
    ``MIN_PRICE`` that traded ``MIN_DOLLAR_VOLUME`` today (today's volume: it has no average). Largest dollar volume
    first, at most ``NEW_LISTINGS_MAX``; ``found_by`` names the routes that found it (``FOUND_BY``).

    Each row: ``symbol``, ``name``, ``price``, ``price_at`` (the trade's own time), ``open`` (today's first price,
    the daily bar's open), ``offer_price`` and ``deal`` (the calendar's deal, else None), ``move_pct`` (percent, 7.5 = +7.5%)
    and ``move_basis`` (``MOVE_BASES``: against the offer price when known, else today's open; None without either),
    ``vs_open_pct``, ``vs_offer_pct``, ``volume`` with ``volume_basis``, ``dollar_volume``, ``listing`` ('listed',
    'not_listed', 'not_in_asset_list' (the morning's asset list predates it) or 'unverified'), ``exchange``, ``held``,
    ``session`` and ``headline`` (the newest story tagged with the name since 04:00 ET today, from the run's news, else
    the name's own; not checked as the move's cause) with ``headline_status`` ('found', 'none today', 'news
    unavailable'). No ``change_pct``: there is no prior close."""
    from lab.calendars import ipos
    _, day = session_phase(now)
    deals = {s: d for s, d in ipos.offer_prices(ipo, day).items() if SYMBOL.match(s)}
    volume = {x['symbol']: x.get('volume') for x in actives
              if isinstance(x, dict) and isinstance(x.get('symbol'), str) and SYMBOL.match(x['symbol'])}
    recent = [s for s in recent if isinstance(s, str) and SYMBOL.match(s)]
    missing = sorted({*deals, *recent} - set(snaps))
    if missing:
        snaps = {**snaps, **_snapshots(headers, missing)}
    rows = []
    for s in dict.fromkeys([*volume, *deals, *recent]):
        snap = snaps.get(s) or {}
        if not first_day(snap, day):
            continue
        trade, bar, deal = snap.get('latestTrade') or {}, snap.get('dailyBar') or {}, deals.get(s)
        price = trade['p']
        vol, vol_basis = ((volume[s], 'full market, Alpaca most-actives') if volume.get(s)
                          else (bar.get('v'), 'IEX only, a small share of the market') if bar.get('v') else (None, None))
        dollars = vol * price if vol else None
        asset = None if assets is None else assets.get(s)
        fund = bool(FUND_NAME.search(str((asset or {}).get('name') or '')))
        if not (s in held or deal or (tradable(s, price) and ((s in recent and not fund) or (dollars or 0) >= MIN_DOLLAR_VOLUME))):
            continue
        offer = (deal or {}).get('offer_price')
        vs_offer = (price / offer - 1) * 100 if _positive(offer) else None
        vs_open = (price / bar['o'] - 1) * 100 if _positive(bar.get('o')) else None
        basis, move = (('vs offer price', vs_offer) if vs_offer is not None else ("vs today's open", vs_open)
                       if vs_open is not None else (None, None))
        listing = ('unverified' if assets is None else 'not_in_asset_list' if asset is None
                   else 'listed' if listed(asset) else 'not_listed')
        name = asset_name(s, names={s: asset['name']} if asset and asset.get('name') else {}) or (deal or {}).get('company')
        trade_t = _stamp(trade.get('t'))
        rows.append({'symbol': s, 'name': name, 'price': price, 'price_at': trade_t.isoformat() if trade_t else None,
                     'open': bar.get('o') if _positive(bar.get('o')) else None, 'offer_price': offer, 'deal': deal,
                     'move_pct': move, 'move_basis': basis, 'vs_open_pct': vs_open, 'vs_offer_pct': vs_offer,
                     'volume': vol, 'volume_basis': vol_basis, 'dollar_volume': dollars, 'listing': listing,
                     'exchange': (asset or {}).get('exchange') or (deal or {}).get('exchange'), 'held': s in held,
                     'session': day.isoformat(), 'headline': None, 'headline_status': 'none today',
                     'found_by': [w for w, hit in zip(FOUND_BY, (s in volume, s in deals, s in recent)) if hit]})
    rows = sorted(rows, key=lambda r: -(r['dollar_volume'] or 0))[:NEW_LISTINGS_MAX]
    since = datetime(day.year, day.month, day.day, 4, tzinfo=NY).astimezone(timezone.utc)
    today = lambda n: (_stamp(n.get('at')) or datetime.min.replace(tzinfo=timezone.utc)) >= since  # undated: not today's
    for row in rows:
        tagged = [n for n in news if row['symbol'] in (n.get('symbols') or []) and today(n)]
        if not tagged:
            own = _stories(headers, row['symbol'], since)
            if own is None:
                row['headline_status'] = 'news unavailable'
                continue
            tagged = [n for n in own if today(n)]
        if tagged:
            n = tagged[0]
            row.update(headline={'headline': n.get('headline'), 'url': n.get('url'), 'at': n.get('at'),
                                 'source': n.get('source')}, headline_status='found')
    return rows


def big_names(headers: dict, now: datetime) -> list[dict]:
    """Every BIG_NAMES snapshot, in BIG_NAMES order: the major-stocks table (``big_names``) and what ``standouts``
    selects from. ``volume_pace``: the daily bar's IEX volume over its 20-session average times the share expected by
    now (``pace_basis``); only when the bar is from the session that basis names (``bar_date``), else None, so a
    stale day's volume is never read as fresh flow. ``as_of``: the latest trade's own time."""
    snaps = _snapshots(headers, list(BIG_NAMES))
    avg = _iex_average_volume(headers, list(BIG_NAMES), now.astimezone(NY).date())
    basis, frac, day = pace_basis(now)
    rows = []
    for s in BIG_NAMES:
        snap = snaps.get(s) or {}
        price, chg = _change(snap)
        bar = snap.get('dailyBar') or {}
        bar_day = _bar_date(bar)
        vol = bar.get('v') if basis and bar_day == day else None
        pace = vol / (avg[s] * frac) if vol and avg.get(s) else None
        rows.append({'symbol': s, 'price': price, 'change_pct': chg, 'volume_pace': pace,
                     'pace_basis': basis if pace is not None else None, 'bar_date': bar_day.isoformat() if bar_day else None,
                     'as_of': (snap.get('latestTrade') or {}).get('t'), **change_pair(snap, now),
                     'price_check': pretrade.snapshot_check(snap, now)})
    return rows


def standouts(headers: dict, now: datetime, held: set[str], news: list[dict], rows: list[dict] | None = None) -> list[dict]:
    """Big names moving unusually: |move| >= 2% or volume pace >= 2x their own average. ``rows``: ``big_names``
    already computed this cycle (else it is fetched here). Each row's ``story`` is a headline that plausibly explains
    its move (``causal_story``: the run's news first, then the name's own news since the reference close), else None
    with ``story_status`` saying why: 'no causal headline found' (searched, none explains it), 'news unavailable' (the
    name's news could not be read) or 'move window unknown' (the row's change pair does not place the move, so nothing
    was searched). ``headline``/``headline_url`` copy the story (None without one)."""
    out = []
    for r in big_names(headers, now) if rows is None else rows:
        s, price, chg, pace = r['symbol'], r['price'], r['change_pct'], r['volume_pace']
        if chg is None or (abs(chg) < 2 and (pace or 0) < 2):
            continue
        out.append({'symbol': s, 'price': price, 'change_pct': chg, 'volume_pace': pace, 'pace_basis': r.get('pace_basis'),
                    'bar_date': r.get('bar_date'), 'held': s in held, 'headline': None, 'headline_url': None, 'story': None,
                    'story_status': STORY_NONE, 'price_check': r.get('price_check'),
                    **{k: r.get(k) for k in CHANGE_PAIR_FIELDS}})  # the big_names row's pair, as served there
    out = sorted(out, key=lambda r: -abs(r['change_pct'] or 0))[:12]
    news_down = False  # after one failed per-name read, the rest of this cycle's rows are not read (one timeout, not 12)
    for row in out:  # stories only for the rows served (the per-name fetch is a request each)
        s, window = row['symbol'], move_window(row)
        if window is None:
            row['story_status'] = STORY_NO_WINDOW
            continue
        story = causal_story(row, [n for n in news if s in (n.get('symbols') or [])])
        if story is None:
            own = None if news_down else _stories(headers, s, window[0])
            if own is None:
                news_down = True
                row['story_status'] = STORY_UNAVAILABLE
                continue
            story = causal_story(row, own)
        if story is not None:
            row.update(headline=story['headline'], headline_url=story['url'], story=story, story_status=STORY_FOUND)
    _attach_filings(out)
    return out


def _attach_filings(rows: list[dict], lookup=None) -> None:
    """A mover with no causal headline gets ``filing``: the SEC filing accepted inside its move window that can explain
    it (``lab.data.filings.for_move``: an 8-K with results, an offering, an activist stake), else None. Only in the served
    process (``lab.data.filings.enabled``) unless ``lookup`` is given; one failed read ends the lookups for the cycle. Each row
    looked up says how in ``filing_status``: 'found', 'none in the move window' or 'unavailable (<error>)', so a reader
    can tell "no filing" from "not checked"."""
    from lab.data import filings
    if lookup is None and not filings.enabled():
        return
    lookup = lookup or filings.for_move
    failed = None
    for row in rows:
        window = move_window(row) if row.get('story_status') == STORY_NONE else None
        if window is None:
            continue
        if failed:
            row['filing_status'] = failed
            continue
        try:
            row['filing'] = lookup(row['symbol'], *window)
            row['filing_status'] = 'found' if row['filing'] else 'none in the move window'
        except Exception as e:
            failed = row['filing_status'] = f'unavailable ({type(e).__name__})'


# ------------------------------------------------------------------ which headline explains a mover (critique round 1, rank 23)
# A story is shown beside a move only when it plausibly explains it: it is about the name (``about_names``: it tags the
# name among at most 3 tickers, and, critic round 4, rank 17, its headline names it: ``names_symbol``, so the Micron story
# the wire tagged AMD, INTC and MU is MU's alone), it was published inside the move (after the reference close, by the price's own time),
# its wording does not point the other way ("Micron Stock Falls" or "Morgan Stanley Downgrades Micron" beside a rise,
# "Palo Alto ... Reaches New Highs" or "Goldman Sachs Upgrades CrowdStrike" beside CrowdStrike's fall), and it is not a
# routine analyst note: any "Maintains" or "Reiterates" headline ("Keybanc Maintains Sector Weight on Eli Lilly"), as
# lab.desk.regime.ANALYST already treats them. The newest such story wins; with none the row says so (``STORY_NONE``) and
# shows no headline. Wording is matched by a conservative word list: a headline that names a move against the row's sign
# anywhere is refused, even when it also names one along it, since no headline beats a misleading one. A row whose news
# could not be read says ``STORY_UNAVAILABLE`` and one whose move cannot be placed ``STORY_NO_WINDOW``: neither is a
# search that found nothing.
STORY_FOUND, STORY_NONE = 'causal headline', 'no causal headline found'
STORY_UNAVAILABLE, STORY_NO_WINDOW = 'news unavailable', 'move window unknown'
STORY_STATUSES = (STORY_FOUND, STORY_NONE, STORY_UNAVAILABLE, STORY_NO_WINDOW)
_UP_WORDS = re.compile(r"\b(rises?|rose|risen|rising|jumps?|jumped|jumping|surges?|surged|surging|soars?|soared|soaring|"
                       r"rall(y|ies|ied|ying)|climbs?|climbed|climbing|gains?|gained|gaining|spikes?|spiked|spiking|"
                       r"rebounds?|rebounded|skyrockets?|skyrocketed|higher|(new|record|all[- ]time|52[- ]week) highs?|"
                       r"pops?|popped|popping|advances|advancing|"  # not a bare "advance": "in advance of earnings"
                       r"(edges?|edged|ticks?|ticked|inches|inched|creeps?|crept|gaps?|gapped) up|up \d+|upgrad\w*|"
                       r"(shares|stock|stocks) (are |is )?(trading )?up)\b", re.I)
_DOWN_WORDS = re.compile(r"\b(falls?|fell|fallen|falling|drops?|dropped|dropping|slides?|slid|sliding|sinks?|sank|sunk|"
                         r"sinking|tumbles?|tumbled|tumbling|plunges?|plunged|plunging|plummets?|plummeted|plummeting|"
                         r"slumps?|slumped|slumping|declines?|declined|declining|retreats?|retreated|tanked|"
                         r"crash(es|ed|ing)?|lower|(new|record|52[- ]week) lows?|(shares|stock|stocks) (are |is )?"
                         r"(trading )?down|slips?|slipped|slipping|(?<!the )dips?|dipped|dipping|"  # not "buy the dip"
                         r"(sheds?|shedding) (\d+|gains|ground|value)|sags?|sagged|sagging|skids?|skidded|skidding|"
                         r"(edges?|edged|ticks?|ticked|inches|inched|creeps?|crept|gaps?|gapped) down|down \d+|downgrad\w*)\b",
                         re.I)
# a kept rating explains no move, whatever the rating is called ("Maintains Sector Weight", "Reiterates Speculative
# Buy", "Maintains $1200 Price Target"): every "maintain"/"reiterate" headline is routine, as in lab.desk.regime.ANALYST
_ROUTINE_NOTE = re.compile(r'\b(maintain(s|ed|ing)?|reiterat(e|es|ed|ing))\b', re.I)
_BOILERPLATE = re.compile(r'transcript|halt status', re.I)
# a notice of a date explains no move: "Meta to Announce Third Quarter Results on Oct 29", "Intel to Host Webcast"
_SCHEDULE = re.compile(r"\b(to|will) (announce|report|release|host|hold|present|participate|webcast)\b|"
                       r"\b(conference|earnings) call\b|\bwebcast\b|\bschedul(e|es|ed|ing)\b", re.I)
# a headline explains a move when it says the stock moved that way (``_UP_WORDS``/``_DOWN_WORDS``) or names a catalyst
# (the desk analyst, 2026-10-23: another company's product launch, an app-downloads story and a results-date notice
# were each tagged causal on INTC, AMAT, MU and META)
_CATALYST = re.compile(r"\b(earnings|results|revenue|sales|profits?|loss(es)?|guidance|outlook|forecasts?|beats?|"
                       r"miss(es|ed)?|tops|topped|acqui\w+|merger|buyout|takeover|deal|stake|FDA|approv\w+|trial|"
                       r"lawsuit|sues?|sued|probe|investigat\w+|antitrust|fined?|recall\w*|contract|orders?|tariffs?|"
                       r"bans?|banned|sanctions?|export|layoffs?|job cuts|CEO|resign\w*|steps? down|buyback|repurchase|"
                       r"dividend|split|offering|bankrupt\w*|price target|upgrad\w*|downgrad\w*|strike|outage|hack\w*|"
                       r"breach|short sellers?|analysts?|halted|espionage|spy scare|scandal|affair|subpoena\w*|"
                       r"indict\w*)\b", re.I)


def move_window(row: dict) -> tuple[datetime, datetime] | None:
    """(the reference close, the price's own time) of a mover row's change pair (``CHANGE_PAIR_FIELDS``): the span in
    which a story can have moved it. None when the row does not say both."""
    price_t = _stamp(row.get('price_at'))
    try:
        ref = date.fromisoformat(str(row.get('ref_session')))
    except ValueError:
        return None
    start = _close_at(ref).astimezone(timezone.utc)
    return (start, price_t) if price_t and start <= price_t else None


def causal_story(row: dict, stories: list[dict]) -> dict | None:
    """The first of ``stories`` (Alpaca news items as ``run`` serves them, ``at`` = created_at; newest first) that can
    explain ``row``'s move, as {headline, url, at, source, symbols}; None when none can (see the rules above)."""
    window, chg, symbol = move_window(row), row.get('change_pct'), row.get('symbol')
    if window is None or not isinstance(chg, (int, float)) or isinstance(chg, bool) or not symbol:
        return None
    against = [_DOWN_WORDS] if chg > 0 else [_UP_WORDS] if chg < 0 else [_UP_WORDS, _DOWN_WORDS]
    along = _UP_WORDS if chg > 0 else _DOWN_WORDS if chg < 0 else None
    for n in stories:
        headline, at = n.get('headline') or '', _stamp(n.get('at'))
        if not headline or at is None or not window[0] <= at <= window[1]:
            continue
        if not about_names(headline, n.get('symbols') or [], {symbol}) or not names_symbol(headline, symbol):
            continue  # critic round 4: a story the wire tags with the name but whose headline is about another
        if (_BOILERPLATE.search(headline) or _ROUTINE_NOTE.search(headline) or _SCHEDULE.search(headline)
                or any(w.search(headline) for w in against)):
            continue
        if not ((along and along.search(headline)) or _CATALYST.search(headline)):
            continue  # it names the stock but says neither that it moved nor why
        return {'headline': headline, 'url': n.get('url'), 'at': at.isoformat(), 'source': n.get('source'),
                'symbols': list(n.get('symbols') or [])}
    return None


_STORIES: dict[tuple[str, str], tuple[float, list[dict]]] = {}


def _stories(headers: dict, symbol: str, since: datetime) -> list[dict] | None:
    """The name's own Alpaca news since ``since`` (its move's reference close), newest first, as {headline, url, at,
    source, symbols}; None when the read fails (never cached: the next cycle reads again). Cached 15 min per
    (symbol, since)."""
    import time as _t
    key = (symbol, since.isoformat())
    hit = _STORIES.get(key)
    if hit and _t.time() - hit[0] < 900:
        return hit[1]
    start = since.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    try:
        items = _get(f'{DATA}/v1beta1/news?symbols={symbol}&limit=20&sort=desc&start={urllib.parse.quote(start)}', headers).get('news', [])
        stories = [{'headline': n.get('headline'), 'url': n.get('url'), 'at': n.get('created_at'), 'source': n.get('source'),
                    'symbols': n.get('symbols') or []} for n in items if isinstance(n, dict)]
    except Exception:
        return None
    if len(_STORIES) > 500:
        _STORIES.clear()
    _STORIES[key] = (_t.time(), stories)
    return stories


# ------------------------------------------------------------------ the macro calendar (critique round 1, rank 7)
# Release times come from the official schedules (``lab.calendars.events.release_schedule``, lab/calendars/release_calendar.json): BLS,
# BEA and Fed releases at their published New York times, the DOL's weekly claims at 08:30. A Kalshi macro event only adds
# what its market prices (``central``) to the release it settles on; its close is never served as the release time. A
# Kalshi event with no release in the table (a later year, a series the table does not list) keeps its own row, marked
# ``time_basis: 'market close'``.
CALENDAR_FIELDS = ('at', 'label', 'importance', 'time_basis', 'release', 'release_key', 'reference', 'source', 'source_url',
                   'retrieved', 'series', 'event', 'title', 'central', 'central_basis', 'central_p', 'central_value', 'odds',
                   'polymarket', 'markets', 'estimates', 'kind', 'ipo')
TIME_BASES = ('official schedule', 'market close', 'expected listing day')
CALENDAR_KINDS = ('macro', 'ipo')  # 'ipo': a large deal from lab.calendars.ipos (``ipo`` holds it), else None
CALENDAR_ROWS = 12
KALSHI_MATCH = timedelta(days=3)  # a Kalshi event settles on the release of its series nearest its close, within this
_CALENDAR: dict = {}


CENTRAL_BASES = ('coin-flip strike', 'most likely outcome')


def central_market(markets: list[dict], price) -> tuple[dict | None, str | None, float | None]:
    """The market that stands for an event's central estimate, its basis (``CENTRAL_BASES``) and its price: on a strike
    ladder ("above X" markets, any ``floor_strike``) the strike priced nearest a coin flip, the ladder's median; on a
    categorical event (no strike: the Fed decision's hold / cut / hike) the most likely outcome, because the outcome
    nearest a coin flip there is only the least decided one (a 92% hold and an 8% hike are equally far from one half,
    and on 2026-10-23 that tie read "Hike 25bps" for a meeting priced to hold). ``(None, None, None)`` with no priced
    market."""
    priced = [(p, m) for m in markets if (p := price(m)) is not None]
    if not priced:
        return None, None, None
    if any(m.get('floor_strike') is not None for _, m in priced):
        p, m = min(priced, key=lambda x: abs(x[0] - 0.5))
        return m, 'coin-flip strike', p
    p, m = max(priced, key=lambda x: x[0])
    return m, 'most likely outcome', p


def central_detail(row: dict | None) -> str | None:
    """What Kalshi prices for a calendar row, in words: "Kalshi's central estimate: Above 0.3%" on a strike ladder,
    "Kalshi's most likely outcome: Fed maintains rate (92%)" on a categorical event; None when no market prices it."""
    if not isinstance(row, dict) or not row.get('central'):
        return None
    if row.get('central_basis') == 'most likely outcome':
        p = row.get('central_p')
        return f"Kalshi's most likely outcome: {row['central']}" + (f' ({p:.0%})' if isinstance(p, (int, float)) else '')
    return f"Kalshi's central estimate: {row['central']}"


def _kalshi_macro() -> list[dict]:
    """Kalshi's open macro events (``MACRO_SERIES``, two per series) with their close (``close_at``: the markets'
    expected expiration, else close time) and the market that stands for its central estimate (``central_market``:
    ``central``, ``central_basis``, ``central_p``), its median read off the "above X" ladder (``central_value``, ``lab.macro.releases.median``) and each strike's
    price (``odds``: {outcome, strike, p, bid, ask, as_of}, p the mid). Cached for an hour; a series that fails to load
    keeps its previous entries."""
    import time as _t
    if _CALENDAR.get('at') and _t.time() - _CALENDAR['at'] < 3600:
        return [dict(e) for e in _CALENDAR['rows']]
    from lab.macro.releases import ladder, median, mid
    from lab.scanners.engine import KALSHI, _get as _kget

    def kget(url):
        _t.sleep(0.2)  # stay well inside Kalshi's public rate limit
        return _kget(url)
    previous: dict[str, list[dict]] = {}
    for e in _CALENDAR.get('rows', []):
        previous.setdefault(e['series'], []).append(e)
    out = []
    for series, label in MACRO_SERIES.items():
        try:
            events = kget(f'{KALSHI}/events?series_ticker={series}&status=open&limit=3').get('events', [])
            for ev in events[:2]:
                markets = kget(f"{KALSHI}/markets?event_ticker={ev['event_ticker']}&limit=100").get('markets', [])
                if not markets:
                    continue
                times = [m.get('expected_expiration_time') or m.get('close_time') for m in markets]
                when = min((t for t in times if t), default=None)
                central, basis, central_p = central_market(markets, mid)
                as_of = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                odds = [{'outcome': m.get('yes_sub_title') or m.get('subtitle'), 'strike': m.get('floor_strike'),
                         'p': mid(m), 'bid': float(m.get('yes_bid_dollars') or 0), 'ask': float(m.get('yes_ask_dollars') or 0),
                         'as_of': as_of} for m in sorted(markets, key=lambda m: (m.get('floor_strike') is None, m.get('floor_strike') or 0))]
                out.append({'series': series, 'label': label, 'event': ev['event_ticker'], 'title': ev.get('title'), 'close_at': when,
                            'central': (central.get('yes_sub_title') or central.get('subtitle')) if central else None,
                            'central_basis': basis, 'central_p': central_p,
                            'central_value': median(ladder(markets, mid)), 'odds': odds, 'markets': len(markets)})
        except Exception:
            out.extend(previous.get(series, []))
            continue
    rows = [e for e in out if e.get('close_at')]
    _CALENDAR.update(at=_t.time(), rows=rows)
    return [dict(e) for e in rows]


def merge_calendar(releases: list[dict], kalshi: list[dict], now: datetime) -> list[dict]:
    """The next ``CALENDAR_ROWS`` catalysts after ``now``, by time: every official release (``releases``, from
    ``lab.calendars.events.release_schedule``) at its published time, ``time_basis: 'official schedule'``, with the Kalshi
    events of its series (``kalshi``, from ``_kalshi_macro``) that settle on it as ``estimates`` (the first series the
    release lists, e.g. payrolls before the unemployment rate, gives ``central``, ``event``, ``title`` and ``markets``);
    then each Kalshi event that settles on no listed release, at its market close, ``time_basis: 'market close'``.
    Fields: ``CALENDAR_FIELDS``."""
    cutoff = now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    stamp = lambda v: _stamp(v) if isinstance(v, str) else None
    by_series: dict[str, list[dict]] = {}
    for r in releases:
        for s in r.get('kalshi_series') or []:
            by_series.setdefault(s, []).append(r)
    matched: dict[tuple[str, str], list[dict]] = {}
    rows = []
    for k in kalshi:
        close = stamp(k.get('close_at'))
        if close is None:
            continue
        near = [(abs(stamp(r['at']) - close), r['at'], r) for r in by_series.get(k.get('series'), [])]
        near = [x for x in near if x[0] <= KALSHI_MATCH]
        estimate = {'series': k.get('series'), 'label': k.get('label'), 'event': k.get('event'), 'title': k.get('title'),
                    'central': k.get('central'), 'central_basis': k.get('central_basis'), 'central_p': k.get('central_p'),
                    'central_value': k.get('central_value'), 'odds': k.get('odds') or [],
                    'polymarket': k.get('polymarket'), 'markets': k.get('markets'),
                    'close_at': close.strftime('%Y-%m-%dT%H:%M:%SZ')}
        if near:
            r = min(near, key=lambda x: (x[0], x[1]))[2]
            matched.setdefault((r['key'], r['at']), []).append(estimate)
            continue
        family = next(iter(by_series.get(k.get('series')) or []), None)
        rows.append({'at': estimate['close_at'], 'label': k.get('label'), 'importance': (family or {}).get('importance', 1),
                     'time_basis': 'market close', 'release': None, 'release_key': None, 'reference': None, 'source': 'Kalshi',
                     'source_url': None, 'retrieved': None, 'series': k.get('series'), 'event': k.get('event'),
                     'title': k.get('title'), 'central': k.get('central'), 'central_basis': k.get('central_basis'),
                     'central_p': k.get('central_p'), 'central_value': estimate['central_value'], 'odds': estimate['odds'], 'polymarket': estimate['polymarket'], 'markets': k.get('markets'),
                     'estimates': [estimate], 'kind': 'macro', 'ipo': None})
    for r in releases:
        order = r.get('kalshi_series') or []
        estimates = sorted(matched.get((r['key'], r['at']), []), key=lambda e: (order.index(e['series']), e['close_at']))
        first = estimates[0] if estimates else {}
        rows.append({'at': r['at'], 'label': r['label'], 'importance': r['importance'], 'time_basis': 'official schedule',
                     'release': r['release'], 'release_key': r['key'], 'reference': r.get('reference'), 'source': r['agency'],
                     'source_url': r['source_url'], 'retrieved': r['retrieved'], 'series': first.get('series'),
                     'event': first.get('event'), 'title': first.get('title'), 'central': first.get('central'),
                     'central_basis': first.get('central_basis'), 'central_p': first.get('central_p'),
                     'central_value': first.get('central_value'), 'odds': first.get('odds') or [],
                     'polymarket': first.get('polymarket'), 'markets': first.get('markets'), 'estimates': estimates,
                     'kind': 'macro', 'ipo': None})
    rows = sorted((e for e in rows if e['at'] >= cutoff), key=lambda e: (e['at'], -e['importance'], e['label']))
    return rows[:CALENDAR_ROWS]


def calendar(now: datetime) -> list[dict]:
    """Upcoming macro releases and Fed meetings at their official times (``merge_calendar``), with what Kalshi's
    markets price for them and, in the served process, Polymarket's (``polymarket``, ``lab.predmarkets.polymacro.attach``). Without the release table (unreadable) every row is Kalshi's, marked 'market close';
    ``release_table`` says when that is so. In the served process each open event's central is also kept for
    ``lab.macro.releases`` (the consensus a release is later scored against). Large IPOs (``lab.calendars.ipos``, at least
    ``MIN_DEAL_USD``) join as ``kind: 'ipo'`` rows through their listing day, ``time_basis: 'expected listing day'``;
    ``ipo_calendar`` serves that read's status."""
    from lab.calendars import events as calendars
    try:
        releases = calendars.release_schedule()
    except Exception:
        releases = []
    rows = merge_calendar(releases, _kalshi_macro(), now)
    from lab.predmarkets import polymacro
    from lab.macro import releases as recent_releases
    if polymacro.enabled():  # the same release's odds on Polymarket, beside Kalshi's
        polymacro.attach(rows, now)
    if recent_releases.enabled():  # the served process keeps each open event's central, for /api/releases's consensus
        recent_releases.remember(rows, now)
    from lab.calendars import ipos
    try:  # after the macro steps (they read macro rows only); a failure here costs the IPO rows, never the macro ones
        deals = ipos.calendar_rows(ipos.read(now), CALENDAR_FIELDS)
    except Exception:  # noqa: BLE001 - ``ipo_calendar`` serves the read's own status beside the calendar
        deals = []
    if deals:
        rows = sorted(rows + deals, key=lambda e: (e['at'], -e['importance'], e['label']))[:CALENDAR_ROWS]
    return rows


RELEASE_TABLE_FIELDS = ('status', 'covered_through', 'days_left', 'retrieved', 'error')
RELEASE_TABLE_STATUSES = ('ok', 'expired', 'unreadable')


def release_table(now: datetime) -> dict:
    """Whether ``calendar`` has official release times (served beside it as ``release_table``): {status,
    covered_through, days_left, retrieved, error}. 'ok' through the table's ``covered_through`` (New York date;
    ``days_left`` counts down to it), 'expired' after it, when every catalyst is a Kalshi market close until the table is
    refreshed, and 'unreadable' when it cannot be read (``error``: the exception's type), when the same is true now."""
    from lab.calendars import events as calendars
    try:
        cover = calendars.release_coverage()
        through = date.fromisoformat(cover['covered_through'])
    except Exception as e:
        return {'status': 'unreadable', 'covered_through': None, 'days_left': None, 'retrieved': None,
                'error': type(e).__name__}
    left = (through - now.astimezone(NY).date()).days
    return {'status': 'ok' if left >= 0 else 'expired', 'covered_through': through.isoformat(), 'days_left': left,
            'retrieved': cover.get('retrieved'), 'error': None}
