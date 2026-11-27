import io
import json
import math
import tempfile
import unittest
import urllib.error
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.research.studies import binance_basis_carry as bb
from lab.research.studies import okx_basis_carry as bc
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

BASIS = 0.12   # synthetic annualised basis


def _ms(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def spot(d: date) -> float:
    k = (d - date(2020, 1, 1)).days
    return 30000 * (1 + 0.3 * math.sin(k / 40))


def fut(d: date, exp: date) -> float:
    return spot(d) * (1 + BASIS * bc.tau_days(d, exp) / 365)


def _zip(rows) -> bytes:
    """Archive-style CSV: open_time, o, h, l, close, volume, close_time, qv, trades, ..."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('k.csv', '\n'.join(f'{t},0,0,0,{c},1,{t + 1},0,{n},0,0,0' for t, c, n in rows) + '\n')
    return buf.getvalue()


def fake_get(url, body=None, raw=False, retries=6, missing=()):
    name = url.rsplit('/', 1)[-1][:-4]
    sym, iv, ym = name.split('-', 2)
    if any(m in name for m in missing):
        raise urllib.error.HTTPError(url, 404, 'nf', {}, None)
    m = pd.Period(ym, freq='M')
    days = [d.date() for d in pd.date_range(m.start_time, m.end_time.normalize(), freq='D')]
    if '_' in sym:   # BTCUSD_YYMMDD: daily bars until expiry, then zero-trade bars to the month end
        exp = datetime.strptime(sym.split('_')[1], '%y%m%d').date()
        # the bar opened on d closes at d+1 00:00 (the next day's mark); the expiry-day bar closes at 08:00 spot
        rows = [(_ms(d), fut(d + timedelta(days=1), exp) if d < exp else spot(exp), 0 if d > exp else 100)
                for d in days if (exp - d).days <= 190]
        return _zip(rows)
    if iv == '1h':
        return _zip([(_ms(d) + h * 3_600_000, spot(d) if h != 7 else spot(d), 100) for d in days for h in range(24)])
    return _zip([(_ms(d) * 1000 if d.year >= 2025 else _ms(d), spot(d + timedelta(days=1)), 100) for d in days])


class PureRulesTest(unittest.TestCase):
    def test_cycles_and_windows(self):
        dev = bb.cycles(*bb.DEV)
        self.assertEqual(len(dev), 24)
        self.assertEqual(dev[0], (date(2020, 9, 25), date(2020, 12, 25)))
        self.assertEqual(dev[-1][1], date(2026, 9, 25))
        hold = bb.cycles(*bb.HOLD)
        self.assertEqual([b for _, b in hold], [date(2026, 12, 25), date(2027, 3, 26), date(2027, 6, 25),
                                                date(2027, 9, 24)])
        self.assertEqual(bb.symbol('BTC', date(2020, 12, 25)), 'BTCUSD_201225')
        self.assertEqual(len(bc.configs()), 4)

    def test_shared_rule_values_are_row_12s(self):
        for k in bb.SHARED:
            self.assertEqual(bb.FIX[k], bc.FIX[k])

    def test_marks_and_zero_trade_bars(self):
        rows = bb.kline_rows(_zip([(_ms(date(2020, 12, 24)), 10.0, 5), (_ms(date(2020, 12, 25)), 11.0, 5),
                                   (_ms(date(2020, 12, 26)), 12.0, 0)]))
        self.assertEqual(list(rows['close']), [10.0, 11.0])
        m = bb.marks(rows, before=date(2020, 12, 25))
        self.assertEqual(dict(m), {pd.Timestamp('2020-12-25'): 10.0})
        self.assertEqual(bb._ts(_ms(date(2025, 1, 2)) * 1000), pd.Timestamp('2025-01-02'))


class EndToEndTest(unittest.TestCase):
    def _main(self, get, argv=()):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            trials = tmp / 'trials.jsonl'
            trials.write_text('')
            irx = pd.Series(3.0, index=pd.date_range('2020-01-01', '2027-12-31'))
            with mock.patch.object(xd, 'get', get), mock.patch.object(xd, 'CACHE', tmp / 'cache'), \
                    mock.patch.object(xc, 'TRIALS', trials), mock.patch.object(bb, 'OUT', tmp / 'out.json'), \
                    mock.patch.object(bb, '_irx', lambda: irx), mock.patch.object(xc, 'cash_rate', lambda a, b: 0.03), \
                    mock.patch.object(bb.registry, 'trial_srs', lambda *a, **k: [0.05, 0.06, 0.07, 0.08]):
                bb.main(list(argv))
            res = json.loads((tmp / 'out.json').read_text())
            rows = [json.loads(x) for x in trials.read_text().splitlines()]
        return res, rows

    def test_dev_run_appends_four_trials_and_reads_no_holdout_file(self):
        seen = []

        def get(url, *a, **k):
            seen.append(url)
            return fake_get(url, *a, **k)
        res, rows = self._main(get)
        self.assertEqual(len(rows), 4)
        self.assertEqual({r['experiment'] for r in rows}, {'binance-quarterly-basis-carry'})
        self.assertIn(res['verdict'], ('developed', 'no edge'))
        sel = res['dev']['selected']
        self.assertGreater(sel['ann_return'], 0.05)            # ~12% basis less costs
        self.assertEqual(sel['cycles'], 24 * len(res['selected']['coins']))
        self.assertTrue(all(c['settles'] and c['cover'] >= 0.9 for c in res['coverage']['BTC']['contracts'].values()))
        self.assertFalse([u for u in seen if '2026-10' in u or '2026-11' in u or '_261225' in u])

    def test_missing_contract_month_is_not_feasible_without_trials(self):
        res, rows = self._main(lambda url, *a, **k: fake_get(url, *a, missing=('ETHUSD_220325-1d-2022-02',
                                                                              'ETHUSD_220325-1d-2022-01'), **k))
        self.assertEqual(rows, [])
        self.assertEqual(res['verdict'], 'not feasible')
        self.assertTrue(any('ETHUSD_220325' in m for m in res['missing']))

    def test_holdout_needs_a_passed_dev_and_waits_for_its_date(self):
        with self.assertRaises(SystemExit):
            bb.holdout({'dev_bar_passed': False})
        with self.assertRaises(SystemExit):
            bb.holdout({'dev_bar_passed': True, 'selected': {'coins': ['BTC'], 'entry_hurdle': 0.02}},
                       today=date(2027, 9, 30))


if __name__ == '__main__':
    unittest.main()
