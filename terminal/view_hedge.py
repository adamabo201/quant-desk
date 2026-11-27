"""The hedge as the pages show it: which coin a Kalshi bet or a demo perp stands for, the configured perps venue, the
hedge's view of its bets, legs and plan, and amounts and stamps as text: moved out of terminal/service.py (the split
plan, #2491). terminal/service.py binds every name here back. A leaf: it never imports service, and reads no clock
(compose_now, which does, is in view_now.py)."""

from view_common import _when
from view_day import _ny
from view_desk import _f
import re
import scheduler


# Kalshi crypto series -> coin, and the demo perps that hedge them (coins per contract). Contract sizes implied by the
# hedge job's own trades win over these fallbacks.
BET_COIN = {'KXBTCD': 'BTC', 'KXBTC': 'BTC', 'KXETHD': 'ETH', 'KXETH': 'ETH'}


PERP_COIN = {'KXBTCPERP1': ('BTC', 0.0001), 'KXETHPERP1': ('ETH', 0.001)}


PRODUCT_COIN = {'BTC-USD': 'BTC', 'ETH-USD': 'ETH'}


HEDGE_IDLE = ('off', 'not_configured', 'refused')  # hedge job statuses under which no hedge runs (hedge_view)


def bet_coin(ticker):
    return BET_COIN.get(str(ticker or '').split('-')[0])


def _perp_coin(ticker):
    """'KXSOLPERP1' -> 'SOL' (any coin perpetual, not only the hedged BTC/ETH)."""
    if ticker in PERP_COIN:
        return PERP_COIN[ticker][0]
    t = str(ticker or '')
    return t[2:t.index('PERP')] if t.startswith('KX') and 'PERP' in t else None


def hedge_view(raw, kalshi, at=None, error=None):
    """Kalshi crypto bets and perps per coin: bet exposure in coins (the hedge job's model delta), the trend sleeves'
    coins carried on perps (the mirror), perp coins, net of bets + perps - mirror, and both legs' P&L. Perps: the
    demo perps venue's positions (the hedge job's ``account``) plus leftover Kalshi demo perps until flat.
    ``venue``: ``okx_demo``, or ``bybit_demo`` under ``PERPS_VENUE=bybit``. Degrades to what is known.

    ``raw``/``at``/``error``: the hedge job's value, stamp and error. A failed hedge run: ``{state: 'unknown',
    failed_source: 'hedge', error, failed_at, at: null, coins: [], trades: []}``, no figure from the old value. A
    failed Kalshi read: ``state: 'unknown'``, ``failed_source: 'kalshi'``, ``failed_at``, and every coin row
    ``state: 'unknown'`` with ``bets: []`` and ``bet_coins``, ``net_coins``, ``bets_pnl``, ``pnl`` null."""
    from lab.trading import perps as perps_mod
    if error:  # a failed run keeps the last good value in JOBS; never show it as now
        return {'status': 'error', 'venue': perps_base()['venue'], 'at': None, 'state': 'unknown', 'failed_source': 'hedge',
                'error': re.sub(r'\s+', ' ', str(error))[:120], 'failed_at': at, 'coins': [], 'trades': [], 'limits': perps_mod.limits()}
    raw = raw if isinstance(raw, dict) else {}
    kalshi = kalshi if isinstance(kalshi, dict) else {}
    kalshi_failed = bool(kalshi.get('error'))
    perps = kalshi.get('perps') if isinstance(kalshi.get('perps'), dict) else {}
    okx = raw.get('account') if isinstance(raw.get('account'), dict) else {}
    sizes = {t: s for t, (_, s) in PERP_COIN.items()}
    for t in raw.get('trades') or []:  # a Kalshi trade's target implies the contract size: exposure = -target * size
        # target contracts = (mirror coins - exposure coins) / size
        if (isinstance(t, dict) and t.get('venue') in (None, 'kalshi_demo_perps') and _f(t.get('target'))
                and (_f(t.get('exposure_coins')) or _f(t.get('mirror_coins')))):
            sizes[t['ticker']] = abs(((_f(t.get('mirror_coins')) or 0.0) - (_f(t.get('exposure_coins')) or 0.0)) / t['target'])
    coin_of = lambda k: PRODUCT_COIN.get(k, str(k).split('-')[0])
    exposure = {coin_of(k): v for k, v in (raw.get('exposure') or {}).items() if _f(v) is not None}
    # The hedge job did not run a hedge (KALSHI_HEDGE=0, or no usable perps venue): a coin with bets is unhedged, not
    # "hedged (exposure unknown)".
    idle = raw.get('status') in HEDGE_IDLE
    mirror = {coin_of(k): v for k, v in (raw.get('mirror') or {}).items() if _f(v) is not None}
    blank = lambda c: {'coin': c, 'bets': [], 'bets_pnl': 0.0, 'perps': [], 'perp_contracts': 0.0, 'perp_pnl': 0.0,
                       'perp_coins': 0.0, 'kalshi_contracts': 0.0}
    coins = {}
    for p in kalshi.get('positions') or []:
        c = bet_coin(p.get('ticker'))
        if c:
            g = coins.setdefault(c, blank(c))
            g['bets'].append(p.get('ticker'))
            g['bets_pnl'] += _f(p.get('pnl')) or 0.0
    for p in okx.get('positions') or []:
        c = p.get('coin') if isinstance(p, dict) else None
        if c:
            g = coins.setdefault(c, blank(c))
            signed = (_f(p.get('contracts')) or 0.0) * (-1 if str(p.get('side')).upper() == 'SHORT' else 1)
            g['perps'].append(p.get('ticker'))
            g['perp_contracts'] += signed
            g['perp_coins'] += _f(p.get('coins')) or 0.0
            g['perp_pnl'] += _f(p.get('pnl')) or 0.0
            g['perp_ticker'] = p.get('ticker')
    for p in perps.get('positions') or []:
        c = _perp_coin(p.get('ticker'))
        if c:
            g = coins.setdefault(c, blank(c))
            signed = (_f(p.get('contracts')) or 0.0) * (-1 if str(p.get('side')).upper() == 'SHORT' else 1)
            g['perps'].append(p.get('ticker'))
            g['kalshi_contracts'] += signed
            g['perp_coins'] += signed * sizes.get(p.get('ticker'), 0.0)
            g['perp_pnl'] += _f(p.get('pnl')) or 0.0
            g.setdefault('kalshi_ticker', p.get('ticker'))
    for c in list(exposure) + list(mirror):
        coins.setdefault(c, blank(c))
    out = []
    for c, g in sorted(coins.items()):
        on_okx = bool(g.get('perp_ticker'))
        spec = next((v for v in perps_venues().values() if v['venue'] == raw.get('venue')), None)
        default = spec['ticker'].format(coin=c) if spec else next((t for t, (coin, _) in PERP_COIN.items() if coin == c), f'KX{c}PERP1')
        ticker = g.get('perp_ticker') or g.get('kalshi_ticker') or default
        contracts = g['perp_contracts'] if on_okx or not g['kalshi_contracts'] else g['kalshi_contracts']
        perp_coins = g['perp_coins']
        bet, own = exposure.get(c), mirror.get(c, 0.0)
        net = bet + perp_coins - own if bet is not None else None
        if own and not g['bets']:
            state = 'strategy position' if g['perps'] else 'strategy order working'
        elif not g['bets'] and g['perps']:
            state = 'unwinding'  # perps left after the bets settled (or stopped being hedged near settlement)
        elif g['bets'] and not g['perps']:
            state = 'unhedged'
        elif idle:
            state = f"unhedged (hedge {raw.get('status')})"
        elif bet is None:
            state = 'hedged (exposure unknown)'
        else:
            state = 'hedged' if abs(net) <= max(0.1 * abs(bet), 1e-9) else 'partly hedged'
        row = {'coin': c, 'bets': g['bets'], 'bet_coins': bet, 'strategy_coins': own, 'perp_ticker': ticker,
               'perp_contracts': round(contracts, 4), 'perp_coins': perp_coins, 'net_coins': net, 'bets_pnl': round(g['bets_pnl'], 4),
               'perp_pnl': round(g['perp_pnl'], 4), 'pnl': round(g['bets_pnl'] + g['perp_pnl'], 4), 'state': state}
        if g['kalshi_contracts']:  # left on the retired Kalshi demo perps (P&L: demo, not evidence)
            row['kalshi_perp_contracts'] = round(g['kalshi_contracts'], 4)
        if kalshi_failed:  # the bets are unknown, so neither the exposure nor the hedge state is known
            row |= {'bets': [], 'bet_coins': None, 'net_coins': None, 'bets_pnl': None, 'pnl': None, 'state': 'unknown'}
        out.append(row)
    return {'status': raw.get('status'), 'venue': raw.get('venue'), 'at': at, 'coins': out,
            'trades': [t for t in raw.get('trades') or [] if isinstance(t, dict)][:6], 'limits': perps_mod.limits(),
            **({'state': 'unknown', 'failed_source': 'kalshi', 'error': kalshi['error'], 'failed_at': kalshi.get('failed_at')}
               if kalshi_failed else {})}


