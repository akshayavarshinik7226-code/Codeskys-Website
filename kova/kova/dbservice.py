"""Managed databases on shared instances: one database and one restricted login per resource.

Codeskys provisions real databases on database servers the operator runs (one PostgreSQL,
optionally with the pgvector extension, and one MySQL or MariaDB). Each managed database gets:

* its own database and its own login role, created with the server's admin connection, which is
  never shown to anyone. The role has no superuser, CREATEDB, CREATEROLE, replication or
  bypass-RLS rights, and a connection limit;
* ``CONNECT`` revoked from ``PUBLIC`` on the database (and on the server's ``postgres`` and
  ``template1``), so a tenant cannot even connect to another tenant's database;
* a generated password, stored encrypted, shown once at creation or rotation, and written into the
  project's encrypted environment variables (``DATABASE_URL`` by default), so deployments use it;
* a storage quota: a sweep measures the size; over quota the database becomes read-only (MySQL:
  only SELECT/DELETE/DROP are left so space can be freed; PostgreSQL: read-only by default for new
  sessions); at 150 % it is suspended (no logins) until an administrator lifts it.

Nothing is provisioned unless the operator sets the admin URL (``KOVA_DBSERVICE_POSTGRES_ADMIN_URL``,
``KOVA_DBSERVICE_MYSQL_ADMIN_URL``); without it the engines are reported as unavailable.
Backups run on the host: ``infra/dbservice/backup.py`` (all engines, encrypted, verified by a test restore).
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

from flask import Blueprint, current_app, jsonify, request

from .auth import current_user, login_required
from .crypto import EncryptionError, Secrets, secrets_for
from .db import audit, get_db, utcnow
from .ratelimit import rate_limit
from .security import for_student

bp = Blueprint("dbservice", __name__, url_prefix="/api")

ENGINES = {
    "postgresql": {"label": "PostgreSQL 16", "family": "postgres", "scheme": "postgresql", "port": 5432},
    "pgvector": {"label": "PostgreSQL 16 + pgvector", "family": "postgres", "scheme": "postgresql", "port": 5432},
    "mysql": {"label": "MySQL 8.4", "family": "mysql", "scheme": "mysql", "port": 3306},
    "mariadb": {"label": "MariaDB 11.4", "family": "mariadb", "scheme": "mysql", "port": 3306},
    "redis": {"label": "Redis 7", "family": "redis", "scheme": "redis", "port": 6379},
    "mongodb": {"label": "MongoDB 7", "family": "mongo", "scheme": "mongodb", "port": 27017},
}
FAMILIES = ("postgres", "mysql", "mariadb", "redis", "mongo")
DEFAULT_ENV = {"redis": "REDIS_URL", "mongodb": "MONGODB_URI"}
# How many managed databases one project may have, by the owner's plan (prices are unchanged).
PLAN_DATABASES = {"hobby": 1, "pro": 5, "team": 20, "premium": 20}
NAME = re.compile(r"^cs_[a-z0-9_]{4,40}$")
ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
SUSPEND_AT = 1.5


class DbServiceError(ValueError):
    """Safe to show to the project owner."""


def settings(cfg) -> dict:
    return {
        "postgres_admin_url": cfg.get("DBSERVICE_POSTGRES_ADMIN_URL", ""),
        "postgres_host": cfg.get("DBSERVICE_POSTGRES_HOST", ""),
        "mysql_admin_url": cfg.get("DBSERVICE_MYSQL_ADMIN_URL", ""),
        "mysql_host": cfg.get("DBSERVICE_MYSQL_HOST", ""),
        "mariadb_admin_url": cfg.get("DBSERVICE_MARIADB_ADMIN_URL", ""),
        "mariadb_host": cfg.get("DBSERVICE_MARIADB_HOST", ""),
        "redis_admin_url": cfg.get("DBSERVICE_REDIS_ADMIN_URL", ""),
        "redis_host": cfg.get("DBSERVICE_REDIS_HOST", ""),
        "mongo_admin_url": cfg.get("DBSERVICE_MONGO_ADMIN_URL", ""),
        "mongo_host": cfg.get("DBSERVICE_MONGO_HOST", ""),
        "pgvector": bool(cfg.get("DBSERVICE_PGVECTOR", False)),
        "quota_mb": int(cfg.get("DBSERVICE_QUOTA_MB", 256)),
        "connection_limit": int(cfg.get("DBSERVICE_CONNECTION_LIMIT", 10)),
    }


def availability(cfg) -> dict:
    s = settings(cfg)
    out = {}
    for engine, spec in ENGINES.items():
        admin = s[spec["family"] + "_admin_url"]
        if not admin:
            out[engine] = {"available": False, "reason": "This server has no managed database service yet."}
        elif engine == "pgvector" and not s["pgvector"]:
            out[engine] = {"available": False, "reason": "pgvector is not enabled on this server."}
        else:
            out[engine] = {"available": True, "reason": ""}
        out[engine]["label"] = spec["label"]
    return out


def _public_host(admin_url: str, override: str, default_port: int) -> tuple:
    """Host and port the APPS use (a private network name), never the admin's credentials."""
    if override:
        host, _, port = override.rpartition(":") if ":" in override else (override, "", "")
        return host, int(port or default_port)
    parts = urlsplit(admin_url)
    return parts.hostname or "localhost", parts.port or default_port


