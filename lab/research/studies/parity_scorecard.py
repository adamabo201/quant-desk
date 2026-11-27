"""Forward scorecard of Kalshi-Polymarket parity pairs: when buying one outcome on each venue costs at least 2.5c under
$1 after both taker fees, does the pair settle for a profit? NO ORDER IS SENT on either venue.

    python -m lab.research.studies.parity_scorecard --collect   # one snapshot of the matched games (no order)
    python -m lab.research.studies.parity_scorecard --status    # counts so far in the forward window (no P&L)
    python -m lab.research.studies.parity_scorecard --look      # the one look, on or after fixed.look_after
                                                                # (earlier needs --force and is recorded as early_look)

Experiment ``lab/experiments/kalshi-polymarket-parity-scorecard.toml`` (QUEUE.md row 72); its ``[fixed]`` table is the
rule. Public data only, no account or key; Polymarket is data only (ADR 0026), so there is no order or signing code.

* Pairs, two sources. Games: ``--collect`` matches open Kalshi game events to Polymarket moneyline games with the
  ``event_consensus`` scanner's own readers (``lab.scanners.engine._poly_games``, ``_poly_books``) and
  ``lab.predmarkets.event_match.match_game``, and keeps an event's first snapshot at which a pair qualifies in its
  store (``parity_scorecard.sqlite`` beside ``scanners.sqlite``). Scanner: every ``probability_parity`` signal with
  its Polymarket shadow leg (``lab.predmarkets.poly_shadow``), read from ``scanners.sqlite``.
* Costs: ``net_edge`` and ``pair_pnl``. Kalshi's stressed taker fee (``event_match.stressed_fee``), Polymarket's
  ``rate x P x (1 - P)`` at the market's own rate floored at ``POLY_FLOOR_RATE``, 1c slippage per leg at the look.
* Settlement: both venues' public outcomes; payouts that do not sum to $1 are a mismatch and pay 0.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from lab.predmarkets import event_match as em, kalshi, poly_shadow
from lab.research import cash_hurdle, registry
from lab.research.studies.kalshi_maker import wcluster_t

EXPERIMENT = 'kalshi-polymarket-parity-scorecard'
STUDY = 'parity_scorecard'
RESULTS = registry.RESULTS
TRIALS = registry.TRIALS
STORE = 'parity_scorecard.sqlite'
POLY_FLOOR_RATE = 0.05  # Fee Structure V2's sports, economics and other rate (docs/architecture/venues/prediction-markets.md)
MAX_CONTRACTS = 100
DAY = 86400


def spec() -> dict:
    exp = registry.Experiment.load(EXPERIMENT)
    return {'dev': list(exp.dev), 'holdout': list(exp.holdout)} | dict(exp.fixed)


# ---------------------------------------------------------------- costs (pure)

def poly_fee(price: float, rate: float | None) -> float:
    """Polymarket taker fee per share, stressed: ceil_4dp(max(rate, POLY_FLOOR_RATE) x P x (1 - P))."""
    rate = 0.0 if rate is None or rate != rate else rate  # unknown (None, or NaN in a frame): the floor prices it
    return kalshi.ceil_fee(max(rate, POLY_FLOOR_RATE) * price * (1 - price))


def cost(k_price: float, p_price: float, rate: float | None, slip: float = 0.0) -> float:
    """Cash both legs take: each price plus ``slip``, plus each venue's fee at the slipped price."""
    k, p = k_price + slip, p_price + slip
    return k + p + em.stressed_fee(k) + poly_fee(p, rate)


def net_edge(k_price: float, p_price: float, rate: float | None, slip: float = 0.0) -> float:
    return 1.0 - cost(k_price, p_price, rate, slip)


def pair_pnl(k_pay: float, p_pay: float, k_price: float, p_price: float, rate: float | None,
             slip: float) -> tuple[float, bool]:
    """(P&L per pair, mismatch): payouts that do not sum to exactly $1 mean the venues resolved the event differently,
    and the pair is counted as paying 0."""
    mismatch = abs(k_pay + p_pay - 1.0) > 1e-9
    return (0.0 if mismatch else 1.0) - cost(k_price, p_price, rate, slip), mismatch


