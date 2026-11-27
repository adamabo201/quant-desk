# diagrams
> Purpose: how each picture of the desk is drawn from code and rendered to the SVGs that READMEs and the wiki show.
> Owner: devops-engineer · Last reviewed: 2026-11-13

## What's here
| Entry | What |
|---|---|
| [`render.py`](render.py) | the one redraw command: lists every diagram, renders it and stamps it with its source's sha256 |
| [`architecture.py`](architecture.py) | the architecture: every connection with its protocol and port, read from terraform, the workflows and the service |
| [`vendor_icons.py`](vendor_icons.py), [`icons.json`](icons.json) | the brand marks (Simple Icons at a pinned commit, CC0), each checked against its sha256 and reduced to plain shapes; rerun to refresh. A Google Cloud service has no bundled icon and is drawn as a monogram tile |
| [`svgdraw.py`](svgdraw.py) | the drawing kit: zones, cards, orthogonal routes, step badges, port pills, the traffic table; no third-party package |

## How to run and test
`python3 ops/diagrams/render.py` redraws them all into `docs/architecture/diagrams/`; the prerequisites are in
[the legend][legend]. `python3 ops/repo_standards.py` reports a stale image.

## Diagram
![The desk's architecture](../../docs/architecture/diagrams/architecture.svg)

## See also
- [Diagram legend][legend]: every image, its source and the READMEs that embed it.
- Repository standard, Diagrams: the D rules.

[legend]: ../../docs/architecture/diagrams/README.md
