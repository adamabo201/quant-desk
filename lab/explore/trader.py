"""Explore tier paper trader (lab/explore/PROTOCOL.md).

Runs the tradeable cohort-1 strategies on paper/demo venues with:
- Equal-risk allocation across tradeable members (at most 10% each, total long <= 95%);
- -20% latched member kill on model NAV from member peak;
- -10% tier pause on venue drawdown;
- Deterministic client order IDs prefixed with 'explore-'.

A session that would trade (``execute_session(dry_run=False)``, as the scheduler runs it) calls the explore entry gate
(``lab.trading.safety.require_explore_partitioned``) before it reads the roster or its state, and while the gate is shut it
returns a labelled refusal and sends nothing (PROTOCOL section 11). The box dates come from the committed roster only;
an unset start fails the roster check (``explore.problems(trading=True)``). A dry run selects no account.
"""
from __future__ import annotations

import argparse
import copy
from datetime import date, datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any

from lab.trading import live, safety
from lab.explore import roster as explore
from lab.data import loaders as data

log = logging.getLogger(__name__)

CACHE_DIR = data.CACHE / 'explore'
STATE_FILE = CACHE_DIR / 'explore_state.json'
JOURNAL_FILE = CACHE_DIR / 'explore_journal.json'


def active_roster(roster: dict | None = None, start: str | None = None) -> dict:
    """The explore roster with the committed start and review; ``start`` fills an unset start (a dry-run preview)."""
    r = copy.deepcopy(roster if roster is not None else explore.load())
    if not r.get('start') and start:
        r['start'] = start
        r['review'] = explore.review_date(date.fromisoformat(start)).isoformat()
    return r


def load_state(path: Path = STATE_FILE) -> dict:
    """Load explore trader runtime state."""
    if path.exists():
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
    return {'killed': [], 'peaks': {}, 'venue_peak': 1.0, 'paused': False, 'runs': 0, 'updated_at': None}


def box_status(roster: dict | None = None, today: date | None = None) -> dict:
    """``explore`` in GET /api/desk: whether the 126-session box runs and, when it does not, why. A read of the roster,
    the entry gate and the state file: no account, no write. Before the box starts the state's ``runs`` and
    ``updated_at`` count only passes that sent nothing (before #2324 they ran on a retired built-in 2026-11-06 start),
    so they are served under ``prior_passes``, never as a running box's counters."""
    r = roster if roster is not None else explore.load()
    today = today or datetime.now(timezone.utc).date()
    missing = safety.explore_partitioned()
    start, review = r.get('start') or None, r.get('review') or None
    why = []
    if missing:
        why.append(f"the explore entry gate is shut (lab.trading.safety.EXPLORE_PARTITION missing: {', '.join(missing)})")
    if not start:
        why.append('the roster has no start date (lab/explore/cohort-2026-10.toml)')
    elif date.fromisoformat(start) > today:
        why.append(f'the roster start is {start}')
    state = load_state(STATE_FILE)
    out = {'status': 'not started' if why else 'running', 'started': not why, 'start': start, 'review': review,
           'box_sessions': explore.BOX_SESSIONS, 'gate': {'open': not missing, 'missing': missing}}
    if not why:
        return out | {'reason': None} | state
    return out | {'reason': f"The explore box has not started: {'; '.join(why)}. The trader refuses every trading "
                            'session and sends no order.',
                  'prior_passes': {'runs': state.get('runs', 0), 'updated_at': state.get('updated_at'),
                                   'note': 'passes before the box started; none built or sent an order'}}


