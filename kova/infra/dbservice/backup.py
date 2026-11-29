"""Encrypted backups of managed databases, run on the HOST (it needs `docker exec`; the website has no
Docker access by design).

    python backup.py backup  --engine postgres --db cs_p12_ab12cd [--keep 7]
    python backup.py backup  --engine postgres --all            # every cs_p* database on the server
    python backup.py verify  --file <backup>                    # restore into a scratch db, compare, drop
    python backup.py restore --file <backup> --db <target>      # target must exist (empty or replaced)
    python backup.py list

* Dump inside the server container (`pg_dump -Fc` / `mariadb-dump --single-transaction`), so the
  server's own client version is used and the admin password never leaves the container.
* Encrypted with Fernet (AES-128-CBC + HMAC-SHA256) using the key in $CODESKYS_BACKUP_KEY_FILE
  (create once: python backup.py new-key > /etc/codeskys/secrets/dbbackup.key; chmod 600).
* Each backup has a manifest entry: sha256 of the encrypted file, size, source table row counts.
* `verify` restores into `cs_verify_<random>`, compares row counts with the manifest, then drops it.
* Retention: the newest --keep backups per database are kept; older ones are deleted.

Backups on the same VPS do not survive losing the VPS: copy BACKUP_DIR off the server (rsync/rclone).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

MYSQL_CLIENT = os.environ.get("CODESKYS_MYSQL_CLIENT", "mariadb")          # "mysql" on MySQL 8
MYSQL_DUMP = os.environ.get("CODESKYS_MYSQL_DUMP", "mariadb-dump")       # "mysqldump" on MySQL 8
CONTAINERS = {"postgres": os.environ.get("CODESKYS_PG_CONTAINER", "codeskys-pg"),
              "mysql": os.environ.get("CODESKYS_MYSQL_CONTAINER", "codeskys-mysql")}
NAME = re.compile(r"^cs_[a-z0-9_]{4,40}$")
BACKUP_DIR = Path(os.environ.get("CODESKYS_BACKUP_DIR", "/var/backups/codeskys/databases"))


def _key() -> Fernet:
    path = os.environ.get("CODESKYS_BACKUP_KEY_FILE", "/etc/codeskys/secrets/dbbackup.key")
    return Fernet(Path(path).read_bytes().strip())


def _run(args, data=None) -> bytes:
    r = subprocess.run(args, input=data, capture_output=True, timeout=3600)
    if r.returncode != 0:
        raise SystemExit(f"{' '.join(args[:4])} failed: {r.stderr.decode(errors='replace')[-500:]}")
    return r.stdout


def _exec(engine, *cmd, data=None) -> bytes:
    """Run a client inside the server container; MySQL reads its root password from the container's env."""
    if engine == "postgres":
        args = cmd
    else:
        args = ("sh", "-c", 'MYSQL_PWD="${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}" exec ' + " ".join(cmd))
    return _run(["docker", "exec", "-i", CONTAINERS[engine], *args], data)


def _check(name):
    if not NAME.fullmatch(name or ""):
        raise SystemExit(f"refusing database name {name!r} (only Codeskys-managed cs_* names)")


def databases(engine) -> list:
    if engine == "postgres":
        out = _exec(engine, "psql", "-U", "postgres", "-tAc", "SELECT datname FROM pg_database WHERE datname LIKE 'cs\\_p%'")
    else:
        out = _exec(engine, MYSQL_CLIENT, "-uroot", "-N", "-e", "'SHOW DATABASES LIKE \"cs\\_p%\"'")
    return [n for n in out.decode().split() if NAME.fullmatch(n)]


def row_counts(engine, db) -> dict:
    _check(db)
    if engine == "postgres":
        q = ("SELECT format('%s.%s', schemaname, relname) || ' ' || n_live_tup FROM pg_stat_user_tables ORDER BY 1")
        _exec(engine, "psql", "-U", "postgres", "-d", db, "-tAc", "ANALYZE")
        out = _exec(engine, "psql", "-U", "postgres", "-d", db, "-tAc", q)
        return dict(line.rsplit(" ", 1) for line in out.decode().splitlines() if line.strip())
    tables = _exec(engine, MYSQL_CLIENT, "-uroot", "-N", db, "-e", "'SHOW TABLES'").decode().split()
    counts = {}
    for t in tables:
        counts[t] = _exec(engine, MYSQL_CLIENT, "-uroot", "-N", db, "-e", f"'SELECT COUNT(*) FROM `{t}`'").decode().strip()
    return counts


def _manifest() -> dict:
    p = BACKUP_DIR / "manifest.json"
    return json.loads(p.read_text()) if p.exists() else {}


