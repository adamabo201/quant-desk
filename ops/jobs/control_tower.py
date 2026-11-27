"""The Live Control Tower: the body of issue #1220, the owner's one-page CEO view, rewritten in place (never a comment).

Top-down by importance, all deterministic (0 tokens):

1. **Headline**: production (``main``'s commit, its CI, the last release, open health alerts), alerts open, money
   against T-bills (``lab.research.drift``'s latest record per live sleeve: fill NAV after fees minus 3-month T-bills, with its
   ``as_of``; "not wired" when the job has no record, never a guessed number) and today's LLM spend (``job_runs``).
2. **Waiting on you (the owner)**: first the **Owner decisions** block (#2921), headed by its week (Monday's date): one
   line per open issue labelled ``status:needs-user``, oldest first, the recommended answer first, then the issue and
   how long ago it was asked (the issue's opening date). The recommendation is the first line of the issue body that
   starts with ``Recommendation:`` or ``Recommend:`` (any case; a leading ``-``, ``>`` or ``**`` is allowed); with
   none the line says "no recommendation written". Then the "Waiting on the owner" list of ``.claude/STATE.md`` (where
   that file is absent, as in the image, the list already in #1220 is kept), then what else GitHub says needs the
   owner: a non-draft PR on a money path (``ops/review_gates.py`` MONEY_PATHS) without ``risk:approve``, a PR
   labelled ``status:needs-user`` or ``owner``, an issue labelled ``owner`` only, a dated milestone in STATE.md
   whose date has passed, and an owner decision in ``docs/decisions/LEDGER.md`` whose ``Review:`` date has passed
   (``ledger_reviews``, #2919).
3. **Workstreams**: one row per open issue that is work (not an alert or the tower threads) and per open PR
   that closes none, grouped by owner role (``owner_role``), with its PRs' CI and ``review-gates`` state, idle days and
   the next step (``next_step``). Hanging items (``STALE_DAYS``) are named under the table.
4. **Health & alerts**: ``develop`` CI, open alert issues by class with age, the routine jobs' last runs, anomalies,
   and the ``ROADMAP.md`` "Now" items whose every issue and PR is closed (``roadmap_done``: move them out of Now; the
   one check kept from the retired weekly digest, ADR 0014).
5. **Shipped recently**: the last releases to ``main`` with the PRs each carried, the last 5 PRs merged into develop,
   and links to the wiki (``WIKI``): its generated Changes page and the session reports (#2047).

An optional Notes section carries the coordination job's one-call summary of new #1522 comments. ``update`` edits the
issue only with ``apply`` and only when the body changed. CLI: ``python -m ops.jobs.control_tower [--apply]``.
"""
from __future__ import annotations

import argparse
import base64
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ops.jobs import common, github

ISSUE = 1220
THREADS = (1220, 1522)  # the tower and the coordination thread: never a workstream
STALE_DAYS = 3   # a PR untouched this long, or an `in-progress` issue with no open PR, is hanging: merge, fix or close
STATE = common.ROOT / '.claude' / 'STATE.md'
ROADMAP = common.ROOT / 'ROADMAP.md'
LEDGER = common.ROOT / 'docs' / 'decisions' / 'LEDGER.md'
WAITING = '## Waiting on the owner'
DECISION = 'status:needs-user'
OWNER_LABELS = (DECISION, 'owner')
NOT_WORK = ('alert',)   # label prefixes of issues that are signals, not work
HEALTH_ALERTS = ('alert:healthz', 'alert:watchdog')
RELEASE_HEADS = ('release/candidate', 'main')  # ops/release.sh's release and back-merge PRs
WIKI = f'https://github.com/{github.REPO}/blob/main/docs/wiki'   # the in-repo wiki (docs/wiki/Home.md)
_SECTION = re.compile(r'^## Waiting on the owner[^\n]*\n(.*?)(?=^## |\Z)', re.S | re.M)
_MILESTONES = re.compile(r'^## Dated milestones[^\n]*\n(.*?)(?=^## |\Z)', re.S | re.M)
_DATED = re.compile(r'^- ~?(\d{4}-\d\d-\d\d):\s*(.+)$', re.M)
_DECISION_LINE = re.compile(r'^(?:User|Owner) decision \((\d{4}-\d\d-\d\d)[^)]*\)[:,]?\s*(.*)', re.S)
_REVIEW = re.compile(r'\bReview: (\d{4}-\d\d-\d\d)\b')
_NOW = re.compile(r'^## Now[^\n]*\n(.*?)(?=^## |\Z)', re.S | re.M)
_RECOMMEND = re.compile(r'^[\s>*-]*recommend(?:ation)?\**\s*:\s*\**\s*(.+?)\s*$', re.I | re.M)


