# Diagrams
> Purpose: which pictures of the desk exist, what each shows, where it is drawn from and how to redraw it.
> Type: reference · Owner: devops-engineer · Audience: the owner and every agent writing a README · Last reviewed: 2026-11-13

## What's here
| Image | Source | Shows | Embedded in |
|---|---|---|---|
| [`architecture.svg`][a] | [`ops/diagrams/architecture.py`][a-src] | every connection of the desk with official Google Cloud, GitHub and vendor logos, numbered, with its protocol and port and a traffic table: the request path, trading egress, delivery, operations and the owner's PC | `README.md`, `ops/diagrams/README.md`, [overview][ov], [wiki][wiki] |
| [`runtime.svg`][r] | [overview, "Runtime"][r-src] (Mermaid) | the production VM, its web and trader processes, its disk and every outside service the trader calls | [wiki][wiki] |
| [`delivery.svg`][d] | [overview, "Delivery"][d-src] (Mermaid) | a pull request through CI and the review gates to a release, the deploy and rollback | [wiki][wiki] |
| [`pc-loop.svg`][p] | [overview, "The owner's PC research loop"][p-src] (Mermaid) | the scheduled research, improve and ideas runs on the PC and the pull requests they open | [wiki][wiki] |
| [`decision-layers.svg`][dl] | [decision architecture, "The six layers"][dl-src] (Mermaid) | data to research to allocation to risk to books to evidence, with the file each layer hands to the next | [wiki][wiki] |
| [`order-chain.svg`][oc] | [decision architecture, "Trading"][oc-src] (Mermaid) | one trading session from the verdict to the order sent, every check in order | [wiki][wiki] |
| [`ai-lane.svg`][al] | [decision architecture, "The AI lane"][al-src] (Mermaid) | the AI jobs, the checks on their output and what may trade from them | [wiki][wiki] |
| [`job-graph.svg`][jg] | [decision architecture, "Jobs in the trader process"][jg-src] (Mermaid) | which scheduler job waits for which, and the file that passes between them | [wiki][wiki] |

A README embeds an image from this folder only, under `## Diagram`, as `![name](<relative path>/<name>.svg)`. Each
SVG starts with a stamp naming its source and the sha256 of the source text; `ops/repo_standards.py` reports an image
whose source changed since (D5). The terminal shows them on System, Wiki, Diagrams through `GET /diagrams/<name>.svg`.

## How to run and test
```bash
python3 ops/diagrams/render.py                  # every diagram; or name some: architecture runtime order-chain
python3 ops/repo_standards.py                   # the D rules: no image, a stale stamp, a diagram not listed here
```
Change a source and its image in the same PR. Prerequisites, local only (never CI or the image), no sudo needed:
- `architecture`: Python alone. `ops/diagrams/svgdraw.py` writes plain SVG from explicit coordinates (straight,
  orthogonal routes, step badges, port pills, animated packets that stop under reduced motion), so every render is
  identical; it refuses overlapping cards, a diagonal segment or a step without its table row.
- the Mermaid views: Node with `npx`, which fetches the mermaid-cli version pinned in `render.py`, and a Chrome or
  Chromium for puppeteer (`PUPPETEER_EXECUTABLE_PATH`). With mermaid-cli already installed, set
  `MMDC="node <dir>/node_modules/@mermaid-js/mermaid-cli/src/cli.js"`.

## Diagram
![The desk's architecture](architecture.svg)
![Runtime: who talks to whom](runtime.svg)
![Delivery: PR to production and rollback](delivery.svg)
![The owner's PC research loop](pc-loop.svg)
![The six layers of a decision](decision-layers.svg)
![Trading: from verdict to order](order-chain.svg)
![The AI lane](ai-lane.svg)
![Jobs in the trader process](job-graph.svg)

## See also
- Repository standard, Diagrams: rules D1 to D5.
- [Architecture overview][ov]: the Mermaid sources and the prose around them.
- [Wiki: Diagrams][wiki]: the same images in the terminal.

[a]: architecture.svg
[r]: runtime.svg
[d]: delivery.svg
[p]: pc-loop.svg
[dl]: decision-layers.svg
[oc]: order-chain.svg
[al]: ai-lane.svg
[jg]: job-graph.svg
[dl-src]: ../decision-architecture.md#1-the-six-layers
[oc-src]: ../decision-architecture.md#3-trading-from-verdict-to-order
[al-src]: ../decision-architecture.md#4-the-ai-lane
[jg-src]: ../decision-architecture.md#6-jobs-in-the-trader-process-and-what-they-wait-for
[a-src]: ../../../ops/diagrams/architecture.py
[r-src]: ../overview.md#runtime-who-talks-to-whom
[d-src]: ../overview.md#delivery-pr-to-production-and-rollback
[p-src]: ../overview.md#the-owners-pc-research-loop-docsoperationslocal-pcmd-adr-0034-0036
[ov]: ../overview.md#diagrams
[wiki]: ../../wiki/Diagrams.md
