"""Tests never write the real live journal (#55). The trader keeps its journal in the repo's ``data/live``
(``lab/trading/live.py`` STATE_DIR, and every other ``lab`` path that defaults to it unless ``LAB_LIVE_DIR`` is set:
activity.jsonl, ledger.sqlite, scanners.sqlite, ...). A test that ran an executing path without redirecting it overwrote a
developer's local journal, and two suite runs at once raced on ``state.json.tmp``.

``install()`` does four things:

* When no ``lab`` module has been imported yet, it points ``LAB_LIVE_DIR`` at a temporary directory of this process
  (removed at exit), so every live path the ``lab`` modules read from it lands there and each run has its own. A
  suite that imports ``lab`` first keeps its setting: tests/terminal/test_service.py imports service, which sets
  LAB_LIVE_DIR from DESK_DATA_DIR, and switching it halfway would split the modules across two directories.
* An audit hook (``sys.addaudithook``) refuses every write under the repo's ``data/live``: opening a file to write,
  create or append, rename/replace, remove, mkdir/rmdir, utime, truncate, chmod, link/symlink, shutil.rmtree, and
  sqlite3.connect unless the URI is read-only. The write raises PermissionError (as a read-only disk would), is
  recorded with the stack that made it, and fails the test that was running at cleanup, even when the code under
  test swallows the error or the write came from a thread the test started. Reads stay allowed.
* It notes the tests that wrote into the run's shared temporary directory instead of their own (the real journal is
  safe, but those tests share state), prints their count at exit, and lists them with ``FSGUARD_REPORT=1``.
* It fails the test during which a ``lab`` module that keeps ``LAB_LIVE_DIR`` from its import (``LATCHED``) was first
  imported while ``LAB_LIVE_DIR`` was not the run's temporary directory: a test had patched it to its own directory,
  and the module would keep that one (removed with the test) for the rest of the run. tests/test_alerts_job.py did that
  through ``service.health``, so ``-m unittest tests.test_alerts_job tests.test_fsguard`` failed while each alone passed.
  A test module that patches ``LAB_LIVE_DIR`` calls ``pin_live_paths()`` at import, before any patch.

The hook sees this process only: a subprocess a test starts inherits LAB_LIVE_DIR but not the hook.
``tests/__init__.py`` installs it for the whole ``tests`` package; the service suite gets it through
``from tests import netguard``.
"""
from __future__ import annotations

import atexit
import errno
import importlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import traceback
import unittest
from urllib.parse import unquote

REPO = Path(__file__).resolve().parents[1]
LIVE = REPO / 'data' / 'live'  # the real journal: lab/trading/live.py STATE_DIR without LAB_LIVE_DIR
_ROOTS = tuple({os.path.abspath(LIVE), os.path.realpath(LIVE)})
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
# event -> (position of a path it changes, position of that path's dir_fd or None). os.replace raises os.rename and
# os.unlink raises os.remove. A path relative to a real dir_fd (shutil.rmtree's walk below its top) is not resolved;
# the top itself is checked.
_EVENTS = {'open': ((0, None),), 'os.rename': ((0, 2), (1, 3)), 'os.remove': ((0, 1),), 'os.rmdir': ((0, 1),),
           'os.mkdir': ((0, 2),), 'os.utime': ((0, 3),), 'os.truncate': ((0, None),), 'os.chmod': ((0, 2),),
           'os.link': ((1, 3),), 'os.symlink': ((1, 2),), 'shutil.rmtree': ((0, 1),), 'sqlite3.connect': ((0, None),)}
_CREATES = {'open', 'os.rename', 'os.mkdir', 'sqlite3.connect'}  # what counts as writing into the shared directory
# Every lab path that reads LAB_LIVE_DIR once, at import, and keeps it (grep LAB_LIVE_DIR lab/; lab/core/backup.py
# and lab/core/notifications.py read it on each call): module -> its path attributes. probe.STATE_DIR is
# live's.
LATCHED = {'lab.trading.live': ('STATE_DIR',), 'lab.trading.probe': ('STATE_DIR',), 'lab.core.activity': ('LOG',), 'lab.accounting.ledger': ('DB',),
           'lab.scanners.engine': ('DB',), 'lab.desk.brief': ('STATE',), 'lab.analyst.documents': ('STATE',),
           'lab.desk.book': ('LIVE_DIR', 'HISTORY_DIR'), 'lab.trading.perps': ('LIVE_DIR',), 'lab.predmarkets.forecast_feed': ('STATE',),
           'lab.marketdata.board': ('DB',), 'lab.marketdata.fills': ('DB',)}

