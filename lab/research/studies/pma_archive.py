"""Kalshi markets and trades from the Jon-Becker/prediction-market-analysis archive (MIT), as local Parquet.

    python -m lab.research.studies.pma_archive fetch [--accept-new]   # stream data.tar.zst (~36 GB), keep data/kalshi only
    python -m lab.research.studies.pma_archive info                   # provenance manifest and row counts

Source: https://github.com/Jon-Becker/prediction-market-analysis (MIT licence). Its ``make setup`` downloads one
zstd-compressed tar (``data.tar.zst``, Cloudflare R2) holding Kalshi and Polymarket Parquet files; schemas are in
that repo's ``docs/SCHEMAS.md``. We stream the tar once, decompress it with pyarrow's zstd codec (no new dependency)
and write only ``data/kalshi/**`` under ``DIR`` (``data/pma/`` next to the lab cache, git-ignored; ``LAB_PMA``
moves it). Nothing from the archive is committed.

Provenance: the archive is pinned by its ETag and Last-Modified (``ARCHIVE``). ``fetch`` refuses an archive whose
ETag differs unless ``--accept-new`` is given, and then the new ETag is recorded in the manifest; a study that
used the old files must bump ``PMA_DATA_VERSION`` and treat any re-run holdout under AGENTS.md's data-fix rule.
``manifest.json`` records the source URL, ETag, Last-Modified, the repo commit the schemas were read from, the
fetch time, every file with its size and SHA-256, and ``PMA_DATA_VERSION``.

Point-in-time caveats for studies (see docs/OPEN_SOURCE.md):
* ``markets`` rows are snapshots taken at ``_fetched_at`` (after settlement for settled markets), so ``yes_bid``,
  ``yes_ask``, ``last_price``, ``volume`` and ``open_interest`` are end-of-life values, never decision-time inputs.
* ``close_time`` of a market that closed early is its resolution time, which leaks the outcome if horizons are
  measured from it; anchor horizons on the scheduled expiry (``lab.predmarkets.kalshi``'s ``expected_expiration_time``).
* ``trades`` rows carry ``created_time`` and ``taker_side`` (the side the taker bought), so the tape shows what a
  taker actually paid; there are no quotes, and no queue positions for makers.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tarfile
import time
import urllib.request
from pathlib import Path, PurePosixPath

import pandas as pd

from lab.data import loaders as data
from lab.core.clock import now_iso as _now

SOURCE_URL = 'https://s3.jbecker.dev/data.tar.zst'
REPO = 'Jon-Becker/prediction-market-analysis'
REPO_LICENSE = 'MIT'
REPO_COMMIT = '7fbbb1ebefedf20ce8dda7fe4ee6ecb05e80e9d8'  # main on 2026-09-21, when the schemas were read
ARCHIVE = {'etag': '"18f290309fb5d12915d667fc5ee199e4-4294"', 'last_modified': 'Thu, 05 Feb 2026 19:28:50 GMT',
           'bytes': 36020641508}
# Bump when the local Kalshi files change (a new archive, a fixed extraction). Studies record the version they used.
PMA_DATA_VERSION = 1
KEEP_PREFIX = 'data/kalshi/'
DIR = Path(os.environ.get('LAB_PMA') or data.CACHE.parent / 'pma')
UA = {'User-Agent': 'research-desk/lab (pma archive)'}
CHUNK = 1 << 20


def kalshi_dir(root: Path | None = None) -> Path:
    return (root or DIR) / 'kalshi'


def manifest(root: Path | None = None) -> dict:
    path = (root or DIR) / 'manifest.json'
    return json.loads(path.read_text()) if path.exists() else {}


def safe_member_path(name: str) -> PurePosixPath | None:
    """The path under ``data/kalshi/`` to keep for a tar member name, or None to skip it.

    Skips everything outside the Kalshi tree, macOS AppleDouble files (``._*``) and any name that could
    escape the target directory (absolute paths, ``..``)."""
    p = PurePosixPath(name)
    if p.is_absolute() or '..' in p.parts:
        return None
    s = str(p)
    if not s.startswith(KEEP_PREFIX) or p.name.startswith('._'):
        return None
    rel = PurePosixPath(s[len(KEEP_PREFIX):])
    return rel if rel.parts else None


class _Reader:
    """File-like wrapper so tarfile's stream mode can read a pyarrow input stream."""

    def __init__(self, stream):
        self.stream = stream

    def read(self, n: int = -1) -> bytes:
        return self.stream.read(n if n and n > 0 else CHUNK)


def extract(fileobj, dest: Path, log=print) -> list[dict]:
    """Extract the Kalshi members of a zstd tar stream into ``dest`` (staging). Returns the file records."""
    import pyarrow as pa  # pinned in requirements.txt; its zstd codec decompresses the stream

    stream = pa.CompressedInputStream(pa.PythonFile(fileobj, mode='r'), 'zstd')
    files, seen_kalshi, t0 = [], False, time.time()
    with tarfile.open(fileobj=_Reader(stream), mode='r|') as tf:
        for n, member in enumerate(tf, 1):
            rel = safe_member_path(member.name)
            if member.name.startswith(KEEP_PREFIX):
                seen_kalshi = True
            elif seen_kalshi and not member.name.rstrip('/') == KEEP_PREFIX.rstrip('/'):
                log(f'left the Kalshi tree at member {n} ({member.name}); stopping the stream early')
                break
            if rel is None or not member.isfile():
                if n % 5000 == 0:
                    log(f'{n} members read, {time.time() - t0:.0f}s')
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            h, size = hashlib.sha256(), 0
            src = tf.extractfile(member)
            with open(out, 'wb') as f:
                while chunk := src.read(CHUNK):
                    f.write(chunk)
                    h.update(chunk)
                    size += len(chunk)
            files.append({'path': str(rel), 'bytes': size, 'sha256': h.hexdigest()})
            if len(files) % 200 == 0:
                log(f'{len(files)} Kalshi files kept, {time.time() - t0:.0f}s')
    return files


