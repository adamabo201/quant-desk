"""Find, and on request delete, remote branches (or, with ``--worktrees``, local worktrees) whose work is finished.
Entry point: ``ops/github/prune_stale_branches.sh``.

    ops/github/prune_stale_branches.sh                      # dry run (the default): the plan, nothing deleted
    ops/github/prune_stale_branches.sh --execute            # delete the ``merged`` and ``pr_done`` branches
    ops/github/prune_stale_branches.sh --execute --include-stale [--stale-days 45]   # and the stale ones too
    ops/github/prune_stale_branches.sh --worktrees          # dry run: the local worktrees that are finished

Each ``origin`` branch gets one class, first match wins:

* ``protected``: ``main``, ``develop``, ``data`` (the routines' output branch), ``staging`` (the staging preview
  pointer), ``record-hashes`` (the daily curve hashes, #3263), ``release/*``, ``agy/*`` (Antigravity's),
  ``archive/*``, ``gh-pages``, and any ``--protect`` pattern. Never deleted.
* ``open_pr``: the head of an open pull request. Never deleted.
* ``merged``: its head is an ancestor of ``origin/develop`` or ``origin/main``: every commit is already in.
* ``pr_done``: its head is exactly the head commit of a merged pull request (a squash or a merge whose branch moved
  no further): the PR is the record.
* ``stale``: no open PR and the last commit is older than ``--stale-days`` (default 30). Deleted only with
  ``--include-stale``; its tip is printed so ``git push origin <sha>:refs/heads/<name>`` restores it.
* ``active``: everything else. Kept.

``--execute`` deletes in batches of 20 with ``git push origin --delete`` and prints each tip SHA first. Pull requests
are read with ``gh api`` page by page (the cloud adapter refuses ``--paginate``'s links). Exit 0; 1 when a delete
failed.

``--worktrees`` lists the local worktrees of this clone instead, and also only prints by default. Each gets one class,
first match wins; only ``missing``, ``merged`` and ``pr_closed`` are marked REMOVE:

* ``main``: the main checkout. ``locked``: ``git worktree lock``-ed. ``orphan``: a directory under
  ``.claude/worktrees/`` that git does not know (listed, never removed: the owner deletes it by hand).
* ``missing``: its directory is gone (only git's record is left). A Windows path (``C:/Users/...``, written by
  Windows git) is mapped to ``/mnt/c/Users/...`` under WSL, and a WSL path (``/mnt/c/...``, written by WSL git) to
  ``C:/...`` under Windows, before it is checked, so neither is ever ``missing`` for that.
* ``unreadable``: ``git status`` failed there. ``dirty``: uncommitted or untracked files. ``open_pr``: its branch is
  an open PR's head. ``unpushed``: its HEAD is on no remote-tracking branch. ``recent``: touched in the last
  ``--recent-hours`` (default 12), so a session that just started is safe.
* ``merged``: HEAD is an ancestor of ``origin/develop`` or ``origin/main``. ``pr_closed``: its branch is the head of
  a closed (merged or not) PR. ``active``: everything else.

``--worktrees --execute`` (the owner's command) runs ``git worktree remove`` (never ``--force``) on each REMOVE row,
drops a ``missing`` row's record from ``.git/worktrees/``, and prints, not runs, the removal of a worktree the other
side made (a Windows path under WSL, a WSL path under Windows), which only that side's git can do. It never runs ``git worktree prune``: under WSL that would drop
every live worktree with a Windows path.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
import sys
from datetime import datetime, timedelta, timezone

PROTECTED = ('main', 'develop', 'data', 'staging', 'record-hashes', 'release/*', 'agy/*', 'archive/*', 'gh-pages')
STALE_DAYS = 30
BATCH = 20
CLASSES = ('protected', 'open_pr', 'merged', 'pr_done', 'stale', 'active')
WT_REMOVE = ('missing', 'merged', 'pr_closed')
RECENT_HOURS = 12
DRIVE = re.compile(r'^([A-Za-z]):[\\/]')
WSL_ROOT = '/mnt'  # where WSL mounts the Windows drives
WINDOWS = os.name == 'nt'


def gh_cmd() -> tuple[str, ...]:
    """The gh to run: ``PRUNE_GH`` (a test fake) or ``gh``. A ``.py`` fake runs with this interpreter, since Windows
    cannot exec an extensionless script."""
    gh = os.environ.get('PRUNE_GH', 'gh')
    return (sys.executable, gh) if gh.endswith('.py') else (gh,)


def sh(*args: str, check: bool = True) -> str:
    return subprocess.run(args, check=check, capture_output=True, text=True, encoding='utf-8', errors='replace').stdout


def git(*args: str, check: bool = True) -> str:
    return sh(os.environ.get('PRUNE_GIT', 'git'), *args, check=check)


def gh_pages(path: str, max_pages: int = 50) -> list:
    out = []
    for page in range(1, max_pages + 1):
        sep = '&' if '?' in path else '?'
        rows = json.loads(sh(*gh_cmd(), 'api', f'{path}{sep}per_page=100&page={page}') or '[]')
        out += rows
        if len(rows) < 100:
            return out
    raise RuntimeError(f'more than {max_pages} pages of {path}: refusing to plan on a partial list')


def remote_branches() -> dict[str, dict]:
    """``{name: {sha, at}}`` of every ``origin`` branch (``HEAD`` aside)."""
    out = {}
    fmt = '%(refname:strip=3)%09%(objectname)%09%(committerdate:iso-strict)'
    for line in git('for-each-ref', f'--format={fmt}', 'refs/remotes/origin').splitlines():
        name, sha, at = line.split('\t')
        if name != 'HEAD':
            out[name] = {'sha': sha, 'at': at}
    return out


def is_ancestor(sha: str, ref: str) -> bool:
    return subprocess.run([os.environ.get('PRUNE_GIT', 'git'), 'merge-base', '--is-ancestor', sha, ref],
                          capture_output=True).returncode == 0


def classify(name: str, b: dict, open_heads: set[str], merged_pr_heads: set[str], now: datetime,
             stale_days: int, protect: tuple[str, ...], bases: tuple[str, ...]) -> str:
    if any(fnmatch.fnmatchcase(name, p) for p in protect):
        return 'protected'
    if name in open_heads:
        return 'open_pr'
    if any(is_ancestor(b['sha'], base) for base in bases):
        return 'merged'
    if b['sha'] in merged_pr_heads:
        return 'pr_done'
    try:
        at = datetime.fromisoformat(b['at'])
    except ValueError:
        return 'active'
    return 'stale' if now - at > timedelta(days=stale_days) else 'active'


def plan(repo: str, now: datetime | None = None, stale_days: int = STALE_DAYS, protect: tuple[str, ...] = ()) -> dict:
    now = now or datetime.now(timezone.utc)
    branches = remote_branches()
    open_prs = gh_pages(f'repos/{repo}/pulls?state=open')
    closed = gh_pages(f'repos/{repo}/pulls?state=closed')
    open_heads = {p['head']['ref'] for p in open_prs if (p.get('head') or {}).get('repo', {}).get('full_name') == repo}
    merged_heads = {p['head']['sha'] for p in closed if p.get('merged_at')}
    bases = tuple(f'origin/{b}' for b in ('develop', 'main') if b in branches)
    rows = []
    for name, b in sorted(branches.items()):
        cls = classify(name, b, open_heads, merged_heads, now, stale_days, PROTECTED + tuple(protect), bases)
        rows.append({'branch': name, 'class': cls, 'sha': b['sha'], 'last_commit': b['at']})
    counts = {c: sum(r['class'] == c for r in rows) for c in CLASSES}
    return {'repo': repo, 'at': now.isoformat(timespec='seconds'), 'stale_days': stale_days, 'counts': counts, 'branches': rows}


def delete(names: list[str]) -> list[str]:
    failed = []
    for i in range(0, len(names), BATCH):
        chunk = names[i:i + BATCH]
        r = subprocess.run([os.environ.get('PRUNE_GIT', 'git'), 'push', 'origin', '--delete', *chunk],
                           capture_output=True, text=True)
        if r.returncode != 0:
            failed += chunk
            print(r.stderr.strip(), file=sys.stderr)
    return failed


def wsl_drive(path: str) -> re.Match | None:
    """``/mnt/<d>/...``: a path WSL git wrote for a Windows drive."""
    return re.match(rf'^{re.escape(WSL_ROOT)}/([a-z])(/|$)', path)


def foreign(path: str) -> bool:
    """A path the other side's git wrote: a Windows path under WSL, a WSL drive path under Windows."""
    return bool(wsl_drive(path)) if WINDOWS else bool(DRIVE.match(path))


