---
name: design-review
description: Give a terminal page, panel or chart an Apple-grade finish inside the desk's design system while building it, then check it against the Bloomberg-TradingView-Perplexity bar and docs/product/ui-spec.md at phone, tablet and desktop widths and leave one ranked list of fixes. Use when building or reshaping UI in terminal/static/, when a page "works but looks generated", before a frontend PR is handed off, and for a QA pass on a UI PR. Not for deciding what a page shows or leaves out (docs/product/ui-spec.md first) or for API and backend changes.
---
Reads: the page's own files and the page with real data at three widths (the dev proxy, the `playwright` MCP), the page's part of `docs/product/ui-spec.md`, `terminal/static/theme.css`, "The bar" in `docs/process/work-as-code.md`.
Writes: while building, changes in `terminal/static/` and screenshots on the PR; the review, one PR comment of ranked findings and one issue for the P2 and P3 ones.

The bar is `docs/process/work-as-code.md` "The bar"; the contract is `docs/product/ui-spec.md`. One pass, one ranked list; the
reviewer never approves a money path and posts no `Verdict:` line.

**Polish while building** (the `visual-polish` skill folded in, 2026-11-22; adapted from Anthropic's `frontend-design`
skill, github.com/anthropics/skills, Apache-2.0, `LICENSE.txt`, and Apple's published design principles). It raises
the finish, it does not change the look: moving the desk off its Bloomberg/TradingView direction is an owner decision
and an ADR, never a side effect of a PR. Content first: remove chrome that carries no meaning (borders, cards,
eyebrows, dividers, icons each need a reason a trader would name); one accent per screen, only for meaning. Hierarchy
through size, weight and space before colour; sentence-case labels, no all-caps. The vendored Inter for text,
JetBrains Mono only for figures that align, tabular numerals, the `theme.css` type and spacing scales only. Motion
answers an action in 150-250 ms with an ease-out; nothing animates on its own except the ticker tape, and
`prefers-reduced-motion` stops it. Then remove one element and compare. Deterministic first:
`node --test terminal/static/*-test.mjs`.

1. **Open it with real data.** The read-only dev proxy (staging previews are retired, #3478);
   fixtures only when neither is reachable, and say so. Widths 375, 1024 and 1440 px through the `playwright` MCP
   (`.mcp.json`, localhost only: the dev proxy on :8790 or the local terminal on :8080; `browser_resize`, then
   `browser_take_screenshot` and `browser_console_messages` at each width). Viewport JPEG screenshots, not full-page
   PNGs, no `fullPage`: screenshots are the largest item in a session's context (2026-11-13 audit), so assert layout
   in code first (`browser_evaluate` with `getBoundingClientRect` overlap and overflow checks) and let a picture confirm.
2. **Answer first.** Read only the first line and the first phone screen: does it answer the page's question from
   `docs/product/ui-spec.md` in one sentence, with a number and its time? If you must scroll or open a panel to know
   what to do, that is the top finding.
3. **Every number.** Source and `as_of` reachable in one tap or hover; stale values look stale; one canonical home
   (the same figure elsewhere links to it); tabular numerals aligned; units and signs explicit; paper, demo and
   simulated money labelled. Adds up: a figure another page also shows is a row of `terminal/figures.json` and the
   page reads its `served_at` field (a page that sums, divides or re-windows served rows into a total is a P1);
   a total carries its window and count; open the other page and compare the value. Words: order, fill, trade,
   position, NAV and P&L mean what `docs/wiki/Glossary.md` says, else a finding.
4. **Charts.** Each chart names its question. Price charts carry the bot's entries, exits, stops and targets, the
   relevant benchmark or catalyst, a crosshair readout and sensible ranges; no chart where a number or a sorted
   table answers faster; no bar chart for a price.
5. **Intelligence.** A sentiment, regime or AI read shows its drivers (direction, size against history, source,
   time) and what would flip it; a bare 0-100 score or an unsourced claim is a finding.
6. **Cut.** List every element that does not change what the owner does next; each is a finding with "remove" or
   "merge into <home>". Fewer, denser elements beat more panels.
7. **Craft.** Design-system tokens only (`terminal/static/theme.css`) (no one-off colour, size or spacing); colour only for meaning; loading,
   empty, stale and error states; keyboard path and command bar; tap targets at least 44 px; no overlap, no
   horizontal scroll, no console errors; first contentful paint and payload within the page's budget.
8. **Write it.** One PR comment: findings ranked P0-P3, each with the page, the element,
   what the bar expects, the fix and the file. End with "no blocker" or the one blocker. Builders fix P0-P1 in
   the same PR; P2-P3 go to one issue.

Guardrails: `docs/reference/agent-guardrails.md`.
