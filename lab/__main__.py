"""Research CLI.

    python -m lab list                     # experiments and their verdicts
    python -m lab develop <name|all>       # grid on the development window (counts trials)
    python -m lab holdout <name|all>       # one-time holdout evaluation of the selected config (needs HOLDOUT_REVIEW;
                                           # `all` skips every experiment already looked at and refuses --force)
    # Perps only: --allow-funding-source-change SOURCE permits an actual source
    # change as incomparable/contaminated (never PASS/INCUBATE). A redundant
    # matching override remains comparable. SOURCE is binance, okx, or quoted
    # 'BTC/USD=binance ETH/USD=okx'. This does not replace --force.
    # Perps only: a holdout window with days on which a symbol has no funding print (priced at
    # the base rate) is refused unless --force, and a forced look records funding_gap (#473).
    python -m lab board                    # rebuild results/leaderboard.json and results/cash_hurdle.json
    python -m lab live [--execute]         # compute/submit targets for PASS strategies (see lab.trading.live)
    python -m lab fence status|reconcile   # the post-restore entry fence (#373, docs/operations/backup-restore.md) [--dir DIR]
    python -m lab fence clear --owner NAME --reason TEXT   # the owner's clear, recorded in restore-fence.jsonl
"""
import argparse
import json
import os
import sys
from pathlib import Path

from lab.research import registry