def waiting_from(text: str | None) -> str | None:
    m = _SECTION.search(text or '')
    return m.group(1).strip() if m else None


def overdue(text: str | None, today: date) -> list[tuple[str, str]]:
    """STATE.md's dated milestones (``- 2026-11-01: x`` or ``- ~2026-11-01: x``) whose day is before ``today``."""
    m = _MILESTONES.search(text or '')
    return [(d, what.strip()) for d, what in _DATED.findall(m.group(1) if m else '') if date.fromisoformat(d) < today]


def ledger_reviews(text: str | None, today: date) -> list[tuple[str, str, str]]:
    """The ledger's owner decisions whose ``Review: YYYY-MM-DD`` is before ``today``, oldest review first: the review
    date, the day decided and how the line starts. A line with no review date (decided before 2026-11-22) is never
    listed; re-dating the ``Review:`` field after the review clears it."""
    out = []
    for para in re.split(r'\n\s*\n', text or ''):
        m = _DECISION_LINE.match(para.strip())
        reviews = _REVIEW.findall(para)
        if m and reviews and date.fromisoformat(reviews[-1]) < today:
            out.append((reviews[-1], m.group(1), ' '.join(m.group(2).split())[:90]))
    return sorted(out)


def recommendation(body: str | None) -> str | None:
    """The first ``Recommendation:`` or ``Recommend:`` line of an issue body, without the label; None when absent."""
    m = _RECOMMEND.search(body or '')
    text = m.group(1).strip('* ')[:160] if m else ''
    return text or None


def roadmap_done(text: str | None, open_numbers: set[int]) -> list[str]:
    """The ``ROADMAP.md`` "Now" items (a ``- `` line and its indented continuation) that name issues or PRs, none of
    them open: the item is done or dead and belongs out of Now. Each is returned as its first 60 characters."""
    m = _NOW.search(text or '')
    items: list[str] = []
    for line in (m.group(1) if m else '').splitlines():
        if line.startswith('- '):
            items.append(line[2:].strip())
        elif line.startswith(' ') and items:
            items[-1] += ' ' + line.strip()
    return [item[:60] for item in items
            if (nums := {int(n) for n in re.findall(r'#(\d+)', item)}) and not nums & open_numbers]


def _roadmap() -> str | None:
    """``ROADMAP.md`` from the checkout, else (the image has none) from ``develop`` on GitHub; None when unreadable."""
    if ROADMAP.exists():
        return ROADMAP.read_text(encoding='utf-8')
    try:
        return base64.b64decode(github.call('repos/{repo}/contents/ROADMAP.md?ref=develop')['content']).decode()
    except Exception:  # shown as unreadable, never guessed
        return None


def _labels(x: dict) -> list[str]:
    return [lb if isinstance(lb, str) else lb['name'] for lb in x.get('labels', [])]


def _money(records: dict) -> dict | str:
    return records or ('not wired: no drift record under LAB_LIVE_DIR (the service\'s hourly `drift` job writes '
                       '`drift.jsonl`)')


