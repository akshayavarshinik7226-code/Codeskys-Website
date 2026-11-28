"""Databases Codeskys runs next to a single-app project (owner switch ``KOVA_MANAGED_DATABASES``).

A framework project whose dependencies need PostgreSQL, MySQL, MongoDB or Redis
(``projectscan.external_services``) and that sets none of the connection settings itself gets
the database as a second container of the same Coolify service: the official image, its own
private network (the deployment's), a named volume, generated credentials (stored encrypted in
``managed_credentials``, never shown, deleted at teardown) and a health check the app waits for.

The app receives the connection settings under the names frameworks commonly read (DATABASE_URL,
PGHOST..., DB_HOST..., SPRING_DATASOURCE_URL, MONGODB_URI, REDIS_URL...), built by the deployment
engine from the generated values: ``${MANAGED_...}`` references only, never the values themselves.
Migrations the project declares (Django, Prisma, Flask-Migrate) run before the app starts.
"""
from __future__ import annotations

import json
import re

# service -> container name, official image (pinned major), data directory, port
SPECS = {
    "postgresql": {"name": "postgres", "image": "postgres:16", "data": "/var/lib/postgresql/data", "port": 5432},
    "mysql": {"name": "mysql", "image": "mysql:8.4", "data": "/var/lib/mysql", "port": 3306},
    "mongodb": {"name": "mongo", "image": "mongo:7", "data": "/data/db", "port": 27017},
    "redis": {"name": "redis", "image": "redis:7-alpine", "data": "/data", "port": 6379},
}
# The SQL/document database that owns the generic names (DATABASE_URL, DB_*), in this order.
PRIMARY = ("postgresql", "mysql", "mongodb")


def _ref(service: str, role: str) -> str:
    return "${MANAGED_" + SPECS[service]["name"].upper() + "_" + role + "}"


def credentials(services) -> dict:
    """{variable: role} Codeskys generates for these services (engine._managed_credentials)."""
    out = {}
    for s in services:
        tag = "MANAGED_" + SPECS[s]["name"].upper()
        out[f"{tag}_PASSWORD"] = "password"
        if s != "redis":
            out[f"{tag}_USER"] = "user"
            out[f"{tag}_DB"] = "database"
    return out


def _data_env(service: str) -> dict:
    u, p, d = _ref(service, "USER"), _ref(service, "PASSWORD"), _ref(service, "DB")
    if service == "postgresql":
        return {"POSTGRES_USER": u, "POSTGRES_PASSWORD": p, "POSTGRES_DB": d}
    if service == "mysql":
        return {"MYSQL_ROOT_PASSWORD": p, "MYSQL_USER": u, "MYSQL_PASSWORD": p, "MYSQL_DATABASE": d}
    if service == "mongodb":
        return {"MONGO_INITDB_ROOT_USERNAME": u, "MONGO_INITDB_ROOT_PASSWORD": p, "MONGO_INITDB_DATABASE": d}
    return {"REDIS_PASSWORD": p}


def _healthcheck(service: str) -> dict:
    test = {"postgresql": ["CMD-SHELL", "pg_isready -h 127.0.0.1 -q"],
            "mysql": ["CMD-SHELL", "mysqladmin ping -h 127.0.0.1 --silent"],
            "mongodb": ["CMD-SHELL", "mongosh --quiet --eval 'db.runCommand({ping:1}).ok' >/dev/null"],
            "redis": ["CMD-SHELL", "redis-cli -a \"$$REDIS_PASSWORD\" --no-auth-warning ping | grep -q PONG"]}[service]
    return {"test": test, "interval": "3s", "timeout": "5s", "retries": 40, "start_period": "10s"}


