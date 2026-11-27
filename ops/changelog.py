#!/usr/bin/env python3
"""CHANGELOG.md from the titles of the PRs a release ships (owner 2026-11-22, simplification 9a: no per-PR fragment
and no gate on one). ops/release.sh runs `--apply --prs FILE`, which prepends one entry per merged PR, `## YYYY-MM-DD:
<PR title> (#N)`, dated with its merge into develop. Fragments (`changelog.d/<pr-or-branch>.md`) written before then
are still checked, folded and deleted by the same call until none is left; a PR whose own fragment is folded gets no
title entry, so nothing is listed twice. The rest of this docstring is the fragment rules.

A fragment is Markdown: a first line `## <title>` (no date: the release adds it) that says what changed, then the
paragraph (what changed and why, at most MAX_BODY characters). Without a title line the file name is the title, which `--check` refuses.

Order and date: the commit on HEAD's first-parent chain that added the fragment, which on develop is the merge of
its PR. Newest first, like CHANGELOG.md; each entry is dated with that commit's UTC date. A fragment git cannot
place (not committed yet) sorts first and takes today's date.

Content (#478; deploy reviews flagged both kinds four times each). A folded entry is permanent, so `--check` also
refuses a fragment
- titled with its branch or file name: no `## <title>` line (the file name would be the title), or a title that is
  that name (`/` read as `-`) or any one-token slug such as `codex/foo-bar` or `frontend-chart-source-bars-230`;
- with a paragraph longer than MAX_BODY characters (about three lines; docs/process/autonomy.md keeps CHANGELOG.md small);
- with stale status wording: text that calls the PR's own checks unfinished, which was true while the PR was open
  and is false for good once the entry is folded, because by then `ci` has run on the release PR and the verdicts
  are in. STALE lists the phrases: review, QA, risk, CI, tests, validation or acceptance "pending" (and "pending
  QA", "pending the review", "Decision: pending"; a bare "pending review" only after a status verb or a label, as
  in "remains pending review"); suites, tests or CI "not run" ("not run locally", "Not run:", "CI has not run");
  the PR as a "draft" ("this draft", "ships as a draft", "Decision: draft PR", "draft #N", a "Draft:" line); and
  "hosted CI required" ("hosted CI is needed", "deferred to hosted CI", "tests await hosted CI").
  Not stale, and never refused: domain words (an order's `pending` state, a UI's drafts, a holdout "not run" by the
  pre-registered rule, a job that "has not run", a message "inconclusive pending review", a check that "goes back to
  pending until risk reviews again"), the acceptance markers `(pending: <who>)` and `(follow-up #N)`,
  and anything inside a code span, a code block, an HTML comment or double quotes (a correction may quote the stale
  words it corrects).

Already folded (deploy reviews 2026-10-09 13:01 and 14:06). A release folds each fragment and deletes it, but a merge
can bring the file back: #791's back-merge did, and release 11:24 folded #778 a second time. So `--check` and
`--apply` refuse a fragment whose title and paragraph are already an entry of CHANGELOG.md, naming the fragment and
that entry's line. Titles compare without their date prefix, case and spacing ignored; paragraphs compare with only
spacing (line wrapping) ignored, so a different paragraph under the same or a similar title still folds.

PR bodies (#478, advisory like the acceptance check, user decision 2026-10-07). `--stale-prs N...` reads each PR's
body through `gh` and lists every body line that matches STALE, as `- #N: "<line>"` (a closing keyword or @mention in
the quoted line is broken with a zero-width space, so the release PR cannot close an issue or ping anyone). A line
that already carries its result (a link to the Actions run, "merged as <sha>") is a corrected record and is not
listed; "CI ... green" or "CI ... passed" clears only its own sentence, and not when negated or deferred ("CI is not
green yet"). Exit 1 when it lists a line or cannot read a body; ops/release.sh puts the lines into the release
PR and the notes under "Stale status lines (advisory)" and never refuses a release for them.

Retention (#2287): `--apply` also drops every entry dated more than KEEP_DAYS before the newest one and ends the
file with OLDER, the pointer to git history, so CHANGELOG.md stays within docs/process/autonomy.md's 14 days and the size
cap of ops/tests/test_repo_budget.py without anyone pruning by hand. Undated entries are kept.

Usage: ops/changelog.py --list | --apply [--prs FILE] | --check | --stale-prs N...     (run from the repository root)
  --list       the fragments that would be folded, newest first; writes nothing
  --apply      prepend them, and with `--prs FILE` (tab-separated rows: number, head branch, merge unix time, title)
               one entry per PR, to CHANGELOG.md, drop entries older than KEEP_DAYS and delete the fragment files
               (release.sh stages both); refuses what --check refuses
  --check      exit 1 if a fragment is empty, badly named, not a regular file (a symlink, directory, fifo: a
               symlink could publish what it points to), titled with its branch, longer than MAX_BODY
               characters, with stale status wording, or already folded into CHANGELOG.md (the same title and
               paragraph); the ops suite and the release gate run this
  --stale-prs  list the stale status lines of these PRs' bodies (advisory; ops/release.sh runs it)
Stdlib only; `--stale-prs` talks to GitHub through `gh` (reads only).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import subprocess
import sys

DIR = "changelog.d"
README = "README.md"
HEADER = "# Changelog"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.md$")
DATED = re.compile(r"^\d{4}-\d{2}-\d{2}:\s*")
CHANGELOG = "CHANGELOG.md"
ENTRY = re.compile(r"^## (.*?)\s*$")              # an entry's heading in CHANGELOG.md: `## YYYY-MM-DD: <title>`
KEEP_DAYS = 14                                    # docs/process/autonomy.md "Limits": the last 14 days in the file
OLDER = "_Older entries are in git history: `git log -p -- CHANGELOG.md`._"

# Content rules (#478), see the module docstring.
SLUG = re.compile(r"^[A-Za-z0-9._]+(?:[/-][A-Za-z0-9._]+)+$")    # one token joined by / or -: a branch or file name
MAX_BODY = 400   # characters of a fragment's paragraph, spacing collapsed: about three lines (docs/process/autonomy.md)
# What the PR's own checks are called, in the phrases below.
# A bare "verdict" or "execution" is left out: a research verdict or an order's execution may well be pending.
_CHECKED = (r"(?:CI|tests?|suites?|reviews?|re-?reviews?|QA|risk|(?:risk|QA)\s+verdicts?|validation|verification|"
            r"acceptance|evidence|(?:browser|tests?|hosted|CI|focused|local|suite)\s+execution|sign-?off)")
_AWAITED = (r"(?:CI|tests?|reviews?|re-?reviews?|QA|risk|(?:risk|QA)\s+verdicts?|validation|verification|acceptance|"
            r"sign-?off|merge|landing)")
_RUNS = r"(?:CI|tests?|suites?|checks?|(?:Docker|image)\s+builds?|node|Playwright)"
# Never the free word between "pending" and what it awaits: a conjunction opens a clause about a mechanism, as in
# "goes back to pending until risk reviews again" (the review-gates state machine, docs/process/process.md; review of #676).
_CLAUSE = r"(?:until|unless|once|while|whenever|when|if|whether)"
# Stale status wording. Each pattern runs over a paragraph (its lines joined) with code, comments, quotes and the
# acceptance markers blanked out, case-insensitively unless it says otherwise. Checked against the 236 fragments folded
# so far, the open PRs' fragments, all of CHANGELOG.md and 60 merged PR bodies (#478): every match was the PR's own
# status, and the domain uses in the module docstring do not match.
STALE = tuple(re.compile(p, re.I | re.M) for p in (
    # pending
    rf"\b{_CHECKED}(?:\s+(?:is|are|remains?|still|stays?|yet))*\s+pending\b",     # "risk review remains pending"
    rf"\bpending\s+(?!reviews?\b)(?:(?:the|a|an|its|their|this|formal|independent|final|hosted|gated)\s+)*"
    rf"(?:(?!{_CLAUSE}\b)[\w'’/-]+\s+)?{_AWAITED}\b",                                # "pending the reviewer's re-review"
    # A bare "pending review" is the PR's status after a status verb ("remains pending review"), a label or clause
    # break ("Decision: keep, pending review") or at the start of a line or list item; after any other word it is a
    # domain use: "an unfamiliar message remains inconclusive pending review" (docs/architecture/venues.md; review of #676).
    r"(?:\b(?:is|are|was|were|be|been|remains?|remained|stays?|stayed|still|left|kept)\s+|[:,;(]\s*|[—–]\s*|\s-\s+|"
    r"^\W*)pending\s+reviews?\b",
    r"\bdecision\s*:\s*pending\b",
    # not run
    r"\bnot\s+(?:been\s+)?(?:run|executed)\s+locally\b",
    rf"\b{_RUNS}\b(?:(?!holdout)[^.;:()]|\.(?=\d)){{0,80}}?\b(?:was|were|is|are|has|have|had)\s+not\s+(?:yet\s+)?"
    r"(?:been\s+)?(?:run|executed|dispatched)\b",                                      # "the suites ... were not run"
    rf"\b{_RUNS}\s*:\s*not\s+run\b",                                                    # "Node suites: not run"
    r"\bnot\s+run\s*:",                                                                 # "Not run: the full suites"
    r"\bCI\s+not\s+(?:yet\s+)?(?:run|dispatched|triggered)\b",
    r"(?-i:\bNOT\s+RUN\b)",
    # the PR as a draft
    r"\bthis\s+(?:PR\s+)?draft\b(?!['’]s)",
    r"\b(?:as|is|still|stays|remains|keep\s+(?:it|this\s+PR|the\s+PR))\s+(?:a\s+)?draft\b(?!['’]s)",
    r"\bdraft\s+#\d",
    r"\ba\s+draft\s+for\b",
    r"\bdecision\s*:\s*(?:\w+\s+){0,3}draft\b",
    r"^\W*draft\s*[:,]",                                                                # a "Draft:" title or line
    # hosted CI required
    r"\bhosted\s+CI\s+(?:is\s+|are\s+)?(?:required|needed)\b",
    r"\b(?:requires?|needs?|deferred\s+to|left\s+to|awaits?|awaiting|use)\s+(?:the\s+)?hosted\s+CI\b",
    r"\bawait(?:s|ing)?\s+(?:the\s+)?(?:CI|reviews?|QA|risk\s+review|(?:risk|QA)\s+verdicts?)\b",
))
# Blanked out before matching, keeping every offset (each character becomes a space, line breaks stay).
_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
_SPAN = re.compile(r"`[^`\n]*`|\"[^\"\n]{0,300}\"|“[^”\n]{0,300}”")
_MARKER = re.compile(r"\(\s*pending\s*:[^()]*\)|\(\s*follow[ \t-]?up\s*:?\s*#[0-9]+\s*\)", re.I)
_FENCE = re.compile(r"^\s{0,3}(?:```|~~~)")
# A PR body line that already carries its result is a corrected record, not a stale one. A link to the Actions run or
# "merged as <sha>" corrects the whole line: #601, #647 and #589 appended ": <run link>, merged as <sha>." to the item,
# sometimes after a later sentence. "CI ... green/passed" corrects only its own sentence (split at . ; ! ? before a
# space), and only when nothing between "CI" and "green" negates or defers it (review of #676): "CI is not green yet;
# the risk review is pending" and #550's "Hosted CI is green at 81b1a7e; combined staging acceptance remains pending"
# are still listed.
CORRECTED = re.compile(r"/actions/runs/[0-9]+|\bmerged\s+as\s+[0-9a-f]{7,40}\b", re.I)
_HEDGE = r"(?:not|never|no|yet|until|unless|before|once|when|if|must|should|will|would|needs?|to|pending|\w+n['’]t)"
CI_GREEN = re.compile(rf"\bCI\b(?:(?!\b{_HEDGE}\b)[^.;]){{0,30}}\b(?:green|passed)\b", re.I)
_SENTENCE_END = re.compile(r"[.;!?](?=\s|$)")
_KEYWORD = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b")
SNIPPET = 160            # characters of a body line quoted in the release notes
LEAD = 60                # characters kept before the phrase when a long line is cut


def read(path: str) -> str:
    """A fragment's text; never through a symlink (O_NOFOLLOW), so a link to ../.env.local cannot be published."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, encoding='utf-8') as fh:
        return fh.read()


