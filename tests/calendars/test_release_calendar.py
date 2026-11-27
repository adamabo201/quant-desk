"""Catalysts at their official release times (expert critique round 1, rank 7; BB-08, PPX-14, TV-08).

``lab/calendars/release_calendar.json`` is copied from the BLS, BEA and Fed schedules (and the DOL's weekly claims dates as the St.
Louis Fed lists them); ``lab.calendars.events.release_schedule`` reads it and ``lab.desk.intel.calendar`` merges it with Kalshi's macro
events, which add only their central estimate. The Kalshi rows below are the live ``intel.calendar`` of 2026-10-07
20:28Z, the payload the review found wrong (claims at 13:55Z and CPI at 13:56Z, the markets' closes). Offline: the
Kalshi read is replaced, the table is the committed file."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.calendars import events as calendars
from lab.desk import intel

NOW = datetime(2026, 10, 7, 21, 0, tzinfo=timezone.utc)  # Wednesday 17:00 New York, the evening before the claims release
OFFICIAL_SOURCES = ('https://www.bls.gov/', 'https://www.bea.gov/', 'https://www.federalreserve.gov/',
                    'https://fred.stlouisfed.org/')
# label, Kalshi event, Kalshi close (expected expiration), central estimate: the live rows, verbatim
LIVE_KALSHI = [
    ('KXJOBLESSCLAIMS', 'Jobless claims', 'KXJOBLESSCLAIMS-26OCT08', '2026-10-08T13:55:00Z', 'At least 205,000'),
    ('KXCPI', 'CPI', 'KXCPI-26SEP', '2026-10-14T13:56:00Z', 'Above 0.5%'),
    ('KXFEDDECISION', 'Fed decision', 'KXFEDDECISION-26OCT', '2026-10-28T18:05:00Z', 'Fed maintains rate'),
    ('KXPCECORE', 'Core PCE', 'KXPCECORE-26SEP', '2026-10-29T14:00:00Z', 'Above 0.2%'),
    ('KXGDP', 'GDP', 'KXGDP-26OCT30', '2026-10-30T14:00:00Z', 'Above 3.5%'),
    ('KXPAYROLLS', 'Nonfarm payrolls', 'KXPAYROLLS-26OCT', '2026-11-06T15:00:00Z', 'Above 70,000'),
    ('KXU3', 'Unemployment rate', 'KXU3-26OCT', '2026-11-06T15:00:00Z', 'Above 4.1%'),
    ('KXCPI', 'CPI', 'KXCPI-26OCT', '2026-11-10T14:56:00Z', 'Above 0.2%'),
    ('KXPCECORE', 'Core PCE', 'KXPCECORE-26OCT', '2026-11-25T15:00:00Z', 'Above 0.2%'),
    ('KXPAYROLLS', 'Nonfarm payrolls', 'KXPAYROLLS-26NOV', '2026-12-04T15:00:00Z', 'Above 70,000'),
    ('KXU3', 'Unemployment rate', 'KXU3-26NOV', '2026-12-04T15:00:00Z', 'Above 4.1%'),
    ('KXFEDDECISION', 'Fed decision', 'KXFEDDECISION-26DEC', '2026-12-09T19:05:00Z', 'Hike 25bps'),
]


def kalshi(rows=LIVE_KALSHI):
    return [{'series': s, 'label': label, 'event': ev, 'title': f'{label} ({ev})', 'close_at': at, 'central': central,
             'markets': 10} for s, label, ev, at, central in rows]


def release(key: str, day: str) -> dict:
    return next(r for r in calendars.release_schedule() if r['key'] == key and r['local'].startswith(day))


MONTHLY = ('cpi', 'ppi', 'empsit', 'pce', 'gdp')  # a release in every month of a covered year


class ReleaseTable(unittest.TestCase):
    def test_every_release_is_sourced_from_an_official_schedule(self):
        # structure and sources, not one year's constants: a refresh that appends the next year passes unchanged
        # (critic round 2, minor 4)
        table = json.loads(calendars.RELEASE_TABLE.read_text())
        self.assertEqual(table['timezone'], 'America/New_York')
        through = date.fromisoformat(table['covered_through'])
        fams = {f['key']: f for f in table['releases']}
        self.assertEqual(set(fams), {'cpi', 'ppi', 'empsit', 'claims', 'pce', 'gdp', 'fomc_decision', 'fomc_minutes'})
        for key, f in fams.items():
            self.assertTrue(f['source_url'].startswith(OFFICIAL_SOURCES), key)
            self.assertLessEqual(datetime.strptime(f['retrieved'], '%Y-%m-%dT%H:%MZ'),
                                 datetime.now(timezone.utc).replace(tzinfo=None), key)  # read, not planned
            self.assertTrue(all(date.fromisoformat(d['date']) <= through for d in f['dates']), key)
        # importance: FOMC decision and minutes, CPI and payrolls 3; PPI, PCE and GDP 2; claims 1
        self.assertEqual({k: f['importance'] for k, f in fams.items()},
                         {'fomc_decision': 3, 'fomc_minutes': 3, 'cpi': 3, 'empsit': 3, 'ppi': 2, 'pce': 2, 'gdp': 2, 'claims': 1})
        days = {k: [date.fromisoformat(d['date']) for d in f['dates']] for k, f in fams.items()}
        years = range(min(d.year for ds in days.values() for d in ds), through.year + 1)
        self.assertEqual(through, date(through.year, 12, 31))  # the schedules are published by calendar year
        for y in years:  # every covered year is complete: what the agencies publish for a year
            for key in MONTHLY:
                self.assertEqual({d.month for d in days[key] if d.year == y}, set(range(1, 13)), (key, y))
            self.assertEqual(len([d for d in days['fomc_decision'] if d.year == y]), 8, y)  # eight scheduled meetings
        claims = days['claims']  # weekly: a Thursday, or a day earlier in a holiday week, through the year's end
        self.assertTrue(all(6 <= (b - a).days <= 8 for a, b in zip(claims, claims[1:])))
        self.assertTrue(all(d.weekday() in (2, 3) for d in claims))
        self.assertLess((through - claims[-1]).days, 7)
        for m in days['fomc_minutes']:  # the minutes follow a listed meeting by three weeks
            self.assertTrue(any(timedelta(days=19) <= m - d <= timedelta(days=23) for d in days['fomc_decision']), m)
        self.assertEqual(calendars.release_coverage(), {'covered_through': table['covered_through'],
                                                         'retrieved': min(f['retrieved'] for f in fams.values())})

    def test_official_release_times(self):
        self.assertEqual(release('claims', '2026-10-08')['at'], '2026-10-08T12:30:00Z')  # 08:30 ET, not Kalshi's 13:55Z
        self.assertEqual(release('cpi', '2026-10-14')['at'], '2026-10-14T12:30:00Z')  # not Kalshi's 13:56Z
        self.assertEqual(release('fomc_minutes', '2026-10-07')['at'], '2026-10-07T18:00:00Z')  # 14:00 ET
        self.assertEqual(release('fomc_decision', '2026-10-28')['at'], '2026-10-28T18:00:00Z')
        self.assertEqual(release('ppi', '2026-10-15')['at'], '2026-10-15T12:30:00Z')
        self.assertEqual(release('empsit', '2026-11-06')['at'], '2026-11-06T13:30:00Z')  # after the November clock change
        self.assertEqual(release('fomc_minutes', '2026-11-18')['at'], '2026-11-18T19:00:00Z')
        self.assertEqual(release('claims', '2026-11-25')['local'], '2026-11-25 08:30')  # Wednesday: Thanksgiving week
        rows = calendars.release_schedule()
        times = {(r['key'], r['local'][11:]) for r in rows}
        self.assertEqual({t for k, t in times if k.startswith('fomc')}, {'14:00'})
        # every other 2026 release at 08:30 ET, except the one the BEA published at 10:00 (post-shutdown catch-up release)
        self.assertEqual({(r['key'], r['local']) for r in rows
                          if not r['key'].startswith('fomc') and r['local'][11:] != '08:30' and r['local'] < '2027'},
                         {('pce', '2026-01-22 10:00')})
        self.assertEqual([r['at'] for r in rows], sorted(r['at'] for r in rows))

    def test_a_malformed_table_is_refused(self):
        good = json.loads(calendars.RELEASE_TABLE.read_text())
        cases = {'no source': lambda t: t['releases'][0].pop('source_url'),
                 'http source': lambda t: t['releases'][0].update(source_url='http://example.com'),
                 'importance 4': lambda t: t['releases'][0].update(importance=4),
                 'bad time': lambda t: t['releases'][0].update(time='8:30'),
                 'out of order': lambda t: t['releases'][0]['dates'].reverse(),
                 'no retrieval': lambda t: t['releases'][0].update(retrieved='October'),
                 'no coverage': lambda t: t.pop('covered_through'),
                 'bad coverage': lambda t: t.update(covered_through='end of 2026'),
                 'a date past its coverage': lambda t: t['releases'][0]['dates'].append({'date': '2099-01-13'})}
        for name, mutate in cases.items():
            table = json.loads(json.dumps(good))
            mutate(table)
            with tempfile.TemporaryDirectory() as tmp, self.subTest(name):
                path = Path(tmp) / 'release_calendar.json'
                path.write_text(json.dumps(table))
                with self.assertRaises((ValueError, KeyError)):
                    calendars.release_schedule(path)


class Calendar(unittest.TestCase):
    def rows(self, now=NOW, live=None):
        with patch.object(intel, '_kalshi_macro', return_value=kalshi() if live is None else live):
            out = intel.calendar(now)
        for r in out:
            self.assertEqual(tuple(r), intel.CALENDAR_FIELDS)
            self.assertIn(r['time_basis'], intel.TIME_BASES)
        return out

    def test_kalshi_adds_only_its_estimate_never_the_time(self):
        rows = self.rows()
        self.assertEqual(len(rows), intel.CALENDAR_ROWS)
        claims, cpi = rows[0], next(r for r in rows if r['label'] == 'CPI')
        self.assertEqual({k: claims[k] for k in ('at', 'label', 'importance', 'time_basis', 'source', 'central', 'event')},
                         {'at': '2026-10-08T12:30:00Z', 'label': 'Jobless claims', 'importance': 1,
                          'time_basis': 'official schedule', 'source': 'DOL', 'central': 'At least 205,000',
                          'event': 'KXJOBLESSCLAIMS-26OCT08'})
        self.assertEqual(claims['estimates'][0]['close_at'], '2026-10-08T13:55:00Z')  # kept as the market's close, not `at`
        self.assertEqual((cpi['at'], cpi['importance'], cpi['central'], cpi['reference'], cpi['source']),
                         ('2026-10-14T12:30:00Z', 3, 'Above 0.5%', 'September 2026', 'BLS'))
        # no row is timed by a Kalshi close: every live event settles on a listed release
        closes = {at for _, _, _, at, _ in LIVE_KALSHI}
        self.assertFalse({r['at'] for r in rows} & closes)
        self.assertEqual({r['time_basis'] for r in rows}, {'official schedule'})
        # PPI, which Kalshi does not list, is on the calendar at its BLS time with no estimate
        ppi = next(r for r in rows if r['label'] == 'PPI')
        self.assertEqual((ppi['at'], ppi['importance'], ppi['central'], ppi['estimates']), ('2026-10-15T12:30:00Z', 2, None, []))
        fed = next(r for r in rows if r['label'] == 'Fed decision')
        self.assertEqual((fed['at'], fed['importance'], fed['central']), ('2026-10-28T18:00:00Z', 3, 'Fed maintains rate'))
        # Kalshi's GDP market closes the day after the BEA release: it still settles on that release
        gdp = next(r for r in rows if r['label'] == 'GDP')
        self.assertEqual((gdp['at'], gdp['central'], gdp['reference']),
                         ('2026-10-29T12:30:00Z', 'Above 3.5%', 'GDP (Advance Estimate), 3rd Quarter 2026'))
        # payrolls and the unemployment rate are one release: one row, payrolls' estimate first
        jobs = next(r for r in rows if r['release_key'] == 'empsit')
        self.assertEqual((jobs['at'], jobs['label'], jobs['importance'], jobs['central']),
                         ('2026-11-06T13:30:00Z', 'Nonfarm payrolls', 3, 'Above 70,000'))
        self.assertEqual([(e['series'], e['central']) for e in jobs['estimates']],
                         [('KXPAYROLLS', 'Above 70,000'), ('KXU3', 'Above 4.1%')])
        self.assertNotIn('Unemployment rate', [r['label'] for r in rows])
        self.assertEqual([r['at'] for r in rows], sorted(r['at'] for r in rows))

    def test_the_fomc_minutes_are_a_catalyst(self):
        rows = self.rows(now=datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc))
        minutes = rows[0]
        self.assertEqual({k: minutes[k] for k in ('at', 'label', 'importance', 'time_basis', 'source', 'reference', 'central')},
                         {'at': '2026-10-07T18:00:00Z', 'label': 'FOMC minutes', 'importance': 3,
                          'time_basis': 'official schedule', 'source': 'Federal Reserve',
                          'reference': 'Meeting of September 15-16', 'central': None})
        self.assertTrue(minutes['source_url'].startswith('https://www.federalreserve.gov/'))
        self.assertEqual(self.rows(now=datetime(2026, 10, 7, 18, 1, tzinfo=timezone.utc))[0]['label'], 'Jobless claims')  # past

    def test_a_kalshi_event_without_a_listed_release_keeps_its_row_as_a_market_close(self):
        live = kalshi([('KXCPI', 'CPI', 'KXCPI-98DEC', '2099-01-13T14:56:00Z', 'Above 0.3%'),  # beyond any table
                       ('KXNEWSERIES', 'Something new', 'KXNEWSERIES-26OCT', '2026-10-08T15:00:00Z', 'Yes')])  # not listed
        rows = self.rows(live=live)
        new = next(r for r in rows if r['label'] == 'Something new')
        self.assertEqual({k: new[k] for k in ('at', 'time_basis', 'source', 'importance', 'central', 'release')},
                         {'at': '2026-10-08T15:00:00Z', 'time_basis': 'market close', 'source': 'Kalshi', 'importance': 1,
                          'central': 'Yes', 'release': None})
        with patch.object(intel, 'CALENDAR_ROWS', 100):
            rows = self.rows(live=live)
        cpi_later = next(r for r in rows if r['event'] == 'KXCPI-98DEC')
        self.assertEqual((cpi_later['at'], cpi_later['time_basis'], cpi_later['importance']), ('2099-01-13T14:56:00Z', 'market close', 3))

    def test_without_the_table_every_row_says_it_is_a_market_close(self):
        with patch.object(calendars, 'release_schedule', side_effect=OSError('unreadable')), \
                patch.object(calendars, 'release_coverage', side_effect=OSError('unreadable')):
            rows = self.rows()
            table = intel.release_table(NOW)
        self.assertEqual(rows[0]['at'], '2026-10-08T13:55:00Z')
        self.assertEqual({r['time_basis'] for r in rows}, {'market close'})
        # ... and the snapshot says why, instead of the official rows silently vanishing (critic round 2, minor 4)
        self.assertEqual(table, {'status': 'unreadable', 'covered_through': None, 'days_left': None, 'retrieved': None,
                                 'error': 'OSError'})

    def test_the_snapshot_says_how_long_the_table_covers_and_when_it_has_run_out(self):
        through = date.fromisoformat(calendars.release_coverage()['covered_through'])
        table = intel.release_table(NOW)
        self.assertEqual(tuple(table), intel.RELEASE_TABLE_FIELDS)
        self.assertEqual((table['status'], table['covered_through'], table['days_left'], table['error']),
                         ('ok', through.isoformat(), (through - date(2026, 10, 7)).days, None))
        self.assertEqual(table['retrieved'], calendars.release_coverage()['retrieved'])
        last_day = datetime(through.year, through.month, through.day, 23, 0, tzinfo=intel.NY)  # its last New York evening
        self.assertEqual((intel.release_table(last_day)['status'], intel.release_table(last_day)['days_left']), ('ok', 0))
        after = last_day + timedelta(days=2)  # past the table: Kalshi's closes are all that is left, and it says so
        live = kalshi([('KXCPI', 'CPI', 'KXCPI-LATE', (after + timedelta(days=11)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'Above 0.3%')])
        rows = self.rows(now=after, live=live)
        self.assertEqual([(r['time_basis'], r['event']) for r in rows], [('market close', 'KXCPI-LATE')])
        self.assertEqual((intel.release_table(after)['status'], intel.release_table(after)['days_left']), ('expired', -2))
        self.assertIn(intel.release_table(after)['status'], intel.RELEASE_TABLE_STATUSES)

    def test_a_categorical_event_takes_its_most_likely_outcome_not_the_coin_flip(self):
        from lab.macro.releases import mid
        # the Fed decision of 2026-10-23: hold 92.5% and "Hike 25bps" 7.5% are equally far from one half, and the
        # coin-flip pick took the hike; a ladder (strikes) still takes the strike nearest a coin flip
        fed = [{'yes_sub_title': 'Hike >25bps', 'yes_bid_dollars': '0', 'yes_ask_dollars': '0.01'},
               {'yes_sub_title': 'Hike 25bps', 'yes_bid_dollars': '0.07', 'yes_ask_dollars': '0.08'},
               {'yes_sub_title': 'Fed maintains rate', 'yes_bid_dollars': '0.92', 'yes_ask_dollars': '0.93'},
               {'yes_sub_title': 'Cut 25bps', 'yes_bid_dollars': '0', 'yes_ask_dollars': '0.02'},
               {'yes_sub_title': 'Cut >25bps', 'yes_bid_dollars': '0', 'yes_ask_dollars': '0'}]
        m, basis, p = intel.central_market(fed, mid)
        self.assertEqual((m['yes_sub_title'], basis, p), ('Fed maintains rate', 'most likely outcome', 0.925))
        cpi = [{'yes_sub_title': 'Above 0.1%', 'floor_strike': 0.1, 'strike_type': 'greater', 'yes_bid_dollars': '0.9', 'yes_ask_dollars': '0.92'},
               {'yes_sub_title': 'Above 0.3%', 'floor_strike': 0.3, 'strike_type': 'greater', 'yes_bid_dollars': '0.45', 'yes_ask_dollars': '0.49'},
               {'yes_sub_title': 'Above 0.5%', 'floor_strike': 0.5, 'strike_type': 'greater', 'yes_bid_dollars': '0.05', 'yes_ask_dollars': '0.08'}]
        m, basis, p = intel.central_market(cpi, mid)
        self.assertEqual((m['yes_sub_title'], basis, p), ('Above 0.3%', 'coin-flip strike', 0.47))
        self.assertEqual(intel.central_market([{'yes_sub_title': 'x', 'yes_ask_dollars': '0'}], mid), (None, None, None))
        self.assertIn(basis, intel.CENTRAL_BASES)
        # the wording follows the basis, in the catalysts (lab.desk.regime) and the data brief's watch line (lab.desk.brief)
        self.assertEqual(intel.central_detail({'central': 'Fed maintains rate', 'central_basis': 'most likely outcome', 'central_p': 0.925}),
                         "Kalshi's most likely outcome: Fed maintains rate (92%)")
        self.assertEqual(intel.central_detail({'central': 'Above 0.3%', 'central_basis': 'coin-flip strike', 'central_p': 0.47}),
                         "Kalshi's central estimate: Above 0.3%")
        self.assertEqual(intel.central_detail({'central': 'Above 0.3%'}), "Kalshi's central estimate: Above 0.3%")
        self.assertIsNone(intel.central_detail({'central': None, 'central_basis': 'coin-flip strike'}))

    def test_the_kalshi_read_is_cached_and_a_failing_series_keeps_its_rows(self):
        calls, cpi_down = [], []

        def fake(url):
            calls.append(url)
            if 'series_ticker=KXCPI' in url and cpi_down:
                raise TimeoutError('slow')
            if '/events?' in url:
                series = url.split('series_ticker=')[1].split('&')[0]
                return {'events': [{'event_ticker': f'{series}-X', 'title': series}]}
            return {'markets': [{'expected_expiration_time': '2026-10-14T13:56:00Z', 'yes_bid_dollars': '0.48',
                                 'yes_ask_dollars': '0.52', 'yes_sub_title': 'Above 0.5%'}]}
        class Clock(datetime):  # every read of the clock is a second later than the one before (#3161)
            ticks = 0

            @classmethod
            def now(cls, tz=None):
                cls.ticks += 1
                return datetime(2026, 10, 1, 12, 0, 0, tzinfo=tz) + timedelta(seconds=cls.ticks)

        def unstamped(rows):
            return [{**r, 'odds': [{k: v for k, v in o.items() if k != 'as_of'} for o in r['odds']]} for r in rows]
        with patch.dict(intel._CALENDAR, clear=True), patch('lab.scanners.engine._get', fake), patch('time.sleep'), \
                patch.object(intel, 'datetime', Clock):
            first = intel._kalshi_macro()
            self.assertEqual(len(first), len(intel.MACRO_SERIES))
            n = len(calls)
            self.assertEqual(intel._kalshi_macro(), first)  # cached: no new reads
            self.assertEqual(len(calls), n)
            intel._CALENDAR['at'] = 1  # expired
            cpi_down.append(True)
            again = intel._kalshi_macro()
        self.assertEqual(unstamped(again), unstamped(first))  # the same rows, read at a later second
        cpi = lambda rows: [r for r in rows if r['series'] == 'KXCPI']
        self.assertEqual(cpi(again), cpi(first))  # KXCPI failed the second time and kept its previous row, stamp and all
        self.assertNotEqual(again, first)  # the series that loaded again carry the new read time
        self.assertEqual(first[0]['close_at'], '2026-10-14T13:56:00Z')


if __name__ == '__main__':
    unittest.main()
