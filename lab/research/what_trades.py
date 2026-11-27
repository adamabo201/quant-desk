"""The register of what trades and why (evidence program E7, #2800): every sleeve and order path the desk runs, with
the authority it trades on, its venue, switches, size, kill and pause, and the class of evidence behind it.

Generated, never copied: gate sleeves come from ``lab.trading.live.passing()`` (so their verdict is whatever
``lab/results/<name>.json`` says when this runs), sizes, kills and pauses from ``ALLOCATION_CAPS``, ``SLEEVE_KILLS``,
``SLEEVE_PAUSES`` and the module constants they live in. The only facts written here are the pointers each non-gate
path trades on (a dated owner decision in ``docs/decisions/LEDGER.md``, an ADR, an ``AGENTS.md`` rule or an issue) and
its evidence class. Reads ``lab/trading/live.py`` and the other order modules; changes nothing in them.

``problems()`` is the check ``tests/research/test_what_trades.py`` runs: a sleeve name or kill switch the order code
knows with no row, a row with no named authority, an owner decision or rule that is not on file, or (#2917) a bet
without a gate verdict that has no dated pre-registered look or no kill and is not one of ``OWNER_QUESTIONS``.

    python -m lab.research.what_trades           # the table
    python -m lab.research.what_trades --json    # the rows
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date

from lab import paths
from lab.explore import roster
from lab.research import registry
from lab.research.studies import forward_scorecard
from lab.trading import live, perps, safety, switches

ROOT = paths.REPO
LEDGER = ROOT / 'docs' / 'decisions' / 'LEDGER.md'
DECISIONS = ROOT / 'docs' / 'decisions'
LIVE_SOURCE = paths.LAB / 'trading' / 'live.py'
EVIDENCE = ('backtest', 'forward', 'none')
# How strong the authority is: a gate verdict, a dated owner decision (ledger or ADR), a binding rule of AGENTS.md
# (owner-merged, ``problems`` checks the section exists), or an issue only. ``gaps`` lists the last: it trades on
# neither a verdict, an owner decision nor a binding rule (#3024).
AUTHORITY_KINDS = ('gate', 'owner', 'rule', 'issue')
CRYPTO_VENUE_SWITCH = {'bybit': 'BYBIT_SPOT_TRADE'}  # a crypto gate sleeve on Bybit demo spot also needs this one
AGENTS = ROOT / 'AGENTS.md'
RULE_SECTION = re.compile(r'^AGENTS\.md "([^"]+)"$')
# #2917: a path that trades on an owner decision or a rule carries a pre-registered forward look (a date and its file)
# and a kill, unless it is no bet (cash, a flatten, cost probes: ``bet: False`` with why). Today's paths without one are
# the owner's questions, listed by ``questions``; any other path without one fails ``problems``.
OWNER_QUESTIONS = {
    'demo-perps': 'no kill or look date of its own: it mirrors the crypto gate sleeves and hedges the Kalshi crypto '
                  'bets within PERPS_BUDGET_USD (#2917)',
    'kalshi-demo': 'no drawdown kill or look date: each signal is sized by paper_book.allowed and the scanner '
                   'scorecards, which have no stop date (#2917)',
}
ADR = re.compile(r'\bADR (\d{4})\b')
LEDGER_DATE = re.compile(r'\bledger (\d{4}-\d{2}-\d{2})\b')


def _pct(x: float | None) -> str:
    return '-' if x is None else f'{x:.0%}' if abs(x * 100 - round(x * 100)) < 1e-9 else f'{x:.1%}'


def _kill_text(rule: dict | None) -> str | None:
    if not rule:
        return None
    by = f", {rule['by']} {rule['decided']}" if rule.get('decided') else ''
    return f"{_pct(rule['kill_drawdown'])} from peak ({rule['rule']}{by})"


def _pause_text(pause: dict | None) -> str | None:
    if not pause:
        return None
    where = f" on {pause['venue']}" if pause.get('venue') else ''
    return f"paused{where} ({pause['by']} {pause['decided']})"


def gate_rows() -> list[dict]:
    """One row per sleeve ``live.passing()`` returns: the trader's own list, so a sleeve the gate lets trade cannot be
    missing here."""
    rows = []
    for exp in live.passing():
        venue = live.sleeve_venue(exp)
        verdict = registry.load_state(exp.name).get('verdict')
        switch = ['LAB_LIVE_EXECUTE']
        if live.is_crypto(exp) and CRYPTO_VENUE_SWITCH.get(venue):
            switch.append(CRYPTO_VENUE_SWITCH[venue])
        rows.append({
            'sleeve': exp.name, 'path': f'gate sleeve, {exp.tier}', 'venue': venue,
            'switches': switch,
            'allocation': exp.allocation, 'allocation_basis': (exp.allocation_rule or {}).get('rule'),
            'kill': _kill_text(live.kill_rule(exp)), 'pause': _pause_text(live.sleeve_pause(exp.name, venue)),
            'authority': {'kind': 'gate', 'ref': f'{verdict} in lab/results/{exp.name}.json'},
            'evidence': 'backtest', 'evidence_ref': f'lab/experiments/{exp.name}.toml',
            'code': 'lab/trading/live.py passing()',
        })
    return rows


def _book_kill(book) -> str | None:
    return _kill_text(live.kill_rule(book))


def _look(name: str) -> dict:
    """An owned book's pre-registered forward look: the per-sleeve forward scorecard's one look (``LOOK_ON``), and its
    own pre-registration when it has one (``forward_scorecard.OWNED``)."""
    own = (forward_scorecard.OWNED.get(name) or {}).get('own_look')
    return {'on': forward_scorecard.LOOK_ON, 'ref': own or forward_scorecard.PREREG} if name in forward_scorecard.OWNED \
        else {'on': None, 'ref': None}


def path_rows() -> list[dict]:
    """The order paths that trade without a gate verdict. Sizes, kills and pauses are read from the order code."""
    gap, ratings, box = live.TOKENIZED_GAP_BOOK, live.RATINGS_BOOK, roster.load()
    return [
        {'sleeve': live.TREASURY, 'path': 'cash buffer', 'venue': 'alpaca',
         'switches': ['LAB_LIVE_EXECUTE', 'TREASURY_SWEEP_FORCE'],
         'allocation': live.TREASURY_BUFFER, 'allocation_basis': f'{live.TREASURY_SYMBOL} buffer, winding down to it',
         'kill': None, 'pause': None,
         'authority': {'kind': 'owner', 'ref': 'ledger 2026-11-07'}, 'bet': False,
         'evidence': 'none', 'evidence_ref': 'cash management, not a bet', 'code': 'lab/trading/live_sleeves.py refresh_treasury'},
        {'sleeve': gap.name, 'path': 'owner-decision sleeve', 'venue': 'alpaca',
         'look': _look(gap.name),
         'switches': ['LAB_LIVE_EXECUTE'],
         'allocation': gap.allocation, 'allocation_basis': 'cap of equity',
         'kill': _book_kill(gap), 'pause': _pause_text(live.SLEEVE_PAUSES.get(gap.name)),
         'authority': {'kind': 'owner', 'ref': 'ledger 2026-11-07'},
         'evidence': 'forward', 'evidence_ref': 'lab/research/studies/tokenized_gap_forward_preregistration.md',
         'code': 'lab/trading/live_sleeves.py refresh_tokenized_gap_sleeve'},
        {'sleeve': ratings.name, 'path': 'owner-decision sleeve', 'venue': 'alpaca',
         'look': _look(ratings.name),
         'switches': ['LAB_LIVE_EXECUTE', live.RATINGS_ENV],
         'allocation': ratings.allocation, 'allocation_basis': 'cap of equity',
         'kill': _book_kill(ratings), 'pause': _pause_text(live.SLEEVE_PAUSES.get(ratings.name)),
         'authority': {'kind': 'owner', 'ref': 'ADR 0038'},
         'evidence': 'forward', 'evidence_ref': 'lab/research/studies/ai_ratings_forward_preregistration.md',
         'code': 'lab/trading/live_sleeves.py refresh_ratings_sleeve'},
        {'sleeve': live.AI_SLEEVE, 'path': 'owner-decision sleeve', 'venue': 'alpaca',
         'look': _look(live.AI_SLEEVE),
         'switches': ['LAB_LIVE_EXECUTE', 'AI_IDEAS_TRADE'],
         'allocation': live.AI_ALLOCATION, 'allocation_basis': 'cap of equity',
         'kill': f'{_pct(live.AI_KILL_DRAWDOWN)} net loss on closed and open ideas',
         'pause': _pause_text(live.SLEEVE_PAUSES.get(live.AI_SLEEVE)),
         'authority': {'kind': 'owner', 'ref': 'ADR 0035'},
         'evidence': 'forward', 'evidence_ref': 'the scored shadow record (ADR 0033)',
         'code': 'lab/trading/live_ai.py refresh_ai_sleeve'},
        {'sleeve': 'demo-perps', 'path': 'mirror of the crypto sleeves and hedge of the Kalshi crypto bets',
         'venue': f'{perps.venue_id()} demo', 'switches': [perps.VENUES[v]['switch'] for v in sorted(perps.VENUES)]
         + ['PERPS_MIRROR'],
         'allocation': None, 'allocation_basis': f'PERPS_BUDGET_USD ${perps.budget_setting():,.0f}',
         'kill': None, 'pause': None,
         'authority': {'kind': 'owner', 'ref': 'ledger 2026-09-25'},
         'evidence': 'none', 'evidence_ref': 'follows the crypto gate sleeves; never its own view',
         'code': 'lab/trading/perps.py'},
        {'sleeve': 'kalshi-demo', 'path': 'scanner signals and AI forecasts', 'venue': 'kalshi demo',
         'switches': ['KALSHI_DEMO_TRADING'],
         'allocation': None, 'allocation_basis': 'fractional Kelly per signal, gated by paper_book.allowed',
         'kill': None, 'pause': None,
         'authority': {'kind': 'owner', 'ref': 'ledger 2026-09-25'},
         'evidence': 'forward', 'evidence_ref': 'the scanner scorecards (lab.scanners.scorecards)',
         'code': 'lab/predmarkets/kalshi_trader.py'},
        {'sleeve': 'kalshi-perps-unwind', 'path': 'flatten only, retired venue', 'venue': 'kalshi demo',
         'switches': ['KALSHI_PERPS_UNWIND', 'KALSHI_PERPS_TRADE'],
         'allocation': 0.0, 'allocation_basis': 'target zero', 'kill': None, 'pause': None,
         'authority': {'kind': 'owner', 'ref': 'ledger 2026-09-25'}, 'bet': False,
         'evidence': 'none', 'evidence_ref': 'demo, not evidence', 'code': 'lab/predmarkets/kalshi_perps.py'},
        {'sleeve': 'probes', 'path': 'execution-quality round trips', 'venue': 'alpaca and crypto demo',
         'switches': ['LAB_PROBES'],
         'allocation': None, 'allocation_basis': 'tiny notional, sells only what it bought',
         'kill': None, 'pause': None,
         'authority': {'kind': 'rule', 'ref': 'AGENTS.md "Execution safety"'}, 'bet': False,
         'evidence': 'none', 'evidence_ref': 'measures costs, not an edge', 'code': 'lab/trading/probe.py'},
        {'sleeve': 'explore-tier', 'path': 'FAIL or unrun strategies, exploration', 'venue': 'alpaca explore, crypto demo',
         'switches': ['safety.EXPLORE_PARTITION'
                      + (' (shut: sends no order)' if safety.explore_partitioned() else '')],
         'allocation': roster.MEMBER_CAP['alpaca-explore'], 'allocation_basis': 'per member, of the explore account',
         'kill': f'{_pct(roster.MEMBER_KILL)} per member from peak', 'pause': None,
         'look': {'on': box.get('review') or None, 'ref': 'lab/explore/PROTOCOL.md (the box review)'},
         'bet': bool(box.get('start')),  # before its start the roster refuses every order (roster.validate)
         'authority': {'kind': 'owner', 'ref': 'ledger 2026-09-28, ADR 0007'},
         'evidence': 'none', 'evidence_ref': roster.LABEL, 'code': 'lab/explore/trader.py'},
    ]


def rows() -> list[dict]:
    return gate_rows() + path_rows()


def _live_sleeve_names() -> set[str]:
    """Every sleeve name the strategy trader books outside the gate: the ``*_SLEEVE`` constants and ``TREASURY``."""
    text = LIVE_SOURCE.read_text()
    names = set(re.findall(r"^[A-Z_]*SLEEVE = '([^']+)'", text, re.M))
    return names | {live.TREASURY}


def _authority_on_file(ref: str) -> list[str]:
    """What an owner reference cites that is not on file: an ADR with no file, a ledger date with no decision."""
    missing = []
    for number in ADR.findall(ref):
        if not list(DECISIONS.glob(f'{number}-*.md')):
            missing.append(f'ADR {number}')
    ledger = LEDGER.read_text() if LEDGER_DATE.search(ref) else ''
    for day in LEDGER_DATE.findall(ref):
        if f'decision ({day}' not in ledger:
            missing.append(f'ledger {day}')
    if not ADR.search(ref) and not LEDGER_DATE.search(ref):
        missing.append('no ADR or ledger date')
    return missing


def _rule_on_file(ref: str) -> bool:
    """A ``rule`` reference names an AGENTS.md section that exists: ``AGENTS.md "Execution safety"``."""
    m = RULE_SECTION.match(ref.strip())
    return bool(m) and f'\n## {m.group(1)}\n' in AGENTS.read_text()


def problems(table: list[dict] | None = None) -> list[str]:
    """Empty when every sleeve and kill switch the order code knows has a row and every row names an authority that is
    on file; otherwise one line per gap."""
    table = rows() if table is None else table
    out = []
    names = {r['sleeve'] for r in table}
    experiments = set(registry.list_experiments())
    for name in sorted(_live_sleeve_names() - names):
        out.append(f'{name}: booked by lab/trading/live.py with no register row')
    for source, keys in (('ALLOCATION_CAPS', live.ALLOCATION_CAPS), ('SLEEVE_KILLS', live.SLEEVE_KILLS),
                         ('SLEEVE_PAUSES', live.SLEEVE_PAUSES)):
        for name in sorted(set(keys) - names - experiments):
            out.append(f'{name}: in live.{source}, neither a gate experiment nor a register row')
    named = {s.split(' ')[0] for r in table for s in r['switches']} | set(CRYPTO_VENUE_SWITCH.values())
    for switch in switches.KILLS:
        if switch not in named:
            out.append(f'{switch}: a kill switch (lab/trading/switches.py KILLS) no register row names')
    for r in table:
        auth = r.get('authority') or {}
        if auth.get('kind') not in AUTHORITY_KINDS or not str(auth.get('ref') or '').strip():
            out.append(f"{r['sleeve']}: trades with no named authority")
        elif auth['kind'] == 'gate' and not auth['ref'].startswith(('PASS ', 'INCUBATE ')):
            out.append(f"{r['sleeve']}: a gate row whose results file says {auth['ref'].split(' ')[0]}")
        elif auth['kind'] == 'owner':
            out += [f"{r['sleeve']}: cites {m}, not on file" for m in _authority_on_file(auth['ref'])]
        elif auth['kind'] == 'rule' and not _rule_on_file(auth['ref']):
            out.append(f"{r['sleeve']}: cites {auth['ref']}, not an AGENTS.md section")
        out += _look_problems(r)
        if r.get('evidence') not in EVIDENCE:
            out.append(f"{r['sleeve']}: evidence class {r.get('evidence')!r} is not one of {', '.join(EVIDENCE)}")
    return out


def _look_problems(r: dict) -> list[str]:
    """#2917: a bet on an owner decision or a rule without a dated, pre-registered look or without a kill, unless it is
    an open owner question; and an owner question that no longer is one."""
    if (r.get('authority') or {}).get('kind') == 'gate' or r.get('bet') is False:
        return []
    look, missing = r.get('look') or {}, []
    try:
        date.fromisoformat(str(look.get('on')))
    except ValueError:
        missing.append('no pre-registered look date')
    else:
        if not (ROOT / str(look.get('ref') or '').split(' ')[0]).is_file():
            missing.append(f"a look date whose pre-registration {look.get('ref')!r} is not a file")
    if not r.get('kill'):
        missing.append('no kill')
    if missing and r['sleeve'] not in OWNER_QUESTIONS:
        return [f"{r['sleeve']}: trades without a gate verdict with {' and '.join(missing)} (#2917)"]
    if not missing and r['sleeve'] in OWNER_QUESTIONS:
        return [f"{r['sleeve']}: has its look and kill now; drop it from OWNER_QUESTIONS"]
    return []


def questions(table: list[dict]) -> list[str]:
    """The paths that trade without a gate verdict, a look date or a kill today: the owner's open questions (#2917)."""
    names = {r['sleeve'] for r in table}
    return [f'{name}: {why}' for name, why in OWNER_QUESTIONS.items() if name in names]