def _tracked(root: str) -> set[str] | None:
    """Names git tracks directly in changelog.d/, or None outside a git work tree."""
    r = subprocess.run(["git", "ls-files", "-z", "--", DIR], cwd=root, capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return {p[len(DIR) + 1:] for p in r.stdout.split("\0") if p.startswith(DIR + "/") and "/" not in p[len(DIR) + 1:]}


def _entries(root: str) -> list[str]:
    """Every changelog.d/*.md name except the README, whatever its file type. In a git work tree only tracked
    entries count (QA review of #78): an untracked local draft is never folded into the release commit."""
    d = os.path.join(root, DIR)
    if not os.path.isdir(d) or os.path.islink(d):
        return []
    tracked = _tracked(root)
    return sorted(f for f in os.listdir(d) if f.endswith(".md") and f != README
                  and (tracked is None or f in tracked))


def _kind(path: str) -> str:
    """The file type by lstat (a symlink is never followed)."""
    mode = os.lstat(path).st_mode
    for test, kind in ((stat.S_ISREG, "regular file"), (stat.S_ISLNK, "symlink"), (stat.S_ISDIR, "directory"),
                       (stat.S_ISFIFO, "fifo"), (stat.S_ISSOCK, "socket")):
        if test(mode):
            return kind
    return "special file"


def fragments(root: str = ".") -> list[str]:
    """Fragment names that are regular files (lstat + S_ISREG). Anything else is reported by irregular()."""
    return [f for f in _entries(root) if _kind(os.path.join(root, DIR, f)) == "regular file"]


def irregular(root: str = ".") -> list[tuple[str, str]]:
    """(name, type) of changelog.d/*.md entries that are not regular files: symlinks, directories, fifos, ..."""
    return [(f, k) for f in _entries(root) if (k := _kind(os.path.join(root, DIR, f))) != "regular file"]


def added_at(root: str, name: str) -> int | None:
    """Unix time of the first-parent commit that added changelog.d/<name> (the PR's merge into develop)."""
    r = subprocess.run(["git", "log", "--first-parent", "-m", "--diff-filter=A", "--format=%ct", "HEAD", "--",
                        f"{DIR}/{name}"], cwd=root, capture_output=True, text=True)
    lines = r.stdout.split()
    return int(lines[0]) if r.returncode == 0 and lines else None


def parse(name: str, text: str) -> tuple[str, str]:
    """(title, body) of one fragment."""
    lines = text.strip().splitlines()
    title = name[:-3]
    if lines and lines[0].startswith("#"):
        title = DATED.sub("", lines[0].lstrip("#").strip()) or title
        lines = lines[1:]
    return title, "\n".join(lines).strip()


def _key(title: str, body: str) -> tuple[str, str]:
    """What makes two entries the same: the title without its date prefix, case and spacing ignored, and the
    paragraph with its spacing (line wrapping) ignored and nothing else."""
    return " ".join(DATED.sub("", title.strip()).split()).casefold(), " ".join(body.split())


def entries(text: str) -> list[tuple[int, str, tuple[str, str]]]:
    """(line number, heading, _key) of each `## ` entry of CHANGELOG.md text, in file order. An entry's paragraph is
    every line up to the next `## ` heading."""
    out: list[tuple[int, str, tuple[str, str]]] = []
    head: tuple[int, str] | None = None
    body: list[str] = []
    for n, line in enumerate(text.replace("\r\n", "\n").split("\n") + ["## "], 1):
        m = ENTRY.match(line)
        if not m:
            body.append(line)
            continue
        if head is not None:
            out.append((head[0], head[1], _key(head[1], "\n".join(body))))
        head, body = (n, m.group(1)), []
    return out


def already_folded(root: str = ".") -> list[tuple[str, int, str]]:
    """(fragment name, CHANGELOG.md line, that entry's heading) for each fragment with a paragraph whose title and
    paragraph are already an entry of CHANGELOG.md (_key): a release folded it and a merge brought the file back."""
    path = os.path.join(root, CHANGELOG)
    if not os.path.lexists(path):
        return []
    folded: dict[tuple[str, str], tuple[int, str]] = {}
    for n, heading, key in entries(read(path)):
        folded.setdefault(key, (n, heading))
    out = []
    for name in fragments(root):
        title, body = parse(name, read(os.path.join(root, DIR, name)))
        if body and _key(title, body) in folded:
            out.append((name, *folded[_key(title, body)]))
    return out


def _blank(m: re.Match) -> str:
    return re.sub(r"[^\n]", " ", m.group(0))


def _evidenced(para: str, at: int, until: int) -> bool:
    """Does the phrase at para[at:until] carry its result: CORRECTED on the lines it spans, or CI_GREEN in its own
    sentence?"""
    lo = para.rfind("\n", 0, at) + 1
    hi = para.find("\n", until)
    hi = len(para) if hi < 0 else hi
    if CORRECTED.search(para, lo, hi):
        return True
    ends = [m.end() for m in _SENTENCE_END.finditer(para, lo, hi)]
    first = max((e for e in ends if e <= at), default=lo)
    last = min((e for e in ends if e > at), default=hi)
    return bool(CI_GREEN.search(para[first:last]))


def stale_status(text: str, evidenced_ok: bool = False) -> list[tuple[int, str]]:
    """(line number, the line) for each line of `text` where a STALE phrase starts, in order, each line once. Code
    blocks, code spans, HTML comments, double-quoted text and the `(pending: <who>)` / `(follow-up #N)` markers are
    blanked first; a phrase may run across the lines of one paragraph, and overlapping phrases count once, on the line
    where the first starts. A long line is given from a little before the phrase ("..." marks the cut). With
    `evidenced_ok` (PR bodies), a phrase that carries its result (CORRECTED on its line, CI_GREEN in its sentence) is
    not listed, though another phrase on the same line may be; a fragment gets no such pass, since its entry is
    permanent."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")      # GitHub serves bodies with CRLF line ends
    shown = _COMMENT.sub(_blank, text).split("\n")
    raw = text.split("\n")
    fenced = False
    for i, line in enumerate(shown):
        if _FENCE.match(line):
            fenced = not fenced
            shown[i] = ""
        elif fenced:
            shown[i] = ""
        else:
            shown[i] = _MARKER.sub(_blank, _SPAN.sub(_blank, line))
    hits: dict[int, str] = {}
    start = 0
    while start < len(shown):                     # one paragraph at a time: the lines up to the next blank one
        if not shown[start].strip():
            start += 1
            continue
        end = start
        while end < len(shown) and shown[end].strip():
            end += 1
        para = "\n".join(shown[start:end])
        para_raw = "\n".join(raw[start:end])      # the same offsets: blanking keeps every character's place
        starts = [0]
        for line in shown[start:end - 1]:
            starts.append(starts[-1] + len(line) + 1)
        spans = sorted(m.span() for pattern in STALE for m in pattern.finditer(para))
        reach = -1
        for at, until in spans:
            if at < reach:                        # inside a phrase already counted
                reach = max(reach, until)
                continue
            reach = until
            k = max(k for k, offset in enumerate(starts) if offset <= at)
            n, col = start + k, at - starts[k]
            line = raw[n]
            if n not in hits and not (evidenced_ok and _evidenced(para_raw, at, until)):
                line = line.strip()
                cut = col - (len(raw[n]) - len(raw[n].lstrip())) - LEAD
                hits[n] = "..." + line[cut:] if cut > 0 and len(line) > SNIPPET else line
        start = end
    return [(n + 1, hits[n]) for n in sorted(hits)]


def branch_titled(name: str, text: str) -> bool:
    """Is the fragment titled with its branch or file name (or no title line, so the file name is its title)?"""
    title, _ = parse(name, text)
    title = title.strip().strip("`*_").strip()
    same = title.replace("/", "-").lower() == name[:-3].replace("/", "-").lower()
    return same or bool(SLUG.match(title))


def problems(root: str = ".") -> list[str]:
    out = [f"{DIR}/{name}: is a {kind}; a fragment must be a regular file (a symlink could publish the file it "
           "points to, e.g. .env.local)" for name, kind in irregular(root)]
    for name in fragments(root):
        if not NAME.match(name):
            out.append(f"{DIR}/{name}: name it after the branch or PR (letters, digits, . _ -), e.g. backend-foo.md")
        text = read(os.path.join(root, DIR, name))
        title, body = parse(name, text)
        if not body:
            out.append(f"{DIR}/{name}: no paragraph (what changed and why)")
            continue
        out += content_problems(name, text)
    for name, line, heading in already_folded(root):
        out.append(f"{DIR}/{name}: already folded: {CHANGELOG}:{line} ({_short('## ' + heading, 120)!r}) has the same "
                   "title and paragraph, so a release folded this fragment and a merge brought the file back; delete "
                   f"it (`git rm {DIR}/{name}`) instead of folding it twice")
    return out


def content_problems(name: str, text: str) -> list[str]:
    """The #478 content rules for one fragment with a paragraph: the title, the wording, stale status."""
    out = []
    title, body = parse(name, text)
    if branch_titled(name, text):
        out.append(f"{DIR}/{name}: titled with its branch or file name ({title!r}); start with a `## <title>` line "
                   "that says what changed")
    size = len(" ".join(body.split()))
    if size > MAX_BODY:
        out.append(f"{DIR}/{name}: the paragraph is {size} characters; keep it to {MAX_BODY} (about three lines): "
                   "what changed and why, nothing the PR body already says")
    for line, quoted in stale_status(text):
        out.append(f"{DIR}/{name}:{line}: stale status wording in {_short(quoted)!r}; the entry is permanent and "
                   "is folded after `ci` and the verdicts ran, so state the result (or the issue that carries the "
                   "rest), not that checks are pending, not run, a draft or waiting for hosted CI")
    return out


def _short(text: str, width: int = SNIPPET) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[:width - 3] + "..."


def inert(text: str) -> str:
    """`text` with each GitHub closing keyword and @mention broken by a zero-width space, so a body line quoted into
    the release PR can neither close an issue when that PR merges nor ping anyone."""
    text = _KEYWORD.sub(lambda m: m.group(0)[0] + "\u200b" + m.group(0)[1:], text)
    return re.sub(r"@(?=[A-Za-z0-9])", "@\u200b", text)


def gh_body(n: int) -> str:
    """PR #n's body through `gh api` (gh fills in {owner}/{repo} from the checkout's remote)."""
    r = subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}/pulls/{n}"], capture_output=True, text=True,
                       timeout=60, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(err[-1] if err else f"gh exited {r.returncode}")
    pr = json.loads(r.stdout)
    if not isinstance(pr, dict) or not isinstance(pr.get("body") or "", str):
        raise RuntimeError("the answer is not a pull request")
    return pr.get("body") or ""


