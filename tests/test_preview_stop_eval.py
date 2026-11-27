"""Critique round 3, rank 7: the crypto preview serves, per coin its daily-close exit rule evaluated, ``stop_eval``
(``{level, close, atr, running_high, data_through, complete}``), so a stop the preview decided on today's unfinished UTC
bar is never read as the stop in force. Display only: the 00:10 UTC session's orders, stops and journal are byte-identical
with and without the evaluation record, and the preview writes no journal.

Production, 2026-10-08 ~14:44Z: the preview's crypto-trend-basket ``stopped`` held SOL/USD (explain close 112.39) while
the stop in force (``stop_levels``, served as positions_index stop) was 111.803 and the mark 112.195 above it. The
preview had rolled the trailing high and the ATR over the bar in progress, whose short range lowers the ATR and so
raises the trailing stop above the close; that level was never served. ``panel`` below rebuilds that shape."""
import contextlib
import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.trading import exits, live
from tests.trading.test_live import FakeAlpaca, experiment

SLEEVE, COIN = 'crypto-trend-basket', 'SOL/USD'
RULE = exits.rule_for(SLEEVE)
PEAK, LAST_DONE, TODAY = pd.Timestamp('2026-10-01'), pd.Timestamp('2026-10-07'), pd.Timestamp('2026-10-08')
PULLBACK = 0.038  # below the 2026-10-01 peak at the 2026-10-07 close: above the stop in force, inside the preview's
PARTIAL = 0.999   # today's bar in progress at 0.999 of that close, with no range yet
PREVIEW_AT = datetime(2026, 10, 8, 14, 44, tzinfo=timezone.utc)  # after the 2026-10-08 session: plans 2026-10-09 00:10
SESSION_AT = datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc)   # decides on the closed 2026-10-08 bar


def history():
    """SOL/USD closes through 2026-10-07: up 0.3% a day from 2025-01-01 to the peak, then down PULLBACK by LAST_DONE."""
    idx = pd.date_range('2025-01-01', LAST_DONE, freq='D')
    up = 40 * np.exp(0.003 * np.arange(idx.get_loc(PEAK) + 1))
    down = np.linspace(up[-1], up[-1] * (1 - PULLBACK), (LAST_DONE - PEAK).days + 1)[1:]
    return pd.Series(np.r_[up, down], idx)


def panel(today_close=None, completed=False):
    """The daily panel of COIN. Completed bars span +-1% around the close. ``today_close``: TODAY's bar at that close,
    in progress (high = low = close) unless ``completed`` (+-1%, and the next day's bar opened flat at it)."""
    c = history()
    hi, lo = c * 1.01, c * 0.99
    if today_close is not None:
        span = 0.01 if completed else 0.0
        c[TODAY], hi[TODAY], lo[TODAY] = today_close, today_close * (1 + span), today_close * (1 - span)
        if completed:
            nxt = TODAY + pd.Timedelta(days=1)
            c[nxt] = hi[nxt] = lo[nxt] = today_close
    frame = lambda s: s.to_frame(COIN)
    return {'open': frame(c), 'high': frame(hi), 'low': frame(lo), 'close': frame(c), 'volume': frame(c * 0 + 1)}


def partial_close():
    return float(history().iloc[-1]) * PARTIAL


def sleeve():
    return experiment(SLEEVE, 'crypto_trend', [COIN], {'lookback': 28, 'rebalance': 1, 'target_vol': 0.4}, 0.1, 'promoted')


def seeded_journal(through=LAST_DONE):
    """The journal after the session that read the closed bar of ``through`` (default: the 2026-10-08 00:10 session):
    the coin entered on 2026-09-01 and its exit record rolled by ``apply_exit_rule`` over every closed bar since, as
    the sessions did."""
    full, journal = panel(), {'runs': [], 'sleeves': {}}
    for day in pd.date_range('2026-09-01', through, freq='D'):
        weights, stopped = live.apply_exit_rule(journal, SLEEVE, RULE, {k: v.loc[:day] for k, v in full.items()},
                                                {COIN: 1.0}, f'{day.date()}T00:10:00+00:00')
        assert (weights, stopped) == ({COIN: 1.0}, []), (day, weights, stopped)
    journal['sleeves'][SLEEVE] = {'kind': 'crypto', 'notional': {COIN: 1000.0}, 'weights': {COIN: 1.0}, 'capital': 10000.0,
                                  'tier': 'promoted', 'nav': 1.0, 'peak': 1.0, 'marks': {COIN: float(history()[through])}}
    session = (pd.Timestamp(through) + pd.Timedelta(days=1)).date()
    journal['runs'] = [{'id': f'{session}-crypto', 'session': 'crypto', 'executed': True, 'at': f'{session}T00:10:00+00:00'}]
    return journal


