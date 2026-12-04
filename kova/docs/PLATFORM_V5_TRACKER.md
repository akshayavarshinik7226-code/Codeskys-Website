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
| 1 | Finish MariaDB + Gradio/Streamlit; full test suite; staging image of the branch on the VPS; migrations on a copy of prod DB; browser check of staging; cutover kit `/root/pre-v5a` | 7, 13, 14, 15, 23 (activation), 31 | in progress |
| 2 | Production cutover A (owner approval): release branch → live databases, storage, functions, pipelines, compute, observability | 12–15, 8, 23 | waiting for batch 1 |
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
