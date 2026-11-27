# qa
> Purpose: browser checks of the desk's pages, locally and against production, outside the Python suites.
> Owner: frontend-engineer · Last reviewed: 2026-11-24

## What's here
| Entry | What |
|---|---|
| [`staging/`][staging] | the render smoke against a local `DESK_ENV=dev` service, and the synthetic Execution journeys |
| [`live/`][live] | the read-only production smoke that `ops/live_smoke.sh` runs after each release |

## How to run and test
The render smoke and the synthetic journeys: browser QA. The live smoke's unit test needs its package first:
`(cd qa/live && npm ci && node --test smoke-test.mjs)`.

## Diagram
Where the render smoke and the live smoke sit in a release: the delivery diagram in the [architecture overview][delivery].

## See also
- [`render-smoke.yml`][smoke]: the workflow that runs the render smoke on UI pull requests.

[staging]: staging/
[live]: live/
[smoke]: ../.github/workflows/render-smoke.yml
[delivery]: ../docs/architecture/overview.md#delivery-pr-to-production-and-rollback
