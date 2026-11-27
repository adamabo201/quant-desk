import math
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.research import registry
from lab.predmarkets import kalshi_trader, paper_book, weather
from lab.scanners import engine as scanners
from lab.research.studies import kalshi_weather_nws as study

# Two real NWS Point Forecast Matrices (PFMOKX), trimmed to the rows the parser reads.
PFM_SUMMER = '''\x01
636
FOUS51 KOKX 071819
PFMOKX

Point Forecast Matrices
National Weather Service New York NY
219 PM EDT Mon Sep 7 2026

NYZ078-080800-
Islip-Suffolk NY
40.80N  73.10W Elev. 98 ft
219 PM EDT Mon Sep 7 2026

Date           09/07/26      Tue 09/08/26            Wed 09/09/26            Thu
EDT 3hrly     17 20 23 02 05 08 11 14 17 20 23 02 05 08 11 14 17 20 23 02 05 08
UTC 3hrly     21 00 03 06 09 12 15 18 21 00 03 06 09 12 15 18 21 00 03 06 09 12

Min/Max                      58          79          62          80          70
Temp          76 72 66 62 60 60 74 78 78 72 68 66 64 65 76 79 79 77 74 72 71 71

$$

NYZ072-080800-
Central Park-New York NY
40.78N  73.97W Elev. 16 ft
219 PM EDT Mon Sep 7 2026

Date           09/07/26      Tue 09/08/26            Wed 09/09/26            Thu
EDT 3hrly     17 20 23 02 05 08 11 14 17 20 23 02 05 08 11 14 17 20 23 02 05 08
UTC 3hrly     21 00 03 06 09 12 15 18 21 00 03 06 09 12 15 18 21 00 03 06 09 12

Min/Max                      64          83          66          85          72
Temp          80 76 70 67 65 65 77 81 82 77 73 70 67 68 79 84 84 81 78 76 74 74

$$
\x03'''

PFM_WINTER = '''\x01
185
FOUS51 KOKX 101833
PFMOKX

Point Forecast Matrices
National Weather Service New York NY
133 PM EST Sat Jan 10 2026

NYZ072-110900-
Central Park-New York NY
40.78N  73.97W Elev. 16 ft
133 PM EST Sat Jan 10 2026

Date           01/10/26      Sun 01/11/26            Mon 01/12/26            Tue
EST 3hrly     16 19 22 01 04 07 10 13 16 19 22 01 04 07 10 13 16 19 22 01 04 07
UTC 3hrly     21 00 03 06 09 12 15 18 21 00 03 06 09 12 15 18 21 00 03 06 09 12

Min/Max                      42          45          31          41          33
Temp          43 42 44 44 43 42 44 45 43 38 35 34 32 31 35 40 41 39 37 36 34 34

$$
\x03'''


