# Managed databases — operator setup

`kova.dbservice` creates one database plus one restricted login per managed database on a shared
PostgreSQL (optionally with pgvector), MySQL 8.4 / MariaDB 11.4, Redis 7 or MongoDB 7 server. This folder
runs those servers. Profiles: `postgres`, `mysql` (MariaDB) or `mysql8`, `redis`, `mongo` — nothing starts
unless named.

## 1. Start the servers (optional profiles)

```sh
cp dbservice.env.example dbservice.env        # set two long random passwords; chmod 600
docker compose --env-file dbservice.env --profile postgres up -d          # add --profile mysql if wanted
```

Memory: each server is capped at 512 MB by default (`PG_MEMORY`, `MYSQL_MEMORY`). Measured on
28 Nov 2026 in tests: an empty PostgreSQL 16 database is 7.6 MB on disk (`pg_database_size`), so the default 256 MB quota
holds a few hundred thousand small rows; plan disk as `quota × number of databases`.

## 2. Let the website provision

Join the website container to the internal network and set, in the website's environment:

```
KOVA_DBSERVICE_POSTGRES_ADMIN_URL=postgresql://postgres:<PG_ADMIN_PASSWORD>@codeskys-pg:5432/postgres
KOVA_DBSERVICE_POSTGRES_HOST=codeskys-pg:5432
KOVA_DBSERVICE_PGVECTOR=1
KOVA_DBSERVICE_MYSQL_ADMIN_URL=mysql://root:<MYSQL_ADMIN_PASSWORD>@codeskys-mysql:3306
KOVA_DBSERVICE_MYSQL_HOST=codeskys-mysql:3306
KOVA_DBSERVICE_REDIS_ADMIN_URL=redis://default:<REDIS_ADMIN_PASSWORD>@codeskys-redis:6379/0
KOVA_DBSERVICE_REDIS_HOST=codeskys-redis:6379
KOVA_DBSERVICE_MONGO_ADMIN_URL=mongodb://root:<MONGO_ADMIN_PASSWORD>@codeskys-mongo:27017/?authSource=admin
KOVA_DBSERVICE_MONGO_HOST=codeskys-mongo:27017
KOVA_DBSERVICE_QUOTA_MB=256
KOVA_DBSERVICE_CONNECTION_LIMIT=10
```

`docker network connect codeskys-dbservice <website container>`. Without an admin URL the engine is
shown as "not available on this server" and nothing is created.

## 3. Let deployed apps reach their databases (one-time, then automatic)

Coolify puts every network of a service on every container, so a shared database network would also
join student apps to each other. Instead, apps reach the server the way they reach the runtime
gateway: through the host, on one published port that the student firewall allows.

1. Publish the server on the Docker bridge address only, e.g. add to the `postgres` service:
   `ports: ["172.17.0.1:55432:5432"]` (and `172.17.0.1:53306:3306` for MySQL). Never `0.0.0.0`.
2. Allow exactly that port from student networks in `codeskys-student-fw` (the firewall otherwise blocks
   student → host traffic): one ACCEPT rule for `tcp dport 55432` to `172.17.0.1`, placed before the
   host-block rule. This is a VPS change and needs the owner's approval.
3. Set `KOVA_DBSERVICE_POSTGRES_HOST=172.17.0.1:55432` (and `KOVA_DBSERVICE_MYSQL_HOST=...`).

From then on every new managed database's `DATABASE_URL` points there automatically; nothing is done per
app. Verified locally on 28 Nov 2026: an app container on its own network connected through the host
gateway to its own database (create/insert/select), and the same login was refused by the other tenant's
database and by `postgres` ("User does not have CONNECT privilege").

## What a tenant can and cannot do (tested, `tests/test_dbservice.py`, real servers)

* Can: everything inside its own database (tables, indexes, pgvector).
* Cannot: connect to another tenant's database, `postgres` or `template1`; see other databases
  (MySQL `SHOW DATABASES`); create roles/users or databases; become superuser; `COPY … PROGRAM`;
  read server files (`pg_read_file`, `LOAD_FILE`); grant itself global privileges; read `mysql.user`.
* Over quota: read-only (MySQL keeps SELECT/DELETE/DROP so space can be freed); at 150 %: no logins
  until an administrator uses `POST /api/admin/databases/<id>/unsuspend`.

### Redis and MongoDB specifics (tested, `tests/test_dbservice_kv.py`, Redis 7.4 and MongoDB 7)

* **Redis** is one shared server with an ACL user per resource. The app must prefix every key and
  channel with `REDIS_KEY_PREFIX` (`cs_p<project>_<tag>:`; set automatically next to `REDIS_URL`; ioredis
  `keyPrefix`, BullMQ `prefix`, redis-py key names). Refused for a tenant: other prefixes and unprefixed keys,
  `KEYS`/`SCAN`/`RANDOMKEY`/`DBSIZE`, `FLUSH*`, `SELECT`, `CONFIG`, `INFO`, `CLIENT LIST`, `ACL`, `PUBSUB`,
  `FUNCTION`, `DEBUG`, `MONITOR`, Lua touching keys outside the prefix. Redis has no per-user memory quota
  or connection limit: usage is the sum of `MEMORY USAGE` of the prefix's keys (over quota: reads and
  deletes only; far over: user switched off); `maxclients` caps the whole server. ACL users are saved to
  `/data/users.acl` and survive restarts (verified with a restart, 29 Nov 2026).
* **MongoDB** gets a database and a user defined in it with `readWrite` + `dbAdmin` there only;
  `listDatabases` shows the tenant only its own. No per-user connection limit exists (`--maxConns` caps
  the server). Over quota: `read` + `dbAdmin` (collections can be dropped); far over: no roles.

## 4. Backups (host, encrypted, verified by restore)

`backup.py` runs on the host (it uses `docker exec`). All five engines: PostgreSQL (`pg_dump -Fc`),
MySQL 8 / MariaDB, MongoDB (`mongodump --archive`), Redis (the tenant's prefix, DUMP/RESTORE with TTLs).
Every file is Fernet-encrypted, recorded with its SHA-256 and source row counts in `manifest.json`, and
`verify` restores it into a scratch database and compares the counts. Tested against real servers:
`tests/test_dbbackup.py` (restore after data loss, tampering and wrong key detected, retention).

Daily schedule (VPS — owner approval):

```sh
install -d /opt/codeskys-dbservice /etc/codeskys/secrets
install -m 0644 backup.py /opt/codeskys-dbservice/
python3 backup.py new-key > /etc/codeskys/secrets/dbbackup.key && chmod 600 /etc/codeskys/secrets/dbbackup.key
install -m 0600 dbbackup.env.example /etc/codeskys/dbbackup.env      # then edit
install -m 0644 codeskys-dbbackup.service codeskys-dbbackup.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now codeskys-dbbackup.timer
```

`backup.py scheduled` backs up every `cs_p*` database of each engine, verifies each new file by a test
restore, writes `status.json` (exit 1 on any failure, so `systemctl --failed` shows it) and then runs
`CODESKYS_BACKUP_OFFSITE` when everything passed. **Backups on the VPS alone do not survive losing the VPS**:
the off-server copy needs a remote the owner sets up (BLOCKED BY EXTERNAL CONFIGURATION until then).
Keep the key file somewhere other than the VPS as well, or the backups cannot be decrypted.
