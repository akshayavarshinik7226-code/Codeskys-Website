# Test results — V4 session, 30 Nov 2026

Machine: Windows 11, Python 3.11.9, Docker Desktop 29.8 (started this session), Node for `node --check`.
All runs are local. **No test ran against the VPS, staging, Coolify, a browser or a payment provider.**

## Full regression suite

| When | Commit | Command | Result |
|---|---|---|---|
| after teams | `c542a2d` | `cd kova && python -m pytest -q` | **857 passed, 26 skipped, 0 failed**, 626 subtests, 1621 s |
| final | `6e7660a` | same | **895 passed, 26 skipped, 0 failed**, 626 subtests, 654 s |
| after the final suite | `fb130f1`–`20a3bb5` (bandwidth test, OpenAPI tags, pinned probes) | `pytest tests/test_entitlements.py tests/test_monitor.py tests/test_outhooks.py tests/test_institutions.py` | 5 + 12 + 27 passed (targeted; the full suite was not re-run after these three small commits) |

Skips: the real-server classes need `KOVA_TEST_*` variables (PostgreSQL, MySQL, Redis, MongoDB, Garage);
they were run separately below, except Garage.

## Real-server runs (throwaway local containers, removed afterwards)

| Target | Command | Result |
|---|---|---|
| pgvector/pgvector:pg16, mariadb:11.4, redis:7-alpine, mongo:7 | `KOVA_TEST_PG_ADMIN=… KOVA_TEST_MYSQL_ADMIN=… KOVA_TEST_REDIS_ADMIN=… KOVA_TEST_MONGO_ADMIN=… pytest tests/test_dbservice.py tests/test_dbservice_kv.py` | **23 passed, 0 skipped**, 42 subtests |
| mysql:8.4 | `KOVA_TEST_MYSQL_ADMIN=… pytest tests/test_dbservice.py -k RealMysql` | **2 passed**, 6 subtests |
| Function runner (python:3.12-alpine, node:20-alpine) | part of the full suite (`RealRunner`, Docker running) | passed |
| Metrics collector against the local Docker daemon | `pytest tests/test_monitor.py` | 11 passed (incl. `test_samples_real_containers`) |
| Garage v1.0.1 | — | **not run** this session (last: 29 Nov) |

## New test files this session (targeted runs)

| File | Covers | Result |
|---|---|---|
| tests/test_monitor.py | probes + alerts, SSL, components, status page, incidents, ingestion, traffic, authz, retention | 11 passed |
| tests/test_teams.py | 9 resource kinds hidden from outsiders, viewer/developer/admin/owner boundaries, revocation, invitations, limits, teams | 10 passed |
| tests/test_mfa.py | RFC 6238 vectors, enrolment, two-step login, replay, recovery codes, attempt cap, disable, admin reset, encrypted secret, sessions | 13 passed |
| tests/test_siteperf.py | br/gzip/identity, 304, AVIF/WebP/JPEG/PNG output decoded, width ladder, confinement, bomb, cache purge + sweep | 6 passed |
| tests/test_form_files.py | upload/download, refusals, cross-user download, recipient restriction, form.submitted webhook, file cleanup | 6 passed |
| tests/test_institutions.py | staff boundaries, CSV import, cohort plan, verification with a real HTTP probe, reviewer viewer access, review, report, formula escaping | 6 passed |
| tests/test_entitlements.py | build-minute refusal + notice, alerts, bandwidth alert without blocking, concurrency wait → start, admin overrides | 5 passed |
| tests/test_platform_backup.py | backup → verify → restore → fresh app boots + decrypts a secret; tamper/truncate/wrong key; scheduled + retention | 3 passed |

## Regression groups re-run after the authorization change

| Group | Result |
|---|---|
| teams, platform, forms, functions, dbservice, objectstore, outhooks, monitor, admin_security, disclosure, migration_v14 | 136 passed, 7 skipped |
| mfa, browsers, admin_security, github_app_login, platform, **billing, upi**, cli, teams (auth + payment regression) | 139 passed |
| siteperf, upload_rules, uploads, upload_builds, static_hosting, monitor | 81 passed |
| platform, queue, uploads, upload_builds, coolify, phase1, hosting, **billing, upi**, batch_a, github_import, deploy_diagnosis (after entitlements) | 287 passed |