def _save_manifest(m):
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BACKUP_DIR / "manifest.json.tmp"
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True))
    os.replace(tmp, BACKUP_DIR / "manifest.json")


def backup(engine, db, keep) -> Path:
    _check(db)
    if engine == "postgres":
        dump = _exec(engine, "pg_dump", "-U", "postgres", "-Fc", "--no-owner", db)
    else:
        dump = _exec(engine, MYSQL_DUMP, "-uroot", "--single-transaction", "--routines", "--no-create-db", db)
    counts = row_counts(engine, db)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    path = BACKUP_DIR / f"{engine}-{db}-{stamp}.enc"
    blob = _key().encrypt(dump)
    path.write_bytes(blob)
    os.chmod(path, 0o600)
    m = _manifest()
    m[path.name] = {"engine": engine, "db": db, "created_at": stamp, "bytes": len(blob),
                    "sha256": hashlib.sha256(blob).hexdigest(), "rows": counts}
    mine = sorted((k for k, v in m.items() if v["db"] == db and v["engine"] == engine), reverse=True)
    for old in mine[keep:]:
        (BACKUP_DIR / old).unlink(missing_ok=True)
        m.pop(old, None)
    _save_manifest(m)
    return path


def _load(path: Path) -> tuple:
    entry = _manifest().get(path.name)
    if entry is None:
        raise SystemExit(f"{path.name} is not in the manifest")
    blob = path.read_bytes()
    if hashlib.sha256(blob).hexdigest() != entry["sha256"]:
        raise SystemExit(f"{path.name}: checksum mismatch — the file is damaged or was changed")
    return entry, _key().decrypt(blob)           # raises InvalidToken if the key or content is wrong


def restore(path: Path, target: str):
    _check(target)
    entry, dump = _load(path)
    engine = entry["engine"]
    if engine == "postgres":
        # Restore AS the database's owner: objects restored by the superuser would belong to postgres and the
        # tenant could no longer read its own tables.
        owner = _exec(engine, "psql", "-U", "postgres", "-tAc",
                      f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '{target}'").decode().strip()
        _exec(engine, "pg_restore", "-U", "postgres", "--no-owner", f"--role={owner}", "--clean", "--if-exists",
              "-d", target, data=dump)
    else:
        _exec(engine, MYSQL_CLIENT, "-uroot", target, data=dump)
    return entry


def verify(path: Path) -> dict:
    entry, _ = _load(path)
    engine, scratch = entry["engine"], f"cs_verify_{secrets.token_hex(4)}"
    create = (("psql", "-U", "postgres", "-tAc", f'CREATE DATABASE "{scratch}"') if engine == "postgres"
              else (MYSQL_CLIENT, "-uroot", "-e", f"'CREATE DATABASE `{scratch}`'"))
    drop = (("psql", "-U", "postgres", "-tAc", f'DROP DATABASE IF EXISTS "{scratch}"') if engine == "postgres"
            else (MYSQL_CLIENT, "-uroot", "-e", f"'DROP DATABASE IF EXISTS `{scratch}`'"))
    _exec(engine, *create)
    try:
        restore(path, scratch)
        got = row_counts(engine, scratch)
    finally:
        _exec(engine, *drop)
    ok = got == entry["rows"]
    return {"file": path.name, "ok": ok, "expected": entry["rows"], "restored": got}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="backup.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--engine", choices=CONTAINERS, required=True)
    g = b.add_mutually_exclusive_group(required=True)
    g.add_argument("--db")
    g.add_argument("--all", action="store_true")
    b.add_argument("--keep", type=int, default=7)
    v = sub.add_parser("verify")
    v.add_argument("--file", required=True)
    r = sub.add_parser("restore")
    r.add_argument("--file", required=True)
    r.add_argument("--db", required=True)
    sub.add_parser("list")
    sub.add_parser("new-key")
    a = ap.parse_args(argv)
    if a.cmd == "new-key":
        print(Fernet.generate_key().decode())
    elif a.cmd == "backup":
        for db in (databases(a.engine) if a.all else [a.db]):
            print(backup(a.engine, db, max(1, a.keep)))
    elif a.cmd == "verify":
        res = verify(BACKUP_DIR / Path(a.file).name)
        print(json.dumps(res))
        return 0 if res["ok"] else 1
    elif a.cmd == "restore":
        print(json.dumps(restore(BACKUP_DIR / Path(a.file).name, a.db)["rows"]))
    else:
        for name, e in sorted(_manifest().items()):
            print(name, e["bytes"], e["sha256"][:12], sum(int(n) for n in e["rows"].values()), "rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
