#!/usr/bin/env python3
"""Dry run of `docs/process/repo-standard.md` against the checkout (stdlib only, read-only, no network, no AI).

The rule tables and rule lines of the standard are read from the page itself, so the page stays their one home:
the Layout table (L rules), the README places (R1), parts (R2) and length (R3), the flat-directory limit (S2), the
duplicate length (A3), the banned phrases and placeholders (A2, A4) and the Exceptions table. Every finding cites the
standard line of the rule it breaks. Finding types:

  readme_missing   a directory R1 requires has no README.md
  readme_parts     a README outside docs/ lacks a part of R2, has them out of order, or names an unknown owner role
  readme_length    a README is longer than R3 allows
  dead_link        a README link, reference link or image points at nothing (R4)
  layout           a file or directory a Layout row does not allow (L rules)
  terraform_flat   a terraform file outside every root and module (L9, S4), with its resource and import blocks
  tests_mirror     a test directory naming no package, a test beside moved code, tests outside the test trees (S1)
  flat_dir         a directory with more code files than S2 allows
  mixed_purpose    a directory mixing more kinds of files than S3 allows
  diagram          a diagram source with no image, an image with no source stamp or a stale one (its source's
                   sha256 changed), no legend, a diagram missing from it, an embed from outside the diagrams
                   folder (D rules)
  exception        an Exceptions row none of whose paths is in the tree any more (the list only shrinks)
  slop             an empty section, a banned phrase, a placeholder or a number in README prose (A1, A2, A4, A5)
  duplicate_text   a sentence that appears in two READMEs (A3)

Usage: `python3 ops/repo_standards.py [--root DIR] [--json FILE|-] [--strict] [--limit N]`. Always exits 0 (a dry
run), unless `--strict` and there is a finding: then 1. A reader judges the rest (A5, A6).
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tests'))
import test_paths_exist  # noqa: E402  (HISTORY, GITIGNORED and the checkout walk have their home there)

# The renderer owns the source stamp and how a Mermaid block is found; its folder is not a package, so load it by path.
_RENDER = Path(__file__).resolve().parent / 'diagrams' / 'render.py'
_spec = importlib.util.spec_from_file_location('diagram_render', _RENDER)
render = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render)

ROOT = Path(__file__).resolve().parent.parent
STANDARD = 'docs/process/repo-standard.md'
REGISTRY = '.claude/registry.json'
BUDGET_TEST = 'ops/tests/test_repo_budget.py'
DIAGRAM_SOURCES = 'ops/diagrams'
DIAGRAM_IMAGES = 'docs/architecture/diagrams'
LEGEND = f'{DIAGRAM_IMAGES}/README.md'

SEVERITY = {'dead_link': 'high', 'terraform_flat': 'high', 'readme_missing': 'medium', 'readme_parts': 'medium',
            'readme_length': 'medium', 'layout': 'medium', 'tests_mirror': 'medium', 'mixed_purpose': 'medium',
            'flat_dir': 'medium', 'diagram': 'medium', 'exception': 'low', 'slop': 'low', 'duplicate_text': 'low'}
ORDER = list(SEVERITY)

CODE = ('.py', '.js', '.mjs', '.sh', '.ps1')
SPAN = re.compile(r'`([^`\n]+)`')
RULE_ID = re.compile(r'\*\*([LSRDA]\d+)\b')
LAYOUT_ROW = re.compile(r'^\|\s*(L\d+)\s*\|([^|]*)\|([^|]*)\|\s*$')
EXCEPTION_ROW = re.compile(r'^\|\s*([LSRDA]\d+)\s*\|([^|]*)\|([^|]*)\|\s*$')
DRAWS = re.compile(r'^\s*(?:from|import)\s+(?:diagrams|svgdraw)\b', re.M)  # a source draws: `diagrams` or svgdraw.py
INLINE_LINK = re.compile(r'!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)')
REF_DEF = re.compile(r'^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+"[^"]*")?\s*$')
IMG_TAG = re.compile(r'<img\s[^>]*src="([^"]+)"', re.I)
IMAGE_LINK = re.compile(r'!\[[^\]]*\]\(\s*<?([^)\s>]+)')
HEADING = re.compile(r'^(#{1,6})\s+(.+?)\s*#*\s*$')
NUMBER = re.compile(r'(?<![\w#./-])(\$?\d[\d,]*(?:\.\d+)?)(\s?(?:%|bp|ms|s\b|MB|KB|GB|B\b|lines?\b|files?\b|days?\b))?')
DATE = re.compile(r'\b\d{4}-\d{2}-\d{2}\b')
ADR = re.compile(r'\bADR\s+\d+', re.I)


# ---------------------------------------------------------------- the checkout

def tracked(root: Path) -> list[str]:
    """What git tracks or would track (what GitHub shows after a commit); a walk where git cannot read the checkout."""
    try:
        out = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                             capture_output=True, check=True, timeout=60).stdout.decode('utf-8', 'replace')
        files = sorted({p for p in out.split('\0') if p and (root / p).is_file()})
        if files:
            return sorted(files)
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(test_paths_exist.repo_files(root))


def all_dirs(files: list[str]) -> set[str]:
    dirs = set()
    for f in files:
        parts = f.split('/')[:-1]
        dirs.update('/'.join(parts[:i]) for i in range(1, len(parts) + 1))
    return dirs


def children(files: list[str], dirs: set[str]) -> dict[str, tuple[list[str], list[str]]]:
    """{dir: (file names, subdirectory names)} with '.' for the root."""
    out: dict[str, tuple[list[str], list[str]]] = defaultdict(lambda: ([], []))
    for f in files:
        parent, _, name = f.rpartition('/')
        out[parent or '.'][0].append(name)
    for d in dirs:
        parent, _, name = d.rpartition('/')
        out[parent or '.'][1].append(name)
    return out


def glob_re(pattern: str) -> re.Pattern:
    """A path glob where `*` stays inside one name and `**` crosses `/`."""
    out = ''
    i = 0
    while i < len(pattern):
        if pattern.startswith('**', i):
            out += '.*'
            i += 2
        elif pattern[i] == '*':
            out += '[^/]*'
            i += 1
        elif pattern[i] == '?':
            out += '[^/]'
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r'\Z')


def path_matches(path: str, patterns: list[str]) -> bool:
    return any(glob_re(p.rstrip('/')).match(path) for p in patterns)


# ---------------------------------------------------------------- the standard

class Standard:
    """The rules read from the standard page, each with its line number."""

    def __init__(self, text: str):
        self.lines = text.splitlines()
        self.rule_line: dict[str, int] = {}
        self.layout: list[tuple[str, int, list[str], list[str]]] = []
        for n, line in enumerate(self.lines, 1):
            row = LAYOUT_ROW.match(line)
            if row:
                rule, dirs, holds = row.groups()
                self.rule_line.setdefault(rule, n)
                self.layout.append((rule, n, SPAN.findall(dirs), SPAN.findall(holds)))
            for rule in RULE_ID.findall(line):
                self.rule_line.setdefault(rule, n)
        r1 = self.block('R1')
        required, _, rest = r1.partition('Not required in:')
        self.readme_required = SPAN.findall(required.partition('Required in:')[2])
        self.readme_exempt = SPAN.findall(rest.split('. ', 1)[0])
        self.parts = self.parts_table()
        self.parts_exempt = SPAN.findall(self.block('R2').partition('exempt:')[2].split(')')[0])
        self.lab_packages = next(([h.rstrip('/') for h in holds if h.endswith('/')]
                                  for _, _, dirs, holds in self.layout if dirs == ['lab']), [])
        self.readme_cap = self.number('R3', r'at most (\d+) lines')
        self.flat_max = self.number('S2', r'at most (\d+) code files')
        self.duplicate_words = self.number('A3', r'(\d+) or more words')
        self.banned = [s.lower() for s in SPAN.findall(self.block('A2'))]
        self.placeholders = SPAN.findall(self.block('A4'))
        self.exceptions = self.exceptions_table()

    def block(self, rule: str) -> str:
        """The bullet that defines `rule`: its line and the indented lines after it."""
        start = self.rule_line.get(rule)
        if not start:
            return ''
        out = [self.lines[start - 1]]
        for line in self.lines[start:]:
            if not line.startswith('  ') or not line.strip():
                break
            out.append(line)
        return ' '.join(s.strip() for s in out)

    def number(self, rule: str, pattern: str) -> int | None:
        m = re.search(pattern, self.block(rule), re.I)
        return int(m.group(1)) if m else None

    def parts_table(self) -> list[tuple[str, str, bool]]:
        """[(part, how it is written, always required)] from the table whose header starts `| Part |`."""
        out = []
        inside = False
        for line in self.lines:
            if line.startswith('| Part |'):
                inside = True
                continue
            if inside:
                if not line.startswith('|'):
                    break
                cells = [c.strip() for c in line.strip().strip('|').split('|')]
                if len(cells) >= 3 and cells[0].startswith('`'):
                    written = SPAN.findall(cells[1])
                    out.append((cells[0].strip('`'), written[0] if written else '', cells[2] == 'always'))
        return out

    def exceptions_table(self) -> list[tuple[str, int, list[str]]]:
        """[(rule, line, paths)] from the table under `## Exceptions`."""
        out, inside = [], False
        for n, line in enumerate(self.lines, 1):
            if line.startswith('## '):
                inside = line.strip() == '## Exceptions'
                continue
            row = EXCEPTION_ROW.match(line) if inside else None
            if row and SPAN.findall(row.group(2)):
                out.append((row.group(1), n, SPAN.findall(row.group(2))))
        return out

    def exempt(self, rule: str, path: str) -> bool:
        return any(r == rule and path_matches(path, paths) for r, _, paths in self.exceptions)

    def cite(self, rule: str) -> str:
        return f'{STANDARD}:{self.rule_line.get(rule, 0)} {rule}'


# ---------------------------------------------------------------- markdown helpers

def strip_fences(lines: list[str]) -> list[str]:
    """The lines with fenced code blocks blanked, so line numbers stay true."""
    out, fence = [], None
    for line in lines:
        m = re.match(r'^\s*(```|~~~)', line)
        if fence:
            out.append('')
            if m and m.group(1) == fence:
                fence = None
        elif m:
            fence = m.group(1)
            out.append('')
        else:
            out.append(line)
    return out


def prose(line: str) -> str:
    """A line without code spans, link targets, raw URLs and HTML tags."""
    line = SPAN.sub(' ', line)
    line = re.sub(r'\]\([^)]*\)', ']', line)
    line = re.sub(r'\]\[[^\]]*\]', ']', line)
    line = re.sub(r'https?://\S+', ' ', line)
    return re.sub(r'<[^>]+>', ' ', line)


def link_targets(lines: list[str]):
    """(line number, target, is an image) for inline links, reference definitions and <img> tags."""
    for n, line in enumerate(strip_fences(lines), 1):
        images = set(IMAGE_LINK.findall(line)) | set(IMG_TAG.findall(line))
        for target in INLINE_LINK.findall(line):
            yield n, target, target in images
        for target in IMG_TAG.findall(line):
            yield n, target, True
        ref = REF_DEF.match(line)
        if ref:
            yield n, ref.group(1), ref.group(1).lower().endswith(('.svg', '.png', '.jpg', '.jpeg', '.gif'))


def resolve(readme: str, target: str) -> str | None:
    """The repo-relative path a link points at; None for URLs, anchors and mail links."""
    target = target.split('#')[0].split('?')[0]
    if not target or re.match(r'^[a-z][a-z0-9+.-]*:', target, re.I):
        return None
    if target.startswith('/'):
        return os.path.normpath(target.lstrip('/')).replace(os.sep, '/')
    base = os.path.dirname(readme)
    return os.path.normpath(os.path.join(base, target)).replace(os.sep, '/')


# ---------------------------------------------------------------- the checks

class Check:
    def __init__(self, root: Path):
        self.root = root
        self.std = Standard((root / STANDARD).read_text(encoding='utf-8'))
        self.files = tracked(root)
        self.fileset = set(self.files)
        self.dirs = all_dirs(self.files)
        self.kids = children(self.files, self.dirs)
        self.findings: list[dict] = []
        registry = json.loads((root / REGISTRY).read_text(encoding='utf-8')) if (root / REGISTRY).is_file() else {}
        self.roles = {n for n, e in registry.get('agents', {}).items() if e.get('status', 'active') != 'retired'}
        budget = root / BUDGET_TEST
        m = re.search(r'^README_MAX_LINES\s*=\s*(\d+)', budget.read_text(encoding='utf-8'), re.M) \
            if budget.is_file() else None
        self.root_cap = int(m.group(1)) if m else self.std.readme_cap
        self.readmes = [f for f in self.files if f.rsplit('/', 1)[-1] == 'README.md'
                        and not (f.startswith('docs/') and test_paths_exist.is_history(f))]
        self.templated = [f for f in self.readmes if not f.startswith('docs/')
                          and not path_matches(f, self.std.parts_exempt)]
        self.texts = {f: (root / f).read_text(encoding='utf-8', errors='replace') for f in self.readmes}

    def add(self, kind: str, path: str, line: int, rule: str, message: str, **extra) -> None:
        self.findings.append({'type': kind, 'severity': extra.pop('severity', SEVERITY[kind]), 'path': path,
                              'line': line, 'rule': self.std.cite(rule), 'message': message, **extra})

    def exists(self, rel: str) -> bool:
        rel = rel.rstrip('/')
        return rel in ('', '.') or rel in self.fileset or rel in self.dirs \
            or rel.startswith(test_paths_exist.GITIGNORED)

    def run(self) -> list[dict]:
        for step in (self.readme_missing, self.readme_template, self.dead_links, self.layout, self.tests_mirror,
                     self.flat_and_mixed, self.diagrams, self.stale_exceptions, self.slop, self.duplicates):
            step()
        self.findings.sort(key=lambda f: (ORDER.index(f['type']), f['path'], f['line']))
        return self.findings

    # R1
    def readme_missing(self) -> None:
        std = self.std
        for d in sorted(self.dirs | {'.'}):
            if not path_matches(d, std.readme_required) or path_matches(d, std.readme_exempt):
                continue
            readme = 'README.md' if d == '.' else f'{d}/README.md'
            if readme not in self.fileset:
                top = d == '.' or '/' not in d
                self.add('readme_missing', d, 0, 'R1', f'{d}/ has no README.md',
                         severity='high' if top else 'medium')

    # R2, R3
    def readme_template(self) -> None:
        legend = (self.root / LEGEND).read_text(encoding='utf-8') if LEGEND in self.fileset else ''
        for rel in self.templated:
            lines = self.texts[rel].splitlines()
            cap = self.root_cap if rel == 'README.md' else self.std.readme_cap
            if cap and len(lines) > cap and not self.std.exempt('R3', rel):
                self.add('readme_length', rel, cap + 1, 'R3', f'{len(lines)} lines, cap {cap}')
            header, headings = {}, []
            title = next((i for i, line in enumerate(lines) if line.startswith('# ')), None)
            if title is not None:
                for line in lines[title + 1:]:
                    if not line.startswith('>'):
                        break
                    for part in line.lstrip('> ').split(' · '):
                        key, sep, value = part.partition(':')
                        if sep:
                            header[key.strip().lower()] = value.strip()
            for line in strip_fences(lines):
                h = HEADING.match(line)
                if h and len(h.group(1)) == 2:
                    headings.append(h.group(2).strip())
            missing, order = [], []
            for part, written, always in self.std.parts:
                if written.startswith('>'):
                    key = written.lstrip('> ').rstrip(':').lower()
                    if not header.get(key):
                        missing.append(part)
                    elif key == 'owner' and header[key].split()[0] not in self.roles:
                        missing.append(f'{part} (role {header[key].split()[0]!r} is not an active agent)')
                    continue
                name = written.lstrip('# ').strip()
                required = always or listed(legend, rel)
                found = [i for i, h in enumerate(headings) if h.lower().startswith(name.lower())]
                if found:
                    order.append(found[0])
                elif required:
                    missing.append(part)
            if order != sorted(order):
                missing.append('parts out of order')
            here = section(lines, "What's here")
            if here and not any(line.lstrip().startswith('|') for line in here):
                missing.append("What's here (no table)")
            if missing:
                self.add('readme_parts', rel, 1, 'R2', 'missing: ' + ', '.join(missing))

    # R4
    def dead_links(self) -> None:
        sources = set(self.readmes)
        if LEGEND in self.fileset:
            sources.add(LEGEND)
        for rel in sorted(sources):
            text = self.texts.get(rel) or (self.root / rel).read_text(encoding='utf-8', errors='replace')
            for n, target, image in link_targets(text.splitlines()):
                path = resolve(rel, target)
                if path is None or path.startswith('..') or self.exists(path):
                    continue
                self.add('dead_link', rel, n, 'R4', f'{"image" if image else "link"} {target} -> {path} is missing')

    # L rules, S4
    def layout(self) -> None:
        for rule, _, dir_patterns, holds in self.std.layout:
            for d in sorted(self.dirs | {'.'}):
                if not path_matches(d, dir_patterns):
                    continue
                names, subdirs = self.kids.get(d, ([], []))
                entries = [(n, False) for n in names] + [(n + '/', True) for n in subdirs]
                for name, is_dir in sorted(entries):
                    allowed = [p for p in holds if p.endswith('/') == is_dir]
                    if any(fnmatch.fnmatchcase(name, p) for p in allowed):
                        continue
                    rel = name if d == '.' else f'{d}/{name}'
                    if not is_dir and re.match(r'test_.*\.py$', name):
                        continue  # S1 reports Python tests
                    if d == 'terraform' or d.startswith('terraform/') and not is_dir and name.endswith('.tf'):
                        self.terraform_file(rel.rstrip('/'), rule)
                    else:
                        self.add('layout', rel, 0, rule, f'{rel} is outside {rule} ({d}/ holds only '
                                                         f'{", ".join(holds[:8])}{" ..." if len(holds) > 8 else ""})')

    def terraform_file(self, rel: str, rule: str) -> None:
        if rel not in self.fileset:
            self.add('terraform_flat', rel, 0, rule, f'{rel}/ is not a terraform root or module directory')
            return
        text = (self.root / rel).read_text(encoding='utf-8', errors='replace')
        counts = {k: len(re.findall(rf'^{k}\b', text, re.M)) for k in ('resource', 'data', 'module', 'import',
                                                                        'output', 'variable')}
        held = ', '.join(f'{v} {k}' for k, v in counts.items() if v) or 'no blocks'
        self.add('terraform_flat', rel, 0, 'S4', f'{rel} sits in the single flat root ({held}); it belongs in '
                 'terraform/global/, terraform/envs/<env>/ or terraform/modules/<module>/', blocks=counts)

    # S1
    def tests_mirror(self) -> None:
        packages = {d.split('/')[1] for d in self.dirs if d.count('/') == 1 and d.startswith('lab/')
                    and f'{d}/__init__.py' in self.fileset and d.split('/')[1] in self.std.lab_packages}
        top_modules = {f[4:-3] for f in self.files if re.match(r'lab/[^/]+\.py$', f)}
        everywhere = {Path(f).stem for f in self.files if f.startswith('lab/') and f.endswith('.py')}
        moved = {}
        for f in self.files:
            m = re.match(r'lab/([^/]+)/([^/]+)\.py$', f)
            if m and m.group(1) in packages and m.group(2) != '__init__' and m.group(2) not in top_modules:
                moved.setdefault(m.group(2), m.group(1))
        for name in sorted(self.kids.get('tests', ([], []))[1]):
            if name != 'fixtures' and name not in packages and name != 'terminal':
                self.add('tests_mirror', f'tests/{name}', 0, 'S1', f'tests/{name}/ names no lab/ package')
        for name in sorted(self.kids.get('tests', ([], []))[0]):
            m = re.match(r'test_(.+)\.py$', name)
            if not m:
                continue
            stem = m.group(1)
            if stem in everywhere and stem not in moved:
                continue  # the test is named after a module that has not moved (a study, a top-level module)
            hits = [mod for mod in moved if stem == mod or stem.startswith(mod + '_')]
            text = (self.root / 'tests' / name).read_text(encoding='utf-8', errors='replace') if hits else ''
            hits = [mod for mod in hits if imports(text, moved[mod], mod)]
            if hits:
                mod = max(hits, key=len)
                self.add('tests_mirror', f'tests/{name}', 0, 'S1',
                         f'tests lab/{moved[mod]}/{mod}.py from the top of tests/; it belongs in tests/{moved[mod]}/')
        outside = defaultdict(list)
        for f in self.files:
            d, _, name = f.rpartition('/')
            if re.match(r'test_.*\.py$', name) and not (f.startswith('tests/') or f.startswith('ops/tests/')) \
                    and not test_paths_exist.is_history(f):
                outside[d or '.'].append(name)
        for d, names in sorted(outside.items()):
            self.add('tests_mirror', d, 0, 'S1', f'{len(names)} Python tests in {d}/, outside tests/ and ops/tests/',
                     files=sorted(names))

    # S2, S3
    def flat_and_mixed(self) -> None:
        for d, (names, _) in sorted(self.kids.items()):
            if d == '.' or test_paths_exist.is_history(d + '/') or d.startswith(('.github', '.claude/plans')):
                continue
            code = [n for n in names if n.endswith(CODE)]
            if self.std.flat_max and len(code) > self.std.flat_max and not self.std.exempt('S2', d):
                self.add('flat_dir', d, 0, 'S2', f'{d}/ holds {len(code)} code files directly (limit '
                         f'{self.std.flat_max})', count=len(code))
            kinds = Counter(kind_of(n) for n in names)
            kinds.pop(None, None)
            mixed = {k: v for k, v in kinds.items() if v >= 2}
            if len(mixed) > 2:
                self.add('mixed_purpose', d, 0, 'S3', f'{d}/ mixes ' + ', '.join(
                    f'{v} {k}' for k, v in sorted(mixed.items(), key=lambda kv: -kv[1])), kinds=mixed)

    # D rules
    def diagrams(self) -> None:
        legend = (self.root / LEGEND).read_text(encoding='utf-8') if LEGEND in self.fileset else None
        if legend is None:
            self.add('diagram', LEGEND, 0, 'D3', f'no legend: {LEGEND} is missing', severity='high')
        rendered = set()
        for img in sorted(f for f in self.files if f.startswith(DIAGRAM_IMAGES + '/') and f != LEGEND):
            if legend is not None and not listed(legend, img):
                self.add('diagram', img, 0, 'D3', f'{img} is not in the legend')
            stamp = render.stamp_of((self.root / img).read_text(encoding='utf-8', errors='replace'))
            if stamp is None:
                self.add('diagram', img, 0, 'D1', f'{img} names no source: render it with ops/diagrams/render.py')
                continue
            src, heading, digest = stamp
            rendered.add((src, heading))
            text = render.source_text(self.root, src, heading)
            where = f'{src}{f" under {heading!r}" if heading else ""}'
            if text is None:
                self.add('diagram', img, 0, 'D1', f'{img}: its source {where} is gone')
            elif render.digest(text) != digest:
                self.add('diagram', img, 0, 'D5', f'{img} is stale: {where} changed since it was rendered',
                         severity='high')
        for src in sorted(f for f in self.files if f.startswith(DIAGRAM_SOURCES + '/') and f.endswith('.py')):
            if not DRAWS.search((self.root / src).read_text(encoding='utf-8', errors='replace')):
                continue  # the renderer and any helper draw nothing themselves
            if (src, None) not in rendered:
                self.add('diagram', src, 0, 'D2', f'{src} has no rendered image {DIAGRAM_IMAGES}/{Path(src).stem}.svg')
            if legend is not None and not listed(legend, src):
                self.add('diagram', src, 0, 'D3', f'{src} is not in the legend')
        for rel in self.files:
            if not rel.endswith('.md') or test_paths_exist.is_history(rel):
                continue
            text = (self.root / rel).read_text(encoding='utf-8', errors='replace')
            blocks = render.mermaid_blocks(text) if '```mermaid' in text else []
            if blocks and (legend is None or not links_to(LEGEND, legend, rel)):
                self.add('diagram', rel, blocks[0][0], 'D3', f'{len(blocks)} Mermaid diagram(s) not listed in the '
                         'legend', count=len(blocks))
            for n, under, _ in blocks:
                if not any(src == rel and h and under.startswith(h) for src, h in rendered):
                    self.add('diagram', rel, n, 'D2', f'the Mermaid diagram under {under!r} has no rendered image')
        for rel in self.templated:
            for n, target, image in link_targets(self.texts[rel].splitlines()):
                path = resolve(rel, target)
                if image and path and not path.startswith(DIAGRAM_IMAGES + '/'):
                    self.add('diagram', rel, n, 'D4', f'embeds {target} from outside {DIAGRAM_IMAGES}/')

    # The Exceptions table
    def stale_exceptions(self) -> None:
        for rule, n, paths in self.std.exceptions:
            if not any(self.exists(p) for p in paths):
                self.add('exception', STANDARD, n, rule, f'the {rule} exception for {", ".join(paths)} names no path '
                         'in the tree: delete the row')

    # A1, A2, A4, A5
    def slop(self) -> None:
        scope = list(self.templated) + ([LEGEND] if LEGEND in self.fileset else [])
        banned = [(p, re.compile(r'(?<!\w)' + re.escape(p) + (r'(?!\w)' if p[-1].isalnum() else ''), re.I))
                  for p in self.std.banned]
        holders = [(p, re.compile(r'\b' + re.escape(p) + r'\b')) for p in self.std.placeholders]
        for rel in scope:
            text = self.texts.get(rel) or (self.root / rel).read_text(encoding='utf-8', errors='replace')
            lines = strip_fences(text.splitlines())
            for n, heading in empty_sections(lines):
                self.add('slop', rel, n, 'A1', f'empty section "{heading}"')
            for n, line in enumerate(lines, 1):
                if HEADING.match(line) or line.startswith('>') and n < 5:
                    continue
                plain = prose(line)
                for phrase, rx in banned:
                    if rx.search(plain):
                        self.add('slop', rel, n, 'A2', f'generic phrase "{phrase}"')
                for word, rx in holders:
                    if rx.search(plain):
                        self.add('slop', rel, n, 'A4', f'placeholder {word}')
                for number in copied_numbers(plain):
                    self.add('slop', rel, n, 'A5', f'number "{number}" in prose: name the code that owns it',
                             severity='low', judge=True)

    # A3
    def duplicates(self) -> None:
        size = self.std.duplicate_words or 8
        seen: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for rel in self.readmes:
            for n, sentence in sentences(self.texts[rel].splitlines()):
                key = ' '.join(re.findall(r'[a-z0-9]+', sentence.lower()))
                if len(key.split()) >= size:
                    seen[key].append((rel, n))
        for key, where in sorted(seen.items()):
            files = sorted({w[0] for w in where})
            if len(files) > 1:
                first = where[0]
                self.add('duplicate_text', first[0], first[1], 'A3',
                         f'"{key[:80]}" also in ' + ', '.join(f'{r}:{n}' for r, n in where[1:]),
                         also=[f'{r}:{n}' for r, n in where[1:]])


def imports(text: str, package: str, module: str) -> bool:
    """Whether a test names `lab.<package>.<module>` (an import or a mock target) or imports the module by name."""
    return bool(re.search(rf'\blab\.{package}\.{module}\b', text)
                or re.search(rf'^\s*from lab\.{package} import [^\n]*\b{module}\b', text, re.M))


def kind_of(name: str) -> str | None:
    low = name.lower()
    if re.match(r'test_.*\.py$', low) or low.endswith('_test.py'):
        return 'tests'
    if low.endswith(('.py', '.js', '.mjs', '.ts')):
        return 'code'
    if low.endswith(('.sh', '.ps1')):
        return 'scripts'
    if low.endswith('.md') and low not in ('readme.md', 'agents.md', 'claude.md'):
        return 'docs'
    if low.endswith(('.json', '.jsonl', '.toml', '.yaml', '.yml', '.csv', '.ini', '.cfg', '.txt', '.hcl', '.tfvars',
                     '.example', '.parquet')):
        return 'config or data'
    if low.endswith('.tf'):
        return 'infrastructure'
    return None


def section(lines: list[str], name: str) -> list[str]:
    out, inside = [], False
    for line in lines:
        h = HEADING.match(line)
        if h:
            if inside:
                break
            inside = len(h.group(1)) == 2 and h.group(2).lower().startswith(name.lower())
            continue
        if inside:
            out.append(line)
    return out


def empty_sections(lines: list[str]):
    heads = [(i, HEADING.match(line)) for i, line in enumerate(lines)]
    heads = [(i, m) for i, m in heads if m]
    for k, (i, m) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        nxt = heads[k + 1][1] if k + 1 < len(heads) else None
        if nxt is not None and len(nxt.group(1)) > len(m.group(1)):
            continue  # a heading whose content is its subsections
        if not any(line.strip() for line in lines[i + 1:end]):
            yield i + 1, m.group(2)


def copied_numbers(plain: str) -> list[str]:
    plain = DATE.sub(' ', ADR.sub(' ', plain))
    plain = re.sub(r'^\s*(?:[-*]|\d+\.)\s+', ' ', plain)
    out = []
    for m in NUMBER.finditer(plain):
        value, unit = m.group(1), m.group(2) or ''
        digits = value.lstrip('$').replace(',', '')
        try:
            number = float(digits)
        except ValueError:
            continue
        if re.fullmatch(r'(19|20)\d\d', digits) and not unit:
            continue  # a year
        if unit or value.startswith('$') or number >= 10:
            out.append((value + unit).strip())
    return out


def sentences(lines: list[str]):
    """(line number, sentence) for prose, split on sentence ends; table cells and list items stand alone. The
    header's Owner line is the same shape in every README, so it is not prose."""
    clean = strip_fences(lines)
    for n, line in enumerate(clean, 1):
        if HEADING.match(line) or line.startswith('> Owner:'):
            continue
        cells = line.strip().strip('|').split('|') if line.lstrip().startswith('|') else [line]
        for cell in cells:
            for part in re.split(r'(?<=[.!?])\s+', prose(cell)):
                part = part.strip(' -*>')
                if part:
                    yield n, part


