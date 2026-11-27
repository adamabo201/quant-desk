"""Build the research warehouse (ADR 0039): one DuckDB file on the owner's PC that answers desk and research questions in SQL.

Sources, each optional, all read-only:

* ``desk``: a directory holding the desk's SQLite files, normally a verified restore of the newest daily backup
  (``pull``). Every ``*.sqlite`` under it becomes a schema named after its file (``desk.sqlite`` -> ``desk``,
  ``ledger.sqlite`` -> ``ledger``), with each table copied whole. The copy goes through stdlib ``sqlite3`` (opened
  read-only, ``immutable`` when it has no write-ahead log, so a restored copy is never touched), not DuckDB's ``sqlite`` extension, which downloads at first use.
* ``cache``: the parquet bar cache (``lab.data.loaders.CACHE``), as the view ``market.bars``; it is read in place, never
  copied.
* ``results``: ``trials.jsonl`` as ``research.trials``, ``leaderboard.json``'s experiments as ``research.leaderboard``,
  and every ``*.json`` there as one row of ``research.results`` (name, body).

Then the saved views (``lab/warehouse/views/*.sql``, name order). A view's ``-- needs:`` line names the tables it reads;
when one is absent (a build without a desk backup) the view is skipped and reported. A view whose tables exist must
create, so a schema change that breaks one fails the build and its test.

The file is written beside the target and renamed over it only when complete: a failed build leaves the old warehouse.
Nothing here writes a file the service, the trader or the research gate reads.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
from pathlib import Path

from lab.paths import DATA_PROD, RESULTS, WAREHOUSE, WAREHOUSE_VIEWS

RESERVED = {'main', 'meta', 'market', 'research', 'ai', 'trading', 'ops', 'information_schema', 'pg_catalog', 'temp'}
SQLITE_SUFFIXES = ('.sqlite', '.sqlite3', '.db')
_NEEDS = re.compile(r'^--\s*needs:\s*(.+)$', re.M)
_IDENT = re.compile(r'[^a-z0-9_]')


def _duckdb():
    import duckdb  # requirements-test.txt: on the PC and in CI, never in the image
    return duckdb


def _schema_name(path: Path, taken: set[str]) -> str:
    name = _IDENT.sub('_', path.stem.lower()) or 'db'
    if name[0].isdigit() or name in RESERVED:
        name = f'src_{name}'
    base, n = name, 2
    while name in taken:
        name, n = f'{base}_{n}', n + 1
    taken.add(name)
    return name


def _column(values: list):
    """One column with a single type: numbers stay numbers, everything else (mixed, nested) becomes text."""
    present = [v for v in values if v is not None]
    if all(isinstance(v, bool) for v in present):
        return values
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present):
        return [None if v is None else float(v) for v in values] if any(isinstance(v, float) for v in present) else values
    if all(isinstance(v, bytes) for v in present):
        return values
    return [v if v is None or isinstance(v, str) else json.dumps(v, default=str, sort_keys=True) for v in values]


def _frame(rows: list[dict], columns: list[str] | None = None):
    import pandas as pd
    cols = columns if columns is not None else list(dict.fromkeys(k for r in rows for k in r))
    return pd.DataFrame({c: pd.Series(_column([r.get(c) for r in rows]), dtype=object) for c in cols}, columns=cols) \
        .infer_objects()


def _load(con, schema: str, table: str, rows: list[dict], columns: list[str] | None = None) -> int:
    con.execute(f'CREATE SCHEMA IF NOT EXISTS {schema}')
    frame = _frame(rows, columns)
    if frame.columns.empty:
        return 0
    con.register('_rows', frame)
    try:
        con.execute(f'CREATE TABLE {schema}."{table}" AS SELECT * FROM _rows')
    finally:
        con.unregister('_rows')
    return len(frame)


def sqlite_files(desk: Path) -> list[Path]:
    return sorted(p for p in Path(desk).rglob('*') if p.is_file() and not p.is_symlink() and p.suffix in SQLITE_SUFFIXES)


def _duck_type(declared: str) -> str | None:
    """The DuckDB type for a SQLite declared type, by SQLite's affinity rules; None (no type) lets the data decide."""
    d = (declared or '').upper()
    if not d:
        return None
    if 'INT' in d:
        return 'BIGINT'
    if any(k in d for k in ('CHAR', 'CLOB', 'TEXT')):
        return 'VARCHAR'
    if 'BLOB' in d:
        return 'BLOB'
    if any(k in d for k in ('REAL', 'FLOA', 'DOUB')):
        return 'DOUBLE'
    return 'DOUBLE' if any(k in d for k in ('NUMERIC', 'DECIMAL', 'BOOL')) else None