def connection_url(engine: str, row, password: str) -> str:
    spec = ENGINES[engine]
    base = f"{spec['scheme']}://{quote(row['username'], safe='')}:{quote(password, safe='')}@{row['host']}:{row['port']}"
    if engine == "redis":                 # one shared logical database; the ACL limits keys to the prefix
        return base + "/0"
    if engine == "mongodb":
        return f"{base}/{row['db_name']}?authSource={row['db_name']}"
    return f"{base}/{row['db_name']}"


def key_prefix(row) -> str:
    """Redis: every key (and pub/sub channel) of the database must start with this."""
    return row["db_name"] + ":"


# ---------------------------------------------------------------- server adapters

class PostgresAdmin:
    """Provisioning on a shared PostgreSQL through its admin (superuser) connection."""

    def __init__(self, admin_url: str):
        self.admin_url = admin_url

    def _connect(self, dbname=None):
        import psycopg
        url = self.admin_url
        if dbname:
            parts = urlsplit(url)
            url = parts._replace(path="/" + dbname).geturl()
        return psycopg.connect(url, autocommit=True, connect_timeout=10)

    def provision(self, db_name, username, password, connection_limit, extensions=()):
        from psycopg import sql
        with self._connect() as c:
            for name in ("postgres", "template1"):          # a tenant may not connect to these either
                c.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            if extensions:
                found = c.execute("SELECT 1 FROM pg_available_extensions WHERE name = %s", (extensions[0],)).fetchone()
                if not found:
                    raise DbServiceError(f"The {extensions[0]} extension is not installed on this database server.")
            c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} CONNECTION LIMIT {} NOSUPERUSER NOCREATEDB "
                              "NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(
                sql.Identifier(username), sql.Literal(password), sql.Literal(int(connection_limit))))
            c.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(db_name), sql.Identifier(username)))
            c.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db_name)))
            c.execute(sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}").format(
                sql.Identifier(db_name), sql.Identifier(username)))
        with self._connect(db_name) as c:
            c.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            c.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(username)))
            for ext in extensions:
                c.execute(sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(ext)))

    def size_bytes(self, db_name) -> int:
        with self._connect() as c:
            return int(c.execute("SELECT pg_database_size(%s)", (db_name,)).fetchone()[0])

    def _kick(self, c, username):
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", (username,))

    def set_mode(self, db_name, username, mode, connection_limit):
        """``active`` | ``read_only`` | ``suspended``."""
        from psycopg import sql
        with self._connect() as c:
            ro = "on" if mode == "read_only" else "off"
            c.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = {}").format(
                sql.Identifier(username), sql.Literal(ro)))
            limit = 0 if mode == "suspended" else int(connection_limit)
            c.execute(sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}").format(sql.Identifier(username), sql.Literal(limit)))
            if mode != "active":
                self._kick(c, username)

    def rotate(self, username, password):
        from psycopg import sql
        with self._connect() as c:
            c.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(username), sql.Literal(password)))
            self._kick(c, username)

    def healthy(self) -> bool:
        with self._connect() as c:
            return c.execute("SELECT 1").fetchone()[0] == 1

    def drop(self, db_name, username):
        from psycopg import sql
        with self._connect() as c:
            c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))
            c.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(username)))