STALE_FIX = ("Advisory, the release goes on: these lines go into the release PR and the notes. Merged, the PRs' "
             "bodies are their permanent record: edit each line to say what was verified (the `ci` run and the "
             "verdicts it got) or which open issue carries the rest (`gh pr edit <n> --body-file <file>`).")


def stale_prs(numbers: list[int], fetch=gh_body) -> tuple[int, list[str]]:
    """(exit code, report lines) of the stale status lines in the PRs' bodies; 1 when any is listed or unread."""
    found = []
    for n in numbers:
        try:
            body = fetch(n)
        except Exception as e:                       # fail closed: an unread body is listed, not passed
            found.append(f"- #{n}: cannot read the PR body ({_short(str(e), 120)}), so its status lines are unchecked")
            continue
        found += [f"- #{n}: \"{inert(_short(line))}\"" for _, line in stale_status(body, evidenced_ok=True)]
    prs = ", ".join(f"#{n}" for n in numbers)
    if not found:
        return 0, [f"stale status: {prs}: no body line calls its checks pending, not run, a draft or waiting for "
                   "hosted CI"]
    return 1, ([f"stale status: {len(found)} line{'s' * (len(found) > 1)} in the bodies of {prs}:"] + found
               + [STALE_FIX])


def ordered(root: str = ".") -> list[tuple[str, int]]:
    """(name, unix time) newest first; uncommitted fragments first, then by name."""
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    rows = [(name, added_at(root, name)) for name in fragments(root)]
    rows.sort(key=lambda r: (-(r[1] if r[1] is not None else now + 1), r[0]))
    return [(name, t if t is not None else now) for name, t in rows]


