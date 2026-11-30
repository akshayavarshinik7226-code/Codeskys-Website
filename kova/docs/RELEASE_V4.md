# Releasing V4 (branch `feature/platform-upgrade-v4`) — and rolling it back

**Nothing here has been run.** Every step on the VPS needs the owner's explicit approval
(memory rule: preserve the Codeskys UX, test the full UI flow first, report user-visible differences —
listed at the end of `UPGRADE_TRACKER.md`).

## What changes

* Code: V3 (V2 merge + fixes) and V4 (databases, storage, functions, monitoring, teams, MFA, site
  performance, forms, institutions, entitlements, platform DR) — `git diff ede5fef..HEAD` is 63 files.
* Database: migrations **14 → 27** (production is at 13). 25 pipelines, 26 AI gateway, 27 volumes — all additive. All are additive (new tables / new columns
  with defaults). Migration 18 rebuilds `managed_databases` to widen a CHECK; that table is created by
  migration 15, so it does not exist in production yet. `tests/test_migration_v14.py` upgrades a schema-13 database.
* Python dependencies added to `requirements.txt`: `psycopg[binary]`, `PyMySQL`, `redis`, `pymongo`
  (only used when the managed services are configured), `Pillow>=11.3`, `Brotli>=1.1`.
* New optional environment variables (all off / safe by default): `KOVA_DBSERVICE_*`, `KOVA_STORAGE_*`,
  `KOVA_FUNCTIONS_RUNNER_URL`/`_TOKEN`/`_LOG_DAYS`, `KOVA_MONITOR_INTERVAL` (300), `KOVA_STATUS_INTERVAL`
  (120), `KOVA_METRICS_INGEST_TOKEN` (empty = ingestion refused), `KOVA_METRICS_KEEP_DAYS` (90),
  `KOVA_SITE_CACHE_DIR` (instance/site-cache), `KOVA_BUILD_MINUTES_*` (report-only by default),
  `KOVA_PIPELINES_RUNNER_URL`/`_TOKEN`, `KOVA_PIPELINE_IMAGES`/`_PARALLEL`/`_ARTIFACT_DAYS`/`_RUN_TIMEOUT`,
  `KOVA_AI_GATEWAY` (0), `KOVA_AI_TIMEOUT`, `KOVA_AI_MONTHLY_BUDGET_USD`, `KOVA_AI_TOKENS_<PLAN>`.
* New optional host services: `infra/pipelines` (runner + firewall rule), `infra/volumes` (agent),
  plus the earlier `infra/metrics`, `infra/platform`, `infra/dbservice`, `infra/storage`, `infra/functions`.
* Behaviour changes visible without any new configuration: uptime probes of live deployments every
  5 min (outbound GETs from the website), the `/status` page, compression on uploaded sites, build-minute
  measurement and alerts (report-only by default; see step 3),
  concurrent-build queueing, password change signs out other browsers.

## Before the release

1. Browser check of every new screen on a local or staging instance (the list in the tracker).
2. Copy production `kova.db` (never the live file): `sqlite3 kova.db ".backup /tmp/kova-copy.db"`, then on a
   staging container: start the new image with `DATABASE=/tmp/kova-copy.db` and confirm `/health`, sign-in,
   projects list, billing page, admin overview. Migrations run on start.
3. **Build minutes ship in report-only mode** (`KOVA_BUILD_MINUTES_MODE=report`, the default): usage is
   measured, shown and alerted, nothing is blocked. Before ever setting `enforce`, run on the sanitized
   copy: `python manage.py build-minutes-impact --db /tmp/kova-copy.db` (read-only; also
   `GET /api/admin/build-minutes/impact`) and give overrides where needed. Enforcement then applies a grace
   (`KOVA_BUILD_MINUTES_GRACE_PCT`, 10 %), and accounts older than `KOVA_BUILD_MINUTES_ENFORCE_FROM` stay
   report-only for `KOVA_BUILD_MINUTES_EXISTING_GRACE_DAYS` (30). Allowances per plan:
   `KOVA_BUILD_MINUTES_HOBBY` / `_PRO` / `_TEAM` / `_PREMIUM`.
4. Run `python -m pytest -q` on the release commit (expect the `TEST_RESULTS_V4.md` numbers).
5. Take a platform backup (`infra/platform/backup.py backup`, or at least the `.backup` copy above) and
   note the current website image tag for rollback (as in previous releases: `/root/pre-<name>/rollback.sh`).

## Release

1. Build the website image from this branch (same Dockerfile; it installs `requirements.txt`).
2. Deploy it through Coolify as before (website only). The gateway image carries the V3 build-context
   fix — release it separately, as for 9c7707a9/3df8615c.
3. Watch `/health`, the worker log (`monitor sweep`, `deploy` jobs) and `/status` for 30 minutes.
4. Optional services, each separately approved: `infra/dbservice`, `infra/storage`, `infra/functions`,
   `infra/metrics`, `infra/platform` backup timer (see each README).

## Rollback

* **Code:** redeploy the previous website image tag (rollback script from step 5). The new tables and
  columns are ignored by the old code (it reads `projects` and `project_forms` with `SELECT *` and never
  uses `team_id` / `notify_emails`), so **no database rollback is needed**.
* **Database (only if a migration itself failed):** stop the website, restore the copy taken in step 2/5
  (`sqlite3` backup or `infra/platform/backup.py restore` into an empty folder and point the volume at it).
  Data written after the backup is lost — that is why the code-only rollback is preferred.
* **Optional services:** `docker compose --profile … down` in the service's folder; then remove the
  corresponding `KOVA_*` variables so the website reports the feature as unavailable.
