# Codeskys platform upgrade V4 — implementation tracker

Branch `feature/platform-upgrade-v4` (local only, never pushed). V3 history (V2 merge reconciliation, the
12 merge fixes, V3 security fixes) is in git: `git show f021b40:kova/docs/UPGRADE_TRACKER.md`.
**This file is the resume point.**

Status words (only these): IMPLEMENTED AND VERIFIED · IMPLEMENTED BUT NOT LIVE VERIFIED · PARTIALLY
IMPLEMENTED · NOT IMPLEMENTED · BLOCKED BY INFRASTRUCTURE · BLOCKED BY EXTERNAL CONFIGURATION.

* **VERIFIED** = automated tests ran and passed on this machine (Windows 11, Python 3.11.9, Docker Desktop
  29.8) — against real servers where the row says so. It never means "verified in production":
  **nothing in V3 or V4 has been released; no VPS, DNS, payment or production data was touched.**
* **NOT LIVE VERIFIED** = code and unit tests exist, but the real dependency (VPS, Coolify, browser,
  external provider) has not been exercised.

## Continuation point (read first)

**Next task, exactly:** fix the Streamlit and Gradio presets (both passed on 19 Nov; likely upstream dependency changes — see TEST_RESULTS_V4), then §7 advanced deployment strategies on the Coolify path — health-checked
replacement (keep the current app until the new one passes), then blue-green as two Coolify apps behind
one Traefik router with a capacity check (`sysmetrics`) before creating the second slot. This needs a
staging Coolify; locally only the decision logic can be tested. In parallel (no infrastructure):
Python/JS SDKs from `docs/openapi.json`, CLI commands for pipelines/volumes/AI, a test for the GitHub
`pull_request` webhook path, and Redis-backed queues for apps.

Owner-gated, in order: staging image of this branch → migrations 14–27 on a **copy** of production
`kova.db` → `python manage.py build-minutes-impact --db <copy>` → website + gateway release. Host services
(pipeline runner, volume agent, metrics collector, backups, AI provider) are each optional and separately
approved; see `REMAINING_REQUIREMENTS.md`.

## Session log

| Date | Commit | What |
|---|---|---|
| 29 Nov | `231e08f` | Managed PostgreSQL / pgvector / MySQL on shared servers (migration 15) |
| 29 Nov | `a436aab` | Managed S3 storage on Garage (16) |
| 29 Nov | `d02226b` | Functions (17), Redis + MongoDB (18), backups for every engine |
| 30 Nov | `451faea` | Monitoring, alerts, status page, incidents (19) |
| 30 Nov | `c542a2d` | Teams, sharing, invitations, roles everywhere (20) |
| 30 Nov | `6164771` | TOTP two-step sign-in, session records (21) |
| 30 Nov | `6cfd86e` | Brotli/gzip, image resize + AVIF/WebP, per-deployment cache |
| 30 Nov | `87ab5c1` | Form attachments, notifications, form.submitted (22) |
| 30 Nov | `f01cfed` | Institutions, cohorts, assignments, verified submissions (23) |
| 30 Nov | `0a71593` | Build-minute + concurrency enforcement, alerts, overrides (24) |
| 30 Nov | `6e7660a` | Platform DR: encrypted verified backup + tested restore |
| 30 Nov (pm) | `ed63319` | Build minutes report-only by default, grace, existing-account policy, impact report |
| 30 Nov (pm) | `bc07a0d` | CI/CD pipelines + isolated runner (25) |
| 30 Nov (pm) | `2c0d68c` | Optional AI gateway + assistance (26) |
| 30 Nov (pm) | `b002f2f` | Browser E2E (Chrome) of V4 screens; secret dialogs bug fixed |
| 30 Nov (pm) | `6e7d2f8` | Garage re-verified + lifecycle rules; confirm-dialog root fix |
| 30 Nov (pm) | `1255a4c` | Persistent volumes + host agent (27) |

## Requirement matrix

Grouped by the V4 brief's sections (each maps onto the 65-section specification). One row = one
measurable requirement. "Impl." = main implementation file(s); "Tests" = test file(s).

