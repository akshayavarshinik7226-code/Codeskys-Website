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
