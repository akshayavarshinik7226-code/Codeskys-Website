# Capacity and cost — how to size Codeskys for a cohort

**Measure, don't guess.** Admin → Platform → **Server & capacity** reads the real CPU, memory and
disk of the machine Codeskys runs on and computes the estimates below from them. Run it on the VPS
before admitting a cohort. Nothing here assumes 20,000 simultaneous builds or apps — one VPS cannot
do that, and Codeskys does not promise it.

## Formulas used (from `kova/sysmetrics.py`)

* Reserved for OS + Docker + Coolify + proxy + Codeskys: **1.5 GB**
* Concurrent builds = min(cores − 1, (RAM − 1.5 GB) ÷ 1.5 GB), at least 1
* Container apps at full limit = (RAM − 1.5 GB) ÷ per-app limit (`KOVA_BUILD_MEMORY`, default 512 MB)
* Container apps, typical = (RAM − 1.5 GB) ÷ 160 MB actually used by a small idle app
* Static sites = 80 % of free disk ÷ max(5 MB, measured average site)

## Worked examples (estimates, default limits 512 MB / 0.5 CPU)

| Server (disk mostly free) | Concurrent builds | Container apps (full limit) | Container apps (typical) | Static sites by disk (5 MB each) |
|---|---|---|---|---|
| 2 vCPU / 4 GB / 80 GB | 1 | 5 | 16 | ≈ 13,000 |
| 4 vCPU / 8 GB / 160 GB | 3 | 13 | 41 | ≈ 26,000 |
| 8 vCPU / 16 GB / 320 GB | 7 | 29 | 92 | ≈ 52,000 |

The sandbox used for this work measured 2 cores / 7.8 GB → 1 build, 12 apps at full limit, 40 typical.

## What this means for 20,000 registered students

* **Registrations are not the bottleneck** — accounts and projects are rows in SQLite.
* **Container apps are.** With a 24-hour lifetime, an 8 GB server sustains roughly 13–41 live
  container apps at once. A cohort deploying in the same week needs either (a) most students on
  **static hosting** (ZIP upload or static presets — no container, near-zero RAM), (b) shorter
  lifetimes, or (c) more Coolify servers.
* **Builds queue.** Builds run one at a time per spare core; at ~2–5 minutes each, one build slot
  handles roughly 12–30 builds per hour. A deadline-day spike of 2,000 builds needs ~5–10 build
  slots or a staggered schedule.
* **Static sites** are limited by request throughput and bandwidth (Flask serving with
  precompressed files), not RAM. For very high traffic, put a caching proxy in front.

## Bottlenecks in order

1. RAM for container apps → static-first policy, expiry, more servers.
2. Build CPU → more workers on bigger machines (`python manage.py worker`, one per slot).
3. SQLite write concurrency → Postgres before running several web processes.
4. Single server = single point of failure → backups now, second server later.

## Cost

* This upgrade activates **no paid service**. Everything runs on the existing VPS with open-source
  components (Coolify, Docker, Flask, SQLite).
* Static hosting costs nothing per site beyond disk; it is the cheapest way to serve a cohort.
* Scaling cost is driven by RAM for container apps. Compare current VPS prices from your provider
  for 8 GB and 16 GB plans; prices change, so they are not quoted here.
* Bandwidth: check the VPS plan's transfer allowance against expected site traffic.

## V4 additions (30 Nov 2026) — what the new services cost to run

All memory figures are the `mem_limit` defaults in the compose files (overridable by the variable shown), **not measurements on the VPS** (none of these
services runs there yet). Every service is optional and starts only when its compose profile is enabled.

| Service | Memory limit in its compose file | Disk | Scales with |
|---|---|---|---|
| Shared PostgreSQL 16 + pgvector (`infra/dbservice`, profile `postgres`) | 512 MB (`PG_MEMORY`) | per-tenant quota (`KOVA_DBSERVICE_QUOTA_MB`) × tenants | databases created, not students |
| Shared MariaDB / MySQL (profile `mysql`) | 512 MB (`MYSQL_MEMORY`) | same | same |
| Shared Redis 7 (profile `redis`) | 384 MB (`REDIS_MEMORY`) | AOF | keys |
| Shared MongoDB 7 (profile `mongo`) | 768 MB (`MONGO_MEMORY`) | same quota rule | same |
| Garage object storage (`infra/storage`) | 256 MB (`GARAGE_MEMORY`) | bucket quotas | stored bytes |
| Function runner (`infra/functions`) | runner ~50 MB + one container per running invocation (32 MB up to the plan cap: 128 MB free, 512 MB pro, 1024 MB team) | none | concurrent invocations (per-function limit) |
| Metrics collector (`infra/metrics`) | < 30 MB (one `docker stats` per minute) | none | containers |
| Website additions (monitoring sweep, image/compression cache) | in the website process | site cache ≈ sum of compressed text + image variants of **current** deployments only (old ones are swept) | live uploaded sites |

### 20,000 registered students

Registration costs a database row; what costs resources is **concurrent activity**. With the V4 limits:

* Builds are admission-controlled per owner (free plan: 1 at a time, 300 build minutes / 30 days); the
  server-wide build limit is still the `concurrent_builds` estimate above.
* Free projects live 24 hours, so running containers ≈ students who deployed in the last day, not
  registered students. Size the VPS from the Server & capacity page using that number.
* Uptime probes: one GET per live deployment per 5 minutes (e.g. 2,000 live apps ≈ 7 requests/s from the
  website, 8 in parallel, 10 s timeout) — raise `KOVA_MONITOR_INTERVAL` if that is too much.
* Bulk onboarding: 1,000 students per CSV call; each new account costs one password hash (tens of ms),
  so 20,000 accounts are about 20 calls of under a minute each. **Not timed on the VPS.**
* The control plane is one SQLite database; the new tables are indexed on their lookup columns
  (memberships, submissions, metrics by project and time). No load test has been run: see
  `REMAINING_REQUIREMENTS.md`.
