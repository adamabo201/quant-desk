# Research Desk wiki

The desk's knowledge base, kept in git (the only source of truth, `AGENTS.md` rule 1). Each page explains and then
links to the file that holds the fact; nothing here is a second copy. If a page and its link disagree, the link wins
and the page gets a fix. These pages are also inside the terminal, at System → Wiki (`#system/wiki`, code `WIKI`), read from
the same files.

## What the desk is

A paper and demo trading desk with no live money: a bot that trades Alpaca paper (US stocks and ETFs), Bybit and OKX
demo (crypto) and Kalshi demo; a read-only terminal at https://example.com; and a research lab whose gate decides
what the bot may trade. The summary and the run commands are in [`CLAUDE.md`](../../CLAUDE.md); the binding rules are
in [`AGENTS.md`](../../AGENTS.md).

## Start here

| If you want to know | Read |
|---|---|
| How the desk works in five minutes: what runs, who decides, how money is protected | [`docs/architecture/how-the-desk-works.md`](../architecture/how-the-desk-works.md) |
| What runs where, as pictures: production, delivery, the PC loop | [Diagrams](Diagrams.md) |
| What each terminal page answers, its codes and keys | [Terminal guide](Terminal-guide.md) |
| What a word means (PASS, DSR, sleeve, kill...) | [Glossary](Glossary.md) |
| How we change things so they get better, not just bigger | [Playbook: how we improve](Playbook-how-we-improve.md) |
| Where any other fact lives | the pointer table in [`AGENTS.md`](../../AGENTS.md) |

## The five pages of the terminal

Desk, Markets, Trades, Research, System (keys `1` to `5`). Each answers one question; the questions and the rules are
in [`docs/product/ui-spec.md`](../product/ui-spec.md) and the [Terminal guide](Terminal-guide.md) explains them in plain words.

## The loops

The desk runs five loops (research, trade and watch, build, improve, ideas); the table of what runs, when and who is
in `docs/process/autonomy.md` "The five loops". The scheduled AI jobs and routines are in
[`docs/routines/README.md`](../routines/README.md).

## Where to look live

- **Control Tower**, issue [#1220](https://github.com/example-owner/polymarket-research-desk/issues/1220): health,
  work in flight and what waits on you, rewritten by `ops/jobs/control_tower.py`. It links back here.
- **State and backlog:** `.claude/STATE.md`, `ROADMAP.md`.
- **Decisions:** `docs/decisions/LEDGER.md` (your dated words) and the ADRs beside it.
- **Every release:** `docs/releases/`; the owner-facing summary: `CHANGELOG.md`.

## How this wiki stays current

- Changes is written by `ops/github/wiki.py` inside every release commit (`ops/release.sh`): no extra workflow.
- When a release goes live, each issue a released PR closes gets one comment: "Live in production: release #N".
- Session reports and the playbook are written by the session that did the work, in its own PR.
