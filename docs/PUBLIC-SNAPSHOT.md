# About this public snapshot
> Purpose: what this public copy leaves out, what it changes, and which tests fail because of it.
> Type: reference · Owner: devops-engineer · Audience: readers of the public copy · Last reviewed: 2026-11-27

This repository is a one-commit copy of a private project, taken on 2026-11-27. It is here to be read, not run as
it stands: some things were taken out before it was published, and some tests fail because of that. This page says
what was removed, why, and which tests fail.

The code, the research method, the experiments, the results and the documentation are as they were. Nothing was
rewritten to hide a result.

## What was removed, and why

| Removed | Why |
|---|---|
| `lab/data/snapshots/` (FRED, CFTC, Coin Metrics, Coinbase, alternative.me, FOMC dates, Treasury auctions) and eight raw series files in `lab/results/` | Recorded copies of other organisations' data. Their redistribution terms were not checked. |
| Recorded replies from the owner's own paper and demo accounts: about twenty files under `tests/fixtures/`, one under `terminal/static/fixtures/`, one under `ops/tests/fixtures/alerts/` (positions, orders, fills, balances, account history, the activity log, the desk's own posts about its positions) | Private, even on paper. |
| News-headline fixtures (`tests/fixtures/news_mna_*.csv`, `ratings/street_headlines.json`, `alpaca/news_nvda_*.json`) | Other publishers' editorial text. |
| Two bulk vendor files (`tests/fixtures/ratings/nasdaq_screener_*.json`, `spy_holdings_*.xlsx`) | Raw vendor downloads. |
| The real terraform variable files (`terraform/production.tfvars`, `envs/prod/prod.tfvars`, `global/global.tfvars`) | They name the real cloud project. `terraform/terraform.tfvars.example` stays. |
| `docs/decisions/LEDGER.md` | The owner's decisions in his own words. The ADRs in `docs/decisions/` stay. |
| `.claude/STATE.md`, `.claude/plans/`, `.gitleaksignore` | Working state, working plans, and a list of fingerprints of past scanner findings. |
| Google Cloud product icons in the architecture diagram (`ops/diagrams/icons.json`) | Google's icon pack is not under an open-source licence. Those services are now drawn as plain lettered tiles; the Simple Icons marks (CC0) stay. |
| Release notes and the changelog, the roadmap, the runbooks (`docs/operations/`), the process pages (`docs/process/`), cost reviews, dated reviews and research notes, cost and live-trading strategy pages, the session logs in the wiki, the lessons log, the code-owners and Dependabot files | Internal working records of a production that no longer exists; they describe how one team ran one deployment, not how the code works. Rule files, role prompts and code comments still name some of these paths, and links to them were turned into plain text. |
| The git history, issues and pull requests | Only this snapshot is published. Links to issue and PR numbers point at a private repository. |

## What was changed

- **Identifiers became placeholders**: the cloud project id and number, the production domain (`example.com`), the
  GitHub accounts (`example-owner`, `example-user`), e-mail addresses, home-directory paths, and the ids of a budget,
  alert policies, notification channels, an uptime check and a dashboard.
- **Names**: the owner's first name became "the owner" and the product's name became "Quant Desk", in code, tests
  and documents alike. The suites gave the same results before and after this change.
- **Logo**: the terminal's logo and favicon were redrawn as a neutral mark.
- **Where the owner lives**: prose about his residence, local law and tax now says "the owner's country" or "the
  owner's home jurisdiction", and three links that named it were left out. The terminal still shows times in its
  original display timezone, because changing that would change behaviour.
- **Status fixtures**: the build id and job timings in `ops/tests/fixtures/alerts/` are synthetic.
- **Added**: `LICENSE` (MIT), `THIRD-PARTY-NOTICES.md` and this page.

## Tests that fail in this snapshot

Measured on 2026-11-27 with Python 3.12 on Linux. Nothing below was fixed, skipped or deleted.