### §2 Managed databases

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| PostgreSQL 16 provisioning (db + restricted role per resource) | IMPLEMENTED AND VERIFIED | kova/dbservice.py | test_dbservice RealPostgres vs pgvector/pgvector:pg16, re-run 30 Nov | VPS server not deployed |
| pgvector | IMPLEMENTED AND VERIFIED | dbservice.py | RealPostgres.test_pgvector, 30 Nov | — |
| MariaDB 11.4 provisioning | IMPLEMENTED AND VERIFIED | dbservice.py | RealMysql vs mariadb:11.4, 30 Nov | — |
| MySQL 8 compatibility | IMPLEMENTED AND VERIFIED | dbservice.py | RealMysql vs mysql:8.4, 30 Nov (2 passed) | — |
| Managed Redis 7 (ACL user, key-prefix isolation) | IMPLEMENTED AND VERIFIED | dbservice.py | test_dbservice_kv RealRedis vs redis:7-alpine, 30 Nov | — |
| Managed MongoDB 7 | IMPLEMENTED AND VERIFIED | dbservice.py | RealMongo vs mongo:7, 30 Nov | — |
| Cross-tenant database isolation | IMPLEMENTED AND VERIFIED | dbservice.py | Real*.test_tenants_are_isolated | — |
| Connection string injected as encrypted env var | IMPLEMENTED AND VERIFIED | dbservice.py | DbServiceApi tests | — |
| Credential rotation (old password stops working) | IMPLEMENTED AND VERIFIED | dbservice.py | Real*.rotation | — |
| Storage quota (read-only, suspend at 150 %) | IMPLEMENTED AND VERIFIED | dbservice.py | Real*.quota | — |
| Connection limits | IMPLEMENTED AND VERIFIED | dbservice.py | MAX_USER_CONNECTIONS / CONNECTION LIMIT asserted | — |
| Usage history | IMPLEMENTED AND VERIFIED | dbservice.py (migration 18) | test_dbservice_kv | — |
| Health monitoring | IMPLEMENTED AND VERIFIED | dbservice.server_health, monitor.py component "databases" | test_monitor | — |
| Automatic cleanup on project delete | IMPLEMENTED AND VERIFIED | dbservice.remove_project | test_project_delete_drops_databases | — |
| Encrypted backup, verify-by-restore, retention (all engines) | IMPLEMENTED AND VERIFIED | infra/dbservice/backup.py | test_dbbackup (real containers, 29 Nov) | — |
| Scheduled backups (systemd timer) | IMPLEMENTED BUT NOT LIVE VERIFIED | codeskys-dbbackup.timer | scheduled mode tested; timer never installed | owner: install on VPS |
| Private networking apps → databases | BLOCKED BY INFRASTRUCTURE | infra/dbservice/README §3 | mechanism verified locally (29 Nov) | VPS firewall rule + bridge port (owner) |
| SQLite persistent storage for apps | IMPLEMENTED BUT NOT LIVE VERIFIED | kova/volumes.py (a volume at e.g. /data) | test_volumes.RealDocker (docker compose down/up keeps the file) | a Coolify run |
| Database dashboard card | IMPLEMENTED AND VERIFIED | app.js databasesCard | tests/e2e/browser_v4.py (rendered, unconfigured state) | create/rotate flow not clicked in a browser |

### §3 Storage

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| S3-compatible object storage (Garage), private buckets, key per bucket | IMPLEMENTED AND VERIFIED | kova/objectstore.py | test_objectstore RealGarage vs Garage 1.0.1, re-run 30 Nov: 10 passed | Garage not on VPS |
| Cross-tenant bucket isolation | IMPLEMENTED AND VERIFIED | objectstore.py | RealGarage.test_isolation… (29 Nov) | — |
| Signed temporary URLs | IMPLEMENTED AND VERIFIED | objectstore.py | AWS SigV4 test vector + RealGarage | — |
| Multipart uploads | IMPLEMENTED AND VERIFIED | objectstore.py | RealGarage (boto3) | — |
| Bucket quota + usage monitoring | IMPLEMENTED AND VERIFIED | objectstore.py | RealGarage | — |
| Storage API + dashboard file browser | IMPLEMENTED BUT NOT LIVE VERIFIED | objectstore.py, app.js storageCard | API tests; no browser | browser check |
| Object lifecycle rules (expiry, abort multipart, prefix) | IMPLEMENTED AND VERIFIED | objectstore.set_lifecycle | RealGarage.test_lifecycle_rules_are_stored_by_garage (set, read back, remove) | expiry itself not observed (days) |
| Bucket backups | NOT IMPLEMENTED | — | — | off-site S3 target (owner) |
| Persistent application volumes (create, attach, keep across redeploys) | IMPLEMENTED BUT NOT LIVE VERIFIED | kova/volumes.py, composegen.with_volumes, engine | test_volumes (API, compose validation, real docker compose down/up) | a Coolify deployment |
| Volume quotas | PARTIALLY IMPLEMENTED | volumes.py limits + measured size, alerts | test_volumes | hard limit needs XFS quotas on the VPS |
| Volume snapshots | PARTIALLY IMPLEMENTED | agent backup is the snapshot | test_volumes.RealDocker | no copy-on-write snapshots on the local driver |
| Volume backup + restore | IMPLEMENTED AND VERIFIED | infra/volumes/agent.py | test_volumes.RealDocker (encrypted, in-use and non-empty refused) | — |
| Apps reach storage | BLOCKED BY INFRASTRUCTURE | infra/storage | — | firewall rule tcp 3900 (owner) |