class MysqlAdmin:
    """Provisioning on a shared MySQL or MariaDB through its admin connection."""

    def __init__(self, admin_url: str):
        self.admin_url = admin_url

    def _connect(self):
        import pymysql
        p = urlsplit(self.admin_url)
        return pymysql.connect(host=p.hostname, port=p.port or 3306, user=p.username or "root",
                               password=p.password or "", autocommit=True, connect_timeout=10)

    def provision(self, db_name, username, password, connection_limit, extensions=()):
        with self._connect() as c, c.cursor() as cur:
            cur.execute(f"CREATE DATABASE `{db_name}` CHARACTER SET utf8mb4")
            cur.execute(f"CREATE USER '{username}'@'%%' IDENTIFIED BY %s WITH MAX_USER_CONNECTIONS {int(connection_limit)}",
                        (password,))
            cur.execute(f"GRANT ALL PRIVILEGES ON `{db_name}`.* TO '{username}'@'%'")

    def size_bytes(self, db_name) -> int:
        with self._connect() as c, c.cursor() as cur:
            cur.execute("SELECT COALESCE(SUM(data_length + index_length), 0) FROM information_schema.tables "
                        "WHERE table_schema = %s", (db_name,))
            return int(cur.fetchone()[0])

    def set_mode(self, db_name, username, mode, connection_limit):
        with self._connect() as c, c.cursor() as cur:
            cur.execute(f"REVOKE ALL PRIVILEGES ON `{db_name}`.* FROM '{username}'@'%'")
            if mode == "read_only":           # reads, and the statements that free space
                cur.execute(f"GRANT SELECT, DELETE, DROP ON `{db_name}`.* TO '{username}'@'%'")
            else:
                cur.execute(f"GRANT ALL PRIVILEGES ON `{db_name}`.* TO '{username}'@'%'")
            cur.execute(f"ALTER USER '{username}'@'%' ACCOUNT {'LOCK' if mode == 'suspended' else 'UNLOCK'}")
            if mode != "active":
                cur.execute("SELECT id FROM information_schema.processlist WHERE user = %s", (username,))
                for (pid,) in cur.fetchall():
                    try:
                        cur.execute(f"KILL {int(pid)}")
                    except Exception:   # noqa: BLE001 - the session may already be gone
                        pass

    def rotate(self, username, password):
        with self._connect() as c, c.cursor() as cur:
            cur.execute(f"ALTER USER '{username}'@'%%' IDENTIFIED BY %s", (password,))

    def healthy(self) -> bool:
        with self._connect() as c, c.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone()[0] == 1

    def drop(self, db_name, username):
        with self._connect() as c, c.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{db_name}`")
            cur.execute(f"DROP USER IF EXISTS '{username}'@'%'")


class RedisAdmin:
    """A shared Redis 7 with one ACL user per resource, limited to keys and channels under its own prefix.

    Redis has no per-user databases, memory quotas or connection limits, so:
    * isolation is the ACL: ``~<prefix>:*`` / ``&<prefix>:*`` and no command that reaches across
      the keyspace (SCAN, KEYS, RANDOMKEY, FLUSH*, SELECT, PUBSUB, FUNCTION, CLIENT LIST, INFO …);
    * the quota is measured by summing ``MEMORY USAGE`` of the prefix's keys; over quota only reads
      and deletes are allowed, far over the user is switched off and disconnected;
    * there is no per-user connection limit (the server's ``maxclients`` is the only cap).
    ACL changes are saved with ``ACL SAVE`` when the server has an ``aclfile`` (the shipped compose does).
    """

    DENY = ("-@dangerous", "-@admin", "-scan", "-keys", "-randomkey", "-select", "-swapdb", "-move", "-dbsize",
            "-flushdb", "-flushall", "-pubsub", "-function", "-fcall", "-fcall_ro", "-script|flush", "-script|kill",
            "-client", "+client|setname", "+client|getname", "+client|id", "+client|setinfo", "-memory",
            "+memory|usage", "-object|freq", "-wait", "-waitaof")

    def __init__(self, admin_url: str):
        self.admin_url = admin_url

    def _connect(self):
        import redis
        return redis.Redis.from_url(self.admin_url, socket_timeout=10, socket_connect_timeout=10)

    def _rules(self, prefix, mode):
        grant = ["+@all"] if mode == "active" else ["+@read", "+@connection", "+del", "+unlink", "+ping"]
        return [f"~{prefix}:*", f"&{prefix}:*", *grant, *self.DENY]

    def _save(self, r):
        try:
            r.execute_command("ACL", "SAVE")
        except Exception as exc:   # noqa: BLE001 - no aclfile configured (tests); the compose sets one
            if "aclfile" not in str(exc).lower() and "acl file" not in str(exc).lower():
                raise

    def provision(self, db_name, username, password, connection_limit, extensions=()):
        r = self._connect()
        if r.execute_command("ACL", "GETUSER", username):
            raise DbServiceError("That Redis user already exists.")
        r.execute_command("ACL", "SETUSER", username, "reset", "on", ">" + password, *self._rules(db_name, "active"))
        self._save(r)

    def _keys(self, r, prefix, limit=200000):
        n = 0
        for key in r.scan_iter(match=prefix + ":*", count=1000):
            yield key
            n += 1
            if n >= limit:
                return

    def size_bytes(self, db_name) -> int:
        r = self._connect()
        return sum(int(r.memory_usage(k) or 0) for k in self._keys(r, db_name))

    def set_mode(self, db_name, username, mode, connection_limit):
        r = self._connect()
        if mode == "suspended":
            r.execute_command("ACL", "SETUSER", username, "off")
        else:
            r.execute_command("ACL", "SETUSER", username, "on", "nocommands", *self._rules(db_name, mode))
        self._save(r)
        if mode != "active":
            r.execute_command("CLIENT", "KILL", "USER", username)

    def rotate(self, username, password):
        r = self._connect()
        r.execute_command("ACL", "SETUSER", username, "resetpass", ">" + password)
        self._save(r)
        r.execute_command("CLIENT", "KILL", "USER", username)

    def drop(self, db_name, username):
        r = self._connect()
        if r.execute_command("ACL", "GETUSER", username):
            r.execute_command("ACL", "SETUSER", username, "off")
            r.execute_command("CLIENT", "KILL", "USER", username)
        batch = []
        for key in self._keys(r, db_name, limit=10 ** 9):
            batch.append(key)
            if len(batch) >= 500:
                r.unlink(*batch)
                batch = []
        if batch:
            r.unlink(*batch)
        r.execute_command("ACL", "DELUSER", username)
        self._save(r)

    def healthy(self) -> bool:
        return bool(self._connect().ping())


class MongoAdmin:
    """A shared MongoDB (authentication on) with one database and one user per resource.

    The user is defined in its own database with ``readWrite`` + ``dbAdmin`` there only, so it can
    neither read another database nor see it in ``listDatabases``. MongoDB has no per-user quota or
    connection limit: the size is measured with ``dbStats``; over quota the user keeps ``read`` +
    ``dbAdmin`` (it can drop collections to free space); far over, it has no roles and its sessions end.
    """

    def __init__(self, admin_url: str):
        self.admin_url = admin_url

    def _connect(self):
        import pymongo
        return pymongo.MongoClient(self.admin_url, serverSelectionTimeoutMS=10000, connectTimeoutMS=10000)

    @staticmethod
    def _roles(db_name, mode):
        if mode == "suspended":
            return []
        return [{"role": "readWrite" if mode == "active" else "read", "db": db_name}, {"role": "dbAdmin", "db": db_name}]

    def _kill(self, c, db_name, username):
        try:
            c.admin.command("killAllSessionsByPattern", [{"users": [{"user": username, "db": db_name}]}])
        except Exception:   # noqa: BLE001 - nothing to kill
            pass

    def provision(self, db_name, username, password, connection_limit, extensions=()):
        with self._connect() as c:
            c[db_name].command("createUser", username, pwd=password, roles=self._roles(db_name, "active"))

    def size_bytes(self, db_name) -> int:
        with self._connect() as c:
            s = c[db_name].command("dbStats")
            return int(s.get("totalSize") or (s.get("storageSize", 0) + s.get("indexSize", 0)))

    def set_mode(self, db_name, username, mode, connection_limit):
        with self._connect() as c:
            c[db_name].command("updateUser", username, roles=self._roles(db_name, mode))
            if mode != "active":
                self._kill(c, db_name, username)

    def rotate(self, username, password):
        db_name = "cs_p" + username[len("cs_u"):]          # cs_u<project>_<tag> belongs to cs_p<project>_<tag>
        with self._connect() as c:
            c[db_name].command("updateUser", username, pwd=password)
            self._kill(c, db_name, username)

    def drop(self, db_name, username):
        with self._connect() as c:
            try:
                c[db_name].command("dropUser", username)
            except Exception as exc:   # noqa: BLE001
                if "not found" not in str(exc).lower():
                    raise
            self._kill(c, db_name, username)
            c.drop_database(db_name)

    def healthy(self) -> bool:
        with self._connect() as c:
            return bool(c.admin.command("ping").get("ok"))


ADAPTERS = {"postgres": PostgresAdmin, "mysql": MysqlAdmin, "mariadb": MysqlAdmin, "redis": RedisAdmin, "mongo": MongoAdmin}


def adapter(engine: str, cfg):
    s = settings(cfg)
    family = ENGINES[engine]["family"]
    admin = s[family + "_admin_url"]
    if not admin:
        raise DbServiceError("This server has no managed database service yet.")
    return ADAPTERS[family](admin)


def _server_error(exc) -> DbServiceError:
    current_app.logger.warning("dbservice: %s", exc.__class__.__name__)
    return DbServiceError("The database server could not complete the request. Try again in a minute.")


# ---------------------------------------------------------------- operations

def _new_names(project_id: int) -> tuple:
    tag = secrets.token_hex(3)
    return f"cs_p{project_id}_{tag}", f"cs_u{project_id}_{tag}"


def _password() -> str:
    return secrets.token_hex(24)          # URL-safe without escaping


def _box(cfg):
    return cfg.get("_SECRETS") or Secrets(cfg["ENCRYPTION_KEY"])


def _attach_env(db, cfg, project_id, key, url):
    now = utcnow()
    db.execute("INSERT INTO env_vars (project_id, key, value, value_cipher, is_secret, targets, created_at, updated_at) "
               "VALUES (?,?,?,?,1,'production,preview',?,?) ON CONFLICT(project_id, key) DO UPDATE SET "
               "value = '', value_cipher = excluded.value_cipher, is_secret = 1, updated_at = excluded.updated_at",
               (project_id, key, "", _box(cfg).encrypt(url), now, now))


def _attach_prefix(db, project_id, env_key, prefix):
    """``REDIS_URL`` -> ``REDIS_KEY_PREFIX``: the prefix every key of the app must use (not a secret)."""
    key = (env_key[:-4] if env_key.endswith("_URL") else env_key) + "_KEY_PREFIX"
    now = utcnow()
    db.execute("INSERT INTO env_vars (project_id, key, value, value_cipher, is_secret, targets, created_at, updated_at) "
               "VALUES (?,?,?,NULL,0,'production,preview',?,?) ON CONFLICT(project_id, key) DO UPDATE SET "
               "value = excluded.value, value_cipher = NULL, is_secret = 0, updated_at = excluded.updated_at",
               (project_id, key, prefix, now, now))


def _detach_env(db, cfg, project_id, key, url):
    """Remove the variable only if it still holds this database's URL (the owner may have changed it)."""
    row = db.execute("SELECT id, value_cipher FROM env_vars WHERE project_id = ? AND key = ?", (project_id, key)).fetchone()
    if row is None or not row["value_cipher"]:
        return
    try:
        current = _box(cfg).decrypt(row["value_cipher"])
    except EncryptionError:
        return
    if current == url:
        db.execute("DELETE FROM env_vars WHERE id = ?", (row["id"],))


def create(db, cfg, project, user, engine: str, env_key: str = "") -> tuple:
    """Provision a database for ``project``. Returns ``(row, connection_url)``; the URL is shown once."""
    if engine not in ENGINES:
        raise DbServiceError("Choose PostgreSQL, PostgreSQL + pgvector, MySQL, MariaDB, Redis or MongoDB.")
    env_key = env_key or DEFAULT_ENV.get(engine, "DATABASE_URL")
    state = availability(cfg)[engine]
    if not state["available"]:
        raise DbServiceError(state["reason"])
    if not ENV_KEY.fullmatch(env_key or ""):
        raise DbServiceError("The variable name must be upper case letters, digits and underscores, e.g. DATABASE_URL.")
    owner = db.execute("SELECT plan, role FROM users WHERE id = ?", (project["owner_id"],)).fetchone()
    limit = PLAN_DATABASES.get(owner["plan"], 1) if owner and owner["role"] != "admin" else 100
    count = db.execute("SELECT COUNT(*) FROM managed_databases WHERE project_id = ? AND status != 'deleted'",
                       (project["id"],)).fetchone()[0]
    if count >= limit:
        raise DbServiceError(f"Your plan allows {limit} managed database(s) per project. Delete one or upgrade.")
    if db.execute("SELECT 1 FROM managed_databases WHERE project_id = ? AND env_key = ? AND status != 'deleted'",
                  (project["id"], env_key)).fetchone():
        raise DbServiceError(f"{env_key} already points at a managed database of this project. Pick another name.")
    s = settings(cfg)
    family = ENGINES[engine]["family"]
    host, port = _public_host(s[family + "_admin_url"], s[family + "_host"], ENGINES[engine]["port"])
    db_name, username = _new_names(project["id"])
    assert NAME.fullmatch(db_name) and NAME.fullmatch(username)
    password = _password()
    try:
        adapter(engine, cfg).provision(db_name, username, password, s["connection_limit"],
                                       ("vector",) if engine == "pgvector" else ())
    except DbServiceError:
        raise
    except Exception as exc:   # noqa: BLE001 - driver errors carry server details
        raise _server_error(exc) from None
    now = utcnow()
    cur = db.execute("INSERT INTO managed_databases (project_id, engine, db_name, username, password_cipher, host, port, "
                     "status, quota_mb, env_key, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (project["id"], engine, db_name, username, _box(cfg).encrypt(password), host, port, "active",
                      s["quota_mb"], env_key, user["id"], now, now))
    row = db.execute("SELECT * FROM managed_databases WHERE id = ?", (cur.lastrowid,)).fetchone()
    url = connection_url(engine, row, password)
    _attach_env(db, cfg, project["id"], env_key, url)
    if engine == "redis":
        _attach_prefix(db, project["id"], env_key, key_prefix(row))
    db.commit()
    audit("database.created", actor_id=user["id"], target=db_name, project_id=project["id"], detail=engine)
    return row, url


def rotate(db, cfg, row, user) -> str:
    old = connection_url(row["engine"], row, _box(cfg).decrypt(row["password_cipher"]))
    password = _password()
    try:
        adapter(row["engine"], cfg).rotate(row["username"], password)
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    db.execute("UPDATE managed_databases SET password_cipher = ?, updated_at = ? WHERE id = ?",
               (_box(cfg).encrypt(password), utcnow(), row["id"]))
    url = connection_url(row["engine"], row, password)
    cur = db.execute("SELECT value_cipher FROM env_vars WHERE project_id = ? AND key = ?",
                     (row["project_id"], row["env_key"])).fetchone()
    if cur is None or (cur["value_cipher"] and _box(cfg).decrypt(cur["value_cipher"]) == old):
        _attach_env(db, cfg, row["project_id"], row["env_key"], url)
    db.commit()
    audit("database.rotated", actor_id=user["id"], target=row["db_name"], project_id=row["project_id"])
    return url


def remove(db, cfg, row, actor_id=None):
    url = connection_url(row["engine"], row, _box(cfg).decrypt(row["password_cipher"]))
    try:
        adapter(row["engine"], cfg).drop(row["db_name"], row["username"])
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    _detach_env(db, cfg, row["project_id"], row["env_key"], url)
    if row["engine"] == "redis":
        k = row["env_key"]
        db.execute("DELETE FROM env_vars WHERE project_id = ? AND key = ? AND value = ?",
                   (row["project_id"], (k[:-4] if k.endswith("_URL") else k) + "_KEY_PREFIX", key_prefix(row)))
    db.execute("UPDATE managed_databases SET status = 'deleted', password_cipher = '', updated_at = ? WHERE id = ?",
               (utcnow(), row["id"]))
    db.commit()
    audit("database.deleted", actor_id=actor_id, target=row["db_name"], project_id=row["project_id"])


def remove_project(db, cfg, project_id: int) -> list:
    """Drop every managed database of a project being deleted. Returns names that could not be dropped."""
    failed = []
    for row in db.execute("SELECT * FROM managed_databases WHERE project_id = ? AND status != 'deleted'",
                          (project_id,)).fetchall():
        try:
            remove(db, cfg, row)
        except DbServiceError:
            failed.append(row["db_name"])
    return failed


def measure(db, cfg, row) -> dict:
    """Measure the size and apply the quota rule. Returns the updated row as a dict."""
    a = adapter(row["engine"], cfg)
    try:
        size = a.size_bytes(row["db_name"])
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    quota = row["quota_mb"] * 1024 * 1024
    status = row["status"]
    if status != "suspended":                 # only an administrator lifts a suspension
        want = "suspended" if size >= quota * SUSPEND_AT else "read_only" if size >= quota else "active"
        if want != status:
            a.set_mode(row["db_name"], row["username"], want, settings(cfg)["connection_limit"])
            status = want
            from .engine import _notify
            if want != "active":
                _notify(db, _owner(db, row), "database", "Database over its storage quota",
                        f"{row['db_name']} uses {size / 1048576:.0f} MB of {row['quota_mb']} MB and is now "
                        f"{'read-only' if want == 'read_only' else 'suspended'}.", "#/projects")
    db.execute("UPDATE managed_databases SET size_bytes = ?, size_checked_at = ?, status = ?, updated_at = ? WHERE id = ?",
               (size, utcnow(), status, utcnow(), row["id"]))
    db.execute("INSERT INTO managed_database_usage (database_id, ts, size_bytes) VALUES (?,?,?)", (row["id"], utcnow(), size))
    db.execute("DELETE FROM managed_database_usage WHERE database_id = ? AND ts < ?",
               (row["id"], datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - 90 * 86400, timezone.utc)
                .isoformat(timespec="seconds")))
    db.commit()
    return dict(db.execute("SELECT * FROM managed_databases WHERE id = ?", (row["id"],)).fetchone())


def _owner(db, row):
    return db.execute("SELECT owner_id FROM projects WHERE id = ?", (row["project_id"],)).fetchone()["owner_id"]


def measure_all(conn, cfg, limit: int = 200) -> int:
    """Sweep hook: measure the databases checked least recently (at most every 10 minutes each)."""
    if not any(cfg.get(f"DBSERVICE_{f.upper()}_ADMIN_URL") for f in FAMILIES):
        return 0
    cutoff = datetime.now(timezone.utc).timestamp() - 600
    n = 0
    for row in conn.execute("SELECT * FROM managed_databases WHERE status IN ('active','read_only','suspended') "
                            "ORDER BY COALESCE(size_checked_at, '') LIMIT ?", (limit,)).fetchall():
        checked = row["size_checked_at"]
        if checked and datetime.fromisoformat(checked).timestamp() > cutoff:
            continue
        try:
            measure(conn, cfg, row)
            n += 1
        except DbServiceError:
            continue
    return n


# ---------------------------------------------------------------- API

def err(message, code=400):
    return jsonify(error=message), code


def _public(row) -> dict:
    return {"id": row["id"], "engine": row["engine"], "label": ENGINES[row["engine"]]["label"],
            "database": row["db_name"], "username": row["username"], "host": row["host"], "port": row["port"],
            "status": row["status"], "quota_mb": row["quota_mb"], "size_bytes": row["size_bytes"],
            "size_checked_at": row["size_checked_at"], "env_key": row["env_key"], "created_at": row["created_at"],
            "key_prefix": key_prefix(row) if row["engine"] == "redis" else None}


def server_health(cfg) -> dict:
    """Per configured engine family: does the shared server answer? Used by the status page and admins."""
    out = {}
    for family in FAMILIES:
        url = settings(cfg)[family + "_admin_url"]
        if not url:
            continue
        try:
            out[family] = bool(ADAPTERS[family](url).healthy())
        except Exception:   # noqa: BLE001
            out[family] = False
    return out


def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _row(project, db_id):
    return get_db().execute("SELECT * FROM managed_databases WHERE id = ? AND project_id = ? AND status != 'deleted'",
                            (db_id, project["id"])).fetchone() if project else None


def _say(exc):
    text = str(exc)
    return text if current_user()["role"] == "admin" else for_student(text)


@bp.get("/databases/engines")
@login_required
def engines():
    return jsonify(engines=availability(current_app.config), plan_limits=PLAN_DATABASES)


@bp.get("/projects/<slug>/databases")
@login_required
def list_databases(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    rows = get_db().execute("SELECT * FROM managed_databases WHERE project_id = ? AND status != 'deleted' ORDER BY id",
                            (p["id"],)).fetchall()
    return jsonify(databases=[_public(r) for r in rows], engines=availability(current_app.config))


@bp.post("/projects/<slug>/databases")
@login_required
def create_database(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    user, db = current_user(), get_db()
    if rate_limit(db, f"dbservice:{user['id']}", 10, 3600):
        return err("Too many databases created. Try again later.", 429)
    body = request.get_json(silent=True) or {}
    try:
        row, url = create(db, current_app.config, p, user, str(body.get("engine") or ""),
                          str(body.get("env_key") or "").strip())
    except DbServiceError as exc:
        return err(_say(exc), 422)
    return jsonify(database=_public(row), connection_url=url), 201


@bp.post("/projects/<slug>/databases/<int:db_id>/rotate")
@login_required
def rotate_database(slug, db_id):
    p = _project(slug)
    row = _row(p, db_id) if p else None
    if row is None:
        return err("Database not found.", 404)
    try:
        url = rotate(get_db(), current_app.config, row, current_user())
    except DbServiceError as exc:
        return err(_say(exc), 502)
    return jsonify(connection_url=url)


@bp.post("/projects/<slug>/databases/<int:db_id>/usage")
@login_required
def database_usage(slug, db_id):
    p = _project(slug)
    row = _row(p, db_id) if p else None
    if row is None:
        return err("Database not found.", 404)
    try:
        return jsonify(database=_public(measure(get_db(), current_app.config, row)))
    except DbServiceError as exc:
        return err(_say(exc), 502)


@bp.delete("/projects/<slug>/databases/<int:db_id>")
@login_required
def delete_database(slug, db_id):
    p = _project(slug, "admin")
    row = _row(p, db_id) if p else None
    if row is None:
        return err("Database not found.", 404)
    body = request.get_json(silent=True) or {}
    if body.get("confirm") != row["db_name"]:
        return err(f"Type the database name ({row['db_name']}) to confirm. Its data cannot be recovered.", 400)
    try:
        remove(get_db(), current_app.config, row, current_user()["id"])
    except DbServiceError as exc:
        return err(_say(exc), 502)
    return jsonify(ok=True)


@bp.get("/projects/<slug>/databases/<int:db_id>/history")
@login_required
def usage_history(slug, db_id):
    row = _row(_project(slug), db_id)
    if row is None:
        return err("Database not found.", 404)
    rows = get_db().execute("SELECT ts, size_bytes FROM managed_database_usage WHERE database_id = ? ORDER BY ts DESC "
                            "LIMIT 500", (row["id"],)).fetchall()
    return jsonify(history=[{"ts": r["ts"], "size_bytes": r["size_bytes"]} for r in reversed(rows)])


@bp.get("/admin/databases/health")
@login_required
def admin_health():
    if current_user()["role"] != "admin":
        return err("Administrators only.", 403)
    return jsonify(servers=server_health(current_app.config))


@bp.post("/admin/databases/<int:db_id>/unsuspend")
@login_required
def unsuspend(db_id):
    user = current_user()
    if user["role"] != "admin":
        return err("Administrators only.", 403)
    db = get_db()
    row = db.execute("SELECT * FROM managed_databases WHERE id = ? AND status = 'suspended'", (db_id,)).fetchone()
    if row is None:
        return err("No suspended database with that id.", 404)
    try:
        adapter(row["engine"], current_app.config).set_mode(row["db_name"], row["username"], "read_only",
                                                            settings(current_app.config)["connection_limit"])
    except Exception as exc:   # noqa: BLE001
        return err(str(_server_error(exc)), 502)
    db.execute("UPDATE managed_databases SET status = 'read_only', updated_at = ? WHERE id = ?", (utcnow(), db_id))
    db.commit()
    audit("database.unsuspended", actor_id=user["id"], target=row["db_name"], project_id=row["project_id"])
    return jsonify(ok=True, status="read_only")
