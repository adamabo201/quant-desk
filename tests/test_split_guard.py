"""The split guard (#2491): lab/trading/live.py and
terminal/service.py may move code into sibling parts (``lab/trading/live_*.py``, ``terminal/view_*.py``) only so that
every test patch still reaches the code it was written for, and every caller still finds every name.

A test that patches ``live.X`` replaces the binding in live's namespace only. A function moved to a part looks its
globals up in the part, so a patch on ``live.X`` no longer reaches a moved caller that reads ``X`` bare: most such
tests fail loudly, but one that asserts "nothing happened" passes while testing nothing. The checks:

(a) every patch target in ``tests/`` and ``ops/tests/`` (``patch.object(<alias>, 'X')``, ``patch('<dotted>.X')``,
    ``patch.multiple(<alias>, X=...)``, with or without ``mock.``), the alias resolved from the file's own imports,
    on a parent or on one of its parts (a rule 7 retarget, so ``ALLOW`` can name it);
    the ones it cannot resolve are printed (``python -m tests.test_split_guard``) and listed in ``UNRESOLVED``;
(b) moved caller: no part of a family reads a patched name as a bare global while binding it (plan rule 2), unless
    ``(test id, module, name)`` is in ``ALLOW`` with its reason (rule 7);
(c) surface: every name in ``tests/split_surface/<family>.txt`` (develop's module names when the guard was written,
    modules left out) still resolves on the parent module;
(d) stale copy: no part rebinds with ``global`` a name its parent binds back;
(e) import order: each part imported first, then its parent, resolves every surface name; a part's module-level
    code never reads the parent, and parts never import each other;
(f) logger: every live part logs as ``lab.trading.live`` (rule 4: ``assertLogs('lab.trading.live')`` and the
    production log filters keep matching);
(g) service leaves: no ``terminal/view_*.py`` imports ``service`` or reaches ``sys.modules`` (rule 5: service runs
    as ``__main__``, so a part importing it would load a second copy);
(h) the guard's own self-test plants a moved caller, a ``global`` and a top import in a synthetic family and shows
    (b), (d) and (e) fail on them and pass without them.

Regenerate a surface file only for a name removed on purpose: ``python -m tests.test_split_guard --write-surface``.
"""
from __future__ import annotations