### §4 Functions and background processing

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| HTTP-triggered functions | IMPLEMENTED AND VERIFIED | kova/functions.py, infra/functions/runner.py | test_functions RealRunner.test_http_trigger_end_to_end (real containers) | runner not on VPS |
| Background, delayed, scheduled (cron) functions | IMPLEMENTED AND VERIFIED | functions.py | test_delayed_job_waits, test_schedule_runs_once… | — |
| Event-driven functions (project events, form.submitted) | IMPLEMENTED AND VERIFIED | functions.on_event, outhooks.emit | test_events_trigger…, test_form_files | — |
| Signed webhook trigger | IMPLEMENTED AND VERIFIED | functions.py | test_signed_webhook_trigger | — |
| Versioning + rollback | IMPLEMENTED AND VERIFIED | functions.py | test_invoke_versions_rollback_and_secrets | — |
| Encrypted secrets, kept out of logs | IMPLEMENTED AND VERIFIED | functions.py | RealRunner.test_secrets_reach_the_function_but_not_the_log | — |
| Logs + invocation tracking | IMPLEMENTED AND VERIFIED | functions.py | test_functions | — |
| Timeouts, memory, CPU, pids limits | IMPLEMENTED AND VERIFIED | runner.py | RealRunner.test_timeout_and_memory_limits | — |
| Isolation (no network, read-only root, nobody, cap-drop ALL) | IMPLEMENTED AND VERIFIED | runner.py | RealRunner.test_isolation_inside_the_container | gVisor not used |
| Concurrency limits | IMPLEMENTED AND VERIFIED | functions.py | test_concurrency_limit… | — |
| Retries + dead letters + replay | IMPLEMENTED AND VERIFIED | functions.py | test_background_retries_then_dead_letter_and_replay | — |
| Monthly invocation quota per plan | IMPLEMENTED AND VERIFIED | functions.py | test_monthly_quota… | — |
| Queue monitoring (component health + invocation history) | IMPLEMENTED AND VERIFIED | monitor.py, functions.py | test_monitor | — |
| Redis-based queues for customer apps | NOT IMPLEMENTED | — | — | job queue is SQLite (platform only) |
| RabbitMQ integration | NOT IMPLEMENTED | — | — | optional |
| Customer background workers (long-running) | PARTIALLY IMPLEMENTED | composegen/multiservice (worker services in compose) | test_multiservice | live run on Coolify |
| Scale-to-zero | PARTIALLY IMPLEMENTED | functions are per-invocation containers (zero when idle) | RealRunner | apps: not implemented |

### §5 Universal deployment

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Public GitHub import + branches + nested apps | IMPLEMENTED AND VERIFIED | projects.py, projectscan.py | test_github_import; staging 19 Nov | — |
| Private GitHub (GitHub App) | IMPLEMENTED BUT NOT LIVE VERIFIED | providers.py | test_providers | BLOCKED BY EXTERNAL CONFIGURATION: OAuth secret not set |
| GitLab / Bitbucket builds | IMPLEMENTED BUT NOT LIVE VERIFIED | composegen.is_pinned_context | test_composegen | one staging run each |
| ZIP uploads (static + runnable, full-stack) | IMPLEMENTED AND VERIFIED | uploads.py | test_uploads, test_upload_builds; live since 14 Nov | — |
| Monorepos / multiple services / Docker Compose | IMPLEMENTED BUT NOT LIVE VERIFIED | multiservice.py, composegen.py | test_multiservice; staging 19 Nov | Docker address pools (31) |
| Dockerfile path | IMPLEMENTED AND VERIFIED | dockerfiles.py | test_dockerfiles; E2E 19 Nov | — |
| 22 framework presets with detection of language, framework, package manager, commands, port, root, output dir | IMPLEMENTED AND VERIFIED | projectscan.py, analyzer.py | FRAMEWORK_MATRIX (46/46 E2E 19 Nov) | not re-run after V2 merge |
| Env var / database requirement detection | IMPLEMENTED AND VERIFIED | analyzer.py | test_analyzer | — |
| User overrides of detected settings | IMPLEMENTED AND VERIFIED | projects.py own_settings | test_autoconfig | — |
| Go preset | NOT IMPLEMENTED | — | — | Dockerfile path works meanwhile |
| Rust preset | NOT IMPLEMENTED | — | — | Dockerfile path works meanwhile |
| Ruby preset | NOT IMPLEMENTED | — | — | Dockerfile path works meanwhile |
| .NET preset | NOT IMPLEMENTED | — | — | Dockerfile path works meanwhile |
| Deno preset | NOT IMPLEMENTED | — | — | Dockerfile path works meanwhile |
| Bun preset | NOT IMPLEMENTED | — | — | Dockerfile path works meanwhile |
| WebSocket apps | IMPLEMENTED AND VERIFIED | websocket gate | test_app_gate_ws; live 15 Nov | — |
| Real framework builds re-run in V4 | PARTIALLY IMPLEMENTED | tests/e2e/framework_builds.py (local Docker) | 30 Nov: **13/15 pass** (Next, React/Vite, CRA, Vue, Nuxt, SvelteKit, Angular, Astro, Gatsby, Node/Express, Flask, FastAPI, Django); **Streamlit FAIL** (HTTP 200, marker missing), **Gradio FAIL** (ModuleNotFoundError: requests) | fix both; PHP/Laravel/Java/Go/Rust/Rails/.NET/Docker/Compose are not in this harness |