class OctoberAlpaca(FakeAlpaca):
    """FakeAlpaca around 2026-10-08, holding the sleeve's SOL."""

    def __init__(self):
        super().__init__(positions={'SOLUSD': 4.0})

    def get(self, path):
        if path.startswith('/v2/calendar'):
            return [{'date': d, 'open': '09:30', 'close': '16:00'} for d in ('2026-10-07', '2026-10-08', '2026-10-09')]
        return super().get(path)


@contextlib.contextmanager
def desk(journal, prices, exps=None):
    """A state dir holding ``journal``, the data feed serving ``prices``, and the trader's other inputs pinned."""
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        (Path(tmp) / 'state.json').write_text(json.dumps(journal, indent=1, default=str))
        api = OctoberAlpaca()
        for p in (patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api),
                  patch.object(live.data, 'panel', lambda symbols, refresh=False: copy.deepcopy(prices)),
                  patch.object(live, 'passing', return_value=exps or [sleeve()]),
                  patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live, 'restore_fence', return_value=None)):
            stack.enter_context(p)
        yield Path(tmp), api


def snapshot(state_dir: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(state_dir.iterdir()) if p.is_file()}


WALL_CLOCK = {'read_at', 'read_started_at', 'sent_at', 'returned_at'}  # an order's send capture: when it really ran


def without_wall_clock(files: dict) -> dict:
    """``files`` with the send-capture wall-clock stamps (``WALL_CLOCK``) taken out of ``fill_splits.jsonl``; every other
    file stays as bytes."""
    def strip(x):
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if k not in WALL_CLOCK}
        return [strip(v) for v in x] if isinstance(x, list) else x
    out = dict(files)
    if 'fill_splits.jsonl' in out:
        out['fill_splits.jsonl'] = [strip(json.loads(line)) for line in out['fill_splits.jsonl'].decode().splitlines()]
    return out


