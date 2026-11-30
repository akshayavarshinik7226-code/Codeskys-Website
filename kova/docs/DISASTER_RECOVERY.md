# Codeskys disaster recovery

What can be recovered, how, and what has actually been tested. Nothing here has been run on the
production VPS yet: every step needs the owner's approval first.

## What is backed up

| Data | Tool | Schedule (when installed) | Verified by |
|---|---|---|---|
| Platform database (`kova.db`: users, projects, deployments, billing records, settings) | `infra/platform/backup.py` | every 6 h (`codeskys-platform-backup.timer`) | restore into a scratch folder, `PRAGMA integrity_check`, row counts, SHA-256 |
| Instance files: uploaded sites, form attachments, **secret and encryption key files** | same file, `--instance` | same | per-file SHA-256 after restore |
| Managed PostgreSQL / MySQL / MongoDB / Redis tenants | `infra/dbservice/backup.py` | daily (`codeskys-dbbackup.timer`) | restore into `cs_verify_*`, row counts |
| Object storage (Garage) buckets | **not backed up** | — | — (see Gaps) |
| Coolify itself and running containers | not covered here | — | rebuilt by redeploying from Git / the stored upload |

Backups are encrypted (Fernet: AES-128-CBC + HMAC-SHA256). The key files
(`/etc/codeskys/secrets/platform-backup.key`, `dbbackup.key`) must be copied **off the server**
(password manager), or a lost VPS means unreadable backups. Set `CODESKYS_PLATFORM_BACKUP_OFFSITE` so each
backup is also copied off the VPS (e.g. `rclone copy --` to any S3-compatible bucket); `status.json` records
whether that copy worked.

## Install (owner approval needed)

```sh
sudo mkdir -p /opt/codeskys-platform /etc/codeskys/secrets
sudo cp infra/platform/backup.py /opt/codeskys-platform/
python3 /opt/codeskys-platform/backup.py new-key | sudo tee /etc/codeskys/secrets/platform-backup.key >/dev/null
sudo chmod 600 /etc/codeskys/secrets/platform-backup.key
cat <<'EOF' | sudo tee /etc/codeskys/platform-backup.env
CODESKYS_PLATFORM_BACKUP_KEY_FILE=/etc/codeskys/secrets/platform-backup.key
CODESKYS_PLATFORM_BACKUP_DIR=/var/backups/codeskys-platform
CODESKYS_PLATFORM_DB=/path/to/website/data/kova.db
CODESKYS_PLATFORM_INSTANCE=/path/to/website/data
EOF
sudo cp infra/platform/codeskys-platform-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now codeskys-platform-backup.timer
sudo systemctl start codeskys-platform-backup.service && cat /var/backups/codeskys-platform/status.json
```

`python3 -m pip install cryptography` is the only dependency.

## Restore the platform (website lost or database corrupted)

1. Stop the website container (Coolify → website → Stop) so nothing writes to the old data.
2. Pick a backup: `python3 backup.py list`, then `python3 backup.py verify --file <file>` (must print `"ok": true`).
3. `python3 backup.py restore --file <file> --to /restore/kova-YYYYMMDD` (the folder must be empty).
4. Point the website's data volume at the restored folder (or copy its contents into the empty volume),
   keeping file ownership the same as the container user.
5. Start the website. Check `/health`, sign in as an administrator, open a project and reveal one
   environment variable (proves the encryption key came back), and check `/status`.
6. Deployments keep running in Coolify during this; anything deployed after the backup's time must be
   redeployed (the restored database does not know about it).

**Recovery point:** up to 6 hours (timer interval). **Recovery time:** minutes for the database; longer
for large instance folders (restore reads the whole backup into memory: plan RAM ≥ 2 × backup size).

## Tested

| Test | Where | Result |
|---|---|---|
| Backup → verify → restore into an empty folder → **a fresh website process boots from it**, the student signs in and an encrypted environment variable decrypts to its original value | `tests/test_platform_backup.py` (local, Windows, 30 Nov 2026) | PASS |
| Flipped byte, truncated file, wrong key → refused | same | PASS |
| Scheduled mode: retention, `status.json`, CLI verify exit code | same | PASS |
| Managed database restore (PostgreSQL, MariaDB, MySQL 8.4, MongoDB, Redis) | `tests/test_dbbackup.py` against real containers (29 Nov 2026) | PASS |
| Any restore on the production VPS | — | **NOT RUN** |

Disaster recovery is therefore **implemented and locally verified, not production-verified**. Run step
2–5 on a staging copy once after installing, and record the date here.

## Gaps

* Object storage buckets are not backed up (Garage has no built-in snapshot; plan: nightly `rclone sync`
  of each bucket to an off-site S3 target with the per-bucket keys).
* The VPS itself (Coolify database, Traefik config) is not covered: snapshot the VPS at the provider.