### §6 Deployment management

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Build concurrency limit per plan (queue, not fail) | IMPLEMENTED AND VERIFIED | kova/entitlements.py admit, engine.run_deployment | test_entitlements.test_concurrent_builds_wait_for_a_slot | — |
| Build cancellation, one automatic safe retry, timeouts | IMPLEMENTED AND VERIFIED (pre) | engine.py | test_platform, test_deploy_diagnosis | — |
| Immutable deployment history + config snapshots | IMPLEMENTED AND VERIFIED | projects.py config_snapshot | test_logs_diagnosis | — |
| Instant rollback (simulator) / failed deploy keeps the healthy one | IMPLEMENTED AND VERIFIED | engine._finish | test_redeploy_and_instant_rollback | live Coolify rollback not run |
| Branch / preview deployments | IMPLEMENTED AND VERIFIED (pre) | projects.py | test_preview_does_not_replace_production | — |
| Deployment expiry + cleanup | IMPLEMENTED AND VERIFIED (pre) | engine.expire_deployment | test_hosting; 60 s expiry test live 15 Nov | — |
| BuildKit / dependency caching | BLOCKED BY INFRASTRUCTURE | — | — | Coolify build server config |
| Image retention / cleanup | NOT IMPLEMENTED | — | — | see memory "guard empty patterns": no rmi tooling without review |
| Blue-green deployments | NOT IMPLEMENTED | — | — | single VPS; needs a second app slot behind Traefik |
| Canary deployments | NOT IMPLEMENTED | — | — | single VPS; needs a second app slot behind Traefik |
| Rolling deployments | NOT IMPLEMENTED | — | — | single VPS; needs a second app slot behind Traefik |
| Traffic splitting | NOT IMPLEMENTED | — | — | single VPS; needs a second app slot behind Traefik |
| Pull-request previews | NOT IMPLEMENTED | — | — | — |
| Protected preview URLs | NOT IMPLEMENTED | — | — | — |
| Deployment promotion (preview → production) | NOT IMPLEMENTED | — | — | — |
| Deployment approvals | NOT IMPLEMENTED | — | — | — |
| Application sleep / wake | NOT IMPLEMENTED | — | — | Coolify stop/start API wired for app actions only |

### §7 Frontend hosting and performance

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Static hosting, SPA routing, `_redirects` / `_headers`, pretty URLs | IMPLEMENTED AND VERIFIED | uploads.serve_site | test_upload_rules | — |
| SSR frameworks | IMPLEMENTED AND VERIFIED (pre) | presets | E2E 19 Nov | — |
| Brotli + gzip with Vary, ETag/304, Range bypass | IMPLEMENTED AND VERIFIED | kova/siteperf.py | test_siteperf | — |
| Image resizing, WebP, AVIF, responsive widths | IMPLEMENTED AND VERIFIED | siteperf.image | test_siteperf (decoded with Pillow) | Pillow 11.3 in the image |
| Asset caching + invalidation (per deployment, purge API, sweep) | IMPLEMENTED AND VERIFIED | siteperf.py | test_cache_is_per_deployment_purged_and_swept | — |
| Static forms + attachments + notifications + webhooks | IMPLEMENTED AND VERIFIED | kova/forms.py | test_forms, test_form_files | SMTP configured on VPS (pre) |
| Global CDN / edge runtime | BLOCKED BY INFRASTRUCTURE | — | page says "not a CDN" | CDN provider (owner) |

### §8 Monitoring and analytics

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Uptime probes + downtime alerts | IMPLEMENTED AND VERIFIED | kova/monitor.py | test_monitor (real HTTP server) | — |
| SSL expiry alerts | IMPLEMENTED AND VERIFIED | monitor.check_certificates | test_ssl_expiry_alert | — |
| Container CPU / RAM / network / disk I/O | IMPLEMENTED AND VERIFIED | infra/metrics/collector.py, monitor.ingest | test_monitor (collector against the local Docker daemon) | collector not installed on VPS |
| Resource alerts (memory > 90 %, CPU > 90 % ×3) | IMPLEMENTED AND VERIFIED | monitor.ingest | test_metrics_ingestion… | — |
| HTTP requests, 4xx/5xx, bytes (sites + functions served by Codeskys) | IMPLEMENTED AND VERIFIED | monitor.count_request | test_traffic_is_counted_per_hour | container apps behind the proxy: needs proxy logs |
| Response times (probe latency p50/p95) | IMPLEMENTED AND VERIFIED | monitor.project_monitoring | test_monitor | — |
| Build performance | IMPLEMENTED AND VERIFIED | monitor.project_monitoring builds | test_monitor | — |
| Historical charts + retention setting | IMPLEMENTED AND VERIFIED | app.js monitoringCard | tests/e2e/browser_v4.py (rendered with data) | — |
| Website analytics (visitors, referrers) | NOT IMPLEMENTED | — | — | — |