def _copy_sqlite(con, path: Path, schema: str) -> dict[str, int]:
    """Copy every table of one SQLite file into ``schema`` with its declared column types, so an empty table keeps
    them too. A value that does not fit its declared type (SQLite allows it outside STRICT tables) becomes NULL."""
    # immutable never touches the file, but it would skip a write-ahead log: a live file with one is opened plain read-only
    wal = path.with_name(path.name + '-wal').exists()
    src = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro{'' if wal else '&immutable=1'}", uri=True)
    counts = {}
    try:
        tables = [r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        con.execute(f'CREATE SCHEMA IF NOT EXISTS {schema}')
        for table in tables:
            info = [(r[1], _duck_type(r[2])) for r in src.execute(f'PRAGMA table_info("{table}")')]
            cur = src.execute(f'SELECT * FROM "{table}"')
            columns = [d[0] for d in cur.description]
            rows = [dict(zip(columns, r)) for r in cur]
            frame = _frame(rows, columns)
            types = dict(info)
            for c in columns:
                if types.get(c) is None:  # untyped: what the data holds, text when empty
                    kind = str(frame[c].dtype)
                    types[c] = 'BIGINT' if kind.startswith('int') else 'DOUBLE' if kind.startswith('float') else 'VARCHAR'
            con.execute(f'CREATE TABLE {schema}."{table}" ('
                        + ', '.join(f'"{c}" {types[c]}' for c in columns) + ')')
            if rows:
                con.register('_rows', frame)
                try:
                    con.execute(f'INSERT INTO {schema}."{table}" SELECT '
                                + ', '.join(f'TRY_CAST("{c}" AS {types[c]})' for c in columns) + ' FROM _rows')
                finally:
                    con.unregister('_rows')
            counts[table] = len(rows)
    finally:
        src.close()
    return counts


def _jsonl(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _load_results(con, results: Path) -> dict[str, int]:
    counts = {}
    trials = results / 'trials.jsonl'
    if trials.is_file():
        counts['research.trials'] = _load(con, 'research', 'trials', _jsonl(trials))
    docs = []
    for f in sorted(results.glob('*.json')):
        try:
            body = json.loads(f.read_text(encoding='utf-8'))
        except ValueError:
            continue
        docs.append({'name': f.stem, 'body': json.dumps(body, sort_keys=True)})
        if f.name == 'leaderboard.json' and isinstance(body, dict):
            rows = [e for e in body.get('experiments') or [] if isinstance(e, dict)]
            counts['research.leaderboard'] = _load(con, 'research', 'leaderboard', rows)
    if docs:
        counts['research.results'] = _load(con, 'research', 'results', docs, ['name', 'body'])
        con.execute('CREATE OR REPLACE VIEW research.results_json AS SELECT name, body::JSON AS body FROM research.results')
    return counts


def _bars_view(con, cache: Path) -> bool:
    files = sorted(Path(cache).glob('*.parquet'))
    if not files:
        return False
    con.execute('CREATE SCHEMA IF NOT EXISTS market')
    glob = (Path(cache).resolve() / '*.parquet').as_posix().replace("'", "''")
    con.execute(f"""CREATE VIEW market.bars AS
        SELECT regexp_extract(filename, '([^/\\\\]+)\\.parquet$', 1) AS symbol, CAST(date AS DATE) AS date,
               open, high, low, close, volume
        FROM read_parquet('{glob}', filename = true, union_by_name = true)""")
    return True


def views(folder: Path = WAREHOUSE_VIEWS) -> list[dict]:
    """The saved views: ``{name, file, about, needs, sql}``, in file-name order. ``about`` is the leading comment."""
    out = []
    for f in sorted(Path(folder).glob('*.sql')):
        sql = f.read_text(encoding='utf-8')
        head = []
        for ln in sql.splitlines():
            if not ln.startswith('--'):
                break
            if not _NEEDS.match(ln):
                head.append(ln[2:].strip())
        m = _NEEDS.search(sql)
        needs = [t.strip() for t in m.group(1).split(',') if t.strip()] if m else []
        out.append({'name': f.stem, 'file': f, 'about': ' '.join(head), 'needs': needs, 'sql': sql})
    return out


def _tables(con) -> set[str]:
    return {f'{s}.{t}' for s, t in con.execute(
        'SELECT table_schema, table_name FROM information_schema.tables').fetchall()}


def _apply_views(con, folder: Path) -> tuple[list[str], dict[str, list[str]]]:
    made, skipped = [], {}
    for v in views(folder):
        missing = [t for t in v['needs'] if t not in _tables(con)]
        if missing:
            skipped[v['name']] = missing
            continue
        schema = v['name'].split('.', 1)[0]
        con.execute(f'CREATE SCHEMA IF NOT EXISTS {schema}')
        con.execute(v['sql'])
        made.append(v['name'])
    return made, skipped


def build(out: Path = WAREHOUSE, desk: Path | None = None, cache: Path | None = None, results: Path = RESULTS,
          views_dir: Path = WAREHOUSE_VIEWS, backup_key: str | None = None, now: dt.datetime | None = None) -> dict:
    """Build the warehouse at ``out`` from scratch and return the report: ``{out, tables, views, skipped, sources}``."""
    duckdb = _duckdb()
    if cache is None:
        from lab.data.loaders import CACHE
        cache = CACHE
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f'{out.name}.building-{os.getpid()}')
    for stale in (tmp, tmp.with_name(tmp.name + '.wal')):
        stale.unlink(missing_ok=True)
    built_at = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec='seconds')
    tables: dict[str, int] = {}
    sources: list[dict] = []
    con = duckdb.connect(str(tmp))
    try:
        if desk is not None:
            taken: set[str] = set()
            for path in sqlite_files(Path(desk)):
                schema = _schema_name(path, taken)
                for table, n in _copy_sqlite(con, path, schema).items():
                    tables[f'{schema}.{table}'] = n
                sources.append({'kind': 'sqlite', 'name': schema, 'path': str(path), 'backup_key': backup_key})
        if _bars_view(con, Path(cache)):
            sources.append({'kind': 'parquet', 'name': 'market.bars', 'path': str(cache), 'backup_key': None})
        tables.update(_load_results(con, Path(results)))
        sources.append({'kind': 'results', 'name': 'research', 'path': str(results), 'backup_key': None})
        made, skipped = _apply_views(con, Path(views_dir))
        _load(con, 'meta', 'sources', [dict(s, built_at=built_at) for s in sources],
              ['kind', 'name', 'path', 'backup_key', 'built_at'])
        con.execute('CHECKPOINT')
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    con.close()
    os.replace(tmp, out)
    return {'out': str(out), 'built_at': built_at, 'tables': tables, 'views': made, 'skipped': skipped,
            'sources': sources}


