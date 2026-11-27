"""Move modules, files and directories and rewrite every reference to them in one deterministic pass (repository
reorganization, `.claude/plans/2026-11-11-repo-organization-code.md`; deleted by phase C15).

    python3 ops/repo_move.py --dry-run ops/repo_moves/C1.toml       # what would move and which files change
    python3 ops/repo_move.py ops/repo_moves/C1.toml                 # git mv, new packages, rewrite, then --check
    python3 ops/repo_move.py --rewrite-only ops/repo_moves/C1.toml  # a branch merged after the phase: text only
    python3 ops/repo_move.py --tests-only ops/repo_moves/C1.toml    # a branch's new tests of a moved module
    python3 ops/repo_move.py --check ops/repo_moves/C1.toml         # nothing old left, every lab module imports

The map (TOML):
    [modules]   "lab.macro" = "lab.macro.board"          dotted module (file) or package (directory), old = new
    [paths]     "lab/release_calendar.json" = "lab/calendars/release_calendar.json"   other files and directories
    [globs]     "lab/strategies*.py" = "lab/strategies/*"   an ops/review_gates.py MONEY/NOTIFY entry, old = new
    [packages]  "lab.macro" = "Official macro sources ..."   the docstring of a new package's __init__.py
    [tests]     stay = ["test_credit_trend.py"]   tests whose name matches a moved module but that test another one

Rewrite rules, one pass over each file's original text, longest name first, on token boundaries (`lab.macro` never
matches `lab.macro_flags`), already-new names left alone so a second run changes nothing:
- `from lab import x, y as z` -> `from lab.<pkg> import <new> as x` per mapped name, one line per new package;
  unmapped names stay on the original line;
- `from lab.x import a` -> `from lab.<pkg>.<new> import a`, unless `lab.x` is also a new package and every `a` is
  one of its new modules (already moved);
- every other dotted `lab.x` / `lab.x.attr` (`import lab.x`, mock.patch targets, `python -m lab.x`);
- path text `lab/x.py` (and moved directories and [paths] entries) in every tracked text file.
A statement written inside a string literal on one line (`"def f():\\n    from lab import x"`) is not a statement
to this tool: only its dotted and path names are rewritten. Tests follow their module: `tests/test_<old>.py` and
`tests/test_<old>_*.py` move to `tests/<pkg>/` unless their name matches modules bound for two packages or the
map's `[tests] stay` names them (a strategy test named after a macro series stays for its own package's phase).
Dated records (`HISTORY` in ops/tests/test_paths_exist.py) and this tool's own files are never rewritten.
A MONEY_PATHS / NOTIFY_PATHS entry naming a moved path is deleted when another entry already covers the new path
(phase C0b registered it), else rewritten.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tests'))
from test_paths_exist import HISTORY  # noqa: E402  the one list of dated records, shared with the guard

ROOT = Path(__file__).resolve().parent.parent
OWN = ('ops/repo_move.py', 'ops/tests/test_repo_move.py', 'ops/repo_moves/')
GATES = 'ops/review_gates.py'
TEST_PACKAGE_DOC = '"""Tests of the lab/{pkg} package."""\n'  # a path, not a dotted name the rewrite would take


@dataclass
class Plan:
    dotted: dict = field(default_factory=dict)    # old dotted -> new dotted (modules, packages, tests)
    paths: dict = field(default_factory=dict)     # old path -> new path (files and directories)
    globs: dict = field(default_factory=dict)     # old gate glob -> new gate glob
    moves: list = field(default_factory=list)     # (old path, new path) for git mv, code first, tests last
    tests: list = field(default_factory=list)     # (old test path, new test path)
    packages: dict = field(default_factory=dict)  # new package dir -> __init__.py text
    problems: list = field(default_factory=list)


def skipped(rel: str) -> bool:
    return any(rel == p or (p.endswith('/') and rel.startswith(p)) for p in HISTORY + OWN)


def tracked(root: Path) -> list[str]:
    out = subprocess.run(['git', 'ls-files', '-z'], cwd=root, capture_output=True, check=True).stdout
    return [p for p in out.decode().split('\0') if p]


def as_path(dotted: str) -> str:
    return dotted.replace('.', '/')


def build(spec: dict, root: Path, tests_only: bool = False) -> Plan:
    """The plan for a map: what moves where, the name and path tables, the new packages."""
    plan = Plan(globs=dict(spec.get('globs', {})))
    docs = spec.get('packages', {})
    file_modules = {}  # old dotted -> new dotted, for modules that are files (their tests follow them)
    for old, new in spec.get('modules', {}).items():
        plan.dotted[old] = new
        old_file, new_file = as_path(old) + '.py', as_path(new) + '.py'
        old_dir, new_dir = as_path(old), as_path(new)
        is_dir = not ((root / old_file).is_file() or (root / new_file).is_file()) and (
            (root / old_dir).is_dir() or (root / new_dir).is_dir())
        if not is_dir:
            plan.paths[old_file] = new_file
            plan.moves.append((old_file, new_file))
            file_modules[old] = new
        else:
            plan.paths[old_dir] = new_dir
            plan.moves.append((old_dir, new_dir))
    for old, new in spec.get('paths', {}).items():
        plan.paths[old] = new
        plan.moves.append((old, new))
    for new in plan.dotted.values():  # every package a new module lives in needs an __init__.py
        parts = new.split('.')
        for i in range(2, len(parts)):
            pkg = '.'.join(parts[:i])
            folder = as_path(pkg)
            if (root / folder / '__init__.py').exists() or folder in plan.packages:
                continue
            if pkg in docs:
                plan.packages[folder] = f'"""{docs[pkg]}"""\n'
            elif not tests_only:
                plan.problems.append(f'[packages] has no docstring for the new package {pkg}')
    bound = {}  # test file -> new test packages its name matches (top level, or already moved by an earlier run)
    for old, new in file_modules.items():
        stem, pkg = old.split('.')[-1], new.split('.')[1:-1]
        names = {p.name for p in (root / 'tests').glob('test*.py')}
        names |= {p.name for p in (root / 'tests' / Path(*pkg)).glob('test*.py')} if pkg else set()
        for name in sorted(names):
            if name == f'test_{stem}.py' or fnmatch.fnmatchcase(name, f'test_{stem}_*.py'):
                bound.setdefault(name, set()).add('/'.join(pkg))
    stay = set(spec.get('tests', {}).get('stay', []))
    plan.problems += [f'[tests] stay names {n}, which no moved module binds' for n in sorted(stay - set(bound))]
    for name, pkgs in sorted(bound.items()):
        if len(pkgs) > 1 or not next(iter(pkgs)) or name in stay:
            continue
        folder = f'tests/{next(iter(pkgs))}'
        old_path, new_path = f'tests/{name}', f'{folder}/{name}'
        plan.tests.append((old_path, new_path))
        plan.paths[old_path] = new_path
        plan.dotted[f'tests.{name[:-3]}'] = f'{folder.replace("/", ".")}.{name[:-3]}'
        parts = folder.split('/')
        for i in range(2, len(parts) + 1):
            sub = '/'.join(parts[:i])
            if not (root / sub / '__init__.py').exists() and sub not in plan.packages:
                plan.packages[sub] = TEST_PACKAGE_DOC.format(pkg='/'.join(parts[1:i]))
    return plan


IDENT = r'[A-Za-z_][A-Za-z0-9_]*'


class Rewriter:
    """One regex over the text: `from X import ...` statements, then path names, then dotted names."""

    def __init__(self, plan: Plan):
        self.dotted = dict(plan.dotted)
        self.new_names = set(plan.dotted.values())
        self.new_packages = {n.rsplit('.', 1)[0] for n in self.new_names}
        self.parents = {o.rsplit('.', 1)[0] for o in plan.dotted if '.' in o}
        dotted_alts = sorted(set(plan.dotted) | self.new_names, key=len, reverse=True)
        path_alts = sorted(set(plan.paths) | set(plan.paths.values()), key=len, reverse=True)
        self.paths = dict(plan.paths)
        self.hits = 0
        self.regex = re.compile(
            rf'^(?P<indent>[ \t]*)from[ \t]+(?P<mod>{IDENT}(?:\.{IDENT})*)[ \t]+import[ \t]+'
            r'(?P<names>\([^)]*\)|[^\n#;]*?)(?P<tail>[ \t]*(?:#[^\n]*)?)$'
            + (rf'|(?:(?<![\w./-])|(?<=\./))(?P<path>{"|".join(map(re.escape, path_alts))})(?![\w-])' if path_alts else '')
            + (rf'|(?<![\w.])(?P<dot>{"|".join(map(re.escape, dotted_alts))})(?!\w)' if dotted_alts else ''),
            re.M)

    def name(self, dotted: str) -> str:
        """A dotted name or one of its prefixes rewritten (`lab.x.attr` -> `lab.pkg.new.attr`); new names stay."""
        if dotted in self.new_names:
            return dotted
        for old in sorted(self.dotted, key=len, reverse=True):
            if dotted == old or dotted.startswith(old + '.'):
                return self.dotted[old] + dotted[len(old):]
        return dotted

    def statement(self, m) -> str:
        indent, mod, raw = m.group('indent'), m.group('mod'), m.group('names')
        tail = self.sub(m.group('tail'))  # a comment after the statement may name a path
        names = [n.strip() for n in re.sub(r'#[^\n]*', '', raw.strip('()')).replace('\n', ' ').split(',')]
        names = [n for n in names if n]
        pairs = [(n.split(' as ')[0].strip(), n.split(' as ')[1].strip() if ' as ' in n else None) for n in names]
        if mod in self.parents and any(f'{mod}.{n}' in self.dotted for n, _ in pairs):
            keep, groups = [], {}
            for n, alias in pairs:
                full = f'{mod}.{n}'
                if full not in self.dotted:
                    keep.append(n if alias is None else f'{n} as {alias}')
                    continue
                pkg, last = self.dotted[full].rsplit('.', 1)
                bound = alias or n
                groups.setdefault(pkg, []).append(last if last == bound else f'{last} as {bound}')
            lines = ([f'{indent}from {mod} import {", ".join(keep)}'] if keep else []) + [
                f'{indent}from {pkg} import {", ".join(items)}' for pkg, items in groups.items()]
            lines[0] += tail
            return '\n'.join(lines)
        new_mod = self.name(mod)
        if new_mod != mod and mod in self.new_packages and all(f'{mod}.{n}' in self.new_names for n, _ in pairs):
            new_mod = mod  # already in the new layout: `from lab.macro import board`
        head = m.group(0)[:m.start('tail') - m.start()]
        if new_mod != mod:
            start, end = m.start('mod') - m.start(), m.end('mod') - m.start()
            head = head[:start] + new_mod + head[end:]
        return head + tail

    def sub(self, text: str) -> str:
        """The rewritten text; `self.hits` counts the names and statements that changed."""
        def one(m):
            if m.group('mod') is not None:
                new = self.statement(m)
            elif m.group('path') is not None:
                new = self.paths.get(m.group('path'), m.group('path'))
            else:
                new = self.name(m.group('dot'))
            self.hits += new != m.group(0)
            return new
        return self.regex.sub(one, text)


def read_text(path: Path):
    data = path.read_bytes()
    if b'\0' in data:
        return None
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return None


def gate_entries(text: str, plan: Plan) -> str:
    """ops/review_gates.py: an entry naming a moved path or a mapped glob is deleted when another entry already
    covers its new home (C0b), else rewritten."""
    entry = re.compile(r'^[ \t]*"(?P<g>[^"]+)",[^\n]*\n', re.M)
    targets = {**plan.paths, **plan.globs}
    present = [m.group('g') for m in entry.finditer(text) if m.group('g') not in targets]  # old ones cover nothing

    def one(m):
        g = m.group('g')
        if g not in targets:
            return m.group(0)
        new = targets[g]
        if any(p == new or fnmatch.fnmatchcase(new, p) for p in present):
            return ''
        return m.group(0).replace(f'"{g}"', f'"{new}"', 1)
    return entry.sub(one, text)


def rewrite(root: Path, plan: Plan, write: bool) -> dict:
    """{file: changed} for every tracked text file outside HISTORY and this tool; writes when `write`."""
    rw, changed = Rewriter(plan), {}
    for rel in tracked(root):
        path = root / rel
        if skipped(rel) or not path.is_file():
            continue
        text = read_text(path)
        if text is None:
            continue
        new = gate_entries(text, plan) if rel == GATES else text
        rw.hits = 0
        new = rw.sub(new)
        if new != text:
            changed[rel] = rw.hits or 1
            if write:
                path.write_bytes(new.encode('utf-8'))
    return changed


def git(root: Path, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


def apply_moves(root: Path, plan: Plan, pairs):
    for old, new in pairs:
        if not (root / old).exists():
            continue
        (root / new).parent.mkdir(parents=True, exist_ok=True)
        git(root, 'mv', old, new)
    for folder, text in plan.packages.items():
        init = root / folder / '__init__.py'
        if (root / folder).is_dir() and not init.exists():
            init.write_text(text, encoding='utf-8', newline='\n')
            git(root, 'add', init.relative_to(root).as_posix())


def lab_modules(root: Path) -> list[str]:
    """Every importable module under lab/ (folders with an __init__.py all the way down), `__main__` aside."""
    out = []
    for path in sorted((root / 'lab').rglob('*.py')):
        rel = path.relative_to(root)
        if path.name == '__main__.py' or not all((root / Path(*rel.parts[:i]) / '__init__.py').is_file()
                                                 for i in range(1, len(rel.parts))):
            continue
        parts = list(rel.with_suffix('').parts)
        out.append('.'.join(parts[:-1] if parts[-1] == '__init__' else parts))
    return out


def check(root: Path, plan: Plan, imports: bool = True) -> list[str]:
    """What is left over: an old path that still exists, a new one missing, a file a rewrite would still change, a
    lab module that does not import."""
    problems = [f'still there: {old}' for old, _ in plan.moves + plan.tests if (root / old).exists()]
    problems += [f'missing: {new}' for _, new in plan.moves + plan.tests if not (root / new).exists()]
    problems += [f'old name left in {rel}' for rel in rewrite(root, plan, write=False)]
    if imports:
        code = 'import importlib, sys\nfor m in sys.argv[1:]:\n    importlib.import_module(m)\n'
        run = subprocess.run([sys.executable, '-c', code, *lab_modules(root)], cwd=root, capture_output=True,
                             text=True, env={**os.environ, 'PYTHONPATH': str(root)})
        if run.returncode:
            problems.append('a lab module does not import:\n' + run.stderr.strip()[-2000:])
    return problems


def report(plan: Plan, changed: dict, root: Path):
    for old, new in plan.moves:
        print(f'move  {old} -> {new}')
    for old, new in plan.tests:
        here = root / old if (root / old).exists() else root / new
        note = '  (reads __file__: check its relative paths)' if '__file__' in (read_text(here) or '') else ''
        print(f'test  {old} -> {new}{note}')
    for folder in plan.packages:
        print(f'new   {folder}/__init__.py')
    for rel, n in sorted(changed.items()):
        print(f'edit  {rel} ({n} name(s))')
    for p in plan.problems:
        print(f'PROBLEM {p}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--rewrite-only', action='store_true')
    mode.add_argument('--tests-only', action='store_true')
    mode.add_argument('--check', action='store_true')
    parser.add_argument('--root', type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument('--no-import', action='store_true', help='skip the import of every lab module in --check')
    parser.add_argument('map', type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    spec = tomllib.loads(args.map.read_text(encoding='utf-8'))
    plan = build(spec, root, tests_only=args.tests_only)
    if args.check:
        problems = check(root, plan, imports=not args.no_import)
        print('\n'.join(problems) or 'ok: nothing old left')
        return 1 if problems else 0
    if args.dry_run:
        report(plan, rewrite(root, plan, write=False), root)
        return 1 if plan.problems else 0
    if plan.problems:
        report(plan, {}, root)
        return 1
    if args.tests_only:
        apply_moves(root, plan, plan.tests)
    elif not args.rewrite_only:
        apply_moves(root, plan, plan.moves + plan.tests)
    changed = rewrite(root, plan, write=True)
    report(plan, changed, root)
    if args.rewrite_only or args.tests_only:
        return 0
    problems = check(root, plan, imports=not args.no_import)
    print('\n'.join(problems) or 'ok: nothing old left')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