class PFMParsing(unittest.TestCase):
    def test_issuance_time_uses_the_wmo_header(self):
        self.assertEqual(weather.issued_at(PFM_SUMMER), datetime(2026, 9, 7, 18, 19, tzinfo=timezone.utc))
        self.assertEqual(weather.issued_at(PFM_WINTER), datetime(2026, 1, 10, 18, 33, tzinfo=timezone.utc))

    def test_daytime_max_per_local_date_summer_and_winter(self):
        issued, highs = weather.parse_pfm(PFM_SUMMER, 'KXHIGHNY')
        self.assertEqual(highs, {'2026-09-08': 83, '2026-09-09': 85})  # Central Park, not Islip's 79/80
        issued, highs = weather.parse_pfm(PFM_WINTER, 'KXHIGHNY')
        self.assertEqual(highs, {'2026-01-11': 45, '2026-01-12': 41})  # Max sits under 19 EST, Min under 07

    def test_a_midday_update_whose_table_starts_before_issuance(self):
        # PFMFFC 1:17pm EST update: the table starts at 04 EST (09Z) of the issuance day, 9h before issuance.
        text = '''\x01
874
FOUS52 KFFC 111817
PFMFFC

Point Forecast Matrices
National Weather Service Peachtree City GA
117 PM EST Tue Nov 11 2025

GAZ033-112100-
Atlanta-Fulton GA
33.64N  84.43W Elev. 1026 ft
117 PM EST Tue Nov 11 2025

Date             Tue 11/11/25            Wed 11/12/25            Thu 11/13/25
EST 3hrly     04 07 10 13 16 19 22 01 04 07 10 13 16 19 22 01 04 07 10 13 16 19
UTC 3hrly     09 12 15 18 21 00 03 06 09 12 15 18 21 00 03 06 09 12 15 18 21 00

Max/Min                      48          37          63          44          68
Temp                      48 43 39 38 37 37 50 60 62 54 50 47 45 44 54 65 67 58

$$
\x03'''
        issued, highs = weather.parse_pfm(text, 'KXHIGHTATL')
        self.assertEqual(highs, {'2025-11-11': 48, '2025-11-12': 63, '2025-11-13': 68})

    def test_the_climate_day_high_can_come_at_night_before_a_front(self):
        # Central Park, with 88F forecast at 23 EDT on Sep 8 (= 22 EST, inside Sep 8's climate day) ahead of a front:
        # the settlement high is 88 even though the 7am-7pm Max is 83.
        text = PFM_SUMMER.replace('Temp          80 76 70 67 65 65 77 81 82 77 73 70 67 68 79 84 84 81 78 76 74 74',
                                  'Temp          80 76 70 67 65 65 77 81 82 77 88 70 67 68 79 84 84 81 78 76 74 74')
        self.assertEqual(weather.parse_pfm(text, 'KXHIGHNY')[1], {'2026-09-08': 88, '2026-09-09': 85})

    def test_a_station_without_a_nearby_point_gets_nothing(self):
        self.assertIsNone(weather.parse_pfm(PFM_SUMMER, 'KXHIGHCHI'))  # Midway is not in the OKX product
        self.assertEqual(len(weather.split_products(PFM_SUMMER + PFM_WINTER)), 2)

    def test_latest_pfm_reads_the_newest_product(self):
        calls = []

        def fake(url):
            calls.append(url)
            return {'@graph': [{'id': 'abc'}, {'id': 'old'}]} if url.endswith('/OKX') else {'productText': 'TEXT'}
        self.assertEqual(weather.latest_pfm('OKX', get=fake), 'TEXT')
        self.assertTrue(calls[1].endswith('/products/abc'))


class BracketOdds(unittest.TestCase):
    def test_ladder_sums_to_one_and_matches_kalshi_strikes(self):
        ladder = [('less', None, 62), ('between', 62, 63), ('between', 64, 65), ('between', 66, 67),
                  ('between', 68, 69), ('greater', 69, None)]
        for mu, sd in ((60, 3), (65.4, 2.2), (72, 1.0)):
            self.assertAlmostEqual(sum(weather.bracket_prob(mu, sd, *m) for m in ladder), 1.0, places=9)
        self.assertEqual(weather.integer_range('greater', 69, None), (70, math.inf))
        self.assertEqual(weather.climate_date('KXHIGHTSATX-26SEP26'), date(2026, 9, 26))