_lock = threading.Lock()
_local = threading.local()
_attempts: list[str] = []
_latched: list[str] = []
_shared: dict[str, set[str]] = {}
_current: str | None = None
_scratch: str | None = None
_installed = False


def _resolve(p) -> tuple[str, ...]:
    """The absolute and the symlink-resolved form of a path argument; () for file descriptors and non-paths."""
    if p is None or isinstance(p, int):
        return ()
    try:
        s = os.fsdecode(os.fspath(p))
    except TypeError:
        return ()
    if not s or s == ':memory:':
        return ()
    a = os.path.abspath(s)
    return (a, os.path.realpath(a))


def _under(path: str, roots) -> bool:
    return any(path == r or path.startswith(r + os.sep) for r in roots)


def protected(path) -> bool:
    """True when ``path`` is the repo's data/live or inside it (after resolving symlinks)."""
    return any(_under(p, _ROOTS) for p in _resolve(path))


def _targets(event: str, args: tuple) -> list:
    """The paths the event changes: none for a read."""
    if event == 'open':
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        writes = (isinstance(mode, str) and any(c in mode for c in 'wax+')) or (isinstance(flags, int) and flags & _WRITE_FLAGS)
        return [path] if writes else []
    if event == 'sqlite3.connect':
        db = args[0] if args else None
        if isinstance(db, str) and db.startswith('file:'):  # a URI: file:/path?mode=ro
            path, _, query = db[5:].partition('?')
            if 'mode=ro' in query.split('&') or 'immutable=1' in query.split('&'):
                return []
            if path.startswith('//'):  # file://host/path
                path = '/' + path[2:].partition('/')[2]
            return [unquote(path)]
        return [db]
    out = []
    for i, fd in _EVENTS[event]:
        path = args[i] if i < len(args) else None
        dir_fd = args[fd] if fd is not None and fd < len(args) else None
        if isinstance(dir_fd, int) and dir_fd >= 0 and isinstance(path, (str, bytes)) and not os.path.isabs(path):
            continue
        out.append(path)
    return out


def _check(event: str, args: tuple) -> str | None:
    """Record the event; return the protected path it would change (the caller refuses it), else None."""
    try:
        paths = [r for t in _targets(event, args) if (r := _resolve(t))]
    except Exception as e:  # fail closed: an unresolvable write event is recorded as an attempt, never silently allowed
        with _lock:
            _attempts.append(f'{event} (guard could not resolve its target: {type(e).__name__}) from '
                             f'{threading.current_thread().name}')
        return None
    for resolved in paths:
        if any(_under(p, _ROOTS) for p in resolved):
            stack = ''.join(traceback.format_stack(limit=14)[:-2])
            with _lock:
                _attempts.append(f'{event} {resolved[0]!r} from {threading.current_thread().name}\n{stack}')
            return resolved[0]
    scratch = _scratch
    if scratch and event in _CREATES:
        for resolved in paths:
            inside = [p for p in resolved if p != scratch and _under(p, (scratch,))]
            if inside:
                with _lock:
                    _shared.setdefault(_current or '(outside a test)', set()).add(os.path.relpath(inside[0], scratch))
    return None


def _hook(event, args):
    try:
        if event not in _EVENTS or getattr(_local, 'busy', False):
            return
    except Exception:
        return
    _local.busy = True  # formatting the stack reads source files: those opens must not come back here
    try:
        refused = _check(event, args)
    finally:
        _local.busy = False
    if refused:
        raise PermissionError(errno.EACCES, f'tests.fsguard: {event} under the real live journal (data/live) is '
                                            'disabled in tests; patch live.STATE_DIR or the module path to a temp dir',
                              refused)


class _FirstImports:
    """A meta path finder that finds nothing: it notes each ``LATCHED`` module imported while LAB_LIVE_DIR is not the
    run's temporary directory (the import system asks the finders only for a module not yet in sys.modules)."""

    def find_spec(self, name, path=None, target=None):
        scratch = _scratch
        if scratch and name in LATCHED:
            env = os.environ.get('LAB_LIVE_DIR')
            if env is None or os.path.realpath(env) != scratch:
                with _lock:
                    _latched.append(f'{name} imported with LAB_LIVE_DIR={env!r} during {_current or "(outside a test)"}')
        return None