def collect(db: Path | None = None, now: datetime | None = None, current_body: str = '') -> dict:
    now = now or datetime.now(timezone.utc)
    con = common.connect(db)
    try:
        spend = common.spend(con, now.date().isoformat())
        since = (now - timedelta(hours=24)).isoformat(timespec='seconds')
        anomalies = [dict(r) for r in con.execute(
            'SELECT check_name, subject, COUNT(*) AS n, MAX(at) AS last FROM anomalies WHERE at >= ? '
            'GROUP BY check_name, subject ORDER BY last DESC LIMIT 15', (since,))]
        last = [dict(r) for r in con.execute(
            "SELECT job, status, started_at FROM job_runs WHERE id IN (SELECT MAX(id) FROM job_runs "
            "WHERE status NOT IN ('acted', 'act_error') GROUP BY job) ORDER BY job")]
    finally:
        con.close()
    try:
        from lab.research import drift
        money = _money(drift.latest())
    except Exception as e:  # a missing or unreadable log is shown, not hidden
        money = f'unavailable ({type(e).__name__}: {str(e)[:80]})'
    from ops.review_gates import money_files
    develop = github.call('repos/{repo}/branches/develop')['commit']['sha']
    main = github.call('repos/{repo}/branches/main')['commit']['sha']
    issues = [{'number': i['number'], 'title': i['title'], 'labels': _labels(i), 'created_at': i.get('created_at'),
               'updated_at': i.get('updated_at'),
               'recommendation': recommendation(i.get('body')) if DECISION in _labels(i) else None}
              for i in github.call('repos/{repo}/issues?state=open&per_page=100') if 'pull_request' not in i]
    prs = github.open_prs(with_files=True, with_gates=True)
    for p in prs:
        p['money'] = money_files(p.pop('files', []))
        if not p.get('role') and not any(lb.startswith('role:') for lb in p.get('labels', [])):
            p['role'] = github.commit_role(p['number'])
    text = STATE.read_text(encoding='utf-8') if STATE.exists() else None
    roadmap = _roadmap()
    open_numbers = {i['number'] for i in issues} | {p['number'] for p in prs}
    return {'now': now, 'develop_ci': github.ci_state(develop), 'develop_sha': develop[:8],
            'main_ci': github.ci_state(main), 'main_sha': main[:8], 'releases': github.releases(),
            'spend': spend, 'budget': common.LLMConfig.from_env().budget_usd, 'last_runs': last,
            'anomalies': anomalies, 'money': money, 'open_prs': prs, 'merged': github.merged_prs()[:5],
            'issues': issues, 'open_issues': len(issues),
            'in_progress': [i['number'] for i in issues if 'in-progress' in i['labels']],
            'alerts': sum(1 for i in issues if is_alert(i)),
            'waiting': waiting_from(text) if text is not None else waiting_from(current_body),
            'overdue': overdue(text, now.date()),
            'ledger_reviews': ledger_reviews(LEDGER.read_text(encoding='utf-8') if LEDGER.exists() else None,
                                             now.date()),
            'roadmap_done': roadmap_done(roadmap, open_numbers) if roadmap is not None else None}


def _refs(nums: list[int]) -> str:
    return ', '.join(f'#{n}' for n in nums) or '—'


def _idle_days(p: dict, now: datetime) -> int | None:
    if not p.get('updated_at'):
        return None
    return (now - datetime.fromisoformat(p['updated_at'].replace('Z', '+00:00'))).days


def hanging(s: dict) -> list[str]:
    """PRs idle ``STALE_DAYS`` or more and ``in-progress`` issues no open PR closes: each needs merge, fix or close."""
    out = [f"#{p['number']} idle {d} d" for p in s['open_prs']
           if (d := _idle_days(p, s['now'])) is not None and d >= STALE_DAYS]
    covered = {n for p in s['open_prs'] for n in p.get('closes', [])}
    out += [f"#{n} in-progress, no open PR" for n in s.get('in_progress', []) if n not in covered]
    return out


def is_work(issue: dict) -> bool:
    return issue['number'] not in THREADS and not any(lb.startswith(NOT_WORK) for lb in _labels(issue))


def needs_risk(p: dict) -> bool:
    """A ready feature PR on a money path without ``risk:approve`` whose ``review-gates`` is not green: it waits on a
    verdict. Release and back-merge PRs (label ``release``) carry PRs already judged, so they never wait on one."""
    labels = p.get('labels', [])
    return (bool(p.get('money')) and not p.get('draft') and 'risk:approve' not in labels and 'release' not in labels
            and p.get('head') not in RELEASE_HEADS and p.get('gate') != 'success')