def _names(arg: str) -> list[str]:
    return registry.list_experiments() if arg == 'all' else [arg]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='lab')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list')
    d = sub.add_parser('develop'); d.add_argument('name'); d.add_argument('--refresh', action='store_true')
    h = sub.add_parser('holdout'); h.add_argument('name')
    h.add_argument('--force', action='store_true',
                   help='record a second look anyway (contaminated), or a perps holdout whose window has days '
                        'priced at the base funding rate, a symbol without a print (recorded as funding_gap, #473)')
    h.add_argument('--allow-funding-source-change', metavar='SOURCE',
                   help='allow only this resolved perps funding source; an actual source change records '
                        'incomparable/contaminated evidence, never PASS/INCUBATE; a redundant matching '
                        'override remains comparable; a repeat still requires --force')
    sub.add_parser('board')
    sub.add_parser('reassess')
    rx = sub.add_parser('rescore-excess', help='add ADR 0027 T-bill-excess statistics to holdouts recorded before it '
                        '(no new look); a dry run unless --apply')
    rx.add_argument('name'); rx.add_argument('--apply', action='store_true')
    lv = sub.add_parser('live'); lv.add_argument('--execute', action='store_true')
    fe = sub.add_parser('fence', help='the post-restore entry fence (#373): status, reconcile, or the owner\'s clear')
    fe.add_argument('action', choices=('status', 'reconcile', 'clear'))
    fe.add_argument('--dir', help='the live state directory holding state.json and the fence (default: where the '
                    'service keeps it: LAB_LIVE_DIR, else DESK_DATA_DIR/lab-live, else /app/outputs/trading-desk/data/lab-live)')
    fe.add_argument('--owner', help='clear: who clears the fence')
    fe.add_argument('--reason', help='clear: why (recorded)')
    args = ap.parse_args(argv)

    if args.cmd == 'list':
        for row in registry.leaderboard()['experiments']:
            print(f"{row['experiment']:24} {row['verdict']:10} dev_dsr={row.get('dev_dsr')} "
                  f"holdout_sharpe={row.get('holdout_sharpe')}")
    elif args.cmd == 'develop':
        try:
            rf = registry._tbill()
        except Exception:
            rf = None
        for name in _names(args.name):
            try:
                s = registry.develop(name, args.refresh, rf=rf)
            except (Exception, SystemExit) as e:  # keep going; one broken spec (or a Kalshi study) should not stop a batch
                print(f'{name:24} ERROR {type(e).__name__}: {e}', file=sys.stderr); continue
            st = s['dev_stats']
            print(f"{name:24} trials={s['trials']:4} best={json.dumps(s['selected'])} "
                  f"sharpe={st['sharpe']:.2f} cagr={st['cagr']:.1%} dd={st['max_dd']:.1%} dsr={s['dev_dsr']:.2f}")
            print(f"{'':24} {robustness_line(s)}")
            look = s.get('dev_lookahead') or {}
            print(f"{'':24} look-ahead check: {look.get('status')} "
                  f"{registry.lookahead.failure(look) or look.get('reason') or ''}".rstrip())
    elif args.cmd == 'holdout':
        names = _names(args.name)
        if args.name == 'all':  # #2184: a batch never re-looks; a second look is forced one experiment at a time
            if args.force:
                ap.error('holdout all refuses --force: force a second look by name')
            skipped = {name: why for name in names if (why := holdout_all_skip(name))}
            for name, why in skipped.items():
                print(f'{name:24} skipped: {why}', file=sys.stderr)
            names = [name for name in names if name not in skipped]
        for name in names:
            try:
                s = registry.holdout(name, args.force,
                                     allow_funding_source_change=args.allow_funding_source_change)
            except SystemExit as e:
                print(e, file=sys.stderr); continue
            h, b = s['holdout']['stress'], s['holdout']['benchmark']
            print(f"{name:24} {s['verdict']:4} sharpe={h['sharpe']:.2f} (bench {b['sharpe']:.2f}) "
                  f"cagr={h['cagr']:.1%} dd={h['max_dd']:.1%} t={h['t_stat']:.2f} "
                  f"alpha={h.get('alpha_ann') or 0:.1%} beta={h.get('beta') or 0:.2f}")
            for reason in s['reasons']:
                print('   -', reason)
            look = s['holdout'].get('lookahead') or {}
            print(f"   - look-ahead check: {look.get('status')} {look.get('reason') or ''}".rstrip())
    elif args.cmd == 'rescore-excess':
        for name in _names(args.name):
            try:
                print(json.dumps(registry.rescore_excess(name, args.apply), default=str))
            except (Exception, SystemExit) as e:
                print(json.dumps({'experiment': name, 'status': f'error {type(e).__name__}: {e}'}))
    elif args.cmd == 'reassess':
        print(json.dumps(registry.reassess(), indent=1))
        print_cash_hurdle(registry.leaderboard())
    elif args.cmd == 'board':
        board = registry.leaderboard()
        print(json.dumps({k: v for k, v in board.items() if k != 'experiments'}))
        print_cash_hurdle(board)
    elif args.cmd == 'live':
        from lab.trading import live
        print(json.dumps(live.run(execute=args.execute), indent=1, default=str))
    elif args.cmd == 'fence':
        return fence(args)
    return 0


def holdout_all_skip(name: str) -> str | None:
    """Why ``holdout all`` skips ``name`` without calling ``registry.holdout``: its holdout was already looked at
    (#2184), or ``registry.holdout_refusal`` refuses the look (#3608, #3621). A toml that does not load is left to
    ``registry.holdout``, which refuses it with its own message."""
    state = registry.load_state(name)
    if state.get('holdout'):
        return 'holdout already looked at'
    if 'selected' not in state and 'verdict' not in state:
        return None
    try:
        exp = registry.Experiment.load(name)
    except Exception:  # noqa: BLE001 - registry.holdout reports it
        return None
    return registry.holdout_refusal(exp, state)