def local_path(path: str) -> str:
    """A path as this host sees it: ``C:/a/b`` (or ``C:\\a\\b``) is ``/mnt/c/a/b`` under WSL, and ``/mnt/c/a/b`` is
    ``C:/a/b`` under Windows; any other path unchanged."""
    if WINDOWS:
        m = wsl_drive(path)
        return f'{m.group(1).upper()}:/' + path[m.end():] if m else path
    m = DRIVE.match(path)
    return f'{WSL_ROOT}/{m.group(1).lower()}/' + path[3:].replace('\\', '/') if m else path


def same_path(a: str, b: str) -> bool:
    return os.path.normpath(local_path(a)) == os.path.normpath(local_path(b))


def worktrees() -> list[dict]:
    """``git worktree list --porcelain`` as rows ``{path, head, branch, locked}``, the main checkout first."""
    rows, cur = [], {}
    for line in git('worktree', 'list', '--porcelain').splitlines() + ['']:
        key, _, val = line.partition(' ')
        if not line:
            if cur:
                rows.append(cur)
            cur = {}
        elif key == 'worktree':
            cur = {'path': val, 'head': '', 'branch': '', 'locked': False}
        elif key == 'HEAD':
            cur['head'] = val
        elif key == 'branch':
            cur['branch'] = val.removeprefix('refs/heads/')
        elif key == 'locked':
            cur['locked'] = True
    return rows


