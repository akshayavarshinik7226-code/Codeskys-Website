"""Encrypted, verified backups of the Codeskys platform itself (the website's SQLite database and,
optionally, its instance files), with restore. Standard library + ``cryptography`` only.

    python backup.py new-key > /etc/codeskys/secrets/platform-backup.key   # once; chmod 600; keep a copy OFF the server
    python backup.py backup   --db /data/kova.db [--instance /data] [--keep 14]
    python backup.py verify   --file <backup>
    python backup.py restore  --file <backup> --to /restore/dir        # refuses a non-empty directory
    python backup.py scheduled --db /data/kova.db --instance /data --keep 14   # timer: backup + verify + status.json
    python backup.py list

Environment: CODESKYS_PLATFORM_BACKUP_KEY_FILE (Fernet key), CODESKYS_PLATFORM_BACKUP_DIR (default
/var/backups/codeskys-platform), CODESKYS_PLATFORM_BACKUP_OFFSITE (optional: a command run with the new
file as its last argument, e.g. "rclone copy --" ...; a failure is reported in status.json).

* The database is copied with SQLite's online backup API (consistent while the site runs), then
  ``PRAGMA integrity_check`` and per-table row counts are recorded in the backup's own header.
* With ``--instance`` the instance folder is included (uploaded sites, form files, the website's secret
  and encryption key files: without them a restored database cannot decrypt stored secrets). Caches and
  temporary upload folders are skipped.
* Format: ``CSKB1`` + chunks of at most 16 MB, each a Fernet token (AES-128-CBC + HMAC-SHA256), so a
  changed or truncated file, or a wrong key, is detected. The plaintext is a tar archive.
* ``verify`` decrypts everything, restores the database into a scratch folder, runs integrity_check and
  compares the row counts. ``restore`` writes into an empty folder; the operator then points the website
  at it (see docs/DISASTER_RECOVERY.md). Retention keeps the newest --keep backups.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

MAGIC = b"CSKB1\n"
CHUNK = 16 * 1024 * 1024
SKIP_DIRS = {"site-cache", "artifact-uploads", "__pycache__", "tmp"}
SKIP_SUFFIXES = (".db-wal", ".db-shm", ".db-journal")


class BackupError(Exception):
    pass


def _key() -> Fernet:
    path = os.environ.get("CODESKYS_PLATFORM_BACKUP_KEY_FILE", "/etc/codeskys/secrets/platform-backup.key")
    return Fernet(Path(path).read_bytes().strip())


def backup_dir() -> Path:
    d = Path(os.environ.get("CODESKYS_PLATFORM_BACKUP_DIR", "/var/backups/codeskys-platform"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot_db(src: Path, dest: Path) -> dict:
    """Consistent copy of a live SQLite database, checked. Returns {table: rows}."""
    with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as s, closing(sqlite3.connect(dest)) as d:
        s.backup(d)
    with closing(sqlite3.connect(dest)) as d:
        ok = d.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise BackupError(f"integrity_check failed on the copy: {ok}")
        tables = [r[0] for r in d.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        return {t: d.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sorted(tables)}


class _Writer(io.RawIOBase):
    """File-like sink that encrypts in CHUNK-sized Fernet tokens."""

    def __init__(self, out, fernet):
        self.out, self.f, self.buf, self.sha = out, fernet, bytearray(), hashlib.sha256()
        self.out.write(MAGIC)

    def writable(self):
        return True

    def write(self, b):
        self.buf += b
        while len(self.buf) >= CHUNK:
            self._flush(bytes(self.buf[:CHUNK]))
            del self.buf[:CHUNK]
        return len(b)

    def _flush(self, data):
        self.sha.update(data)
        token = self.f.encrypt(data)
        self.out.write(len(token).to_bytes(4, "big") + token)

    def close(self):
        if self.buf:
            self._flush(bytes(self.buf))
            self.buf.clear()
        super().close()


def _decrypt_stream(path: Path, fernet) -> bytes:
    raw = path.read_bytes()
    if not raw.startswith(MAGIC):
        raise BackupError("not a Codeskys platform backup")
    pos, out = len(MAGIC), bytearray()
    while pos < len(raw):
        if pos + 4 > len(raw):
            raise BackupError("the backup is truncated")
        n = int.from_bytes(raw[pos:pos + 4], "big")
        token = raw[pos + 4:pos + 4 + n]
        if len(token) != n:
            raise BackupError("the backup is truncated")
        try:
            out += fernet.decrypt(token)
        except InvalidToken:
            raise BackupError("the backup was changed, or this is the wrong key") from None
        pos += 4 + n
    return bytes(out)


def _instance_files(instance: Path, db: Path):
    for p in sorted(instance.rglob("*")):
        rel = p.relative_to(instance)
        if any(part in SKIP_DIRS for part in rel.parts) or not p.is_file() or p.resolve() == db.resolve():
            continue
        if p.name.endswith(SKIP_SUFFIXES) or p.suffix == ".tmp":
            continue
        yield p, rel


def backup(db: Path, instance: Path | None = None, keep: int = 14, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or backup_dir()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = out_dir / f"codeskys-platform-{stamp}.cbak"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "kova.db"
        counts = snapshot_db(db, copy)
        header = {"format": 1, "created_at": stamp, "source_db": str(db), "rows": counts,
                  "db_sha256": hashlib.sha256(copy.read_bytes()).hexdigest(), "files": 0}
        part = target.with_suffix(".part")
        with open(part, "wb") as fh:
            w = _Writer(fh, _key())
            with tarfile.open(fileobj=w, mode="w|") as tar:
                if instance:
                    files = list(_instance_files(instance, db))
                    header["files"] = len(files)
                    header["file_sha256"] = {str(rel).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
                                             for p, rel in files}
                data = json.dumps(header, sort_keys=True).encode()
                info = tarfile.TarInfo("manifest.json")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
                tar.add(copy, arcname="kova.db")
                if instance:
                    for p, rel in files:
                        tar.add(p, arcname="instance/" + str(rel).replace("\\", "/"))
            w.close()
        part.replace(target)
    _retention(out_dir, keep)
    return target


def _retention(out_dir: Path, keep: int):
    for old in sorted(out_dir.glob("codeskys-platform-*.cbak"))[:-keep] if keep > 0 else []:
        old.unlink()


def _open(path: Path):
    plain = _decrypt_stream(path, _key())
    tar = tarfile.open(fileobj=io.BytesIO(plain), mode="r:")
    manifest = json.loads(tar.extractfile("manifest.json").read())
    return tar, manifest


def _safe_members(tar):
    for m in tar.getmembers():
        name = m.name
        if name.startswith("/") or ".." in Path(name).parts or not (m.isfile() or m.isdir()):
            raise BackupError(f"unsafe path in backup: {name}")
        yield m


def restore(path: Path, to: Path) -> dict:
    to.mkdir(parents=True, exist_ok=True)
    if any(to.iterdir()):
        raise BackupError(f"{to} is not empty; restore only into an empty folder")
    tar, manifest = _open(path)
    for m in _safe_members(tar):
        if m.name == "manifest.json":
            continue
        dest = to / (m.name[len("instance/"):] if m.name.startswith("instance/") else m.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if m.isfile():
            dest.write_bytes(tar.extractfile(m).read())
    db = to / "kova.db"
    if hashlib.sha256(db.read_bytes()).hexdigest() != manifest["db_sha256"]:
        raise BackupError("the restored database does not match the backup's checksum")
    for rel, digest in (manifest.get("file_sha256") or {}).items():
        if hashlib.sha256((to / rel).read_bytes()).hexdigest() != digest:
            raise BackupError(f"restored file {rel} does not match its checksum")
    return manifest


def verify(path: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        manifest = restore(path, Path(tmp) / "r")
        with closing(sqlite3.connect(Path(tmp) / "r" / "kova.db")) as d:
            ok = d.execute("PRAGMA integrity_check").fetchone()[0]
            counts = {t: d.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in manifest["rows"]}
    if ok != "ok":
        raise BackupError(f"integrity_check failed after restore: {ok}")
    if counts != manifest["rows"]:
        raise BackupError("row counts after restore differ from the backup's")
    return {"file": str(path), "ok": True, "tables": len(counts), "rows": sum(counts.values()), "files": manifest["files"],
            "created_at": manifest["created_at"]}


def scheduled(db: Path, instance: Path | None, keep: int) -> dict:
    status = {"ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": False}
    try:
        f = backup(db, instance, keep)
        status.update(verify(f), size=f.stat().st_size)
        off = os.environ.get("CODESKYS_PLATFORM_BACKUP_OFFSITE", "").strip()
        if off:
            r = subprocess.run(shlex.split(off) + [str(f)], capture_output=True, text=True, timeout=3600)
            status["offsite"] = "ok" if r.returncode == 0 else f"failed ({r.returncode}): {r.stderr[-300:]}"
        status["ok"] = status.get("offsite", "ok") == "ok"
    except Exception as exc:  # noqa: BLE001 - recorded for monitoring
        status["error"] = f"{exc.__class__.__name__}: {exc}"
    (backup_dir() / "status.json").write_text(json.dumps(status, indent=2))
    return status


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("new-key")
    sub.add_parser("list")
    for name in ("backup", "scheduled"):
        p = sub.add_parser(name)
        p.add_argument("--db", required=True, type=Path)
        p.add_argument("--instance", type=Path)
        p.add_argument("--keep", type=int, default=14)
    sub.add_parser("verify").add_argument("--file", required=True, type=Path)
    r = sub.add_parser("restore")
    r.add_argument("--file", required=True, type=Path)
    r.add_argument("--to", required=True, type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "new-key":
            print(Fernet.generate_key().decode())
        elif a.cmd == "list":
            for f in sorted(backup_dir().glob("codeskys-platform-*.cbak")):
                print(f"{f.name}\t{f.stat().st_size}")
        elif a.cmd == "backup":
            print(backup(a.db, a.instance, a.keep))
        elif a.cmd == "scheduled":
            s = scheduled(a.db, a.instance, a.keep)
            print(json.dumps(s))
            return 0 if s["ok"] else 1
        elif a.cmd == "verify":
            print(json.dumps(verify(a.file)))
        elif a.cmd == "restore":
            m = restore(a.file, a.to)
            print(json.dumps({"restored_to": str(a.to), "tables": len(m["rows"]), "files": m["files"]}))
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