import ast
import dataclasses
from dataclasses import dataclass
import os
import re
from pathlib import Path
import shutil
import subprocess
import symtable
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
# Parent module -> the glob of its parts (plan rules 1 and 5).
FAMILIES = {'lab.trading.live': 'lab/trading/live_*.py', 'service': 'terminal/view_*.py'}
BASES = {'lab.trading.live': 'lab/trading/live.py', 'service': 'terminal/service.py'}
SURFACES = {'lab.trading.live': 'tests/split_surface/live.txt', 'service': 'tests/split_surface/service.txt'}
# Spellings of the same module: tests import terminal/service.py as the top-level ``service``.
SPELLINGS = {'terminal.service': 'service'}
LOGGER = 'lab.trading.live'
# (test id, parent module, name) -> why the patch may miss a moved caller (plan rule 7); a risk reviewer reads it.
ALLOW: dict[tuple[str, ...], str] = {   # (test id, module, name), or with a fourth item: that one part file only
    ('tests/test_fill_splits.py::CaptureNeverTouchesTheOrder::test_helpers_never_raise_and_the_read_is_returned_unchanged',
     'lab.trading.live_fills', 'datetime'):
        'L3: breaks the clock of _capture_now, which moved to live_fills.py with its own datetime import; the patch '
        'targets the part, the only module whose datetime that function reads (rule 7)',
    # S1: the test freezes service.datetime for the session summary's clock, which stays in service.py. These two parts
    # only parse stamps (datetime.fromisoformat, .replace, .astimezone): none reads the clock. Per part, so a later
    # part that does read the clock is still flagged.
    ('tests/desk/test_session_summary.py::Service::setUp', 'service', 'datetime', 'view_common.py'):
        'S1: _when and _utc_at parse a stamp; no clock read, so the frozen clock is not theirs to see',
    ('tests/desk/test_session_summary.py::Service::setUp', 'service', 'datetime', 'view_lists.py'):
        'S1: since_param, order_since and kalshi_orders_since parse a stamp; no clock read',
    ('tests/desk/test_session_summary.py::Service::setUp', 'service', 'datetime', 'view_day.py'):
        'S3: the day code is handed its times (as_of, since, a position row) and builds session closes from them with '
        'datetime.combine and fromisoformat; no clock read',
    ('tests/desk/test_session_summary.py::Service::setUp', 'service', 'datetime', 'view_desk.py'):
        'S4: crypto_bar and us_bar build a bar\'s close from its date (strptime, the datetime constructor); no clock read',
    ('tests/desk/test_session_summary.py::Service::setUp', 'service', 'datetime', 'view_public.py'):
        'S6: the public record parses the dates of valuations, holdouts and scores; public_record, which reads the '
        'clock, stays in service.py and hands its time down',
    ('tests/desk/test_session_summary.py::Service::setUp', 'service', 'datetime', 'view_now.py'):
        '#3390: view_now.py reads the clock where a caller hands it no time, so setUp freezes view_now.datetime with '
        'the same clock (rule 7); test_the_frozen_clock_reaches_the_moved_readers fails without that patch',
}
# Patch calls on a family module whose name the AST cannot read, keyed '<test id> <call>' (no line number, so an edit
# elsewhere in the file keeps the key): the names it patches, read by hand, which (b) then checks like any other.
UNRESOLVED: dict[str, tuple[str, ...]] = {
    # the loop `for stub in (('explain', ...), ('_cadence', ...))` in test_the_cadence_panel_is_display_only
    'tests/trading/test_live.py::CryptoTrendCadenceIsDisplayOnly::session patch.object(live, *stub)':
        ('explain', '_cadence'),
}
TEST_ROOTS = ('tests', 'ops/tests')


@dataclass(frozen=True)
class Family:
    module: str              # the parent's import name: 'lab.trading.live', 'service'
    base: Path               # the parent's file
    parts: tuple[Path, ...]  # its sibling parts
    root: Path               # the sys.path entry the parts' module names are relative to
    alias: str               # the name a part binds its parent to ('live'); a leaf family's parts bind none
    leaf: bool               # service: parts never import the parent
    sys_path: tuple[Path, ...]

    def part_module(self, path: Path) -> str:
        return '.'.join(path.relative_to(self.root).with_suffix('').parts)


def families(root: Path = ROOT) -> dict[str, Family]:
    return {
        'lab.trading.live': Family('lab.trading.live', root / BASES['lab.trading.live'],
                                   tuple(sorted(root.glob(FAMILIES['lab.trading.live']))), root, 'live', False,
                                   (root,)),
        'service': Family('service', root / BASES['service'], tuple(sorted(root.glob(FAMILIES['service']))),
                          root / 'terminal', 'service', True, (root / 'terminal', root)),
    }


