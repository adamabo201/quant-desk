"""Every path the controls and the working docs name exists (repository reorganization guard, phase C0a of
`.claude/plans/2026-11-11-repo-organization-code.md`; run: python -m tests.parallel --start ops).

A file move that forgets one of these leaves a control pointing at nothing: a MONEY_PATHS glob that matches no file
lets a money change ship without a risk verdict, a workflow filter that names a moved file skips the suite, a
Dockerfile COPY of a moved file fails the image. So this fails when
- a MONEY_PATHS or NOTIFY_PATHS glob (`ops/review_gates.py`) matches no file, unless PENDING_MOVE names it;
- a workflow `paths:` entry or `dorny/paths-filter` filter entry matches nothing;
- a Dockerfile COPY source or a `.dockerignore` negation is missing;
- a `.claude/registry.json` `paths` entry is missing;
- a repo-relative path in AGENTS.md, CLAUDE.md or `.claude/**/*.md` (code spans and links) or a relative Markdown
  link in `docs/` points at nothing.
Dated records (HISTORY) describe the repository as it was and are never checked or rewritten; `ops/repo_move.py`
skips the same list. The file list is a walk of the checkout (not `git ls-files`), so the guard runs where git
cannot read the worktree, and gitignored runtime folders (GITIGNORED) are never required to exist.
"""
import fnmatch
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import review_gates  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

# Dated records, never rewritten by a move (index default 3 of .claude/plans/2026-11-11-repo-organization.md).
# A trailing `/` is a directory prefix, anything else one file.
HISTORY = ('CHANGELOG.md', 'changelog.d/', 'docs/releases/', 'docs/wiki/Changes.md', 'docs/decisions/',
           'docs/reviews/', 'docs/cost-reviews/', 'docs/research/', 'lab/results/', 'lab/experiments/',
           '.claude/failures.jsonl', '.claude/plans/',
           '.gitleaksignore')  # gitleaks fingerprints (commit:path:rule:line) name the path a past commit had

# MONEY_PATHS / NOTIFY_PATHS globs that phase C0b registers before the files exist, each with the phase that moves
# the first file under it. The phase that fills a glob deletes its line here (the guard fails on a filled entry);
# C15 deletes PENDING_MOVE, empty by then.
PENDING_MOVE = {
    'terraform/modules/desk_vm/*': 'T4',
}

# Dead paths found on develop when the guard landed (2026-11-11), each fixed by the issue named; a key is
# (file that names it, the path as written). The guard fails on an entry that is no longer dead, so the list only
# shrinks.
KNOWN_DEAD = {}

# Runtime and cache folders that are gitignored: a doc may name a file under them that a clean checkout lacks.
GITIGNORED = ('data/', 'outputs/', '.venv/', 'node_modules/', 'terraform/.terraform/')
SKIP_DIRS = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.ruff_cache', '.pytest_cache', '.mypy_cache',
             'outputs', '.terraform'}
SKIP_ROOT_DIRS = {'data'}  # the runtime data dir; lab/data/ and tests/data/ are packages (C4)


def is_history(rel: str) -> bool:
    return any(rel == h or (h.endswith('/') and rel.startswith(h)) for h in HISTORY)


def repo_files(root: Path = ROOT) -> list[str]:
    """Every file under the checkout as a POSIX path, without caches, gitignored data and nested worktrees."""
    out = []
    for folder, dirs, files in os.walk(root):
        rel_dir = Path(folder).relative_to(root).as_posix()
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (rel_dir == '.claude' and d == 'worktrees')
                   and not (rel_dir == '.' and d in SKIP_ROOT_DIRS)]
        prefix = '' if rel_dir == '.' else rel_dir + '/'
        out.extend(prefix + f for f in files)
    return out


def extglob_regex(glob: str) -> re.Pattern:
    """A paths-filter glob with picomatch's `!(a|b)` (one name other than a or b) as a regex; `*` crosses `/` as in
    Index.exists, so `docs/!(reviews)/**` matches every docs folder but docs/reviews (ci.yml, #2498)."""
    rx = re.escape(glob).replace(r'\*\*', '.*').replace(r'\*', '.*').replace(r'\?', '.')
    rx = re.sub(r'!\\\(([^)]*)\\\)',
                lambda m: '(?!(?:' + m.group(1).replace('\\|', '|') + ')(?:/|$))[^/]*', rx)
    return re.compile(rx + r'\Z')