### §9 CI/CD and registry

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Git-triggered + manual deploys (single build stage) | IMPLEMENTED AND VERIFIED (pre) | webhooks.py | test_providers | — |
| Pipeline config file `codeskys.yml` + validation + examples | IMPLEMENTED AND VERIFIED | kova/pipelines.py, docs/PIPELINES.md, docs/pipelines/*.yml | test_pipelines.Validation | — |
| Build / test / scan / deploy stages, job DAG, parallel jobs | IMPLEMENTED AND VERIFIED | pipelines.schedule/run_job, infra/pipelines/runner.py | test_pipelines.RealPipelines (real Docker) | runner not on VPS |
| Pipeline approval gates (production needs project admin) | IMPLEMENTED AND VERIFIED | pipelines.approve | test_full_run…approval | — |
| Scheduled pipelines | IMPLEMENTED AND VERIFIED | pipelines.sweep | test_schedule_push_trigger_and_authorization | — |
| Pipeline secrets + variables (masked in logs) | IMPLEMENTED AND VERIFIED | pipelines._secrets, runner._mask | test_full_run… (token=***) | — |
| Pipeline logs, history, retries, timeouts, cancellation | IMPLEMENTED AND VERIFIED | pipelines.py, runner.py | test_failure…retry, test_timeout_and_isolation, test_cancel_a_running_job | — |
| Git-push and pull-request triggered pipelines (GitHub; forks never run) | IMPLEMENTED AND VERIFIED | webhooks._trigger → pipelines.on_push; _github_pull_request | test_pipeline_webhooks (signed deliveries) | a real GitHub delivery; GitLab merge requests not handled |
| GitHub / GitLab commit status reporting | IMPLEMENTED BUT NOT LIVE VERIFIED | pipelines.report_status | called at each state (STATUS hook in tests) | a real repository with a linked account |
| GitHub Actions integration (trigger/consume Actions) | NOT IMPLEMENTED | — | — | — |
| GitLab CI integration | NOT IMPLEMENTED | — | — | — |
| Image vulnerability scanning | NOT IMPLEMENTED | — | — | Trivy on the build server |
| Software bill of materials | NOT IMPLEMENTED | — | — | Syft on the build server |
| Build artifact management (retention, download) | IMPLEMENTED AND VERIFIED | pipelines._store_artifacts, sweep | test_full_run… (download and read dist/out.txt) | — |
| Dependency caching for pipelines | IMPLEMENTED AND VERIFIED | runner cache volume per project | test_full_run… (/cache shared between jobs) | — |
| Private container registry | NOT IMPLEMENTED | — | — | — |
| Image versioning + retention | NOT IMPLEMENTED | — | — | — |

### §10 Developer tools

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| CLI (login, projects, deploy, env, domains, tokens) | IMPLEMENTED AND VERIFIED | cli/codeskys.py | test_cli | V4 commands (databases, storage, functions) not added |
| Versioned API `/api/v1` + scoped tokens + OpenAPI | IMPLEMENTED AND VERIFIED (V2) | __init__.VersionPrefix, apidocs.py | test_cli, smoke | openapi.json lacks V4 routes |
| Python SDK | IMPLEMENTED AND VERIFIED | sdk/python/codeskys.py (projects, deploy/wait, env, pipelines, volumes, monitoring, usage) | test_sdks against a running local server | not published to PyPI/npm |
| JavaScript SDK | IMPLEMENTED AND VERIFIED | sdk/js/codeskys.mjs (projects, deploy/wait, env, pipelines, volumes, monitoring, usage) | test_sdks against a running local server | not published to PyPI/npm |
| API documentation | PARTIALLY IMPLEMENTED | apidocs.py (generated from the route table), docs/openapi.json regenerated 30 Nov: 176 paths / 201 operations incl. V4 | test_cli | request/response schemas per route |
| Browser code editor + syntax highlighting | NOT IMPLEMENTED | — | — | isolated workspace containers; never the production filesystem |
| Browser file explorer + file/folder editing | NOT IMPLEMENTED | — | — | isolated workspace containers; never the production filesystem |
| Git integration + revision history + diff | NOT IMPLEMENTED | — | — | isolated workspace containers; never the production filesystem |
| Live preview + deploy from the editor | NOT IMPLEMENTED | — | — | isolated workspace containers; never the production filesystem |
| Visual website editor | NOT IMPLEMENTED | — | — | isolated workspace containers; never the production filesystem |
| Secure isolated workspaces | NOT IMPLEMENTED | — | — | isolated workspace containers; never the production filesystem |
| Templates + one-click deploy | PARTIALLY IMPLEMENTED | starter repos via assignments (`#/new?repo=`) | test_institutions | template catalogue |

### §11 Teams and authentication

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Teams + invitations (email-bound, 7 days, hashed) | IMPLEMENTED AND VERIFIED | kova/teams.py | test_teams | — |
| Project sharing with owner / admin / developer / viewer | IMPLEMENTED AND VERIFIED | teams.project_role, projects._load_project | test_teams (every boundary) | — |
| Viewers never get secrets or deploy hook URLs | IMPLEMENTED AND VERIFIED | projects._project_public, reveal_env | test_viewer_reads_but_cannot_change_or_see_secrets | — |
| Access revocation takes effect immediately | IMPLEMENTED AND VERIFIED | teams.py | test_revocation_removes_access_immediately | — |
| Team member limits per plan + admin override | IMPLEMENTED AND VERIFIED | teams._member_limit, entitlements | test_free_plan_member_limit, test_admin_overrides | — |
| Activity history / audit log for sharing | IMPLEMENTED AND VERIFIED | db.audit | test_revocation… | — |
| TOTP two-step sign-in + recovery codes + replay refusal | IMPLEMENTED AND VERIFIED | kova/mfa.py | test_mfa (RFC 6238 vectors) | — |
| Session list / revoke / revoke others / password change ends sessions | IMPLEMENTED AND VERIFIED | mfa.py, auth.current_user | test_mfa.Sessions | — |
| Organizations (above teams) | NOT IMPLEMENTED | — | — | teams cover groups today |
| Organization quotas | NOT IMPLEMENTED | — | — | — |
| Shared configurations | NOT IMPLEMENTED | — | — | — |
| OAuth sign-in (GitHub) | IMPLEMENTED AND VERIFIED | providers.py (pre) | test_github_app_login | — |
| OpenID Connect sign-in | NOT IMPLEMENTED | — | — | an OIDC provider (external) |
| Enterprise SSO (SAML) readiness | NOT IMPLEMENTED | — | — | — |
| Teams / People UI | IMPLEMENTED AND VERIFIED | app.js peopleCard, teamsCard | tests/e2e/browser_v4.py (team created in Chrome) | — |

### §12 AI

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| AI deployment troubleshooting | IMPLEMENTED BUT NOT LIVE VERIFIED | aigateway.assist explain_failure + rule-based fallback | test_aigateway (local OpenAI-compatible server; redaction checked) | no real model configured |
| AI code explanation | IMPLEMENTED BUT NOT LIVE VERIFIED | aigateway.assist code_explain | same mechanism | no real model configured |
| Build configuration assistance | IMPLEMENTED BUT NOT LIVE VERIFIED | aigateway.assist build_commands / env_vars | same mechanism | no real model configured |
| Architecture recommendations | IMPLEMENTED BUT NOT LIVE VERIFIED | aigateway.assist architecture | same mechanism | no real model configured |
| AI gateway: provider configuration + model selection | IMPLEMENTED AND VERIFIED | aigateway admin API, /api/ai/v1/models | test_aigateway (two real local HTTP providers) | — |
| AI API key management | IMPLEMENTED AND VERIFIED | ai_keys (hashed, revocable, own limits) | test_keys_limits_and_budget | — |
| AI request routing + provider fallback | IMPLEMENTED AND VERIFIED | aigateway.complete | test_fallback_metering_and_encrypted_key | — |
| AI usage metering | IMPLEMENTED AND VERIFIED | ai_usage | test_fallback…, test_streaming_is_proxied_and_metered | — |
| Local model integration | IMPLEMENTED BUT NOT LIVE VERIFIED | any OpenAI-compatible URL (Ollama, llama.cpp) | local stub server only | an Ollama run |
| AI streaming responses | IMPLEMENTED AND VERIFIED | aigateway._stream | test_streaming_is_proxied_and_metered | — |
| AI spending limits (platform + provider) and token limits | IMPLEMENTED AND VERIFIED | aigateway._check_limits | test_keys_limits_and_budget | — |

### §13 Students and institutions

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Institutions + staff (admin / mentor / reviewer) | IMPLEMENTED AND VERIFIED | kova/institutions.py | test_institutions | — |
| Cohorts + bulk CSV onboarding (1,000 rows per call) | IMPLEMENTED AND VERIFIED | institutions.import_students | test_bulk_import_creates_and_adds_students | 20,000-student import not timed |
| Cohort resource allocation (admin-set plan until cohort end) | IMPLEMENTED AND VERIFIED | _apply_cohort_plan | test_cohort_plan_applies… | — |
| Assignments + starter repos + deadlines | IMPLEMENTED AND VERIFIED | institutions.py | test_submission_is_verified… | — |
| Automated verification (owner, live, URL answers, commit, Git, on time) | IMPLEMENTED AND VERIFIED | institutions.verify | real HTTP probe in test | — |
| Reviewer / mentor read-only access to submitted projects | IMPLEMENTED AND VERIFIED | teams.project_role | test_submission_is_verified… | — |
| Reviews, grades, completion records, CSV report (formula-safe) | IMPLEMENTED AND VERIFIED | institutions.py | test_report_escapes_spreadsheet_formulas | — |
| Learning UI | IMPLEMENTED AND VERIFIED | app.js #/learning | tests/e2e/browser_v4.py (CSV import in Chrome, passwords shown) | — |
| 20,000 registered students, realistic concurrency | NOT IMPLEMENTED (not measured) | indexes on membership tables | — | staging load test |

### §14 Billing and entitlements

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Existing payments (Razorpay, UPI) and prices unchanged | IMPLEMENTED AND VERIFIED | billing.py, upi.py untouched | test_billing, test_upi re-run 30 Nov | — |
| Build-minute enforcement with visible reason + notification | IMPLEMENTED AND VERIFIED | entitlements.ensure_build_minutes | test_used_build_minutes… | — |
| Build minutes report-only default, grace, existing-account policy, per-plan allowances | IMPLEMENTED AND VERIFIED | entitlements.enforcement | test_entitlements | — |
| Build-minute impact report (read-only, for a sanitized DB copy) | IMPLEMENTED AND VERIFIED | entitlements.impact_report, manage.py build-minutes-impact | test_grace_existing… | run on a production copy (owner) |
| Concurrent builds | IMPLEMENTED AND VERIFIED | entitlements.admit | test_concurrent_builds_wait_for_a_slot | — |
| Usage alerts 80 % / 100 % | IMPLEMENTED AND VERIFIED | entitlements.check_alerts | test_alerts_at_80_and_100_percent_once | — |
| Admin overrides | IMPLEMENTED AND VERIFIED | entitlements admin API, app.js editLimits | test_admin_overrides | browser check |
| Deployment limits, duration, projects (pre) | IMPLEMENTED AND VERIFIED | plans.py | test_hosting, test_billing | — |
| Function invocations, databases, storage per plan | IMPLEMENTED AND VERIFIED | functions.py, dbservice.py, objectstore.py | their tests | — |
| Bandwidth: measured + alerted, never cut off | IMPLEMENTED AND VERIFIED | entitlements | test_bandwidth_is_alerted_not_cut_off | container apps not metered |
| CPU / RAM / disk limits per plan | PARTIALLY IMPLEMENTED | limits_memory / limits_cpus per project (pre) | test_composegen | disk quotas |
| Preview deployment limits | NOT IMPLEMENTED | — | — | — |
| Custom domain limits | NOT IMPLEMENTED | — | — | — |
| AI usage limits | IMPLEMENTED AND VERIFIED | aigateway per-plan tokens | test_keys_limits_and_budget | — |

### §15 Infrastructure and resource optimisation

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Build admission control | IMPLEMENTED AND VERIFIED | entitlements.admit | test_entitlements | per-server capacity check |
| Runtime limits (mem, CPU, pids, cap_drop, no-new-privileges) | IMPLEMENTED BUT NOT LIVE VERIFIED (pre) | composegen.py | test_composegen | — |
| Cache cleanup (site cache sweep), expired deployment cleanup | IMPLEMENTED AND VERIFIED | siteperf.sweep, engine expiry | tests | — |
| Automatic Docker image cleanup | NOT IMPLEMENTED | — | — | reviewed tooling (an empty pattern once deleted every image) |
| Orphan container cleanup | NOT IMPLEMENTED | — | — | — |
| Orphan network cleanup | NOT IMPLEMENTED | — | — | Docker has only 31 address pools |
| Multi-server scheduling | NOT IMPLEMENTED | — | — | a second server |
| Node health + capacity management | PARTIALLY IMPLEMENTED | sysmetrics.py (one host) | test_sysmetrics | per-node agents |
| Load-balancing readiness | NOT IMPLEMENTED | — | — | — |

### §16 Security (V4 additions; V3 items in git history)

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Team / project isolation | IMPLEMENTED AND VERIFIED | teams.py | test_teams.test_outsider_sees_nothing (9 resource kinds) | — |
| Session revocation, MFA | IMPLEMENTED AND VERIFIED | mfa.py | test_mfa | — |
| Image endpoint: no SSRF, no traversal, decompression bombs refused | IMPLEMENTED AND VERIFIED | siteperf.image | test_image_requests_are_confined_to_the_site, bomb test | — |
| Form uploads: allow-list, caps, attachment-only download, no mail relay | IMPLEMENTED AND VERIFIED | forms.py | test_form_files | — |
| CSV formula injection in reports | IMPLEMENTED AND VERIFIED | institutions.cohort_report | test_report_escapes… | — |
| Uptime probes pinned to the checked address (no DNS rebinding) | IMPLEMENTED AND VERIFIED | monitor.probe_url, outhooks.request_pinned | test_probe_connects_to_the_checked_address_only | — |
| Pipeline isolation (nobody, no caps, read-only root, limits, no escaping tar paths) | IMPLEMENTED AND VERIFIED | infra/pipelines/runner.py | test_timeout_and_isolation, test_runner_drops_escaping_paths | — |
| AI gateway: keys only (no session/CSRF path), secrets redacted from prompts | IMPLEMENTED AND VERIFIED | aigateway._key_auth, _context | test_aigateway | — |
| Volumes: data folders only, named volumes only, guarded removal | IMPLEMENTED AND VERIFIED | volumes.py, agent.py | test_volumes | — |
| Dependency scanning | NOT IMPLEMENTED | — | — | — |
| Container image scanning | NOT IMPLEMENTED | — | — | — |
| Secret scanning of repositories | PARTIALLY IMPLEMENTED | buildpolicy.py (pre-deploy secrets check) | test_buildpolicy | full-history scan |
| Full list | see `SECURITY_AUDIT_V4.md` | | | |

### §17 Status and disaster recovery

| Requirement | Status | Impl. | Tests / evidence | Remaining dependency |
|---|---|---|---|---|
| Public status page, component health, 90-day uptime | IMPLEMENTED AND VERIFIED | monitor.py, templates/status.html | test_components_status_page_and_incidents | — |
| Incidents, maintenance, updates, owner notifications | IMPLEMENTED AND VERIFIED | monitor.py; admin "Status & incidents" tab | test_monitor (API); tab not browser-checked | — |
| Platform database + instance backup, encrypted, scheduled, retained | IMPLEMENTED AND VERIFIED | infra/platform/backup.py | test_platform_backup | timer not installed |
| Restoration workflow + recovery test (fresh site boots, secret decrypts) | IMPLEMENTED AND VERIFIED | backup.py restore; docs/DISASTER_RECOVERY.md | test_backup_verify_and_restore_into_a_working_site | production drill not run |
| Managed database backups | IMPLEMENTED AND VERIFIED | infra/dbservice/backup.py | test_dbbackup | — |
| Object storage backups | NOT IMPLEMENTED | — | — | off-site S3 target |
| Persistent volume backups | IMPLEMENTED AND VERIFIED | infra/volumes/agent.py | test_volumes.RealDocker | — |

### §18 Dashboards

30 Nov: `tests/e2e/browser_v4.py` rendered 14 dashboard screens + `/status` in Chrome (student, viewer,
institution admin, platform admin): no JavaScript or API errors, expected content, and real interactions
(team creation, TOTP enrolment, CSV import, pipeline validation, limits dialog) — **15/15 pass**. It found
and fixed a real bug: secrets opened from a confirm dialog (recovery codes, temporary passwords, rotated
storage/database keys) closed immediately. Phone width: the dashboard header overflows by 64 px on every
page and the Settings sub-navigation by ~530 px — both pre-existing, not changed (UX rule), reported.

**Denominator change (30 Nov pm): 195 → 205 rows.** No row was removed. Added: dependency caching,
AI streaming, AI spending limits, two build-minute policy rows, three security rows (pipelines, AI keys,
volumes); one row (GitHub Actions) became three (push/PR triggers, commit status, Actions). Earlier
baseline: 109/195 implemented, 99/195 verified.

## Progress (computed from the tables above by `python docs/count_tracker.py docs/UPGRADE_TRACKER.md`, not estimated)

See the generated block below; it counts rows by status.

<!-- COUNTS -->
| Status | Rows |
|---|---|
| IMPLEMENTED AND VERIFIED | 129 |
| IMPLEMENTED BUT NOT LIVE VERIFIED | 14 |
| PARTIALLY IMPLEMENTED | 10 |
| NOT IMPLEMENTED | 48 |
| BLOCKED BY INFRASTRUCTURE | 4 |
| BLOCKED BY EXTERNAL CONFIGURATION | 0 |
| **Total** | **205** |

* Implementation progress (implemented, verified or not, ÷ all rows): **143/205 = 70 %**; partially implemented rows (10) are not counted.
* Verification progress (verified on this machine ÷ all rows): **129/205 = 63 %**. Production-verified: **0** rows (nothing released).
* The rows cover the V4 brief's sections 2–18; they are not weighted by effort, so these are row counts, not a measure of how much of the 65-section specification's work is done.

## Test execution log — 30 Nov 2026

See `TEST_RESULTS_V4.md`.

## User-visible differences introduced in V4 (owner UX rule: additive only)

1. Project settings: Monitoring, People & access cards; project header shows "Shared · role" for shared projects, and viewers have no Deploy button.
2. Settings: "Two-step sign-in & devices" card and "Teams" section.
3. Login page: a code step appears **only** for accounts that turned two-step sign-in on.
4. Project → Edge page: real cache/compression/image controls above the unchanged "Edge network unavailable" card.
5. Forms: "file" field type, notification recipients, file downloads, delete submission.
6. Sidebar: "Learning" appears only for cohort members and institution staff.
7. Admin: "Status & incidents" tab; "Plan limits & usage" in a member's menu.
8. New public page `/status`.
9. Changing your password now signs out your other browsers (security behaviour change; the response says how many).
10. Uploaded sites: compressed responses and `/_codeskys/image` (sites without them behave as before).

## Packages — 30 Nov 2026

Built from `f041441` (this section is committed after them). In `C:\Users\aksha\Downloads`; checksums also in `codeskys-v4.sha256`.

| File | How it was checked | sha256 |
|---|---|---|
| `codeskys-upgrade-v4.bundle` (`origin/main..feature/platform-upgrade-v4`, 35 commits) | `git bundle verify`: okay (prerequisite `origin/main` @ `690bd96` is on GitHub) | `f68a6d5ed165ccbe8f3dd6389a36aa74d39c58b79699879593b47220e078e181` |
| `codeskys-upgrade-v4.patch` (one cumulative `git diff --binary origin/main HEAD`; a per-commit series cannot be replayed because of the V2 merge commit) | applied with `git apply` to a clean `origin/main` worktree: the resulting tree is identical to the branch (0 files differ) | `27d038a8238d6e2d9a9af794fab953a257e2089832056258dca566d6f9c02ce8` |
| `codeskys-kova-v4.zip` (`git archive HEAD kova`, 217 files) | no `instance/`, `.env`, database or key files inside | `57b1cc6df604694797e73da99ee38449d63b39f1419ae4566514f49a8ac80fab` |
