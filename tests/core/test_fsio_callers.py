"""The cache and state writers moved onto lab.core.fsio (#2186, step 5): each lands whole, keeps its JSON options,
and a failed write keeps the old file and leaves no temporary file (the fixed ``.tmp`` names they used stayed behind)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.core import fsio
from lab.predmarkets import forecast_feed, kalshi
from lab.research.studies import kalshi_polymarket, xvenue_data


class CallersTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def writers(self):
        state = self.dir / 'state'
        return (
            ('kalshi._write_cache', self.dir / 'k.json', lambda doc: kalshi._write_cache(self.dir / 'k.json', doc),
             lambda p: json.loads(p.read_text())),
            ('forecast_feed._write', state / 'feed.json', lambda doc: forecast_feed._write('feed.json', doc),
             lambda p: json.loads(p.read_text())),
            ('kalshi_polymarket._write', self.dir / 'kp.json', lambda doc: kalshi_polymarket._write(self.dir / 'kp.json', doc),
             lambda p: json.loads(p.read_text())),
            ('xvenue_data._save', self.dir / 'x.parquet',
             lambda doc: xvenue_data._save(self.dir / 'x.parquet', pd.DataFrame({'v': [doc['v']]})),
             lambda p: {'v': int(pd.read_parquet(p)['v'].iloc[0])}),
        )

    def test_each_lands_whole_and_a_failed_write_keeps_the_old_file(self):
        for name, path, write, read in self.writers():
            with self.subTest(name), patch.object(forecast_feed, 'STATE', self.dir / 'state'):
                write({'v': 1})
                self.assertEqual(read(path), {'v': 1})
                with patch.object(fsio.os, 'replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
                    write({'v': 2})
                self.assertEqual(read(path), {'v': 1})
                self.assertEqual([p.name for p in path.parent.iterdir() if p.name.endswith('.tmp')], [])

    def test_the_json_options_are_kept(self):
        kalshi._write_cache(self.dir / 'k.json', {'a': 1, 'b': [1, 2]})
        self.assertEqual((self.dir / 'k.json').read_text(), '{"a":1,"b":[1,2]}')
        kalshi_polymarket._write(self.dir / 'kp.json', {'a': 1})
        self.assertEqual((self.dir / 'kp.json').read_text(), '{"a":1}')


if __name__ == '__main__':
    unittest.main()
