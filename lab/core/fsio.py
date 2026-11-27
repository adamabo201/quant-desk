"""One atomic file write for the desk's state and cache files (#2186).

A write goes to a temporary file of its own beside the target (pid, thread, a per-process counter and a random token:
never a name another write holds), then ``os.replace`` renames it over the target. A crash or a failed write leaves
the previous file whole, overlapping writers each land a whole file (the last rename wins), and the temporary file
is removed when the write fails. Temporary names start with ``.<name>.`` and end in ``TMP_SUFFIX``, so a sweeper can
find the ones a crash between the write and the rename left behind.

``fsync=True`` (the default) flushes the file to disk before the rename; callers that never did pass ``fsync=False``.
"""
from __future__ import annotations

import itertools
import json
import os
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

TMP_SUFFIX = '.tmp'
_SEQ = itertools.count()


def tmp_path(path: Path) -> Path:
    """A temporary name beside ``path`` that no other write can hold."""
    return path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.{next(_SEQ)}.'
                          f'{secrets.token_hex(4)}{TMP_SUFFIX}')


@contextmanager
def atomic_path(path: str | os.PathLike, *, fsync: bool = True) -> Iterator[Path]:
    """Yield a temporary path to write ``path``'s new content to; on a clean exit it is renamed over ``path``, on an
    exception it is removed and the exception propagates. For writers that stream (a download, ``to_parquet``)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_path(path)
    try:
        yield tmp
        if fsync:
            fd = os.open(tmp, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_atomic(path: str | os.PathLike, data: str | bytes, *, fsync: bool = True) -> None:
    """Write ``data`` (text as UTF-8, or bytes) to ``path`` atomically."""
    blob = data.encode('utf-8') if isinstance(data, str) else data
    with atomic_path(path, fsync=False) as tmp:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, 'wb') as f:
            f.write(blob)
            if fsync:
                f.flush()
                os.fsync(f.fileno())


def write_json_atomic(path: str | os.PathLike, doc, *, fsync: bool = True, **dumps) -> None:
    """``json.dumps(doc, **dumps)`` written to ``path`` atomically."""
    write_atomic(path, json.dumps(doc, **dumps), fsync=fsync)
