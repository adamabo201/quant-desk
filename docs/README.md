# Docs index
> Purpose: find the doc you need, one line per directory and per main document.
> Type: reference · Owner: devops-engineer · Audience: every reader · Last reviewed: 2026-11-27

This is a public snapshot: the release notes, runbooks, process pages and dated research notes of the private project
were left out ([what was removed](PUBLIC-SNAPSHOT.md)). Start with
[how the desk works](architecture/how-the-desk-works.md).

## architecture/: how the desk is built
- [overview.md](architecture/overview.md): the architecture and its diagrams.
- [how-the-desk-works.md](architecture/how-the-desk-works.md): the five-minute overview.
- [decision-architecture.md](architecture/decision-architecture.md): data to research to verdict to order to books;
  which process decides what.
- [pipeline.md](architecture/pipeline.md): what runs, when, and what it protects.
- [venues.md](architecture/venues.md): brokers, exchanges and their data; [venues/](architecture/venues/) holds
  per-venue checks.
- [tokenized-venues.md](architecture/tokenized-venues.md): tokenized assets and 24/7 venues.

## decisions/: why it is built this way
- [decisions/](decisions/): the architecture decision records, numbered in order.

## product/: what the terminal shows
- [ui-spec.md](product/ui-spec.md): the pages, their hierarchy and the design bar.
- [ui-contract.md](product/ui-contract.md): the payload each view reads.
- [analyst-playbook.md](product/analyst-playbook.md): the rules the in-service AI analyst follows.

## reference/
- [research-gate.md](reference/research-gate.md): how an idea becomes a strategy that may trade.
- [quant-options.md](reference/quant-options.md): the options maths the desk uses.

## routines/: scheduled AI runs as code
- [routines/](routines/): one file per routine: schedule, model, what it may write, and its prompt.

## wiki/: the pages the terminal serves
- [Glossary.md](wiki/Glossary.md): one meaning per word.
- [Terminal-guide.md](wiki/Terminal-guide.md): what each page of the terminal answers.
- [Diagrams.md](wiki/Diagrams.md): what runs where, as pictures.
