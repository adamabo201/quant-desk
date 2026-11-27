"""Measured accuracy, Hyperliquid perps, venue agreement and candidate order in lab.scanners.tokenized. No network."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.scanners import tokenized

STUDY = {'gap_accuracy': {'window': ['2025-10-14', '2026-07-31'], 'samples': 3760, 'names': 24, 'correlation': 0.887,
                          'hit_rate_pct': 80.9, 'mae_bp': 75.1,
                          'tiers': {'under_15bp': {'samples': 397, 'hit_rate_pct': 50.9},
                                    '15_to_40bp': {'samples': 633, 'hit_rate_pct': 67.3},
                                    'over_40bp': {'samples': 2730, 'hit_rate_pct': 88.4}}}}
NOW = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)          # Wednesday pre-market; reference 2026-10-20
REF_MS = int(tokenized.session_close_utc(tokenized.reference_session_date(NOW)).timestamp() * 1000)


def study_file(tmp: str, body=STUDY) -> Path:
    path = Path(tmp) / 'overnight_perp_lead.json'
    path.write_text(json.dumps(body), encoding='utf-8')
    return path


def hl_payload(prices: dict[str, float]) -> list:
    return [{'universe': [{'name': n} for n in prices]},
            [{'midPx': str(p), 'markPx': str(p), 'impactPxs': [str(p - 0.1), str(p + 0.1)], 'dayNtlVlm': '1e6'}
             for p in prices.values()]]


def fake_venues(hl: dict[str, float], hl_ref: dict[str, float], bybit: dict[str, float] | None = None):
    """A ``get(url, body=None)`` serving Hyperliquid tickers and reference candles, Bybit spot, an empty OKX."""
    def get(url, body=None):
        if url == tokenized.HL_INFO_URL and body['type'] == 'metaAndAssetCtxs':
            return hl_payload(hl)
        if url == tokenized.HL_INFO_URL and body['type'] == 'candleSnapshot':
            coin = body['req']['coin']
            return [{'t': REF_MS, 'o': str(hl_ref[coin])}] if coin in hl_ref else []
        if url == tokenized.BYBIT_SPOT_URL:
            return {'result': {'list': [{'symbol': s, 'lastPrice': str(p)} for s, p in (bybit or {}).items()]}}
        return {'data': []}
    return get


class MeasuredAccuracy(unittest.TestCase):
    def test_reads_the_study_tiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            acc = tokenized.measured_accuracy(study_file(tmp))
        self.assertTrue(acc['measured'])
        self.assertEqual(acc['overall_hit_rate_pct'], 80.9)
        self.assertEqual(tokenized.tier_hit_rate(10.0, acc), 50.9)
        self.assertEqual(tokenized.tier_hit_rate(-20.0, acc), 67.3)
        self.assertEqual(tokenized.tier_hit_rate(250.0, acc), 88.4)

    def test_no_study_file_is_unmeasured_never_a_made_up_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            acc = tokenized.measured_accuracy(Path(tmp) / 'missing.json')
        self.assertFalse(acc['measured'])
        self.assertIsNone(tokenized.tier_hit_rate(250.0, acc))
        gaps = tokenized.compute_overnight_gaps({'SPY': {'price': 585.0, 'venue': 'bybit'}}, {'SPY': 580.0},
                                                accuracy=acc)
        self.assertIsNone(gaps['symbols']['SPY']['expected_hit_rate_pct'])
        self.assertIn('unmeasured', tokenized._hit_phrase(acc))


class Venues(unittest.TestCase):
    def test_a_crypto_coin_sharing_the_ticker_is_never_read_as_the_stock(self):
        # A bare NVDAUSDT is a coin, not NVIDIA: on develop its price read as a -99% NVDA gap.
        get = fake_venues({}, {}, bybit={'NVDAUSDT': 0.75, 'TSLAXUSDT': 404.0})
        quotes = tokenized.fetch_tokenized_prices(('NVDA', 'TSLA'), venue='bybit', get=get)
        self.assertNotIn('NVDA', quotes)
        self.assertEqual(quotes['TSLA']['token_symbol'], 'TSLAXUSDT')

    def test_an_index_perp_gaps_against_itself_and_implies_an_etf_price(self):
        # xyz:SP500 quotes the index (~6800), SPY trades near 680: the gap is the perp against its reference mark.
        get = fake_venues({'xyz:SP500': 6834.0}, {'xyz:SP500': 6800.0}, bybit={'SPYXUSDT': 683.5})
        sig = tokenized.gap_signals(symbols=('SPY',), venue='all', now=NOW, get=get,
                                    prev_closes={'SPY': 680.0})
        spy = sig['symbols']['SPY']
        self.assertEqual(spy['overnight_gap_bp'], 50.0)
        self.assertAlmostEqual(spy['tokenized_price'], 683.4)
        self.assertEqual(spy['venue_mark'], 6834.0)
        self.assertEqual(sig['execution_candidates'][0]['mark_price'], 683.4)   # orders are sized on the ETF price

    def test_a_perp_with_no_reference_mark_has_no_gap_and_says_why(self):
        get = fake_venues({'xyz:NVDA': 170.0}, {})
        sig = tokenized.gap_signals(symbols=('NVDA',), venue='hyperliquid', now=NOW, get=get,
                                    prev_closes={'NVDA': 166.0})
        self.assertEqual(sig['symbols'], {})
        self.assertIn('no_reference_mark', sig['reference_skipped']['NVDA'])

    def test_all_venues_prefer_hyperliquid_and_flag_a_disputed_name(self):
        get = fake_venues({'xyz:NVDA': 102.0, 'xyz:TSLA': 101.0}, {'xyz:NVDA': 100.0, 'xyz:TSLA': 100.0},
                          bybit={'NVDAXUSDT': 102.1, 'TSLAXUSDT': 98.0})
        sig = tokenized.gap_signals(symbols=('NVDA', 'TSLA'), venue='all', now=NOW, get=get,
                                    prev_closes={'NVDA': 100.0, 'TSLA': 100.0})
        nvda, tsla = sig['symbols']['NVDA'], sig['symbols']['TSLA']
        self.assertEqual((nvda['venue'], nvda['overnight_gap_bp']), ('hyperliquid', 200.0))
        self.assertEqual(nvda['venue_gaps_bp'], {'hyperliquid': 200.0, 'bybit': 210.0})
        self.assertFalse(nvda['disputed'])
        self.assertEqual(tsla['venue_spread_bp'], 300.0)                          # +100 bp vs -200 bp
        self.assertTrue(tsla['disputed'])
        self.assertEqual([c['symbol'] for c in sig['execution_candidates']], ['NVDA'])


class Corroboration(unittest.TestCase):
    def test_a_single_venue_gap_is_shown_but_never_sized(self):
        # Risk review of #2502: a bad -70% mark on the only venue would have been a short sized at 3.3x the cap
        # (the implied price is 0.3x the close).
        get = fake_venues({'xyz:BABA': 30.0}, {'xyz:BABA': 100.0})
        sig = tokenized.gap_signals(symbols=('BABA',), venue='all', now=NOW, get=get, prev_closes={'BABA': 100.0})
        baba = sig['symbols']['BABA']
        self.assertEqual(baba['overnight_gap_bp'], -7000.0)
        self.assertFalse(baba['corroborated'])
        self.assertEqual(sig['execution_candidates'], [])

    def test_two_agreeing_venues_corroborate(self):
        get = fake_venues({'xyz:BABA': 98.0}, {'xyz:BABA': 100.0}, bybit={'BABAXUSDT': 97.9})
        sig = tokenized.gap_signals(symbols=('BABA',), venue='all', now=NOW, get=get, prev_closes={'BABA': 100.0})
        self.assertTrue(sig['symbols']['BABA']['corroborated'])
        self.assertEqual([c['symbol'] for c in sig['execution_candidates']], ['BABA'])


class Candidates(unittest.TestCase):
    def test_largest_gap_first_and_never_a_disputed_mark(self):
        signals = {'symbols': {
            'SPY': {'tokenized_price': 585.0, 'overnight_gap_bp': 60.0, 'corroborated': True},
            'TSLA': {'tokenized_price': 210.0, 'overnight_gap_bp': -180.0, 'corroborated': True},
            'NVDA': {'tokenized_price': 140.0, 'overnight_gap_bp': 120.0, 'corroborated': True},
            'AMD': {'tokenized_price': 500.0, 'overnight_gap_bp': 400.0, 'disputed': True, 'corroborated': False},
            'BABA': {'tokenized_price': 90.0, 'overnight_gap_bp': 300.0, 'corroborated': False},   # one venue only
        }}
        orders = tokenized.plan_overnight_orders(signals)
        self.assertEqual([o['symbol'] for o in orders], ['TSLA', 'NVDA', 'SPY'])
        self.assertEqual(orders[0]['side'], 'sell')
        self.assertNotIn('% hit', orders[0]['rationale'])   # no expected_hit_rate_pct: no rate is claimed


class PreOpen(unittest.TestCase):
    """#2353: at the 10:00 open session the gap is read from the minute before the 09:30 bell."""
    SESSION = datetime(2026, 10, 21, 14, 0, tzinfo=timezone.utc)   # 10:00 New York (EDT)
    MINUTE_MS = int(datetime(2026, 10, 21, 13, 29, tzinfo=timezone.utc).timestamp() * 1000)

    def fake(self, minute_closes: dict[str, float]):
        def get(url, body=None):
            if url == tokenized.HL_INFO_URL and body['type'] == 'metaAndAssetCtxs':
                return hl_payload({'xyz:NVDA': 999.0})                 # the live mark: never used pre-open
            if url == tokenized.HL_INFO_URL and body['req']['interval'] == '1h':
                return [{'t': REF_MS, 'o': '100'}]
            if url == tokenized.HL_INFO_URL:
                ms = body['req']['startTime']
                return [{'t': ms, 'c': str(minute_closes['hyperliquid'])}] if ms == self.MINUTE_MS else []
            if url == tokenized.BYBIT_SPOT_URL:
                return {'result': {'list': [{'symbol': 'NVDAXUSDT', 'lastPrice': '999'}]}}
            if url.startswith(tokenized.BYBIT_KLINE_URL):
                return {'result': {'list': [[str(self.MINUTE_MS), '0', '0', '0', str(minute_closes['bybit'])]]}}
            return {'data': []}
        return get

    def test_the_marks_are_the_pre_bell_minute_not_the_live_quote(self):
        sig = tokenized.gap_signals(symbols=('NVDA',), now=self.SESSION, get=self.fake({'hyperliquid': 102.0, 'bybit': 102.1}),
                                    prev_closes={'NVDA': 100.0}, pre_open=True)
        nvda = sig['symbols']['NVDA']
        self.assertEqual(nvda['venue_gaps_bp'], {'hyperliquid': 200.0, 'bybit': 210.0})
        self.assertEqual(sig['signal_at'], '2026-10-21T13:29:00Z')
        self.assertEqual(sig['ref_session_date'], '2026-10-20')
        self.assertEqual([c['symbol'] for c in sig['execution_candidates']], ['NVDA'])

    def test_a_late_or_early_session_gets_no_candidate(self):
        for now in (datetime(2026, 10, 21, 14, 45, tzinfo=timezone.utc),      # 10:45: 75 minutes after the bell
                    datetime(2026, 10, 21, 13, 15, tzinfo=timezone.utc)):     # 09:15: before the bell
            sig = tokenized.gap_signals(symbols=('NVDA',), now=now, get=self.fake({'hyperliquid': 102.0, 'bybit': 102.1}),
                                        prev_closes={'NVDA': 100.0}, pre_open=True)
            self.assertEqual(sig['execution_candidates'], [], now)
            self.assertEqual(sig['candidates_withheld'], tokenized.STALE_PRE_OPEN)

    def test_without_pre_open_the_open_session_still_withholds(self):
        sig = tokenized.gap_signals(symbols=('NVDA',), now=self.SESSION, get=self.fake({'hyperliquid': 102.0, 'bybit': 102.1}),
                                    prev_closes={'NVDA': 100.0})
        self.assertEqual(sig['candidates_withheld'], tokenized.REGULAR_HOURS)


if __name__ == '__main__':
    unittest.main()
