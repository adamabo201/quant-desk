@AGENTS.md

# Claude Code on this repo
The rules, the pointer table and the research and execution rules are `AGENTS.md`, imported above. The session-start
hook (`.claude/hooks/session-start.sh`) prints the state file and the top `in-progress` issues; roles run on
their frontmatter `model:`.

## Run, test, deploy
Linux or WSL, Python 3.12. These are the suites `.github/workflows/ci.yml` runs (the source; fix this block when
it changes); other docs and role files link here instead of copying them.
```bash
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes --no-deps -r requirements-test.lock  # the hashed lock; refresh: python3 ops/deps_lock.py
.venv/bin/python -m tests.parallel --workers 8  # lab suite
.venv/bin/python -m unittest tests.terminal.test_service tests.terminal.test_replay -q  # service suite
.venv/bin/python -m tests.parallel --start ops --workers 8  # ops suite
node --test terminal/static/*-test.mjs && ruff check .  # UI suite, lint
python3 ops/check.py  # just the suites this diff needs (runs in WSL from Windows)
DESK_ENV=dev DESK_DATA_DIR=./data/dev .venv/bin/python terminal/service.py   # local terminal on :8080 (PORT overrides)
```
Deploy: PR → `develop` (green `ci` + `review-gates`) → `ops/release.sh` → `deploy.yml`. Rollback: the `deploy` skill.
