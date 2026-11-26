# Releasing platform upgrade v2 — production checklist and rollback

**Nothing in this document has been run against production.** It needs the owner's approval.
The upgrade is additive: migration 7 only adds columns/tables with defaults, existing projects,
deployments, tokens and payments behave exactly as before.

## 0. Before you start

* Merge `feature/platform-upgrade-v2` into a release branch; run the suite locally:
  ```bash
  cd kova
  python -m pytest -q                         # expect 387 passed
  python -m compileall -q kova cli tests
  node --check kova/static/js/app.js && node --check kova/static/js/api.js
  ```
* Optional but recommended on a machine with Docker: `python tests/e2e/framework_builds.py`.

## 1. Back up (on the VPS)

```bash
STAMP=$(date +%Y%m%d-%H%M)
mkdir -p ~/codeskys-backups/$STAMP
cd /path/to/Codeskys-Website                # your deployment checkout
git rev-parse HEAD > ~/codeskys-backups/$STAMP/commit.txt
# Consistent SQLite copy while the app runs:
sqlite3 kova/instance/kova.db ".backup '$HOME/codeskys-backups/$STAMP/kova.db'"
cp kova/.env ~/codeskys-backups/$STAMP/env.backup && chmod 600 ~/codeskys-backups/$STAMP/env.backup
cp kova/instance/*.key ~/codeskys-backups/$STAMP/ 2>/dev/null || true   # generated keys, if used
```
Keep `KOVA_ENCRYPTION_KEY` safe — losing it makes every stored token and secret unreadable.

## 2. Staging first

Run a second instance on another port with a **copy** of the database:
```bash
cp ~/codeskys-backups/$STAMP/kova.db /tmp/staging.db
KOVA_INSTANCE_DIR=/tmp/staging KOVA_PORT=5100 KOVA_INLINE_WORKER=1 \
  CODESKYS_WEBSITE_INSTANCE=staging python run.py     # with DATABASE pointed at the copy
```
Check: log in as an existing student; existing projects list; an existing deployment page; billing
page; upload a small ZIP; Admin → Platform → Server & capacity.

## 3. Release

```bash
git fetch && git checkout <release-commit>
pip install -r kova/requirements.txt          # no new dependencies in v2
# restart the web and worker processes the way you run them today, e.g.
sudo systemctl restart codeskys-web codeskys-worker
```
Migration 7 runs automatically on start (`db.migrate`).

New optional settings (`.env`):
```
KOVA_UPLOAD_MAX_MB=50
KOVA_ARTIFACT_RETENTION=5
KOVA_STATIC_SITES_DOMAIN=            # e.g. codeskys.site once wildcard DNS + proxy route exist
# KOVA_ARTIFACT_DIR / KOVA_UPLOAD_DIR default to instance/artifacts and instance/uploads
```
Reverse proxy: make sure request bodies up to `KOVA_UPLOAD_MAX_MB` + 1 MB reach Codeskys
(e.g. Caddy `request_body max_size`, nginx `client_max_body_size`).

## 4. Post-release verification

```bash
BASE=https://codeskys.com
curl -fsS $BASE/login -o /dev/null && echo "web ok"
curl -fsS $BASE/api/openapi.json | python -c "import sys,json; print(len(json.load(sys.stdin)['paths']), 'API paths')"
curl -fsSI $BASE/api/v1/auth/me | grep -i x-codeskys-api-version
sqlite3 kova/instance/kova.db "select max(version) from schema_version;"     # expect 7
sqlite3 kova/instance/kova.db "PRAGMA foreign_key_check;"                       # expect no rows
```
Then in the browser: an existing student logs in, an existing live deployment still opens, a test
ZIP publishes, the CLI works (`python kova/cli/codeskys.py login --url $BASE`).

## 5. Rollback

The code rollback is safe because migration 7 is additive — the old code ignores the new columns
and tables.

```bash
git checkout $(cat ~/codeskys-backups/$STAMP/commit.txt)
sudo systemctl restart codeskys-web codeskys-worker
```
Only if data must be restored (not needed for a plain code rollback):
```bash
sudo systemctl stop codeskys-web codeskys-worker
cp ~/codeskys-backups/$STAMP/kova.db kova/instance/kova.db
sudo systemctl start codeskys-web codeskys-worker
```
Restoring the database loses everything written after the backup (new users, payments,
deployments) — prefer the code-only rollback. Static sites uploaded after the release stop being
served by the old code (their files stay in `instance/artifacts` until removed).
