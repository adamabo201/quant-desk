---
name: add-market-source
description: Add a market-data source, venue feed or external API to the desk behind the existing adapter and receipt layers, free sources first, with recorded fixtures and tests and no new secret in the repo. Use for any new data provider, venue data plane, odds or news feed, or alternative-data source. Not for repairing an existing stale source, venue order execution (backend-engineer) or research data downloads (ops/pc/research_local.sh on the PC).
---
Reads: `docs/architecture/venues.md`, `lab/marketdata/__init__.py`, the provider's API documentation.
Writes: the loader, adapter or scanner module with its fixture and tests; rows in `docs/operations/production-config.md`, `docs/strategy/costs.md` and `docs/architecture/venues.md`; a draft PR.

Free before paid (AGENTS.md: a paid feed only after a free-data study shows an edge and the owner approves).
Owner: backend-engineer. Every source gets a tier in the issue: 1 official, exchange or filing; 2 professional wire
or established vendor; 3 labelled signal only (`docs/process/work-as-code.md` "The bar"). Routines and models read tier
1 and 2; prefer the primary source over a re-publisher of it.
Read `docs/architecture/venues.md` and `lab/marketdata/__init__.py` first: most sources already have a place.

1. **Where it goes.** Prices and bars → `lab/data/loaders.py` with a receipt in `lab/data/receipts.py` (provider, page
   hashes, cache age, adjustments). Live venue data → `lab/marketdata/` (read-only, keyless where possible). Orders
   or account reads → a venue adapter under `lab/venues/` (client ids, fills, fee model, instrument metadata),
   paper/demo/testnet only. News, odds, sentiment → `lab/desk/intel.py` or the scanner that consumes it.
2. **Contract.** Write the fields the desk will read, their units and timestamps, the provider's rate limit and the
   cache policy, in the issue before code. Every value carries its own `as_of`; a response arriving now does not
   make an old quote fresh (docs/product/ui-spec.md).
3. **Keys.** The env var *name* goes in the reading module's docstring, its row in `docs/operations/production-config.md`
   "Who reads what" and `docs/strategy/costs.md`; production reads it once the name is in `prod_secret_env`
   (`terraform/production.tfvars`) and the owner has put the value in GCP Secret Manager. Unset key = feature off, never a crash. Nothing in the repo, `.env` or a fixture.
4. **Fixtures and tests.** Record one real response as a fixture (secrets scrubbed) and test parsing, the receipt,
   the unset-key path, and the stale/failed path (a failed request is never an empty list). The network guard
   (`tests/netguard.py`) must stay green: tests never call the provider.
5. **Rate limit and cost.** A cache with a stated TTL, a daily request budget where the plan is metered, and a
   row in `docs/strategy/costs.md` with the monthly figure and the switch that turns it off.
6. **Wire it in** behind a switch, off by default on staging (`STAGING=1` never trades) and with its job in
   `terminal/scheduler.py` (`CADENCE`, `docs/operations/production-config.md` "What runs, and when"). If it feeds a trading decision it is a money path: risk review.
7. `docs/architecture/venues.md` row, PR as a draft titled with what the source adds, ready on hand-off.

Guardrails: `docs/reference/agent-guardrails.md`.
