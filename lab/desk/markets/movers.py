"""The cross-asset movers board (``/api/markets/movers``): equities, sectors, rates, FX, commodities and crypto, each
with its last close, the day's change and that change as a z-score against its own last ``VOL_WINDOW`` daily returns,
sorted by the size of the z-score. From the desk's own daily bars (``lab.data.loaders.bars``: Alpaca SIP for US listings,
Binance/Alpaca for crypto; tier 1), so no new provider. FX and commodities are read through their ETFs (labelled
``proxy``). Each row carries its bar's date (``as_of``); a symbol whose bars fail is listed under ``errors``.
"""
from __future__ import annotations

from datetime import datetime, timezone

from lab.desk.markets import stats

VOL_WINDOW = 20
UNIVERSE = (  # (symbol, name, class, proxy for)
    ('SPY', 'S&P 500', 'equities', None), ('QQQ', 'Nasdaq 100', 'equities', None),
    ('IWM', 'Russell 2000', 'equities', None), ('DIA', 'Dow 30', 'equities', None),
    ('EFA', 'Developed ex-US', 'equities', None), ('EEM', 'Emerging markets', 'equities', None),
    ('XLK', 'Tech', 'sectors', None), ('XLF', 'Financials', 'sectors', None), ('XLE', 'Energy', 'sectors', None),
    ('XLV', 'Health care', 'sectors', None), ('XLI', 'Industrials', 'sectors', None),
    ('XLY', 'Discretionary', 'sectors', None), ('XLP', 'Staples', 'sectors', None),
    ('XLU', 'Utilities', 'sectors', None),
    ('SHY', '1-3y Treasuries', 'rates', None), ('IEF', '7-10y Treasuries', 'rates', None),
    ('TLT', '20y+ Treasuries', 'rates', None), ('HYG', 'High yield', 'rates', None),
    ('UUP', 'US dollar', 'fx', 'DXY'), ('FXE', 'Euro', 'fx', 'EURUSD'), ('FXY', 'Yen', 'fx', 'JPYUSD'),
    ('GLD', 'Gold', 'commodities', 'gold'), ('SLV', 'Silver', 'commodities', 'silver'),
    ('USO', 'WTI crude', 'commodities', 'WTI'), ('UNG', 'Natural gas', 'commodities', 'Henry Hub'),
    ('BTC/USD', 'Bitcoin', 'crypto', None), ('ETH/USD', 'Ether', 'crypto', None), ('SOL/USD', 'Solana', 'crypto', None))
SOURCE = {'key': 'alpaca_bars', 'name': "The desk's daily bars (lab.data.bars: Alpaca SIP; crypto Binance/Alpaca)",
          'tier': 1}


def row(symbol: str, name: str, klass: str, proxy: str | None, series: stats.Series, held: frozenset) -> dict | None:
    """One mover from daily closes (oldest first); None with fewer than ``VOL_WINDOW + 2`` closes."""
    if len(series) < VOL_WINDOW + 2:
        return None
    closes = [v for _, v in series]
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]]
    today, past = rets[-1], rets[-1 - VOL_WINDOW:-1]
    sd = stats.stdev(past)
    from lab.desk.markets import base
    return {'symbol': symbol, 'name': name, 'class': klass, 'proxy_for': proxy, 'last': round(closes[-1], 6),
            'prev': round(closes[-2], 6), 'chg': round(closes[-1] - closes[-2], 6), 'chg_pct': round(100 * today, 3),
            'vol_20d_pct': None if sd is None else round(100 * sd, 3),
            'z': None if not sd else round(today / sd, 2),
            'chg_7d_pct': round(100 * (closes[-1] / closes[-6] - 1), 3) if closes[-6] else None, 'as_of': series[-1][0],
            'held': symbol.upper() in held or base(symbol) in held, 'spark': stats.spark(series, 30)}


def compute(closes: dict[str, stats.Series], errors: dict, held: frozenset = frozenset()) -> dict:
    rows = []
    for sym, name, klass, proxy in UNIVERSE:
        r = row(sym, name, klass, proxy, closes.get(sym) or [], held)
        if r:
            rows.append(r)
        elif sym not in errors:
            errors[sym] = 'too little history'
    rows.sort(key=lambda r: -(abs(r['z']) if r['z'] is not None else -1))
    dated = [r['as_of'] for r in rows]
    return {'as_of': max(dated) if dated else None, 'rows': rows, 'errors': errors, 'source': SOURCE,
            'method': f'z = the last daily return / the standard deviation of the {VOL_WINDOW} before it',
            'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}


def build(held: frozenset = frozenset(), close=None) -> dict:
    if close is None:
        from lab.data import loaders as data

        def close(sym):
            return stats.from_pandas(data.bars(sym)['close'])
    closes, errors = {}, {}
    for sym, *_ in UNIVERSE:
        try:
            closes[sym] = close(sym)[-(VOL_WINDOW + 40):]
        except Exception as e:  # noqa: BLE001
            errors[sym] = f'{type(e).__name__}: {str(e)[:100]}'
    if not closes:
        raise RuntimeError('no bars for any mover')
    return compute(closes, errors, held)
