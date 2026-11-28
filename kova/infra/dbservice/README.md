# Managed databases — operator setup

`kova.dbservice` creates one database plus one restricted login per managed database on a shared
PostgreSQL (optionally with pgvector) or MySQL/MariaDB server. This folder runs those servers.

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

Backups are not part of this module yet (they need `pg_dump`/`mysqldump` on the website host).