| Suite | Command | Result |
|---|---|---|
| Lab | `python -m tests.parallel --workers 4` | Stops with a `FileNotFoundError` and prints no totals: 29 test modules read a removed file while they are imported, and the runner does not survive that. Run one module at a time, 420 modules: 364 clean, 56 not (29 of them cannot be imported); 6,328 tests ran, 11 failures, 79 errors, 3 skipped. |
| Service | `python -m unittest tests.terminal.test_service tests.terminal.test_replay -q` | 343 tests: 333 pass, 1 failure, 9 errors. |
| Ops | `python -m tests.parallel --start ops --workers 4` | 60 modules, 1,242 tests: 8 failures, 41 errors, 1 skipped. 11 modules are not clean. |
| UI | `node --test terminal/static/*-test.mjs` | 1,185 tests: 1,183 pass, 1 fails, 1 skipped. |

Every failing test file, by cause. "Lab" modules are under `tests/`, "ops" under `ops/tests/`.

### 1. Private account recordings removed (33 lab files, 1 ops, 1 UI, and 9 tests of the service suite)

| Test files | What the removed file was for | To pass again |
|---|---|---|
| `trading/test_perps*.py` (11 files), `test_fill_record.py`, `test_fill_units.py` | `venues/okx_demo_perps.json`: real replies from the OKX demo account beside documented shapes, so the perps code was tested against what the venue really sends | Record the same read-only calls on your own OKX demo account, or rewrite the fixture from the OKX v5 documentation |
| `desk/test_alphas_held_planned.py`, `desk/test_alphas_live_risk.py`, `test_decision_fields.py`, `test_served_once.py`, `desk/test_book_classes.py`, `desk/test_book_reference_only.py`, `desk/test_risk.py`, `test_service_after_hours.py`, `test_service_desk_facts.py`, `test_service_position_risk.py`, `test_cash_parts_3009.py` | Captures of the desk's own `/api/desk` reply on given days (positions, sleeves, orders, fills). Each one reproduced a display or accounting bug found in review, so the fix was tested on the real numbers | Capture `/api/desk` from your own running desk and trim it the same way |
| `desk/test_agreement.py`, `desk/test_alphas_signal_truth.py`, `test_scheduler_warm_restart.py`, `test_scheduler_overnight.py`, `test_netguard.py` | A recorded plan of the day (target shares and order ids) | Record a plan from your own desk (`/api/detail?kind=plan`) |
| `core/test_notifications.py` | Two recorded states of positions and orders, used to prove an alert fires once and only once | As above |
| `core/test_activity_noise.py`; ops `test_alerts.py` | A recorded activity log, used to tune which rows are noise and which alerts fire | Record the activity list from your own desk |
| `accounting/test_cashflow.py` | An Alpaca portfolio-history reply with a cash flow in it, used to tell deposits from profit | Record `GET /v2/account/portfolio/history` on your own paper account |
| `analyst/test_analyst.py` (one test) | Two recorded posts by the desk's analyst about open ideas | Record your own |
| Service suite, `tests/terminal/test_service.py`: 9 tests | Alpaca portfolio history, two `/api/desk` captures and the OKX file above | As above |
| UI, `terminal/static/markets-adds-up-test.mjs` | `fills_spy.json`, the times and sides of the account's own SPY fills, drawn as chart markers | Any list of fills in the same shape |

### 2. Recorded market data removed (15 lab files)

