# 0015: Documentation cleanup: generated output out of the tree, one page per purpose
Date: 2026-10-13 · Status: Worked on size; volume is still the cost (2026-11-09, owner-delegated outcome review in
`LEDGER.md`; measured in `docs/reviews/2026-11-13-adr-outcomes.md`). Accepted 2026-10-14 (owner: "clean our git repository from all the slop", project chat)
## Context
`docs/` is 23 MB. 19 MB is `docs/design` (61 PNG prototypes from September); `docs/desk` holds 193 JSON copies of
analyst posts (growing 6 a day); `docs/reviews` holds 117 deploy reviews and `docs/product-reviews` 9 critic
reports; `README.md` is 35 KB and `docs/UI_SPEC.md` 240 KB. Several contract documents describe work that is
disabled or finished. A reader cannot tell the living documents from the record.
## Decision
Done in this change: `docs/PIPELINE.md` added; `PAIRED_ANALYST_EVALUATION.md` (disabled contract) and
`OPEN_SOURCE.md` (a September audit) moved to `docs/archive/`.
Proposed, for the owner:
1. `docs/design/*.png` (19 MB): move to a branch `archive/design-2026-09` and delete from main; keep the two
   Markdown files. Git history keeps everything.
2. `docs/desk/*.json`: keep the last 30 days only. The analyst learns from its previous posts; 30 days is more
   than its scorecard window. A monthly orchestrator chore prunes them in a docs-only PR.
3. `docs/reviews/` and `docs/product-reviews/`: keep the last 30 days; older lessons live in ADRs and
   `CHANGELOG.md`. Same monthly chore.
4. `README.md` becomes a 100-line tour (what, run, where things live); the production configuration table moves
   to `docs/OPS.md`. `docs/UI_SPEC.md` splits into one file per page under `docs/ui/` with an index.
5. Living documents are listed in `CLAUDE.md` "Where things live"; anything not listed there is history and
   lives in `docs/archive/` or `docs/state/`.
## Owner decision (2026-10-14)
The owner asked for the repository to be cleaned of slop and for one plan that keeps it clean without him
(`docs/AUTONOMY.md`). Items 1 to 3 are accepted with a shorter retention: release notes, deploy reviews and critic
reports keep 14 days in the tree, analyst posts leave `develop` and `main` entirely (they live on the `data` branch),
and the limits are checked in CI by `ops/test_repo_budget.py` instead of a monthly chore. Item 4 is done for
`README.md` (configuration to `docs/OPS.md`, research mechanics to `lab/experiments/README.md`); the `UI_SPEC.md`
split waits for the lean mobile UI work, which rewrites most of it.
## Expected outcome
`docs/` under 3 MB; a new reader finds every living document from `CLAUDE.md` in one hop; the routines' outputs
no longer dominate the git history.
## Review date
2026-11-13.
## Outcome
Implemented. Slop pruned from tree; large image prototypes archived; `ops/test_repo_budget.py` actively enforces repo size and file retention limits in CI. Historical documents archived under `docs/archive/`. UI spec tightened to rules with tests carrying assertion details (#1777).
