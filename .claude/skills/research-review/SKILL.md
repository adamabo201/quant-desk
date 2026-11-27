---
name: research-review
description: One-shot independent review of a research PR or pre-registration (experiment toml, study, holdout, PASS/INCUBATE change) against AGENTS.md research rules and docs/decisions/. Use before a holdout is run on a new strategy, before a verdict moves to PASS or INCUBATE, or when the owner asks for a second opinion on research. Not for running the experiment (quant-researcher, ops/pc/research_local.sh) or reviewing non-research code (risk-officer on money paths, and a QA pass on demand).
---
Reads: the PR's `lab/experiments/<name>.toml`, `lab/results/trials.jsonl`, `docs/decisions/LEDGER.md`, the commit timestamps.
Writes: one PR comment; never a `Verdict:` line.

Run once, by a fresh agent (quant-researcher or risk-officer in a worktree of its own, never the author's: `docs/process/work-as-code.md`
"Review once") that did not write the work. Output is
one PR comment; the author answers each item once and the owner decides what is still open. No second round unless the owner asks.

1. Grep `docs/decisions/LEDGER.md` for every sleeve, venue, strategy and parameter the work touches; a finding
   that contradicts a ledger line names it. Work that trades on a ledger line and not a gate verdict needs that
   line's `Reading:` confirmed by the owner (`docs/decisions/README.md`); name it as a finding when it is missing.
2. Read the hypothesis in `lab/experiments/<name>.toml`: does it name the economic effect or paper, and is it a
   different hypothesis from any failed experiment (not a relabelled tweak)?
3. Pre-registration: was the toml committed before the results (GitHub commit timestamps)? Are the windows, costs
   and decision rule fixed in the toml? For an explore promotion, is the holdout end pinned and `[promotion]` set?
4. Trials: every development configuration is in `lab/results/trials.jsonl`; no deleted rows; the Deflated Sharpe
   uses the right trial count (`trial_family`, `[deflation]`). Re-runs counted per AGENTS.md.
5. One holdout look: no code, cost or window change after the holdout; `--force` contamination noted if any.
6. Costs stressed (25 bp/side Alpaca crypto, Kalshi fee formula); close-executed signals shown to survive a
   15-minute-early computation before going live.
7. Leakage: lookahead in features and in any matched control (its side and minute use only what was known then,
   `lab/experiments/AGENTS.md`), survivorship in the universe, data version bumps, `DATA_VERSION`.
8. Going live: PASS only through the gate; INCUBATE at 10%; caps and kills per
   `docs/decisions/0005-sleeve-caps-and-kills.md`; a money path needs the risk verdict too.
9. Post one comment: findings ranked, each with file:line and what would resolve it; end with "no blocker" or the
   one blocker. Never post a `Verdict:` line (that is the risk officer's).

Guardrails: `docs/reference/agent-guardrails.md`.