# ---------------------------------------------------------------------------------------------------------- (a)
@dataclass(frozen=True)
class Target:
    test: str     # 'tests/x.py::Class::test_y'
    module: str   # the patched module, spelled as FAMILIES' key when it is a family's
    name: str
    where: str    # 'tests/x.py:12'


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Local name -> dotted module or attribute it is bound to by an import (or a plain ``x = <alias>``)."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    out[a.asname] = a.name
                else:
                    out[a.name.split('.')[0]] = a.name.split('.')[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                out[a.asname or a.name] = f'{node.module}.{a.name}'
    for node in ast.walk(tree):  # second pass: plain re-bindings of an imported module (``trader = live``)
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            d = _dotted(node.value, out)
            if d and _spelled(d) in FAMILIES:
                out.setdefault(node.targets[0].id, d)
    return out


def _spelled(dotted: str) -> str:
    return SPELLINGS.get(dotted, dotted)


def _part_of(module: str) -> bool:
    """Whether ``module`` is a part of a family (``lab.trading.live_fills``, ``view_lists``): a patch on it is a rule 7
    retarget, which joins the census so that its ``ALLOW`` entry names a patch that exists."""
    for parent, glob in FAMILIES.items():
        package, prefix = parent.rpartition('.')[0], Path(glob).name.split('*')[0]
        if re.fullmatch(re.escape(f'{package}.{prefix}' if package else prefix) + r'\w+', module):
            return True
    return False


def _dotted(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value, aliases)
        return f'{base}.{node.attr}' if base else None
    return None


def _kind(func: ast.AST, aliases: dict[str, str]) -> str | None:
    d = _dotted(func, aliases) or ''
    for kind in ('patch.object', 'patch.multiple', 'patch'):
        if d == f'unittest.mock.{kind}' or d == f'mock.{kind}' or d.endswith(f'.mock.{kind}'):
            return kind
    return None


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _strs(node: ast.AST) -> list[str] | None:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return [e.value for e in node.elts]
    return None


def _loop_values(name: str, node: ast.AST, parents) -> list[str] | None:
    """The constant strings ``name`` takes in an enclosing ``for name in (...)`` or comprehension, else None."""
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == name:
            return _strs(node.iter)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for g in node.generators:
                if isinstance(g.target, ast.Name) and g.target.id == name:
                    return _strs(g.iter)
    return None


def _dict_keys(name: str, node: ast.AST, parents) -> list[str] | None:
    """The keys of ``name = {...}`` / ``{k: ... for k in (...)}`` in the enclosing function, else None."""
    scope = node
    while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
        scope = parents[scope]
    for n in ast.walk(scope):
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
            v = n.value
            if isinstance(v, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str)
                                               for k in v.keys):
                return [k.value for k in v.keys]
            if (isinstance(v, ast.DictComp) and isinstance(v.key, ast.Name) and len(v.generators) == 1
                    and isinstance(v.generators[0].target, ast.Name) and v.generators[0].target.id == v.key.id):
                return _strs(v.generators[0].iter)
    return None


def _test_id(rel: str, node: ast.AST, parents) -> str:
    names = []
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
    return '::'.join([rel, *reversed(names)])


def _string_target(s: str) -> tuple[str, str] | None:
    for spelling in (*FAMILIES, *SPELLINGS):
        if s.startswith(spelling + '.') and '.' not in s[len(spelling) + 1:]:
            return _spelled(spelling), s[len(spelling) + 1:]
    return None


def patch_targets(path: Path, root: Path = ROOT) -> tuple[list[Target], list[tuple[str, str]]]:
    """Every patch of a module attribute in one test file, and the patch calls on a family it cannot read."""
    rel = path.relative_to(root).as_posix()
    tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
    aliases, parents = _aliases(tree), _parents(tree)
    found: list[Target] = []
    unresolved: list[tuple[str, str]] = []  # ('<test id> <call>', module)
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        kind = _kind(call.func, aliases)
        if not kind or not call.args:
            continue
        where, test = f'{rel}:{call.lineno}', _test_id(rel, call, parents)

        def add(module, names, _where=where, _test=test):
            found.extend(Target(_test, module, n, _where) for n in names)
        first = call.args[0]
        if kind == 'patch':
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                hit = _string_target(first.value)
                if hit:
                    add(hit[0], [hit[1]])
            else:
                hit = next((_spelled(sp) for n in ast.walk(first) if isinstance(n, ast.Constant)
                            and isinstance(n.value, str) for sp in (*FAMILIES, *SPELLINGS)
                            if n.value.startswith(sp + '.')), None)
                if hit:
                    unresolved.append((f'{test} patch({ast.unparse(first)})', hit))
            continue
        module = _dotted(first, aliases)
        if not module or (_spelled(module) not in FAMILIES and not _part_of(module)):
            continue
        module = _spelled(module)
        if kind == 'patch.object':
            attr = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords
                                                                if k.arg == 'attribute'), None)
            if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                add(module, [attr.value])
            elif isinstance(attr, ast.Name) and _loop_values(attr.id, call, parents):
                add(module, _loop_values(attr.id, call, parents))
            else:
                unresolved.append((f'{test} patch.object({ast.unparse(first)}, '
                                   f'{ast.unparse(attr) if attr is not None else "?"})', module))
        else:
            for k in call.keywords:
                if k.arg and k.arg not in ('create', 'spec', 'spec_set', 'autospec', 'new_callable'):
                    add(module, [k.arg])
                elif k.arg is None:
                    keys = _dict_keys(k.value.id, call, parents) if isinstance(k.value, ast.Name) else None
                    if keys is None:
                        call_text = f'patch.multiple({ast.unparse(first)}, **{ast.unparse(k.value)})'
                        unresolved.append((f'{test} {call_text}', module))
                    else:
                        add(module, keys)
    return found, unresolved