# ---------------------------------------------------------------- collector

def schema(con) -> None:
    con.executescript('''
        CREATE TABLE IF NOT EXISTS runs(at TEXT, league TEXT, matched INTEGER, priced INTEGER, qualifying INTEGER,
            quote_gap_s REAL, error TEXT);
        CREATE TABLE IF NOT EXISTS priced(event_ticker TEXT, phase TEXT, league TEXT, first_at TEXT,
            PRIMARY KEY(event_ticker, phase));
        CREATE TABLE IF NOT EXISTS pairs(event_ticker TEXT, phase TEXT, league TEXT, recorded_at TEXT, kalshi_ticker TEXT,
            kalshi_side TEXT, kalshi_price REAL, kalshi_size REAL, poly_slug TEXT, poly_pick TEXT, poly_token TEXT,
            poly_price REAL, poly_rate REAL, poly_depth REAL, net_edge REAL, hours_to_start REAL, quote_gap_s REAL,
            PRIMARY KEY(event_ticker, phase));''')


def phase(at: datetime, cfg: dict) -> str:
    """'dev' (the shake-out), 'forward' (the window) or 'after': an event's first pair is kept per phase, so a
    shake-out snapshot never pre-empts the window's first."""
    d = at.date().isoformat()
    return 'dev' if d < cfg['holdout'][0] else 'forward' if d <= cfg['holdout'][1] else 'after'


