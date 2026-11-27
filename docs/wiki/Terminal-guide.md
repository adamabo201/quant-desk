# Terminal guide

How to read the terminal at https://example.com. The binding rules (what each page shows, budgets, the design
system) are in [`docs/product/ui-spec.md`](../product/ui-spec.md); the payload fields in [`docs/product/ui-contract.md`](../product/ui-contract.md).
This page only explains.

## The five pages

| Key | Page | The question it answers | Panels (function codes) |
|---|---|---|---|
| `1` | Desk | Are we OK, and what happens next? | the answer and stat strip, equity (`EQ`), Needs you, positions (`POS`) |
| `2` | Markets | What is moving, and what does it mean for us? | movers (`MOV`), sectors (`SECT`), regime (`RGM`) and its drivers (`DRV`), calendar (`CAL`) |
| `3` | Trades | What did the bot do, what did it cost, and what did it make? | Today: orders and fills (`FILLS`); Journal (`JRN`); Costs (`COST`) |
| `4` | Research | Which edges hold up, and what is next? | sleeves (`SLV`), the gate's experiments (`GATE`), the AI record (`AI`) |
| `5` | System | Is everything healthy, and how is it set? | health, jobs (`JOB`), reconciliation (`REC`), risk (`RISK`), settings (`SET`), this wiki (`WIKI`) |

The page list and the questions come from `PAGES` in `terminal/static/v2-model.js`; the codes from `FUNCTIONS` in
`terminal/static/workspace.js`. `DESK`, `MKT`, `TRD`, `RSC` and `SYS` open the pages themselves.

## The command bar

Press `/` or `Ctrl+K` (`Cmd+K` on a Mac). Type a function code (`POS`, `CAL`...), a ticker, a strategy or an
experiment; matching is fuzzy, so "etf sma" finds `etf-sma-trend`. With nothing typed, the last five things you
opened come first. Type `?` to list every code with the page it opens.

## Keys

| Key | Does |
|---|---|
| `1`-`5` | open a page |
| `j` / `k` (or arrows) | move the row cursor in a table |
| `Enter` | open the row: a position or asset opens its drawer, other rows expand |
| `Esc` | close the drawer, a popover or the command bar |
| `/`, `Ctrl+K` | command bar |
| `?` | help: every key and code |
| `x` / `X` | Desk: jump to the next / previous item that needs you |
| `v` | Research: cycle the venue filter |
| `b` | Markets: switch the board between events and crypto |

## What the numbers mean

- **Every figure is the bot's own book or a cited source.** Hover a stat (or focus it with Tab) for its label, basis,
  as-of time and source. A dash means unavailable; the hover says why. Nothing is invented to fill a gap.
- **Equity and day P&L** are the Alpaca paper account's, at the time shown beside the headline.
- **vs T-bills** is the return above Treasury bills (cash), the bar every strategy must beat
  ([ADR 0027](../decisions/0027-gate-scores-returns-above-t-bills.md)).
- **Drawdown left before the kill** is how far a sleeve can fall before its latched kill stops it.
- **Model NAV vs fill NAV**: what the strategy should have made against what the broker's fills made; a gap is a
  reconciliation question (`REC`).
- **Verdicts** (PASS, INCUBATE, FAIL) and other terms: [Glossary](Glossary.md).

## The drawer

Clicking a position or asset opens a security page: venue, symbol, which strategy holds it, the key figures, the
chart with the bot's entries, exits and stops, then what it is, the gate, news and the record. Each fact appears once.
