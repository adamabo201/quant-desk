# Diagrams

The desk drawn eight ways. Each picture is rendered from the code or the document that holds its facts, so when a
picture and its source disagree, the source wins and the picture is redrawn. Where each one comes from, which README
shows it and the command that redraws it: [the diagram legend](../architecture/diagrams/README.md). In the terminal,
click a picture to open it full size.

## The whole desk

Production on GCP behind Cloudflare, delivery from GitHub and the owner's PC, with each vendor's own icons.

![The desk's architecture: runtime, delivery and research](../architecture/diagrams/architecture.svg)

## Runtime: who talks to whom

The production VM, its web and trader processes, its disk and every outside service the trader calls.

![Runtime: who talks to whom](../architecture/diagrams/runtime.svg)

## Delivery: from a pull request to production

CI, the review gates, the release, the deploy and rollback.

![Delivery: PR to production and rollback](../architecture/diagrams/delivery.svg)

## The owner's PC research loop

The scheduled research, improve and ideas runs on the PC, and how their results come back as pull requests.

![The owner's PC research loop](../architecture/diagrams/pc-loop.svg)

## How a decision is made: the six layers

Data, research, allocation, risk, books and evidence, and the file each layer hands to the next. The words around it:
[decision architecture](../architecture/decision-architecture.md).

![The six layers of a decision](../architecture/diagrams/decision-layers.svg)

## One trading session: from verdict to order

Which strategies may trade, how much each gets, and every check an order passes before it is sent.

![Trading: from verdict to order](../architecture/diagrams/order-chain.svg)

## The AI lane

What the AI jobs read, the checks their output must pass, and the only places it can lead to an order.

![The AI lane](../architecture/diagrams/ai-lane.svg)

## Jobs in the trader process

Which job waits for which, and what passes between them.

![Jobs in the trader process](../architecture/diagrams/job-graph.svg)
