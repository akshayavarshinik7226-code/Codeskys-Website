# Codeskys pipelines — `codeskys.yml`

Save the file in **Project → Pipelines** (it is validated on save). Every job runs on the host's pipeline
runner (`infra/pipelines/runner.py`) in a throwaway container: non-root (`nobody`), no Linux
capabilities, read-only root filesystem, memory/CPU/process limits, killed at its timeout. The Codeskys
website never runs your commands. Examples: [`pipelines/`](pipelines/).

```yaml
version: 1                      # required
on:
  push: {branches: [main, "release/*"]}   # run on these pushes (then deploy from a deploy job, not directly)
  pull_request: {branches: [main]}         # GitHub PRs into these branches (not from forks)
  manual: true                             # "Run pipeline" button (default true)
  schedule: "0 3 * * *"                    # cron, at most every 5 minutes, UTC
variables: {NODE_ENV: test}                # plain values for every job
cache: true                                # per-project dependency cache at /cache (npm, pip, yarn already use it)
defaults: {image: node:20-alpine, timeout: 600, memory_mb: 1024}
jobs:
  install:
    stage: build                           # build | test | scan | deploy | custom
    image: node:20-alpine                  # must be in the server's allow-list (shown on the page)
    run: ["npm ci"]
  test:
    stage: test
    needs: [install]                       # the jobs of one run share /workspace; independent jobs run in parallel
    run: ["npm test"]
    retries: 1                             # 0–3 automatic re-runs on failure
    timeout: 900                           # seconds, 10–3600
  audit:
    stage: scan
    needs: [install]
    run: ["npm audit --audit-level=high"]
    allow_failure: true                    # reported, does not fail the run
  build:
    stage: build
    needs: [test]
    run: ["npm run build"]
    artifacts: [dist]                      # downloadable for KOVA_PIPELINE_ARTIFACT_DAYS (7)
    secrets: [SENTRY_TOKEN]                # Project → Pipelines → secrets; masked as *** in logs
    branches: [main]                       # skip this job on other branches
  production:
    stage: deploy
    needs: [build]
    deploy: true                           # deploys this commit with the project's normal build settings
    environment: production                # production | preview
    approval: true                         # waits for a project admin (production) or developer (preview)
```

Behaviour

* A run downloads the commit once (GitHub / GitLab archive, with the linked account's token for private
  repositories) and gives it to the first job; later jobs of the run see the same `/workspace`.
* `network: false` on a job runs it without network access.
* Failure of a job skips everything that `needs` it; the run fails, the owner is notified and
  `pipeline.failed` is sent to outgoing webhooks and event functions. Success sends `pipeline.succeeded`.
* With a linked Git account the commit gets a `codeskys/pipeline` status on GitHub or GitLab.
* Runs can be cancelled (running containers are killed) and failed runs re-run (failed, cancelled and
  skipped jobs only). Runs older than `KOVA_PIPELINE_RUN_TIMEOUT` (2 h) are stopped.
* At most `KOVA_PIPELINE_PARALLEL` (2) jobs of a project run at once; the runner has its own slot limit.
* Pull-request runs never execute `environment: production` deploy jobs.

Server set-up: `infra/pipelines/README.md`.