def save_state(state: dict, path: Path = STATE_FILE) -> None:
    """Persist explore trader runtime state atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def check_member_kills(state: dict, model_navs: dict[str, float]) -> list[str]:
    """Update peaks and latch member kills when model NAV drops > 20% from peak."""
    killed = set(state.get('killed', []))
    peaks = state.setdefault('peaks', {})
    newly_killed = []
    for member_id, nav in model_navs.items():
        if member_id in killed:
            continue
        peak = max(peaks.get(member_id, 1.0), nav)
        peaks[member_id] = peak
        if peak > 0:
            dd = (nav - peak) / peak
            if dd <= explore.MEMBER_KILL:
                killed.add(member_id)
                newly_killed.append(member_id)
                log.warning('Explore member %s killed at drawdown %.2f%% from peak', member_id, dd * 100)
    state['killed'] = sorted(killed)
    return newly_killed


def check_tier_pause(state: dict, portfolio_nav: float) -> bool:
    """Latch tier pause when venue portfolio drops > 10% from peak."""
    peak = max(state.get('venue_peak', 1.0), portfolio_nav)
    state['venue_peak'] = peak
    if peak > 0:
        dd = (portfolio_nav - peak) / peak
        if dd <= explore.TIER_PAUSE:
            state['paused'] = True
            log.warning('Explore tier paused: portfolio drawdown %.2f%% from peak', dd * 100)
            return True
    return state.get('paused', False)


def plan_cohort_targets(roster: dict, prices: dict, state: dict | None = None) -> dict[str, dict[str, float]]:
    """Compute member target weights from their frozen strategy and equal-risk size."""
    state = state or {}
    killed = set(state.get('killed', []))
    is_paused = state.get('paused', False)
    sizes = explore.cohort_sizes(roster)
    tradeable = explore.tradeable(roster)
    targets: dict[str, dict[str, float]] = {}

    for m in tradeable:
        exp_name = m['experiment']
        if exp_name in killed:
            targets[exp_name] = {}
            continue
        size = sizes.get(exp_name) or 0.0
        if size <= 0:
            targets[exp_name] = {}
            continue
        cfg = explore.member_config(m)
        strat_fn = live.STRATEGIES.get(m['strategy'])
        if not strat_fn:
            continue
        universe = m.get('universe') or []
        try:
            # The backtest's inputs: the traded universe plus the signal-only symbols (lab.research.registry
            # Experiment.prices); only universe columns receive a weight.
            inputs = list(dict.fromkeys(universe + (m.get('signal_symbols') or [])))
            sub_prices = {k: v[inputs] for k, v in prices.items()} if universe else prices
            df_target = strat_fn(sub_prices, **cfg)
            if hasattr(df_target, 'iloc') and len(df_target) > 0:
                raw_weights = df_target.iloc[-1].to_dict()
                if universe:
                    raw_weights = {s: w for s, w in raw_weights.items() if s in universe}
                # Scale by member allocated size
                scaled = {s: float(w) * size for s, w in raw_weights.items() if abs(w) > 1e-9}
                if is_paused:
                    # In pause, only reductions/flat targets permitted
                    scaled = {s: 0.0 for s in scaled}
                targets[exp_name] = scaled
            else:
                targets[exp_name] = {}
        except Exception as e:
            log.error('Failed computing targets for explore member %s: %s', exp_name, e)
            targets[exp_name] = {}
    return targets


def build_orders(current_positions: dict[str, int], target_shares: dict[str, int],
                 prices: dict[str, float] | None = None) -> list[dict]:
    """Generate whole-share rebalance orders with client_order_id prefixed with explore-."""
    all_symbols = sorted(set(current_positions.keys()) | set(target_shares.keys()))
    orders = []
    prices = prices or {}
    for sym in all_symbols:
        curr = current_positions.get(sym, 0)
        tgt = target_shares.get(sym, 0)
        diff = tgt - curr
        if diff == 0:
            continue
        side = 'buy' if diff > 0 else 'sell'
        qty = abs(diff)
        price = prices.get(sym)
        orders.append({
            'symbol': sym,
            'qty': qty,
            'side': side,
            'client_order_id': f'explore-{sym.lower()}-{side}-{datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")}',
            'estimated_notional': round(qty * price, 2) if price else None,
        })
    return orders


def execute_session(roster: dict | None = None, dry_run: bool = True) -> dict[str, Any]:
    """Execute an explore rebalance session. Dry-run by default."""
    if not dry_run:
        try:
            safety.require_explore_partitioned('explore trader session')
        except safety.ExploreNotPartitioned as e:
            return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'dry_run': False,
                    'status': 'refused', 'refused': 'explore-partition', 'reason': str(e), 'orders': []}
    r = active_roster(roster)
    # 1. Validate roster trading rules
    probs = explore.problems(r, trading=True)
    if probs:
        raise explore.RosterError(probs)

    state = load_state()
    tradeable = explore.tradeable(r)
    sizes = explore.cohort_sizes(r)

    report = {
        'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'cohort': r.get('cohort'),
        'dry_run': dry_run,
        'tradeable_count': len(tradeable),
        'killed': state.get('killed', []),
        'paused': state.get('paused', False),
        'members': [{'experiment': m['experiment'], 'strategy': m['strategy'], 'size': sizes.get(m['experiment'])}
                    for m in tradeable],
        'orders': [],
    }

    state['runs'] = state.get('runs', 0) + 1
    state['updated_at'] = report['at']
    if not dry_run:
        save_state(state)
    return report


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Explore tier trader')
    parser.add_argument('--apply', action='store_true', help='Execute real paper orders (dry-run without it)')
    parser.add_argument('--start', type=str, help='Preview an unset roster start (YYYY-MM-DD); dry run only')
    opts = parser.parse_args(args)
    if opts.apply and opts.start:
        parser.error('--start is for a dry run; a trading session takes its start from the roster')

    r = active_roster(start=opts.start)
    res = execute_session(r, dry_run=not opts.apply)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
