"""Critique round 4, rank 21 (defect 1): ``lab.trading.live.explain`` served its price levels at ``round(x, 4)``, so PEPE
(3.77e-06), SHIB and BONK read 0.0 in the plan, and the Desk priced the 2026-10-09 00:10 UTC PEPE and SHIB sells at $0
(rank 11: the session understated by $615). ``close``, ``sma``, ``exit_below`` and ``enter_above`` are now served at 6
significant figures, never fewer than the 4 decimals served before (``live._served_price``).

Display only. What the trader decides with is never rounded, and a whole 00:10 UTC session sends byte-identical orders
and writes byte-identical records with the old and the new precision; only the served explain (and the decision trace's
copy of it) differs, by exactly the precision."""
import contextlib
import copy
import json
import math
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.trading import live
from tests.trading.test_live import FakeAlpaca, experiment
from tests.test_preview_stop_eval import snapshot, without_wall_clock

PEPE, SHIB, BTC = 'PEPE/USD', 'SHIB/USD', 'BTC/USD'
SLEEVE = 'crypto-trend-basket'
PRICE_FIELDS = ('close', 'sma', 'enter_above', 'exit_below')
OLD = lambda x: round(float(x), 4)  # the served precision before: the replaced lines' round(float(x), 4)
LAST = pd.Timestamp('2026-10-08')
SESSION_AT = datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc)  # decides on the closed 2026-10-08 bar
HELD = {PEPE: 1.0e8, SHIB: 3.0e7, BTC: 0.02}
# Each coin's close on the 2026-10-08 bar, and where it traded the 399 days before: 'sells' closes PEPE and SHIB 14%
# under their 50-day SMA (the sleeve exits both), 'holds' 14% above it; BTC is above its SMA in both.
FINAL = {PEPE: 3.77e-6, SHIB: 1.1e-5, BTC: 62345.678901}
BEFORE = {'sells': {PEPE: 4.4e-6, SHIB: 1.28e-5, BTC: 60000.0}, 'holds': {PEPE: 3.3e-6, SHIB: 0.96e-5, BTC: 60000.0}}


def basket():
    return experiment(SLEEVE, 'crypto_trend_basket', [PEPE, SHIB, BTC],
                      {'window': 50, 'band': 0.02, 'rebalance': 1, 'vol_window': 30, 'min_history': 90}, 0.1, 'promoted')


def panel(before: dict, final: dict = FINAL):
    """Daily bars through LAST: a 0.5%-a-day random walk ending at ``before`` on 2026-10-07, then ``final``."""
    idx = pd.date_range(LAST - pd.Timedelta(days=399), LAST, freq='D')
    rng = np.random.default_rng(7)
    cols = {}
    for s in final:
        walk = np.cumprod(1 + rng.normal(0.0, 0.005, len(idx) - 1))
        cols[s] = np.r_[before[s] * walk / walk[-1], final[s]]
    close = pd.DataFrame(cols, idx)
    return {'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close, 'volume': close * 0 + 1}


class CoinAlpaca(FakeAlpaca):
    """FakeAlpaca around 2026-10-08 holding ``HELD`` at their closes (the base fake values every coin at $100)."""

    def __init__(self, px: dict):
        super().__init__(positions={s.replace('/', ''): q for s, q in HELD.items()})
        self.px = {s.replace('/', ''): p for s, p in px.items()}
        self.trades = dict(px)

    def get(self, path):
        if path.startswith('/v2/calendar'):
            return [{'date': d, 'open': '09:30', 'close': '16:00'} for d in ('2026-10-07', '2026-10-08', '2026-10-09')]
        if path == '/v2/positions':
            return [{'symbol': s, 'qty': str(q), 'market_value': str(q * self.px[s]), 'asset_class': 'crypto'}
                    for s, q in self.positions.items()]
        return super().get(path)


def session(label: str, precision=None):
    """The 2026-10-09 00:10 UTC crypto session of ``basket`` on ``panel(BEFORE[label])``, executed. ``precision``: the
    function standing in for ``live._served_price`` (None: the code as it is)."""
    prices = panel(BEFORE[label])
    api = CoinAlpaca(FINAL)
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        (Path(tmp) / 'state.json').write_text(json.dumps({'runs': [], 'sleeves': {}}))
        for p in (patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api),
                  patch.object(live.data, 'panel', lambda symbols, refresh=False: copy.deepcopy(prices)),
                  patch.object(live, 'passing', return_value=[basket()]),
                  patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live, 'restore_fence', return_value=None),
                  *([patch.object(live, '_served_price', precision)] if precision else [])):
            stack.enter_context(p)
        report = live.run(execute=True, session='crypto', now=SESSION_AT)
        files = snapshot(Path(tmp))
    return report, api.orders, files