def mentions(text: str, name: str) -> bool:
    """Whether `name` appears in `text` as a whole path, not as the tail of a longer one."""
    return bool(re.search(r'(?<![\w/.-])' + re.escape(name) + r'(?![\w/-])', text))


def listed(legend: str, rel: str) -> bool:
    """Whether the legend links to `rel`, names its repo path, or (an image beside it) names the file."""
    near = rel.startswith(DIAGRAM_IMAGES + '/') and mentions(legend, rel.rsplit('/', 1)[-1])
    return near or mentions(legend, rel) or links_to(LEGEND, legend, rel)


def links_to(legend_rel: str, legend: str, target: str) -> bool:
    return any(resolve(legend_rel, t) == target for _, t, _ in link_targets(legend.splitlines()))


# ---------------------------------------------------------------- output

def summary(findings: list[dict], limit: int) -> str:
    counts = Counter(f['type'] for f in findings)
    out = [f'repo-standards dry run: {len(findings)} findings against {STANDARD}']
    out += [f'  {t:<15} {counts[t]:>4}' for t in ORDER if counts[t]]
    for t in ORDER:
        rows = [f for f in findings if f['type'] == t]
        if not rows:
            continue
        out.append(f'\n{t} ({len(rows)}):')
        for f in rows[:limit]:
            where = f"{f['path']}:{f['line']}" if f['line'] else f['path']
            out.append(f"  [{f['severity']}] {where}: {f['message']}  ({f['rule']})")
        if len(rows) > limit:
            out.append(f'  ... {len(rows) - limit} more (--json)')
    return '\n'.join(out)


def report(root: Path) -> dict:
    findings = Check(root).run()
    try:
        commit = subprocess.run(['git', '-C', str(root), 'rev-parse', '--short', 'HEAD'], capture_output=True,
                                text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = ''
    counts = Counter(f['type'] for f in findings)
    return {'standard': STANDARD, 'commit': commit, 'counts': {t: counts[t] for t in ORDER},
            'findings': findings}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--root', type=Path, default=ROOT)
    ap.add_argument('--json', help='write the findings as JSON to this file (- for stdout)')
    ap.add_argument('--strict', action='store_true', help='exit 1 when there is any finding')
    ap.add_argument('--limit', type=int, default=8, help='findings shown per type in the summary')
    args = ap.parse_args(argv)
    data = report(args.root.resolve())
    if args.json == '-':
        print(json.dumps(data, indent=1))
    else:
        if args.json:
            Path(args.json).write_text(json.dumps(data, indent=1) + '\n', encoding='utf-8')
        print(summary(data['findings'], args.limit))
    return 1 if args.strict and data['findings'] else 0


if __name__ == '__main__':
    sys.exit(main())
