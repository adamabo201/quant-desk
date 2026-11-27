"""Option-strategy indices: hold one of CBOE's rules-based S&P 500 option-strategy indices and charge the
cost of running it with listed SPY options (experiment ``options-strategy-indices``).

Registered into the shared STRATEGIES table (``lab.strategies.library`` imports this module). The position is decided
once: 1.0x the chosen index from the first day it and ^VIX both have a close, held as next-open legs on
close-only index data (open = close), so there is no signal and nothing to look ahead with. What the module adds
is the execution cost the index itself never pays. CBOE prices its options at mid quotes or a VWAP and settles
them in cash; a SPY version crosses the bid/ask on every leg. On each monthly expiration
(``lab.strategies.library.monthly_expirations``) the strategy charges, as extra turnover on the held weight
(``Legs.roll``), the option premium it trades:

    premium turnover = transactions x sum_legs |qty| x premium_leg / account value     (fraction of notional)

with each premium from Black-Scholes (r = q = 0) at the leg's strike rule, one month to expiry, and the
**previous close's** VIX as the volatility of every leg (known before the roll). ``transactions`` = 2: every
option is opened and closed again before expiry (which also avoids early assignment before SPY's ex-dividend
day and physical settlement), a conservative count, since an option that expires worthless costs nothing to
close.

Units. One roll unit is option premium worth ``PREMIUM_UNIT`` = 1% of the position's notional, so the registry's
cost of ``c`` bp per unit of turnover charges exactly ``c``% of every premium traded (5 bp/unit = 5% of
premium per transaction) and ``c`` bp of notional on the index position's own entry and exit.

Per-index legs (CBOE methodologies, monthly third-Friday rolls; account value in units of the S&P 500 level):
* ``cboe:BXMD`` 30-delta buy-write: long the index, short one 1-month call with delta 0.30.
* ``cboe:PPUT`` 5% put protection: long the index, long one 1-month put struck at 95% of the index.
* ``cboe:CNDR`` iron condor: short the 0.20-delta put and call, long the 0.05-delta put and call, and a T-bill
  account of 10 x the wider wing (CBOE sizes it so the condor's maximum loss is about 10% of the account).

VIX approximates every leg's implied volatility: it overstates out-of-the-money call volatility and understates
out-of-the-money put volatility (skew), so OTM put premiums (PPUT, the condor's put legs) are understated. The
stressed cost (5% of premium, against a typical 0.3-2.5% half-spread on liquid SPY monthlies) is meant to cover
that; the results remain an upper bound on what real fills would earn.
"""
from __future__ import annotations

import math
from statistics import NormalDist

import pandas as pd

from lab.research.backtest import Legs, to_legs
from lab.strategies.library import monthly_expirations, strategy

N = NormalDist()
PREMIUM_UNIT = 0.01   # one roll unit = premium worth 1% of notional, so c bp/unit = c% of premium
TRANSACTIONS = 2      # open and close every option once per cycle
MONTH = 1 / 12        # years to the next monthly expiration

# Each leg: (kind, strike rule, rule value, quantity per index unit). A 'delta' rule takes the call delta or the
# absolute put delta; a 'moneyness' rule takes strike / spot. ``equity``: index units of the S&P 500 held;
# ``collateral``: the T-bill account as a multiple of the widest wing (strike distance between a short leg and
# its protective long leg).
OVERLAYS = {
    'cboe:BXMD': {'equity': 1.0, 'collateral': 0.0,
                  'legs': (('call', 'delta', 0.30, -1),)},
    'cboe:PPUT': {'equity': 1.0, 'collateral': 0.0,
                  'legs': (('put', 'moneyness', 0.95, 1),)},
    'cboe:CNDR': {'equity': 0.0, 'collateral': 10.0,
                  'legs': (('put', 'delta', 0.20, -1), ('call', 'delta', 0.20, -1),
                           ('put', 'delta', 0.05, 1), ('call', 'delta', 0.05, 1))},
}