def is_alert(issue: dict) -> bool:
    labels = _labels(issue)
    return any(lb == 'alert' or lb.startswith('alert:') for lb in labels)


def needs_owner(x: dict) -> bool:
    return any(lb in OWNER_LABELS for lb in _labels(x))


def owner_role(issue: dict | None, prs: list[dict]) -> str:
    """Who is in charge: the issue's ``role:*`` label, else a linked PR's ``role:*`` label, else the role its body
    names (``**Role:**``), else its newest commit's ``Role:`` trailer; ``unassigned`` when none says."""
    for lb in _labels(issue or {}) + [lb for p in prs for lb in p.get('labels', [])]:
        if lb.startswith('role:'):
            return lb[5:]
    return next((p['role'] for p in prs if p.get('role')), 'unassigned')


def next_step(issue: dict | None, prs: list[dict]) -> str:
    """The one thing that moves this work: the first rule that holds, in this order."""
    if (issue and needs_owner(issue)) or any(needs_owner(p) for p in prs):
        return 'waiting on owner'
    if not prs:
        return 'no PR yet'
    if any(p.get('ci') == 'failure' for p in prs):
        return 'CI red'
    if any(needs_risk(p) for p in prs):
        return 'needs risk verdict'
    ready = [p for p in prs if not p.get('draft')]
    if not ready:
        return 'draft: finish, then mark ready'
    if any(p.get('ci') != 'success' for p in ready):
        return 'CI running'
    if any(p.get('gate') in ('failure', 'error') for p in ready):
        return 'gates red'
    if all(p.get('gate') == 'success' for p in ready):
        return 'ready to merge'
    return 'needs review'


def workstreams(s: dict) -> list[dict]:
    """One row per open work issue and per open PR that closes no work issue, sorted by role then issue."""
    issues = [i for i in s.get('issues', []) if is_work(i)]
    numbers = {i['number'] for i in issues}
    rows = []
    for i in issues:
        prs = [p for p in s['open_prs'] if i['number'] in p.get('closes', [])]
        rows.append({'issue': i, 'prs': prs})
    rows += [{'issue': None, 'prs': [p]} for p in s['open_prs'] if not numbers & set(p.get('closes', []))]
    for r in rows:
        idles = [d for x in [r['issue'] or {}, *r['prs']] if (d := _idle_days(x, s['now'])) is not None]
        r.update(role=owner_role(r['issue'], r['prs']), next=next_step(r['issue'], r['prs']),
                 idle=min(idles) if idles else None)
    return sorted(rows, key=lambda r: (r['role'] == 'unassigned', r['role'],
                                       (r['issue'] or r['prs'][0])['number']))


def is_decision(issue: dict) -> bool:
    return DECISION in _labels(issue)


def owner_decisions(s: dict) -> list[str]:
    """One line per open ``status:needs-user`` issue, oldest question first: the recommended answer, the issue, its age."""
    out = []
    for i in sorted((i for i in s.get('issues', []) if is_decision(i)),
                    key=lambda i: (i.get('created_at') or '9999', i['number'])):
        rec = i.get('recommendation')
        age = _idle_days({'updated_at': i.get('created_at')}, s['now'])
        asked = f"asked {age} d ago ({i['created_at'][:10]})" if age is not None else 'asked: date unknown'
        out.append(f"{'**' + rec + '**' if rec else '_no recommendation written_'} — #{i['number']} "
                   f"{i['title'][:70]}, {asked}. Answer on #{i['number']}.")
    return out