def collect(root: Path = ROOT, test_roots=TEST_ROOTS) -> tuple[list[Target], list[str]]:
    """Every patch target of the tests, the hand-read ``UNRESOLVED`` names included, and the unresolved calls."""
    targets: list[Target] = []
    unresolved: list[tuple[str, str]] = []
    for top in test_roots:
        for path in sorted((root / top).rglob('*.py')):
            if 'fixtures' in path.relative_to(root).parts:
                continue
            t, u = patch_targets(path, root)
            targets += t
            unresolved += u
    for key, module in unresolved:  # the hand-read names of a listed call join the census
        targets += [Target(key.split(' ', 1)[0], module, n, key) for n in UNRESOLVED.get(key, ())]
    return targets, [key for key, _ in unresolved]


# ---------------------------------------------------------------------------------------------------------- (b)
def _bound_and_read(src: str, path: str) -> tuple[set[str], set[str]]:
    """Names a module binds at top level, and names any of its scopes reads as a global."""
    top = symtable.symtable(src, path, 'exec')
    bound = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    read, stack = set(), [top]
    while stack:
        table = stack.pop()
        stack.extend(table.get_children())
        module = table.get_type() == 'module'
        read |= {s.get_name() for s in table.get_symbols() if s.is_referenced() and (module or s.is_global())}
    return bound, read


CLOCKS = {'datetime': ('now', 'utcnow', 'today'), 'date': ('today',), 'time': ('time', 'monotonic')}


def clock_reads(src: str) -> list[str]:
    """``line: call`` of every read of the clock in a module: ``datetime.now()``, ``date.today()``, ``time.time()``..."""
    return [f'{n.lineno}: {n.func.value.id}.{n.func.attr}' for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
            and n.func.attr in CLOCKS.get(n.func.value.id, ())]


def unfrozen_reads(reads: list[str], patches_datetime: bool) -> list[str]:
    """The clock reads a test leaves running: all of them, or with the part's ``datetime`` patched the ones that
    patch does not reach (``time.time()``, ``date.today()``)."""
    return [r for r in reads if not (patches_datetime and r.split(': ')[1].startswith('datetime.'))]


def moved_callers(family: Family, targets, allow=ALLOW) -> list[str]:
    out = []
    parts = [(p, *_bound_and_read(p.read_text(encoding='utf-8'), str(p))) for p in family.parts]
    for t in targets:
        if t.module != family.module or (t.test, t.module, t.name) in allow:
            continue
        for path, bound, read in parts:
            if (t.test, t.module, t.name, path.name) in allow:   # allowed for this one part only
                continue
            if t.name in bound and t.name in read:
                out.append(f'{t.where} {t.test} patches {t.module}.{t.name}, but {path.name} reads its own '
                           f'{t.name}: read it as {family.alias}.{t.name} (plan rule 2) or ALLOW it with a reason')
    return out


# ---------------------------------------------------------------------------------------------------------- (c)
def surface(module) -> set[str]:
    return {n for n in dir(module) if not (n.startswith('__') and n.endswith('__'))
            and not isinstance(getattr(module, n), types.ModuleType)}


def read_surface(path: Path) -> set[str]:
    return {line.strip() for line in path.read_text(encoding='utf-8').splitlines() if line.strip()}