## Static checks

`node --check` on `kova/static/js/app.js` and `login.js` after every UI change: OK.

## Not executed (reported separately, as required)

* Browser end-to-end tests of any screen (V3 and V4 screens have never been rendered).
* Real Docker framework builds (the 19 Nov 46/46 set) after V2–V4.
* Private repository, GitLab and Bitbucket deployments.
* Multi-service / full-stack ZIP deployments on Coolify.
* Garage storage integration (not re-run since 29 Nov; the 30 Nov role change touched `objectstore._project`).
* Controlled staging load test (20,000 registered students).
* Migration test on a copy of the production database.
* Any production backup or restore drill.

---

# Session 30 Nov 2026 (afternoon) — pipelines, AI gateway, volumes, browser verification

## Full suite

| When | Commit | Result |
|---|---|---|
| first attempt | `1255a4c` | **stalled for over 4 hours** and was stopped — it ran while other Docker tests (Garage, browser, compose) ran at the same time; the cause was not identified |
| clean re-run | `1c53a4a` + docs | `python -m pytest -v -o faulthandler_timeout=300`: **925 passed, 27 skipped, 0 failed**, 626 subtests, 14 min 40 s |

The 27 skips are the real-server classes that need `KOVA_TEST_*` variables: managed databases and their
backups (PostgreSQL, MySQL/MariaDB, Redis, MongoDB) and Garage. Garage was run separately this afternoon
(10 passed), the managed-database classes this morning (all engines passed); the database **backup**
classes last ran on 29 Nov.

## New and re-run real-infrastructure tests

| Target | Test | Result |
|---|---|---|
| Pipeline runner (`infra/pipelines/runner.py`) on Docker Desktop, python:3.12-alpine | tests/test_pipelines.py | **10 passed** (DAG, secrets masked, cache, artifacts, approval → deployment, retry, timeout, cancel of a running container, isolation: uid 65534 / CapEff 0 / read-only root / no network, schedule, push trigger, authz, documented examples valid) |
| Two real local OpenAI-compatible HTTP servers (one failing) | tests/test_aigateway.py | **5 passed** (off by default, fallback, metering incl. cost, streaming, limits, budget, key revocation, encrypted provider key, secrets redacted from prompts) |
| Garage 1.0.1 (throwaway container) | tests/test_objectstore.py with KOVA_TEST_GARAGE_* | **10 passed**, twice (incl. new lifecycle test); a 1 s signed-URL validity in the test was too tight on a loaded machine (now 3 s) |
| Docker named volumes + `docker compose` | tests/test_volumes.py | **6 passed** (data survives compose down/up; agent backup/verify/restore; restore refused while in use; sync removes only listed unused volumes) |
| Chrome via Playwright 1.48 (`channel=chrome`) | tests/e2e/browser_v4.py | **15/15 screens** (see tracker §18); found and fixed the secret-dialog bug |
| Build minutes modes | tests/test_entitlements.py | 7 passed |

## Not executed (reported separately, as required)

* Framework harness `tests/e2e/framework_builds.py` (real Docker builds, hardened run, HTTP check), 30 Nov:
  **13/15 PASS**; **FAIL Streamlit** (serves HTTP 200 without the app marker after 90 s), **FAIL Gradio**
  (`ModuleNotFoundError: No module named 'requests'` at start). The harness also printed harmless
  `UnicodeDecodeError` traces from reading Docker output with the Windows code page. Frameworks not in this
  harness (PHP, Laravel, Java/Spring Boot, Go, Rust, Rails, ASP.NET Core, Docker, Docker Compose) were not run.
* Any staging or production run; migrations on a production copy; load tests.
* Real GitHub/GitLab commit statuses (the pull_request → pipeline path is now tested: test_pipeline_webhooks, 3 passed).
* A real AI model (no provider configured; the gateway was tested against local stub servers).
* Coolify deployments with volumes (persistence verified with docker compose locally).
* Managed database tests were not re-run this afternoon (last: 30 Nov morning, all engines passed).
