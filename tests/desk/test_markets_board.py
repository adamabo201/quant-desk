"""The Markets boards (lab/desk/markets/): curve, sentiment drivers, crypto table, movers and their cache. Recorded
fixtures (tests/fixtures/markets/) and synthetic series; no network."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import lab.desk.markets as markets
from lab.data import loaders as data
from lab.desk.markets import crypto, curve, drivers, movers, stats

FX = Path(__file__).resolve().parents[1] / 'fixtures' / 'markets'
TODAY = date(2026, 10, 30)


def fixture(name):
    return json.loads((FX / name).read_text())


def daily(values, end=TODAY, step=1):
    days = [end - timedelta(days=i * step) for i in range(len(values))][::-1]
    return [(d.isoformat(), float(v)) for d, v in zip(days, values)]


class Stats(unittest.TestCase):
    def test_percentile_is_a_mid_rank_of_the_last_value_in_its_window(self):
        self.assertEqual(stats.percentile(list(range(21)), 21), 100.0)
        self.assertEqual(stats.percentile(list(range(20, -1, -1)), 21), 0.0)
        self.assertEqual(stats.percentile([5.0] * 30, 30), 50.0)
        self.assertIsNone(stats.percentile([1.0] * 10, 10))  # too short to rank

    def test_quantile_change_thin_and_at_or_before(self):
        self.assertEqual(stats.quantile([0, 10], 0.2), 2.0)
        self.assertEqual(stats.change([1, 2, 4], 2), 3)
        self.assertIsNone(stats.change([1], 1))
        self.assertEqual(stats.thin(list(range(168)), 42)[-1], 167)
        self.assertEqual(len(stats.thin(list(range(168)), 42)), 42)
        s = [('2026-10-01', 1.0), ('2026-10-05', 2.0)]
        self.assertEqual(stats.at_or_before(s, '2026-10-04'), ('2026-10-01', 1.0))
        self.assertIsNone(stats.at_or_before(s, '2026-09-30'))

    def test_a_recorded_fred_csv_parses_through_the_desks_parser(self):
        s = stats.from_pandas(data.parse_fred_csv((FX / 'fred_DGS10_2026-10.csv').read_text()))
        self.assertEqual(s[0], ('2026-10-01', 5.24))
        self.assertTrue(all(isinstance(v, float) for _, v in s))


class Curve(unittest.TestCase):
    def test_classify_names_the_four_shapes_a_parallel_move_and_no_move(self):
        self.assertEqual(curve.classify(-14, -8)['label'], 'bull steepener')   # front fell more
        self.assertEqual(curve.classify(2, 12)['label'], 'bear steepener')     # long end rose more
        self.assertEqual(curve.classify(-2, -12)['label'], 'bull flattener')   # long end fell more
        self.assertEqual(curve.classify(12, 2)['label'], 'bear flattener')     # front rose more
        self.assertEqual(curve.classify(10, 11)['label'], 'parallel rise')
        self.assertEqual(curve.classify(-10, -9)['label'], 'parallel fall')
        self.assertEqual(curve.classify(1, 2)['label'], 'unchanged')
        self.assertIsNone(curve.classify(None, 2)['label'])

    def test_inversions_are_runs_below_zero_and_an_open_one_has_no_end(self):
        s = [('2026-01-01', 5), ('2026-01-02', -3), ('2026-01-03', -7), ('2026-01-04', 2), ('2026-01-05', -1)]
        inv = curve.inversions(s)
        self.assertEqual(inv[0], {'start': '2026-01-02', 'end': '2026-01-03', 'obs': 2, 'min_bp': -7,
                                  'min_at': '2026-01-03', 'days': 2})
        self.assertEqual((inv[1]['start'], inv[1]['end'], inv[1]['days']), ('2026-01-05', None, 1))

    def raw(self, last_day=TODAY):
        n = 800
        out = {}
        for label, sid, years in curve.TENORS:  # an upward curve that fell 10 bp in its last week, front faster
            base = 4.0 + years / 30
            drop = 0.20 if years <= 2 else 0.10
            vals = [base] * (n - 5) + [base - drop * (i + 1) / 5 for i in range(5)]
            out[sid] = daily(vals, last_day)
        out['DGS2'] = daily([4.2] * 300 + [5.2] * 300 + [4.0] * 195 + [4.0 - 0.04 * (i + 1) for i in range(5)], last_day)
        for _, sid in curve.REAL + curve.BREAKEVENS:
            out[sid] = daily([2.0] * 60, last_day)
        return out

    def test_compute_serves_the_curve_its_comparisons_spreads_inversions_and_regime(self):
        b = curve.compute(self.raw(), {'DFII30': 'TimeoutError'}, today=TODAY)
        self.assertEqual((b['as_of'], b['lag_days'], b['status']), ('2026-10-30', 0, 'ok'))
        ten = next(p for p in b['curve']['points'] if p['tenor'] == '10y')
        self.assertEqual((ten['chg_w1_bp'], ten['w1_as_of']), (-10, '2026-10-23'))
        self.assertEqual(ten['chg_y1_bp'], -10)
        self.assertEqual(len(b['curve']['points']), 11)
        s = b['spreads']['2s10s']
        self.assertTrue(s['inversions'] and s['inversions'][-1]['end'] is not None)  # 2y at 5.2% inverted the curve
        self.assertFalse(s['inverted'])
        self.assertEqual(s['series'][0][0], '2024-08-22')  # all 800 days: inside the five-year window
        cut = curve.compute({k: daily([4.0] * 2000) for k in ('DGS10', 'DGS2')}, today=TODAY)['spreads']['2s10s']
        self.assertEqual(cut['series'][0][0], '2021-10-30')  # five years of history, no more
        self.assertEqual(b['regime']['w1']['label'], 'bull steepener')
        self.assertEqual(b['errors'], {'DFII30': 'TimeoutError'})
        self.assertEqual(b['source']['tier'], 1)

    def test_an_old_print_reads_stale_and_no_ten_year_is_an_error(self):
        b = curve.compute(self.raw(TODAY - timedelta(days=9)), today=TODAY)
        self.assertEqual((b['status'], b['lag_days']), ('stale', 9))
        self.assertIn('DGS10', b['stale_series'])
        with self.assertRaises(ValueError):
            curve.compute({}, today=TODAY)

    def test_fetch_all_names_each_failed_series_and_keeps_the_rest(self):
        def fetch(sid):
            if sid == 'DGS30':
                raise TimeoutError('slow')
            return daily([4.0] * 3)
        raw, errors = curve.fetch_all(fetch)
        self.assertEqual(list(errors), ['DGS30'])
        self.assertIn('DGS10', raw)


class Drivers(unittest.TestCase):
    def test_a_driver_is_oriented_so_greed_is_high_when_the_reading_is_greedy(self):
        vix = drivers.component('vix', daily(list(range(100, 0, -1))), TODAY)  # VIX at its lowest of the window
        self.assertEqual((vix['pct_1y'], vix['greed'], vix['lean'], vix['status']), (0.0, 100.0, 'greed', 'ok'))
        self.assertEqual(vix['chg_1d'], -1)
        self.assertEqual(vix['bands']['fear_at'], vix['bands']['p80'])  # a VIX up at its 80th pct is fear
        self.assertEqual(vix['source']['tier'], 1)
        fund = drivers.component('funding_btc', daily(list(range(100))), TODAY)
        self.assertEqual((fund['greed'], fund['lean'], fund['source']['key']), (100.0, 'greed', 'binance_funding'))

    def test_missing_failed_short_and_stale_drivers_say_so(self):
        self.assertEqual(drivers.component('vix', [], TODAY)['status'], 'missing')
        failed = drivers.component('vix', [], TODAY, 'TimeoutError: x')
        self.assertEqual((failed['status'], failed['value']), ('error', None))  # a failure is never a value
        short = drivers.component('btc_dominance', daily([59.0] * 10), TODAY)
        self.assertEqual((short['status'], short['pct_1y'], short['greed']), ('ok', None, None))
        old = drivers.component('vix', daily([20.0] * 100, TODAY - timedelta(days=10)), TODAY)
        self.assertEqual(old['status'], 'stale')

    def test_the_composite_averages_ok_components_only_and_lists_the_rest(self):
        rows = [drivers.component('vix', daily(list(range(100, 0, -1))), TODAY),                   # greed 100
                drivers.component('putcall', daily(list(range(100))), TODAY),                      # greed 0
                drivers.component('hy_oas', daily([3.0] * 100, TODAY - timedelta(days=20)), TODAY),  # stale
                drivers.component('funding_btc', [], TODAY, 'refused')]
        c = drivers.composite(rows)
        self.assertEqual((c['stocks']['value'], c['stocks']['used']), (50.0, ['vix', 'putcall']))
        self.assertEqual(c['stocks']['excluded'], [{'key': 'hy_oas', 'why': 'stale'}])
        self.assertEqual((c['crypto']['value'], c['crypto']['n']), (None, 0))
        self.assertEqual(c['all']['n'], 2)

    def test_breadth_counts_sectors_above_their_average(self):
        up, down = daily(list(range(1, 61))), daily(list(range(60, 0, -1)))
        b = drivers.breadth({'A': up, 'B': up, 'C': down}, 50)
        self.assertEqual(b[-1], ('2026-10-30', 66.7))
        self.assertEqual(len(b), 11)

    def test_recorded_okx_and_coingecko_bodies_parse(self):
        oi = drivers.parse_okx_oi(fixture('okx_oi_volume_btc_2026-10-30.json'))
        self.assertEqual(len(oi), 12)
        self.assertEqual(oi, sorted(oi))
        self.assertAlmostEqual(oi[-1][1], 3.6788, places=3)  # USD bn
        g = drivers.parse_cg_global(fixture('coingecko_global_2026-10-30.json'))
        self.assertAlmostEqual(g['btc_dominance'], 59.22, places=2)
        self.assertTrue(g['as_of'].startswith('2026-10-30'))
        with self.assertRaises(ValueError):
            drivers.parse_okx_oi({'code': '50011', 'msg': 'Too Many Requests', 'data': []})
        with self.assertRaises(ValueError):
            drivers.parse_cg_global({'status': {'error_code': 429}})

    def test_dominance_is_recorded_once_a_day_by_the_desk(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'dom.json'
            drivers.record_dominance({'btc_dominance': 59.0, 'as_of': '2026-10-29T10:00:00+00:00'}, p)
            drivers.record_dominance({'btc_dominance': 58.0, 'as_of': '2026-10-30T10:00:00+00:00'}, p)
            rows = drivers.record_dominance({'btc_dominance': 58.5, 'as_of': '2026-10-30T11:00:00+00:00'}, p)
            self.assertEqual(rows, [('2026-10-29', 59.0), ('2026-10-30', 58.5)])

    def test_build_with_every_feed_down_serves_named_errors_not_empty_readings(self):
        def boom(*a, **k):
            raise TimeoutError('down')
        with tempfile.TemporaryDirectory() as d, patch.object(data, 'bars', boom), \
                patch.object(data, 'fred', boom), patch.object(data, 'funding', boom), \
                patch.dict('os.environ', {'MARKETS_DIR': d}):
            b = drivers.build(get=boom)
        self.assertTrue(all(r['status'] == 'error' for r in b['components']), [r['status'] for r in b['components']])
        self.assertEqual(b['composite']['all']['value'], None)
        self.assertIn('vix', b['errors'])


class Crypto(unittest.TestCase):
    def test_the_recorded_market_table_parses_with_holdings_flagged(self):
        b = crypto.compute(fixture('coingecko_markets_2026-10-30.json'),
                           drivers.parse_cg_global(fixture('coingecko_global_2026-10-30.json')), frozenset({'BTC'}))
        btc = b['rows'][0]
        self.assertEqual((btc['rank'], btc['symbol'], btc['held'], btc['price']), (1, 'BTC', True, 77366.0))
        self.assertEqual(len(btc['spark_7d']), crypto.SPARK_POINTS)
        self.assertIsNotNone(btc['chg_1h_pct'])
        self.assertEqual(b['held'], ['BTC'])
        self.assertEqual(b['as_of'], max(r['as_of'] for r in b['rows']))
        self.assertEqual(b['source']['tier'], 2)

    def test_an_empty_or_rate_limited_answer_is_a_failure_not_an_empty_table(self):
        with self.assertRaises(ValueError):
            crypto.parse_markets([])
        with self.assertRaises(ValueError):
            crypto.parse_markets({'status': {'error_code': 429}})

    def test_build_keeps_the_table_when_only_the_global_read_fails(self):
        rows = fixture('coingecko_markets_2026-10-30.json')

        def get(url):
            if 'global' in url:
                raise TimeoutError('slow')
            return rows
        b = crypto.build(get=get)
        self.assertEqual(len(b['rows']), 4)
        self.assertIn('TimeoutError', b['errors']['global'])


class Movers(unittest.TestCase):
    def test_z_is_the_days_return_over_its_20_day_volatility_and_rows_sort_by_size(self):
        calm = daily([100 * (1.01 if i % 2 else 0.99) ** 0 + (i % 2) for i in range(30)] + [104.0])
        flat = daily([50.0 + (0.5 if i % 2 else 0) for i in range(31)])
        b = movers.compute({'SPY': calm, 'GLD': flat, 'BTC/USD': daily([1.0] * 5)}, {}, frozenset({'BTC', 'GLD'}))
        self.assertEqual([r['symbol'] for r in b['rows']], ['SPY', 'GLD'])
        spy = b['rows'][0]
        self.assertGreater(spy['z'], 2)
        self.assertEqual(spy['as_of'], '2026-10-30')
        self.assertTrue(b['rows'][1]['held'])
        self.assertEqual(b['errors']['BTC/USD'], 'too little history')
        self.assertEqual(b['errors']['QQQ'], 'too little history')

    def test_build_names_failed_symbols_and_fails_when_none_answer(self):
        def close(sym):
            if sym == 'SPY':
                return daily([100.0 + i % 3 for i in range(60)])
            raise ConnectionError('no bars')
        b = movers.build(close=close)
        self.assertEqual([r['symbol'] for r in b['rows']], ['SPY'])
        self.assertIn('ConnectionError', b['errors']['QQQ'])
        with self.assertRaises(RuntimeError):
            movers.build(close=lambda s: (_ for _ in ()).throw(ConnectionError('x')))


class Board(unittest.TestCase):
    def setUp(self):
        markets.reset()
        self.addCleanup(markets.reset)

    def test_a_failed_rebuild_keeps_the_last_value_and_reads_stale(self):
        markets.refresh('crypto', build=lambda: {'rows': [1], 'as_of': 'x'})
        self.assertEqual(markets.serve('crypto')['board']['status'], 'ok')

        def fail():
            raise TimeoutError('429')
        body = markets.refresh('crypto', build=fail)
        self.assertEqual((body['rows'], body['board']['status']), ([1], 'stale'))
        self.assertIn('429', body['board']['error'])

    def test_a_failure_with_nothing_built_is_an_error_and_never_an_empty_list(self):
        body = markets.refresh('movers', build=lambda: (_ for _ in ()).throw(ConnectionError('no')))
        self.assertEqual(body['board']['status'], 'error')
        self.assertNotIn('rows', body)

    def test_an_old_build_reads_stale_without_a_failure(self):
        markets.refresh('curve', build=lambda: {'as_of': '2026-10-29'})
        later = markets._STATE['curve']['built_ts'] + markets.STALE_FACTOR * markets.TTL['curve'] + 1
        self.assertEqual(markets.status('curve', later)['status'], 'stale')

    def test_tick_starts_each_due_board_once_and_serve_kicks_a_first_build(self):
        started = []
        out = markets.tick(now=10_000, spawn=started.append)
        self.assertEqual(sorted(out['started']), sorted(markets.KINDS))
        self.assertEqual(markets.tick(now=10_001, spawn=started.append)['started'], [])  # still running
        markets.reset()
        body = markets.serve('sentiment', spawn=started.append)
        self.assertEqual(body['board']['status'], 'pending')
        self.assertEqual(started[-1], 'sentiment')

    def test_held_from_reads_positions_in_any_account_read(self):
        held = markets.held_from({'positions': [{'symbol': 'BTCUSD', 'qty': '0.1'}, {'symbol': 'SPY', 'qty': 0}]},
                                 {'okx': {'positions': [{'symbol': 'ETH-USDT', 'qty': 2}]}}, None)
        self.assertEqual(held, frozenset({'BTC', 'BTCUSD', 'ETH', 'ETH-USDT'}))

    def test_the_routes_serve_the_board_and_the_movers_with_their_status(self):
        from terminal import marketdata
        markets.refresh('crypto', build=lambda: crypto.compute(fixture('coingecko_markets_2026-10-30.json'), None))
        code, body = marketdata.handle('/api/markets/board', 'universe=crypto&limit=2')
        self.assertEqual((code, body['universe'], body['status'], len(body['rows'])), (200, 'crypto', 'ok', 2))
        markets.refresh('movers', build=lambda: {'as_of': '2026-10-29', 'rows': []})
        code, body = marketdata.handle('/api/markets/movers', '')
        self.assertEqual((code, body['as_of'], body['board']['status']), (200, '2026-10-29', 'ok'))


class Contract(unittest.TestCase):
    """The UI's contract (docs/product/ui-spec.md, Overhaul 2026-10-30, New payload fields 1-3)."""

    def setUp(self):
        markets.reset()
        self.addCleanup(markets.reset)
        self.addCleanup(markets.HELD.update, {'symbols': frozenset()})

    def test_board_rows_carry_the_contract_fields_and_holdings(self):
        from lab.desk.markets import contract
        markets.HELD['symbols'] = frozenset({'ETH', 'SPY'})
        markets.refresh('crypto', build=lambda: crypto.compute(fixture('coingecko_markets_2026-10-30.json'), None))
        spy = daily([100.0 + (i % 3) for i in range(60)])
        markets.refresh('movers', build=lambda: movers.compute({'SPY': spy}, {}, frozenset({'SPY'})))
        b = contract.board('crypto', 50)
        row = b['rows'][0]
        for key in ('rank', 'symbol', 'name', 'asset_class', 'price', 'change_1h_pct', 'change_24h_pct',
                    'change_7d_pct', 'market_cap_usd', 'volume_24h_usd', 'spark_7d', 'held', 'planned', 'ai',
                    'venues', 'chart_symbol', 'as_of'):
            self.assertIn(key, row)
        self.assertEqual(len(row['spark_7d']), 42)
        book = contract.board('book', 100)
        self.assertEqual(sorted(r['symbol'] for r in book['rows']), ['ETH', 'SPY'])
        self.assertEqual(contract.board('kalshi')['status'], 'not_served')
        self.assertEqual(contract.board('nonsense')['universe'], 'crypto')

    def curve_board(self):
        held = Curve()
        return curve.compute(held.raw(), today=TODAY)

    def test_rates_gain_curves_series_changes_regime_inversions_and_book_impact(self):
        from lab.desk.markets import contract
        c = self.curve_board()
        markets.refresh('curve', build=lambda: c)
        rates = contract.extend_rates({'spreads': {'2s10s_bp': 38}}, frozenset({'BIL', 'IEF', 'SPY'}))
        self.assertEqual(set(rates['curves']), {'1w', '1m', '1y'})
        self.assertEqual(rates['curves']['1w']['curve'][0], {'tenor': '1m', 'yield_pct': c['curve']['points'][0]['w1']})
        self.assertEqual(rates['spreads']['2s10s_bp'], 38)  # existing fields stay
        self.assertIn('5s30s_bp', rates['spreads'])
        self.assertEqual(set(rates['spread_series']), {'2s10s_bp', '3m10y_bp', '5s30s_bp'})
        self.assertEqual(set(rates['changes_bp']['10y']), {'d1', 'w1', 'm1', 'y1'})
        self.assertEqual(rates['changes_bp']['10y']['d1'], -2)
        self.assertEqual((rates['regime']['label'], rates['regime']['window']), ('bull_steepener', '1m'))
        self.assertLessEqual(len(rates['regime']['monthly']), 24)
        self.assertEqual(set(rates['inversions']['2s10s']), {'inverted', 'since', 'last_cross'})
        self.assertIsNotNone(rates['inversions']['2s10s']['last_cross'])
        kinds = {r['symbol']: r['kind'] for r in rates['book_impact']}
        self.assertEqual(kinds, {'BIL': 'tbill_carry', 'IEF': 'duration'})
        ief = next(r for r in rates['book_impact'] if r['symbol'] == 'IEF')
        self.assertGreater(ief['value'], 0)  # yields fell 10 bp: a duration holding gained

    def test_sentiment_gains_the_composite_reading_fields_and_named_gaps(self):
        from lab.desk.markets import contract
        comps = {'vix': drivers.component('vix', daily(list(range(400, 0, -1))), TODAY),
                 'hy_oas': drivers.component('hy_oas', daily([3.0 + (i % 7) / 10 for i in range(300)]), TODAY),
                 'oi_btc': drivers.component('oi_btc', daily([3.0 + i / 100 for i in range(120)]), TODAY)}
        markets.refresh('sentiment', build=lambda: {'components': list(comps.values())})
        senti = {'stocks': {'readings': [{'key': 'vix', 'greed': 1.0}, {'key': 'credit'}]},
                 'crypto': {'readings': []}}
        contract.extend_sentiment(senti, {'score': 40})
        vix = senti['stocks']['readings'][0]
        self.assertEqual((vix['unit'], vix['percentile_1y']), ('index', 0.0))
        self.assertEqual(len(vix['spark']), 90)
        self.assertEqual(set(vix['spark'][0]), {'t', 'v'})
        self.assertIsNotNone(vix['flip_note'])
        self.assertIsNotNone(vix['greed_1w'])
        self.assertIsNone(senti['stocks']['readings'][1]['percentile_1y'])  # no driver: named, not invented
        keys = {r['key']: r for m in ('stocks', 'crypto') for r in senti[m]['readings']}
        self.assertEqual(keys['trend']['greed'], 0.7)
        self.assertEqual(keys['hy_oas']['unit'], 'pct')
        self.assertEqual(keys['btc_oi_7d']['unit'], 'pct')
        for gap in ('etf_flows_5d', 'btc_basis', 'stables_7d'):
            self.assertEqual(keys[gap]['status'], 'not_served')
        comp = senti['composite']
        self.assertEqual(set(comp['counted']), {'vix', 'hy_oas', 'oi_btc'})
        self.assertTrue(0 <= comp['score'] <= 1)
        self.assertIn(comp['stance'], ('risk_on', 'neutral', 'risk_off'))
        self.assertEqual((comp['risk_on_above'], comp['risk_off_below']), (0.6, 0.4))
        self.assertLessEqual(len(comp['spark']), 90)
        self.assertIsNotNone(comp['score_1w'])

    def test_extend_never_breaks_the_read_and_without_builds_says_pending(self):
        from lab.desk.markets import contract
        read = contract.extend({'sentiment': {'stocks': {'readings': []}}, 'rates': {}})
        self.assertEqual(read['sentiment']['composite']['status'], 'not_served')
        self.assertEqual(read['rates']['board']['status'], 'pending')
        broken = contract.extend({'sentiment': {'stocks': {'readings': ['not a dict']}}})
        self.assertIn('markets_contract', broken['errors'])


if __name__ == '__main__':
    unittest.main()
