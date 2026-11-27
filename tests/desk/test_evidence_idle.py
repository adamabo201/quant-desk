"""The evidence caches' idle expiry (lab/desk/evidence.py ``IDLE_SECONDS``): an entry of ``_FILES`` (a journal, a results
file, the rotated decision trace parsed whole) or ``_TAIL_CACHE`` (the current trace's incremental index) not read for
ten minutes is dropped, so the memory goes back between the owner's visits; a hit within the window keeps it, and
refreshes its stamp."""
import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.trading import decision_trace as dt
from lab.desk import evidence as ev


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def trace(i):
    return dt.make(run_id='2026-10-14-open', session='open', sleeve='s', at=f'2026-10-14T14:0{i}:00+00:00',
                   decision={'symbol': f'S{i}', 'unit': 'shares', 'target_qty': 1, 'target_weight': 0.1, 'prior_qty': 0,
                             'delta': 1, 'reason_code': next(iter(dt.REASON_CODES))}, status='decided', key=f'k{i}')


class IdleExpiryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.clock = Clock()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(ev, '_clock', self.clock))
        stack.enter_context(patch.dict(ev._FILES, clear=True))
        stack.enter_context(patch.dict(ev._TAIL_CACHE, clear=True))
        self.journal = self.tmp / 'state.json'
        self.journal.write_text(json.dumps({'sleeves': {}, 'runs': []}))

    def load(self):
        value, error = ev._load(self.journal, lambda doc: dict(doc))
        self.assertIsNone(error)
        return value

    def test_a_hit_within_the_window_is_served_from_the_cache(self):
        first = self.load()
        self.clock.t += ev.IDLE_SECONDS - 1
        self.assertIs(self.load(), first)
        self.assertEqual(set(ev._FILES), {str(self.journal)})

    def test_an_entry_idle_past_the_window_is_dropped_and_the_file_reparsed(self):
        first = self.load()
        self.clock.t += ev.IDLE_SECONDS + 1
        again = self.load()
        self.assertIsNot(again, first)
        self.assertEqual(again, first)
        self.assertEqual(ev._FILES[str(self.journal)][2], self.clock.t)  # a fresh entry, stamped now

    def test_a_hit_refreshes_the_stamp(self):
        first = self.load()
        self.clock.t += ev.IDLE_SECONDS - 100
        self.assertIs(self.load(), first)  # hit at t+500
        self.clock.t += ev.IDLE_SECONDS - 100
        self.assertIs(self.load(), first)  # t+1000: 500 s since the last hit, still cached
        self.clock.t += ev.IDLE_SECONDS + 1
        self.assertIsNot(self.load(), first)

    def test_an_idle_entry_is_dropped_before_another_insert(self):
        self.load()
        other = self.tmp / 'leaderboard.json'
        other.write_text(json.dumps({'experiments': []}))
        self.clock.t += ev.IDLE_SECONDS + 1
        ev._load(other, lambda doc: doc)
        self.assertEqual(set(ev._FILES), {str(other)})

    def test_the_rotated_trace_read_whole_expires_too(self):
        rotated = self.tmp / dt.ROTATED
        rotated.write_text(''.join(json.dumps(trace(i)) + '\n' for i in range(3)))
        first, _ = ev._load_lines([rotated], dt.merge)
        self.assertEqual(len(first), 3)
        self.clock.t += ev.IDLE_SECONDS - 1
        self.assertIs(ev._load_lines([rotated], dt.merge)[0], first)
        self.clock.t += ev.IDLE_SECONDS + 1
        again, _ = ev._load_lines([rotated], dt.merge)
        self.assertIsNot(again, first)
        self.assertEqual(again, first)

    def test_the_trace_tail_index_expires_and_is_rebuilt_from_the_start(self):
        current = self.tmp / dt.FILE
        current.write_text(''.join(json.dumps(trace(i)) + '\n' for i in range(2)))
        first, _ = ev._tail_traces(current)
        self.assertEqual(set(first), {trace(0)['trace_id'], trace(1)['trace_id']})
        key = str(current)
        self.assertEqual(ev._TAIL_CACHE[key]['offset'], current.stat().st_size)
        self.clock.t += ev.IDLE_SECONDS - 1
        self.assertIs(ev._tail_traces(current)[0], first)  # unchanged file, within the window: the cached index itself
        self.assertEqual(ev._TAIL_CACHE[key]['hit'], self.clock.t)
        self.clock.t += ev.IDLE_SECONDS + 1
        with open(current, 'a') as f:
            f.write(json.dumps(trace(2)) + '\n')
        again, _ = ev._tail_traces(current)
        self.assertIsNot(again, first)
        self.assertEqual(len(again), 3)  # rebuilt from offset 0 after the drop, every record present once
        self.assertEqual(again[trace(0)['trace_id']].get('attempts', 1), 1)  # not folded onto its own copy
        self.assertEqual(ev._TAIL_CACHE[key]['offset'], current.stat().st_size)
        self.assertEqual(ev._TAIL_CACHE[key]['hit'], self.clock.t)

    def test_the_incremental_tail_still_reads_only_the_appended_bytes_within_the_window(self):
        current = self.tmp / dt.FILE
        current.write_text(json.dumps(trace(0)) + '\n')
        ev._tail_traces(current)
        self.clock.t += 60
        with open(current, 'a') as f:
            f.write(json.dumps(trace(1)) + '\n')
        with patch.object(ev.json, 'loads', wraps=json.loads) as loads:
            by_id, _ = ev._tail_traces(current)
        self.assertEqual(loads.call_count, 1)  # one appended line parsed, not the file
        self.assertEqual(len(by_id), 2)


if __name__ == '__main__':
    unittest.main()
