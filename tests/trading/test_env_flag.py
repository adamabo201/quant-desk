"""safety.env_flag, the one switch read (#2186), and STAGING's truth table through it."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from lab.trading import safety

VALUES = ('1', 'true', 'TRUE', ' yes ', 'On', '0', 'false', 'no', 'off', '', ' ', '2', 'enabled')
ON = {'1', 'true', 'TRUE', ' yes ', 'On'}


def env(name, value):
    clean = {k: v for k, v in os.environ.items() if k != name}
    return patch.dict(os.environ, clean if value is None else {**clean, name: value}, clear=True)


class EnvFlagTest(unittest.TestCase):
    def test_truth_table(self):
        for value in VALUES:
            for default in (False, True):
                with self.subTest(value=value, default=default), env('DESK_TEST_FLAG', value):
                    self.assertIs(safety.env_flag('DESK_TEST_FLAG', default), value in ON)

    def test_true_and_1_agree(self):
        for default in (False, True):
            got = set()
            for value in ('1', 'true'):
                with env('DESK_TEST_FLAG', value):
                    got.add(safety.env_flag('DESK_TEST_FLAG', default))
            self.assertEqual(got, {True})

    def test_the_default_holds_only_when_unset(self):
        with env('DESK_TEST_FLAG', None):
            self.assertFalse(safety.env_flag('DESK_TEST_FLAG'))
            self.assertTrue(safety.env_flag('DESK_TEST_FLAG', default=True))
        with env('DESK_TEST_FLAG', ''):
            self.assertFalse(safety.env_flag('DESK_TEST_FLAG', default=True))

    def test_staging_keeps_its_truth_table(self):
        """The expression staging() read before #2186, on every value and unset."""
        for value in (*VALUES, None):
            before = (value or '').strip().lower() in ('1', 'true', 'yes', 'on')
            with self.subTest(value=value), env('STAGING', value):
                self.assertIs(safety.staging(), before)


if __name__ == '__main__':
    unittest.main()
