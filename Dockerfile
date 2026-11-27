# The production image. Cloud Build builds it for every push to main that touches a watched path (deploy.yml
# on.push.paths, ops/gcp/cd.sh), which passes the commit as DESK_COMMIT_SHA (lab/core/build_info.py, /healthz `source`).
# It runs no test suites: they run in `ci`, and the rulesets require `ci` on the release PR, the only way into main. The `docker` job in `ci`
# builds this same file with the same .dockerignore and imports the service inside the image, so code that needs
# a file the image leaves out fails in CI, not at deploy (#40, #78).
# The base is Docker Hub, not public.ecr.aws (#199: that registry's anonymous pulls 429'd CI three times on
# 2026-09-26, `toomanyrequests: Data limit exceeded`, each time fixed only by a re-run) and pinned by digest (the
# multi-arch index, so a builder picks its own platform's image), so a pull is a cache hit against a fixed layer
# rather than a fresh resolve against whichever registry is rate-limiting that day. ops/python_version.sh's
# `python:X.Y` match still reads the tag that sits next to the digest, so the Dockerfile stays the one place the
# Python minor version is set. Bump both the tag and the digest together (`skopeo inspect` or the registry API)
# when requirements.txt needs a newer Python; drifting them apart pins to the wrong image.
FROM docker.io/library/python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df AS runtime
# The apt packages are not version-pinned: Debian drops superseded versions from its mirror, so a pin breaks the build at
# the next point release. Instead the build records what it installed, every package of the image with its version, in
# /opt/apt-packages.txt (`docker run --rm <image> cat /opt/apt-packages.txt`; diff two images to see what moved).
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 tini && rm -rf /var/lib/apt/lists/* && dpkg-query -W > /opt/apt-packages.txt
WORKDIR /app
# The hashed lock (ops/deps_lock.py), not requirements.txt: every package, transitive ones too, at one version and
# its PyPI hashes, so two builds of one commit install the same bytes (ops/tests/test_deps_lock.py).
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock
COPY terminal/ ./terminal/
COPY lab/ ./lab/
# The routine jobs (terminal/scheduler.py ``routines_job``, backlog CD-1) and the hourly production alerts job
# (``alerts_job``, #454, ops/jobs/alerts.py, loaded by path), stdlib only, and the money-path list their coordination
# check reads.
COPY ops/jobs/ ./ops/jobs/
COPY ops/review_gates.py ./ops/review_gates.py
# Read-only sources of /api/system's decision journal (lab/desk/journal.py): the user's decisions and the release notes.
COPY AGENTS.md ./
COPY docs/decisions/LEDGER.md ./docs/decisions/LEDGER.md
COPY docs/releases/ ./docs/releases/
# The project wiki, served read-only by GET /api/wiki and rendered at System -> Wiki (one source: the repo's files, #2053).
COPY docs/wiki/ ./docs/wiki/
# The rendered diagrams its pages embed, served by GET /diagrams/<name>.svg (#2401).
COPY docs/architecture/diagrams/ ./docs/architecture/diagrams/
# MALLOC_ARENA_MAX: glibc gives every thread its own arena (up to 8 per core) and each keeps freed memory; the service
# runs its jobs on threads, so two arenas bound that retention (the memory holder search, 2026-10-14).
# ARROW_DEFAULT_MEMORY_POOL=system (#3449): pyarrow's wheel defaults to its bundled mimalloc, which keeps the pages of
# every parquet read and pyarrow-backed string column (and of each job thread's heap) after they are freed; neither
# malloc_trim nor release_unused hands them back, so the trader's resident set crept pass after pass. On the system pool
# they are glibc's and ``scheduler.release_memory`` trims them after every job. Offline, with production's env: the
# trader 487 -> 219 MB after ten passes (and flat), the web process 239 -> 154 MB. The frames are the same bytes.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system
# The forecast routine commits lab/forecasts/*.json to the `data` branch without a PR, never to main: the bot reads
# them at runtime (lab/predmarkets/forecast_feed.py) under the same rules, and the copy baked here from main is its fallback (as of
# the last release). This cheap check keeps an invalid pair out of the image.
RUN python3 -m lab.predmarkets.forecast_review --check
# The commit this image is built from (ops/gcp/cd.sh passes --build-arg; lab/core/build_info.py reads it for /healthz
# `source`, receipts and traces, #1605). Last, so a new commit does not invalidate the layers above. A build that names
# none leaves it empty: the service then reports `local`.
ARG DESK_COMMIT_SHA=""
ENV DESK_COMMIT_SHA=$DESK_COMMIT_SHA
EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini","-g","--"]
CMD ["python3","terminal/service.py"]