def owner_items(s: dict) -> list[str]:
    """What else GitHub and STATE.md's dates say needs the owner, one line each: what, why, the action, the link (#n).
    A ``status:needs-user`` issue is in ``owner_decisions`` instead, never in both."""
    out = [f"**Risk verdict on #{p['number']}** ({p['title'][:60]}): touches {', '.join(p['money'][:2])}"
           f"{' and more' if len(p['money']) > 2 else ''} with no `risk:approve`, so it cannot merge. Action: ask the "
           f"risk officer for its verdict on #{p['number']}, or close it." for p in s['open_prs'] if needs_risk(p)]
    out += [f"**#{x['number']}** {x['title'][:70]}: labelled for the owner. Action: answer on #{x['number']}."
            for x in [*(i for i in s.get('issues', []) if not is_decision(i)), *s['open_prs']] if needs_owner(x)]
    out += [f"**Overdue since {d}:** {what} Action: do it, or re-date it in `.claude/STATE.md`."
            for d, what in s.get('overdue', [])]
    out += [f"**Decision review due since {d}:** your {made} decision \"{what}\". Action: say whether it worked, then "
            f"re-date its `Review:` in `docs/decisions/LEDGER.md`." for d, made, what in s.get('ledger_reviews', [])]
    return out


def money_line(m: dict | str) -> str:
    if isinstance(m, str):
        return m
    live = {k: r for k, r in sorted(m.items()) if r.get('excess') is not None}
    if not live:
        why = next((r.get('reason') for r in m.values() if r.get('reason')), None)
        return f"not wired: no sleeve has a fill record priced against T-bills yet{f' ({why})' if why else ''}"
    parts = [f"{k} {r['fill_return']:+.2%} vs T-bills {r['cash_return']:+.2%} = **{r['excess']:+.2%}** "
             f"({r.get('verdict')}, as of {str(r.get('pnl_at'))[:10]})" for k, r in list(live.items())[:4]]
    more = len(live) - 4
    return '; '.join(parts) + (f'; +{more} more on /api/desk' if more > 0 else '') \
        + ' (`drift.jsonl`, fill NAV after fees)'


def _pr_cell(p: dict) -> str:
    return (f"#{p['number']}{' draft' if p.get('draft') else ''} CI {p.get('ci') or '—'}, gates "
            f"{p.get('gate') or '—'}")


