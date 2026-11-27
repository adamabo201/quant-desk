"""The kill-switch drill (ops/pc/drill_kill_switch.py): the wire drill passes offline against fake clients, and the
readiness report reads the service's JSON without ever counting an unknown as met."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pc'))
import drill_kill_switch as D  # noqa: E402

NOW = datetime(2026, 10, 29, 12, tzinfo=timezone.utc)


class WireDrill(unittest.TestCase):
    def test_passes_and_leaves_the_environment_alone(self):
        before = {k: os.environ.get(k) for k in ('STAGING', 'LAB_LIVE_EXECUTE')}
        with redirect_stderr(io.StringIO()):
            out = D.wire_drill()
        self.assertTrue(out['ok'], [c for c in out['checks'] if not c['ok']])
        self.assertEqual(len(out['checks']), 9)
        self.assertEqual({k: os.environ.get(k) for k in before}, before)

    def test_a_broken_guard_fails_the_drill(self):
        from lab.trading import safety
        with unittest.mock.patch.object(safety, 'staging', return_value=False), redirect_stderr(io.StringIO()):
            out = D.wire_drill()
        self.assertFalse(out['ok'])
        self.assertFalse(next(c for c in out['checks'] if c['check'] == 'staging: the shared guard')['ok'])


class Readiness(unittest.TestCase):
    SYSTEM = {'reconciliation_record': {'clean_weeks_in_a_row': 1}}
    DESK = {'alphas': [{'id': 'etf-sma-trend', 'drift': {'sessions': 24, 'fill_return': 0.004}}],
            'costs': {'flagged': []},
            'settings': {'switches': {'switches': {'LAB_LIVE_EXECUTE': {'exercised': {'at': '2026-10-20T10:00:00Z'}}}}},
            'probes': {'bybit_spot': {'probes': 4, 'last_at': '2026-10-28T13:00:00Z', 'avg_actual_cost_bps': 21.0,
                                      'model_cost_bps': 20.0}}}

    def test_reads_each_precondition(self):
        r = D.readiness(self.SYSTEM, self.DESK, NOW)
        p = {k: v['status'] for k, v in r['preconditions'].items()}
        self.assertEqual(p, {'books_reconcile': 'not_met', 'forward_record': 'not_met', 'cost_gap_measured': 'met',
                             'alerts_and_drill': 'owner', 'venue_jurisdiction': 'owner', 'capital_sized': 'owner',
                             'adr': 'not_met'})
        self.assertEqual((r['met'], r['of'], r['ready']), (1, 7, False))
        self.assertEqual((r['bybit_probe']['status'], r['bybit_probe']['probes']), ('ok', 4))

    def test_missing_data_is_unknown_never_met(self):
        r = D.readiness({}, {}, NOW)
        p = {k: v['status'] for k, v in r['preconditions'].items()}
        self.assertEqual((p['books_reconcile'], p['forward_record'], p['cost_gap_measured']), ('unknown',) * 3)
        self.assertEqual(p['alerts_and_drill'], 'not_met')
        self.assertEqual(r['met'], 0)
        self.assertEqual(r['bybit_probe']['status'], 'unknown')

    def test_forward_record_met_and_stale_drill(self):
        desk = {**self.DESK, 'alphas': [{'id': 'etf-sma-trend', 'drift': {'sessions': 130, 'fill_return': 0.02}}],
                'settings': {'switches': {'switches': {'LAB_LIVE_EXECUTE': {'exercised': {'at': '2026-08-01T00:00:00Z'}}}}}}
        r = D.readiness({'reconciliation_record': {'clean_weeks_in_a_row': 4}}, desk, NOW)
        self.assertEqual(r['preconditions']['forward_record']['status'], 'met')
        self.assertEqual(r['preconditions']['books_reconcile']['status'], 'met')
        self.assertEqual(r['preconditions']['alerts_and_drill']['status'], 'not_met')

    def test_cli_writes_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as d:
            s, k, md = Path(d) / 's.json', Path(d) / 'd.json', Path(d) / 'r.md'
            s.write_text(json.dumps(self.SYSTEM))
            k.write_text(json.dumps(self.DESK))
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = D.main(['--system', str(s), '--desk', str(k), '--markdown', str(md)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())['readiness']['met'], 1)
            self.assertIn('Wire drill: **pass**', md.read_text())


if __name__ == '__main__':
    unittest.main()


class FetchToken(unittest.TestCase):
    """--fetch reads /api/system and /api/desk, which the service opens to DESK_ANALYST_TOKEN (terminal/service.py
    analyst_authorized), not DESK_READ_TOKEN: with the read token every fetch was a 401."""

    def _sent(self, env):
        import io
        import json as _json
        from unittest import mock
        seen = {}

        def fake(req, timeout=None):
            seen['auth'] = req.get_header('Authorization')
            return io.BytesIO(_json.dumps({'ok': True}).encode())
        with mock.patch.dict('os.environ', env, clear=True), mock.patch('urllib.request.urlopen', fake):
            self.assertEqual(D._fetch('/api/system'), {'ok': True})
        return seen['auth']

    def test_the_fetch_sends_the_analyst_token(self):
        self.assertEqual(self._sent({'DESK_ANALYST_TOKEN': 'a' * 40, 'DESK_READ_TOKEN': 'r' * 40}), 'Bearer ' + 'a' * 40)

    def test_the_read_token_alone_is_not_sent(self):
        self.assertIsNone(self._sent({'DESK_READ_TOKEN': 'r' * 40}))