class PreviewServesItsOwnStopEvaluation(unittest.TestCase):
    def test_the_production_shape_a_partial_bar_stop_above_the_stop_in_force(self):
        journal = seeded_journal()
        in_force = live.stop_levels(journal)[SLEEVE][COIN]['stop']
        st = journal['exits'][SLEEVE][COIN]
        close = partial_close()
        prices = panel(close)
        atr_now = float(exits.atr(prices['high'], prices['low'], prices['close'], RULE.atr_window).iloc[-1][COIN])
        level = max(st['entry_price'] - RULE.k * st['entry_atr'], st['running_high'] - RULE.k * atr_now)
        # The shape: the stop in force is below today's partial close, the preview's own level above it.
        self.assertLess(in_force, close)
        self.assertLess(close, level)
        with desk(journal, prices) as (state_dir, api):
            before = snapshot(state_dir)
            with patch.object(live, '_save', side_effect=AssertionError('the preview wrote the journal')):
                view = live.preview(now=PREVIEW_AT)
            self.assertEqual(snapshot(state_dir), before)  # the preview writes nothing to the state dir
        self.assertEqual(api.orders, [])
        basket = view['crypto']['sleeves'][SLEEVE]
        self.assertTrue(view['crypto']['session_at'].startswith('2026-10-09T00:10'))
        self.assertEqual(basket['stopped'], [COIN])
        self.assertEqual(basket['data_through'], '2026-10-08')
        self.assertEqual(basket['stop_eval'], {COIN: {'level': level, 'close': close, 'atr': atr_now,
                                                      'running_high': st['running_high'], 'data_through': '2026-10-08',
                                                      'complete': False}})
        self.assertEqual(json.loads(json.dumps(basket['stop_eval'])), basket['stop_eval'])  # served as JSON as it is
        # The stop in force is the journal's, untouched by the preview.
        self.assertEqual(live.stop_levels(journal)[SLEEVE][COIN]['stop'], in_force)

    def test_the_session_on_the_closed_bar_decides_on_its_own_levels(self):
        # The same close, once the bar has its full range: the ATR is back, the trailing stop below the close, no stop.
        close = partial_close()
        with desk(seeded_journal(), panel(close, completed=True)) as (state_dir, api):
            report = live.run(execute=True, session='crypto', now=SESSION_AT)
            saved = json.loads((state_dir / 'state.json').read_text())
        basket = report['sleeves'][SLEEVE]
        self.assertEqual(basket['stopped'], [])
        self.assertNotIn('stop_eval', basket)  # a session never carries it
        self.assertNotIn('stop_eval', json.dumps(saved))
        self.assertFalse(saved['exits'][SLEEVE][COIN]['blocked'])
        self.assertNotIn('sell', [o['side'] for o in api.orders if o['symbol'] == COIN])

    def test_stop_eval_is_complete_once_the_utc_bar_has_closed(self):
        ev = {COIN: {'level': 1.0, 'close': 2.0, 'atr': 0.1, 'running_high': 1.2, 'data_through': '2026-10-08'}}
        self.assertFalse(live.stop_eval(ev, datetime(2026, 10, 8, 23, 59, 59, tzinfo=timezone.utc))[COIN]['complete'])
        self.assertTrue(live.stop_eval(ev, datetime(2026, 10, 9, 0, 0, tzinfo=timezone.utc))[COIN]['complete'])
        self.assertEqual(live.stop_eval({}, PREVIEW_AT), {})

    def test_a_preview_planned_on_a_closed_bar_says_complete_and_shows_the_next_stop_in_force(self):
        # 00:05 UTC on 2026-10-08: the 2026-10-07 bar has closed and the session that reads it runs at 00:10. The preview
        # plans that session on that closed bar, so its evaluation is complete, and its level is the stop that session
        # puts in force.
        journal = seeded_journal(LAST_DONE - pd.Timedelta(days=1))
        prices = panel(partial_close())
        with desk(journal, prices) as (_, api):
            view = live.preview(now=datetime(2026, 10, 8, 0, 5, tzinfo=timezone.utc))
        ev = view['crypto']['sleeves'][SLEEVE]['stop_eval'][COIN]
        self.assertEqual((ev['data_through'], ev['complete'], view['crypto']['sleeves'][SLEEVE]['stopped']), ('2026-10-07', True, []))
        self.assertLess(ev['level'], ev['close'])
        with desk(journal, prices) as (state_dir, api):
            report = live.run(execute=True, session='crypto', now=datetime(2026, 10, 8, 0, 10, tzinfo=timezone.utc))
            saved = json.loads((state_dir / 'state.json').read_text())
        self.assertEqual(report['sleeves'][SLEEVE]['stopped'], [])
        self.assertEqual(live.stop_levels(saved)[SLEEVE][COIN]['stop'], ev['level'])

    def test_only_a_daily_close_rule_serves_stop_eval(self):
        # crypto-trend's stop is checked every minute (check_intraday_stops), not at the session: nothing to serve.
        trend = experiment('crypto-trend', 'crypto_trend', [COIN], {'lookback': 28, 'rebalance': 1, 'target_vol': 0.4}, 0.1, 'promoted')
        journal = seeded_journal()
        journal['exits'] = {'crypto-trend': journal['exits'][SLEEVE]}
        journal['sleeves'] = {'crypto-trend': journal['sleeves'][SLEEVE]}
        with desk(journal, panel(partial_close()), [trend]) as (_, api):
            view = live.preview(now=PREVIEW_AT)
        self.assertNotIn('stop_eval', view['crypto']['sleeves']['crypto-trend'])