class Index:
    """The checkout's files and directories, for existence and glob checks. Gate globs match as fnmatch does (`*`
    crosses `/`, as `ops/review_gates.py` matches them); a path a person wrote (`per_segment`) matches per segment:
    `*` stays inside one directory and `**` crosses, so `lab/*.py` no longer passes on `lab/trading/live.py`."""

    def __init__(self, files):
        self.files = set(files)
        self.dirs = {str(Path(f).parent.as_posix()) for f in files}
        for d in list(self.dirs):
            parts = d.split('/')
            self.dirs.update('/'.join(parts[:i]) for i in range(1, len(parts)))
        self.dirs.discard('.')

    def exists(self, path: str, per_segment: bool = False) -> bool:
        path = path.rstrip('/')
        if not path or path == '.':
            return True
        if '!(' in path:
            rx = extglob_regex(path)
            return any(rx.match(p) for p in self.files | self.dirs)
        if any(c in path for c in '*?['):
            if per_segment:
                parts = re.split(r'(\*\*/?|\*|\?)', path)
                rx = re.compile(''.join({'**': '.*', '**/': '(?:.*/)?', '*': '[^/]*', '?': '[^/]'}.get(s, re.escape(s))
                                        for s in parts) + '$')
                return any(rx.match(p) for p in self.files | self.dirs)
            pattern = path.replace('**', '*')
            return any(fnmatch.fnmatchcase(p, pattern) for p in self.files | self.dirs)
        return path in self.files or path in self.dirs


def gate_globs():
    """MONEY_PATHS and NOTIFY_PATHS as globs (LIVE_TOML and RESULTS_JSON carry a ` (*)` note)."""
    for g in review_gates.MONEY_PATHS + review_gates.NOTIFY_PATHS:
        yield g.split(' (')[0]


PATHS_KEY = re.compile(r'^(\s*)(?:paths|paths-ignore):\s*(\[.*\])?\s*$')
FILTERS_KEY = re.compile(r'^(\s*)filters:\s*\|\s*$')
LIST_ITEM = re.compile(r'''^\s*-\s*['"]?([^'"#]+?)['"]?\s*(?:#.*)?$''')