| Test files | What the removed file was for | To pass again |
|---|---|---|
| `test_credit_filter.py`, `test_curve_duration.py`, `test_curve_sectors.py`, `test_gold_real_rate.py`, `test_oil_shock.py`, `test_us_m2.py`, `test_fx_carry.py` | FRED series frozen in `lab/data/snapshots/fred/`, so a backtest reads the same history every time and works offline. Without the file the loader tries the network, which the tests forbid | Download each series from FRED (`lab.data.loaders.fred` names the URL) into `lab/data/snapshots/fred/<id>.csv` |
| `test_hash_ribbons.py`, `test_mvrv_valuation.py`, `test_onchain_flows.py` | Coin Metrics community series | Re-download from the Coin Metrics community API (the paths are constants in `lab/strategies/ls.py`) |
| `test_coinbase_premium.py`, `test_fear_greed_exit.py`, `test_fomc_cycle.py`, `test_auction_cycle.py` | Coinbase daily bars, the alternative.me index, FOMC announcement dates, Treasury auction results | Re-download from the source each loader names |
| `test_paths.py` | Checks that every directory named in `lab/paths.py` exists | Recreate `lab/data/snapshots/` |

### 3. Headline and bulk vendor files removed (5 lab files)

| Test files | What the removed file was for | To pass again |
|---|---|---|
| `test_news_mna_qa.py`, `test_timing_news.py` | Hand-labelled real headlines, the test set of the merger-news classifier | Label your own headlines in the same columns |
| `ratings/test_street.py`, `test_news_gap.py` | Real analyst-action and company headlines, to test the parsers on real wording | Write or record your own |
| `ratings/test_universe.py` | The Nasdaq screener and the SPY holdings file that `lab/ratings/universe.csv` is built from | `python -m lab.ratings.universe --refresh` downloads both |

### 4. The decisions ledger and the state file removed (1 lab file, 4 ops, and 1 test of the service suite)

| Test files | What the removed file was for | To pass again |
|---|---|---|
| `research/test_what_trades.py`; ops `test_ledger_fields.py`, `test_jobs.py` (one test), `test_wiki.py` (one test); service suite, one test | `docs/decisions/LEDGER.md`: the tests check that every dated owner decision has its fields and that what trades matches what was decided | Needs the private ledger, or a ledger of your own in the same format |
| ops `test_always_loaded.py`, `test_wiki.py` | `.claude/STATE.md`: the tests keep the always-loaded context small and every wiki link alive | Write your own `.claude/STATE.md` |

### 5. The real terraform variables removed (1 lab file, 5 ops)

| Test files | What the removed file was for | To pass again |
|---|---|---|
| `test_market_data_keys.py`; ops `test_prod_switches.py`, `test_prod_zone.py`, `test_tf_guard.py` (one test), `test_infra_approval.py`, `test_paths_exist.py` | The tests read the committed production settings to prove the safety switches, the zone and the secret names are what the code expects, and that every path a document names exists | Copy `terraform/terraform.tfvars.example` to the three removed names and fill in your own project. `test_paths_exist.py` also lists the other removed paths |

### 6. Needs the original git history (1 ops file)

| Test files | What it checks | To pass again |
|---|---|---|
| ops `test_review_records.py` (one test) | Every deploy-review record names a commit that exists in the repository | Needs the original history; this snapshot has one commit |

### 7. A pinned file changed by a placeholder (1 lab file)

| Test files | What it checks | To pass again |
|---|---|---|
| `test_research_decisions.py` (one test) | `lab/research/decisions/shortfall-feasibility-v1.json` is pinned by hash. Replacing the GitHub account name inside it changed the bytes | Re-pin the file |

### 8. Documents removed in the final trim (not measured)

The suites were measured before the internal documents above were removed. Tests that check a named document exists or is served will also fail: the documentation-standard and path checks in the ops suite, the wiki and release-notes tests of the service and UI suites, and the changelog tests. They need those documents back, or their expectations trimmed to this snapshot.

## Fixtures that stayed

Small samples of public market data that the tests read stay under `tests/fixtures/` and `terminal/static/fixtures/`:
bars, quotes, order books, listings and calendars from Alpaca, Cboe, Coinalyze, Deribit, Nasdaq, Yahoo, Kalshi,
Polymarket, CoinGecko, OKX, Binance, Bybit, FINRA, the SEC, the CFTC, FRED and the US Treasury. They remain subject to
their sources' terms. Account-shaped fixtures that stayed are hand-written or follow the vendors' documentation, and
say so in their first line.