class StopEvalIsDisplayOnly(unittest.TestCase):
    """The evaluation record changes nothing the trader does: ``apply_exit_rule`` returns the same weights and stops and
    leaves the same journal with and without ``evals``, and a whole 00:10 UTC session sends the same orders and saves the
    same state.json when the record is collected inside it."""

    def rule_cases(self):
        """A journal with every branch of ``apply_exit_rule``: a coin held, one stopped now, one blocked whose target
        reset, one blocked still wanted, one the strategy exited, one without a close, and a fresh entry."""
        coins = ['HELD/USD', 'STOP/USD', 'RESET/USD', 'WAIT/USD', 'EXIT/USD', 'GONE/USD', 'NEW/USD']
        idx = pd.date_range('2026-08-01', '2026-10-07', freq='D')
        close = pd.DataFrame({c: np.linspace(90, 110, len(idx)) for c in coins}, idx)
        close.loc[idx[-1], 'GONE/USD'] = np.nan
        prices = {'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close}
        rec = lambda high, blocked=False: {'entry_price': 95.0, 'entry_date': '2026-08-20', 'entry_atr': 2.0,
                                           'running_high': high, 'atr': 2.0, 'blocked': blocked}
        journal = {'exits': {SLEEVE: {'HELD/USD': rec(110.0), 'STOP/USD': rec(130.0), 'RESET/USD': rec(120.0, True),
                                      'WAIT/USD': rec(120.0, True), 'EXIT/USD': rec(110.0), 'GONE/USD': rec(110.0)}}}
        weights = {'HELD/USD': 0.2, 'STOP/USD': 0.2, 'WAIT/USD': 0.2, 'GONE/USD': 0.1, 'NEW/USD': 0.3}
        return journal, prices, weights

    def test_apply_exit_rule_is_the_same_with_and_without_evals(self):
        for name, rule in ((SLEEVE, RULE), ('crypto-trend', exits.rule_for('crypto-trend'))):
            with self.subTest(rule=rule.trigger):
                journal, prices, weights = self.rule_cases()
                journal['exits'] = {name: journal['exits'][SLEEVE]}
                plain, recorded, evals = copy.deepcopy(journal), copy.deepcopy(journal), {}
                out = live.apply_exit_rule(plain, name, rule, prices, dict(weights), 'at')
                out_recorded = live.apply_exit_rule(recorded, name, rule, prices, dict(weights), 'at', evals=evals)
                self.assertEqual(out_recorded, out)
                self.assertEqual(json.dumps(recorded, sort_keys=True), json.dumps(plain, sort_keys=True))
                if rule.trigger == 'intraday':
                    self.assertEqual(evals, {})  # the session evaluates no minute-checked stop
                    continue
                self.assertEqual(out[1], ['STOP/USD'])
                self.assertEqual(set(evals), {'HELD/USD', 'STOP/USD'})  # the coins it evaluated, no others
                for sym, ev in evals.items():
                    st = plain['exits'][name][sym]
                    pos = exits.Position(st['entry_price'], st['entry_date'], st['entry_atr'], st['running_high'])
                    self.assertEqual(ev, {'level': exits.evaluate(rule, pos, st['atr'], ev['close']).stop,
                                          'close': float(prices['close'][sym].iloc[-1]), 'atr': st['atr'],
                                          'running_high': st['running_high'], 'data_through': '2026-10-07'})
                    self.assertEqual(ev['close'] <= ev['level'], sym == 'STOP/USD')

    def session(self, final_close, collect):
        """The 2026-10-09 00:10 UTC session on the closed 2026-10-08 bar at ``final_close``. ``collect``: every
        ``apply_exit_rule`` call inside it also fills an ``evals`` record (kept in ``recorded``)."""
        real, recorded = live.apply_exit_rule, []

        def collecting(*args, evals=None, **kw):
            evals = {} if evals is None else evals
            recorded.append(evals)
            return real(*args, evals=evals, **kw)

        with desk(seeded_journal(), panel(final_close, completed=True)) as (state_dir, api), contextlib.ExitStack() as stack:
            if collect:
                stack.enter_context(patch.object(live, 'apply_exit_rule', collecting))
            report = live.run(execute=True, session='crypto', now=SESSION_AT)
            files = snapshot(state_dir)
        return report, api.orders, files, recorded

    def test_a_session_sends_the_same_orders_and_saves_the_same_state_with_the_record_collected(self):
        last = float(history().iloc[-1])
        # 'stops': the bar closes 0.5% under the 2026-10-07 close, below the trailing stop, its 28-day momentum still up
        for label, final in (('holds', partial_close()), ('stops', last * 0.995)):
            with self.subTest(label):
                report, orders, files, _ = self.session(final, collect=False)
                report_c, orders_c, files_c, recorded = self.session(final, collect=True)
                self.assertEqual(len(recorded), 1)
                self.assertEqual(set(recorded[0]), {COIN})  # the record really was collected inside the session
                self.assertEqual(json.dumps(orders_c, sort_keys=True), json.dumps(orders, sort_keys=True))
                self.assertEqual(set(files_c), {'state.json', 'decision_trace.jsonl', 'valuations.jsonl', 'fill_splits.jsonl'})
                for name in ('state.json', 'decision_trace.jsonl', 'valuations.jsonl'):
                    self.assertEqual(files_c[name], files[name], name)  # byte for byte
                self.assertEqual(without_wall_clock(files_c), without_wall_clock(files))
                self.assertEqual(report_c['sleeves'][SLEEVE]['stopped'], report['sleeves'][SLEEVE]['stopped'])
                self.assertEqual(json.dumps(report_c, sort_keys=True, default=str), json.dumps(report, sort_keys=True, default=str))
                saved = json.loads(files['state.json'])
                stopped = label == 'stops'
                self.assertEqual(report['sleeves'][SLEEVE]['stopped'], [COIN] if stopped else [])
                self.assertEqual(saved['exits'][SLEEVE][COIN]['blocked'], stopped)
                self.assertEqual([o['side'] for o in orders if o['symbol'] == COIN] == ['sell'], stopped)


if __name__ == '__main__':
    unittest.main()
