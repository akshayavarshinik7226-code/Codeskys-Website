# Enterprise platform upgrade — progress tracker

Brief: "CODESKYS — COMPLETE ENTERPRISE PLATFORM UI/UX AND FUNCTIONAL UPGRADE" (owner, 15 Dec 2026).
Rule for every item: real data or an explicit "unavailable on this server" state. No invented metrics,
findings, backups or statuses. Resume from the first unchecked item.

Branch: `feature/platform-upgrade-v4` (uncommitted, local-only programme). Run: `START-CODESKYS.bat`.
Tests: `python -m pytest -q tests` from `kova/` (baseline before this programme: 1031 passed, 0 failed).

## Audit (15 Dec 2026) — project console, `static/js/app.js`

| Section (route) | State found | Action |
|---|---|---|
| Overview (`projects/:slug`) | fake "screenshot" skeleton (`preview-thumb` bars), 8 key/values | Batch 1: operational summary |
| Reviews | **missing** | Batch 1: new backend + page |
| Data & storage (`/storage`) | object-storage card + volumes card only | Batch 1: overview, files, datasets, integrity |
| Database (`/database`) | one card (`databasesCard`) | Batch 2 |
| Functions (`/functions`) | one card | Batch 2 |
| Agent / build runners (`/agents`) | 2 stats + "Scope:" disclaimer | Batch 1: remove disclaimer; Batch 2: queue table |
| Identity & analytics (`/identity`) | 2 key/values + disclaimer | Batch 2: merge into Access management |
| Web security (`/security`) | 4 key/values + disclaimer | Batch 2: security console |
| Docs (`/docs`) | list of links only | Batch 2: remove (duplicates navigation) |
| Deployments / deployment detail | rich (logs, diagnosis) | Batch 3: comparison, artifacts, config snapshot |
| Compute / Observability | real metrics (kova.sysmetrics) | Batch 3: time-range filters |
| Environment (`/env`) | eye-icon reveal for secrets | Batch 1: explicit "Reveal" control (audited reveal kept) |
| Settings, Domains, Forms, Pipelines, DevOps, Edge | functional | Batch 3: layout pass |

Preview mechanism: the only eye icon in the console is the secret reveal on Environment variables (an audited
API call, not a configuration preview) — kept as a labelled control. "Deploy previews" are real preview
*deployments* (target=preview) and stay.

## Batch 1 — Reviews, Data & storage, Overview (15 Dec 2026)

- [x] Source snapshots: every upload deployment keeps `<dep>.snapshot.zip` (hard link; newest 5 per project;
      removed at expiry and with the project) — `uploads.keep_snapshot`, `engine.expire_deployment`.
- [x] Migration 30 `project_reviews`.
- [x] `kova/projectdata.py`: storage overview/history, file explorer, raw download (developer+, attachment,
      nosniff), integrity verify (CRC-32 + SHA-1 vs upload digest), datasets (format, rows/cols, validation,
      CRC, used-by, versions across snapshots), reviews (evidence-based severities, history, comparison).
- [x] `tests/test_projectdata.py` (12).
- [x] UI: `static/js/console.js` — shared data table (search, filters, sortable columns, pagination, expandable
      rows) used by the new pages.
- [x] UI: Reviews page (`#/projects/:slug/reviews`): severity KPIs, project facts, comparison with the previous
      review (new / resolved / unchanged), findings table with evidence + recommendation, passed checks, history.
- [x] UI: Data & storage tabs (Overview · Files · Datasets · Persistent volumes · Object storage · Databases).
- [x] UI: Overview operational summary (KPIs: application, deployment success, review findings, stored data;
      configuration grid: root, start command, port, resources). Fake thumbnail and its CSS removed.
- [x] UI: removed the "Scope:" disclaimer on Build runners; removed the link-only Documentation page.
- [x] UI: Environment secret reveal is a labelled "Reveal" control (audited API, kept).
- [x] Browser check (system Edge via Playwright, desktop 1440 + phone 390): no JS errors, no horizontal
      scroll; review run, finding expand, folder navigation, cross-folder search, sort, integrity verify, dataset
      expand all exercised on nexora-master (admin) and orbitops (candidate).
