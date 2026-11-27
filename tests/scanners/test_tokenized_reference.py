"""#2400: the tokenized gap is against the close of the last completed regular session, date-checked.

The two 2026-11-12 failures: the pre-market run compared NVDA's mark with the 11-10 close (the cache was one session
stale) and the 10:00 ET run with the in-progress 11-12 bar (148.955), turning a -646 bp gap into +901 bp.
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

import pandas as pd

from lab.scanners import tokenized

CLOSES = {'2026-11-09': 170.10, '2026-11-10': 168.89, '2026-11-11': 173.73, '2026-11-12': 148.955}


def frame(through: str) -> pd.DataFrame:
    days = [d for d in CLOSES if d <= through]
    return pd.DataFrame({'close': [CLOSES[d] for d in days]}, index=pd.DatetimeIndex(days, name='date'))


def tokens(bid: str, ask: str):
    """The same NVDA token quote on Bybit and OKX (two agreeing venues make a candidate); Hyperliquid quotes nothing."""
    def get(url, body=None):
        if url == tokenized.BYBIT_SPOT_URL:
            return {'result': {'list': [{'symbol': 'NVDAXUSDT', 'bid1Price': bid, 'ask1Price': ask, 'lastPrice': bid}]}}
        if url == tokenized.OKX_SPOT_URL:
            return {'data': [{'instId': 'XNVDA-USDT', 'bidPx': bid, 'askPx': ask, 'last': bid}]}
        return []
    return get


class Loader:
    """``(frame, fetched_at)`` per call: the cached read first, the refreshed read second."""

    def __init__(self, cached, refreshed=None):
        self.cached, self.refreshed, self.calls = cached, refreshed or cached, []

    def __call__(self, symbol, refresh=False):
        self.calls.append(refresh)
        return self.refreshed if refresh else self.cached


PRE_MARKET = datetime(2026, 11, 12, 9, 25, tzinfo=timezone.utc)   # 04:25 New York
OPEN_SESSION = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)  # 10:00 New York, the sleeve's session


def signals(now, load, bid='162.50', ask='162.53'):
    return tokenized.gap_signals(symbols=('NVDA',), venue='all', now=now, get=tokens(bid, ask), bars=load)


class TokenizedReferenceCloseTest(unittest.TestCase):
    def test_pre_market_reads_the_last_completed_close_not_one_session_older(self):
        stale = (frame('2026-11-10'), datetime(2026, 11, 11, 14, 0, tzinfo=timezone.utc))
        fresh = (frame('2026-11-11'), PRE_MARKET)
        load = Loader(stale, fresh)
        sig = signals(PRE_MARKET, load)
        self.assertEqual(sig['ref_session_date'], '2026-11-11')
        nvda = sig['symbols']['NVDA']
        self.assertEqual(nvda['prev_close'], 173.73)  # develop used 168.89 (the 11-10 close): -377.5 bp
        self.assertEqual(nvda['prev_close_date'], '2026-11-11')
        self.assertEqual(nvda['overnight_gap_bp'], -645.5)
        self.assertEqual(load.calls, [False, True])  # the stale cache was re-fetched once
        self.assertEqual([(c['symbol'], c['side']) for c in sig['execution_candidates']], [('NVDA', 'sell')])

    def test_a_close_that_stays_stale_gives_no_gap_and_no_candidate_with_a_reason(self):
        stale = (frame('2026-11-10'), datetime(2026, 11, 11, 14, 0, tzinfo=timezone.utc))
        sig = signals(PRE_MARKET, Loader(stale))
        self.assertNotIn('NVDA', sig['symbols'])
        self.assertEqual(sig['execution_candidates'], [])
        self.assertTrue(sig['reference_skipped']['NVDA'].startswith('stale_reference'), sig['reference_skipped'])

    def test_the_in_progress_bar_is_never_the_reference_and_regular_hours_give_no_candidate(self):
        load = Loader((frame('2026-11-12'), OPEN_SESSION))  # the cache holds today's partial bar, 148.955
        sig = signals(OPEN_SESSION, load, bid='162.29', ask='162.47')
        self.assertFalse(sig['is_overnight'])
        nvda = sig['symbols']['NVDA']
        self.assertEqual(nvda['prev_close'], 173.73)  # develop used 148.955: +901 bp
        self.assertEqual(nvda['overnight_gap_bp'], -653.3)
        self.assertEqual(sig['execution_candidates'], [])
        self.assertTrue(sig['candidates_withheld'].startswith('regular_hours'))

    def test_a_reference_bar_fetched_before_its_close_settled_is_re_fetched(self):
        partial = (frame('2026-11-11'), datetime(2026, 11, 11, 20, 5, tzinfo=timezone.utc))  # 15:05 New York
        settled = (frame('2026-11-11'), PRE_MARKET)
        load = Loader(partial, settled)
        self.assertEqual(tokenized.reference_close('NVDA', date(2026, 11, 11), load), (173.73, None))
        self.assertEqual(load.calls, [False, True])
        close, reason = tokenized.reference_close('NVDA', date(2026, 11, 11), Loader(partial))
        self.assertIsNone(close)
        self.assertTrue(reason.startswith('reference_not_final'), reason)

    def test_a_failed_load_is_a_labelled_skip(self):
        def boom(symbol, refresh=False):
            raise OSError('offline')
        sig = signals(PRE_MARKET, boom)
        self.assertEqual(sig['symbols'], {})
        self.assertEqual(sig['reference_skipped'], {'NVDA': 'load_failed: OSError'})

    def test_a_candidate_claims_no_stop(self):
        load = Loader((frame('2026-11-11'), PRE_MARKET))
        (cand,) = signals(PRE_MARKET, load)['execution_candidates']
        for field in ('stop_loss_price', 'take_profit_price'):
            self.assertNotIn(field, cand)
        self.assertEqual(cand['order_type'], 'market')
        self.assertEqual(cand['protection'], tokenized.NO_STOP)


if __name__ == '__main__':
    unittest.main()
