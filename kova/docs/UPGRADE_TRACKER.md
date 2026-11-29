# Codeskys platform upgrade V3 — implementation tracker

Branch `feature/platform-upgrade-v3`, started 28 Nov 2026 from `feature/coolify-integration` @ `cdc9229`
plus the uncommitted live tree (committed as `b0d2ec3` "Baseline the live local tree").
**This file is the resume point.** The V2 tracker it replaces is in git history (`v2/platform-upgrade-v2:kova/docs/UPGRADE_TRACKER.md`).

Status words (only these are used): IMPLEMENTED AND VERIFIED · IMPLEMENTED BUT NOT LIVE VERIFIED ·
PARTIALLY IMPLEMENTED · BLOCKED BY INFRASTRUCTURE · BLOCKED BY EXTERNAL CONFIGURATION · NOT IMPLEMENTED.
"Verified" here means automated tests ran and passed on this machine (Windows 11, Python 3.11.9) unless a
live run is named. No VPS, container, DNS, payment or production data was touched in V3.

## Continuation point (read first)

* **Done:** Phase 1 (V2 recovered and merged into the live tree, every conflict reconciled; see below),
  part of Phase 3 (DNS-rebinding fix for outgoing webhooks; cross-platform CLI/metrics bugs).
* **Next, in order:**
  1. Browser check of the merged dashboard (import → analyse button → deploy → failed-deploy diagnosis card →
     settings → outgoing webhooks → tokens) — required by the owner's UX rule before any release.
     **Backend half done 28 Nov:** `scratchpad/ux_api_smoke.py` drove every API these screens call against a
     local server (throwaway instance): 25/25 passed. The visual check is still open — the Claude in Chrome
     extension was not connected.
  2. ~~Phase 8 rules on live uploads~~ done (`uploads.site_rules`, test_upload_rules). Retire the V2 artifact store
     (`statichost` publisher) once nothing needs it.
  3. Phase 4: GitLab/Bitbucket builds are allowed by `composegen.is_pinned_context` but have never been run
     on the build server — one staging run per provider before the UI may claim them.
  4. Docker address-pool fix (`default-address-pools`, see memory/GitHub-import incident) — owner approval.
* Not started in V3: §15–§22, §26–§31, §36 additions, §38–§53 beyond what pre-existed (table below).

## Phase 1 — V2 recovery and verification (IMPLEMENTED AND VERIFIED)

V2 artefacts: `Downloads/codeskys-upgrade-v2.bundle` (head `1aef95c`, base `690bd96` = `origin/main`),
`.patch` (same 7 commits) and `codeskys-kova-v2.zip`. Imported **once**, from the bundle, as
`refs/remotes/v2/platform-upgrade-v2`, merged with `--no-ff`. The patch was not applied (same content).

**Key finding: V2 was built on `origin/main`, eight commits and the whole uncommitted live tree behind
production.** A plain merge would have broken production. Reconciliation made:

| # | Problem found in the V2 merge | Resolution |
|---|---|---|
| 1 | Both sides added a migration **7** (V2: webhooks/metrics/`projects.source`; live: `source_type`, then 8–13). Production is at schema 13; the textual merge put V2's script at position 7 and shifted live 7–13. | V2's migration is now **14**, appended after the live 13; its duplicate `projects.source` column is dropped and V2 code reads the live `source_type`. `tests/test_migration_v14.py` upgrades a schema-13 database and checks 1–13 are unchanged. |
| 2 | Two ZIP systems register the **same routes** `POST /api/projects/upload` and `/api/projects/<slug>/upload` (live `uploads.py`, which also builds runnable apps, vs V2 `statichost.py`, static only). | Live routes kept; V2's two routes removed. `statichost` keeps its publisher/server and `POST /api/upload/inspect`. |
| 3 | Both use provider `"static"`: V2's `/sites/<slug>/`, promote check and separate-domain host would have intercepted **live** uploaded sites (404 / "removed by retention"). | V2 paths only act on deployments with an `artifact_digest`. Test `test_live_uploads_are_never_routed_to_the_artifact_engine`. |
| 4 | V2 capped every request body at `UPLOAD_MAX_MB` (50 MB); live uploads allow 100 MB. A second 413 handler overrode the live message. | Cap = max of both limits (live config already sets 105 MB, kept); V2's 413 handler removed. |
| 5 | V2's inspector wrote scratch files into `instance/uploads` — the live sites folder its sweeper cleans. | V2 scratch moved to `instance/artifact-uploads` (`KOVA_UPLOAD_DIR`). |
| 6 | **JS:** V2's `renderUpload` and `openUploadModal` were later in `app.js` than the live ones, so they would silently replace the live upload screen and "Upload new files" dialog. A duplicate `tab === "upload"` branch. | V2 copies removed; duplicate-name check now finds only the nested helpers that already existed in live. |
| 7 | V2's analyzer told students Laravel, PHP, Spring Boot and notebooks have "no build preset — add a Dockerfile", and that compose "extra services are not started" — false on the live tree. It also emitted a `vite` preset that does not exist. | The analyzer now takes the framework from the live `projectscan.choose` (the E2E-verified engine) and adds its metadata around it; plain Vite → `react` as live does. Fixtures for all 22 live presets. |
| 8 | V2's import screen ran the analysis automatically and copied its commands into the form, which posts them as the student's own settings — bypassing the live "Automatic" detection/auto-settings (the same bug class fixed on 18 Nov with `own_settings`). It also used ~40 GitHub API calls per import (shared 60/h server allowance). | Analysis is an opt-in "Analyse the whole repository" button, read-only; "Use this folder" sets only the root directory. |
| 9 | V2's import texts claimed GitLab/Bitbucket builds and changed the private-repo note — never run live. | Live wording restored. |
| 10 | Project delete removed only live upload files. | Also removes V2 artifacts. |
| 11 | `resolve_commit` signatures differed (`exact=` live, `required=` V2). | Live semantics kept, V2's provider-aware lookup added (GitLab commits are no longer looked up on GitHub). |
| 12 | V2 log/diagnosis endpoints returned raw text to students; live policy is `security.for_student()`. | `/logs`, `/diagnosis` and the deployment's `diagnosis` pass through `for_student` for non-admins. |

