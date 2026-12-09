# Codeskys V5 — complete deployment platform programme (brief of 4 Dec 2026)

**This file is the resume point for the V5 programme.** Branch `feature/platform-upgrade-v4` (continued; V4
is on `main` and live). Earlier trackers: `UPGRADE_TRACKER.md` (V4 rows), `LIMITATIONS_INVENTORY.md`.

Status words: **LIVE** (on codeskys.com, verified there) · **STAGED** (on the branch, verified locally or on
staging, not released) · **HOST READY** (VPS service running, website code not yet released) · **PARTIAL** ·
**NOT BUILT** · **INFEASIBLE HERE** (needs infrastructure this VPS cannot provide; stated, not advertised).

## State recovered 4 Dec 2026 05:33 UTC

* Production: website + coolify-gw `bf4da1a5` (= main `ed33e6c`, schema 27). 4 CPU, 7.9 GB RAM (5.0 GB
  available), 152 GB disk free, 24 Docker networks.
* Host services from the approved 3 Dec rollout are **running**: codeskys-pg (pgvector), -mysql 8.4,
  -mariadb 11.4, -redis, -mongo, -garage; systemd codeskys-metrics, -functions, -pipelines, -volumes.timer.
* Website code that uses them (9f2426e compute, c429861 tabs, f66d9b3… infra kit) is on the branch only →
  the live site still shows the "requires integration" cards. **Releasing the branch is the largest single
  step in this brief.**
* Uncommitted at session start: MariaDB engine (migration 29) and Gradio `requests` fix → batch 1.

## Batches (in order; each ends with tests + a commit; production steps need owner approval)

| # | Batch | Sections | Status |
|---|---|---|---|
| 1 | Finish MariaDB + Gradio/Streamlit; full test suite; staging image of the branch on the VPS; migrations on a copy of prod DB; browser check of staging; cutover kit `/root/pre-v5a` | 7, 13, 14, 15, 23 (activation), 31 | **done 4 Dec 06:11** (runner image bug found + fixed) |
| 2 | Production cutover A (owner approval): release branch → live databases, storage, functions, pipelines, compute, observability | 12–15, 8, 23 | **LIVE 8 Dec 00:54 UTC**; public storage endpoint 9 Dec 10:52; live QA PASS, cleaned up |
| 3 | Deployment correctness: success only after health check + public URL check; cancel/retry/rollback/compare; stage timeline with queue/build/deploy durations; log search + download | 6 | NOT BUILT (parts LIVE) |
| 4 | Dashboard redesign: shell, navigation, tables (search/filter/paging), skeletons, empty states, toasts, mobile nav; project overview page | 2, 4 | NOT BUILT |
| 5 | Request analytics from Traefik access logs (shipper like the collector) → overview, analytics, observability | 17, 23, 4 | NOT BUILT |
| 6 | Configuration history + rollback, health-check path, monorepo root, config validation | 5 | PARTIAL |
| 7 | Security scanners (Gitleaks, Trivy, OSV-Scanner) in the pipeline runner; findings UI; headers/rate limits/IP rules/CORS per project (Traefik middlewares, detection first) | 18 | PARTIAL |
| 8 | Previews: branch/PR/manual preview apps (separate Coolify apps, no prod secrets), password protection, expiry, promotion | 9 | NOT BUILT |
| 9 | Application auth service for student apps (maintained library; separate from platform accounts) | 16 | NOT BUILT |
| 10 | Forms builder UI, env var history, domains health/expiry, activity log filters/export, docs centre, admin dashboard | 19–22, 24–26 | PARTIAL |
| 11 | Framework matrix re-run (all presets) + public-URL tests from outside the VPS; capacity test | 7, 28, 29 | PARTIAL (13/15 on 30 Nov) |
| 12 | Full browser verification with temp users; final release; report | 30–33 | — |

## Known infeasible on this single VPS (stated in the catalogue, not advertised)

* Global CDN / managed WAF / upstream DDoS protection: one server; labelled "routing, caching and delivery".
* Local AI model for coding agents: RAM (needs 4–8 GB). Paid API needs owner approval.
* Docker address pools: 31 default pools; enlarging needs a daemon restart in an approved window.

## Session log