# ---------------------------------------------------------------------------------------------------------- (d)
def bind_backs(family: Family) -> dict[Path, set[str]]:
    """Part -> the names the parent binds back from it (``from <part> import a, b``)."""
    tree = ast.parse(family.base.read_text(encoding='utf-8'))
    by_module = {family.part_module(p): p for p in family.parts}
    out: dict[Path, set[str]] = {p: set() for p in family.parts}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module in by_module:
            out[by_module[node.module]] |= {a.name for a in node.names}
    return out


def stale_copies(family: Family) -> list[str]:
    out = []
    for path, names in bind_backs(family).items():
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Global):
                out += [f'{path.name}:{node.lineno} rebinds {n} with global; {family.base.name} keeps a stale copy'
                        for n in node.names if n in names]
    return out


# ---------------------------------------------------------------------------------------------------------- (e)
def _future_annotations(tree: ast.Module) -> bool:
    return any(isinstance(n, ast.ImportFrom) and n.module == '__future__'
               and any(a.name == 'annotations' for a in n.names) for n in tree.body)


def _at_import(node: ast.AST, lazy_annotations: bool):
    """The nodes Python evaluates when the module runs: everything but function and lambda bodies (and
    annotations under ``from __future__ import annotations``)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield from (x for d in node.decorator_list for x in _at_import(d, lazy_annotations))
        a = node.args
        for d in (*a.defaults, *(k for k in a.kw_defaults if k is not None)):
            yield from _at_import(d, lazy_annotations)
        if not lazy_annotations:
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
                if arg is not None and arg.annotation is not None:
                    yield from _at_import(arg.annotation, lazy_annotations)
            if node.returns is not None:
                yield from _at_import(node.returns, lazy_annotations)
        return
    if isinstance(node, ast.Lambda):
        for d in (*node.args.defaults, *(k for k in node.args.kw_defaults if k is not None)):
            yield from _at_import(d, lazy_annotations)
        return
    if isinstance(node, ast.AnnAssign) and lazy_annotations:
        yield node
        for child in (node.target, node.value):
            if child is not None:
                yield from _at_import(child, lazy_annotations)
        return
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _at_import(child, lazy_annotations)


def import_time_reads(family: Family) -> list[str]:
    """A part's module-level code reading its parent, and a part importing another part by name. A leaf family's
    parts may import each other (plan rule 5: they have no parent to go through; (e) still imports each one first)."""
    out = []
    modules = {family.part_module(p) for p in family.parts}
    for path in family.parts:
        tree = ast.parse(path.read_text(encoding='utf-8'))
        lazy = _future_annotations(tree)
        for stmt in tree.body:
            for node in _at_import(stmt, lazy):
                if (not family.leaf and isinstance(node, ast.Name) and node.id == family.alias
                        and isinstance(node.ctx, ast.Load)):
                    out.append(f'{path.name}:{node.lineno} reads {family.alias} at import (plan rule 2: inside '
                               'function bodies only)')
        for node in ast.walk(tree):
            named = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module or ''] + [f'{node.module}.{a.name}' for a in node.names]
                     if isinstance(node, ast.ImportFrom) else [])
            hit = sorted((set(named) & modules) - {family.part_module(path)})
            if hit and not family.leaf:
                out.append(f'{path.name}:{node.lineno} imports {", ".join(hit)}: parts go through the parent')
    return out


def import_order(family: Family, names: set[str]) -> list[str]:
    """Import each part first, then the parent, in a fresh interpreter; every surface name must resolve."""
    out = []
    for path in family.parts:
        code = textwrap.dedent(f'''
            import importlib, sys
            sys.path[:0] = {[str(p) for p in family.sys_path]!r}
            importlib.import_module({family.part_module(path)!r})
            parent = importlib.import_module({family.module!r})
            missing = sorted(n for n in {sorted(names)!r} if not hasattr(parent, n))
            if missing:
                sys.exit('missing after a part-first import: ' + ', '.join(missing))
        ''')
        run = subprocess.run([sys.executable, '-c', code], cwd=str(family.root), capture_output=True, text=True,
                             timeout=300, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        if run.returncode:
            out.append(f'{path.name} first: ' + (run.stderr.strip().splitlines() or ['exit %d' % run.returncode])[-1])
    return out


# ---------------------------------------------------------------------------------------------------------- (f, g)
def logger_names(family: Family) -> list[str]:
    out = []
    for path in family.parts:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'getLogger'
                    and not (node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == LOGGER)):
                out.append(f'{path.name}:{node.lineno} logs as {ast.unparse(node.args[0]) if node.args else "root"}'
                           f', not {LOGGER!r} (plan rule 4)')
    return out


def leaf_breaches(family: Family) -> list[str]:
    out = []
    banned = {family.module, *(k for k, v in SPELLINGS.items() if v == family.module)}
    for path in family.parts:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            what = None
            if isinstance(node, ast.Import) and {a.name for a in node.names} & banned:
                what = 'imports ' + family.module
            elif isinstance(node, ast.ImportFrom) and (node.module in banned or any(
                    f'{node.module}.{a.name}' in banned for a in node.names)):
                what = 'imports ' + family.module
            elif (isinstance(node, ast.Attribute) and node.attr == 'modules' and isinstance(node.value, ast.Name)
                  and node.value.id == 'sys'):
                what = 'reads sys.modules'
            elif isinstance(node, ast.Call) and (ast.unparse(node.func) in ('__import__', 'importlib.import_module',
                                                                           'import_module')):
                what = 'imports by name'
            if what:
                out.append(f'{path.name}:{node.lineno} {what} (plan rule 5: service parts are leaves)')
    return out


# ---------------------------------------------------------------------------------------------------------- tests
class PatchTargets(unittest.TestCase):
    """(a), (b): every patch of a family name still reaches its callers."""

    @classmethod
    def setUpClass(cls):
        cls.targets, cls.unresolved = collect()

    def test_the_census_reads_the_patches(self):
        live = {t.name for t in self.targets if t.module == 'lab.trading.live'}
        service = {t.name for t in self.targets if t.module == 'service'}
        self.assertTrue({'STATE_DIR', 'Alpaca', 'passing', '_capture_now'} <= live, sorted(live))
        self.assertTrue({'DEV', 'build_market_read', 'decision_journal'} <= service, sorted(service))
        parts = {(t.module, t.name) for t in self.targets if t.module not in FAMILIES}
        self.assertIn(('lab.trading.live_fills', 'datetime'), parts)  # a rule 7 retarget (L3)
        self.assertTrue(all(_part_of(m) for m, _ in parts), sorted(parts))

    def test_every_patch_on_a_family_resolves_to_a_name(self):
        self.assertEqual(set(self.unresolved) - set(UNRESOLVED), set(), 'a patch whose name the guard cannot read: '
                         'name it as a constant, or check it by hand and list it in UNRESOLVED')
        self.assertEqual(set(UNRESOLVED) - set(self.unresolved), set(), 'UNRESOLVED lists a call that is gone')
        self.assertEqual({t.name for t in self.targets if t.where in UNRESOLVED}, {'explain', '_cadence'})

    def test_no_part_reads_a_patched_name_it_binds(self):
        for family in families().values():
            with self.subTest(family=family.module):
                self.assertEqual(moved_callers(family, self.targets), [])

    def test_every_allow_entry_names_a_patch_that_exists_and_says_why(self):
        keys = {(t.test, t.module, t.name) for t in self.targets}
        self.assertEqual({k[:3] for k in ALLOW} - keys, set(), 'ALLOW names a patch that is gone')
        self.assertTrue(all(reason.strip() for reason in ALLOW.values()))
        # A per-part entry on datetime says "this part reads no clock", or "the same test freezes this part's clock
        # too" (a rule 7 retarget): hold it to that, whatever moves in later.
        parts = {p.name: p for family in families().values() for p in family.parts}
        for key in ALLOW:
            if len(key) == 4 and key[2] == 'datetime':
                with self.subTest(part=key[3]):
                    self.assertIn(key[3], parts, 'ALLOW names a part that is gone')
                    reads = clock_reads(parts[key[3]].read_text(encoding='utf-8'))
                    self.assertEqual(unfrozen_reads(reads, (key[0], key[3].removesuffix('.py'), 'datetime') in keys), [],
                                     'the ALLOW reason no longer holds: this part reads a clock the test does not freeze')


class Surface(unittest.TestCase):
    """(c): every name develop's modules had still resolves on the parent."""

    def test_live_keeps_its_names(self):
        from lab.trading import live
        self.assertEqual(read_surface(ROOT / SURFACES['lab.trading.live']) - surface(live), set())

    def test_service_keeps_its_names(self):
        sys.path.insert(0, str(ROOT / 'terminal'))
        import service
        self.assertEqual(read_surface(ROOT / SURFACES['service']) - surface(service), set())