# Windows drives under WSL (drvfs over 9p): a rename there gives the file a new inode, so the restore's check that the
# renamed name is still the file whose sha256 it checked (lab.core.backup ``_same_file``) refuses every file (#2891).
FOREIGN_FS = {'9p', 'drvfs', 'v9fs'}


def fs_type(path: Path, mounts: str | None = None) -> str:
    """The filesystem type of the mount holding ``path`` (the longest mount point that contains it), from
    ``/proc/mounts``; '' when that cannot be read (not Linux)."""
    if mounts is None:
        try:
            mounts = Path('/proc/mounts').read_text(encoding='utf-8')
        except OSError:
            return ''
    target, best = str(Path(path).absolute()), ('', '')
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        point = parts[1].replace('\\040', ' ')
        inside = target == point or target.startswith(point.rstrip('/') + '/')
        if inside and len(point) > len(best[0]):
            best = (point, parts[2])
    return best[1]


def restore_root(default: Path = DATA_PROD, mounts: str | None = None) -> Path:
    """Where ``pull`` restores: ``WAREHOUSE_RESTORE_ROOT`` when set, else ``default``, unless ``default`` is on a
    Windows drive under WSL (``FOREIGN_FS``), where the restore cannot verify its files: then ``~/desk-restore`` on
    the WSL filesystem."""
    if os.environ.get('WAREHOUSE_RESTORE_ROOT'):
        return Path(os.environ['WAREHOUSE_RESTORE_ROOT'])
    return Path.home() / 'desk-restore' if fs_type(default, mounts) in FOREIGN_FS else Path(default)


def pull(to_root: Path | None = None, tgt=None) -> tuple[Path, str]:
    """Restore the newest daily backup into ``to_root/<key stem>`` (``restore_root()`` when not given; verified by
    ``lab.core.backup.restore``) and return ``(dir, key)``. A directory holding a finished restore of that key is reused;
    a cut-off one is restored again. The bucket and token come from the environment
    (``BACKUP_GCS_BUCKET``, ``BACKUP_GCS_TOKEN``; docs/operations/local-pc.md "Research warehouse")."""
    from lab.core import backup
    to_root = restore_root() if to_root is None else to_root
    tgt = tgt if tgt is not None else backup.target()
    if tgt is None:
        raise backup.BackupError('no backup target: export BACKUP_GCS_BUCKET and BACKUP_GCS_TOKEN '
                                 '(docs/operations/local-pc.md "Research warehouse")')
    days = sorted(backup.dailies(tgt), key=lambda r: r['key'])
    if not days:
        raise backup.BackupError('the backup target holds no daily archive')
    key = days[-1]['key']
    to = Path(to_root) / Path(key).name.split('.')[0]
    if not _restored(to, key):
        # The desk's state only: the warehouse reads no recorder day file, so their history is not downloaded (#3501).
        backup.restore(to, key=key, tgt=tgt, force=to.exists(), recorders=False)
    return to, key


def _restored(to: Path, key: str) -> bool:
    """True when ``to`` holds a finished restore of ``key``: its fence says ``restored`` (a cut-off one says ``restoring``)."""
    from lab.core import backup
    try:
        fence = json.loads((to / backup.FENCE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return fence.get('status') == 'restored' and fence.get('key') == key