def robustness_line(state: dict) -> str:
    """develop's diagnostics line (#2700, #3092): the selected configuration's grid neighbours, its development
    block-bootstrap max drawdown, its random-entry percentile and the grid axes it sits on the edge of. Reported
    only; none is a bar."""
    near, dd = state.get('dev_neighbours') or {}, state.get('dev_drawdown') or {}
    null, edge = state.get('dev_random_entry') or {}, state.get('dev_grid_edge') or []

    def fmt(value, spec):
        return 'n/a' if value is None else format(value, spec)
    return (f"neighbours={near.get('n', 0)} positive={fmt(near.get('share_positive'), '.0%')} "
            f"median_sharpe={fmt(near.get('median_sharpe'), '.2f')} | boot dd median={fmt(dd.get('median'), '.1%')} "
            f"p95={fmt(dd.get('p95'), '.1%')} (block {dd.get('mean_block')}, {dd.get('reps')} paths, "
            f"seed {dd.get('seed')}) | random entry pct={fmt(null.get('percentile'), '.0%')} "
            f"null median={fmt(null.get('null_median'), '.2f')} p95={fmt(null.get('null_p95'), '.2f')}"
            f"{' (' + null['reason'] + ')' if null.get('reason') else ''} | grid edge={','.join(edge) or 'none'}")


def print_cash_hurdle(board: dict) -> None:
    """Write results/cash_hurdle.json (report-only, lab.research.cash_hurdle) and print each PASS/INCUBATE row's excess."""
    from lab.research import cash_hurdle
    rows = cash_hurdle.write()['experiments']
    for row in board['experiments']:
        if row.get('verdict') in ('PASS', 'INCUBATE'):
            h = rows.get(row['experiment']) or {}
            print(f"cash hurdle {row['experiment']:36} {row['verdict']:8} return={h.get('holdout_ann_return')} "
                  f"cash={h.get('cash_rate')} excess={h.get('holdout_excess_cash')}"
                  + (f" ({h['cash_reason']})" if h.get('cash_reason') else ''))


def fence_dir(arg: str | None = None) -> Path:
    """The live state directory the fence commands act on: ``--dir``, else where the service keeps it
    (terminal/scheduler.py): ``LAB_LIVE_DIR``, else ``<DESK_DATA_DIR>/lab-live``, else ``lab.core.backup.DATA/lab-live`` (in
    the production container ``/app/outputs/trading-desk/data/lab-live``). Never lab.trading.live's development default (``data/live``): in a
    shell on the service, where only the service process sets LAB_LIVE_DIR, that is not the volume (#373)."""
    if arg:
        return Path(arg)
    if os.environ.get('LAB_LIVE_DIR'):
        return Path(os.environ['LAB_LIVE_DIR'])
    from lab.core import backup
    return Path(os.environ.get('DESK_DATA_DIR') or backup.DATA) / 'lab-live'


def fence(args) -> int:
    """``status`` prints the fence (0); ``reconcile`` exits 0 only when it cleared the fence or there was none (1 while
    fenced); ``clear`` needs ``--owner`` and ``--reason`` (2 without them). Each exits 3, having changed nothing, when
    the directory holds no ``state.json``: a wrong directory must not read as "no fence"."""
    from lab.trading import live
    where = fence_dir(args.dir)
    if not (where / 'state.json').is_file():
        print(json.dumps({'status': 'no_journal', 'dir': str(where), 'fence': live.restore_fence(where)}, indent=1,
                         default=str))
        print(f'fence: no state.json in {where}: wrong --dir? The trader keeps its journal and the fence in LAB_LIVE_DIR '
              '(in production /app/outputs/trading-desk/data/lab-live); nothing was changed.', file=sys.stderr)
        return 3
    if args.action == 'status':
        out = live.restore_fence(where) or {'fenced': False, 'path': str(where / live.RESTORE_FENCE)}
        code = 0
    elif args.action == 'reconcile':
        out = live.reconcile_restore(state_dir=where)
        code = 0 if out['status'] in ('cleared', 'not_fenced') else 1
    else:
        try:
            out = live.clear_restore_fence(args.owner, args.reason, state_dir=where)
        except ValueError as e:
            print(f'fence: {e}', file=sys.stderr)
            return 2
        code = 0
    print(json.dumps(out, indent=1, default=str))
    return code


if __name__ == '__main__':
    sys.exit(main())