| Date (UTC) | Commit | What |
|---|---|---|
| 4 Dec 05:33 | — | State recovered (above); tracker created |
| 4 Dec 05:50 | `4e13899` | MariaDB engine (migration 29), Gradio `requests` fix, Streamlit verified in Chrome. Real builds: Streamlit PASS, Gradio PASS. Suite 921 passed / 43 skipped. Local browser e2e 20/20 |
| 4 Dec 05:53 | — | `/root/pre-v5a/prepare.sh`: verified backup `backup-20261204T055245Z` (schema 27; 31 users, 17 projects, 20 deployments, 0 payments, 16 domains); candidate `sha256:51c09f99…` from 4e13899; staging `codeskys-stg-v5a` on a DB copy → schema 29, integrity ok, 0 FK problems, 66 tables unchanged |
| 4 Dec 05:56 | — | Staging browser check (Chrome, admin, prod data copy): 17 screens, 0 JS/API errors, 0 banner phrases |
| 4 Dec 06:00–06:10 | — | Staging with real host services (on `codeskys_edge`, as the website): 6/6 engines created → tenant client write/read OK (pgvector distance query OK) → cross-database access refused on all (Redis outside its prefix NOPERM, Mongo lists only its own) → deleted; leftovers checked 0 on every server. Bucket + signed PUT/GET URLs OK. **Function invoke FAILED: runtime images missing** |
| 4 Dec 06:05 | `6a56144` | Root cause: Coolify server setting *force Docker cleanup* 00:00 UTC removes idle images → `python:3.12-alpine`, `node:20-alpine`, pipeline images gone → every function and pipeline run fails in production too. Fix: runners re-pull (functions: fixed runtimes; pipelines: `CODESKYS_PIPELINE_IMAGES` allow-list only). 5 new tests; runner suites 40 passed |
| 4 Dec 06:11 | — | Kit ready, NOT run: `runners.sh` (+`runners-rollback.sh`), `apply.sh` (+`rollback.sh`); rollback rehearsal PASS (pre-V5a image on schema-29 copy: login + 5 API calls 200). **Awaiting owner approval** |
| 8 Dec 00:53 | — | Approved. `runners.sh`: runner fix live, python/node runtime images back |
| 8 Dec 00:54 | — | Re-tagged rollback images; `apply.sh` window 00:53:39–00:54:03 (24 s); schema 29, counts unchanged (31 users, 17 projects, 20 deployments, 0 payments, 16 domains) |
| 8 Dec 01:00–01:40 | — | Live QA (see Batch 2 result); signed URLs failed: no public S3 endpoint |
| 9 Dec 10:52 | — | Approved. `/root/pre-v5b/storage.sh`: storage.apps.codeskys.com live; signed PUT/GET from outside PASS; 5 student apps 200/307 after the Caddy restart |
| 9 Dec 11:10 | — | MariaDB + MongoDB probes PASS; cleanup (projects, bucket, function, DBs, users 34/35, staging container) |

## Batch 2 result (8–9 Dec 2026)

* **Production now:** website + coolify-gw `sha256:51c09f99…` (= `4e13899`), schema 29; runners on `6a56144` code. Rollback
  `/root/pre-v5a/rollback.sh` (reloads images from `backup-20261204T055245Z/images.tar.gz` when the nightly cleanup has
  removed the `pre-v5a-*` tags — it did once, 4→8 Dec); DB just before the switch: `backup…/kova-final.db`.
* **Storage endpoint:** `storage.apps.codeskys.com` (Caddy site block → Garage 172.17.0.1:3900) +
  `KOVA_STORAGE_S3_PUBLIC_ENDPOINT`; kit/rollback `/root/pre-v5b/storage*.sh`. Caddy has `admin off`, so config changes
  need `docker restart codeskys-caddy-1` (0.6 s measured).
* **Live QA (temp users 34 admin / 35 student, now inactive, sessions revoked):** GitHub deploy ready 72 s, public HTTPS 200;
  compute live metrics with enforced 0.5 CPU / 512 MB; all 6 engines create → read/write **from the deployed app's own
  network** → other databases refused (PG CONNECT denied, MySQL/MariaDB 1044, Redis NOPERM, Mongo Unauthorized) → delete;
  per-plan DB quota + 10/h creation limit enforced; bucket signed PUT/GET from the internet; function invoke `ok` 474 ms;
  pipeline (python:3.12-slim, 2 jobs) `success` 8 s; student → other project 404, admin API 403; free-plan redeploy after
  24 h correctly 402. Browser (installed Chrome, 36 screens student+admin): 0 JS errors, 0 failed API calls,
  0 unfinished-feature phrases. Screenshots: session scratchpad `shots-v5a/`.
* **Found, for later batches:** every screen overflows at phone width (64 px; settings 533, admin Platform 2484) → batch 4;
  project overview lacks requests/errors/uptime → batches 4–5; after a Caddy restart an expired app gives a TLS error
  instead of the expired page (on-demand TLS asks the website, which refuses expired hosts) → batch 3; project names equal
  to platform hosts (`storage`, `s3`) now skipped by automatic links (branch, not yet released).

## (done) Waiting for owner approval (batch 2) — approved 8 Dec 00:40 UTC

1. **Runner fix** — `/root/pre-v5a/runners.sh`: 2 files + 1 env line + restart of the two runner units. No user-facing downtime (function/pipeline runs are already failing).
2. **Website cutover** — `/root/pre-v5a/apply.sh`: final DB backup, MariaDB env keys, website + gateway recreated on `sha256:51c09f99…` (~10 s of website restart, as in V4: 24 s window). Student app containers not touched. Rollback: `rollback.sh` (rehearsed).
3. After both: live browser QA with temporary admin + student (deploy, database, bucket, function invoke from a deployed app), then merge to `main`.
