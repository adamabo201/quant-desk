"""New owner-decision ledger lines carry a reading, an expected result and a review date (#2919).

A ledger line was once built into an order path on a reading the owner did not intend. Since 2026-11-22 each new
``User decision (YYYY-MM-DD...)`` paragraph of ``docs/decisions/LEDGER.md`` ends with ``Reading:``, ``Expected:`` and
``Review: YYYY-MM-DD`` (``docs/decisions/README.md``); the lines decided before that stay as written.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[2] / 'docs' / 'decisions' / 'LEDGER.md'
CUTOFF = '2026-11-22'
LINE = re.compile(r'^(?:User|Owner) decision \((\d{4}-\d{2}-\d{2})')
FIELDS = (re.compile(r'\bReading: \S'), re.compile(r'\bExpected: \S'), re.compile(r'\bReview: \d{4}-\d{2}-\d{2}\b'))


def missing_fields(text: str, cutoff: str = CUTOFF) -> list[str]:
    """The start of each ledger paragraph decided on or after ``cutoff`` that lacks one of the three fields."""
    bad = []
    for para in re.split(r'\n\s*\n', text):
        para = para.strip()
        m = LINE.match(para)
        if m and m.group(1) >= cutoff and not all(f.search(para) for f in FIELDS):
            bad.append(para[:80])
    return bad


class LedgerFields(unittest.TestCase):
    def test_ledger_lines_since_cutoff_carry_the_fields(self):
        self.assertEqual(missing_fields(LEDGER.read_text(encoding='utf-8')), [])

    def test_new_line_without_fields_fails_and_old_line_passes(self):
        old = 'User decision (2026-11-21, #1): keep it.'
        new = 'User decision (2026-11-22, #2): change the cap.'
        full = new + ' Reading: the cap moves to 5%. Expected: smaller drawdowns. Review: 2027-01-15.'
        self.assertEqual(missing_fields(old), [])
        self.assertEqual(missing_fields(new), [new])
        self.assertEqual(missing_fields(full), [])
        self.assertEqual(missing_fields(new.replace('change', 'Reading: x. Expected: y. Review: soon. change')), [
            new.replace('change', 'Reading: x. Expected: y. Review: soon. change')[:80]])


if __name__ == '__main__':
    unittest.main()