- [ ] Full suite after Batch 1 (running at hand-off; see the result in the final report).

Known gaps in Batch 1: deployments made before 15 Dec 19:25 have no snapshot (ORBITOPS #1 shows "no stored
source" until its next upload); identical "Build or runtime warning" findings are listed one per warning.

## Batch 2 — Infrastructure consoles, high-density redesign (15 Dec 2026)

Brief: "HIGH-FIDELITY ENTERPRISE UI/UX IMPLEMENTATION" (owner, 15 Dec 2026; reference images were not delivered, the
owner's written specs were used). Ten modules in one design language: `static/js/modules.js` + `static/css/modules.css`.

- [x] Migration 31 `edge_requests` + `kova/infra.py`: per-request log of everything Codeskys serves for a project
      (uploaded sites, HTTP functions): status, server time, bytes, encoding, cache outcome, masked client (/24), agent
      class; 14 days / 20,000 rows per project (retention in `monitor.sweep`).
- [x] Detection rules (traversal, SQLi, command injection, XSS, secret/admin probes, scanner UAs) — detect only; the
      console states there is no WAF/blocking.
- [x] Database studio API: SQLite files in the stored deployment (by magic bytes): schema/FKs/indexes/row counts,
      read-only SQL (immutable copy, authorizer = reads only, no ATTACH, 4 s, 1,000 rows), query plan. Developer+.
- [x] Runners API: worker / Docker engine / pipeline runner / function runner state, project job queue, per-stage
      timing from deploy logs, host CPU/memory samples (percentages).
- [x] `tests/test_infra.py` (12).
- [x] UI: Edge network (dot-matrix world map from Natural Earth via `static/js/worldmap.js`, origin from server
      time zone, regional latency = measured locations only, traffic/latency/bandwidth charts, status/cache/clients,
      top paths, `_redirects` rules, TLS, live request log with drawer).
- [x] UI: Web security (threat timeline, severity, firewall state, rules table, flagged-request inspection drawer,
      top clients, applied response headers, posture checklist, review findings).
- [x] UI: Database studio (explorer tree, highlighted SQL editor with history/format/Ctrl+Enter, resizable splits,
      results / plan / ER diagram / DDL, DB facts); managed-database card kept below.
- [x] UI: Data & storage overview (directory tree + explorer + type distribution, growth, disk, artifacts); other tabs kept.
- [x] UI: Pipelines (codeskys.yml job DAG, executed deployment pipeline from log stages, gantt, terminal log, editor,
      secrets, runs) and run detail (DAG + gantt + job log + approvals/artifacts).
- [x] UI: Build runners (fleet, host utilisation, queue, stage timeline, job history, live log follow).
- [x] UI: Domains (routing flow, table + detail drawer pane, DNS records, TLS days left, probe latency).
- [x] UI: Identity & analysis (access directory, role matrix, 30-day activity, audit areas, sessions, audit trail).
- [x] UI: Functions (explorer/code/invocations/config when functions exist; limits, triggers, handler contract;
      management card kept). Deploy previews (table, branch list, compare with production, promote, timeline).
- [x] Old route handlers removed from app.js; `K.route` now replaces a pattern registered earlier.
- [x] Browser check (system Edge, 1600 and 390 wide): all ten modules, no JS errors, no horizontal scroll.

Local data added for the check: ~60 requests to `/live/local-verified-upload/` (incl. 6 attack-pattern probes) and a
test upload project `store-data-check` (SQLite `data/store.db`), owned by the local admin.

## Batch 2b — remaining (pending)
## Batch 3 — Deployments comparison/artifacts, Monitoring ranges, Configuration history (pending)

## Not possible on this infrastructure (report to owner)

- Git projects: Codeskys keeps no copy of the repository, so Files/Datasets/source review are unavailable for them.
- Request volume / latency / error rate per app: no request-level proxy logs on the local engine.
- Storage read/write operation counters: not exposed by the local Docker engine.
- Dependency vulnerability database: no offline advisory feed; only pinning/lockfile checks are real.
