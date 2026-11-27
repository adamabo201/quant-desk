"""kalshi_trader.ladder_report: which KALSHI_LADDER rung held the demo entries (#2621). Read-only: the receipts in
``demo_orders.checks`` are the only input."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path

from lab.predmarkets import kalshi_trader as kt

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
CLEARED = {'switch': 'on', 'earn_first': 'may trade', 'forecast_review': 'not an AI forecast', 'entry_gate': 'ok', 'demo_bid': 'bid 1c over'}


def sent_checks(at_risk, equity, wants):
    cleared = {**CLEARED, 'edge': f"3.0c after the taker fee; quarter-Kelly wants ${wants:.0f}, at most 2% of the account",
               'risk_limit': f'${at_risk:.0f} of ${equity * kt.MAX_OPEN:.0f} at risk', 'event_limit': '$0 of $60 on X',
               'depth': '5 within the demo book', 'collateral': 'shard 0 holds $500'}
    return kt.order_checks(cleared)


def held_checks(rung, detail='held'):
    cleared = dict(CLEARED) if rung not in CLEARED else {k: v for k, v in CLEARED.items() if kt.KALSHI_LADDER.index(k) < kt.KALSHI_LADDER.index(rung)}
    if rung == 'event_limit':
        cleared.update(edge='positive', risk_limit='$400 of $500 at risk')
    return kt.order_checks(cleared, rung, detail)


class LadderReport(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.con.row_factory = sqlite3.Row
        kt.schema(self.con)

    def add(self, sid, scanner, checks, contracts=0, days_ago=1.0, status='skipped'):
        at = (NOW - timedelta(days=days_ago)).isoformat()
        self.con.execute('INSERT INTO demo_orders(kind, signal_id, at, scanner, ticker, event, side, contracts, status, checks) '
                         'VALUES (?,?,?,?,?,?,?,?,?,?)', ('entry', sid, at, scanner, 'KX-1', 'KX', 'yes', contracts, status,
                                                          json.dumps(checks) if checks is not None else None))

    def test_counts_match_the_receipts_rung_by_rung(self):
        self.add('a', 'ai_forecast', sent_checks(200, 1000, 20), contracts=5, status='filled 5/5')
        self.add('b', 'ai_forecast', sent_checks(320, 1000, 12), contracts=3, status='resting, filled 0/3')
        self.add('c', 'cross_venue', held_checks('demo_bid', 'no demo bid on the YES side'))
        self.add('d', 'cross_venue', held_checks('demo_bid', 'no demo bid on the NO side'))
        self.add('e', 'ai_forecast', held_checks('event_limit', 'event limit reached: $60 of $60'))
        self.add('f', 'ai_forecast', kt.order_checks(CLEARED, unchecked='demo_bid', detail='demo market data: timeout'), status='error')
        self.add('g', 'cross_venue', None)                      # written before receipts
        self.add('old', 'ai_forecast', held_checks('risk_limit'), days_ago=20)  # outside the window
        rep = kt.ladder_report(self.con, days=14, now=NOW)
        self.assertEqual((rep['entries'], rep['sent']), (7, 2))
        self.assertEqual(rep['withheld'], {'demo_bid': 2, 'event_limit': 1, 'demo_bid (read failed)': 1, 'no_receipt': 1})
        self.assertEqual(rep['held_by_limits'], 1)
        self.assertEqual(rep['by_scanner']['cross_venue'], {'demo_bid': 2, 'no_receipt': 1})
        # $20 wanted on $1,000 equity is the 2% MAX_ORDER cap; $12 is quarter-Kelly below it
        self.assertEqual(rep['size_rule'], {'sent_with_receipt': 2, 'set_by_max_order': 1})
        self.assertEqual(rep['at_risk'], {'readings': 3, 'max': 0.4, 'last': 0.4})
        self.assertEqual(rep['limits']['MAX_OPEN'], kt.MAX_OPEN)

    def test_an_empty_window_reports_zero_and_no_share(self):
        rep = kt.ladder_report(self.con, days=14, now=NOW)
        self.assertEqual((rep['entries'], rep['sent'], rep['withheld'], rep['at_risk']['max']), (0, 0, {}, None))

    def test_the_cli_opens_the_database_read_only_and_prints_the_rungs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scanners.sqlite'
            con = sqlite3.connect(path)
            kt.schema(con)
            con.execute("INSERT INTO demo_orders(kind, signal_id, at, scanner, contracts, status, checks) VALUES "
                        "('entry', 'x', ?, 'cross_venue', 0, 'skipped', ?)",
                        (datetime.now(timezone.utc).isoformat(), json.dumps(held_checks('demo_bid'))))
            con.commit()
            con.close()
            before = os.path.getmtime(path)
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(kt.main(['--ladder-report', '--days', '14', '--db', str(path)]), 0)
            self.assertIn('1 entries, 0 sent', out.getvalue())
            self.assertIn('withheld at demo_bid: 1', out.getvalue())
            self.assertEqual(os.path.getmtime(path), before)
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit):
                kt.main(['--ladder-report', '--days', '0', '--db', str(path)])


if __name__ == '__main__':
    unittest.main()