def app_env(services) -> dict:
    """Connection settings for the app container (compose ``environment`` values)."""
    env = {}
    primary = next((s for s in PRIMARY if s in services), None)
    for s in services:
        host, port = SPECS[s]["name"], SPECS[s]["port"]
        u, p, d = _ref(s, "USER"), _ref(s, "PASSWORD"), _ref(s, "DB")
        if s == "postgresql":
            url = f"postgresql://{u}:{p}@{host}:{port}/{d}"
            env.update({"POSTGRES_URL": url, "POSTGRES_HOST": host, "POSTGRES_PORT": str(port), "POSTGRES_USER": u,
                        "POSTGRES_PASSWORD": p, "POSTGRES_DB": d, "PGHOST": host, "PGPORT": str(port), "PGUSER": u,
                        "PGPASSWORD": p, "PGDATABASE": d})
            jdbc, connection = f"jdbc:postgresql://{host}:{port}/{d}", "pgsql"
        elif s == "mysql":
            url = f"mysql://{u}:{p}@{host}:{port}/{d}"
            env.update({"MYSQL_URL": url, "MYSQL_HOST": host, "MYSQL_PORT": str(port), "MYSQL_USER": u,
                        "MYSQL_PASSWORD": p, "MYSQL_DATABASE": d})
            jdbc, connection = f"jdbc:mysql://{host}:{port}/{d}", "mysql"
        elif s == "mongodb":
            url = f"mongodb://{u}:{p}@{host}:{port}/{d}?authSource=admin"
            env.update({"MONGODB_URI": url, "MONGO_URI": url, "MONGO_URL": url, "MONGODB_URL": url,
                        "SPRING_DATA_MONGODB_URI": url})
            jdbc = connection = ""
        else:
            env.update({"REDIS_URL": f"redis://:{p}@{host}:{port}/0", "REDIS_HOST": host, "REDIS_PORT": str(port),
                        "REDIS_PASSWORD": p, "SPRING_DATA_REDIS_HOST": host, "SPRING_DATA_REDIS_PORT": str(port),
                        "SPRING_DATA_REDIS_PASSWORD": p})
            continue
        if s == primary:
            env["DATABASE_URL"] = url
            env.update({"DB_HOST": host, "DB_PORT": str(port), "DB_USER": u, "DB_USERNAME": u, "DB_PASSWORD": p,
                        "DB_NAME": d, "DB_DATABASE": d})
            if connection:
                env["DB_CONNECTION"] = connection
            if jdbc:
                env.update({"SPRING_DATASOURCE_URL": jdbc, "SPRING_DATASOURCE_USERNAME": u,
                            "SPRING_DATASOURCE_PASSWORD": p})
    return env


def data_services(services) -> list:
    """multiservice.plan-shaped entries for the database containers."""
    from .multiservice import DATA_IMAGES
    out = []
    for s in services:
        spec = SPECS[s]
        repo = spec["image"].split(":")[0]
        entry = {"name": spec["name"], "kind": "data", "image": spec["image"], "repo": repo,
                 "environment": _data_env(s), "healthcheck": _healthcheck(s),
                 "volumes": [(f"{spec['name']}-data", spec["data"])], "limits": DATA_IMAGES[repo]}
        if s == "redis":
            entry["command"] = ["redis-server", "--requirepass", _ref(s, "PASSWORD"), "--appendonly", "yes"]
        out.append(entry)
    return out


def migrate_command(framework: str, files, read) -> str:
    """The command that creates a fresh database's tables for this project, run before the app
    starts ("" when the project declares none Codeskys recognises)."""
    top = {f for f in files if "/" not in f}
    if framework == "django" and "manage.py" in top:
        return "python manage.py migrate --noinput"
    if "package.json" in top and "prisma/schema.prisma" in files:
        try:
            pkg = json.loads(read("package.json") or "{}")
        except ValueError:
            pkg = {}
        deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})} if isinstance(pkg, dict) else {}
        if "prisma" in deps or "@prisma/client" in deps:
            if any(f.startswith("prisma/migrations/") for f in files):
                return "npx prisma migrate deploy"
            return "npx prisma db push --skip-generate"
    if framework == "flask" and "migrations/alembic.ini" in files and top & {"app.py", "wsgi.py"}:
        reqs = (read("requirements.txt") or "").lower() if "requirements.txt" in top else ""
        if re.search(r"^flask[-_]migrate\b", reqs, re.M):
            return "flask db upgrade"
    return ""
