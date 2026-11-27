import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from lab.research.studies import pma_archive as pma


def zstd_tar(members: dict[str, bytes]) -> bytes:
    """A zstd-compressed tar of {name: payload}, as the archive is built (``tar | zstd``)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w') as tf:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
    sink = pa.BufferOutputStream()
    with pa.CompressedOutputStream(sink, 'zstd') as out:
        out.write(raw.getvalue())
    return sink.getvalue().to_pybytes()


def parquet_bytes(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), buf)
    return buf.getvalue()


class MemberFilter(unittest.TestCase):
    def test_keeps_only_the_kalshi_tree(self):
        self.assertEqual(str(pma.safe_member_path('data/kalshi/trades/t_1.parquet')), 'trades/t_1.parquet')
        self.assertIsNone(pma.safe_member_path('data/polymarket/trades/t_1.parquet'))
        self.assertIsNone(pma.safe_member_path('data/kalshi'))
        self.assertIsNone(pma.safe_member_path('data/kalshi/'))

    def test_skips_appledouble_and_escapes(self):
        self.assertIsNone(pma.safe_member_path('data/kalshi/trades/._t_1.parquet'))
        self.assertIsNone(pma.safe_member_path('data/kalshi/../../etc/passwd'))
        self.assertIsNone(pma.safe_member_path('/data/kalshi/markets/m.parquet'))


class Extract(unittest.TestCase):
    def test_extracts_kalshi_files_with_hashes_and_stops_after_the_tree(self):
        markets = pd.DataFrame({'ticker': ['A', 'A', 'B'], 'result': ['yes', 'yes', 'no'],
                                '_fetched_at': pd.to_datetime(['2025-01-01', '2025-02-01', '2025-01-01'], utc=True),
                                'volume': [1, 5, 2]})
        trades = pd.DataFrame({'trade_id': ['t1', 't2', 't2', 't3'], 'ticker': ['A', 'B', 'B', 'A'],
                               'yes_price': [40, 60, 60, 45], 'taker_side': ['yes', 'no', 'no', 'yes'],
                               'count': [1, 2, 2, 3],
                               'created_time': pd.to_datetime(['2025-01-02', '2025-01-01', '2025-01-01',
                                                               '2025-01-01'], utc=True)})
        blob = zstd_tar({
            'data/polymarket/trades/p.parquet': b'not kalshi',
            'data/kalshi/markets/._m.parquet': b'appledouble',
            'data/kalshi/markets/m.parquet': parquet_bytes(markets),
            'data/kalshi/trades/t.parquet': parquet_bytes(trades),
            'data/zzz/after.bin': b'x',
        })
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = []
            files = pma.extract(io.BytesIO(blob), root / 'kalshi', logs.append)
            self.assertEqual(sorted(f['path'] for f in files), ['markets/m.parquet', 'trades/t.parquet'])
            self.assertTrue(all(len(f['sha256']) == 64 and f['bytes'] > 0 for f in files))
            self.assertFalse((root / 'kalshi' / 'markets' / '._m.parquet').exists())
            self.assertTrue(any('stopping the stream early' in line for line in logs))
            # readers: one row per ticker (latest snapshot), trades deduplicated and time-ordered per ticker
            m = pma.markets(root=root)
            self.assertEqual(m.set_index('ticker')['volume'].to_dict(), {'A': 5, 'B': 2})
            t = pma.trades(['A'], root=root)
            self.assertEqual(t['trade_id'].tolist(), ['t3', 't1'])
            self.assertEqual(len(pma.trades(root=root)), 3)

    def test_readers_explain_a_missing_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                pma.markets(root=Path(tmp))
            self.assertIn('fetch', json.dumps(pma.info(root=Path(tmp))))


if __name__ == '__main__':
    unittest.main()
