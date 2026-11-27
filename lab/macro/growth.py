"""Real-time growth (free, official or academic, tier 1: the New York Fed's Weekly Economic Index, the Chicago Fed
National Activity Index, the Chauvet-Piger smoothed recession probability, and Cass freight shipments and ATA truck
tonnage, all through FRED's keyless CSV), so a growth or recession read can say how fast the economy is running this
month instead of waiting for GDP:

* ``weekly``: the WEI (scaled to four-quarter GDP growth, %), its change over 4 weeks and where it sits in its year;
* ``activity``: the CFNAI and its 3-month average (zero is trend growth; a 3-month average below -0.70 has marked the
  start of every recession since 1967);
* ``recession``: the smoothed probability (%) that the economy is in recession, against a year ago;
* ``freight``: Cass shipments and truck tonnage against a year ago (goods moving, a read on the goods economy);
* ``recession_markets``: what Polymarket prices for a US recession by the end of each year it lists (``lab.predmarkets.polymacro``;
  read only in the served process, [] otherwise or when Polymarket fails).

``read()`` serves them with the read in words (each series read on its own; a failed one reads ``status: 'error'``);
``/api/growth`` serves it and ``python -m lab.macro.growth`` prints it. Descriptive only: no order input.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from lab.macro.consumer import level
from lab.macro.credit import growth as yoy
from lab.macro.fuel import _get as fred_csv, history, parse, rank
from lab.desk.sentiment import loads as enabled  # read only in the served process (tests never touch the network)

FRED_PAGE = 'https://fred.stlouisfed.org/series/{}'
SERIES = {  # key: (FRED id, name, source)
    'wei': ('WEI', 'Weekly Economic Index', 'New York Fed'),
    'cfnai': ('CFNAI', 'Chicago Fed National Activity Index', 'Chicago Fed'),
    'cfnai_ma3': ('CFNAIMA3', 'Chicago Fed activity, 3-month average', 'Chicago Fed'),
    'recession_prob': ('RECPROUSM156N', 'Smoothed recession probability', 'Chauvet and Piger'),
    'shipments': ('FRGSHPUSM649NCIS', 'Cass freight shipments', 'Cass Information Systems'),
    'truck': ('TRUCKD11', 'Truck tonnage', 'American Trucking Associations'),
}
MONTH, YEAR = 4, 52      # weekly observations
TREND_LOW, TREND_HIGH = 1.5, 2.5   # WEI (% four-quarter GDP growth) below / above which growth is below / above trend
RECESSION_MA3 = -0.70    # CFNAI 3-month average at or below this has marked recession starts
PROB_HIGH = 20.0         # % smoothed recession probability that counts as a warning
FREIGHT_DOWN = -10.0     # % y/y in freight shipments at or below which goods are in a freight recession
TTL, FAIL_TTL = 3 * 3600, 900
_CACHE: dict = {}
_LOCK = threading.Lock()


def weekly(rows: list[tuple[str, float]]) -> dict | None:
    """The WEI's latest week, its 4-week change and its percentile rank in the past year."""
    if not rows:
        return None
    v = rows[-1][1]
    out = {'week_ending': rows[-1][0], 'value': round(v, 2)}
    if len(rows) > MONTH:
        out['change_4w'] = round(v - rows[-1 - MONTH][1], 2) + 0.0
    prior = [x for _, x in rows[-1 - YEAR:-1]]
    if len(prior) >= 25:
        out['rank_1y'] = rank(prior, v)
    return out