V2 tests that encoded V2-only behaviour were rewritten to the live behaviour (not deleted silently):
`test_analyzer` (live presets), `test_cli` (live `/live/<slug>/` URLs; rollback of history is refused by the
live rule, CLI shows the refusal), `test_static_hosting` (artifact engine tested directly; the removed
routes' live equivalents are covered by `test_uploads`/`test_upload_builds`), `test_sysmetrics`
(platform-aware), `test_outhooks` (body cap property).

### Bugs fixed while verifying V2 (all with tests)

* CLI `codeskys env set -p web-app X=1` failed with a usage error on Python < 3.12 (argparse cannot give
  positionals after an option) — values are now collected (`cli/codeskys.py main`).
* CLI `deploy` of an upload project crashed (`KeyError: deployment_id`) against the live upload API.
* **Security (live code):** the build-context checks in `composegen._allowed_context`, the runtime compose
  and the gateway (`coolifygw`) accepted any `https://github.com/…` string containing `#` — including
  `a/../b`, `#<sha>:../x`, unpinned `#main` and option-like ` --x`. All three now require
  `is_pinned_context` (40-hex commit, no empty/`.`/`..` segments). Found by V2's composegen test once both
  checks met; gateway test `test_github_contexts_must_be_pinned_without_traversal`. Needs a gateway +
  website release to take effect in production (owner approval).
* Test isolation: `test_github_app_login` patched the global `requests.post` inside six parallel threads;
  concurrent `mock.patch` exit can restore the wrong object and leave the mock installed for later tests
  (it broke the webhook tests in a full run). One patch now wraps all threads.
* Admin "Server & capacity" crashed on Windows (`os.getloadavg`, `os.statvfs`) — `shutil.disk_usage`,
  load shown as unavailable; Linux numbers unchanged.

## Phase 3 — security (PARTIALLY IMPLEMENTED)

| Item from SECURITY_AUDIT_V2 | V3 status |
|---|---|
| 1 DNS rebinding in outgoing webhooks | **IMPLEMENTED AND VERIFIED.** `outhooks.checked_target` resolves once and checks every address; `post_pinned` connects to that address with SNI + `assert_hostname` = the real host, CA-verified, no redirects. Tests: real TLS handshake to 127.0.0.1 with a certificate for `hooks.example.test` (accepted), certificate for another name (refused), rebinding DNS mock (public then 127.0.0.1) → one lookup, connection to the public address only. |
| 2 Open redirect via `_redirects` on `codeskys.com/sites/` | **Closed for live sites (V3):** external redirect targets are honoured only on the site's own subdomain, never under `/live/<slug>/` (test `test_no_open_redirect_from_the_codeskys_origin`). Earlier note: live uploads are served at `/live/<slug>/` and `<slug>.apps.codeskys.com`; V2 artifacts (the only source of `_redirects`) are not created by any live route. Re-check when Phase 8 wires rules into live serving (must stay on the separate sites domain). |
| 3 Path-based sites share the main origin | Live: CSP `sandbox` without `allow-same-origin` (pre-existing). Separate domain is the configured live path. |
| 4 DDoS, dependency/image scanning, email verification | Email verification exists in live (migration 11, OTP). Scanning: NOT IMPLEMENTED. DDoS: BLOCKED BY INFRASTRUCTURE (needs upstream). |
| 5 SQLite single-node | Unchanged; documented limitation. |

## Feature matrix (V3 requirement → status)

"pre" = existed in the live tree before V3. Evidence = test files unless stated.

| § | Area | Status | Evidence / missing dependency |
|---|---|---|---|
| 4 | GitHub public import, branch select, nested apps, empty repos | IMPLEMENTED AND VERIFIED (pre) | test_github_import, staging run 19 Nov |
| 4 | GitHub private via GitHub App | IMPLEMENTED BUT NOT LIVE VERIFIED (pre) | test_providers; OAuth secret not set on VPS |
| 4 | GitLab / Bitbucket build contexts | IMPLEMENTED BUT NOT LIVE VERIFIED | test_composegen; never built on Coolify |
| 4 | ZIP upload (static + runnable) | IMPLEMENTED AND VERIFIED (pre) | test_uploads, test_upload_builds; live since 14 Nov |
| 4 | Incoming webhooks: GitHub HMAC-SHA256, GitLab token (constant-time), replay/duplicate delivery ids ignored | IMPLEMENTED AND VERIFIED (pre) | `kova/webhooks.py`; tests/test_providers.py |
| 4 | Git LFS, submodules, tag/commit picker, Bitbucket OAuth/webhooks | NOT IMPLEMENTED | |
| 5 | Framework presets (22) | IMPLEMENTED AND VERIFIED (pre) | 46/46 local E2E (19 Nov); see FRAMEWORK_MATRIX |
| 5 | Go, Rust, Ruby, .NET, Deno, Bun presets | NOT IMPLEMENTED (Dockerfile path only) | |
| 6 | Repository analysis (multi-app, env, DBs, confidence) | IMPLEMENTED AND VERIFIED (V2, reconciled) | test_analyzer; opt-in UI not yet browser-checked |
| 7 | Pre-deployment validation (refusals, Svelte adapter, outdir mismatch, secrets scan) | PARTIALLY IMPLEMENTED (pre) | projectscan/buildpolicy tests; vulnerability scan missing |
| 8 | Build engine (Coolify, policy, limits, cancel, retry once) | PARTIALLY IMPLEMENTED (pre) | isolated build workers / BuildKit cache: BLOCKED BY INFRASTRUCTURE |
| 9 | Deployment engine incl. compose multi-service, managed DB sidecars | IMPLEMENTED BUT NOT LIVE VERIFIED (pre) | staging 19 Nov; Docker has only 31 address pools |
| 10 | History, config snapshots, compare | IMPLEMENTED AND VERIFIED (V2) | test_logs_diagnosis; rollback of history is refused by live rule |
| 10 | Blue-green, canary, traffic split, approvals | NOT IMPLEMENTED | single VPS |
| 11 | Preview target per branch | IMPLEMENTED AND VERIFIED (pre) | PR previews, protected previews: NOT IMPLEMENTED |
| 12 | Static hosting without container (live uploads) | IMPLEMENTED AND VERIFIED (pre) | test_uploads |
| 12 | Live sites: `_redirects` (301/302/410, splats, `:params`, 200 rewrites/SPA), `_headers`, pretty URLs, immutable hashed assets, ETag/304 | IMPLEMENTED AND VERIFIED (V3, `uploads.serve_site`) | test_upload_rules (8); gzip/Brotli: NOT IMPLEMENTED (left to the proxy) |
| 13 | CDN / image optimisation | NOT IMPLEMENTED | |
| 14 | SSR frameworks (Next, Nuxt, SvelteKit node, Astro) | IMPLEMENTED AND VERIFIED (pre) | local E2E 19 Nov |
| 15–16 | Serverless functions, edge runtime | NOT IMPLEMENTED | need isolated function workers |
| 17 | Managed databases as compose sidecars (`KOVA_MANAGED_DATABASES`, default off) | IMPLEMENTED BUT NOT LIVE VERIFIED (pre) | test_managed_db; staging 19 Nov |
| 17.1 | Shared-server PostgreSQL provisioning (database + restricted role per resource) | IMPLEMENTED AND VERIFIED (V4) | `kova/dbservice.py`; test_dbservice RealPostgres vs pgvector/pgvector:pg16 |
| 17.2 | PostgreSQL + pgvector | IMPLEMENTED AND VERIFIED (V4) | RealPostgres.test_pgvector (nearest-neighbour query) |
| 17.3 | MySQL / MariaDB provisioning | IMPLEMENTED AND VERIFIED (V4) | RealMysql vs mariadb:11.4 (MySQL 8 not run) |
| 17.4 | Cross-tenant isolation (connect, list, read, escalate, files, programs) | IMPLEMENTED AND VERIFIED (V4) | RealPostgres/RealMysql.test_tenants_are_isolated |
| 17.5 | Credentials: generated, encrypted, shown once, rotation kills the old password | IMPLEMENTED AND VERIFIED (V4) | DbServiceApi + Real*.rotation |
| 17.6 | Connection string written to the project's encrypted env var | IMPLEMENTED AND VERIFIED (V4) | test_create_attaches_an_encrypted_env_var… |
| 17.7 | Storage quota: measure, read-only, suspend at 150 %, admin unsuspend, owner notification | IMPLEMENTED AND VERIFIED (V4) | test_quota…, Real*.quota |
| 17.8 | Per-plan database count, connection limits | IMPLEMENTED AND VERIFIED (V4) | test_plan_limit…; MAX_USER_CONNECTIONS / CONNECTION LIMIT |
| 17.9 | Dashboard: Databases card (create, usage, new password, delete with typed name) | IMPLEMENTED BUT NOT LIVE VERIFIED (V4) | `app.js databasesCard`; `node --check` only — no browser |
| 17.10 | Project delete drops its databases; refuses when it cannot | IMPLEMENTED AND VERIFIED (V4) | test_project_delete_drops_databases… |
| 17.11 | Server compose (profiles postgres/mysql, internal network, limits, health) | IMPLEMENTED BUT NOT LIVE VERIFIED (V4) | `infra/dbservice/`; `docker compose config` valid |
| 17.12 | Deployed apps reach their database (automatic after one-time host port + firewall rule) | BLOCKED BY INFRASTRUCTURE | mechanism verified locally (own-network container → host gateway → own DB; other tenant refused); VPS needs the published bridge port + one `codeskys-student-fw` ACCEPT rule (owner approval) — `infra/dbservice/README.md` §3 |
| 17.13 | Encrypted database backups, integrity check, restore, retention (host script) | IMPLEMENTED AND VERIFIED (V4) | `infra/dbservice/backup.py`; tests/test_dbbackup.py (6, real PostgreSQL + MariaDB): restore-verify into scratch db, tamper + wrong key detected, owner keeps access after restore |
| 17.13a | Scheduled backups (timer) and off-server copy | NOT IMPLEMENTED | needs a systemd timer/cron on the VPS (owner) and an off-site target |
| 17.14 | Redis / MongoDB as shared managed services | NOT IMPLEMENTED | sidecar path (17) covers them per project |
| 18.1 | S3-compatible object storage service (Garage), private bucket + own key per bucket | IMPLEMENTED AND VERIFIED (V4) | `kova/objectstore.py`; test_objectstore RealGarage (Garage v1.0.1, boto3 client) |
| 18.2 | Cross-tenant isolation (read, list, write, delete, policy, create bucket) | IMPLEMENTED AND VERIFIED (V4) | RealGarage.test_isolation_multipart_and_quota |
| 18.3 | Signed temporary URLs (SigV4, ≤ 1 h; expire; tamper-proof) | IMPLEMENTED AND VERIFIED (V4) | AWS published test vector + RealGarage.test_signed_urls… |
| 18.4 | Multipart uploads | IMPLEMENTED AND VERIFIED (V4) | RealGarage (boto3 multipart) |
| 18.5 | Storage quota (size + object count, enforced by Garage), usage measurement | IMPLEMENTED AND VERIFIED (V4) | RealGarage: over-quota PUT refused; usage API |
| 18.6 | Credentials in encrypted S3_* env vars, secret shown once, key rotation | IMPLEMENTED AND VERIFIED (V4) | StorageApi + RealGarage rotation |
| 18.7 | File browser + download links in dashboard | IMPLEMENTED BUT NOT LIVE VERIFIED (V4) | `app.js storageCard`; no browser |
| 18.8 | Bucket delete (empties first), project delete cleanup | IMPLEMENTED AND VERIFIED (V4) | RealGarage delete → admin 404; StorageApi project delete |
| 18.9 | Server compose + config/layout scripts | IMPLEMENTED BUT NOT LIVE VERIFIED (V4) | `infra/storage/`; compose valid; `init_layout.py` run against test Garage |
| 18.10 | Apps reach storage (bridge port + firewall rule) | BLOCKED BY INFRASTRUCTURE | owner: `codeskys-student-fw` ACCEPT tcp 3900 |
| 18.11 | Lifecycle rules, CORS, bucket backups, public buckets | NOT IMPLEMENTED | |
| 19 | Persistent volumes (beyond managed DB sidecar volumes) | NOT IMPLEMENTED | Coolify volume API not wired |
| 20–21 | Queues, managed Redis cache | NOT IMPLEMENTED | |
| 22 | Forms (pre) | PARTIALLY IMPLEMENTED | email, attachments: NOT IMPLEMENTED |
| 23 | Env vars, encryption, masking, log redaction | IMPLEMENTED AND VERIFIED (pre + V2) | test_logs_diagnosis |
| 24 | Subdomains, custom domains, tls-ask | IMPLEMENTED BUT NOT LIVE VERIFIED (pre) | |
| 25 | Logs: search, filter, download, rule diagnosis | IMPLEMENTED AND VERIFIED (V2 + live diagnosis.py) | UI not browser-checked after merge |
| 26 | Host metrics, capacity estimate | IMPLEMENTED AND VERIFIED (V2) | per-app metrics: BLOCKED BY INFRASTRUCTURE (cAdvisor) |
| 27–31 | Analytics, APM, autoscaling, multi-node, registry | NOT IMPLEMENTED | |
| 32 | Outgoing webhooks SSRF + DNS rebinding | IMPLEMENTED AND VERIFIED (V3) | test_outhooks |
| 33–35 | Untrusted workload hardening (pre: cap_drop, no-new-privileges, pids, mem/cpu; gateway scope) | PARTIALLY IMPLEMENTED (pre) | gVisor/seccomp profiles, egress controls: NOT IMPLEMENTED |
| 36 | CLI (login…delete, env, domains, scoped tokens) | IMPLEMENTED AND VERIFIED (V2, fixed in V3) | test_cli on Windows; databases/storage/functions/preview/metrics commands: NOT IMPLEMENTED |
| 37 | OpenAPI, `/api/v1`, scoped tokens | IMPLEMENTED AND VERIFIED (V2) | SDKs, idempotency keys: NOT IMPLEMENTED |
| 38–53 | CI/CD, teams, SSO, editor, templates marketplace, education, billing entitlements, admin, status page, DR | NOT IMPLEMENTED (pre-existing billing/UPI/admin unchanged) | |
| 54–57 | IaC, feature flags, cost, capacity measurement | NOT IMPLEMENTED in V3 | V2 CAPACITY_AND_COST is an estimate, not a measurement |

## Test execution log (this session, 28 Nov 2026)

| Run | Command | Result |
|---|---|---|
| Baseline, live tree before any change | `cd kova && python -m pytest -q` | **719 passed**, 514 subtests, 413 s |
| After the textual V2 merge (before fixes 6–12) | same | 22 failed, 762 passed (all failures in V2 test files; none in live tests) |
| Targeted after fixes | `pytest tests/test_analyzer.py tests/test_outhooks.py tests/test_cli.py tests/test_sysmetrics.py tests/test_migration_v14.py tests/test_static_hosting.py` | 17 + 10 + 4 + 3 + 2 + 19 passed |
| Dashboard API smoke, local server :5077 | `python -I ux_api_smoke.py http://127.0.0.1:5077` | **25/25 passed** (upload→ready→/live, rules, log search/download, diagnosis, webhooks + SSRF refusal, read-token 403 on deploy, OpenAPI, admin metrics, student 403) |
| Final full suite (after all fixes) | `cd kova && python -m pytest -q` | **783 passed, 0 failed**, 596 subtests, 1135 s |

Not executed in V3: browser E2E, framework builds on Docker, staging, any VPS command.

## User-visible differences introduced by V3 (owner UX rule)

Additive only; no existing page, button or workflow was removed or renamed:
1. Import page: an "Analyse the whole repository" button under the fetched repository (read-only panel).
2. Failed deployment page: a "Why this deployment failed" card above the log (rule-based, support-safe text for students).
3. Deployment log toolbar: a "Download log" button.
4. Project settings: an "Outgoing webhooks" card (between Git and authorization cards).
5. Account → API tokens: a scope badge and scope choice; the help line shows `/api/v1` and the OpenAPI link.
6. Admin: a "Server & capacity" tab.
7. Framework icon map gained entries (no visible change unless such a project exists).
8. Uploaded sites (the student's own pages, not the dashboard): a `_redirects` / `_headers` file is now honoured,
   `/about` serves `about.html` when it exists, and content-hashed assets are cached for a year. Sites without
   those files behave as before (test `test_a_site_without_rule_files_behaves_as_before`).

## Session report — 28 Nov 2026 (session 8c651f0f)

Commits on `feature/platform-upgrade-v3` (local only, not pushed): `b0d2ec3` baseline of the live tree,
`31b0afe` reconciled V2 merge + security fixes, `7fa17ef` `_redirects`/`_headers` on live sites,
`f021b40` tracker. Packages in `C:\Users\aksha\Downloads` (built from `f021b40`, base `origin/main` @ `690bd96`):

| File | sha256 |
|---|---|
| `codeskys-upgrade-v3.bundle` (`git bundle verify` OK; prerequisites are on GitHub) | `191c99f5cc61405ddeb87614fab2d9a35e69777be0cb2692b5b432e5958ad52a` |
| `codeskys-upgrade-v3.patch` (`git apply --check` clean on `origin/main`) | `a689a3154399f32290155b04795cb1374025aec7f96a97f63a8c948949d488f0` |
| `codeskys-kova-v3.zip` (`git archive`; no `instance/`, `.env` or database) | `b719710051b03670e6327ee5f152d07d28984d801894ad8520eecbc9aa7c3ebb` |

Matrix above: 34 rows — 16 IMPLEMENTED AND VERIFIED, 4 IMPLEMENTED BUT NOT LIVE VERIFIED, 5 PARTIALLY
IMPLEMENTED, 9 NOT IMPLEMENTED. Rows are grouped unevenly (one row covers §38–§53), so no completion
percentage is given; split the rows per requirement before computing one. New this session: 3 security fixes
(webhook DNS rebinding, unpinned/traversal build contexts, open redirect for live sites), live-site rules, 5
bug fixes found while verifying V2. **Production verification: none** — nothing was released, and Docker
Desktop was not running, so no real framework build ran this session (the last real runs are the 19 Nov
local E2E 46/46 and staging runs, before the V2 merge).

Release gate (owner approval needed, in order): visual browser check → staging image of this branch → the
19 Nov E2E set on staging → website + gateway release (the gateway carries the build-context fix).
