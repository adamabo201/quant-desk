# Tests never reach the network: tests/netguard.py refuses non-loopback connects and fails the test that tried.
# Tests never write the real live journal (#55): tests/fsguard.py points LAB_LIVE_DIR at a temporary directory for
# the run (before any lab module reads it) and refuses, and fails the test on, any write under the repo's data/live.
import os

from tests import fsguard, netguard

netguard.install()
fsguard.install()
# A shell with the owner's paper keys exported (the PC's profile does) made tests that build a real Alpaca client reach
# the network (#3109). The run starts without them; a test that needs a key sets its own.
CREDENTIAL_ENV = ('ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET', 'ALPACA_EXPLORE_KEY', 'ALPACA_EXPLORE_SECRET',
                  'ALPACA_DATA_KEY', 'ALPACA_DATA_SECRET', 'DESK_ANALYST_TOKEN')
for _name in CREDENTIAL_ENV:
    os.environ.pop(_name, None)
# The order paths hand fills to a background recorder that reads mainnet mids (lab.marketdata.fills.observe_fill).
# It is off in tests unless a test turns it on (with its reads stubbed).
os.environ['LAB_FILL_RECORD'] = '0'
# lab.data.loaders's source receipts (lab/data/receipts.py) append to <LAB_CACHE>/receipts; tests that do not point the
# cache at a temporary directory must not write there. Off unless a test turns it on.
os.environ['LAB_DATA_RECEIPTS'] = '0'
# terminal/scheduler.py sets LAB_CACHE at import to the production volume (/app/outputs/.../lab-cache) when it is unset;
# a test module that imports the scheduler or service at load then moved every lab cache read after it there, and a
# ccxt venue's market cache write failed (#2380). Pin the run's cache to the lab default first, so that import keeps it.
os.environ.setdefault('LAB_CACHE', str(fsguard.REPO / 'data' / 'cache'))
# The risk job's crisis replays read Alpaca history over the network; the scheduler tests patch only the window's bars.
os.environ['RISK_REPLAYS'] = '0'
# The per-order notional ceiling (lab/trading/live.py ``_ceiling_check``, MAX_ORDER_NOTIONAL_USD) is off for the run: the
# session fixtures build synthetic $50k+ orders on a $100k fake account to test the mechanics around them. Its own
# tests (tests.trading.test_live.OrderCeilingTests) remove the variable and set it explicitly.
os.environ['MAX_ORDER_NOTIONAL_USD'] = 'off'
# The owner's sleeve pauses (lab/trading/live.py ``SLEEVE_PAUSES``) name real sleeves the session fixtures reuse (crypto-trend);
# the run starts with none. Their own tests (tests.trading.test_live_pause) set them explicitly.
from lab.trading import live as _live  # noqa: E402

_live.SLEEVE_PAUSES.clear()
# The gate scores holdouts on returns above the 13-week T-bill (ADR 0027, ``lab.research.registry._tbill`` reads Yahoo ^IRX).
# The run scores against a zero rate, so the synthetic holdout fixtures keep their raw statistics; the excess tests
# (tests.test_excess_gate) patch their own rate.
import pandas as _pd  # noqa: E402

from lab.research import registry as _registry  # noqa: E402

_registry._tbill = lambda: _pd.Series(0.0, index=_pd.date_range('1980-01-01', '2040-12-31', freq='D'))
# Every holdout look needs its research-review reference (``registry.holdout_review``, #2184). The synthetic holdout
# fixtures run with one; the guard's own tests (tests.test_holdout_review) remove it.
os.environ['HOLDOUT_REVIEW'] = '#2184'
