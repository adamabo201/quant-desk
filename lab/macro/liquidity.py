"""Dollar liquidity and funding (free, official, tier 1: the Fed's H.4.1 balance sheet, the Treasury's cash account, the
New York Fed's reverse repo and reference rates, through FRED's keyless CSV), so a read of risk assets can name the
plumbing behind a move instead of guessing at "liquidity":

* ``net``: net liquidity, the Fed's total assets less the Treasury General Account (TGA) and the overnight reverse repo
  (RRP), on each H.4.1 Wednesday, in $bn, with its change over a week and four and each part's share of that change;
* ``reserves``: bank reserves at the Fed (H.4.1), with the same changes;
* ``funding``: SOFR and the effective fed funds rate against the interest on reserve balances (IORB), in basis points.
  SOFR printing above IORB means banks pay up for overnight cash: reserves are getting scarce (the September 2019 signal).

``read()`` serves it with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/liquidity`` serves it and ``python -m lab.macro.liquidity`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.fuel import _get as fred_csv, history, parse
from lab.macro.rates import _at, _bp
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source, $bn per unit or None for a rate)
    'fed_assets': ('WALCL', 'Fed total assets (H.4.1)', 'Federal Reserve', 1e-3),
    'tga': ('WTREGEN', 'Treasury General Account', 'Federal Reserve', 1e-3),
    'rrp': ('RRPONTSYD', 'Overnight reverse repo', 'New York Fed', 1.0),
    'reserves': ('WRESBAL', 'Bank reserves', 'Federal Reserve', 1e-3),
    'sofr': ('SOFR', 'SOFR', 'New York Fed', None),
    'effr': ('EFFR', 'Effective fed funds rate', 'New York Fed', None),
    'iorb': ('IORB', 'Interest on reserve balances', 'Federal Reserve', None),
}
WEEKS_1, WEEKS_4, YEAR_WEEKS = 1, 4, 52
MOVE_BN = 50        # a week's net liquidity change under this is no tailwind or headwind
PRESSURE_BP = 5     # SOFR this far above IORB is funding pressure
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def _bn(x: float) -> str:
    return f"${x / 1000:.2f}tn" if abs(x) >= 1000 else f"${x:,.0f}bn"


def _chg(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.0f}bn"


def net(rows: dict) -> list[dict]:
    """Net liquidity on each H.4.1 Wednesday the three parts cover, oldest first, in $bn."""
    a, t, r = rows.get('fed_assets') or [], rows.get('tga') or [], rows.get('rrp') or []
    if not (a and t and r):
        return []
    out = []
    for d, v in a:
        tv, rv = _at(t, d), _at(r, d)
        if tv is None or rv is None or d < r[0][0]:
            continue
        assets, tga, rrp = v * 1e-3, tv * 1e-3, rv
        out.append({'date': d, 'value': round(assets - tga - rrp, 1), 'fed_assets': round(assets, 1),
                    'tga': round(tga, 1), 'rrp': round(rrp, 1)})
    return out


def change(points: list[dict], n: int) -> dict | None:
    """The change over ``n`` points of net liquidity and of each part (``tga`` and ``rrp`` signed as drains)."""
    if len(points) <= n:
        return None
    a, b = points[-1 - n], points[-1]
    return {'since': a['date'], 'net_bn': round(b['value'] - a['value']),
            'fed_assets_bn': round(b['fed_assets'] - a['fed_assets']),
            'tga_bn': round(b['tga'] - a['tga']), 'rrp_bn': round(b['rrp'] - a['rrp'])}


def level(rows: list[tuple[str, float]], unit: float) -> dict | None:
    """A weekly $ series' latest value and changes, in $bn."""
    if not rows:
        return None
    d, v = rows[-1]
    c = lambda n: round((v - rows[-1 - n][1]) * unit) if len(rows) > n else None
    return {'date': d, 'value_bn': round(v * unit), 'change_1w_bn': c(WEEKS_1), 'change_4w_bn': c(WEEKS_4)}


def funding(rows: dict) -> dict | None:
    """SOFR and EFFR against IORB on the latest date all three have, in bp."""
    s, e, i = rows.get('sofr') or [], rows.get('effr') or [], rows.get('iorb') or []
    if not (s and i):
        return None
    d = min(s[-1][0], i[-1][0], *([e[-1][0]] if e else []))
    sofr, iorb, effr = _at(s, d), _at(i, d), _at(e, d) if e else None
    if sofr is None or iorb is None:
        return None
    spread = _bp(sofr - iorb)
    return {'date': d, 'sofr': sofr, 'effr': effr, 'iorb': iorb, 'sofr_iorb_bp': spread,
            'effr_iorb_bp': _bp(effr - iorb) if effr is not None else None,
            'state': 'pressure: banks paying up for overnight cash' if spread >= PRESSURE_BP else 'calm'}


def judge(points: list[dict], reserves: dict | None, fund: dict | None) -> list[str]:
    """The plumbing in words, by rule."""
    out = []
    if points:
        p, w, m = points[-1], change(points, WEEKS_1), change(points, WEEKS_4)
        prior = [x['value'] for x in points[-1 - YEAR_WEEKS:-1]]
        rank = round(100 * sum(x < p['value'] for x in prior) / len(prior)) if prior else None
        line = f"Net liquidity {_bn(p['value'])} on {p['date']} (Fed assets less TGA and reverse repo)"
        if w:
            drivers = sorted((('the Fed balance sheet', w['fed_assets_bn']), ('the TGA', -w['tga_bn']),
                              ('reverse repo', -w['rrp_bn'])), key=lambda x: -abs(x[1]))
            lead = drivers[0]
            line += (f", {_chg(w['net_bn'])} on the week" + (f", {_chg(m['net_bn'])} over four" if m else '')
                     + f"; mostly {lead[0]} ({_chg(lead[1])} to liquidity)")
            if abs(w['net_bn']) >= MOVE_BN:
                line += '; a tailwind for risk assets' if w['net_bn'] > 0 else '; a headwind for risk assets'
        if rank is not None:
            line += f"; above {rank}% of its past year"
        out.append(line)
    if reserves and reserves.get('change_1w_bn') is not None:
        out.append(f"Bank reserves {_bn(reserves['value_bn'])} ({_chg(reserves['change_1w_bn'])} on the week)")
    if fund:
        out.append(f"Funding: SOFR {fund['sofr']:.2f}% vs IORB {fund['iorb']:.2f}% ({fund['sofr_iorb_bp']:+d}bp), "
                   f"{fund['state']}")
    return out


def read(fetch=None) -> dict:
    """GET /api/liquidity: net liquidity, reserves and funding with the read in words (cached unless ``fetch`` is
    given)."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        rows, status = {}, {}
        for key, (sid, name, source, _) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows[key] = parse(fetch(sid))
                status[key] = {**base, 'status': 'ok' if rows[key] else 'missing',
                               **({'date': rows[key][-1][0], 'value': rows[key][-1][1], 'history': history(rows[key])}
                                  if rows[key] else {})}
            except Exception as e:
                status[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        points = net(rows)
        reserves = level(rows.get('reserves') or [], SERIES['reserves'][3])
        fund = funding(rows)
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'net': {'points': points[-9:], 'change_1w': change(points, WEEKS_1), 'change_4w': change(points, WEEKS_4)},
                'reserves': reserves, 'funding': fund, 'read': judge(points, reserves, fund),
                'note': 'H.4.1 is weekly (Wednesday levels, published Thursday); $bn. Positive part changes add liquidity.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('liquidity')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['liquidity'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """The plumbing in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
