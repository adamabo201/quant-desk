"""lab/core/build_info.py: the running commit comes from DESK_COMMIT_SHA, baked into the image (#1605, #1791)."""
import unittest
from unittest.mock import patch

from lab.core import build_info


class Commit(unittest.TestCase):
    def test_the_commit_is_stripped(self):
        self.assertEqual(build_info.commit({'DESK_COMMIT_SHA': ' abc1234 \n'}), 'abc1234')

    def test_a_set_but_empty_means_empty(self):
        self.assertEqual(build_info.commit({'DESK_COMMIT_SHA': ''}), '')

    def test_absent_means_empty(self):
        self.assertEqual(build_info.commit({}), '')

    def test_it_reads_the_process_environment_by_default(self):
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': 'feedbeef'}):
            self.assertEqual(build_info.commit(), 'feedbeef')


    def test_data_receipts_read_the_baked_commit_without_importing_the_helper(self):
        # The price path's import closure is pinned by research studies, so lab/data/receipts.py reads the name itself.
        from lab.data import receipts as data_receipts
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': 'abc1234def'}):
            self.assertEqual(data_receipts._code_commit(), 'abc1234def')
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': 'not a sha'}):
            self.assertEqual(data_receipts._code_commit(), 'unknown')


if __name__ == '__main__':
    unittest.main()
