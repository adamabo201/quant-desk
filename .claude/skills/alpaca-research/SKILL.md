---
name: alpaca-research
description: Research market data, asset screeners, corporate actions, and paper portfolio balances using Alpaca's MCP server, CLI, or Python client, enforcing strict separation between conversational LLM research and deterministic trade execution. Use when investigating market dynamics, screening assets, exploring Alpaca data, or testing trade ideas before pre-registration. Not for live order execution (backend-engineer), money-path parameter changes (risk-officer) or heavy bulk data downloads (ops/pc/research_local.sh on the PC).
---
Reads: Alpaca market data and the paper accounts (the MCP server, `ops/pc/alpaca.py`, `lab/venues/alpaca.py`), cached bars (`lab/data/loaders.py`).
Writes: nothing, except a pre-registration `lab/experiments/<name>.toml` when an idea is worth testing; never an order.

# Alpaca Research & Agentic Workflow Guide

Adopted from Alpaca's Skills Library (`alpacahq/alpaca-skills`) and Trader-to-Trader institutional patterns.

## Core Directives

1. **Keep LLMs off the Execution Path:**
   - LLMs and conversational MCP tools are strictly restricted to research, data exploration, feature extraction, and hypothesis proposal.
   - Sizing, stops, daily-loss circuits (`DAILY_LOSS_LIMIT_PCT`), latched kills (`SLEEVE_KILLS`), and order execution are exclusively owned by deterministic Python code (`lab/trading/live.py`, `lab/explore/trader.py`).

2. **Rate Limits & Resilience:**
   - Respect Alpaca's 200 requests/minute rate limit. Check `X-RateLimit-Remaining` and back off exponentially on HTTP `429`.
   - Never hammer endpoints in tight loops; use cached daily bars (`lab/data/loaders.py`) for offline research.

3. **Paper/Demo Only:**
   - Only the owner changes `LAB_LIVE_EXECUTE` (AGENTS.md "Execution safety").
   - Strategy paper trading uses `ALPACA_STRATEGY_KEY` / `SECRET`.
   - Explore tier paper trading uses `ALPACA_EXPLORE_KEY` / `SECRET`.

## Available Tooling

- **Alpaca MCP Server V2 (PyPI `alpaca-mcp-server`, run with `uvx`):**
  Exposed via workspace `mcp_config.json` and `.mcp.json`. Allows agents in Claude Code, Cursor, or Antigravity to run natural-language queries against Alpaca's market data, bars, quotes, screeners, news, corporate actions and paper account status. Paper only (`ALPACA_PAPER_TRADE=true`); the `trading` toolset (orders, positions) is not enabled, so chat cannot place orders: read positions with `ops.pc.alpaca positions`. Keys come from `ALPACA_STRATEGY_KEY`/`ALPACA_STRATEGY_SECRET` in the user environment (`ops/pc/local_env.ps1` loads them from Secret Manager on Windows).
- **Alpaca CLI Helper (`ops/pc/alpaca.py`):**
  Fast, deterministic terminal interface:
  - `python -m ops.pc.alpaca account [--explore]`
  - `python -m ops.pc.alpaca positions [--explore]`
  - `python -m ops.pc.alpaca orders [--explore] [--status open|all]`
  - `python -m ops.pc.alpaca bars <SYMBOL> [--timeframe 1Day] [--limit 50]`
  - `python -m ops.pc.alpaca quote <SYMBOL>`
- **Python Venue Adapter (`lab/venues/alpaca.py`):**
  Programmatic API client for backtesting, idempotent order execution (`client_order_id`), and fee accounting.

## Research to Execution Pipeline

1. **Explore & Screen:** Use MCP tools or `ops.pc.alpaca bars` to analyze candidate assets and verify liquidity.
2. **Pre-Register Hypothesis:** New strategy idea must be pre-registered in `lab/experiments/<name>.toml` stating the economic rationale and out-of-sample holdout.
3. **Walk-forward check:** Before allocation, run the walk-forward harness (`lab/research/studies/walk_forward.py`) to see whether parameters chosen on the past keep working as it moves forward; it is research tooling, the research gate (`lab/research/registry.py`) stays the only verdict.

Guardrails: `docs/reference/agent-guardrails.md`.
