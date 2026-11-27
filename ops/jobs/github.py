"""GitHub REST for the routine jobs: urllib with ``GH_TOKEN``/``GITHUB_TOKEN``/``ALERTS_GITHUB_TOKEN`` when one is set
(the service), else the ``gh`` CLI (a Mac or cloud session). REST only: cloud sessions cannot use GraphQL.

Production's token is ``ALERTS_GITHUB_TOKEN``. Besides the alert issues (Issues read/write), the coordination job and
the Live Control Tower (#1220) read branches, compares, pull requests and their files, check runs and commit
statuses, so on this private repository that fine-grained token also needs read-only Contents, Pull requests and
Commit statuses (docs/process/controls.md "Production alerts"). An HTTP error names the call and the permission GitHub asks for,
so a check-runs read that needs more says so in ``job_runs``."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request

REPO = 'example-owner/polymarket-research-desk'
API = 'https://api.github.com/'
TIMEOUT_S = 30
CLOSES = re.compile(r'\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)', re.I)
ROLE = re.compile(r'^[ \t>*_-]*Role:?[*_]*:?[ \t*_]*([a-z][a-z-]*[a-z])', re.I | re.M)  # `Role: x`, `**Role:** x`
GATE = 'review-gates'  # a commit status (gates.yml posts it), not a check run
RELEASE_PRS = re.compile(r'^- #(\d+)', re.M)


def _token() -> str:
    return next((os.environ[k] for k in ('GH_TOKEN', 'GITHUB_TOKEN', 'ALERTS_GITHUB_TOKEN') if os.environ.get(k)), '')


def explain(method: str, path: str, err: urllib.error.HTTPError) -> str:
    """What failed, for ``job_runs``: the method and path (no query), GitHub's message and, on a fine-grained token's
    403, the permission GitHub asks for (``X-Accepted-GitHub-Permissions``). Never the token."""
    try:
        message = str(json.loads(err.read() or b'{}').get('message') or '')[:200]
    except Exception:  # no body, or not GitHub's JSON error
        message = ''
    needs = (err.headers.get('X-Accepted-GitHub-Permissions') or '') if err.headers else ''
    return (f"{method} {path.split('?')[0]}: {message or err.reason}"
            + (f' (token needs {needs})' if needs else ''))


def _gh_bin() -> str:
    target = shutil.which('gh.exe') or shutil.which('gh') or 'gh'
    if os.name == 'nt' and target.lower().endswith(('.cmd', '.bat')):
        try:
            with open(target, encoding='utf-8', errors='ignore') as f:
                content = f.read()
            m = re.search(r'"([^"]+gh\.exe)"', content, re.IGNORECASE)
            if m and os.path.exists(m.group(1)):
                return m.group(1)
        except Exception:
            pass
    return target


def call(path: str, method: str = 'GET', body: dict | None = None):
    path = path.replace('{repo}', REPO)
    token = _token()
    if token:
        req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                                              'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                return json.load(r)
        except urllib.error.HTTPError as err:
            raise urllib.error.HTTPError(err.url, err.code, explain(method, path, err), err.headers, None) from None
    gh_bin = _gh_bin()
    args = [gh_bin, 'api', path] + (['-X', method, '--input', '-'] if body else [])
    out = subprocess.run(args, input=json.dumps(body) if body else None, capture_output=True, text=True, check=True,
                         timeout=TIMEOUT_S, encoding='utf-8')
    return json.loads(out.stdout)


def ci_state(sha: str) -> str | None:
    """The state of ``sha``'s ``ci`` check (the one the rulesets require: it judges every suite) when it has one;
    else ``failure`` when any check's latest run failed, ``pending`` while one runs, ``success`` otherwise. Only the
    latest run of each check counts: a re-run or a cancelled ``gates-eval`` beside a green ``ci`` is not a red CI."""
    runs = call(f'repos/{{repo}}/commits/{sha}/check-runs?per_page=100').get('check_runs', [])
    latest = {}
    for r in runs:
        if r.get('name') not in latest or (r.get('id') or 0) > (latest[r['name']].get('id') or 0):
            latest[r.get('name')] = r
    runs = [latest['ci']] if 'ci' in latest else list(latest.values())
    if any(r.get('conclusion') in ('failure', 'timed_out', 'cancelled') for r in runs):
        return 'failure'
    return 'pending' if any(r.get('status') != 'completed' for r in runs) else ('success' if runs else None)


def closes(body: str | None) -> list[int]:
    """Issue numbers a PR body closes (``Closes #n``, ``Fixes #n``, ``Resolves #n``)."""
    return sorted({int(n) for n in CLOSES.findall(body or '')})


def gate_state(sha: str) -> str | None:
    """The ``review-gates`` commit status on ``sha`` (``success``, ``pending``, ``failure``, ``error``), or None."""
    for st in call(f'repos/{{repo}}/commits/{sha}/status').get('statuses', []):  # newest first
        if st.get('context') == GATE:
            return st.get('state')
    return None


def role_of(text: str | None) -> str | None:
    """The role a PR body or commit message names (``Role: backend-engineer``, ``**Role:** quant-researcher``);
    the last one wins, as in a commit's trailer paragraph."""
    found = ROLE.findall(text or '')
    return found[-1].lower() if found else None


def commit_role(number: int) -> str | None:
    """The ``Role:`` trailer of a PR's newest commit that carries one."""
    msgs = [c.get('commit', {}).get('message') for c in call(f'repos/{{repo}}/pulls/{number}/commits?per_page=100')]
    return next((r for m in reversed(msgs) if (r := role_of(m))), None)


def open_prs(with_files: bool = True, with_gates: bool = False) -> list[dict]:
    """Open PRs; ``with_gates`` adds the ``review-gates`` status, the labels and the body's role (the tower)."""
    out = []
    for p in call('repos/{repo}/pulls?state=open&per_page=100'):
        files = [f['filename'] for f in call(f"repos/{{repo}}/pulls/{p['number']}/files?per_page=100")] \
            if with_files else []
        row = {'number': p['number'], 'title': p['title'], 'head': p['head']['ref'], 'files': files,
               'ci': ci_state(p['head']['sha']), 'closes': closes(p.get('body')), 'draft': p.get('draft'),
               'updated_at': p.get('updated_at')}
        if with_gates:
            row.update(gate=gate_state(p['head']['sha']), labels=[lb['name'] for lb in p.get('labels', [])],
                       role=role_of(p.get('body')))
        out.append(row)
    return out


def releases(n: int = 3) -> list[dict]:
    """The last ``n`` release PRs merged into ``main`` and the PRs each lists (``ops/release.sh`` writes the body)."""
    rows = call('repos/{repo}/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=20')
    rows = sorted((p for p in rows if p.get('merged_at')), key=lambda p: p['merged_at'], reverse=True)[:n]
    out = []
    for p in rows:
        parts = (p.get('body') or '').split('## Pull requests in this release', 1)
        listed = parts[1].split('\n## ', 1)[0] if len(parts) > 1 else ''
        out.append({'number': p['number'], 'title': p['title'], 'merged_at': p['merged_at'],
                    'prs': [int(x) for x in RELEASE_PRS.findall(listed)]})
    return out


def merged_prs(n: int = 30) -> list[dict]:
    rows = call(f'repos/{{repo}}/pulls?state=closed&base=develop&sort=updated&direction=desc&per_page={n}')
    rows = sorted((p for p in rows if p.get('merged_at')), key=lambda p: p['merged_at'], reverse=True)
    return [{'number': p['number'], 'title': p['title'], 'head': p['head']['ref'], 'merged_at': p['merged_at'],
             'closes': closes(p.get('body')), 'tests': tests_added(p.get('body'))} for p in rows]


def tests_added(body: str | None) -> int | None:
    """The new-test count a PR body states (``N new tests`` / ``tests: N``), or None."""
    m = re.search(r'(\d+)\s+new\s+tests?|tests?\s*(?:added)?\s*:\s*(\d+)', body or '', re.I)
    return int(next(g for g in m.groups() if g)) if m else None
