"""What is unusual in the macro reads today, ranked, so a brief leads with the one or two macro facts that matter instead
of walking through every section: a deterministic pass over the reads the brief already loads (``lab.macro.rates``,
``lab.macro.liquidity``, ``lab.macro.expectations``, ``lab.macro.labor``, ``lab.macro.consumer``, ``lab.macro.conditions``,
``lab.macro.industry``, ``lab.macro.prints``, ``lab.macro.dollar``, ``lab.macro.credit``, ``lab.macro.growth``), no network and no model.

Each flag is ``{'what', 'why', 'score', 'source'}``; ``score`` (0 to 100) is how far the reading sits from ordinary:
a level at the edge of its past year, a large week's move, or a rule's threshold crossed. ``flags()`` keeps the top
``TOP``; an ordinary day returns none, and the brief then says nothing about macro unless asked.
"""
from __future__ import annotations

TOP = 4
EDGE = 95            # a level above this share of its past year (or below 100 minus it) is at its edge
TEN_YEAR_BP = 20     # a week's 10-year move this large
HY_WIDEN_BP = 25     # a week's high-yield widening this large
NET_LIQ_BN = 100     # a week's net liquidity change this large
HOT_MOM, COLD_MOM = 0.4, -0.1  # % m/m an inflation print counts as hot or cold
PERMITS_PCT = 15.0   # building permits this far from a year ago (3-month average)
EDGE_KEYS = ('two_year', 'ten_year', 'thirty_year', 'real_10y', 'breakeven_10y', 'hy_oas')


def _ok(read: dict | None, key: str) -> dict | None:
    s = ((read or {}).get('series') or {}).get(key) or {}
    return s if s.get('status') == 'ok' else None


