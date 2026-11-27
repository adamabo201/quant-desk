"""Every repository path a lab module opens, in one place (repository reorganization C0c, #2231).

A module imports its directory or file from here instead of walking up from its own ``__file__``, so moving a module
into a package changes no path. Each value is written as the repository-relative text (``'lab/calendars/release_calendar.json'``)
that ``ops/repo_move.py`` rewrites when a phase moves the file or directory it names. Paths only: nothing here reads
the environment (``LAB_LIVE_DIR``, ``LAB_CACHE`` stay with the module that reads them, at the moment it reads them).
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent  # the checkout root (/app in the image)
LAB = REPO / 'lab'

EXPERIMENTS = REPO / 'lab/experiments'        # pre-registrations, one toml per strategy
RESULTS = REPO / 'lab/results'                # leaderboard, trials, study results
FORECASTS = REPO / 'lab/forecasts'            # forecasts.json and the forecaster playbook
EXPLORE = REPO / 'lab/explore'                # the explore tier's protocol and rosters
STUDIES = REPO / 'lab/research/studies'                # research studies and the files they ship with
DATA_SNAPSHOTS = REPO / 'lab/data/snapshots'  # committed source snapshots (fred, cftc, coinmetrics, ...)
MIGRATIONS = REPO / 'lab/core/migrations'     # the desk database's numbered SQL migrations
RATINGS = REPO / 'lab/ratings'                # the rated universe (universe.csv) and the ratings code (#2478)
RELEASE_CALENDAR = REPO / 'lab/calendars/release_calendar.json'  # official release dates (fed, calendars, event schedule)
SHADOW_RULES = REPO / 'lab/quant/shadow_rules.toml'  # the options shadow book's pre-registered rules (lab/quant/shadow.py)
SPENT_WINDOWS_BASELINE = REPO / 'lab/research/spent_windows_baseline.txt'  # tomls the spent-window rule leaves alone (ADR 0040)
WAREHOUSE_VIEWS = REPO / 'lab/warehouse/views'  # the research warehouse's saved SQL views (ADR 0039)

DATA_LIVE = REPO / 'data/live'                # default LAB_LIVE_DIR: the bot's state on a checkout
DATA_PROD = REPO / 'data/prod'                # restored production backups the warehouse reads (ADR 0039)
WAREHOUSE = REPO / 'data/warehouse.duckdb'    # the research warehouse (ADR 0039), rebuilt by python -m lab.warehouse build