class PartsHold(unittest.TestCase):
    """(d) to (g) on today's parts (none until the first move: each check then holds trivially)."""

    def test_no_part_keeps_a_stale_copy(self):
        for family in families().values():
            self.assertEqual(stale_copies(family), [])

    def test_parts_read_the_parent_only_at_call_time(self):
        for family in families().values():
            self.assertEqual(import_time_reads(family), [])

    def test_each_part_imported_first_still_gives_the_parent_its_names(self):
        for key, family in families().items():
            self.assertEqual(import_order(family, read_surface(ROOT / SURFACES[key])), [])

    def test_live_parts_log_as_the_trader(self):
        family = families()['lab.trading.live']
        self.assertEqual(logger_names(family), [])
        import importlib
        for path in family.parts:
            log = getattr(importlib.import_module(family.part_module(path)), 'log', None)
            if log is not None:
                self.assertEqual(log.name, LOGGER, path.name)

    def test_service_parts_are_leaves(self):
        self.assertEqual(leaf_breaches(families()['service']), [])


class SelfTest(unittest.TestCase):
    """(h): a synthetic family where each check fails on a planted fault and passes without it."""

    BASE = '''
        from fam.base_part import helper, target  # the part's names, bound back
        STATE = 1


        def core():
            return helper()
    '''
    PART = '''
        def target():
            return 1


        def helper():
            return live.target() + live.STATE


        from fam import base as live  # noqa: E402 - bottom import
    '''
    TEST = '''
        from unittest.mock import patch
        from fam import base


        class T:
            def test_core(self):
                with patch.object(base, 'target', return_value=2):
                    assert base.core() == 3
    '''

    def family(self, part=PART, base=BASE) -> tuple[Family, list[Target]]:
        tmp = Path(tempfile.mkdtemp(prefix='split-guard-'))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / 'fam').mkdir()
        (tmp / 'fam' / '__init__.py').write_text('', encoding='utf-8')
        (tmp / 'fam' / 'base.py').write_text(textwrap.dedent(base), encoding='utf-8')
        (tmp / 'fam' / 'base_part.py').write_text(textwrap.dedent(part), encoding='utf-8')
        (tmp / 'checks').mkdir()
        (tmp / 'checks' / 'test_fam.py').write_text(textwrap.dedent(self.TEST), encoding='utf-8')
        fam = Family('fam.base', tmp / 'fam' / 'base.py', (tmp / 'fam' / 'base_part.py',), tmp, 'live', False, (tmp,))
        with mock.patch.dict(FAMILIES, {'fam.base': 'fam/base_*.py'}):
            targets, unresolved = collect(tmp, ('checks',))
        self.assertEqual(unresolved, [])
        self.assertEqual([(t.test, t.module, t.name) for t in targets],
                         [('checks/test_fam.py::T::test_core', 'fam.base', 'target')])
        return fam, targets

    def test_the_clean_family_passes_every_check(self):
        fam, targets = self.family()
        self.assertEqual(moved_callers(fam, targets), [])
        self.assertEqual(stale_copies(fam), [])
        self.assertEqual(import_time_reads(fam), [])
        self.assertEqual(import_order(fam, {'helper', 'target', 'STATE', 'core'}), [])

    def test_a_moved_caller_reading_its_own_copy_is_flagged_unless_allowed(self):
        fam, targets = self.family(self.PART.replace('live.target()', 'target()'))
        flagged = moved_callers(fam, targets)
        self.assertEqual(len(flagged), 1)
        self.assertIn('patches fam.base.target, but base_part.py reads its own target', flagged[0])
        allow = {('checks/test_fam.py::T::test_core', 'fam.base', 'target'): 'retargeted to the part'}
        self.assertEqual(moved_callers(fam, targets, allow), [])
        one = {('checks/test_fam.py::T::test_core', 'fam.base', 'target', 'base_part.py'): 'this part only'}
        self.assertEqual(moved_callers(fam, targets, one), [])
        other = {('checks/test_fam.py::T::test_core', 'fam.base', 'target', 'base_other.py'): 'another part'}
        self.assertEqual(len(moved_callers(fam, targets, other)), 1)   # an entry for another part allows nothing here

    def test_a_leaf_reading_a_patched_name_from_a_sibling_leaf_is_flagged(self):
        # A leaf may import another leaf (plan rule 5), so a name it takes from one is its own copy too: a patch on the
        # parent's name misses it exactly as it misses a name the part defines.
        fam, targets = self.family()
        other = fam.base.parent / 'base_other.py'
        other.write_text('from fam.base_part import target\n\n\ndef other():\n    return target()\n', encoding='utf-8')
        leaves = dataclasses.replace(fam, parts=(*fam.parts, other), leaf=True)
        self.assertEqual(import_time_reads(leaves), [])   # the import itself is allowed for a leaf
        self.assertNotEqual(import_time_reads(dataclasses.replace(leaves, leaf=False)), [])   # and refused otherwise
        flagged = moved_callers(leaves, targets)
        self.assertEqual(len(flagged), 1)
        self.assertIn('patches fam.base.target, but base_other.py reads its own target', flagged[0])

    def test_a_clock_read_is_found_and_a_parse_is_not(self):
        src = 'from datetime import datetime\nimport time\na = datetime.fromisoformat("2026-01-01")\n'
        self.assertEqual(clock_reads(src), [])
        self.assertEqual(clock_reads(src + 'b = datetime.now()\nc = time.time()\n'), ['4: datetime.now', '5: time.time'])
        # A test that patches the part's datetime freezes datetime.now() there, and nothing else.
        reads = ['4: datetime.now', '5: time.time', '6: date.today']
        self.assertEqual(unfrozen_reads(reads, False), reads)
        self.assertEqual(unfrozen_reads(reads, True), ['5: time.time', '6: date.today'])

    def test_a_global_rebinding_a_bound_back_name_is_flagged(self):
        planted = self.PART.replace('def helper():', 'def reset():\n            global target\n'
                                    '            target = None\n\n\n        def helper():')
        fam, _ = self.family(planted)
        self.assertEqual(stale_copies(fam), ['base_part.py:7 rebinds target with global; base.py keeps a stale copy'])

    def test_a_top_import_of_the_parent_is_flagged(self):
        planted = ('\n        from fam import base as live\n        CACHED = live.STATE\n'
                   + self.PART.replace('from fam import base as live  # noqa: E402 - bottom import', ''))
        fam, _ = self.family(planted)
        self.assertEqual(import_time_reads(fam), ['base_part.py:3 reads live at import (plan rule 2: inside function '
                                                  'bodies only)'])
        failed = import_order(fam, {'helper'})
        self.assertEqual(len(failed), 1)
        self.assertIn('base_part.py first:', failed[0])
        self.assertIn('partially initialized', failed[0])


def write_surfaces() -> None:
    sys.path.insert(0, str(ROOT / 'terminal'))
    from lab.trading import live
    import service
    for key, module in (('lab.trading.live', live), ('service', service)):
        (ROOT / SURFACES[key]).write_text(''.join(f'{n}\n' for n in sorted(surface(module))), encoding='utf-8',
                                          newline='\n')


if __name__ == '__main__':
    if '--write-surface' in sys.argv:
        write_surfaces()
    else:
        targets, unresolved = collect()
        print(f'{len(targets)} patch targets; unresolved: {len(unresolved)}')
        print('\n'.join(unresolved))