def without_explain(x):
    """``x`` (a report, or a journal and the reports it keeps: ``runs`` and ``last``) with every sleeve's served
    ``explain`` taken out."""
    x = copy.deepcopy(x)
    for run in [x, x.get('last') or {}] + (x.get('runs') or []):
        for sl in (run.get('sleeves') or {}).values():
            if isinstance(sl, dict) and 'weights' in sl:  # a run report's sleeve, not the journal's book
                sl.pop('explain', None)
    return x


def trace_without_prices(raw: bytes) -> list:
    """The decision trace with its copy of explain's price levels (inputs named '<symbol> <field>') taken out."""
    out = []
    for line in raw.decode().splitlines():
        r = json.loads(line)
        r['inputs'] = [i for i in r['inputs'] if i['name'].rpartition(' ')[2] not in PRICE_FIELDS]
        out.append(r)
    return out


class ServedPrecision(unittest.TestCase):
    def test_known_answer_a_pepe_close_of_3_77e_6_is_served_as_3_77e_06(self):
        ex = live.explain(basket(), panel(BEFORE['sells']))
        self.assertEqual(ex[PEPE]['close'], 3.77e-06)
        self.assertIn('"close": 3.77e-06', json.dumps(ex[PEPE]))
        self.assertEqual(OLD(3.77e-6), 0.0)  # the defect: served as 0.0
        for s in (PEPE, SHIB):  # every price level of a sub-cent coin is non-zero, at 6 significant figures
            for k in PRICE_FIELDS:
                self.assertGreater(ex[s][k], 0, (s, k))
                self.assertEqual(ex[s][k], float(f'{ex[s][k]:.6g}'), (s, k))
        self.assertLess(ex[PEPE]['close'], ex[PEPE]['exit_below'])  # served levels agree with the signal: PEPE is out
        self.assertEqual(ex[PEPE]['signal'], 'out')

    def test_six_significant_figures_below_10_and_the_old_4_decimals_from_10(self):
        cases = {3.7712345678e-6: 3.77123e-06, 1.2345678e-5: 1.23457e-05, 0.123456789: 0.123457, 2.3456789: 2.34568,
                 -3.77e-6: -3.77e-06, 9.9999996: 10.0, 12.3456789: 12.3457, 112.39: 112.39, 62345.678901: 62345.6789}
        for x, served in cases.items():
            self.assertEqual(live._served_price(x), served, x)
        self.assertEqual(live._served_price(np.float64(3.77e-6)), 3.77e-06)
        self.assertIs(type(live._served_price(np.float64(3.77e-6))), float)
        self.assertIsNone(live._served_price(None))
        self.assertEqual(live._served_price(0.0), 0.0)
        self.assertTrue(math.isnan(live._served_price(float('nan'))))
        self.assertEqual(live._served_price(float('inf')), float('inf'))
        rng = np.random.default_rng(21)
        for x in np.r_[10 ** rng.uniform(-9, 6, 4000), -(10 ** rng.uniform(-9, 6, 500))]:
            x = float(x)
            served = live._served_price(x)
            if abs(x) >= 10:
                self.assertEqual(served, OLD(x), x)  # served exactly as before
            else:
                self.assertEqual(served, float(f'{x:.6g}'), x)  # 6 significant figures
            self.assertLessEqual(abs(served - x), abs(OLD(x) - x), x)  # never less precise than before

    def test_fractions_keep_their_4_decimals(self):
        ex = live.explain(basket(), panel(BEFORE['sells']))
        prices = panel(BEFORE['sells'])['close']
        sma = prices.rolling(50).mean().iloc[-1]
        for s in (PEPE, SHIB, BTC):
            self.assertEqual(ex[s]['distance_pct'], round(float(prices[s].iloc[-1] / sma[s] - 1), 4))
        trend = experiment('crypto-trend', 'crypto_trend', [PEPE, BTC], {'lookback': 28, 'rebalance': 1, 'target_vol': 0.4})
        mom = live.explain(trend, panel(BEFORE['sells']))
        self.assertEqual(mom[PEPE]['momentum'], round(float(prices[PEPE].iloc[-1] / prices[PEPE].iloc[-29] - 1), 4))
        self.assertEqual(mom[PEPE]['close'], 3.77e-06)


