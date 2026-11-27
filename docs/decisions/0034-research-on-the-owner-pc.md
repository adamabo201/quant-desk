# 0034: Research runs on the owner's PC, and the research loop runs there without a prompt
Date: 2026-11-08 · Status: Accepted (Owner-delegated 2026-11-09 ("decide all on my behalf and proceed"))

## Context
- The hosted research runner (`research.yml`) failed every run from 2026-10-24 to 2026-11-04 at its last step:
  "GitHub Actions is not permitted to create or approve pull requests". The research ran; its results never reached
  `develop`. ADR 0025's April 2027 review and docs/AUTONOMY.md's target (eight ideas through the gate in four weeks,
  judged 2026-11-14) both depend on research throughput, which was zero for two weeks.
- The desk moved to the owner's PC: i9-14900KF (32 threads), 32 GB, RTX 5070 12 GB, WSL Ubuntu (docs/LOCAL_PC.md).
  The lab suite runs in 60 s there; the first local batch (PR #1923) ran both gate-calibration studies in minutes.
- What compute does not change: the 18 DEVELOPED experiments all have forward holdouts pinned to end in late 2027,
  and etf-sma-trend needs 126 live sessions. Most of the evidence the desk waits for is calendar time.
- Local LLM, measured on the desk's own checkers (2026-11-08, qwen3:14b, 37 tokens/s on the GPU, $0):
  - the desk brief through the production prompt, schema and number-grounding check: **3 of 10 accepted**; six
    rejected for invented figures, one timeout. Unfit for anything the desk publishes with numbers.
  - M&A headline labels on the 200 blind-labelled out-of-sample headlines: rules 86.5% accuracy / 87.1% recall,
    local model **88.5% / 91.1%**, rules OR model 89.0% / **96.0%** recall. Useful for bulk labelling.

## Decision (proposed)
1. **Research runs on the PC.** `ops/research_local.sh` runs `develop`, `study` and `reassess` in WSL and opens the
   results PR with the owner's `gh` login, the same commit the hosted runner makes. A holdout is refused unless
   `HOLDOUT_REVIEW` names its research-review. The hosted runner stays as the fallback; it works again only if the owner
   allows Actions to create pull requests (Settings → Actions → General), which also lets Actions approve them: the
   owner's call, not needed for this ADR.
   Amended 2026-11-10 (#1801): the fallback is retired. No run used it after 2026-11-04 and every caller had moved to
   `ops/research_local.sh`, so `research.yml` and `ops/research.sh` are deleted and `ops/trials_guard.py` runs in
   `ops/research_local.sh` instead. The Actions setting above stays off: no workflow needs it.
2. **The weekly research loop runs on the PC without a prompt.** Windows Task Scheduler starts `ops/pc_loop.ps1`
   on Wednesdays 08:00 local: `claude -p` with `docs/routines/research.md`'s prompt, in a fresh worktree, with a tool
   allowlist (research scripts, git, `gh pr`/`gh issue`, file edits). No gcloud, ssh or terraform: it can open PRs
   and nothing else. The owner merges; money paths keep their risk verdict.
   Schedule changed 2026-11-22 (ledger, #3200): the loop starts Claude only when `lab/experiments/QUEUE.md` has a
   ready row (status `open`, not `needs code`) or an idea-loop PR is open, else `ops/pc/pc_loop.sh` exits 0; the
   improve step after it is cut, and `skill-audit` and `cost-review` run monthly by hand.
3. **The local model does volume, never judgment or published numbers.** Allowed: labelling and embeddings that feed
   a pre-registered experiment, with the model's tag and digest recorded in the toml, scored only on data after the
   model's training cutoff (a model knows what followed older news). Not allowed: the brief, ideas, forecasts or any
   text the desk shows with figures. First use: M&A labels as rules OR model, scored in shadow before anything reads them.
4. **The gate is calibrated before the idea volume rises.** `discovery_null` found FPR 1-2% but recall 42%; its own
   decision rule is to tighten the survivor rule in a new study, never to loosen the bar. An automated loop that
   tries more ideas must not lower the bar to find more passes.

## Expected outcome
- The research loop produces a results PR every week from 2026-11-11 with no prompt from the owner.
- At least eight ideas through the gate (a recorded verdict each) by 2026-12-08.
- No extra cloud cost; GCP research spend stays at zero.
- No holdout looked at without a research-review link.

## Review
2026-12-08. Worked if the four outcomes hold. Didn't if the loop needed prompting more than once, or a holdout ran
without its review.
