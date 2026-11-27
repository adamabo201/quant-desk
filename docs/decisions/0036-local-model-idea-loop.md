# 0036: The local model proposes experiments nightly; the gate decides
Date: 2026-11-09 Â· Status: Accepted (owner: "Run the autonomous system with the local OLLAMA whatever we need to make
the self improving iteration", 2026-11-09) Â· Builds on ADR 0034

## Context
- The weekly research loop (`ops/pc_loop.ps1`, ADR 0034) takes the top open line of `lab/experiments/QUEUE.md`. On
  2026-11-09 the queue had 9 open lines. Most need new code or a venue the desk lacks, so the loop runs short of ideas.
- The owner's PC has Ollama with `qwen3:14b` and `nomic-embed-text` (`docs/LOCAL_PC.md`). Calls cost nothing; a
  proposal takes about a minute on the RTX 5070.
- A 14B model makes up citations and proposes small variants of what exists (seen in the first dry runs:
  "Jurczynski and Pfeiffer (2021)"; universes mostly the template's). It cannot be trusted to judge an idea. The
  gate's code can.

## Decision
1. `lab/local_ideas.py` runs nightly at 02:30 on the PC ("Desk idea loop", `ops/pc_loop.ps1 -Ideas`, through
   `ops/research_local.sh ideas`). The model sees every committed spot backtest as a template (its strategy's
   parameters and its result), the closed families and its own scored record (`lab/results/local_ideas.jsonl`).
   It proposes at most 6 experiments (3 until 2026-11-13; #2593 cut the prompt so 6 answers fit `NUM_CTX`, and a
   test keeps the full-record prompt plus 250 tokens an idea inside it). Its answer's JSON schema (2026-11-10, #1988) allows, per template, only the
   template's eligible symbols (its asset class, never its own) and its strategy's numeric parameters, each fixed or
   a two-value grid; a repeated symbol is dropped and a taken name suffixed, each recorded. Since 2026-11-11 (#2266)
   the schema also holds the name pattern, at most two grids, a citation with its year and no negative parameter
   whose default is not; a mild repeat penalty stops symbol loops the grammar cannot. Each raw answer is kept,
   bounded and pruned, in `lab/results/local_ideas_raw.jsonl`. The checks below still judge every idea; a
   negative parameter and a placeholder citation ("(Author, 2019)") are now refused too.
2. Code refuses an idea that:
   - names an unknown template or parameter;
   - has more than 4 configurations;
   - shares more than half its symbols with the template's universe (a variant, not a new market);
   - uses symbols outside the template's asset class;
   - uses a symbol of another kind than the template trades (ETF, single stock, crypto, from `registry.ETFS`,
     `intel.OVERVIEW`, `book.ASSET_CLASS`, `intel.BIG_NAMES` and the committed universes), calls single stocks
     ETFs, or names an asset class (commodities, emerging markets, bonds, gold) none of its symbols holds
     (2026-11-12, #2286: SLB and PFE proposed as commodity ETFs);
   - touches a closed family, or cites no paper;
   - cites a paper no committed hand-made experiment cites (its surnames and year). The repo has no free DOI or
     SSRN lookup and a well-formed id the model invents proves nothing, so the desk's bibliography is what a
     citation resolves against; the prompt lists it (#2286). Both checks read committed files only;
   - starts from a template whose strategy trades only its own symbol parameters (risky = "GLD"), or is named
     under a PASS or INCUBATE experiment (2026-11-12, #2310);
   - has a hypothesis within 0.92 cosine of a committed or earlier one.

   With no embeddings, it refuses every idea.
3. A survivor is pre-registered with the template's windows, costs and benchmark and `live = false`. Its
   `trial_family` holds the template and that template's family, so its DSR deflates by every trial behind it. Its
   notes say the citation is a paper the desk cites but that it documents this effect is unverified. `registry.develop` runs it on the development window only, and every
   configuration is a trial. The run's PR commits the tomls, trials, results and record, refused proposals included. The loop registers each toml it
   keeps as a hand-made one is (owner, 2026-11-12, #2310): the golden test holds it to the family rule
   (`local_ideas.loop_family`), and it appends the explore roster's `[[excluded]]` entry with the admission rule's
   reasons (`no-holdout`), so a valid survivor's PR is not red.
4. An idea that meets its development bar gets an open `QUEUE.md` row. Its one holdout look belongs to the weekly
   research loop, after the research-review, which also checks the citation is real. The idea loop never runs a
   holdout, and nothing it writes trades.
5. The weekly loop first merges the idea loop's green PRs.

Schedule changed 2026-11-22 (ledger, #3200): the idea loop runs weekly, Tuesdays 04:30 ("Desk idea loop",
`ops/pc/pc_loop.sh ideas`), with at most 5 ideas (`--ideas 5`); the ratings it used to run after it keep their own
nightly task ("Desk ratings loop", 02:30, `ops/pc/pc_loop.sh ratings`) until the plan's step 15 retires them. The
Expected outcome below counts runs, not nights, from this date.

## Expected outcome (how we will know)
- One results PR a night with up to 6 proposals, refusals recorded with their reason.
- By 2026-12-09 (30 runs): the refusal rate falls after the first week (the model learns from its record), and at
  least one idea meets its development bar. If none does, the loop stops (`pc_loop.ps1 -Unregister`, then
  re-register the research loop alone) and this ADR is marked Didn't.

## Not done
- No code or strategy is written by the local model. A new strategy still needs a person or the Claude loop.
- No production job uses the local model: the VM cannot reach the PC (ADR 0034).
