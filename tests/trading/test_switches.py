"""The kill switches' record (lab/trading/switches.py): first sight, changes, the activity events, the drill evidence
(docs/strategy/live-roadmap.md §4, precondition 4) and a record that never fails the trader job."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lab.trading import switches

T0 = datetime(2026, 10, 23, 7, 0, tzinfo=timezone.utc)


def values(execute=True, okx=False, venue='okx'):
    return {'LAB_LIVE_EXECUTE': {'value': execute, 'default': False}, 'OKX_PERPS_TRADE': {'value': okx, 'default': False},
            'PERPS_VENUE': {'value': venue, 'default': 'okx'}}


class Observe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'live' / 'switches.json'
        self.events = []
        self.log = lambda kind, message, **data: self.events.append({'kind': kind, 'message': message, **data})

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_sight_is_recorded_without_a_change(self):
        self.assertEqual(switches.observe(values(), T0, self.path, self.log), [])
        rec = json.loads(self.path.read_text())
        self.assertEqual(rec['LAB_LIVE_EXECUTE'], {'value': True, 'since': '2026-10-23T07:00:00Z', 'last_on_at': '2026-10-23T07:00:00Z',
                                                   'last_off_at': None, 'last_changed_at': None, 'changes': 0})
        self.assertEqual(rec['PERPS_VENUE']['value'], 'okx')
        self.assertEqual(self.events, [])
        self.assertFalse(switches.history(self.path, T0)['switches']['LAB_LIVE_EXECUTE']['exercised']['within_days'])

    def test_a_drill_is_a_kill_switch_seen_off_then_on_again(self):
        switches.observe(values(), T0, self.path, self.log)
        off = switches.observe(values(execute=False), T0 + timedelta(minutes=1), self.path, self.log)
        self.assertEqual(off, [{'name': 'LAB_LIVE_EXECUTE', 'from': True, 'to': False, 'at': '2026-10-23T07:01:00Z'}])
        self.assertEqual(self.events[-1]['message'], 'Kill switch LAB_LIVE_EXECUTE: on → off (orders stop; the jobs plan and withhold)')
        self.assertEqual((self.events[-1]['kind'], self.events[-1]['switch']), ('switch', 'LAB_LIVE_EXECUTE'))
        mid = switches.history(self.path, T0 + timedelta(minutes=1))['switches']['LAB_LIVE_EXECUTE']
        self.assertEqual((mid['value'], mid['exercised']), (False, {'at': None, 'within_days': False}))  # off, not yet back on
        switches.observe(values(execute=False), T0 + timedelta(minutes=2), self.path, self.log)  # still off: no event
        on = switches.observe(values(), T0 + timedelta(minutes=3), self.path, self.log)
        self.assertEqual([c['to'] for c in on], [True])
        self.assertEqual(len(self.events), 2)
        h = switches.history(self.path, T0 + timedelta(minutes=5))
        row = h['switches']['LAB_LIVE_EXECUTE']
        self.assertEqual((row['changes'], row['last_off_at'], row['last_changed_at'], row['kill']),
                         (2, '2026-10-23T07:02:00Z', '2026-10-23T07:03:00Z', True))
        self.assertEqual(row['exercised'], {'at': '2026-10-23T07:03:00Z', 'within_days': True})
        self.assertFalse(switches.history(self.path, T0 + timedelta(days=31))['switches']['LAB_LIVE_EXECUTE']['exercised']['within_days'])
        self.assertEqual((h['window_days'], h['reset_at'], h['drill']), (30, None, 'docs/operations/ops.md#kill-switch-drill'))
        self.assertNotIn('kill', h['switches']['PERPS_VENUE'])  # a setting, not a kill

    def test_a_setting_change_is_an_ordinary_switch_event(self):
        switches.observe(values(), T0, self.path, self.log)
        switches.observe(values(venue='bybit'), T0 + timedelta(minutes=1), self.path, self.log)
        self.assertEqual(self.events[-1]['message'], 'Switch PERPS_VENUE: okx → bybit')

    def test_an_unreadable_record_starts_afresh_and_says_so(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{not json')
        self.assertEqual(switches.observe(values(), T0, self.path, self.log), [])
        self.assertEqual(switches.history(self.path, T0)['reset_at'], '2026-10-23T07:00:00Z')

    def test_a_record_that_cannot_be_written_never_raises(self):
        bad = Path(self.tmp.name) / 'file'
        bad.write_text('')
        self.assertEqual(switches.observe(values(), T0, bad / 'switches.json', self.log), [])  # a file as a directory
        self.assertEqual(switches.history(bad / 'switches.json', T0), {})
