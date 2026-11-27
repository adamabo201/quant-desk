"""The readings registry: one canonical id per market reading, and the provenance every reading carries (#1648 A5).

The Markets boards read the same quantities through two pipelines (``lab/desk/markets/drivers.py``, the percentile
board, and ``lab/desk/sentiment.py``, the mood). Each keeps its own legacy key (``funding_btc`` / ``btc_funding``); this
module is the one place that maps both to a canonical id and builds the fields a reader needs to trust a number.
It changes labels and structure only: no value, rank, threshold or weight is computed here.

Canonical ids: ``vix.level``, ``vix.term``, ``putcall.equity``, ``funding.btc``, ``funding.eth``, ``oi.btc``,
``dominance.btc``, ``breadth.50d``, ``breadth.200d``, ``credit.hy_oas``, ``usd.broad``, plus the regime inputs
``credit.hyg_ief``, ``breadth.rsp_spy``, ``crypto.trend20d``, ``oi.btc_all`` and ``liquidations.btc``.

Every reading carries (additive fields; the legacy ones stay):
  ``id``            the canonical id, unique within one payload
  ``source_info``   ``{key, name, tier, url}`` of the source that really served it (funding is OKX's when the
                    Binance host refuses: ``series.attrs['source']``, ``lab.data.loaders.funding``)
  ``as_of``         the observation date or time (None only when ``state`` is ``missing``)
  ``state``         ``ok`` | ``stale`` | ``missing`` | ``fallback`` (served by a stand-in source)
  ``fallback_for``  why the stand-in served (the primary's failure), else None
  ``served_from``   ``live`` (fetched in the request path) | ``cache`` (the desk's parquet cache) | ``snapshot``
                    (a committed snapshot, never fresh)
"""
from __future__ import annotations

from datetime import date, datetime, timezone

# legacy key -> canonical id, per pipeline
DRIVER_IDS = {
    'vix': 'vix.level', 'vix_term': 'vix.term', 'putcall': 'putcall.equity',
    'breadth_50d': 'breadth.50d', 'breadth_200d': 'breadth.200d', 'hy_oas': 'credit.hy_oas', 'usd': 'usd.broad',
    'funding_btc': 'funding.btc', 'funding_eth': 'funding.eth', 'oi_btc': 'oi.btc', 'btc_dominance': 'dominance.btc',
}
SENTIMENT_IDS = {
    'vix': 'vix.level', 'vix_term': 'vix.term', 'putcall': 'putcall.equity',
    'credit': 'credit.hyg_ief', 'breadth': 'breadth.rsp_spy', 'crypto': 'crypto.trend20d',
    'btc_funding': 'funding.btc', 'eth_funding': 'funding.eth',
    'btc_oi': 'oi.btc_all', 'btc_liquidations': 'liquidations.btc',
}

URLS = {
    'cboe_vix': 'https://www.cboe.com/tradable_products/vix/vix_historical_data/',
    'cboe_putcall': 'https://www.cboe.com/us/options/market_statistics/daily/',
    'binance_funding': 'https://fapi.binance.com/fapi/v1/fundingRate',
    'okx_funding': 'https://www.okx.com/api/v5/public/funding-rate-history',
    'okx_oi': 'https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume',
    'coingecko': 'https://api.coingecko.com/api/v3/global',
    'fred_hy_oas': 'https://fred.stlouisfed.org/series/BAMLH0A0HYM2',
    'fred_dollar': 'https://fred.stlouisfed.org/series/DTWEXBGS',
    'fred_h15': 'https://fred.stlouisfed.org/release?rid=18',
    'coinglass': 'https://www.coinglass.com/',
    'coinalyze': 'https://coinalyze.net/',
}
STALE_DAYS = {'stocks': 5, 'crypto': 3}


def source_ref(key: str) -> dict:
    """``{key, name, tier, url}`` for a ``lab.desk.sentiment.SOURCES`` key (url None where there is no public page)."""
    from lab.desk.sentiment import SOURCES
    s = SOURCES.get(key, {})
    return {'key': key, 'name': s.get('name', key), 'tier': s.get('tier'), 'url': URLS.get(key)}


def funding_source(series) -> tuple[str, str | None]:
    """``(source key, fallback_for)`` of a ``lab.data.loaders.funding`` series from its ``attrs``: ``okx_funding`` with the
    reason when OKX stood in for a refused Binance, else ``binance_funding``. A series without attrs (an old cache,
    a test frame) reads as Binance, the only writer before #359."""
    attrs = getattr(series, 'attrs', None) or {}
    if attrs.get('source') == 'okx':
        return 'okx_funding', attrs.get('fallback_for') or 'Binance unreachable from this host'
    return 'binance_funding', None


def age_days(as_of, today: date | None = None) -> int | None:
    try:
        d = date.fromisoformat(str(as_of)[:10])
    except ValueError:
        return None
    return ((today or datetime.now(timezone.utc).date()) - d).days


def state_of(as_of, market: str, have_value: bool, fallback_for: str | None = None, today: date | None = None) -> str:
    if not have_value or not as_of:
        return 'missing'
    age = age_days(as_of, today)
    if age is not None and age > STALE_DAYS.get(market, 5):
        return 'stale'
    return 'fallback' if fallback_for else 'ok'


def provenance(rid: str, source_key: str, as_of, market: str, have_value: bool, fallback_for: str | None = None,
               served_from: str = 'cache', today: date | None = None) -> dict:
    """The additive provenance fields of one reading."""
    return {'id': rid, 'source_info': source_ref(source_key), 'as_of': as_of or None,
            'state': state_of(as_of, market, have_value, fallback_for, today),
            'fallback_for': fallback_for, 'served_from': served_from}


def duplicates(rows: list[dict]) -> list[str]:
    """Canonical ids appearing more than once among ``rows`` (a payload must have none)."""
    seen, dup = set(), []
    for r in rows:
        i = r.get('id')
        if i in seen and i not in dup:
            dup.append(i)
        seen.add(i)
    return dup