def head() -> dict:
    req = urllib.request.Request(SOURCE_URL, method='HEAD', headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return {'etag': r.headers.get('ETag'), 'last_modified': r.headers.get('Last-Modified'),
                'bytes': int(r.headers.get('Content-Length') or 0)}


def fetch(accept_new: bool = False, root: Path | None = None, log=print) -> dict:
    """Stream the archive once and keep its Kalshi Parquet files under ``root`` (default ``DIR``)."""
    root = root or DIR
    remote = head()
    if remote['etag'] != ARCHIVE['etag'] and not accept_new:
        raise SystemExit(f"archive changed: ETag {remote['etag']} (last modified {remote['last_modified']}) "
                         f"vs pinned {ARCHIVE['etag']}; re-run with --accept-new and bump PMA_DATA_VERSION")
    staging = root / '.staging'
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    log(f"streaming {SOURCE_URL} ({remote['bytes'] / 1e9:.1f} GB compressed); keeping {KEEP_PREFIX}**")
    with urllib.request.urlopen(urllib.request.Request(SOURCE_URL, headers=UA), timeout=120) as r:
        files = extract(r, staging, log)
    if not files:
        raise SystemExit('no Kalshi files in the archive; nothing replaced')
    final = kalshi_dir(root)
    shutil.rmtree(final, ignore_errors=True)
    staging.rename(final)
    doc = {'source_url': SOURCE_URL, 'repo': REPO, 'license': REPO_LICENSE, 'repo_commit': REPO_COMMIT,
           'archive': remote, 'pinned_archive': ARCHIVE, 'fetched_at': _now(),
           'pma_data_version': PMA_DATA_VERSION, 'kept': KEEP_PREFIX, 'files': files,
           'bytes': sum(f['bytes'] for f in files)}
    (root / 'manifest.json').write_text(json.dumps(doc, indent=1) + '\n')
    log(f"kept {len(files)} files, {doc['bytes'] / 1e9:.2f} GB, in {final}")
    return doc


# ---------------------------------------------------------------- readers

def _dataset(kind: str, root: Path | None = None):
    import pyarrow.dataset as ds

    path = kalshi_dir(root) / kind
    if not path.exists():
        raise FileNotFoundError(f'{path} is missing: run python -m lab.research.studies.pma_archive fetch')
    return ds.dataset(str(path), format='parquet')


def markets(columns: list[str] | None = None, root: Path | None = None) -> pd.DataFrame:
    """Kalshi markets, one row per ticker (the latest ``_fetched_at`` snapshot when a ticker repeats)."""
    cols = None if columns is None else list(dict.fromkeys([*columns, 'ticker', '_fetched_at']))
    df = _dataset('markets', root).to_table(columns=cols).to_pandas()
    df = df.sort_values('_fetched_at').drop_duplicates('ticker', keep='last')
    return df[columns] if columns is not None else df.reset_index(drop=True)


def trades(tickers=None, columns: list[str] | None = None, root: Path | None = None) -> pd.DataFrame:
    """Kalshi trades, optionally for a set of tickers, sorted by ``created_time`` (duplicates by trade_id dropped)."""
    import pyarrow.compute as pc

    flt = pc.field('ticker').isin(sorted(set(tickers))) if tickers is not None else None
    cols = None if columns is None else list(dict.fromkeys([*columns, 'trade_id', 'ticker', 'created_time']))
    df = _dataset('trades', root).to_table(columns=cols, filter=flt).to_pandas()
    df = df.drop_duplicates('trade_id').sort_values(['ticker', 'created_time'], kind='stable')
    return df.reset_index(drop=True) if columns is None else df[cols].reset_index(drop=True)


def info(root: Path | None = None) -> dict:
    doc = manifest(root)
    out = {k: doc.get(k) for k in ('source_url', 'repo', 'license', 'repo_commit', 'fetched_at',
                                   'pma_data_version', 'bytes')}
    out['archive'] = doc.get('archive')
    out['files'] = len(doc.get('files') or [])
    for kind in ('markets', 'trades'):
        try:
            out[f'{kind}_rows'] = _dataset(kind, root).count_rows()
        except FileNotFoundError as e:
            out[f'{kind}_rows'] = str(e)
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.pma_archive')
    sub = ap.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('fetch')
    f.add_argument('--accept-new', action='store_true', help='accept an archive whose ETag differs from the pin')
    sub.add_parser('info')
    args = ap.parse_args(argv)
    if args.cmd == 'fetch':
        fetch(args.accept_new)
    print(json.dumps(info(), indent=1, default=str))


if __name__ == '__main__':
    main()
