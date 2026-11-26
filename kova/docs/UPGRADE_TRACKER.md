# Codeskys platform upgrade v2 — tracker and feature completion matrix

Branch `feature/platform-upgrade-v2`, started 26 November 2026 from `main` @ `690bd96`.
This file is the resume point if work is interrupted. Update it with every change.

## Ground rules kept

* **Codeskys never executes repository code itself.** Real builds run only on Coolify through the
  compose file Codeskys generates (`composegen`, `buildpolicy`). ZIP uploads are *files*, never run.
* Everything is additive: one new forward-only migration (7), every existing row keeps its old
  behaviour (`source='git'`, `scope='full'`, empty snapshots). Billing code is untouched.
* No production server, container, DNS or data was touched. No paid service was activated.
* A simulated build is never shown as real (unchanged).

## Progress

| Phase | State | Notes |
|---|---|---|
| 1 Audit | done | Baseline: 328 tests passing on `main`. Repo has `kova/` only — `ops/`, `forgeops/`, `instance/` named in the brief are **not in this repository** (they live on the owner's PC / VPS). |
| 2 Bug fixes & hardening | done | see "Bugs fixed" |
| 3 Import & detection | done | analyzer, Bitbucket, GitLab/Bitbucket build contexts, ZIP |
| 4 Build & deploy engine | partial | new presets; static engine; build engine itself unchanged (Coolify) |
| 5 Previews/history/rollback | partial | config snapshots, compare, instant static rollback; PR previews not built |
| 6 Env/secrets/domains/SSL | partial | log redaction, subdomain squatting fix; SSL is Coolify/Traefik's |
| 7 Static hosting | done | atomic artifacts, rules, gzip, ETag, cache, SPA, 404, sandbox |
| 8 DB/storage/functions | not started | needs infrastructure decisions — see dependencies |
| 9 Monitoring/logs/diagnosis | done (host level) | per-app metrics need Coolify/cAdvisor |
| 10 Scaling | partial | capacity estimates; quotas as before |
| 11 CLI/API/webhooks | done | CLI, scoped tokens, OpenAPI, /api/v1, outgoing webhooks |
| 12 Teams/dev tools | not started | |
| 13 Dashboard/admin | done for the above | |
| 14 Tests | done | 387 tests + 387 subtests passing |
| 15 Release prep | done (docs) | `docs/RELEASE_V2.md`; not deployed |

## Bugs fixed (existing code)

1. **GitLab commits were looked up on GitHub.** `engine.resolve_commit` ignored the provider, so every
   GitLab deploy got a random placeholder commit. Fixed (`provider=project.git_provider`).
2. **A real build could receive a made-up commit SHA.** When the provider was unreachable,
   `resolve_commit` returned random hex even for Coolify builds, which then failed later with a
   confusing Docker error. Real builds now refuse up front with a clear message.
3. **System subdomain squatting.** A student could attach `anything.codeskys.com` as a "custom
   domain"; creating a project with that slug later crashed with HTTP 500 (UNIQUE constraint).
   Custom domains under the system/static domains are refused, and slugs skip taken hostnames.

## Feature completion matrix

Legend: **IV** implemented and verified (automated tests and/or real run) · **IU** implemented,
not fully verified (needs live infrastructure) · **P** partially implemented · **B** blocked by
infrastructure · **N** not implemented. "pre" = existed before v2.

### §4 Universal project import
| Feature | Status | Evidence |
|---|---|---|
| GitHub import (public/private browse) | IV pre | test_providers |
| GitLab import | IV pre | test_providers; **build context now allowed** (test_composegen) |
| Bitbucket import (public) | IU | `gitinfo._inspect_bitbucket`, test_analyzer (mocked API); real Bitbucket not reachable from the build sandbox |
| Bitbucket private / OAuth | N | needs a Bitbucket OAuth consumer |
| Public repository deploy | IV pre | |
| Private repository deploy | B pre | Coolify build needs a read-only clone path (unchanged decision) |
| ZIP upload | IV | test_static_hosting, test_cli, browser run |
| Drag-and-drop upload | IV | dashboard "Upload a ZIP" tab, browser run |
| Branch selection | IV pre | |
| Commit selection | P | redeploy/rollback pin a commit; no free-form commit picker in UI |
| Monorepo / nested apps / multiple apps | IV | analyzer `test_monorepo_with_workspaces_and_nested_apps` |
| Configurable root directory | IV pre | (now auto-filled from analysis) |
| Webhook sync / auto redeploy | IV pre | GitHub + GitLab; Bitbucket webhooks **N** |
| Manual redeploy | IV pre | |
| Secure credential management | IV pre | Fernet-encrypted tokens |
| ZIP traversal / bomb / symlink / special-file protection | IV | `ArchiveSafety` tests |

### §5 Framework detection — see `FRAMEWORK_MATRIX.md`
Detection of language, framework, package manager (npm/yarn/pnpm, bun noted), runtime version
(.nvmrc, engines, .python-version, runtime.txt), install/build/start commands, port, output dir,
static vs dynamic, databases, required env vars (`.env.example`), workers, persistent storage,
compose services, user overrides (all fields editable), ambiguity → `needs_confirmation`: **IV**
(test_analyzer, 15 tests + 26 subtests). Health-check path: always `/` (**P**).

### §6 Build engine
| Feature | Status |
|---|---|
| Dockerfile generation (18 presets), existing Dockerfile support, multi-stage, policy checks | IV pre (+5 presets) |
| Build/runtime env vars, cancellation, timeout, retry, queue, cleanup | IV pre |
| Per-user build concurrency | P pre (plan `concurrent` value is informational) |
| Dependency/layer caching, image lifecycle | B — Coolify/BuildKit on the VPS |
| Build reproducibility | P — builds pinned to a 40-hex commit; base images pinned by tag, not digest |
| Isolation (no docker socket, no host network, unprivileged) | IV pre (policy) / IU live |

### §7 Deployment engine
| Feature | Status |
|---|---|
| Static deployment without container | **IV new** (`statichost`) |
| Full-stack/backend/container via Coolify | IU pre (mock Coolify only; live run pending) |
| Multi-service / Docker Compose apps | N — refused by design: Coolify attaches every network to every container |
| Background workers, scheduled services | N |
| WebSockets | IU — proxied by Coolify/Traefik on the app port |
| Auto subdomain, custom domains, HTTPS | IU pre (Coolify/Traefik) |
| Health-check validation, restart/stop/start, cancel, delete, expiry | IV pre (mock) |
| Previous healthy deployment kept on failure | IV pre (Coolify "previous version still running"); static: failed upload never touches the live version (IV) |
| Zero-downtime / blue-green / rolling | P — static: atomic swap (IV); containers: Coolify restart (not zero-downtime) |
| Auto rollback after failed health check | P — previous version keeps serving; no automatic re-promote |

### §8 Previews
Preview target + history **IV pre**; per-branch deploy **IV pre**; **PR preview deployments,
preview expiry per environment, preview protection, preview→production promotion as a separate
flow: N** (promote exists for any ready deployment).

### §9 History & rollback
History, timestamps, duration, author, status **IV pre**; **config snapshots + compare IV new**
(`/api/deployments/<a>/compare/<b>`); one-click rollback **IV** (static instant, Coolify rebuild);
immutable artifacts **IV for static** (retention `KOVA_ARTIFACT_RETENTION`); rollback never touches
databases (there are none managed).

### §10 Environment variables and secrets
Project-level vars, production/preview targets, encryption at rest, masking, reveal-with-audit,
bulk `.env` import **IV pre**. **Secret redaction in logs, API responses and downloads IV new**
(`logsafety`, test_logs_diagnosis). Rotation = overwrite (P). Service-level, build-vs-runtime split,
required-variable validation, precedence rules: **N** (required vars are *shown* by the analyzer).

### §11 Static hosting
All **IV new** (test_static_hosting): no container per site, SPA fallback, `_redirects` (301/302/
200 rewrite/404/410, splats, placeholders), `_headers`, custom 404, gzip (precompressed), ETag/304,
Cache-Control (immutable for hashed assets), atomic deploys, instant rollback, retention.
Brotli **N** (not in the stdlib); image optimisation/resizing/WebP/AVIF **N**; CDN **B** (one
server — not described as a CDN anywhere). Optional separate site domain `KOVA_STATIC_SITES_DOMAIN`
**IV** in tests, **B** live (wildcard DNS + proxy route).

### §12 Serverless functions — **N**. §13 Managed databases — **N**. §14 Object storage/volumes — **N**.
All three need infrastructure that does not exist yet (sandboxed runtime; shared Postgres/Redis with
per-tenant credentials and backups; storage service). Not started rather than faked.

### §15 Forms
Project forms, validation, rate limit, honeypot, CSV export (formula-safe), dashboard **IV pre**.
Email notifications, file attachments, webhooks for submissions: **N**.

### §16 Logs and diagnosis
Live build logs **IV pre**; **search, level filter, download, secret redaction, rule-based
diagnosis (27 rules: dependencies, lockfile, runtime version, missing scripts, memory, timeouts,
ports/localhost binding, health check, env vars, database on localhost, permissions, framework
config, TypeScript, git, upload, engine) IV new**. Runtime app logs: IU pre (Coolify needs
`read:sensitive`). Function/database logs: N. AI assistance: N (not simulated).

### §17 Monitoring
**Host CPU/RAM/disk/load/uptime, platform counts, storage use, queue depth, alerts, 24 h history
(1 sample/min, 7-day retention) IV new** (test_sysmetrics, browser run). Per-app CPU/RAM/network,
request counts, response times, error rates, bandwidth: **B** (needs cAdvisor/Traefik metrics).

### §18 Domains and SSL — automatic subdomains, custom domains, TXT+CNAME verification, primary
domain, removal, conflicts **IV pre**; system-subdomain squatting **fixed IV**; certificate issuance
and renewal **IU** (Traefik/Coolify `tlsask`); wildcard certs, SSL status monitoring **N**.

### §19 Scaling — per-app CPU/RAM limits **IV pre**, plan project limits **IV pre**, expiry and
cleanup **IV pre**, static artifact retention **IV new**, capacity estimates **IV new**. Sleep/wake,
scale-to-zero, admission control by live capacity, horizontal scaling: **N**.

### §20 Security — see `SECURITY_AUDIT_V2.md`.

### §21 CLI and API
**CLI** (`kova/cli/codeskys.py`, stdlib only): login, logout, whoami, init (incl. create with
detection), projects, status, deploy (Git or zip a folder), logs (follow), redeploy, rollback, env
list/set/rm, domains list/add/verify/rm, stop/start/restart, delete — **IV** against a real HTTP
server (test_cli). **Scoped tokens** (full / deploy / read) **IV**. **OpenAPI 3.1** generated from
routes (`/api/openapi.json`, `docs/openapi.json`) **IV**. **`/api/v1` versioning IV**. API rate
limiting: P (deploy, login, analyze, upload buckets only).

### §22 Notifications and webhooks — in-app notifications **IV pre**; **outgoing webhooks:
deploy.started/ready/failed/cancelled/expired + ping, HMAC-SHA256 signing with timestamp,
retries (4 attempts, backoff), delivery history, pause/delete, SSRF guard IV new**. Email
notifications **B** (no mail provider configured). Downtime/SSL/billing alerts: N.

### §23 Teams — **N** (existing single-owner + admin model kept).
### §24 Browser editor / AI — **N**.
### §25 Dashboard — new screens for everything above **IV** (browser run, no console errors).
Mobile layout of new screens: not separately checked.
### §26 Billing — **unchanged**; existing Razorpay test-mode code and prices untouched. Entitlement
expansion: N.
### §27 Admin — new "Server & capacity" tab **IV**; other admin items pre-existing.
### §28 Cost optimisation — static sites without containers **IV**; see `CAPACITY_AND_COST.md`.

## Next steps (in order of value)

1. Live Coolify run with a dedicated public test repo (the long-standing open item), then
   `tests/e2e/framework_builds.py` on the VPS for all 18 presets.
2. Route `*.<static sites domain>` to Codeskys in the proxy and set `KOVA_STATIC_SITES_DOMAIN`.
3. Mail provider → email notifications and password reset.
4. Shared Postgres with per-project databases/users (§13), then preview environments per PR.
