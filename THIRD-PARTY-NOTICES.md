# Third-party notices

The project's own code is under the MIT licence in [`LICENSE`](LICENSE). The components below are other people's
work, kept in this repository under their own licences. Each row says where the licence text sits.

| Component | Where | Licence | Licence text |
|---|---|---|---|
| TradingView Lightweight Charts 5.2.1, an unmodified copy of the npm package's standalone build | `terminal/static/vendor/lightweight-charts.standalone.production.js` | Apache-2.0 | `terminal/static/vendor/LICENSE-lightweight-charts`, attribution notice in `terminal/static/vendor/NOTICE-lightweight-charts` |
| Inter (variable, latin subset, from `@fontsource-variable/inter` 5.3.0) | `terminal/static/vendor/fonts/inter.woff2` | SIL Open Font License 1.1 | `terminal/static/vendor/fonts/LICENSE-inter` |
| JetBrains Mono (variable, latin subset, from `@fontsource-variable/jetbrains-mono` 5.3.0) | `terminal/static/vendor/fonts/jetbrains-mono.woff2` | SIL Open Font License 1.1 | `terminal/static/vendor/fonts/LICENSE-jetbrains-mono` |
| Simple Icons brand marks (two pinned commits, path data only) | `terminal/static/vendor/asset-identities/company-glyphs.js`, `company-manifest.json` | CC0 1.0 for the icon data | `terminal/static/vendor/asset-identities/LICENSE-simple-icons.md` |
| cryptocurrency-icons (spothq, one pinned commit, twenty coin marks, lightly adapted) | `terminal/static/vendor/asset-identities/icons.js`, `manifest.json` | CC0 1.0 | `terminal/static/vendor/asset-identities/LICENSE-cryptocurrency-icons.md` |
| Simple Icons brand marks embedded in the architecture diagram (one pinned commit, path data only) | `ops/diagrams/icons.json`, rebuilt by `ops/diagrams/vendor_icons.py`, drawn into `docs/architecture/diagrams/architecture.svg` | CC0 1.0 for the icon data | The same text as `terminal/static/vendor/asset-identities/LICENSE-simple-icons.md` |
| `design-review` skill, adapted from Anthropic's `frontend-design` skill (`github.com/anthropics/skills`) | `.claude/skills/design-review/SKILL.md` | Apache-2.0 | `.claude/skills/design-review/LICENSE.txt` |
| `recon-break` skill, adapted from the `gl-recon`, `break-trace` and `nav-tieout` skills in Anthropic's financial-services plugins (`github.com/anthropics/financial-services`) | `.claude/skills/recon-break/SKILL.md` | Apache-2.0 | `.claude/skills/recon-break/LICENSE.txt` |

## Trademarks

CC0 covers the icon data only. Company, product, fund-issuer and coin marks stay the trademarks of their owners.
They are used only to name the company, service or asset shown, and imply no affiliation or endorsement. No Google
Cloud product icon is bundled. More detail: `terminal/static/vendor/README.md` and
`terminal/static/vendor/asset-identities/README.md`.

## Not vendored

Python and Node dependencies are installed from their registries (`requirements*.txt`, `requirements*.lock`) and are
not copied into this repository; each carries its own licence.

## Data

Small recorded samples of public market data sit under `tests/fixtures/` and `terminal/static/fixtures/` so the
tests can run offline. They remain subject to the terms of the vendors they came from; see
[`docs/PUBLIC-SNAPSHOT.md`](docs/PUBLIC-SNAPSHOT.md).