def read_prs(path: str) -> list[tuple[int, str, int, str]]:
    """(number, head branch, merge unix time, title) of each tab-separated row of a `--prs` file; blank lines
    skipped."""
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh.read().split("\n"):   # not splitlines(): a form feed or U+2028 in a title stays in it
            if line.strip():
                n, head, t, title = line.split("\t", 3)
                rows.append((int(n), head, int(t), " ".join(title.split())))
    return rows


def pr_entries(prs: list[tuple[int, str, int, str]], root: str = ".") -> list[tuple[int, str, str]]:
    """(merge time, `#N`, heading text) of each PR's title entry, except a PR whose own fragment (its branch with `/`
    as `-`, or its number) is folded in the same release: that fragment is its entry."""
    own = set(fragments(root))
    out = []
    for n, head, t, title in prs:
        if f"{head.replace('/', '-')}.md" in own or f"{n}.md" in own:
            continue
        title = re.sub(r"\s*\(#%d\)$" % n, "", title) or f"PR {n}"   # GitHub's squash titles end in (#N)
        out.append((t, f"#{n}", f"{title} (#{n})"))
    return out


def _day(t: int) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d")


def render(root: str = ".", prs: list[tuple[int, str, int, str]] = ()) -> str:
    """The entries to prepend, newest first: fragments and PR title entries (a heading alone) together, by the time
    they reached develop; '' when there are none."""
    rows = []
    for name, t in ordered(root):
        title, body = parse(name, read(os.path.join(root, DIR, name)))
        rows.append((t, f"## {_day(t)}: {title}\n\n{body}\n"))
    rows += [(t, f"## {_day(t)}: {heading}\n") for t, _, heading in pr_entries(list(prs), root)]
    rows.sort(key=lambda r: -r[0])
    return "\n".join(text for _, text in rows)


