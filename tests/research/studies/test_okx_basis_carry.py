import io
import json
import math
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pandas as pd

from lab.research.studies import okx_basis_carry as bc
from lab.research.studies import okx_basis_data as ob
from lab.research.studies import xvenue_common as xc
from lab.research.studies import xvenue_data as xd

DAY = 86_400_000
BASIS = 0.12   # synthetic annualised basis


def _ms(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def spot(d: date) -> float:
    k = (d - date(2021, 1, 1)).days
    return 40000 * (1 + 0.3 * math.sin(k / 40))


def fut(d: date, exp: date) -> float:
    return spot(d) * (1 + BASIS * bc.tau_days(d, exp) / 365)


def month_zip(coin: str, month: str) -> bytes:
    m = pd.Period(month, freq='M')
    rows = []
    for exp in ob.quarterly_expiries('2021-06-01', '2027-06-30'):
        for day in pd.date_range(m.start_time, m.end_time.normalize(), freq='D'):
            d = day.date()
            if d >= exp or (exp - d).days > 190:
                continue
            # the 23:59 bar of the day before d closes at d 00:00
            rows.append((f'{coin}-USD-{exp:%y%m%d}', _ms(d) - 60_000, fut(d, exp)))
        if exp.year == m.year and exp.month == m.month:
            rows.append((f'{coin}-USD-{exp:%y%m%d}', _ms(exp) + 8 * 3_600_000 - 60_000, spot(exp)))
    df = pd.DataFrame(rows, columns=['instrument_name', 'open_time', 'close'])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr(f'{coin}-USD-{month}.csv', df.to_csv(index=False))
    return buf.getvalue()


def fake_get(url, body=None, raw=False, retries=6):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    if 'market-data-history' in url:
        month = datetime.fromtimestamp(int(q['begin']) / 1000, timezone.utc).strftime('%Y-%m')
        return {'code': '0', 'data': [{'details': [{'groupDetails': [
            {'url': f"https://static.okx.com/f/{q['instFamilyList']}-{month}.zip"}]}]}]}
    if 'static.okx.com' in url:
        name = url.rsplit('/', 1)[-1][:-4]
        coin, _, y, m = name.split('-')
        return month_zip(coin, f'{y}-{m}')
    after = int(q['after'])
    if q['bar'] == '1H':
        t = after - 1
        return {'code': '0', 'data': [[str(t), '0', '0', '0', str(spot(datetime.fromtimestamp(t / 1000, timezone.utc).date())), '1']]}
    rows = []
    for k in range(1, 101):
        t = (after // DAY) * DAY - k * DAY
        d = datetime.fromtimestamp(t / 1000, timezone.utc).date()
        rows.append([str(t), '0', '0', '0', str(spot(d + timedelta(days=1))), '1'])
    return {'code': '0', 'data': rows}


class PureRulesTest(unittest.TestCase):
    def test_resolve(self):
        self.assertEqual(bc.resolve('BTC-USD-211231'), ('BTC', 'USD', date(2021, 12, 31)))
        self.assertEqual(bc.resolve('eth-usdt-20230630'), ('ETH', 'USDT', date(2023, 6, 30)))
        self.assertEqual(bc.resolve('BTCUSD220325'), ('BTC', 'USD', date(2022, 3, 25)))
        self.assertIsNone(bc.resolve('BTC-USD-SWAP'))
        self.assertIsNone(bc.resolve('BTC-USD-221399'))

    def test_costs_and_cycles(self):
        self.assertAlmostEqual(bc.round_trip('BTC'), 2 * (2 * 10.5 + 2 * 5.5) / 1e4)
        self.assertEqual(len(bc.cycles(*bc.DEV)), 9)
        self.assertEqual(bc.cycles(*bc.DEV)[0], (date(2021, 9, 24), date(2021, 12, 31)))
        hold = [c for c in bc.cycles(bc.DEV[0], bc.HOLD[1]) if c[0] >= date(2023, 12, 29)]
        self.assertEqual(len(hold), 11)
        self.assertEqual(len(bc.configs()), 4)

    def _sim(self, hurdle, irx_level=4.0):
        cyc = bc.cycles(*bc.DEV)[:1]
        days = pd.date_range('2021-09-25', '2021-12-31', freq='D')
        exp = cyc[0][1]
        inst = ob.inst_id('BTC', 'USD', exp)
        f = {inst: pd.Series({d: fut(d.date(), exp) for d in days if d.date() < exp})}
        s = pd.Series({d: spot(d.date()) for d in days})
        irx = pd.Series(irx_level, index=pd.date_range('2021-01-01', '2022-01-31'))
        return bc.simulate('BTC', f, {inst: spot(exp)}, s, {exp: spot(exp)}, irx, hurdle, cyc, days)

    def test_simulate_locks_the_basis(self):
        out = self._sim(0.02)
        t = out['trades'][0]
        self.assertTrue(t['entered'])
        self.assertEqual(t['filled'], '2021-09-26')   # decided on the first day, filled one day later
        tau = bc.tau_days(date(2021, 9, 26), date(2021, 12, 31))
        want = (1 - 0.0032) * (1 + BASIS * tau / 365) * (1 - 0.0032) - 1
        self.assertAlmostEqual(t['cycle_return'], want, places=6)
        self.assertAlmostEqual(out['equity'].iloc[-1], 1 + want, places=6)
        # delta neutral: equity barely moves while spot swings
        self.assertLess(out['equity'].pct_change().abs().max(), 0.01)

    def test_hurdle_blocks_entry(self):
        self.assertFalse(self._sim(0.10)['trades'][0]['entered'])    # 12% - 4% cash - costs < 10%
        self.assertFalse(self._sim(0.02, irx_level=11.0)['trades'][0]['entered'])


class EndToEndTest(unittest.TestCase):
    def test_dev_run_appends_four_trials(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            trials = tmp / 'trials.jsonl'
            trials.write_text('')
            irx = pd.Series(3.0, index=pd.date_range('2021-01-01', '2024-01-31'))
            with mock.patch.object(xd, 'get', fake_get), mock.patch.object(xd, 'CACHE', tmp / 'cache'), \
                    mock.patch.object(xc, 'TRIALS', trials), mock.patch.object(bc, 'OUT', tmp / 'out.json'), \
                    mock.patch.object(bc, '_irx', lambda: irx), mock.patch.object(xc, 'cash_rate', lambda a, b: 0.03), \
                    mock.patch.object(bc.registry, 'trial_srs', lambda *a, **k: [0.05, 0.06, 0.07, 0.08]):
                bc.main([])
            res = json.loads((tmp / 'out.json').read_text())
            rows = [json.loads(x) for x in trials.read_text().splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertEqual({r['experiment'] for r in rows}, {'okx-futures-basis-carry'})
        self.assertIn(res['verdict'], ('developed', 'no edge'))
        sel = res['dev']['selected']
        self.assertGreater(sel['ann_return'], 0.05)            # ~12% basis less costs, minus idle days
        self.assertLess(sel['max_dd'], 0)
        self.assertTrue(all(c['settles'] for c in res['coverage']['BTC'].values()))

    def test_missing_month_blocks_without_trials(self):
        def holey(url, body=None, raw=False, retries=6):
            if 'market-data-history' in url and '2022' in datetime.fromtimestamp(
                    int(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))['begin']) / 1000, timezone.utc).strftime('%Y'):
                return {'code': '0', 'data': []}
            return fake_get(url, body, raw, retries)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            trials = tmp / 'trials.jsonl'
            trials.write_text('')
            with mock.patch.object(xd, 'get', holey), mock.patch.object(xd, 'CACHE', tmp / 'cache'), \
                    mock.patch.object(xc, 'TRIALS', trials), mock.patch.object(bc, 'OUT', tmp / 'out.json'):
                bc.main([])
            res = json.loads((tmp / 'out.json').read_text())
            self.assertEqual(trials.read_text(), '')
        self.assertEqual(res['verdict'], 'blocked (data)')
        self.assertTrue(any('220325' in m for m in res['missing']))

    def test_holdout_refused_without_a_passed_dev(self):
        with self.assertRaises(SystemExit):
            bc.holdout({'dev_bar_passed': False})


if __name__ == '__main__':
    unittest.main()
