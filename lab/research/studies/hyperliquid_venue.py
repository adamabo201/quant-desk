"""Hyperliquid venue check for one-venue funding carry (research queue item 2). A measurement, not an experiment.

Public, keyless /info calls only, on mainnet and testnet:
* spot books of the BTC/ETH/SOL spot tokens (UBTC, UETH, USOL) against the same coins' perps: quoted spread
  and the cost of sweeping $5k / $50k with a taker order, over a few snapshots a minute apart;
* 24h notional volume of each spot pair and perp;
* hourly funding since the perp-funding-carry holdout ended (forward data), and testnet funding against mainnet
  over the same 30 days, to say whether a testnet sleeve pays a real funding stream or a synthetic one.
No trial is written; nothing here changes a verdict.

    python -m lab.research.studies.hyperliquid_venue
"""
import json
import statistics
import sys
import time
from datetime import datetime, timezone

from lab.research.studies import xvenue_common as xc
from lab.research.studies.xvenue_data import get

STUDY = 'hyperliquid_venue'
NETS = {'mainnet': 'https://api.hyperliquid.xyz/info', 'testnet': 'https://api.hyperliquid-testnet.xyz/info'}
COINS = {'BTC': 'UBTC', 'ETH': 'UETH', 'SOL': 'USOL'}
NOTIONALS = (5_000, 50_000)
SNAPSHOTS = 5
HOLDOUT_END = '2026-09-24'


def info(net: str, body: dict):
    return get(NETS[net], body)


def spot_pairs(net: str) -> dict:
    """coin -> {'pair': '@N', 'token': 'UBTC', 'vol': 24h USD, 'mid': px} for the token vs USDC (largest volume)."""
    meta, ctxs = info(net, {'type': 'spotMetaAndAssetCtxs'})
    names = {t['index']: t['name'] for t in meta['tokens']}
    out = {}
    for u in meta['universe']:
        base, quote = (names.get(i, '?') for i in u['tokens'])
        ctx = ctxs[u['index']] if u['index'] < len(ctxs) else {}
        for coin, tok in COINS.items():
            if base == tok and quote == 'USDC':
                vol = float(ctx.get('dayNtlVlm') or 0)
                if coin not in out or vol > out[coin]['vol']:
                    out[coin] = {'pair': u['name'], 'token': tok, 'vol': vol, 'mid': float(ctx.get('midPx') or 0)}
    return out


def perp_ctx(net: str) -> dict:
    meta, ctxs = info(net, {'type': 'metaAndAssetCtxs'})
    return {a['name']: {'vol': float(c.get('dayNtlVlm') or 0), 'oi_usd': float(c.get('openInterest') or 0)
                        * float(c.get('markPx') or 0), 'funding_h': float(c.get('funding') or 0)}
            for a, c in zip(meta['universe'], ctxs) if a['name'] in COINS}


def sweep_bp(levels: list[dict], mid: float, notional: float) -> float | None:
    """Average fill vs mid, in bp, for a taker order of `notional` USD; None if the shown book is too thin."""
    left, cost = notional, 0.0
    for lv in levels:
        px, sz = float(lv['px']), float(lv['sz'])
        take = min(left, px * sz)
        cost += take * abs(px / mid - 1)
        left -= take
        if left <= 1e-9:
            return cost / notional * 1e4
    return None


def book_stats(net: str, coin_id: str) -> dict:
    b = info(net, {'type': 'l2Book', 'coin': coin_id})
    bids, asks = b['levels']
    if not bids or not asks:
        return {'spread_bp': None, **{f'sweep_{n}': None for n in NOTIONALS}, 'depth_usd': 0.0}
    bb, ba = float(bids[0]['px']), float(asks[0]['px'])
    mid = (bb + ba) / 2
    out = {'spread_bp': (ba - bb) / mid * 1e4,
           'depth_usd': sum(float(x['px']) * float(x['sz']) for x in bids + asks)}
    for n in NOTIONALS:  # worse of buying and selling: carry buys spot to enter and sells to exit
        s = [sweep_bp(asks, mid, n), sweep_bp(bids, mid, n)]
        out[f'sweep_{n}'] = None if None in s else max(s)
    return out


def median_stats(snaps: list[dict]) -> dict:
    out = {}
    for k in snaps[0]:
        vals = [s[k] for s in snaps if s[k] is not None]
        out[k] = statistics.median(vals) if len(vals) == len(snaps) else None
    return out


