"""Feasibility probe for QUEUE row 12 (okx-futures-basis-carry): is there public daily history of expired OKX
quarterly futures, plus spot, long enough to test a hold-to-expiry cash-and-carry?

    python -m lab.research.studies.okx_basis_data          # on the research runner (this container cannot reach OKX)

Sources, all public and keyless:

* ``/api/v5/market/history-candles`` (``bar=1Dutc``) for each expired quarterly instId, both margin families:
  coin-margined ``BTC-USD-YYMMDD`` and USDT-margined ``BTC-USDT-YYMMDD`` (same for ETH). OKX quarterlies expire on
  the last Friday of March, June, September and December at 08:00 UTC.
* ``/api/v5/public/market-data-history`` (OKX's historical-data downloads on static.okx.com): the monthly file
  listing for FUTURES of each family, one month per probed quarter; the files are listed, and one sample file is
  opened only to read which instruments and how many rows it holds.
* ``history-candles`` for spot ``BTC-USDT`` and ``ETH-USDT``.

Feasibility rule, written before the probe ran (the probe stores dates and counts only, never a price, a basis or
a return):

* F1: the runner reaches OKX's public REST endpoints.
* F2 (development): for BTC and for ETH, in at least one margin family, every quarterly expiry from 2021-03-26
  through 2023-12-29 (12 expiries) has a daily bar on at least 90% of the 91 calendar days before expiry, from
  ``history-candles``, or the family's FUTURES download for the expiry month holds that contract.
* F3 (holdout): the same for at least 8 of the 11 expiries 2024-03-29..2026-09-25 (two years or more).
* F4 (spot): OKX spot BTC-USDT and ETH-USDT have a daily bar on at least 99% of days 2020-12-25..2026-09-30.

Feasible only if F1-F4 all hold. Otherwise the row is recorded blocked/infeasible with the failing clause, and no
experiment is pre-registered.
"""
from __future__ import annotations

import io
import json
import urllib.parse
import zipfile
from datetime import date, timedelta

import pandas as pd

from lab.research import registry
from lab.research.studies import xvenue_data as xd

OUT = registry.RESULTS / 'okx_basis_feasibility.json'
COINS = ('BTC', 'ETH')
FAMILIES = ('USD', 'USDT')
DEV_EXPIRIES = ('2021-03-26', '2023-12-29')
HOLD_EXPIRIES = ('2024-03-29', '2026-09-25')
PROBE_FROM = '2020-03-27'           # earlier expiries are listed for context, not required
SPOT_SPAN = ('2020-12-25', '2026-09-30')
WINDOW_DAYS = 91
MIN_CONTRACT_COVER = 0.90
MIN_HOLD_EXPIRIES = 8
MIN_SPOT_COVER = 0.99


# ---------------------------------------------------------------- pure rules

def last_friday(year: int, month: int) -> date:
    d = (date(year, month, 28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - 4) % 7)


def quarterly_expiries(start: str, end: str) -> list[date]:
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    out = [last_friday(y, m) for y in range(s.year, e.year + 1) for m in (3, 6, 9, 12)]
    return [d for d in out if s <= d <= e]


def inst_id(coin: str, family: str, expiry: date) -> str:
    return f'{coin}-{family}-{expiry:%y%m%d}'


def window_cover(days: list[date], expiry: date, n: int = WINDOW_DAYS) -> float:
    """Share of the ``n`` calendar days before expiry that have a bar."""
    want = {expiry - timedelta(days=k) for k in range(1, n + 1)}
    return len(want & set(days)) / n


def span_cover(days: list[date], start: str, end: str) -> float:
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    want = {s + timedelta(days=k) for k in range((e - s).days + 1)}
    return len(want & set(days)) / len(want)


