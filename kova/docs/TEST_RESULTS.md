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