def prune(text: str, keep_days: int = KEEP_DAYS) -> str:
    """`text` (CHANGELOG.md) without the entries dated more than `keep_days` before its newest dated entry, ending
    with OLDER once anything was dropped. Undated entries and the header stay."""
    blocks: list[list[str]] = [[]]
    for line in text.split("\n"):
        if line.startswith("## "):
            blocks.append([])
        if line.strip() != OLDER:
            blocks[-1].append(line)

    def day(block: list[str]) -> str | None:
        return block[0][3:13] if DATED.match(block[0][3:]) else None

    days = [d for b in blocks[1:] if (d := day(b))]
    if not days:
        return text
    cutoff = (dt.date.fromisoformat(max(days)) - dt.timedelta(days=keep_days)).isoformat()
    kept = [blocks[0]] + [b for b in blocks[1:] if (day(b) or cutoff) >= cutoff]
    out = "\n".join("\n".join(b) for b in kept).rstrip("\n") + "\n"
    return out + "\n" + OLDER + "\n" if len(kept) < len(blocks) or OLDER in text else out


def apply(root: str = ".", prs: list[tuple[int, str, int, str]] = ()) -> list[str]:
    """Prepend the entries under the CHANGELOG.md header and delete the fragments; returns the folded fragment names
    and `#N` for each PR title entry.
    Refuses (ValueError) while any changelog.d/*.md is not a regular file, or is already folded (already_folded)."""
    bad = irregular(root)
    if bad:
        raise ValueError("not regular files: " + ", ".join(f"{DIR}/{n} ({k})" for n, k in bad))
    dup = already_folded(root)
    if dup:
        raise ValueError("already folded into CHANGELOG.md: " + ", ".join(f"{DIR}/{n} (line {line})"
                                                                          for n, line, _ in dup))
    names = [n for n, _ in ordered(root)]
    titled = [n for _, n, _ in pr_entries(list(prs), root)]
    if not names and not titled:
        return []
    folded = render(root, prs)
    path = os.path.join(root, CHANGELOG)
    old = read(path) if os.path.exists(path) else HEADER + "\n"
    if old.startswith(HEADER + "\n"):
        rest = old[len(HEADER) + 1:].lstrip("\n")
        new = f"{HEADER}\n\n{folded}\n{rest}" if rest else f"{HEADER}\n\n{folded}"
    else:
        new = f"{HEADER}\n\n{folded}\n{old}"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(prune(new, KEEP_DAYS))
    for name in names:
        os.remove(os.path.join(root, DIR, name))
    return names + titled


def main(argv: list[str], fetch=gh_body) -> int:
    if argv == ["--list"]:
        for name, t in ordered():
            print(f"{DIR}/{name}\t{dt.datetime.fromtimestamp(t, dt.timezone.utc):%Y-%m-%d %H:%M}")
        return 0
    if argv == ["--apply"] or (len(argv) == 3 and argv[:2] == ["--apply", "--prs"]):
        bad = problems()
        if bad:
            print("\n".join(bad))
            return 1
        for name in apply(prs=read_prs(argv[2]) if len(argv) == 3 else ()):
            print(f"entry {name}" if name.startswith("#") else f"folded {DIR}/{name}")
        return 0
    if argv == ["--check"]:
        bad = problems()
        print("\n".join(bad) if bad else f"{len(fragments())} fragment(s) ok")
        return 1 if bad else 0
    if argv[:1] == ["--stale-prs"] and len(argv) > 1 and all(a.isascii() and a.isdigit() for a in argv[1:]):
        rc, lines = stale_prs(list(dict.fromkeys(int(a) for a in argv[1:])), fetch)
        print("\n".join(lines))
        return rc
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