class StudyMechanics(unittest.TestCase):
    def test_forecast_book_is_point_in_time(self):
        book = study.ForecastBook([[1000, {'2026-09-08': 80}], [5000, {'2026-09-08': 83, '2026-09-09': 85}]])
        self.assertEqual(book.at(5000 + weather.AVAILABLE_AFTER, '2026-09-08'), (83.0, 5000))
        self.assertEqual(book.at(4999 + weather.AVAILABLE_AFTER, '2026-09-08'), (80.0, 1000))  # newer one not public yet
        self.assertIsNone(book.at(4999 + weather.AVAILABLE_AFTER, '2026-09-09'))

    def test_decision_is_the_eve_of_the_climate_day(self):
        t = study.decision_ts(date(2026, 9, 8), 'America/New_York')
        self.assertEqual(datetime.fromtimestamp(t, timezone.utc), datetime(2026, 9, 8, 2, 0, tzinfo=timezone.utc))

    def test_stressed_fee_rounds_up_to_the_cent(self):
        self.assertEqual(study.stressed_fee(0.50), 0.02)   # 0.0175 -> 2c
        self.assertEqual(study.stressed_fee(0.05), 0.01)   # 0.003325 -> 1c

    def test_rules_take_one_side_per_market(self):
        df = pd.DataFrame([
            {'ticker': 'A', 'event': 'E1', 'date': '2026-01-01', 'edge_yes': 0.10, 'edge_no': -0.2, 'pnl_yes': 0.5, 'pnl_no': -0.5,
             'pnl_yes_touch': 0.51, 'pnl_no_touch': -0.49, 'cost_yes': 0.4, 'cost_no': 0.6, 'y': 1, 'p': 0.55, 'mid': 0.4},
            {'ticker': 'B', 'event': 'E1', 'date': '2026-01-01', 'edge_yes': -0.2, 'edge_no': 0.06, 'pnl_yes': -0.3, 'pnl_no': 0.2,
             'pnl_yes_touch': -0.29, 'pnl_no_touch': 0.21, 'cost_yes': 0.3, 'cost_no': 0.7, 'y': 0, 'p': 0.2, 'mid': 0.3},
        ])
        both = study.trades(df, {'theta': 0.05, 'sides': 'both'})
        self.assertEqual(list(zip(both['ticker'], both['side'])), [('A', 'yes'), ('B', 'no')])
        self.assertEqual(list(study.trades(df, {'theta': 0.05, 'sides': 'no_only'})['ticker']), ['B'])
        self.assertEqual(len(study.trades(df, {'theta': 0.08, 'sides': 'no_only'})), 0)

    def test_verdict_bar(self):
        self.assertEqual(study.verdict({'events': 40, 'mean_pnl': 0.05, 't_event': 3, 't_date': 3})[0], 'inconclusive')
        self.assertEqual(study.verdict({'events': 80, 'mean_pnl': 0.05, 't_event': 2.1, 't_date': 2.0})[0], 'edge')
        self.assertEqual(study.verdict({'events': 80, 'mean_pnl': 0.05, 't_event': 2.1, 't_date': 1.2})[0], 'inconclusive')
        self.assertEqual(study.verdict({'events': 80, 'mean_pnl': -0.01, 't_event': -1, 't_date': -1})[0], 'no edge')


class Registry(unittest.TestCase):
    def test_the_kalshi_study_is_registered_and_not_a_backtest(self):
        exp = registry.Experiment.load('kalshi-weather-nws-pfm')
        self.assertEqual((exp.kind, exp.study, exp.live), ('kalshi_study', 'kalshi_weather_nws', False))
        with self.assertRaises(SystemExit):
            registry.develop('kalshi-weather-nws-pfm')
        with self.assertRaises(SystemExit):
            registry.holdout('kalshi-weather-nws-pfm')
        row = registry.study_row(exp)
        self.assertIn(row['verdict'], ('PASS', 'FAIL', 'NOT_RUN'))
        self.assertEqual(row['experiment'], 'kalshi-weather-nws-pfm')


class Stopped(unittest.TestCase):
    def test_the_scanner_stopped_and_its_signals_never_trade(self):
        # 2026-11-22, owner (simplify step 13): weather_fair stopped scanning (its holdout lost 4.6c/contract, t = -5.4);
        # the PFM parser and the study above stay. A stored signal of its books nothing, even with a promising scorecard.
        self.assertFalse(hasattr(scanners, 'scan_weather'))
        self.assertNotIn('weather_fair', paper_book.SCANNERS)
        sig = {'id': 'w1', 'scanner': 'weather_fair', 'market': 'KXHIGHNY-26SEP08-B83.5', 'close_at': '2026-09-09T04:59:00Z',
               'side': 'yes', 'price': 0.12, 'model_p': 0.37, 'meta': '{}', 'created_at': '2026-09-08T02:30:00+00:00'}
        with tempfile.TemporaryDirectory() as tmp, patch.object(scanners, 'DB', Path(tmp) / 's.sqlite'):
            con = scanners._db()
            paper_book.schema(con)
            book = {'no_dollars': [['0.88', '100']], 'yes_dollars': [['0.10', '100']]}
            self.assertEqual(paper_book.trade(con, [sig], lambda t: book, {'weather_fair': 'promising'}), [])
            self.assertEqual(kalshi_trader.place(con, object(), [sig], {'weather_fair': 'promising'}, None), [])
            con.close()


if __name__ == '__main__':
    unittest.main()