def workflow_paths(text: str):
    """Entries of every `paths:` / `paths-ignore:` list and every `dorny/paths-filter` `filters: |` block."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = PATHS_KEY.match(line) or FILTERS_KEY.match(line)
        if not m:
            i += 1
            continue
        indent = len(m.group(1))
        if m.re is PATHS_KEY and m.group(2):
            for item in m.group(2).strip('[]').split(','):
                if item.strip():
                    yield item.strip().strip('\'"')
            i += 1
            continue
        i += 1
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
            item = LIST_ITEM.match(lines[i])
            if item:
                yield item.group(1).strip()
            i += 1


def dockerfile_sources(text: str):
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].upper() not in ('COPY', 'ADD'):
            continue
        args = words[1:]
        if any(a.startswith('--from') for a in args):
            continue
        yield from (a for a in args[:-1] if not a.startswith('--'))


def registry_paths(data: dict):
    for kind in ('agents', 'skills'):
        for name, entry in data.get(kind, {}).items():
            if isinstance(entry, dict) and entry.get('status', 'active') != 'retired':
                for p in entry.get('paths', []):
                    yield name, p


CODE_SPAN = re.compile(r'`([^`\n]+)`')
MD_LINK = re.compile(r'\]\(([^)\s]+)\)')
PLACEHOLDER = re.compile(r'[<>{}$~|\\]|\.\.\.|^/')


def candidate(token: str, tops: set) -> str | None:
    """A repo-relative path in a code span word, or None: it starts with a top-level entry of the checkout and
    holds a `/`; placeholders (`<name>`, `{x}`, `$VAR`), absolute and home paths are skipped."""
    token = token.strip('\'"(),;.').split('#')[0].split('::')[0]
    token = re.sub(r':\d+(-\d+)?$', '', token)
    if '/' not in token or PLACEHOLDER.search(token) or token.startswith(('http', '//')):
        return None
    if token.split('/')[0] not in tops:
        return None
    return token


def markdown_paths(rel: str, text: str, tops: set, spans: bool):
    """(path as written, repo-relative path) for code-span paths (when `spans`) and relative links in a doc."""
    if spans:
        for span in CODE_SPAN.findall(text):
            for word in span.split():
                path = candidate(word, tops)
                if path:
                    yield path, path
    base = Path(rel).parent
    for link in MD_LINK.findall(text):
        target = link.split('#')[0]
        if not target or re.match(r'^[a-z]+:', target) or target.startswith('/') or PLACEHOLDER.search(target):
            continue
        resolved = os.path.normpath((base / target).as_posix()).replace(os.sep, '/')
        if resolved.startswith('..'):
            continue
        yield link, resolved


def dead_paths(root: Path = ROOT, files=None, money=None):
    """[(where, path as written)] for every named path that matches nothing (PENDING_MOVE and GITIGNORED aside)."""
    files = repo_files(root) if files is None else files
    index = Index(files)
    tops = {f.split('/')[0] for f in files} | {'.github', '.claude'}
    dead = []

    def check(where, written, path, per_segment=False):
        if path.lstrip('!').startswith(GITIGNORED) or index.exists(path.lstrip('!'), per_segment):
            return
        dead.append((where, written))

    for g in (gate_globs() if money is None else money):
        if g not in PENDING_MOVE:
            check('ops/review_gates.py', g, g)
    for rel in sorted(f for f in files if f.startswith('.github/workflows/') and f.endswith(('.yml', '.yaml'))):
        for p in workflow_paths((root / rel).read_text(encoding='utf-8')):
            check(rel, p, p)
    if 'Dockerfile' in index.files:
        for p in dockerfile_sources((root / 'Dockerfile').read_text(encoding='utf-8')):
            check('Dockerfile', p, p)
    if '.dockerignore' in index.files:
        for line in (root / '.dockerignore').read_text(encoding='utf-8').splitlines():
            if line.startswith('!'):
                check('.dockerignore', line, line[1:])
    if '.claude/registry.json' in index.files:
        for name, p in registry_paths(json.loads((root / '.claude/registry.json').read_text(encoding='utf-8'))):
            check(f'.claude/registry.json {name}', p, p, per_segment=True)
    for rel in sorted(files):
        if not rel.endswith('.md') or is_history(rel):
            continue
        agent_doc = rel in ('AGENTS.md', 'CLAUDE.md') or rel.startswith('.claude/')
        if not (agent_doc or rel.startswith('docs/')):
            continue
        text = (root / rel).read_text(encoding='utf-8', errors='replace')
        for written, path in markdown_paths(rel, text, tops, spans=agent_doc):
            check(rel, written, path, per_segment=True)
    return dead


class PathsExist(unittest.TestCase):
    def test_every_named_path_exists(self):
        dead = [d for d in dead_paths() if d not in KNOWN_DEAD]
        self.assertEqual(dead, [], 'paths named by a control or a doc that match nothing; fix the reference '
                                   '(or, for a glob C0b registered ahead of its move, PENDING_MOVE)')

    def test_known_dead_entries_are_still_dead(self):
        found = set(dead_paths())
        self.assertEqual([k for k in KNOWN_DEAD if k not in found], [],
                         'fixed: delete these KNOWN_DEAD entries')

    def test_pending_entries_name_a_phase_and_no_file_yet(self):
        index = Index(repo_files())
        for glob, phase in PENDING_MOVE.items():
            self.assertRegex(phase, r'^[CTOD]\d+[a-z]?$', glob)
            self.assertFalse(index.exists(glob), f'{glob} matches a file now: phase {phase} deletes its PENDING_MOVE line')


class Parsers(unittest.TestCase):
    """The extractors on small inputs, so a quiet parser cannot make the guard pass by finding nothing."""

    def test_workflow_paths_reads_lists_inline_lists_and_filter_blocks(self):
        text = ('on:\n  push:\n    paths:\n      - "lab/**"\n      - "!lab/forecasts/**"\n      - ops/x.py  # why\n'
                '  pull_request:\n    paths: [Dockerfile, .dockerignore]\njobs:\n  a:\n    steps:\n'
                '      - uses: dorny/paths-filter@v4\n        with:\n          filters: |\n            code:\n'
                "              - 'tests/**'\n\n            ops:\n              - 'ops/y.py'\n      - run: echo\n")
        self.assertEqual(list(workflow_paths(text)), ['lab/**', '!lab/forecasts/**', 'ops/x.py', 'Dockerfile',
                                                      '.dockerignore', 'tests/**', 'ops/y.py'])

    def test_an_extglob_negation_matches_any_name_but_the_excluded_one(self):
        rx = extglob_regex('docs/!(reviews)/**')
        self.assertTrue(rx.match('docs/process/x.md'))
        self.assertFalse(rx.match('docs/reviews/r.md'))
        self.assertFalse(rx.match('docs/README.md'))
        self.assertFalse(extglob_regex('a/!(b|c)/*').match('a/c/x'))
        index = Index(['docs/reviews/r.md', 'docs/process/x.md'])
        self.assertTrue(index.exists('docs/!(reviews)/**'))
        self.assertFalse(Index(['docs/reviews/r.md']).exists('docs/!(reviews)/**'))

    def test_dockerfile_sources_skip_stage_copies_and_the_destination(self):
        text = 'COPY requirements.txt ./\nCOPY --from=test /tests-passed /tmp/\nCOPY --chown=1 a/ b.py ./x/\n'
        self.assertEqual(list(dockerfile_sources(text)), ['requirements.txt', 'a/', 'b.py'])

    def test_markdown_paths_keep_repo_paths_and_skip_placeholders(self):
        text = ('Run `python3 ops/repo_move.py --check ops/repo_moves/<phase>.toml`, see `lab/trading/live.py:120` and '
                '`~/.venvs/desk`, [ops](../operations/ops.md#top), [web](https://x.y/a), [here](#a).')
        got = list(markdown_paths('docs/a/b.md', text, {'ops', 'lab', 'docs'}, spans=True))
        self.assertEqual(got, [('ops/repo_move.py', 'ops/repo_move.py'), ('lab/trading/live.py', 'lab/trading/live.py'),
                               ('../operations/ops.md#top', 'docs/operations/ops.md')])

    def test_a_dead_path_is_reported_and_a_live_one_is_not(self):
        files = ['ops/review_gates.py', 'lab/trading/live.py', 'AGENTS.md', 'docs/operations/ops.md']
        texts = {'AGENTS.md': 'See `lab/trading/live.py` and `lab/gone.py`.', 'docs/operations/ops.md': '[a](../lab/none.py)'}
        with tempfile.TemporaryDirectory() as tmp:
            for f in files:
                (Path(tmp) / f).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / f).write_text(texts.get(f, ''), encoding='utf-8')
            dead = dead_paths(Path(tmp), files, money=['lab/trading/live.py', 'lab/strat*.py', 'lab/trading/*'])
        self.assertEqual(dead, [('ops/review_gates.py', 'lab/strat*.py'), ('AGENTS.md', 'lab/gone.py'),
                                ('docs/operations/ops.md', '../lab/none.py')])

    def test_role_and_skill_paths_must_exist_and_a_matching_glob_passes(self):
        files = ['.claude/agents/backend-engineer.md', '.claude/skills/pr-driver/SKILL.md', '.claude/registry.json',
                 'lab/trading/live.py']
        texts = {'.claude/agents/backend-engineer.md': 'Work in `lab/trading/*.py` and `lab/live.py`.',
                 '.claude/skills/pr-driver/SKILL.md': 'See `lab/trading/`.',
                 '.claude/registry.json': json.dumps({'agents': {'backend-engineer': {'paths': ['lab/trading/',
                                                                                             'lab/*.py']}}})}
        with tempfile.TemporaryDirectory() as tmp:
            for f in files:
                (Path(tmp) / f).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / f).write_text(texts.get(f, ''), encoding='utf-8')
            dead = dead_paths(Path(tmp), files, money=[])
        self.assertEqual(dead, [('.claude/registry.json backend-engineer', 'lab/*.py'),
                                ('.claude/agents/backend-engineer.md', 'lab/live.py')])

    def test_history_is_never_checked(self):
        self.assertTrue(is_history('changelog.d/x.md'))
        self.assertTrue(is_history('docs/decisions/0001-x.md'))
        self.assertFalse(is_history('docs/operations/ops.md'))


if __name__ == '__main__':
    unittest.main()