def admin_dirs(common: str) -> dict[str, str]:
    """``{worktree path: its .git/worktrees/<id> dir}``, read from each ``gitdir`` file."""
    out = {}
    base = os.path.join(common, 'worktrees')
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, name, 'gitdir'), encoding='utf-8') as f:
                gitdir = f.read().strip()
        except OSError:
            continue
        out[os.path.dirname(gitdir)] = os.path.join(base, name)
    return out


def touched(admin: str) -> float:
    """Newest mtime of the worktree's HEAD and index, as git keeps them in its admin dir."""
    times = [os.path.getmtime(os.path.join(admin, f)) for f in ('HEAD', 'index') if os.path.exists(os.path.join(admin, f))]
    return max(times, default=0.0)


def status(admin: str, path: str) -> str | None:
    """``git status --porcelain`` of a worktree, read through its admin dir so a Windows-made ``.git`` file (a
    ``C:/`` gitdir WSL git cannot follow) does not matter; None when git fails. Writes nothing (no optional locks)."""
    r = subprocess.run([os.environ.get('PRUNE_GIT', 'git'), '--no-optional-locks', f'--git-dir={admin}',
                        f'--work-tree={path}', 'status', '--porcelain'], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def classify_worktree(w: dict, admin: str | None, open_heads: set[str], closed_heads: dict[str, int],
                      bases: tuple[str, ...], now: float, recent_hours: float) -> tuple[str, str]:
    """``(class, reason)`` of one non-main worktree."""
    path = local_path(w['path'])
    if w['locked']:
        return 'locked', 'git worktree lock'
    if not os.path.isdir(path):
        return 'missing', f'{path} does not exist'
    out = status(admin, path) if admin else None
    if out is None:
        return 'unreadable', 'git status failed'
    if out.strip():
        return 'dirty', f'{len(out.splitlines())} changed or untracked path(s)'
    if w['branch'] in open_heads:
        return 'open_pr', 'branch has an open PR'
    if not git('for-each-ref', '--count=1', '--contains', w['head'], 'refs/remotes', check=False).strip():
        return 'unpushed', 'HEAD is on no remote branch'
    age_h = (now - touched(admin)) / 3600
    if age_h < recent_hours:
        return 'recent', f'touched {age_h:.1f}h ago'
    if any(is_ancestor(w['head'], b) for b in bases):
        return 'merged', 'HEAD is in ' + next(b for b in bases if is_ancestor(w['head'], b))
    if w['branch'] in closed_heads:
        return 'pr_closed', f"PR #{closed_heads[w['branch']]} closed"
    return 'active', f'touched {age_h / 24:.0f}d ago'


def worktree_plan(repo: str, now: float | None = None, recent_hours: float = RECENT_HOURS) -> list[dict]:
    """One row per worktree and per unregistered directory under ``.claude/worktrees/``."""
    now = now or time.time()
    common = os.path.abspath(git('rev-parse', '--git-common-dir').strip())
    admins = admin_dirs(common)
    wts = worktrees()
    open_heads = {p['head']['ref'] for p in gh_pages(f'repos/{repo}/pulls?state=open')}
    closed_heads: dict[str, int] = {}
    for p in gh_pages(f'repos/{repo}/pulls?state=closed'):
        ref = p['head']['ref']
        closed_heads[ref] = max(closed_heads.get(ref, 0), p.get('number', 0))
    bases = tuple(b for b in ('origin/develop', 'origin/main') if git('rev-parse', '--verify', '-q', b, check=False).strip())
    rows = []
    for i, w in enumerate(wts):
        admin = next((a for p, a in admins.items() if same_path(p, w['path'])), None)
        cls, why = ('main', 'the main checkout') if i == 0 else classify_worktree(
            w, admin, open_heads, closed_heads, bases, now, recent_hours)
        rows.append({'path': w['path'], 'branch': w['branch'] or '(detached)', 'head': w['head'], 'class': cls,
                     'reason': why, 'admin': admin})
    pool = os.path.join(local_path(wts[0]['path']), '.claude', 'worktrees')
    for name in sorted(os.listdir(pool)) if os.path.isdir(pool) else []:
        d = os.path.join(pool, name)
        if os.path.isdir(d) and not any(same_path(w['path'], d) for w in wts):
            rows.append({'path': d, 'branch': '', 'head': '', 'class': 'orphan', 'reason': 'not a registered worktree',
                         'admin': None})
    return rows


def remove_worktrees(rows: list[dict]) -> int:
    """The owner's ``--execute``: remove each REMOVE row; returns the number of failures."""
    failed = 0
    for r in rows:
        if r['class'] == 'missing':
            print(f"dropping record of {r['path']} at {r['head']}")
            shutil.rmtree(r['admin'])
        elif foreign(r['path']):
            side = 'WSL' if WINDOWS else 'Windows'
            print(f"skipped {r['path']}: made by {side} git, run from {side}: git worktree remove \"{r['path']}\"")
        else:
            print(f"removing {r['path']} at {r['head']} (restore: git worktree add {r['path']} {r['head']})")
            p = subprocess.run([os.environ.get('PRUNE_GIT', 'git'), 'worktree', 'remove', r['path']],
                               capture_output=True, text=True)
            if p.returncode != 0:
                failed += 1
                print(p.stderr.strip(), file=sys.stderr)
    return failed


def worktrees_main(args) -> int:
    rows = worktree_plan(args.repo, recent_hours=args.recent_hours)
    doomed = [r for r in rows if r['class'] in WT_REMOVE]
    if args.json:
        print(json.dumps({'worktrees': rows, 'remove': [r['path'] for r in doomed], 'execute': args.execute}, indent=1))
    else:
        for r in rows:
            mark = 'REMOVE' if r in doomed else 'keep  '
            print(f"{mark} {r['class']:<10} {r['head'][:12]:<12} {r['branch']:<40} {r['path']}  ({r['reason']})")
        counts = {c: n for c in dict.fromkeys(r['class'] for r in rows) if (n := sum(r['class'] == c for r in rows))}
        print(f"{len(doomed)} to remove; {counts}" + ('' if args.execute else ' (dry run: --execute is the owner\'s)'))
    if not args.execute or not doomed:
        return 0
    return 1 if remove_worktrees(doomed) else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='ops/github/prune_stale_branches.sh')
    ap.add_argument('--execute', action='store_true', help='delete (default: dry run)')
    ap.add_argument('--include-stale', action='store_true', help='also delete stale unmerged branches')
    ap.add_argument('--stale-days', type=int, default=STALE_DAYS)
    ap.add_argument('--protect', action='append', default=[], help='an extra glob never deleted (repeatable)')
    ap.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY', 'example-owner/polymarket-research-desk'))
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--worktrees', action='store_true', help='list finished local worktrees instead of branches')
    ap.add_argument('--recent-hours', type=float, default=RECENT_HOURS, help='--worktrees: keep any touched since')
    args = ap.parse_args(argv)
    if args.worktrees:
        return worktrees_main(args)
    git('fetch', '--prune', 'origin')
    p = plan(args.repo, stale_days=args.stale_days, protect=tuple(args.protect))
    doomed = [r for r in p['branches'] if r['class'] in ('merged', 'pr_done') or (args.include_stale and r['class'] == 'stale')]
    if args.json:
        print(json.dumps(p | {'delete': [r['branch'] for r in doomed], 'execute': args.execute}, indent=1))
    else:
        for r in p['branches']:
            mark = 'DELETE' if r in doomed else 'keep  '
            print(f"{mark} {r['class']:<9} {r['sha'][:12]} {r['last_commit'][:10]} {r['branch']}")
        print(f"{len(doomed)} to delete; {p['counts']}" + ('' if args.execute else ' (dry run: --execute deletes)'))
    if not args.execute or not doomed:
        return 0
    for r in doomed:
        print(f"deleting {r['branch']} at {r['sha']} (restore: git push origin {r['sha']}:refs/heads/{r['branch']})")
    return 1 if delete([r['branch'] for r in doomed]) else 0


if __name__ == '__main__':
    raise SystemExit(main())
