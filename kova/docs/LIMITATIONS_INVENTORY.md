# Codeskys limitation inventory — 2 December 2026

Sources: `grep` of `kova/static/js/app.js` and `kova/*.py` for "not available / not implemented / requires
integration / not configured / coming soon / placeholder / …", every project tab and Platform page opened in
Chrome on live codeskys.com (V4, 2 Dec 12:57–13:10 UTC) and locally, and `UPGRADE_TRACKER.md`.

Status words: **Live** = working on codeskys.com and tested there on 2 Dec · **Local** = built and tested end
to end locally, not yet released · **Needs host service** = code done and tested locally; the service it
drives is not running on the VPS (one-time setup, owner approval) · **Partial** · **Not built**.

## Legitimate messages (kept — not limitations)

Validation (`Python 3.7 is not available`, `Encrypted archives are not supported`, placeholder e-mail
addresses refused), permission and ownership notices, student-safe error text (`security.for_student`),
payment states (`Payments are not configured yet` when keys are absent, `Net Banking is not available for your
account`), deploy diagnosis advice (`"x" is imported but not installed`), and the honest "Collecting data" /
"Metrics collector offline" states of the compute page.

## Feature inventory

| # | Feature | Previous limitation | Root cause | Status now | What unblocks the rest |
|---|---|---|---|---|---|
| 1 | Cloud compute (live usage) | "Actual CPU and memory consumption is only available when the provider exposes metrics" | No collector on the host; page never read metrics | **Local** (9f2426e): CPU of allocation, memory, disk, network rates, uptime, restarts, health, processes, peaks, graphs, 15 s refresh; limits verified enforced by Docker on all 5 live apps | Install `infra/metrics/collector.py` as a systemd service + `KOVA_METRICS_INGEST_TOKEN` |
| 2 | Database tab | Generic "Requires integration" card | Tab not wired to the V4 databases UI | **Local** (c429861) tab shows the real UI | `infra/dbservice` (PG+pgvector, MySQL, MariaDB, MongoDB, Redis) + one firewall rule per engine port |
| 3 | Data & storage tab (buckets, volumes) | Generic card | Same | **Local** tab shows real UI | `infra/storage` Garage + firewall tcp 3900; `KOVA_VOLUMES=1` + `infra/volumes` agent |
| 4 | Functions tab | Generic card | Same | **Local** tab shows real UI | `infra/functions` runner (systemd) + token |
| 5 | Pipelines (runs) | "no pipeline runner is configured" | Runner not installed | Config validation **Live**; runs **Needs host service** | `infra/pipelines` runner + firewall drop rule for its subnet + allowed images pulled |
| 6 | Observability tab | "Not yet collected: traces, latency, traffic, CPU or memory" | Tab not wired to monitoring | **Local**: uptime/latency/traffic/alerts card + link to live compute | Collector (row 1) |
| 7 | Edge network tab | "Global content delivery … Requires integration" | No CDN (correct) — card implied one was coming | **Local**: honest single-server routing/HTTPS card; compression, image resizing, cache purge **Live** for uploaded sites | A real CDN needs a provider + DNS delegation (cost) — not claimed |
| 8 | Platform features page | Fixed labels ("AI gateway: Not implemented yet") | Hard-coded list | **Local**: states come from `/api/platform/status` capabilities | — |
| 9 | AI gateway | "AI is not set up on this server" | No provider configured | **Needs host service** (gateway built, off) | An AI provider. A local model (Ollama) needs ~4–8 GB RAM: **not feasible on this 8 GB VPS** next to production; a paid API needs owner approval |
| 10 | Build runners | Page notes a coding-agent runner is not implemented | Out of scope of build workers | Build workers, queue, cancel, redeploy, logs, timeouts, durations **Live**; AI coding agents **Not built** | Development (needs isolated workspaces) |
| 11 | Visitor / request analytics for apps | Counted only for uploaded sites and functions | Apps are served by Coolify's Traefik; its access logs are not collected | **Partial** | Enable Traefik JSON access log + host log shipper (same pattern as the collector) |
| 12 | Runtime application logs | "The app's own output is not available to Codeskys" | Coolify token lacks `read:sensitive` | **Partial** (build logs Live) | Coolify token with `read:sensitive` (owner action in Coolify) |
| 13 | Dependency / container vulnerability scanning | Not built | No scanner | **Not built** | Trivy (open source) on the host or in the pipeline runner; ~200 MB disk |
| 14 | Persistent volumes on Coolify apps | Behind `KOVA_VOLUMES` | Coolify volume path not tested | **Needs host service** + test | Agent + one real Coolify deployment test |
| 15 | Preview deployments from PRs, blue-green, canary | Not built (staging Coolify) | Needs a second app slot / staging Coolify | **Not built** | Staging Coolify on this VPS (RAM ~1 GB) or a second server |
| 16 | Organizations above teams | Not built | — | **Not built** | Development |
| 17 | Message queues / background workers for customer apps | Not built | — | **Not built** | Redis (row 2) + development |
| 18 | Developer workspace (browser IDE) | Not built | — | **Not built** | Isolated workspace containers; RAM per active user |
| 19 | Platform backups | Timer not installed | Host service | **Needs host service** | `infra/platform` timer + off-site target |
| 20 | Docker address pools | 31 pools, 20 used | Default daemon setting | Blocker for growth | `default-address-pools` /24s in daemon.json (`live-restore` is on, so running containers keep running) |

Live and verified on codeskys.com (2 Dec): deployments from GitHub, build logs, environment variables, uptime
monitoring, edge cache purge, pipeline validation, forms with files, teams, project sharing and roles, API
tokens, billing/usage view, two-step sign-in, sessions, admin two-step reset, institutions/cohorts/assignments,
admin panel tabs, public status page.

## Counts (features in the table above, honest)

* Live and verified in production: rows 7 (edge, uploads part), 10 (build workers part) and the list above.
* Built and verified locally, waiting for release: 1, 2, 3, 4, 6, 7, 8 (7 items).
* Built, needs a host service on the VPS: 2, 3, 4, 5, 9, 14, 19 (database, storage, volumes, functions,
  pipeline runs, AI, backups).
* Partial: 11, 12.
* Not built: 13, 15, 16, 17, 18 and AI coding agents.

## Proposed host-service rollout (needs owner approval; staging first)

Capacity on 2 Dec: 4 CPU, 7.9 GB RAM (5.4 GB available), 155 GB disk free, 20 of 31 Docker address pools used.

| Order | Service | Memory cap | One-time host change |
|---|---|---|---|
| 1 | Metrics collector | ~30 MB | systemd unit; token in website env |
| 2 | Docker address pools | — | `default-address-pools` in daemon.json + daemon restart (live-restore keeps containers up) |
| 3 | PostgreSQL + pgvector, Redis | 512 MB + 256 MB | compose profile; firewall ACCEPT for their bridge ports from student networks |
| 4 | Garage object storage | 256 MB | compose; firewall tcp 3900 |
| 5 | Function runner | per call ≤ 1 GB, 1–2 at a time | systemd unit bound to docker0 |
| 6 | Volume agent | ~30 MB | systemd timer; `KOVA_VOLUMES=1` |
| 7 | MySQL, MariaDB, MongoDB | 512 + 512 + 768 MB | same as 3 — only if the RAM headroom after 1–6 stays above 2 GB |
| 8 | Pipeline runner | per job ≤ `memory_mb`, 1 at a time | systemd + firewall DROP for its subnet; pull allowed images (~1.5 GB disk) |

Not proposed on this VPS: a local AI model (RAM), a CDN (needs a provider), blue-green/canary (needs a staging
Coolify or second server).