def _rates(r: dict | None) -> list[dict]:
    out, edges = [], {True: [], False: []}  # levels at the top (True) or bottom of their past year, one flag each
    for key in EDGE_KEYS:
        s = _ok(r, key)
        rank = (s or {}).get('rank_1y')
        if rank is not None and not EDGE > rank > 100 - EDGE:
            edges[rank >= EDGE].append((s, rank))
    for high, rows in edges.items():
        if rows:
            out.append({'what': f"{'Highs' if high else 'Lows'} of the past year: "
                                + ', '.join(f"{s['name']} {s['value']:.2f}%" for s, _ in rows),
                        'why': f"{'above' if high else 'below'} {EDGE}% of their past year's readings",
                        'score': 50 + max(abs(rank - 50) for _, rank in rows) // 2 + 5 * (len(rows) - 1), 'source': 'rates'})
    ten = _ok(r, 'ten_year')
    if ten and ten.get('change_1w_bp') is not None and abs(ten['change_1w_bp']) >= TEN_YEAR_BP:
        out.append({'what': f"10-year {ten['change_1w_bp']:+d}bp this week", 'why': 'a large week for long rates',
                    'score': min(100, 50 + abs(ten['change_1w_bp'])), 'source': 'rates'})
    hy = _ok(r, 'hy_oas')
    if hy and (hy.get('change_1w_bp') or 0) >= HY_WIDEN_BP:
        out.append({'what': f"High-yield spread {hy['change_1w_bp']:+d}bp this week", 'why': 'credit widening fast',
                    'score': min(100, 60 + hy['change_1w_bp']), 'source': 'rates'})
    return out


def _liquidity(r: dict | None) -> list[dict]:
    out, r = [], r or {}
    w = (r.get('net') or {}).get('change_1w') or {}
    if w.get('net_bn') is not None and abs(w['net_bn']) >= NET_LIQ_BN:
        out.append({'what': f"Net liquidity {'+' if w['net_bn'] > 0 else '-'}${abs(w['net_bn'])}bn in the week to "
                            f"{((r.get('net') or {}).get('points') or [{}])[-1].get('date')}",
                    'why': 'a large week for dollar liquidity', 'score': min(100, 40 + abs(w['net_bn']) // 5),
                    'source': 'liquidity'})
    f = r.get('funding') or {}
    if f.get('state', '').startswith('pressure'):
        out.append({'what': f"SOFR {f['sofr_iorb_bp']:+d}bp over IORB", 'why': 'overnight funding under pressure',
                    'score': min(100, 70 + 3 * f['sofr_iorb_bp']), 'source': 'liquidity'})
    return out


def _expectations(r: dict | None) -> list[dict]:
    f = _ok(r, 'forward_5y5y')
    if not f:
        return []
    from lab.macro.expectations import ANCHOR, DRIFT_BP
    m, out = f.get('change_1m_bp'), []
    if not ANCHOR[0] <= f['value'] <= ANCHOR[1]:
        out.append({'what': f"5y5y inflation forward {f['value']:.2f}%", 'why': "outside the band consistent with the Fed's target",
                    'score': 80, 'source': 'expectations'})
    elif m is not None and abs(m) >= DRIFT_BP:
        out.append({'what': f"5y5y inflation forward {m:+d}bp on the month", 'why': 'long-run expectations moving',
                    'score': min(100, 50 + abs(m)), 'source': 'expectations'})
    return out


def _labor(r: dict | None) -> list[dict]:
    from lab.macro.labor import CLAIMS_UP, SAHM_WATCH
    out, r = [], r or {}
    s = r.get('sahm') or {}
    if s.get('value') is not None and s['value'] >= SAHM_WATCH:
        out.append({'what': f"Sahm rule {s['value']:.2f} ({s['month']})", 'why': 'near or past its 0.50 recession trigger',
                    'score': min(100, int(60 + 80 * s['value'])), 'source': 'labor'})
    i = ((r.get('claims') or {}).get('initial') or {}).get('change_y_y_pct')
    if i is not None and i >= CLAIMS_UP:
        out.append({'what': f"Initial claims {i:+.1f}% on a year ago", 'why': 'layoffs rising',
                    'score': min(100, int(50 + 2 * i)), 'source': 'labor'})
    return out


def _consumer(r: dict | None) -> list[dict]:
    from lab.macro.consumer import DELINQ_UP
    out, r = [], r or {}
    s = (r.get('spending') or {}).get('change_y_y_pct')
    if s is not None and s < 0:
        out.append({'what': f"Real retail sales {s:+.1f}% on a year ago", 'why': 'real consumer spending shrinking',
                    'score': min(100, int(65 + 5 * abs(s))), 'source': 'consumer'})
    p = (((r.get('housing') or {}).get('permits')) or {}).get('change_y_y_pct')
    if p is not None and abs(p) >= PERMITS_PCT:
        out.append({'what': f"Building permits {p:+.1f}% on a year ago",
                    'why': 'housing contracting' if p < 0 else 'housing expanding',
                    'score': min(100, int(40 + 2 * abs(p))), 'source': 'consumer'})
    d = ((r.get('cushion') or {}).get('card_delinquency')) or {}
    if d.get('year_ago') is not None and d['value'] - d['year_ago'] >= 2 * DELINQ_UP:
        out.append({'what': f"Card delinquencies {d['value']:.2f}% ({d['period']}), "
                            f"{100 * (d['value'] - d['year_ago']):+.0f}bp on a year",
                    'why': 'households stretched', 'score': 60, 'source': 'consumer'})
    return out


def _conditions(r: dict | None) -> list[dict]:
    from lab.macro.conditions import STRESS_HIGH, TIGHTENING
    out, r = [], r or {}
    n, s = r.get('nfci') or {}, r.get('stress') or {}
    if n.get('change_4w') is not None and n['change_4w'] >= TIGHTENING:
        out.append({'what': f"Financial conditions (NFCI) {n['change_4w']:+.2f} over 4 weeks", 'why': 'tightening fast',
                    'score': min(100, int(55 + 100 * n['change_4w'])), 'source': 'conditions'})
    elif n.get('value') is not None and n['value'] > 0:
        out.append({'what': f"Financial conditions (NFCI) {n['value']:+.2f}", 'why': 'tighter than the historical average',
                    'score': 60, 'source': 'conditions'})
    if s.get('value') is not None and s['value'] >= STRESS_HIGH:
        out.append({'what': f"St. Louis Fed financial stress {s['value']:+.2f}", 'why': 'stress elevated across markets',
                    'score': min(100, int(60 + 10 * s['value'])), 'source': 'conditions'})
    return out


def _industry(r: dict | None) -> list[dict]:
    from lab.macro.industry import PRODUCTION_DOWN, SURVEY_WEAK
    out, r = [], r or {}
    p = ((r.get('production') or {}).get('output') or {}).get('change_y_y_pct')
    if p is not None and p <= PRODUCTION_DOWN:
        out.append({'what': f"Industrial production {p:+.1f}% on a year ago", 'why': 'factory output in a downturn',
                    'score': min(100, int(50 + 5 * abs(p))), 'source': 'industry'})
    o = (r.get('orders') or {}).get('change_y_y_pct')
    if o is not None and o <= -5:
        out.append({'what': f"Core capital goods orders {o:+.1f}% on a year ago", 'why': 'business investment falling',
                    'score': min(100, int(45 + 3 * abs(o))), 'source': 'industry'})
    s = [x['value'] for x in ((r.get('surveys') or {}).get(k) or {} for k in ('philly', 'empire')) if x.get('value') is not None]
    if len(s) == 2 and max(s) <= SURVEY_WEAK:
        out.append({'what': f"Regional factory surveys {s[0]:+.1f} (Philadelphia) and {s[1]:+.1f} (Empire)",
                    'why': 'both clearly contracting', 'score': min(100, int(50 - max(s))), 'source': 'industry'})
    return out


def _prints(r: dict | None) -> list[dict]:
    out, s = [], (r or {}).get('series') or {}
    for key in ('cpi', 'core_cpi', 'pce', 'core_pce'):
        p = s.get(key) or {}
        m = p.get('mom_pct') if p.get('status') == 'ok' else None
        if m is None or COLD_MOM < m < HOT_MOM:
            continue
        ann = 100 * ((1 + m / 100) ** 12 - 1)
        x = p.get('extreme') or {}
        since = f", the {x['side']} since {x['since'] or 'at least ' + x['record_from']}" if x else ''
        out.append({'what': f"{p['name']} {m:+.2f}% m/m ({p['period']})",
                    'why': f"{'hot' if m >= HOT_MOM else 'cold'}: about {ann:.1f}% annualized{since}",
                    'score': min(100, int(65 + 50 * (abs(m) - HOT_MOM))) if m >= HOT_MOM else 60, 'source': 'prints'})
    for key in ('ppi', 'retail_sales'):  # volatile prints: flagged only at an extreme of a year or more
        p = s.get(key) or {}
        x = p.get('extreme') if p.get('status') == 'ok' else None
        if x and x['months'] >= 12:
            out.append({'what': f"{p['name']} {p['mom_pct']:+.2f}% m/m ({p['period']})",
                        'why': f"the {x['side']} since {x['since'] or 'at least ' + x['record_from']}",
                        'score': 60, 'source': 'prints'})
    jobs = s.get('payrolls') or {}
    if jobs.get('status') == 'ok' and jobs.get('change_k') is not None and (jobs['change_k'] <= 0 or jobs['change_k'] >= 300):
        lost = jobs['change_k'] <= 0
        out.append({'what': f"Nonfarm payrolls {jobs['change_k']:+,}k ({jobs['period']})",
                    'why': 'jobs lost' if lost else 'a hiring surge', 'score': 75 if lost else 60, 'source': 'prints'})
    u = s.get('unemployment') or {}
    if u.get('status') == 'ok' and u.get('previous') is not None and u['value'] - u['previous'] >= 0.2:
        out.append({'what': f"Unemployment rate {u['value']:.1f}% from {u['previous']:.1f}% ({u['period']})",
                    'why': 'a jump in one month', 'score': 65, 'source': 'prints'})
    return out


def _credit(r: dict | None) -> list[dict]:
    from lab.macro.credit import LOANS_DOWN, TIGHT
    out, r = [], r or {}
    ci = (r.get('standards') or {}).get('tightening_ci') or {}
    if ci.get('value') is not None and ci['value'] >= TIGHT:
        out.append({'what': f"Net {ci['value']:.1f}% of banks tightening business loan standards ({ci['period']})",
                    'why': 'credit-crunch territory', 'score': min(100, int(50 + ci['value'] / 2)), 'source': 'credit'})
    loans = ((r.get('lending') or {}).get('ci_loans') or {}).get('change_y_y_pct')
    if loans is not None and loans <= LOANS_DOWN:
        out.append({'what': f"Business loans {loans:+.1f}% on a year ago", 'why': 'business credit contracting',
                    'score': min(100, int(50 + 3 * abs(loans))), 'source': 'credit'})
    m2 = (r.get('money') or {}).get('change_y_y_pct')
    if m2 is not None and m2 < 0:
        out.append({'what': f"M2 {m2:+.1f}% on a year ago", 'why': 'the money supply shrinking',
                    'score': min(100, int(45 + 5 * abs(m2))), 'source': 'credit'})
    return out


def _growth(r: dict | None) -> list[dict]:
    from lab.macro.growth import FREIGHT_DOWN, PROB_HIGH, RECESSION_MA3
    out, r = [], r or {}
    w = r.get('weekly') or {}
    if w.get('value') is not None and w['value'] <= 0:
        out.append({'what': f"Weekly economic index {w['value']:.2f} (week ending {w['week_ending']})",
                    'why': 'real-time growth pointing to contraction', 'score': min(100, int(60 + 5 * abs(w['value']))),
                    'source': 'growth'})
    m = ((r.get('activity') or {}).get('ma3') or {})
    if m.get('value') is not None and m['value'] <= RECESSION_MA3:
        out.append({'what': f"Chicago Fed activity 3-month average {m['value']:+.2f} ({m['period']})",
                    'why': 'at the level that has marked recession starts', 'score': 75, 'source': 'growth'})
    p = r.get('recession') or {}
    if p.get('value') is not None and p['value'] >= PROB_HIGH:
        out.append({'what': f"Recession probability {p['value']:.1f}% ({p['period']})", 'why': 'a recession warning',
                    'score': min(100, int(50 + p['value'] / 2)), 'source': 'growth'})
    s = ((r.get('freight') or {}).get('shipments') or {}).get('change_y_y_pct')
    if s is not None and s <= FREIGHT_DOWN:
        out.append({'what': f"Freight shipments {s:+.1f}% on a year ago", 'why': 'a freight recession', 'score': 50,
                    'source': 'growth'})
    return out


def _dollar(r: dict | None) -> list[dict]:
    from lab.macro.dollar import DOLLAR_MOVE, EDGE as D_EDGE, OIL_MOVE
    out, s = [], (r or {}).get('daily') or {}
    b = s.get('broad_dollar') or {}
    if b.get('change_1m_pct') is not None and abs(b['change_1m_pct']) >= DOLLAR_MOVE:
        out.append({'what': f"Broad dollar {b['change_1m_pct']:+.1f}% on the month",
                    'why': 'strengthening fast' if b['change_1m_pct'] > 0 else 'weakening fast',
                    'score': min(100, int(50 + 8 * abs(b['change_1m_pct']))), 'source': 'dollar'})
    for key, name in (('wti', 'WTI crude'), ('brent', 'Brent crude')):
        o = s.get(key) or {}
        if o.get('change_1w_pct') is not None and abs(o['change_1w_pct']) >= OIL_MOVE:
            out.append({'what': f"{name} {o['change_1w_pct']:+.1f}% this week ({o['date']})",
                        'why': 'an oil spike' if o['change_1w_pct'] > 0 else 'an oil collapse',
                        'score': min(100, int(50 + 2 * abs(o['change_1w_pct']))), 'source': 'dollar'})
            break
    edges = [(name, x) for name, x in (('broad dollar', b), ('WTI', s.get('wti') or {}), ('Brent', s.get('brent') or {}))
             if x.get('rank_1y') is not None and (x['rank_1y'] >= D_EDGE or x['rank_1y'] <= 100 - D_EDGE)]
    for hi in (True, False):
        side = [f"{name} {x['value']:.2f}" for name, x in edges if (x['rank_1y'] >= D_EDGE) == hi]
        if side:
            out.append({'what': f"{'Highs' if hi else 'Lows'} of the past year: {', '.join(side)}",
                        'why': f"{'above' if hi else 'below'} {D_EDGE if hi else 100 - D_EDGE}% of their past year's readings",
                        'score': 55, 'source': 'dollar'})
    return out


def flags(rates_read: dict | None = None, liquidity_read: dict | None = None, expectations_read: dict | None = None,
          labor_read: dict | None = None, consumer_read: dict | None = None,
          conditions_read: dict | None = None, industry_read: dict | None = None,
          prints_read: dict | None = None, dollar_read: dict | None = None,
          credit_read: dict | None = None, growth_read: dict | None = None) -> list[dict]:
    """The ``TOP`` most unusual macro readings, highest score first (none on an ordinary day)."""
    out = (_rates(rates_read) + _liquidity(liquidity_read) + _expectations(expectations_read) + _labor(labor_read)
           + _consumer(consumer_read) + _conditions(conditions_read)
           + _industry(industry_read) + _prints(prints_read)
           + _dollar(dollar_read) + _credit(credit_read) + _growth(growth_read))
    return sorted(out, key=lambda f: -f['score'])[:TOP]


def brief_text(fl: list[dict]) -> list[str]:
    """The flags in words, for the brief."""
    return [f"{f['what']}: {f['why']} ({f['source']})" for f in fl]
