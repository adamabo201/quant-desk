# Playbook: how we improve

How the 2026-11-09 session made the desk better, written as steps to repeat. The binding process is in
[`AGENTS.md`](../../AGENTS.md) "Shipping" and `docs/process/how-we-ship.md`; this page is the practice
on top. Worked example: Session 2026-11-09.

## 1. One theme, one issue, one PR

The path from issue to production is how we ship. The practice on top: small PRs with
one theme each, so a reviewer reads them in one sitting and a revert takes one theme out, not three.

## 2. Big UI work in three phases

1. **Foundation:** the shared design system and one reference page (#2007, the Desk).
2. **Fan out:** one engineer per page in parallel, each owning its page files; shared files are off limits in this
   phase (#2009, #2011, #2013).
3. **Close:** one cleanup PR plus a cross-page design review (#2015), then a second round on what the review found
   (#2026).

Write the brief once in a common file and point every engineer at it, instead of retyping it per thread.

## 3. Quote the owner into the spec

The owner's direction goes verbatim into [`docs/product/ui-spec.md`](../product/ui-spec.md) as a dated binding rule ("Owner direction
2026-11-09"), so the next session follows it without the chat that produced it.

## 4. Prove before fixing

- Reproduce the bug first. The asset-link bug (#2024) was reproduced in headless Edge with Playwright on the synthetic
  server and fixtures; the missed NVIDIA story (#2022) by scoring the real recorded headlines with the desk's own code.
- Write a test that fails without the fix.
- Say plainly in the PR what was not checked.

## 5. Independent risk review where it counts

Anything that changes what can trade, or what the AI-ideas model reads, gets one independent review. It paid off on
#2032: the reviewer found that a calendar date that failed to load was reported as "no report due", the very blind
spot the PR was fixing.

## 6. Audit before refactoring

A read-only audit first ranks the problem (on 2026-11-09: duplicated facts, several already disagreeing). Then
targeted PRs fix them, each with a "moves" list (old place → new place) and a lowered page budget, so a cut stays cut
(#2037, #2041, #2044, #2045, #2035).

## 7. What next

The open work is always on Changes (open PRs and `in-progress` issues) and in the Control Tower
#1220. Deferred from 2026-11-09: Session 2026-11-09 "What is next".

## Keeping this page useful

A lesson seen twice becomes a rule in a role file, a skill step or a test, and leaves this page (ADR 0020). Keep each
section to a few lines and link to the example PR.