def _redirect() -> str | None:
    """Point LAB_LIVE_DIR at a fresh temporary directory, unless a lab module already read it."""
    if any(m == 'lab' or m.startswith('lab.') for m in list(sys.modules)):
        return None
    path = os.path.realpath(tempfile.mkdtemp(prefix='desk-tests-live-'))
    os.environ['LAB_LIVE_DIR'] = path
    return path


def _at_exit() -> None:
    global _scratch
    root, _scratch = _scratch, None  # stop noting writes before the directory is removed
    with _lock:
        shared = {t: sorted(files) for t, files in _shared.items()}
    if shared:
        head = (f'tests.fsguard: {len(shared)} test(s) wrote live state into the run\'s shared temporary LAB_LIVE_DIR, '
                'not their own temp dir (the real journal is safe; they share state with each other)')
        if os.environ.get('FSGUARD_REPORT') == '1':
            head += ':\n' + '\n'.join(f'  {t}: {", ".join(files[:4])}' for t, files in sorted(shared.items()))
        else:
            head += '. FSGUARD_REPORT=1 lists them.'
        sys.stderr.write(head + '\n')
    if root:
        shutil.rmtree(root, ignore_errors=True)


def install() -> None:
    """Redirect LAB_LIVE_DIR (see above), add the hook (idempotent) and make every unittest test fail if it wrote
    under data/live."""
    global _installed, _scratch
    if _installed:
        return
    _installed = True
    _scratch = _redirect()
    atexit.register(_at_exit)
    sys.addaudithook(_hook)
    if _scratch:
        sys.meta_path.insert(0, _FirstImports())

    # Every TestCase checks at cleanup, as tests/netguard.py does (_callSetUp is the hook unittest has used since
    # 3.8; without it the guard still refuses, it just cannot fail the test).
    call_set_up = getattr(unittest.TestCase, '_callSetUp', None)
    if call_set_up is not None:
        def _callSetUp(self):
            global _current
            reset()
            self.addCleanup(_check_test, self, _current)  # a test run inside a test hands the name back
            _current = self.id()
            call_set_up(self)
        unittest.TestCase._callSetUp = _callSetUp


def pin_live_paths() -> list[tuple[str, Path]]:
    """Import every ``LATCHED`` module now, so each keeps the LAB_LIVE_DIR set at this moment, and return their paths as
    (``module.ATTR``, path). A test module that patches LAB_LIVE_DIR calls this at import, before any patch: a module
    its code under test imported first inside the patch would keep the test's directory for the rest of the run."""
    out = []
    for name, attrs in LATCHED.items():
        module = importlib.import_module(name)
        out += [(f'{name.rpartition(".")[2]}.{attr}', getattr(module, attr)) for attr in attrs]
    return out


def scratch() -> str | None:
    """This run's temporary LAB_LIVE_DIR, or None when the suite kept its own."""
    return _scratch


def reset() -> None:
    with _lock:
        _attempts.clear()


def attempts() -> list[str]:
    with _lock:
        return list(_attempts)


def shared() -> dict[str, set[str]]:
    """Test id -> files it wrote into the run's shared temporary LAB_LIVE_DIR."""
    with _lock:
        return {t: set(files) for t, files in _shared.items()}


def forget(test_id: str) -> None:
    """Drop a test from the shared-directory note (the guard's own tests write there on purpose)."""
    with _lock:
        _shared.pop(test_id, None)


def _check_test(test: unittest.TestCase, outer: str | None) -> None:
    global _current
    seen = attempts()
    reset()
    with _lock:
        latched = list(_latched)
        _latched.clear()
    _current = outer
    problems = []
    if seen:
        problems.append(f'{len(seen)} write(s) under the real live journal {LIVE}; patch live.STATE_DIR (or the '
                        f'module\'s path) to a temp dir (tests/fsguard.py).\nFirst one: {seen[0]}')
    if latched:
        problems.append(f'{len(latched)} lab module(s) first imported while LAB_LIVE_DIR was not the run\'s {_scratch}; '
                        'each keeps that directory for the rest of the run. Call tests.fsguard.pin_live_paths() at the '
                        'top of the test module, before LAB_LIVE_DIR is patched (tests/fsguard.py).\n' + '\n'.join(latched))
    if problems:
        test.fail('\n'.join(problems))