def verdict(rep: dict) -> dict:
    """Applies F1-F4 to the probe report (``rep['contracts'][inst]['cover']`` / ``['in_file']``, ``rep['spot']``)."""
    def ok(inst: str) -> bool:
        c = rep['contracts'].get(inst) or {}
        return (c.get('cover') or 0) >= MIN_CONTRACT_COVER or bool(c.get('in_file'))

    dev = quarterly_expiries(*DEV_EXPIRIES)
    hold = quarterly_expiries(*HOLD_EXPIRIES)
    per_coin = {}
    for coin in COINS:
        fams = {}
        for fam in FAMILIES:
            fams[fam] = {'dev_ok': sum(ok(inst_id(coin, fam, x)) for x in dev),
                         'hold_ok': sum(ok(inst_id(coin, fam, x)) for x in hold)}
        per_coin[coin] = fams
    f1 = bool(rep.get('reachable'))
    f2 = all(any(v['dev_ok'] == len(dev) for v in per_coin[c].values()) for c in COINS)
    f3 = all(any(v['hold_ok'] >= MIN_HOLD_EXPIRIES for v in per_coin[c].values()) for c in COINS)
    f4 = all((rep['spot'].get(c) or {}).get('cover', 0) >= MIN_SPOT_COVER for c in COINS)
    return {'F1_reachable': f1, 'F2_dev_expiries': f2, 'F3_holdout_expiries': f3, 'F4_spot': f4,
            'per_coin': per_coin, 'n_dev_expiries': len(dev), 'n_hold_expiries': len(hold),
            'feasible': f1 and f2 and f3 and f4}


# ---------------------------------------------------------------- network

def _days(inst: str, start: str, end: str) -> tuple[list[date], str | None]:
    """Days with a daily bar for ``inst`` in [start, end), paging history-candles backwards. Dates only."""
    out, after, s = [], xd._ms(end), xd._ms(start)
    while True:
        try:
            d = xd.get('https://www.okx.com/api/v5/market/history-candles?' + urllib.parse.urlencode(
                {'instId': inst, 'bar': '1Dutc', 'limit': 100, 'after': after}))
        except Exception as e:  # noqa: BLE001 - a refused instId is a data hole, recorded
            return out, f'{type(e).__name__} {str(e)[:80]}'
        if str(d.get('code', '0')) != '0':
            return out, f"code {d.get('code')} {str(d.get('msg'))[:80]}"
        data = d.get('data') or []
        out += [pd.Timestamp(int(r[0]), unit='ms').date() for r in data if int(r[0]) >= s]
        if len(data) < 100:
            break
        after = min(int(r[0]) for r in data)
        if after <= s:
            break
    return sorted(set(out)), None


def _month_files(family_inst: str, month: date, inst_type: str = 'FUTURES', module: int = 2) -> list[str]:
    r = xd.get('https://www.okx.com/api/v5/public/market-data-history?' + urllib.parse.urlencode(
        {'module': module, 'instType': inst_type, 'instFamilyList': family_inst, 'dateAggrType': 'monthly',
         'begin': xd._ms(month), 'end': xd._ms(month) + 86400000}))
    urls = []
    for block in r.get('data') or []:
        for det in block.get('details') or []:
            urls += [g['url'] for g in det.get('groupDetails') or []]
    return sorted(set(urls))


def _file_instruments(url: str) -> dict:
    """Instrument names and row count of one downloaded file (zip of CSVs); nothing else is kept."""
    z = zipfile.ZipFile(io.BytesIO(xd.get(url, raw=True)))
    names, rows, cols = set(), 0, []
    for n in z.namelist():
        df = pd.read_csv(io.BytesIO(z.read(n)))
        cols = list(df.columns)
        col = next((c for c in ('instrument_name', 'instId', 'inst_id') if c in df.columns), None)
        if col:
            names |= set(df[col].astype(str))
        rows += len(df)
    return {'instruments': sorted(names), 'rows': rows, 'columns': cols[:20]}