def bs_premium(kind: str, k: float, sigma: float, t: float) -> float:
    """Black-Scholes price of a European ``kind`` ('call'/'put') struck at ``k`` x spot, as a fraction of spot,
    with zero rates and dividends (the size of a premium for a cost estimate, not a valuation)."""
    if sigma <= 0 or t <= 0:
        return max(1 - k, 0.0) if kind == 'call' else max(k - 1, 0.0)
    v = sigma * math.sqrt(t)
    d1 = (-math.log(k) + v * v / 2) / v
    d2 = d1 - v
    if kind == 'call':
        return N.cdf(d1) - k * N.cdf(d2)
    if kind == 'put':
        return k * N.cdf(-d2) - N.cdf(-d1)
    raise ValueError(f'unknown option kind {kind!r}')


def strike_for_delta(kind: str, delta: float, sigma: float, t: float) -> float:
    """Strike / spot of the ``kind`` option whose Black-Scholes delta is ``delta`` (a call's delta, or the
    absolute value of a put's), zero rates and dividends."""
    if not 0 < delta < 1:
        raise ValueError('delta must be in (0, 1)')
    v = sigma * math.sqrt(t)
    d1 = N.inv_cdf(delta) if kind == 'call' else N.inv_cdf(1 - delta)
    return math.exp(-d1 * v + v * v / 2)


def leg_strike(kind: str, rule: str, value: float, sigma: float, t: float) -> float:
    if rule == 'delta':
        return strike_for_delta(kind, value, sigma, t)
    if rule == 'moneyness':
        return float(value)
    raise ValueError(f'unknown strike rule {rule!r}')


def premium_turnover(index: str, sigma: float, t: float = MONTH, transactions: int = TRANSACTIONS) -> float:
    """Option premium traded at one roll, as a fraction of the position's value: ``transactions`` x the sum of
    each leg's |quantity| x premium, over the account value (index units held + T-bill collateral + the options'
    own signed value), all in units of the S&P 500 level."""
    spec = OVERLAYS[index]
    strikes, premiums = [], []
    for kind, rule, value, qty in spec['legs']:
        k = leg_strike(kind, rule, value, sigma, t)
        strikes.append((kind, k, qty))
        premiums.append((qty, bs_premium(kind, k, sigma, t)))
    wing = 0.0
    if spec['collateral']:
        for kind in ('put', 'call'):
            short = [k for kd, k, q in strikes if kd == kind and q < 0]
            long_ = [k for kd, k, q in strikes if kd == kind and q > 0]
            if short and long_:
                wing = max(wing, abs(short[0] - long_[0]))
    value = spec['equity'] + spec['collateral'] * wing + sum(q * p for q, p in premiums)
    if value <= 0:
        raise ValueError(f'{index}: non-positive account value at sigma {sigma}')
    return transactions * sum(abs(q) * p for q, p in premiums) / value


def roll_units(index: str, sigma: float, t: float = MONTH, transactions: int = TRANSACTIONS) -> float:
    """Turnover units charged at one roll: premium turnover in units of ``PREMIUM_UNIT`` of notional."""
    return premium_turnover(index, sigma, t, transactions) / PREMIUM_UNIT


@strategy('option_index_hold', execution='legs')
def option_index_hold(p, index='cboe:BXMD', vix='^VIX', transactions=TRANSACTIONS):
    """Option-strategy index held 1.0x (Whaley 2002; Israelov & Nielsen 2015; CBOE strategy benchmarks): the
    weight is decided once, from the first close on which both the index and ``vix`` exist, and held as
    next-open legs. Each monthly expiration charges ``roll_units`` of the prior close's VIX on the held weight
    (``Legs.roll``), so the cost rate in bp per unit equals the percent of premium paid per transaction."""
    if index not in OVERLAYS:
        raise ValueError(f'no option legs defined for {index!r}; known: {sorted(OVERLAYS)}')
    close = p['close']
    sigma = close[vix].ffill() / 100
    held = (close[index].notna() & sigma.notna()).astype(float)
    legs = to_legs(pd.DataFrame({index: held}, index=close.index), 'next_open')
    prior = sigma.shift(1)  # the close before the roll day: known when the roll is traded
    units = pd.Series(0.0, index=close.index)
    for day in monthly_expirations(close.index):
        if pd.notna(prior.get(day)):
            units[day] = roll_units(index, float(prior[day]), MONTH, transactions)
    return Legs(legs.overnight, legs.intraday, roll=legs.intraday.mul(units, axis=0))
