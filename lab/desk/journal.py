"""``journal`` in /api/system: a read-only, dated log of decisions and automatic actions (docs/product/ui-spec.md, "Decision
journal"; epic #160). Built only from records the desk already keeps; nothing here is written or invented:

* ``decision``: the user's decisions, the "User decision (YYYY-MM-DD…)" sentences of ``docs/decisions/LEDGER.md``. A user cap or
  sleeve kill in ``lab.trading.live`` (``ALLOCATION_CAPS``, ``SLEEVE_KILLS``) decided the same day for a sleeve the sentence
  names is folded into that entry as what the code applies; one without such a sentence is its own ``rule`` entry.
* ``kill``: kills the bot latched: a sleeve's kill (``state.json['killed']``; flat only when a reconciled valuation in
  ``valuations.jsonl`` after the kill shows no fill-attributed holdings, else ``flatten pending``/``unknown``), the AI-ideas kill
  (``state.json['ai_ideas']['killed']``) and a scanner's latched early stop (``stops`` in scanners.sqlite).
* ``release``: each production release (``docs/releases/*.md``, written by ``ops/release.sh``), newest first.

Every entry is ``{kind, text, detail, related, meta}``; ``meta`` is the evidence contract of #160 as amended on #122 (``{as_of,
source, env?, basis, status, reason?, link?}``; ``basis`` is ``observed`` for every record here, ``env`` names the account
of a kill: ``paper`` for the Alpaca sleeves and the AI ideas, ``demo`` for a Kalshi scanner): ``as_of`` is when the decision or action happened (a date for a decision), ``link``
the evidence (the repository file on main, pinned to its line where there is one) and ``related`` an in-terminal
record (``{kind: 'alpha', id}``) or null. A part that cannot be read is reported in ``parts`` with ``status:
'failed'`` and a reason, never dropped silently and never failing /api/system.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from lab.paths import REPO as ROOT

REPO_URL = 'https://github.com/example-owner/polymarket-research-desk'
RELEASES_SHOWN = 20
ENTRIES_MAX = 80
TEXT_MAX = 160
DETAIL_MAX = 280  # the line's tooltip; its evidence link holds the rest (#2822: 600 made the journal ~85 kB of /api/system)
LEDGER = 'docs/decisions/LEDGER.md'  # the owner's dated decisions, verbatim (moved out of AGENTS.md)

_DECISION = re.compile(r'User decision \((\d{4}-\d{2}-\d{2})[^)]*\)')
_RELEASE_FILE = re.compile(r'^(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})')
_RELEASE_PR = re.compile(r'^- #(\d+) (.+?)(?: \(`[^`]*`;[^)]*\))?$')


def meta(as_of, source, status='ok', *, basis='observed', env=None, reason=None, link=None) -> dict:
    out = {'as_of': as_of, 'source': source, **({'env': env} if env else {}), 'basis': basis, 'status': status}
    if reason:
        out['reason'] = reason
    if link:
        out['link'] = link
    return out


def _clip(text: str, n: int) -> str:
    text = ' '.join(str(text or '').split())
    return text if len(text) <= n else text[:n - 1].rsplit(' ', 1)[0].rstrip(',;:') + '…'


def _blob(path: str, line: int | None = None) -> str:
    return f"{REPO_URL}/blob/main/{path}{f'#L{line}' if line else ''}"


def _sentence(rest: str) -> str:
    """The decision's own words: from after its "(date…)" (and a short "Kalshi "…":" label) to the end of the bullet
    or paragraph."""
    head = re.match(r'[^:\n]{0,60}?:\s', rest)
    if head:
        rest = rest[head.end():]
    body = re.split(r'\n\s*\n|\n- |\n#|User decision \(', rest, maxsplit=1)[0]
    return ' '.join(body.split())


def decisions(text: str, path: str = LEDGER, caps: dict | None = None, kills: dict | None = None) -> list[dict]:
    """One entry per "User decision (YYYY-MM-DD…)" in ``text``. A code rule (``caps``/``kills``: ``lab.trading.live``'s
    ``ALLOCATION_CAPS``/``SLEEVE_KILLS``) decided that day for a sleeve the sentence names is folded in; the rest are
    returned as ``rule`` entries."""
    rules = [('cap', n, r) for n, r in (caps or {}).items()] + [('kill', n, r) for n, r in (kills or {}).items()]
    used, out = set(), []
    for m in _DECISION.finditer(text):
        day, words = m.group(1), _sentence(text[m.end():])
        line = text.count('\n', 0, m.start()) + 1
        applied = [(k, n, r) for k, n, r in rules if r.get('decided') == day and re.search(rf'(?<![\w-]){re.escape(n)}(?![\w-])', words)]
        used |= {(k, n) for k, n, _ in applied}
        sleeve = applied[0][1] if applied else None
        # the code rule first, so the clipped tooltip still says what was applied (#2822)
        detail = ''.join(f'Applied in lab/trading/live.py: {_rule_text(k, n, r)}. ' for k, n, r in applied) + words
        out.append({'kind': 'decision', 'text': _clip(words, TEXT_MAX), 'detail': _clip(detail, DETAIL_MAX),
                    'related': {'kind': 'alpha', 'id': sleeve} if sleeve else None,
                    'meta': meta(day, f'{path} line {line}', link=_blob(path, line))})
    for k, n, r in rules:
        if (k, n) not in used:
            out.append({'kind': 'rule', 'text': _clip(_rule_text(k, n, r), TEXT_MAX), 'detail': _clip(r.get('reason') or '', DETAIL_MAX),
                        'related': {'kind': 'alpha', 'id': n},
                        'meta': meta(r.get('decided'), f"lab/trading/live.py {'ALLOCATION_CAPS' if k == 'cap' else 'SLEEVE_KILLS'}",
                                     'ok' if r.get('decided') else 'missing', reason=None if r.get('decided') else 'the rule carries no decision date',
                                     link=_blob('lab/trading/live.py'))})
    return out


def _pct(x) -> str:
    return f'{x * 100:+.0f}%' if isinstance(x, (int, float)) else '—'


def _rule_text(kind: str, name: str, r: dict) -> str:
    if kind == 'cap':
        kill = f", kill at {_pct(r['kill'])} drawdown" if isinstance(r.get('kill'), (int, float)) else ''
        return f"{name} capped at {r.get('max', 0) * 100:.0f}% of equity{kill}"
    return f"{name} killed automatically at {_pct(r.get('kill'))} sleeve drawdown"


def _when(stamp):
    try:
        t = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(timezone.utc)


def flat_state(records: list[dict], name: str, since) -> dict:
    """Whether a killed sleeve is flat, from its latest ``lab.accounting.fill_nav`` valuation record on or after the kill. Only a
    *reconciled* valuation confirms the fill-attributed holdings (every order settled, every symbol marked):
    ``flattened`` when it holds nothing (the epoch closed), ``pending`` when it still holds something. Anything else is
    ``unknown``: no record since the kill, or an unavailable valuation, whose holdings may still move with the orders
    it is waiting on (#162 review: empty holdings on an unavailable day are not confirmed flatness). A latch alone
    proves nothing."""
    t0 = _when(since)
    after = [r for r in records or [] if r.get('sleeve') == name and t0 and _when(r.get('at')) and _when(r.get('at')) >= t0
             and isinstance(r.get('holdings'), dict)]
    if not after:
        return {'state': 'unknown', 'at': None, 'why': 'no fill record since the kill'}
    last = after[-1]
    if last.get('status') != 'reconciled':
        return {'state': 'unknown', 'at': last.get('at'),
                'why': f"latest valuation {last.get('status') or 'unconfirmed'}{': ' + last['reason'] if last.get('reason') else ''}"}
    held = {s: q for s, q in last['holdings'].items() if isinstance(q, (int, float)) and abs(q) > 1e-9}
    return {'state': 'pending' if held else 'flattened', 'at': last.get('at'), 'held': sorted(held)}


FLAT_TEXT = {'flattened': 'flattened (reconciled with no fill-attributed holdings at {at})',
             'pending': 'flatten pending: still holds {held} at {at}', 'unknown': 'flatten unknown: {why}'}


def sleeve_kills(killed: dict | None, records: list[dict] | None = None) -> list[dict]:
    """Latched sleeve kills from the trader's journal (``state.json['killed']``: ``{at, nav, peak, drawdown,
    kill_drawdown?}``). The drawdown is the sleeve's model NAV, the series the kill rules read. A latch sets the
    targets to zero and requests the liquidation; whether the sleeve is flat comes only from ``records``
    (``flat_state``), never from the latch."""
    out = []
    for name, k in (killed or {}).items():
        if not isinstance(k, dict):
            continue
        dd, rule = k.get('drawdown'), k.get('kill_drawdown')
        flat = flat_state(records or [], name, k.get('at'))
        text = f"{name} kill latched: model NAV {_pct(dd) if dd is not None else '—'} from peak" + (f" (rule {_pct(rule)})" if rule is not None else '')
        text += '; ' + FLAT_TEXT[flat['state']].format(at=flat['at'], held=', '.join(flat.get('held') or []), why=flat.get('why') or '')
        out.append({'kind': 'kill', 'text': _clip(text, TEXT_MAX), 'flat': flat['state'],
                    'detail': 'Latched: targets set to zero and liquidation requested; only a person clears it (state.json killed). '
                              'Flat only when a reconciled valuation (valuations.jsonl) after the kill shows nothing held.',
                    'related': {'kind': 'alpha', 'id': name},
                    'meta': meta(k.get('at'), 'state.json killed (lab/trading/live.py)', 'ok' if k.get('at') else 'missing', env='paper',
                                 reason=None if k.get('at') else 'the kill record has no time', link=_blob('lab/trading/live.py'))})
    return out


def ai_kill(book: dict | None, rule: float | None) -> list[dict]:
    at = (book or {}).get('killed') if isinstance(book, dict) else None
    if not at:
        return []
    when = at if isinstance(at, str) else None
    return [{'kind': 'kill', 'text': f"AI ideas sleeve kill latched at its {_pct(rule)} rule", 'detail': 'Latched: it opens no new ideas until a person clears state.json ai_ideas.killed.',
             'related': {'kind': 'alpha', 'id': 'ai-ideas'},
             'meta': meta(when, 'state.json ai_ideas.killed (lab/trading/live.py)', 'ok' if when else 'missing', env='paper',
                          reason=None if when else 'the kill record has no time', link=_blob('lab/trading/live.py'))}]


def scanner_stops(rows) -> list[dict]:
    """Latched scanner early stops (``stops``: gate, at, reason); a gate is ``scanner`` or ``scanner:series``."""
    out = []
    for gate, at, reason in rows or []:
        scanner = str(gate).split(':', 1)[0]
        out.append({'kind': 'kill', 'text': _clip(f'{gate} stop latched: {reason}' if reason else f'{gate} stop latched', TEXT_MAX),
                    'detail': _clip(f'Early stop latched for {gate}. {reason or ""}', DETAIL_MAX), 'related': {'kind': 'alpha', 'id': scanner},
                    'meta': meta(at, 'scanners.sqlite stops (lab/scanners/engine.py)', 'ok' if at else 'missing', env='demo',
                                 reason=None if at else 'the stop has no time', link=_blob('lab/scanners/engine.py'))})
    return out


def releases(folder: Path, n: int = RELEASES_SHOWN) -> list[dict]:
    """The newest ``n`` release notes: title, the PRs they carried, and the note on main as the evidence."""
    out = []
    for f in sorted(folder.glob('*.md'), reverse=True)[:n]:
        m = _RELEASE_FILE.match(f.name)
        lines = f.read_text(errors='replace').splitlines()
        title = next((ln[2:].strip() for ln in lines if ln.startswith('# ')), f.stem)
        prs = [p for p in (_RELEASE_PR.match(ln) for ln in lines) if p]
        as_of = f'{m.group(1)}T{m.group(2)}:{m.group(3)}:00Z' if m else None
        text = f"{title}: {len(prs)} PR{'s' if len(prs) != 1 else ''}" if prs else title
        out.append({'kind': 'release', 'text': _clip(text, TEXT_MAX),
                    'detail': _clip('; '.join(f'#{p.group(1)} {p.group(2)}' for p in prs) or 'No pull requests listed.', DETAIL_MAX),
                    'related': None, 'prs': [int(p.group(1)) for p in prs],
                    'meta': meta(as_of, f'docs/releases/{f.name}', 'ok' if as_of else 'missing',
                                 reason=None if as_of else 'the file name carries no release time', link=_blob(f'docs/releases/{f.name}'))})
    return out


def _stops_rows(db: Path):
    if not db.exists():
        return []
    con = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=5)
    try:
        return con.execute('SELECT gate, at, reason FROM stops').fetchall()
    except sqlite3.OperationalError as e:
        if 'no such table' in str(e):
            return []
        raise
    finally:
        con.close()


def _sort_key(e: dict) -> str:
    return str(e['meta'].get('as_of') or '')


def build(root: Path = ROOT, now: datetime | None = None) -> dict:
    """``{meta, parts: {decisions, kills, releases}, entries}``, newest first (at most ``ENTRIES_MAX``)."""
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec='seconds').replace('+00:00', 'Z')
    parts, entries = {}, []

    def part(name, source, fn):
        try:
            got = fn()
        except Exception as e:  # noqa: BLE001 - one unreadable record must not cost the rest of the journal
            parts[name] = meta(stamp, source, 'failed', reason=f'{type(e).__name__}: {e}'[:160])
            return
        entries.extend(got)
        parts[name] = meta(stamp, source, 'ok' if got else 'missing', reason=None if got else 'no records')

    def read_decisions():
        from lab.trading import live
        db_path = live.STATE_DIR / 'desk.sqlite'
        if db_path.exists():
            try:
                con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
                try:
                    cur = con.execute('SELECT decided_at, words, detail, source, link, related_id FROM owner_decisions ORDER BY decided_at DESC')
                    rows = cur.fetchall()
                    if rows:
                        out = []
                        for day, words, detail, src, lnk, rel in rows:
                            out.append({'kind': 'decision', 'text': _clip(words, TEXT_MAX), 'detail': _clip(detail, DETAIL_MAX),
                                        'related': {'kind': 'alpha', 'id': rel} if rel else None,
                                        'meta': meta(day, src, link=lnk)})
                        rules = [('cap', n, r) for n, r in (live.ALLOCATION_CAPS or {}).items()] + [('kill', n, r) for n, r in (live.SLEEVE_KILLS or {}).items()]
                        used = {rel for _, _, _, _, _, rel in rows if rel}
                        for k, n, r in rules:
                            if n not in used:
                                out.append({'kind': 'rule', 'text': _clip(_rule_text(k, n, r), TEXT_MAX), 'detail': _clip(r.get('reason') or '', DETAIL_MAX),
                                            'related': {'kind': 'alpha', 'id': n},
                                            'meta': meta(r.get('decided'), f"lab/trading/live.py {'ALLOCATION_CAPS' if k == 'cap' else 'SLEEVE_KILLS'}",
                                                         'ok' if r.get('decided') else 'missing', reason=None if r.get('decided') else 'the rule carries no decision date',
                                                         link=_blob('lab/trading/live.py'))})
                        return out
                finally:
                    con.close()
            except (sqlite3.Error, OSError):
                pass
        path = root / LEDGER
        if not path.exists():
            raise FileNotFoundError(f'{LEDGER} is not in this build')
        return decisions(path.read_text(errors='replace'), LEDGER, live.ALLOCATION_CAPS, live.SLEEVE_KILLS)

    def read_kills():
        from lab.trading import live
        from lab.accounting import fill_nav
        from lab.scanners import engine as scanners
        j = live._journal()
        records = []
        if j.get('killed'):
            rows: dict[str, dict] = {}
            db_path = live.STATE_DIR / 'desk.sqlite'
            if db_path.exists():
                try:
                    con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
                    try:
                        cur = con.execute("SELECT body FROM records WHERE stream = 'valuations' ORDER BY id ASC")
                        for (body,) in cur:
                            try:
                                r = json.loads(body)
                            except ValueError:
                                continue
                            if isinstance(r, dict) and r.get('id'):
                                rows.pop(r['id'], None)
                                rows[r['id']] = r
                    finally:
                        con.close()
                except (sqlite3.Error, OSError):
                    pass
            for r in fill_nav.read(live.STATE_DIR):
                if isinstance(r, dict) and r.get('id'):
                    rows.pop(r['id'], None)
                    rows[r['id']] = r
            records = list(rows.values())
        return sleeve_kills(j.get('killed'), records) + ai_kill(j.get('ai_ideas'), live.AI_KILL_DRAWDOWN) + scanner_stops(_stops_rows(scanners.DB))

    def read_releases():
        from lab.trading import live
        db_path = live.STATE_DIR / 'desk.sqlite'
        if db_path.exists():
            try:
                con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
                try:
                    cur = con.execute('SELECT name, released_at, title, detail, prs, source, link FROM releases ORDER BY name DESC LIMIT ?', (RELEASES_SHOWN,))
                    rows = cur.fetchall()
                    if rows:
                        out = []
                        for name, rel_at, title, det, prs_raw, src, lnk in rows:
                            try:
                                prs_list = json.loads(prs_raw)
                            except Exception:
                                prs_list = []
                            text = f"{title}: {len(prs_list)} PR{'s' if len(prs_list) != 1 else ''}" if prs_list else title
                            out.append({'kind': 'release', 'text': _clip(text, TEXT_MAX), 'detail': _clip(det, DETAIL_MAX),
                                        'related': None, 'prs': prs_list,
                                        'meta': meta(rel_at, src, 'ok' if rel_at else 'missing',
                                                     reason=None if rel_at else 'the file name carries no release time', link=lnk)})
                        return out
                finally:
                    con.close()
            except (sqlite3.Error, OSError):
                pass
        folder = root / 'docs' / 'releases'
        if not folder.is_dir():
            raise FileNotFoundError('docs/releases is not in this build')
        return releases(folder)

    part('decisions', f'{LEDGER} + lab/trading/live.py', read_decisions)
    part('kills', 'state.json + scanners.sqlite', read_kills)
    part('releases', 'docs/releases', read_releases)
    entries.sort(key=_sort_key, reverse=True)
    failed = [k for k, p in parts.items() if p['status'] == 'failed']
    return {'meta': meta(stamp, 'lab/desk/journal.py', 'failed' if len(failed) == len(parts) else 'ok',
                         reason=f"unreadable: {', '.join(failed)}" if failed else None),
            # a release's PR numbers stay in the desk database (releases()); the page reads its count in ``text`` (#2822)
            'parts': parts, 'entries': [{k: v for k, v in e.items() if k != 'prs'} for e in entries[:ENTRIES_MAX]]}
