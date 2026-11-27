"""Does the IBS signal survive being computed 30 minutes before the close?

Live trading must submit market-on-close orders before 15:50 ET, so the signal
is computed from the partial day. Using ~2 years of Yahoo hourly bars, rebuild
each day's bar as of 15:30 ET, generate IBS signals from it, fill at the
official close, and compare with the final-close backtest over the same days.

    python -m lab.research.studies.ibs_timing
"""
import json
import urllib.request

import pandas as pd

from lab.research import backtest, metrics
from lab.data import loaders as data
from lab.strategies.library import ibs_reversion

SYMBOLS = ['SPY', 'QQQ', 'IWM', 'DIA']
PARAMS = {'entry': 0.1, 'exit': 0.7, 'max_hold': 3, 'trend_window': 0}


def partial_bars(symbol: str) -> pd.DataFrame:
    url = f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=730d&interval=60m'
    with urllib.request.urlopen(urllib.request.Request(url, headers=data.UA), timeout=30) as r:
        res = json.load(r)['chart']['result'][0]
    q = res['indicators']['quote'][0]
    df = pd.DataFrame({k: q[k] for k in ('open', 'high', 'low', 'close')},
                      index=pd.to_datetime(res['timestamp'], unit='s', utc=True).tz_convert('America/New_York'))
    df = df.dropna()
    df = df[df.index.time < pd.Timestamp('15:30').time()]  # drop the bar that contains the close
    day = df.index.normalize().tz_localize(None)
    return df.groupby(day).agg(open=('open', 'first'), high=('high', 'max'), low=('low', 'min'), close=('close', 'last'))


def main():
    daily = data.panel(SYMBOLS)
    early = {s: partial_bars(s) for s in SYMBOLS}
    days = sorted(set.intersection(*(set(v.index) for v in early.values())))
    start, end = days[0], days[-1]
    final = {k: v.loc[start:end] for k, v in daily.items()}
    at_1530 = {f: pd.DataFrame({s: early[s][f] for s in SYMBOLS}).reindex(final['close'].index) for f in ('open', 'high', 'low', 'close')}

    sig_final = ibs_reversion(final, **PARAMS)
    sig_early = ibs_reversion(at_1530, **PARAMS)
    out = {'window': [str(start.date()), str(end.date())], 'days': len(final['close'])}
    for label, sig in (('final_close_signal', sig_final), ('signal_at_1530', sig_early)):
        r = backtest.run(final, sig, 'close', 5.0).net  # stressed costs, fills at the official close
        out[label] = {k: metrics.summary(r)[k] for k in ('cagr', 'sharpe', 'max_dd', 't_stat')}
    held_f, held_e = sig_final > 0, sig_early > 0
    out['position_agreement'] = float((held_f == held_e).to_numpy().mean())
    out['entries_final'] = int((held_f & ~held_f.shift(1, fill_value=False)).to_numpy().sum())
    out['entries_1530'] = int((held_e & ~held_e.shift(1, fill_value=False)).to_numpy().sum())
    print(json.dumps(out, indent=1))
    (data.ROOT / 'lab' / 'results' / 'ibs_timing.json').write_text(json.dumps(out, indent=1) + '\n')


if __name__ == '__main__':
    main()