def _f(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def kalshi_legs(market: dict) -> list[tuple[str, float, float | None]]:
    """(side, ask, size at the ask) of the two ways to buy one Kalshi market: YES at the YES ask, NO at the NO ask."""
    yes, no = _f(market.get('yes_ask_dollars')), _f(market.get('no_ask_dollars'))
    if no is None and _f(market.get('yes_bid_dollars')) is not None:
        no = round(1 - float(market['yes_bid_dollars']), 4)
    return [(s, p, z) for s, p, z in (('yes', yes, _f(market.get('yes_ask_size_fp'))),
                                      ('no', no, _f(market.get('yes_bid_size_fp')))) if p is not None and 0 < p < 1]


def game_pairs(game: dict, match: dict, asks: dict[str, float | None], rate: float) -> list[dict]:
    """For each Polymarket outcome j, the pair that buys j at its best ask and the cheapest Kalshi complement of j:
    YES on the Kalshi market mapped to the other outcome, or NO on the one mapped to j. Net edge at quoted prices."""
    out = []
    for j, token in enumerate(match['poly']['tokens']):
        p = asks.get(token)
        if p is None or not 0 < p < 1:
            continue
        legs = [(m, side, k, z) for i, m in enumerate(game['markets']) for side, k, z in kalshi_legs(m)
                if (side == 'yes') == (match['mapping'][i] != j)]
        if not legs:
            continue
        m, side, k, z = min(legs, key=lambda x: x[2] + em.stressed_fee(x[2]))
        out.append({'kalshi_ticker': m['ticker'], 'kalshi_side': side, 'kalshi_price': k, 'kalshi_size': z,
                    'poly_pick': str(j), 'poly_token': token, 'poly_price': p, 'poly_rate': rate,
                    'net_edge': round(net_edge(k, p, rate), 6)})
    return out


@dataclass
class Sources:
    """Network readers, injectable for tests: Kalshi open events, Polymarket games (matching), asks and one book."""
    kalshi_events: Callable[[str], list[dict]]
    poly_games: Callable[[str], list[dict]]
    poly_asks: Callable[[list[str]], dict[str, float | None]]
    poly_book: Callable[[str], dict]
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


def live_sources() -> Sources:
    from lab.scanners import engine

    def events(series: str) -> list[dict]:
        out, cursor = [], None
        for _ in range(3):
            page = engine._get(f'{engine.KALSHI}/events?series_ticker={series}&status=open&with_nested_markets=true'
                               f'&limit=200' + (f'&cursor={cursor}' if cursor else ''))
            out += page.get('events') or []
            cursor = page.get('cursor')
            if not cursor:
                break
        return out

    return Sources(events, engine._poly_games, lambda toks: {t: ba[1] for t, ba in engine._poly_books(toks).items()},
                   lambda tok: poly_shadow._http_get(f'{em.CLOB}/book?token_id={urllib.parse.quote(tok)}'))


def collect(con, cfg: dict, src: Sources) -> dict:
    """One snapshot of every league: record each event's first qualifying pair and the counts the frequency needs."""
    schema(con)
    totals = {'matched': 0, 'priced': 0, 'qualifying': 0, 'new_pairs': 0, 'errors': {}}
    for series, info in em.LEAGUES.items():
        at = src.clock()
        matched, priced, qual, gap, error = 0, 0, 0, None, None
        try:
            polys = src.poly_games(info['poly'])
            t0 = src.clock()
            cands = []
            for ev in src.kalshi_events(series):
                g = em.kalshi_game(ev, info['poly'], info['kind'])
                match = em.match_game(g, polys)[0] if g else None
                if not match or match['poly']['start'] is None:
                    continue
                hours = (match['poly']['start'] - at).total_seconds() / 3600
                if cfg['min_hours_to_start'] <= hours <= cfg['max_hours_to_start']:
                    cands.append((g, match, hours))
            matched = len(cands)
            asks = src.poly_asks([t for _, m, _ in cands for t in m['poly']['tokens']]) if cands else {}
            gap = (src.clock() - t0).total_seconds()
            if gap > cfg['max_quote_gap_seconds']:
                raise TimeoutError(f'quote gap {gap:.0f}s')
            for g, match, hours in cands:
                rate = poly_shadow.taker_fee(match['poly']['market'], 0.5)[1]
                pairs = game_pairs(g, match, asks, rate)
                if len(pairs) < 2:
                    continue
                priced += 1
                ph = phase(at, cfg)
                con.execute('INSERT OR IGNORE INTO priced VALUES(?,?,?,?)', (g['event_ticker'], ph, info['poly'], at.isoformat()))
                best = max(pairs, key=lambda x: x['net_edge'])
                if best['net_edge'] < cfg['min_net_edge'] - 1e-9:
                    continue
                qual += 1
                if con.execute('SELECT 1 FROM pairs WHERE event_ticker=? AND phase=?', (g['event_ticker'], ph)).fetchone():
                    continue
                try:
                    depth = poly_shadow.depth(src.poly_book(best['poly_token']), best['poly_price'])
                except Exception:  # noqa: BLE001 - depth is a capacity diagnostic; None, never a silent zero
                    depth = None
                con.execute('INSERT INTO pairs VALUES(:event_ticker,:phase,:league,:recorded_at,:kalshi_ticker,:kalshi_side,'
                            ':kalshi_price,:kalshi_size,:poly_slug,:poly_pick,:poly_token,:poly_price,:poly_rate,'
                            ':poly_depth,:net_edge,:hours_to_start,:quote_gap_s)',
                            best | {'event_ticker': g['event_ticker'], 'phase': ph, 'league': info['poly'],
                                    'recorded_at': at.isoformat(),
                                    'poly_slug': match['poly']['slug'], 'poly_depth': depth,
                                    'hours_to_start': round(hours, 3), 'quote_gap_s': round(gap, 1)})
                totals['new_pairs'] += 1
        except Exception as e:  # noqa: BLE001 - one league's failure is recorded on its run row, never a silent skip
            error = f'{type(e).__name__}: {e}'[:200]
            totals['errors'][info['poly']] = error
        con.execute('INSERT INTO runs VALUES(?,?,?,?,?,?,?)', (at.isoformat(), info['poly'], matched, priced, qual, gap, error))
        totals.update(matched=totals['matched'] + matched, priced=totals['priced'] + priced,
                      qualifying=totals['qualifying'] + qual)
    con.commit()
    return totals


# ---------------------------------------------------------------- the pairs of a window

def _in(at: str, window) -> bool:
    return window[0] <= (at or '')[:10] <= window[1]


def game_rows(con, window) -> list[dict]:
    schema(con)
    return [dict(r) | {'source': 'games'} for r in con.execute('SELECT * FROM pairs ORDER BY recorded_at')
            if _in(r['recorded_at'], window)]


def scanner_rows(con, window) -> list[dict]:
    """The probability_parity scanner's recorded pairs, priced at the two asks it recorded (one per Kalshi market;
    the Kalshi event is read at settlement)."""
    poly_shadow.schema(con)
    out = []
    for r in con.execute("SELECT s.id, s.created_at, s.market, s.side, s.meta, p.fee_rate, p.depth_at_limit, "
                         "p.poly_token_id FROM signals s LEFT JOIN poly_shadow_orders p ON p.signal_id = s.id "
                         "WHERE s.scanner = 'probability_parity' ORDER BY s.created_at"):
        meta = json.loads(r['meta'] or '{}')
        if not _in(r['created_at'], window):
            continue
        yes_k = meta.get('direction') == 'kalshi_yes_poly_no'
        k, p = (meta.get('kalshi_ask'), meta.get('poly_no_ask')) if yes_k else (meta.get('kalshi_no_ask'), meta.get('poly_ask'))
        if k is None or p is None:
            continue
        out.append({'source': 'scanner', 'event_ticker': None, 'league': 'scanner', 'recorded_at': r['created_at'],
                    'kalshi_ticker': r['market'], 'kalshi_side': r['side'], 'kalshi_price': float(k), 'kalshi_size': None,
                    'poly_slug': meta.get('poly_slug'), 'poly_pick': 'no' if yes_k else 'yes',
                    'poly_token': r['poly_token_id'], 'poly_price': float(p), 'poly_rate': r['fee_rate'],
                    'poly_depth': r['depth_at_limit'], 'net_edge': meta.get('net_edge')})
    return out


# ---------------------------------------------------------------- settlement

class NotFound(LookupError):
    """A venue answers that it does not serve the market: the pair counts as a mismatch."""


def kalshi_market(ticker: str) -> dict:
    try:
        return kalshi.get(f'/markets/{urllib.parse.quote(ticker)}')['market']
    except RuntimeError as e:
        if 'Kalshi 404' in str(e):
            raise NotFound(ticker) from e
        raise


def poly_market(slug: str) -> dict:
    found = poly_shadow._http_get(f'{em.GAMMA}/markets?slug={urllib.parse.quote(slug or "")}')
    if not found:
        raise NotFound(slug)
    return found[0]


def _ts(s) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def settle(rows: list[dict], kget=kalshi_market, pget=poly_market) -> pd.DataFrame:
    """Each row with both venues' payouts (NaN while unsettled) and the later settlement time; a market a venue no
    longer serves is a mismatch. One pair per Kalshi event, the first recorded."""
    out = []
    for r in rows:
        r = dict(r)
        try:
            km_ = kget(r['kalshi_ticker'])
            r['event_ticker'] = r['event_ticker'] or km_.get('event_ticker') or r['kalshi_ticker'].rsplit('-', 1)[0]
            v = _f(km_.get('settlement_value_dollars')) if km_.get('status') in ('settled', 'finalized') else None
            r['k_pay'] = np.nan if v is None else (v if r['kalshi_side'] == 'yes' else 1 - v)
            r['k_at'] = _ts(km_.get('settlement_ts') or km_.get('close_time'))
            pm = pget(r['poly_slug'])
            pays = poly_shadow.resolution(pm)
            pick = r['poly_pick']
            r['p_pay'] = np.nan if pays is None else pays[int(pick) if pick.isdigit() else poly_shadow._index(pm, pick)]
            r['p_at'] = _ts(pm.get('closedTime'))
            r['not_served'] = False
            r['one_sided'] = bool(np.isnan(r['k_pay']) != np.isnan(r['p_pay']))
            if r['one_sided']:  # settled on one venue only by the look (a dispute, a void): a mismatch, pays 0
                r.update(k_pay=0.0, p_pay=0.0)
        except NotFound:
            r['event_ticker'] = r['event_ticker'] or r['kalshi_ticker'].rsplit('-', 1)[0]
            r.update(k_pay=0.0, p_pay=0.0, k_at=None, p_at=None, not_served=True, one_sided=False)
        out.append(r)
    df = pd.DataFrame(out)
    return df.sort_values('recorded_at').drop_duplicates('event_ticker', keep='first') if len(df) else df


def score(df: pd.DataFrame, cfg: dict) -> dict:
    """The bar's statistics over the settled pairs (mismatches pay 0) and the diagnostics beside them."""
    if not len(df):
        return {'pairs': 0, 'settled': 0}
    ok = df['k_pay'].notna() & df['p_pay'].notna()
    done = df[ok].copy()
    stats = {'pairs': len(df), 'settled': len(done), 'unsettled': int((~ok).sum()),
             'unsettled_by_league': {k: int(n) for k, n in df.loc[~ok, 'league'].value_counts().items()}}
    if not len(done):
        return stats
    slip = cfg['slippage']
    res = [pair_pnl(k, p, kp, pp, rt, slip) for k, p, kp, pp, rt in
           zip(done['k_pay'], done['p_pay'], done['kalshi_price'], done['poly_price'], done['poly_rate'])]
    done['pnl'] = [x for x, _ in res]
    done['mismatch'] = [m for _, m in res]
    done['pnl_no_slip'] = [pair_pnl(k, p, kp, pp, rt, 0.0)[0] for k, p, kp, pp, rt in
                           zip(done['k_pay'], done['p_pay'], done['kalshi_price'], done['poly_price'], done['poly_rate'])]
    done['capital'] = [cost(kp, pp, rt, slip) for kp, pp, rt in zip(done['kalshi_price'], done['poly_price'], done['poly_rate'])]
    start = done['recorded_at'].map(_ts)
    end = pd.concat([done['k_at'], done['p_at']], axis=1).astype(float).max(axis=1).fillna(start + 3600)
    done['hold_days'] = (end - start).clip(lower=3600) / DAY
    done['date'] = done['recorded_at'].str[:10]
    x, ones = done['pnl'].to_numpy(), np.ones(len(done))
    cap = float((done['capital'] * done['hold_days']).sum())
    size = done[['kalshi_size', 'poly_depth']].astype(float).min(axis=1, skipna=False).clip(upper=MAX_CONTRACTS)
    stats.update({'mean_pnl': float(x.mean()), 'mean_pnl_no_slip': float(done['pnl_no_slip'].mean()),
                  't_event': wcluster_t(x, ones, done['event_ticker']), 't_date': wcluster_t(x, ones, done['date']),
                  'roc_ann': float(x.sum() / cap * 365) if cap > 0 else None,
                  'mean_hold_days': float(done['hold_days'].mean()), 'mismatches': int(done['mismatch'].sum()),
                  'mismatch_share': float(done['mismatch'].mean()), 'not_served': int(done['not_served'].sum()),
                  'one_sided': int(done['one_sided'].sum()),
                  'mismatch_events': sorted(done.loc[done['mismatch'], 'event_ticker'])[:50],
                  'capacity_usd': float((size * done['pnl']).sum()) if size.notna().any() else None,
                  'by_league': {s: {'settled': len(g), 'mean_pnl': float(g['pnl'].mean())} for s, g in done.groupby('league')}})
    return stats


def verdict(s: dict, cash: float | None, cfg: dict) -> tuple[str, str]:
    if s.get('settled', 0) < cfg['min_pairs']:
        return 'inconclusive', f"{s.get('settled', 0)} settled pairs in the window (needs {cfg['min_pairs']})."
    bar = None if cash is None else cash + cfg['cash_spread']
    ok = (s['mean_pnl'] > 0 and (s.get('t_event') or 0) >= 2 and (s.get('t_date') or 0) >= 2
          and bar is not None and (s.get('roc_ann') or -1) >= bar)
    if ok:
        return 'edge', 'Parity pairs settle for a profit: net > 0, clustered t >= 2 and the cash bar, mismatches as losses.'
    return 'no edge', 'Parity pairs do not clear the bar after both fees, 1c slippage per leg and mismatches as losses.'


# ---------------------------------------------------------------- status, look

def frequency(con, window) -> dict:
    """How often a pair qualifies: events and event-snapshots, per league. Counts, no outcome."""
    schema(con)
    runs = [r for r in con.execute('SELECT * FROM runs') if _in(r['at'], window)]
    priced = [r for r in con.execute('SELECT league, first_at FROM priced') if _in(r['first_at'], window)]
    qual = [r for r in con.execute('SELECT league, recorded_at FROM pairs') if _in(r['recorded_at'], window)]
    by = {}
    for r in runs:
        b = by.setdefault(r['league'], {'snapshots': 0, 'matched_snapshots': 0, 'priced_snapshots': 0,
                                        'qualifying_snapshots': 0, 'errors': 0})
        b['snapshots'] += 1
        b['matched_snapshots'] += r['matched'] or 0
        b['priced_snapshots'] += r['priced'] or 0
        b['qualifying_snapshots'] += r['qualifying'] or 0
        b['errors'] += r['error'] is not None
    for lg in by:
        by[lg]['priced_events'] = sum(1 for r in priced if r['league'] == lg)
        by[lg]['qualifying_events'] = sum(1 for r in qual if r['league'] == lg)
    return {'collect_runs': len({r['at'][:16] for r in runs}), 'collect_days': len({r['at'][:10] for r in runs}),
            'priced_events': len(priced), 'qualifying_events': len(qual), 'by_league': by}


def _con(path: Path):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    return con


def status(store: Path, scanners: Path | None, cfg: dict, today: date | None = None) -> dict:
    """Counts only, never a price outcome or P&L: the forward window so far."""
    today = today or datetime.now(timezone.utc).date()
    window = (cfg['holdout'][0], min(cfg['holdout'][1], today.isoformat()))
    out = {'window': list(window), 'note': 'counts only; no outcome or P&L until the look'}
    if window[1] < window[0]:
        out['note'] = 'the forward window has not started; ' + out['note']
    out['games'] = frequency(_con(store), window) if store.exists() else {'error': f'no store at {store}'}
    out['scanner_pairs'] = len(scanner_rows(_con(scanners), window)) if scanners and scanners.exists() else None
    return out


def look(res: dict, cfg: dict, store: Path, scanners: Path | None, force: bool, today: date | None = None,
         kget=kalshi_market, pget=poly_market) -> dict:
    if res.get('holdout') and not force:
        raise SystemExit(f"{EXPERIMENT}: the look was already taken on {res['holdout']['at']}; re-running needs --force "
                         'and is recorded as contaminated')
    today = today or datetime.now(timezone.utc).date()
    early = today < date.fromisoformat(cfg['look_after'])
    if early and not force:
        raise SystemExit(f"{EXPERIMENT}: the look is on or after {cfg['look_after']}; earlier needs --force and fails")
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    provenance = registry.provenance_start()
    window = tuple(cfg['holdout'])
    games = store.exists()
    rows = ((game_rows(_con(store), window) if games else [])
            + (scanner_rows(_con(scanners), window) if scanners and scanners.exists() else []))
    cash, cash_err = cash_hurdle.cash_rate(cash_hurdle.tbill(), *window)
    if cash is None:  # a failed read stops the look before any trial is written (toml fixed.unsettled)
        raise SystemExit(f'{EXPERIMENT}: no T-bill rate for the window ({cash_err}); the look is not taken')
    df = settle(rows, kget, pget)
    games_df = df[df['source'] == 'games'] if len(df) else df
    sel = score(games_df, cfg)  # the bar reads game pairs only (toml fixed.bar_set)
    scanner = score(df[df['source'] == 'scanner'], cfg) if len(df) else {'pairs': 0, 'settled': 0}
    freq = frequency(_con(store), window) if games else {'error': f'no store at {store}'}
    v, why = verdict(sel, cash, cfg)
    registry.append_trials([{'experiment': EXPERIMENT, 'at': at, 'kind': 'kalshi_study',
                             'config': {'min_net_edge': cfg['min_net_edge'], 'slippage': cfg['slippage']},
                             'start': window[0], 'end': window[1], 'trades': sel.get('settled'),
                             'events': sel.get('settled'), 'mean_pnl': sel.get('mean_pnl'), 't_stat': sel.get('t_event'),
                             't_date': sel.get('t_date'), 'roc_ann': sel.get('roc_ann')}],
                           registry.input_fingerprint({'pairs': df, 'cash': cash}), provenance, path=TRIALS)
    if res.get('holdout'):
        res.setdefault('previous_holdouts', []).append(res['holdout'])
    res['holdout'] = {'at': at, 'selected': sel, 'scanner_pairs': scanner, 'frequency': freq, 'early_look': early,
                      'cash_rate': cash,
                      'cash_bar': None if cash is None else cash + cfg['cash_spread'], 'cash_reason': cash_err}
    res['contaminated'] = bool(res.get('previous_holdouts'))
    res['verdict'] = 'no edge' if (res['contaminated'] or early) else v
    res['summary'] = {'verdict_reason': why + (' (early or repeated look: fails by rule)' if res['verdict'] != v else '')}
    return res


def write_markdown(res: dict, path: Path) -> None:
    lines = ['# Forward scorecard: Kalshi-Polymarket parity pairs (QUEUE.md row 72)', '',
             f"**{(res.get('summary') or {}).get('verdict_reason', 'Forward window open; no look yet.')}**", '',
             'One rule: a pair qualifies at 2.5c net under $1 after both taker fees; scored with 1c slippage per leg, '
             'mismatched resolutions as losses, against the T-bill on capital locked on both venues.', '']
    if res.get('status'):
        lines += ['## Forward window so far (counts only, no P&L)', '', '```', json.dumps(res['status'], indent=1), '```', '']
    if res.get('holdout'):
        lines += ['## The look', '', '```', json.dumps(res['holdout'], indent=1, default=str), '```', '']
    path.write_text('\n'.join(lines) + '\n')


def _find(root: Path, name: str) -> Path | None:
    hit = root / name
    return hit if hit.exists() else next(iter(sorted(root.rglob(name))), None)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog='python -m lab.research.studies.parity_scorecard')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--collect', action='store_true')
    g.add_argument('--status', action='store_true')
    g.add_argument('--look', action='store_true')
    ap.add_argument('--desk', help="directory holding the store and scanners.sqlite (default: the scanners' live dir)")
    ap.add_argument('--pull', action='store_true', help='restore the newest daily backup and read it (lab.warehouse)')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args(argv)
    if args.look:  # the one look needs its research-review first (#2184)
        registry.holdout_review(EXPERIMENT)
    if args.pull:
        from lab.warehouse import build
        desk = build.pull()[0]
    elif args.desk:
        desk = Path(args.desk)
    else:
        from lab.scanners import engine
        desk = engine.DB.parent
    cfg = spec()
    if args.collect:
        desk.mkdir(parents=True, exist_ok=True)
        print(json.dumps(collect(_con(desk / STORE), cfg, live_sources())))
        return
    store, scanners = _find(desk, STORE) or desk / STORE, _find(desk, 'scanners.sqlite')
    path = RESULTS / f'{STUDY}.json'
    res = json.loads(path.read_text()) if path.exists() else {'experiment': EXPERIMENT, 'study': STUDY, 'holdout': None}
    if args.status:
        res['status'] = status(store, scanners, cfg)
    else:
        res = look(res, cfg, store, scanners, args.force)
    path.write_text(json.dumps(res, indent=1, default=str) + '\n')
    write_markdown(res, RESULTS / f'{STUDY}.md')
    print(json.dumps(res.get('status') or res.get('summary'), default=str))


if __name__ == '__main__':
    main()