def funding(net: str, coin: str, start_ms: int) -> list[tuple[int, float]]:
    rows, s, end = [], start_ms, int(time.time() * 1000)
    while s < end:
        batch = info(net, {'type': 'fundingHistory', 'coin': coin, 'startTime': s, 'endTime': end})
        if not batch:
            break
        rows += [(int(r['time']) // 3_600_000, float(r['fundingRate'])) for r in batch]
        last = max(int(r['time']) for r in batch)
        if len(batch) < 500 or last <= s:
            break
        s = last + 1
    return sorted(dict(rows).items())


def apr(rows) -> float | None:
    return statistics.fmean(r for _, r in rows) * 24 * 365 if rows else None


def corr(a: dict, b: dict) -> tuple[float | None, int]:
    keys = sorted(set(a) & set(b))
    if len(keys) < 48:
        return None, len(keys)
    xs, ys = [a[k] for k in keys], [b[k] for k in keys]
    try:
        return statistics.correlation(xs, ys), len(keys)
    except statistics.StatisticsError:
        return None, len(keys)


def measure_net(net: str) -> dict:
    res = {'spot': {}, 'perp': {}, 'errors': []}
    try:
        pairs = spot_pairs(net)
        perps = perp_ctx(net)
    except Exception as e:  # a net that refuses us is a finding, not a crash
        res['errors'].append(f'meta: {type(e).__name__}: {e}')
        return res
    snaps = {('spot', c): [] for c in pairs} | {('perp', c): [] for c in perps}
    for i in range(SNAPSHOTS):
        for (kind, c) in snaps:
            cid = pairs[c]['pair'] if kind == 'spot' else c
            try:
                snaps[(kind, c)].append(book_stats(net, cid))
            except Exception as e:
                res['errors'].append(f'{kind} {c}: {type(e).__name__}: {e}')
        if i < SNAPSHOTS - 1:
            time.sleep(60)
    for (kind, c), s in snaps.items():
        if s:
            meta = pairs[c] if kind == 'spot' else perps[c]
            res[kind][c] = {**{k: v for k, v in meta.items() if k != 'mid'}, **median_stats(s), 'snapshots': len(s)}
    return res


def main(argv=None) -> None:
    now = datetime.now(timezone.utc)
    res = {'run_at': now.isoformat(timespec='seconds'), 'snapshots': SNAPSHOTS, 'notionals': NOTIONALS,
           'nets': {n: measure_net(n) for n in NETS}}
    fwd_start = int(datetime.fromisoformat(HOLDOUT_END + 'T00:00:00+00:00').timestamp() * 1000) + 86_400_000
    d30 = int(time.time() * 1000) - 30 * 86_400_000
    res['funding'] = {}
    for c in COINS:
        row = {}
        try:
            main_fwd = funding('mainnet', c, fwd_start)
            row['mainnet_forward_apr'], row['mainnet_forward_hours'] = apr(main_fwd), len(main_fwd)
            row['mainnet_negative_share'] = (sum(r < 0 for _, r in main_fwd) / len(main_fwd)) if main_fwd else None
            m30 = dict(funding('mainnet', c, d30))  # the 2026-10-14 run took the forward window here (474 h)
            t30 = dict(funding('testnet', c, d30))
            row['mainnet_30d_apr'], row['testnet_30d_apr'] = apr(m30.items()), apr(t30.items())
            row['testnet_vs_mainnet_corr'], row['overlap_hours'] = corr(m30, t30)
        except Exception as e:
            row['error'] = f'{type(e).__name__}: {e}'
        res['funding'][c] = row
    xc.RESULTS.joinpath(f'{STUDY}.json').write_text(json.dumps(xc.jsonable(res), indent=1) + '\n')
    write_markdown(res)
    print(json.dumps(xc.jsonable(res), indent=1)[:4000])


def f(x, nd=1, pct=False):
    if x is None:
        return '—'
    return f'{x * 100:.{nd}f}%' if pct else f'{x:,.{nd}f}'


def write_markdown(res: dict) -> None:
    lines = ['# Hyperliquid venue check (one-venue carry): measurements', '',
             f'Run {res["run_at"]}; median of {res["snapshots"]} public l2Book snapshots a minute apart (20 levels a '
             'side as served). Sweep = average fill vs mid for a taker order, worse of buy and sell. A measurement '
             'for `docs/architecture/venues/hyperliquid-carry.md`, not a trial.', '']
    for net, r in res['nets'].items():
        lines += [f'## {net}', '', '| leg | coin | pair | 24h volume (USD) | spread bp | sweep $5k bp | sweep $50k bp '
                  '| shown depth (USD) |', '|---|---|---|---:|---:|---:|---:|---:|']
        for kind in ('spot', 'perp'):
            for c, s in r[kind].items():
                lines.append(f'| {kind} | {c} | {s.get("pair", c)} | {f(s["vol"], 0)} | {f(s["spread_bp"], 2)} | '
                             f'{f(s["sweep_5000"], 2)} | {f(s["sweep_50000"], 2)} | {f(s["depth_usd"], 0)} |')
        if r['errors']:
            lines += ['', 'Errors: ' + '; '.join(r['errors'][:6])]
        lines.append('')
    lines += ['## Funding', '', f'Forward = mainnet hourly prints after the holdout ended ({HOLDOUT_END}).', '',
              '| coin | mainnet forward APR | hours | negative share | mainnet 30d APR | testnet 30d APR | '
              'testnet-mainnet corr (hourly) | overlap hours |', '|---|---:|---:|---:|---:|---:|---:|---:|']
    for c, r in res['funding'].items():
        if 'error' in r:
            lines.append(f'| {c} | error: {r["error"]} |||||||')
            continue
        lines.append(f'| {c} | {f(r["mainnet_forward_apr"], 1, True)} | {r["mainnet_forward_hours"]} | '
                     f'{f(r["mainnet_negative_share"], 0, True)} | {f(r["mainnet_30d_apr"], 1, True)} | '
                     f'{f(r["testnet_30d_apr"], 1, True)} | {f(r["testnet_vs_mainnet_corr"], 2)} | {r["overlap_hours"]} |')
    xc.RESULTS.joinpath(f'{STUDY}.md').write_text('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main(sys.argv[1:])
