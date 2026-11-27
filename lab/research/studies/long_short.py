"""Long/short experiments next to their long-only counterparts and the live book.

For each long/short experiment this re-runs the one configuration its development window
selected, on the holdout window its single recorded look covered, at stressed costs (the
same deterministic numbers as the recorded look; nothing is selected here). It reports:

* the stored holdout statistics and verdict, with the long and the short book's gross
  contribution, borrow and funding drag;
* the long-only counterpart's stored holdout (an existing experiment), if there is one;
* correlation with each live sleeve and with the live book (its current allocations),
  on US exchange days (crypto sleeves compounded across weekends);
* the Sharpe of the live book with and without a 10% slice moved to the new sleeve, over
  the window where every series exists (None when they never overlap, e.g. a 1997-2006 replication);
* for the ETF universes (``ASSET_CLASSES``), a per-asset-class decomposition of the long and the short
  book (#617): each class's gross contribution per side with that side's own stressed cost and borrow.
  It runs on the development window (prices cut at its end, as ``registry.develop`` does). For an
  experiment whose holdout was already looked at, the same table over that holdout is a reproduction
  labelled ``SEEN`` ("seen, not for design"); the study never opens an unseen holdout.

Rows above are reproductions of recorded holdout looks, labelled ``SEEN`` too. An experiment developed
but stopped at the develop bar gets its development numbers and decomposition only.

    python -m lab.research.studies.long_short
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from lab.trading import exits
from lab.research import backtest, metrics, registry
from lab.strategies.library import EXECUTION, STRATEGIES

EXPERIMENTS = {  # long/short experiment -> long-only counterpart (None: no tested counterpart)
    'etf-tsmom-ls': 'etf-tsmom',
    'etf-sma-trend-ls': 'etf-sma-trend',
    'stock-momentum-ls': None,
    'stock-52w-high-ls': None,
    'stock-reversal-ls': None,
    'sector-rs-ls': 'sector-momentum',
    'crypto-trend-ls-etf': 'crypto-trend',
    'crypto-trend-ls-perp': 'crypto-trend',
    'etf-tsmom-ls-presample-replication': None,  # #617: etf-tsmom-ls frozen on 1997-2006 proxies
}
# The live book before this change: experiment whose selected config reproduces each sleeve
# (the crypto sleeves trade with their validated ATR stops) and its allocation.
LIVE = {'etf-sma-trend': ('etf-sma-trend', 0.8),
        'crypto-trend': ('crypto-trend-atr-stop', 0.1),
        'crypto-trend-basket': ('crypto-trend-basket-atr-stop', 0.1)}
OUT = registry.RESULTS / 'long_short.json'
KEYS = ('sharpe', 'cagr', 'vol', 'max_dd', 't_stat', 'alpha_ann', 'alpha_t', 'beta', 'turnover_per_year',
        'cost_drag_per_year', 'avg_long', 'avg_short', 'long_gross_per_year', 'short_gross_per_year',
        'borrow_drag_per_year', 'funding_drag_per_year')
SEEN = 'seen, not for design'  # label of every number read from an already-recorded holdout look
# Per-asset-class decomposition (#617): the ETF universes' symbols by asset class.
ASSET_CLASSES = {'SPY': 'equity', 'QQQ': 'equity', 'IWM': 'equity', 'EFA': 'equity', 'EEM': 'equity',
                 'TLT': 'treasury', 'IEF': 'treasury', 'LQD': 'credit',
                 'GLD': 'real assets', 'DBC': 'real assets', 'VNQ': 'real assets'}
SIDE_SUM_TOLERANCE = 1e-10  # per day: class sums must equal the book's own daily figures


def selected_target(exp: registry.Experiment, prices: dict, config: dict) -> pd.DataFrame:
    """The configuration's target weights, built as ``registry.simulate`` builds them. Spot books with plain
    targets only: an exit overlay, legs or perps (funding) would need their own split, so they are refused."""
    if exp.instrument != 'spot' or exits.ExitRule.from_config(config) is not None:
        raise ValueError(f'{exp.name}: the side decomposition covers spot books without an exit overlay')
    trade = {k: v[exp.universe] for k, v in prices.items()}
    fn = STRATEGIES[exp.strategy]
    target = fn(prices, **config) if exp.signal_symbols else fn(trade, **config)
    if isinstance(target, backtest.Legs):
        raise ValueError(f'{exp.name}: leg-based strategies are not decomposed')
    return target.reindex(columns=exp.universe).fillna(0)


def class_sides(exp: registry.Experiment, prices: dict, config: dict, cost_bps: float, start: str,
                end: str | None, classes: dict[str, str] = ASSET_CLASSES) -> dict:
    """Per-year gross contribution, own cost, own borrow and net of the long and the short book of each asset
    class, over ``prices`` rows from ``start`` to ``end``, and the same for the whole book.

    Each class's long (short) book is the target's positive (negative) part on that class's symbols, run through
    ``backtest.run`` alone. Shifting and masking commute with taking a part, and |a - b| = |a+ - b+| + |a- - b-|,
    so a side's turnover (hence cost) is the change in its own part of each weight; borrow is all short. The parts
    add up to the book: the class sums are checked against ``registry.simulate``'s gross_long, gross_short, cost and
    borrow, day by day, and a mismatch raises rather than being reported."""
    unknown = [s for s in exp.universe if s not in classes]
    if unknown:
        raise ValueError(f'{exp.name}: no asset class for {unknown}')
    book = registry.simulate(exp, prices, config, cost_bps).daily
    days = book.loc[start:end].index if end else book.loc[start:].index
    target = selected_target(exp, prices, config)
    execution, borrow = EXECUTION[exp.strategy], exp.borrow_rates()
    groups: dict[str, list[str]] = {}
    for symbol in exp.universe:
        groups.setdefault(classes[symbol], []).append(symbol)
    parts = {}
    for group, symbols in groups.items():
        sub = {k: v[symbols] for k, v in prices.items()}
        for side, part in (('long', target[symbols].clip(lower=0)), ('short', target[symbols].clip(upper=0))):
            d = backtest.run(sub, part, execution, cost_bps, borrow[symbols]).daily
            # rows before a part's first trade are zero: it held and traded nothing yet
            d = d.reindex(book.index).fillna(0.0).loc[days]
            parts[group, side] = pd.DataFrame({'gross': d[f'gross_{side}'], 'cost': d['cost'],
                                               'borrow': d['borrow'], 'exposure': d[side]})
    sides = ('long', 'short')
    checks = [(f'{side} gross', [parts[g, side]['gross'] for g in groups], book[f'gross_{side}']) for side in sides]
    checks += [(key, [parts[g, side][key] for g in groups for side in sides], book[key]) for key in ('cost', 'borrow')]
    for what, pieces, whole in checks:
        if len(days) and (sum(pieces) - whole.loc[days]).abs().max() > SIDE_SUM_TOLERANCE:
            raise AssertionError(f'{exp.name}: {what} by class does not add up to the book')
    ppy = metrics.periods_per_year(days)

    def per_year(frames: list[pd.DataFrame]) -> dict:
        d = sum(frames)
        row = {k: float(d[k].mean() * ppy) for k in ('gross', 'cost', 'borrow')}
        row['net'] = row['gross'] - row['cost'] - row['borrow']
        row['avg_exposure'] = float(d['exposure'].mean())
        return {k: round(v, 6) for k, v in row.items()}

    out = {'window': [str(days[0].date()), str(days[-1].date())] if len(days) else [start, end],
           'days': len(days), 'cost_bps': cost_bps,
           'classes': {g: {side: per_year([parts[g, side]]) for side in sides}
                       | {'symbols': symbols} for g, symbols in groups.items()},
           'book': {side: per_year([parts[g, side] for g in groups]) for side in sides}}
    short = out['book']['short']
    out['short_book_pays'] = short['gross'] >= short['cost'] + short['borrow']
    return out


def decomposition(name: str, window: str = 'dev') -> dict:
    """``class_sides`` of an experiment's selected configuration at its stressed cost. ``window='dev'`` (the default)
    cuts every price row after the development end before anything is computed, as ``registry.develop`` does.
    ``window='holdout'`` only reproduces an already-recorded holdout look (refused otherwise) and is labelled SEEN."""
    exp, state = registry.Experiment.load(name), registry.load_state(name)
    if 'selected' not in state:
        raise SystemExit(f'{name}: run develop first')
    if window == 'dev':
        start, end = exp.dev
        prices = {k: v.loc[:end].copy() for k, v in exp.prices().items()}
        label = 'development window'
    elif window == 'holdout':
        if not state.get('holdout'):
            raise SystemExit(f'{name}: no recorded holdout look; this study never opens a holdout')
        (start, end), prices, label = exp.holdout, exp.prices(), SEEN
    else:
        raise ValueError(f'unknown window {window!r}')
    return {'label': label, **class_sides(exp, prices, state['selected'], exp.stress_cost_bps, start, end)}


def selected_returns(name: str) -> pd.Series:
    exp, state = registry.Experiment.load(name), registry.load_state(name)
    result = registry.simulate(exp, exp.prices(), state['selected'], exp.stress_cost_bps)
    return result.net


def to_exchange_days(r: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    """Compound a (possibly 7-day) daily return series onto exchange days: each exchange day
    gets every calendar day since the previous exchange day (weekend crypto moves land on Monday)."""
    growth = (1 + r).cumprod()
    level = growth.reindex(growth.index.union(days)).ffill().reindex(days)
    return level.pct_change().dropna()


def main() -> dict:
    live = {sleeve: selected_returns(name) for sleeve, (name, _) in LIVE.items()}
    spy = registry.data.panel(['SPY'], 'close')['SPY']
    days = spy.index
    live_x = pd.DataFrame({k: to_exchange_days(v, days) for k, v in live.items()})
    weights = pd.Series({k: w for k, (_, w) in LIVE.items()})
    out = {}
    for name, counterpart in EXPERIMENTS.items():
        exp, state = registry.Experiment.load(name), registry.load_state(name)
        if 'selected' not in state:
            continue
        classes = {'dev': decomposition(name)} if set(exp.universe) <= set(ASSET_CLASSES) else None
        if not state.get('holdout'):  # stopped at the develop bar (or awaiting its look): development only
            verdict, reasons, _ = registry.board_verdict(exp, state)
            out[name] = {'verdict': verdict, 'reasons': reasons, 'trials': state['trials'],
                         'dev_dsr': state['dev_dsr'], 'dev_sharpe': state['dev_stats']['sharpe'],
                         'selected': state['selected'], 'dev': {k: state['dev_stats'].get(k) for k in KEYS},
                         'holdout': None, 'holdout_start': exp.holdout[0], 'classes': classes}
            continue
        if classes:
            classes['holdout'] = decomposition(name, 'holdout')
        r = selected_returns(name)
        r_x = to_exchange_days(r, days)
        start, end = exp.holdout
        window = r_x.loc[start:end] if end else r_x.loc[start:]
        h = state['holdout']['stress']
        row = {'verdict': state['verdict'], 'trials': state['trials'], 'dev_dsr': state['dev_dsr'],
               'dev_sharpe': state['dev_stats']['sharpe'], 'selected': state['selected'],
               'holdout': {k: h.get(k) for k in KEYS}, 'holdout_label': SEEN, 'holdout_start': start}
        if counterpart:
            c = registry.load_state(counterpart)
            ch = c.get('holdout', {}).get('stress', {})
            row['long_only'] = {'experiment': counterpart, 'verdict': c.get('verdict'),
                                'holdout_start': c['holdout_window'][0],
                                **{k: ch.get(k) for k in ('sharpe', 'cagr', 'max_dd', 't_stat', 'alpha_t', 'beta')}}
        both = pd.concat([window.rename('new'), live_x], axis=1).dropna()
        if len(both) < 2:  # the live sleeves did not exist in this holdout (e.g. 2002-2006): nothing to compare
            row['corr'], row['corr_window'], row['book_sharpe'] = None, None, None
        else:
            book = (both[weights.index] * weights).sum(axis=1)
            row['corr'] = {k: round(float(both['new'].corr(both[k])), 3) for k in weights.index}
            row['corr']['live_book'] = round(float(both['new'].corr(book)), 3)
            row['corr_window'] = [str(both.index[0].date()), str(both.index[-1].date())]
            mixed = 0.9 * book + 0.1 * both['new']
            row['book_sharpe'] = {'live_book': round(metrics.sharpe(book, 252), 3),
                                  'with_10pct_new': round(metrics.sharpe(mixed, 252), 3),
                                  'new_alone': round(metrics.sharpe(both['new'], 252), 3)}
        row['classes'] = classes
        out[name] = row
    OUT.write_text(json.dumps(out, indent=1, default=str) + '\n')
    return out


def _fmt(x, pct=False):
    if x is None:
        return '   -  '
    return f'{x:6.1%}' if pct else f'{x:6.2f}'


def _side(cell: dict) -> str:
    return f"{cell['gross']:7.2%} {cell['cost'] + cell['borrow']:7.2%} {cell['net']:7.2%}"


def print_classes(name: str, table: dict) -> None:
    print(f"\n{name}: {table['label']} {table['window'][0]}..{table['window'][1]} ({table['days']} days, "
          f"{table['cost_bps']:g} bp), per year: gross, own cost+borrow, net")
    print(f"  {'class':12} {'long gross':>10} {'drag':>7} {'net':>7}   {'short gross':>11} {'drag':>7} {'net':>7}")
    rows = list(table['classes'].items()) + [('book', table['book'])]
    for cls, cell in rows:
        print(f"  {cls:12} {_side(cell['long']):>26}   {_side(cell['short']):>27}")
    print(f"  short book pays its own cost and borrow: {'yes' if table['short_book_pays'] else 'no'}")


if __name__ == '__main__':
    res = main()
    print(f"{'experiment':22} {'verdict':8} {'dsr':>5} {'n':>3} {'devSR':>6} {'hoSR':>6} {'t':>6} {'alphaT':>6} "
          f"{'maxDD':>7} {'long':>7} {'short':>7} {'borrow':>7} {'corrBook':>8} {'bookSR':>6} {'+10%':>6} {'LO SR':>6}")
    for n, r in res.items():
        h = r['holdout'] or {}
        corr = (r.get('corr') or {}).get('live_book')
        book = r.get('book_sharpe') or {}
        print(f"{n[:22]:22} {r['verdict']:8} {r['dev_dsr']:5.2f} {r['trials']:3d} {r['dev_sharpe']:6.2f} "
              f"{_fmt(h.get('sharpe'))} {_fmt(h.get('t_stat'))} {_fmt(h.get('alpha_t'))} {_fmt(h.get('max_dd'), True):>7} "
              f"{_fmt(h.get('long_gross_per_year'), True):>7} {_fmt(h.get('short_gross_per_year'), True):>7} "
              f"{_fmt((h.get('borrow_drag_per_year') or 0) + (h.get('funding_drag_per_year') or 0), True) if h else _fmt(None):>7} "
              f"{_fmt(corr):>8} {_fmt(book.get('live_book'))} {_fmt(book.get('with_10pct_new'))} "
              f"{_fmt(r.get('long_only', {}).get('sharpe'))}")
    for n, r in res.items():
        for table in (r.get('classes') or {}).values():
            print_classes(n, table)