def judge(wei: dict | None, cfnai: dict | None, ma3: dict | None, prob: dict | None, ship: dict | None,
          truck: dict | None) -> list[str]:
    """Real-time growth in words, by rule."""
    out = []
    if wei:
        v = wei['value']
        word = ('pointing to contraction' if v <= 0 else 'below trend' if v < TREND_LOW else
                'above trend' if v > TREND_HIGH else 'near trend')
        line = f"Weekly economic index {v:.2f} (week ending {wei['week_ending']}, scaled to GDP growth on a year): {word}"
        if wei.get('change_4w') is not None:
            line += f"; {wei['change_4w']:+.2f} over 4 weeks"
        out.append(line)
    if ma3:
        m = ma3['value']
        word = ('recession signal' if m <= RECESSION_MA3 else 'below trend' if m < -0.1 else
                'above trend' if m > 0.1 else 'at trend')
        now = f"CFNAI {cfnai['value']:+.2f}, " if cfnai and cfnai['period'] == ma3['period'] else ''
        out.append(f"Chicago Fed activity ({ma3['period']}): {now}3-month average {m:+.2f} (zero is trend; "
                   f"{RECESSION_MA3:.2f} or lower has marked recessions): {word}")
    if prob:
        p = prob['value']
        line = f"Recession probability ({prob['period']}, Chauvet-Piger): {p:.1f}%"
        if prob.get('year_ago') is not None:
            line += f" ({prob['year_ago']:.1f}% a year ago)"
        out.append(line + (': a warning' if p >= PROB_HIGH else ''))
    parts = [f"{name} {x['change_y_y_pct']:+.1f}% on a year ago ({x['period']})"
             for name, x in (('Cass shipments', ship), ('truck tonnage', truck)) if x]
    if parts:
        word = (': a freight recession' if ship and ship['change_y_y_pct'] <= FREIGHT_DOWN else '')
        out.append('Freight: ' + '; '.join(parts) + word)
    return out


def market_line(markets: list[dict]) -> str | None:
    """Polymarket's recession odds in words: 'Polymarket prices a US recession by end of 2026 at 8%, by end of 2027 at
    35%'."""
    parts = [f"{m['question'].removeprefix('US recession ').rstrip('?')} at {m['p']:.0%}" for m in markets[:2]]
    return f"Polymarket prices a US recession {', '.join(parts)} (as of {markets[0]['as_of'][:16].replace('T', ' ')} UTC)" \
        if parts else None


def read(fetch=None, polymarket=None) -> dict:
    """GET /api/growth: the WEI, the CFNAI, the recession probability and freight with the read in words.
    ``polymarket`` injects the Polymarket reader (tests); otherwise its odds are read only in the served process."""
    cached, fetch = fetch is None, fetch or (lambda sid: fred_csv(sid))

    def load():
        rows, status = {}, {}
        for key, (sid, name, source) in SERIES.items():
            base = {'name': name, 'series': sid, 'source': f'{source} via FRED', 'tier': 1, 'url': FRED_PAGE.format(sid)}
            try:
                rows[key] = parse(fetch(sid))
                status[key] = {**base, 'status': 'ok' if rows[key] else 'missing',
                               **({'date': rows[key][-1][0], 'value': rows[key][-1][1], 'history': history(rows[key])}
                                  if rows[key] else {})}
            except Exception as e:
                rows[key] = []
                status[key] = {**base, 'status': 'error', 'error': type(e).__name__}
        wei = weekly(rows['wei'])
        cfnai, ma3, prob = level(rows['cfnai']), level(rows['cfnai_ma3']), level(rows['recession_prob'])
        ship, truck = yoy(level(rows['shipments'])), yoy(level(rows['truck']))
        markets = []
        if polymarket or (cached and enabled()):
            from lab.predmarkets import polymacro
            markets = polymacro.recession(datetime.now(timezone.utc), polymarket)
        line = market_line(markets)
        return {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'series': status,
                'weekly': wei, 'activity': {'cfnai': cfnai, 'ma3': ma3}, 'recession': prob,
                'freight': {'shipments': ship, 'truck': truck}, 'recession_markets': markets,
                'read': judge(wei, cfnai, ma3, prob, ship, truck) + ([line] if line else []),
                'note': 'The WEI is weekly and scaled to four-quarter GDP growth (%); the CFNAI, recession probability '
                        'and freight are monthly, dated by the month described.'}
    if not cached:
        return load()
    with _LOCK:
        hit = _CACHE.get('growth')
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    value = load()
    ok = any(s['status'] == 'ok' for s in value['series'].values())
    with _LOCK:
        _CACHE['growth'] = (time.time() - (0 if ok else TTL - FAIL_TTL), value)
    return value


def brief_text(r: dict | None) -> list[str]:
    """Real-time growth in words, for the brief."""
    return list((r or {}).get('read') or [])


if __name__ == '__main__':
    print(json.dumps(read(), indent=1))
