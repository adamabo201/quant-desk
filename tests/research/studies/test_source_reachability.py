"""Step 0 for queue rows 41-42: the probe records failures instead of raising and finds a body's date span. Offline."""
from __future__ import annotations

import io
import unittest
import zipfile

from lab.research.studies import source_reachability as reach


class Probe(unittest.TestCase):
    def test_a_failure_is_recorded_not_raised(self):
        def get(url):
            raise TimeoutError('timed out')
        self.assertEqual(reach.probe('https://x', get), {'ok': False, 'error': 'TimeoutError: timed out'})

    def test_span_of_a_plain_body_and_a_zip(self):
        body = b'{"values":[{"x":"2014-09-17"},{"x":"2009-01-03"},{"x":"2026-10-23"}]}'
        self.assertEqual(reach.span(body), ['2009-01-03', '2026-10-23'])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('f.txt', 'Name,Date\nGOLD,20100105\nGOLD,20101228\n')
        self.assertEqual(reach.probe('https://x', lambda url: buf.getvalue())['span'], ['2010-01-05', '2010-12-28'])

    def test_study_lists_reachable_sources(self):
        out = reach.study(lambda url: b'2020-01-01' if 'mempool' in url else (_ for _ in ()).throw(OSError('no')))
        self.assertEqual(out['reachable'], {'cot': [], 'hashrate': ['mempool-space']})


if __name__ == '__main__':
    unittest.main()