def render(s: dict, notes: str | None = None) -> str:
    total = sum(r['usd'] or 0 for r in s['spend'])
    issues = s.get('issues', [])
    alerts = [i for i in issues if is_alert(i)]
    health = [i for i in alerts if any(lb in HEALTH_ALERTS for lb in _labels(i))]
    rel = (s.get('releases') or [None])[0]
    lines = ['# Live Control Tower', '',
             f"_Rewritten in place by `ops/jobs/control_tower.py` at {common.iso_z(s['now'])}. Edit only the "
             f"\"Waiting on the owner\" list in `.claude/STATE.md`; the rest is generated. Shared rules: `AGENTS.md`._", '',
             '## Headline',
             f"- **Production:** `main` at `{s.get('main_sha', '—')}`, CI **{s.get('main_ci') or 'unknown'}**"
             + (f"; last release #{rel['number']} ({rel['merged_at'][:10]})" if rel else '')
             + (f"; **{len(health)} health alert(s) open**" if health else '; no healthz/watchdog alert open') + '.',
             f"- **Alerts open:** {len(alerts)}; open issues {s['open_issues']}; `develop` CI "
             f"**{s['develop_ci'] or 'unknown'}** at `{s['develop_sha']}`.",
             f"- **Money vs T-bills:** {money_line(s.get('money', 'not wired'))}.",
             f"- **LLM spend today:** ${total:.4f} of ${s['budget']:.2f} (`job_runs`, UTC day).", '',
             '## Waiting on you (the owner)',
             f"### Owner decisions (week of {(s['now'].date() - timedelta(days=s['now'].weekday())).isoformat()}; "
             f"`{DECISION}` issues, recommended answer first)"]
    lines += [f'- {x}' for x in owner_decisions(s)] or ['_No open question._']
    lines += ['', WAITING.replace('## ', '### ') + ' (`.claude/STATE.md`)', s['waiting'] or '_Nothing listed._']
    derived = owner_items(s)
    lines += ['', '### From GitHub and dated milestones'] + ([f'- {x}' for x in derived] or ['_Nothing._'])
    lines += ['', '## Workstreams (who is in charge of what)',
              '| Role | Issue | PRs (CI, gates) | Idle (d) | Next step |', '|---|---|---|---|---|']
    prev = None
    for r in workstreams(s):
        head = r['issue'] or r['prs'][0]
        idle = '—' if r['idle'] is None else (f"**{r['idle']}**" if r['idle'] >= STALE_DAYS else str(r['idle']))
        lines.append(f"| {'**' + r['role'] + '**' if r['role'] != prev else ''} | "
                     f"{'#' + str(head['number']) if r['issue'] else 'PR'} {head['title'][:60]} | "
                     f"{'; '.join(_pr_cell(p) for p in r['prs']) or '—'} | {idle} | {r['next']} |")
        prev = r['role']
    if prev is None:
        lines.append('| (no open work) | | | | |')
    hang = hanging(s)
    lines += ['', f"Hanging (idle {STALE_DAYS}+ days; merge, fix or close with a reason): "
              + ('; '.join(hang) if hang else 'none.')]
    lines += ['', '## Health & alerts']
    lines += [f"- `{next((lb for lb in _labels(i) if lb.startswith('alert:')), 'alert')}` #{i['number']} "
              f"{i['title'][:70]}, open {_idle_days({'updated_at': i.get('created_at')}, s['now']) or 0} d"
              for i in sorted(alerts, key=lambda i: i['number'])] or ['- No alert issue open.']
    lines += ['', '| Job | Last run (UTC) | Status | Runs today | LLM calls | USD |', '|---|---|---|---|---|---|']
    today = {r['job']: r for r in s['spend']}
    for r in s['last_runs']:
        t = today.get(r['job'], {})
        lines.append(f"| {r['job']} | {r['started_at']} | {r['status']} | {t.get('runs') or 0} | {t.get('calls') or 0} "
                     f"| {t.get('usd') or 0} |")
    if not s['last_runs']:
        lines.append('| (no routine job has run yet) | | | | | |')
    lines += ['', 'Anomalies in the last 24 h: ' + ('; '.join(
        f"`{a['check_name']}` {a['subject']} ×{a['n']}" for a in s['anomalies']) if s['anomalies'] else 'none.')]
    done = s.get('roadmap_done')
    lines += ['', 'ROADMAP Now items with every issue and PR closed (move them out of Now): ' + (
        'ROADMAP.md unreadable.' if done is None else '; '.join(f'"{d}"' for d in done) if done else 'none.')]
    lines += ['', '## Shipped recently']
    lines += [f"- Release #{r['number']} {r['title']} (merged {r['merged_at'][:10]}): {_refs(r['prs'])}"
              for r in s.get('releases', [])] or ['- No release found.']
    lines += [f'- Every release and what is open: [wiki Changes]({WIKI}/Changes.md); what each session did and why: '
              f'[session reports]({WIKI}/Sessions); the knowledge base: [wiki Home]({WIKI}/Home.md).']
    lines += ['', '| Merged into develop | Merged | Tests added | Closed |', '|---|---|---|---|']
    lines += [f"| #{p['number']} {p['title'][:70]} | {p['merged_at'][:10]} | {p['tests'] if p['tests'] is not None else '—'} "
              f"| {_refs(p['closes'])} |" for p in s['merged']] or ['| (none) | | | |']
    if notes:
        lines += ['', '## Notes (coordination job)', notes.strip()[:1500]]
    return '\n'.join(lines) + '\n'


def update(db: Path | None = None, apply: bool = False, notes: str | None = None, now: datetime | None = None) -> str:
    """Render and, with ``apply``, write #1220's body when it changed; returns what happened."""
    issue = github.call(f'repos/{{repo}}/issues/{ISSUE}')
    body = render(collect(db, now, issue.get('body') or ''), notes)
    if not apply:
        return body
    strip = (lambda b: re.sub(r'at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', '', b or ''))
    if strip(issue.get('body')) == strip(body):
        return 'unchanged'
    github.call(f'repos/{{repo}}/issues/{ISSUE}', 'PATCH', {'body': body})
    return 'updated'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--apply', action='store_true', help=f'write the body of #{ISSUE}')
    a = ap.parse_args(argv)
    print(update(apply=a.apply))
    return 0


if __name__ == '__main__':
    sys.exit(main())
