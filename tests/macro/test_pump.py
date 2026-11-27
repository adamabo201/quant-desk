"""The retail gasoline nowcast (lab.macro.pump): weekly pass-through of spot moves, fitted and scored on synthetic data. No
network."""
import json
import random
import unittest
from datetime import date, datetime, timedelta, timezone

from lab.macro import fuel, pump

COEF = [0.4, 0.2, 0.08, 0.05, -0.06, 0.06]


def history(weeks=400, seed=7):
    """Daily spot (weekdays, a random walk) and a Monday retail series that follows ``COEF`` exactly."""
    rng, day, v, spot = random.Random(seed), date(2018, 1, 1), 2.0, {}
    while day < date(2018, 1, 1) + timedelta(weeks=weeks):
        if day.weekday() < 5:
            v = max(1.0, v + rng.gauss(0, 0.03))
            spot[day] = round(v, 4)
        day += timedelta(days=1)
    mondays = [date(2018, 1, 1) + timedelta(weeks=i) for i in range(1, weeks)]
    s = [pump.week_spot(spot, m) for m in mondays]
    r = [s[i] + 0.9 for i in range(pump.LAGS + 1)]
    for i in range(pump.LAGS + 1, len(mondays)):
        r.append(r[-1] + sum(c * x for c, x in zip(COEF, pump._x(r, s, i))))
    nyh = [(d.isoformat(), v) for d, v in sorted(spot.items())]
    return [(m.isoformat(), round(x, 4)) for m, x in zip(mondays, r)], nyh, nyh


class Fit(unittest.TestCase):
    def test_the_fit_recovers_the_pass_through_and_beats_no_change(self):
        retail, nyh, gulf = history()
        spot = pump.spot_daily(nyh, gulf)
        f = pump.fit(pump.weeks(retail, spot), spot)
        for got, want in zip(f['coef'], COEF):
            self.assertAlmostEqual(got, want, places=2)
        self.assertLess(f['mae_1w'], 0.01)
        self.assertLess(f['mae_1w'], f['no_change_mae_1w'])
        self.assertLess(f['mae_2w'], f['no_change_mae_2w'])
        self.assertIsNone(pump.fit(pump.weeks(retail[:50], spot), spot))  # too few weeks to fit

    def test_a_week_of_spot_is_the_seven_days_before_the_survey(self):
        spot = {date(2026, 10, 16): 3.0, date(2026, 10, 19): 3.2, date(2026, 10, 20): 3.4}
        self.assertAlmostEqual(pump.week_spot(spot, date(2026, 10, 26)), 3.3)  # Oct 19 to 25
        self.assertEqual(pump.week_spot(spot, date(2026, 10, 19)), 3.0)  # Oct 12 to 18
        self.assertIsNone(pump.week_spot(spot, date(2026, 11, 2)))


class Futures(unittest.TestCase):
    def test_the_front_month_name_maps_to_its_contract(self):
        self.assertEqual(pump.contract('RBOB Gasoline Dec 26'), 'RBZ26.NYM')
        self.assertEqual(pump.contract('RBOB Gasoline Jan 27'), 'RBF27.NYM')
        self.assertIsNone(pump.contract('RBOB Gasoline'))
        self.assertIsNone(pump.contract(None))

    def test_spot_is_carried_forward_by_one_contract_s_move(self):
        spot = {date(2026, 10, 19): 3.1, date(2026, 10, 20): 3.0}
        bars = [(date(2026, 10, 20), 3.04), (date(2026, 10, 21), 3.04), (date(2026, 10, 23), 3.13)]
        out = pump.extend(spot, bars)
        self.assertEqual(out[date(2026, 10, 20)], 3.0)  # EIA's own print stays
        self.assertAlmostEqual(out[date(2026, 10, 23)], 3.09)  # 3.0 plus the contract's 0.09 since Oct 20
        self.assertEqual(pump.extend(spot, bars[1:]), spot)  # no bar on spot's last day: nothing to anchor on