class DisplayOnly(unittest.TestCase):
    """A whole 00:10 UTC session with the old precision and with the new: the same orders, the same journal, the same
    records, byte for byte; the served explain differs by the precision only."""

    def test_a_session_is_byte_identical_with_the_old_and_the_new_precision(self):
        for label in ('sells', 'holds'):
            with self.subTest(label):
                old, old_orders, old_files = session(label, precision=OLD)
                new, new_orders, new_files = session(label)
                # the orders, byte for byte
                self.assertEqual(json.dumps(new_orders, sort_keys=True), json.dumps(old_orders, sort_keys=True))
                self.assertEqual(set(new_files), {'state.json', 'decision_trace.jsonl', 'valuations.jsonl', 'fill_splits.jsonl'})
                self.assertEqual(new_files['valuations.jsonl'], old_files['valuations.jsonl'])
                self.assertEqual(without_wall_clock(new_files)['fill_splits.jsonl'], without_wall_clock(old_files)['fill_splits.jsonl'])
                # the journal and the report, byte for byte once the served explain is out
                new_state, old_state = json.loads(new_files['state.json']), json.loads(old_files['state.json'])
                self.assertEqual(json.dumps(without_explain(new_state), sort_keys=True),
                                 json.dumps(without_explain(old_state), sort_keys=True))
                self.assertEqual(json.dumps(without_explain(new), sort_keys=True, default=str),
                                 json.dumps(without_explain(old), sort_keys=True, default=str))
                self.assertEqual(trace_without_prices(new_files['decision_trace.jsonl']),
                                 trace_without_prices(old_files['decision_trace.jsonl']))
                # the served explain differs by the precision only
                ex_new, ex_old = new['sleeves'][SLEEVE]['explain'], old['sleeves'][SLEEVE]['explain']
                self.assertEqual(ex_new[BTC], ex_old[BTC])  # $10 or more: as before
                self.assertEqual((ex_old[PEPE]['close'], ex_new[PEPE]['close']), (0.0, 3.77e-06))
                for s in (PEPE, SHIB):
                    self.assertEqual({k: v for k, v in ex_new[s].items() if k not in PRICE_FIELDS},
                                     {k: v for k, v in ex_old[s].items() if k not in PRICE_FIELDS})
                    for k in PRICE_FIELDS:
                        self.assertEqual(OLD(ex_new[s][k]), ex_old[s][k], (s, k))
                # what the trader decided with is unrounded: the journal marks the closes it read
                marks = new_state['sleeves'][SLEEVE]['marks']
                for s, m in marks.items():
                    self.assertEqual(m, FINAL[s], s)
                sells = {o['symbol']: o for o in new_orders if o['side'] == 'sell'}
                if label == 'sells':
                    # the sleeve exits PEPE and SHIB: whole positions, sized from the account's quantities
                    self.assertEqual({s: float(sells[s]['qty']) for s in (PEPE, SHIB)}, {PEPE: HELD[PEPE], SHIB: HELD[SHIB]})
                    # rank 11: the sale priced at the served close is $377.00, not $0
                    self.assertAlmostEqual(float(sells[PEPE]['qty']) * ex_new[PEPE]['close'], 377.0)
                    self.assertEqual(float(sells[PEPE]['qty']) * ex_old[PEPE]['close'], 0.0)
                    self.assertEqual(new['sleeves'][SLEEVE]['weights'].get(PEPE, 0.0), 0.0)
                else:
                    self.assertNotIn(PEPE, sells)
                    self.assertGreater(new['sleeves'][SLEEVE]['weights'][PEPE], 0.0)
                    self.assertIn(PEPE, marks)


if __name__ == '__main__':
    unittest.main()