def gaps(table: list[dict]) -> list[str]:
    """The rows that trade on an issue alone: no gate verdict, owner decision or binding AGENTS.md rule."""
    return [f"{r['sleeve']}: {r['authority']['kind']} only ({r['authority']['ref']})" for r in table
            if r['authority']['kind'] == 'issue']


def markdown(table: list[dict]) -> str:
    head = ('| Sleeve | Path | Venue | Switches | Size | Kill | Pause | Authority | Evidence | Code |\n'
            '|---|---|---|---|---|---|---|---|---|---|')
    lines = [head]
    for r in table:
        size = _pct(r['allocation']) if r['allocation'] is not None else r['allocation_basis']
        if r['allocation'] is not None and r['allocation_basis']:
            size = f"{size} ({r['allocation_basis']})"
        lines.append('| ' + ' | '.join([
            r['sleeve'], r['path'], r['venue'], ', '.join(r['switches']), size, r['kill'] or '-', r['pause'] or '-',
            f"{r['authority']['kind']}: {r['authority']['ref']}", f"{r['evidence']} ({r['evidence_ref']})",
            f"`{r['code']}`"]) + ' |')
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--json', action='store_true', help='print the rows as JSON')
    args = p.parse_args(argv)
    table = rows()
    found = problems(table)
    if args.json:
        print(json.dumps({'rows': table, 'problems': found, 'gaps': gaps(table), 'questions': questions(table)}, indent=1,
                         default=str))
    else:
        print(markdown(table))
        print(f'\nCRYPTO_VENUE={live.CRYPTO_VENUE}: venues and budgets are read from this environment; switch values '
              'are not read here.')
        for line in gaps(table):
            print(f'gap: {line}')
        for line in questions(table):
            print(f'owner question: {line}')
        for line in found:
            print(f'problem: {line}')
    return 1 if found else 0


if __name__ == '__main__':
    raise SystemExit(main())