def chart(name, closes, start=date(2026, 10, 1)):
    days = [datetime(start.year, start.month, start.day, 4, tzinfo=timezone.utc) + timedelta(days=i)
            for i in range(len(closes))]
    return {'chart': {'result': [{'meta': {'regularMarketPrice': closes[-1], 'regularMarketTime': int(days[-1].timestamp()),
                                           'gmtoffset': -14400, 'shortName': name},
                                  'timestamp': [int(d.timestamp()) for d in days],
                                  'indicators': {'quote': [{'close': closes}]}}]}}


class Nowcast(unittest.TestCase):
    def setUp(self):
        self.retail, self.nyh, self.gulf = history()

    def fetch(self, sid, start='2024-01-01'):
        rows = {'GASREGW': self.retail, 'DGASNYH': self.nyh, 'DGASUSGULF': self.gulf}.get(sid)
        if rows is None:
            raise OSError('down')
        return 'observation_date,X\n' + ''.join(f'{d},{v}\n' for d, v in rows)

    def test_the_next_two_surveys_with_the_fit_scores_and_inputs(self):
        n = pump.read(self.fetch)
        json.dumps(n)
        last = date.fromisoformat(self.retail[-1][0])
        self.assertEqual((n['status'], n['tier'], n['last']['date']), ('ok', 2, self.retail[-1][0]))
        self.assertEqual([x['date'] for x in n['next']], [(last + timedelta(days=d)).isoformat() for d in (7, 14)])
        self.assertIsNone(n['futures'])  # no quote: EIA spot alone
        self.assertIn('one survey ahead', pump.text(n))
        for x, errs in zip(n['next'], n['errors']):
            self.assertEqual(errs, sorted(errs))
            self.assertLessEqual(x['band_80'][0], x['value'])
            self.assertGreaterEqual(x['band_80'][1], x['value'])
        v = n['next'][0]['value']
        self.assertEqual(pump.chance(n, v - 1)[0], 1.0)  # far below the projection: every miss lands above it
        self.assertEqual(pump.chance(n, v + 1)[0], 0.0)
        self.assertGreater(pump.chance(n, v - 0.005)[0], pump.chance(n, v + 0.005)[0])
        self.assertEqual(pump.chance({'status': 'error'}, 4.3), [])
        self.assertEqual(pump.read(lambda *a: (_ for _ in ()).throw(OSError('down')))['status'], 'error')

    def test_futures_move_the_nowcast_from_spot_s_last_print(self):
        spot_last = date.fromisoformat(self.nyh[-1][0])
        start = spot_last - timedelta(days=2)
        def quote(rise):
            closes = [3.0, 3.0, 3.0, 3.0 + rise, 3.0 + rise, 3.0 + rise]  # spot's last day is the third bar
            return lambda s: chart('RBOB Gasoline Dec 26', closes, start)
        flat, up = pump.read(self.fetch, quote(0.0)), pump.read(self.fetch, quote(0.5))
        self.assertEqual(up['futures']['symbol'], 'RBZ26.NYM')
        self.assertGreater(up['next'][0]['value'], flat['next'][0]['value'])
        self.assertGreater(up['spot_through'], up['eia_spot_through'])
        broken = pump.read(self.fetch, lambda s: {})
        self.assertEqual((broken['status'], broken['futures']), ('ok', None))  # unreadable futures: EIA spot alone

    def test_the_fuel_read_carries_it_when_futures_are_read(self):
        def quote(s):
            return chart('RBOB Gasoline Dec 26', [3.0, 3.1])
        out = fuel.read(self.fetch, quote=quote)
        self.assertEqual(out['pump_nowcast']['status'], 'ok')
        self.assertNotIn('pump_nowcast', fuel.read(self.fetch))  # an injected EIA fetch alone never reaches Yahoo


if __name__ == '__main__':
    unittest.main()