def hedge_plan_input(value, at=None, error=None):
    """The hedge job's value for ``regime.bot_plan``, or after a failed run the unknown hedge (``hedge_view``'s
    failed shape: ``status: 'error'``, ``state: 'unknown'``, ``venue``, ``error``, ``failed_at``), never the last
    good exposure."""
    return hedge_view(None, None, at, error) if error else value


def _money(v, signed=True):
    if v is None:
        return 'n/a'
    s = f"${abs(v):,.0f}" if abs(v) >= 100 else f"${abs(v):,.2f}"
    return (('+' if v > 0 else '−' if v < 0 else '') if signed else ('−' if v < 0 else '')) + s


def _coins(v):
    return 'n/a' if v is None else f"{'+' if v > 0 else '−' if v < 0 else ''}{abs(v):.4f}".rstrip('0').rstrip('.')


def _short(symbol):
    s = str(symbol or '').replace('/', '')
    return s[:-3] if s.endswith('USD') and len(s) > 3 else s


def _et(stamp, with_day=False, now=None):
    t = _when(stamp) if stamp else None
    if not t or not t.tzinfo:
        return ''
    local = t.astimezone(_ny())
    clock = f"{local.hour % 12 or 12}{':%02d' % local.minute if local.minute else ''}{'am' if local.hour < 12 else 'pm'} ET"
    if with_day and now and local.date() != now.astimezone(_ny()).date():
        clock = f"{local.strftime('%a')} {clock}"
    return clock


def perps_venues():
    from lab.trading import perps as perps_mod
    return perps_mod.VENUES


def perps_base():
    """``{venue, env}`` of the configured demo perps venue (``scheduler.perps_venue``; default okx -> okx_demo)."""
    from lab.trading import perps as perps_mod
    return {'venue': perps_mod.label(scheduler.perps_venue()), 'env': 'demo'}