def probe() -> dict:
    rep: dict = {'rule': __doc__.split('Feasibility rule')[1].split('\n\n')[0].strip()[:200],
                 'contracts': {}, 'spot': {}, 'files': {}, 'errors': {}}
    try:
        xd.get('https://www.okx.com/api/v5/public/time')
        rep['reachable'] = True
    except Exception as e:  # noqa: BLE001
        rep['reachable'] = False
        rep['errors']['time'] = f'{type(e).__name__} {str(e)[:120]}'
        return rep
    for coin in COINS:
        for fam in FAMILIES:
            for x in quarterly_expiries(PROBE_FROM, HOLD_EXPIRIES[1]):
                inst = inst_id(coin, fam, x)
                days, err = _days(inst, (x - timedelta(days=200)).isoformat(), (x + timedelta(days=2)).isoformat())
                rep['contracts'][inst] = {'n_days': len(days), 'first': str(days[0]) if days else None,
                                          'last': str(days[-1]) if days else None,
                                          'cover': round(window_cover(days, x), 3), **({'error': err} if err else {})}
    # historical-data downloads: for each expiry month whose contract the candles route misses, list the family's
    # FUTURES files and open them, keeping only the instrument names and row counts; modules 1-3 are listed once
    # for one month so the report says what each module holds
    rep['modules'] = {}
    for m in (1, 2, 3):
        try:
            rep['modules'][m] = [u.rsplit('/', 1)[-1] for u in _month_files('BTC-USD', date(2021, 3, 1), module=m)][:4]
        except Exception as e:  # noqa: BLE001
            rep['modules'][m] = f'{type(e).__name__} {str(e)[:80]}'
    for coin in COINS:
        for fam in FAMILIES:
            fam_inst = f'{coin}-{fam}'
            for x in quarterly_expiries(DEV_EXPIRIES[0], HOLD_EXPIRIES[1]):
                c = rep['contracts'][inst_id(coin, fam, x)]
                c['in_file'] = False
                if c['cover'] >= MIN_CONTRACT_COVER:
                    continue
                key = f'{fam_inst}:{x:%Y-%m}'
                try:
                    urls = _month_files(fam_inst, x.replace(day=1))
                except Exception as e:  # noqa: BLE001
                    rep['files'][key] = {'error': f'{type(e).__name__} {str(e)[:80]}'}
                    continue
                entry: dict = {'n_files': len(urls), 'names': [u.rsplit('/', 1)[-1] for u in urls][:6], 'opened': []}
                for u in urls[:4]:
                    try:
                        info = _file_instruments(u)
                    except Exception as e:  # noqa: BLE001
                        entry['opened'].append({'error': f'{type(e).__name__} {str(e)[:80]}'})
                        continue
                    entry['opened'].append({k: info[k] for k in ('rows', 'columns')})
                    c['in_file'] = c['in_file'] or inst_id(coin, fam, x) in info['instruments'] \
                        or any(n.startswith(inst_id(coin, fam, x)) for n in info['instruments'])
                rep['files'][key] = entry
    for coin in COINS:
        days, err = _days(f'{coin}-USDT', SPOT_SPAN[0], (date.fromisoformat(SPOT_SPAN[1]) + timedelta(days=1)).isoformat())
        rep['spot'][coin] = {'n_days': len(days), 'first': str(days[0]) if days else None,
                             'cover': round(span_cover(days, *SPOT_SPAN), 4), **({'error': err} if err else {})}
    return rep


def main() -> None:
    rep = probe()
    rep['verdict'] = verdict(rep) if rep.get('reachable') else {'feasible': False, 'F1_reachable': False}
    rep['requests'] = dict(xd.STATS)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rep, indent=1, default=str) + '\n')
    v = rep['verdict']
    print('okx basis feasibility:', {k: v.get(k) for k in ('F1_reachable', 'F2_dev_expiries', 'F3_holdout_expiries',
                                                          'F4_spot', 'feasible')})
    for coin, fams in (v.get('per_coin') or {}).items():
        print(' ', coin, fams)
    print('  spot', rep.get('spot'))


if __name__ == '__main__':
    main()
