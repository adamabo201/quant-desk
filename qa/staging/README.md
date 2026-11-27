# Browser render checks

The render smoke (`render*.spec.js`, `render.config.js`) loads every page against a local `terminal/service.py` with
`DESK_ENV=dev`; the synthetic Execution journeys (`synthetic*.js`) run against a static server with hand-authored data.
Neither reaches a deployed desk. The Playwright journeys against Cloud Run staging went with it (2026-11-24; tag
`infra/staging-last`). How to run both: `docs/operations/staging-qa.md`.

```sh
cd qa/staging && npm ci --ignore-scripts && npm test   # the render smoke
```
