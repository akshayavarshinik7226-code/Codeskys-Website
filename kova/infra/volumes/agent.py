"""Codeskys volume agent (host): measures, removes, backs up and restores persistent app volumes.

    CODESKYS_URL=https://codeskys.com CODESKYS_AGENT_TOKEN=<KOVA_METRICS_INGEST_TOKEN> python agent.py sync
    python agent.py backup  --volume csv-myapp-data [--out /var/backups/codeskys-volumes]
    python agent.py restore --volume csv-myapp-data --file <backup> [--force]   # app must be stopped
    python agent.py verify  --file <backup>

* sync: asks the website which volumes to keep and which to delete, reports each kept volume's size
  (``du`` in a throwaway container: --network none, read-only mount), and removes **only** the names the
  website listed for deletion, only if they start with ``csv-`` and no container (running or stopped)
  uses them. An answer without ``"ok": true`` does nothing.
* backup: tar of the volume (read-only mount) encrypted in the platform backup format (Fernet chunks,
  key in CODESKYS_PLATFORM_BACKUP_KEY_FILE), with a SHA-256 of the tar; restore refuses a volume that a
  container uses, and a non-empty volume unless --force. A backup is the snapshot mechanism: Docker's
  local volume driver has no copy-on-write snapshots.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

NAME = re.compile(r"^csv-[a-z0-9][a-z0-9-]{0,58}$")
TOOL = os.environ.get("CODESKYS_VOLUME_TOOL_IMAGE", "python:3.12-alpine")


def _platform():
    spec = importlib.util.spec_from_file_location("cs_platform_backup", Path(__file__).resolve().parents[1] / "platform" / "backup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _docker(*args, data=None, check=True) -> bytes:
    r = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=3600)
    if check and r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace")[-400:])
    return r.stdout


def _check(name):
    if not NAME.match(name or ""):
        raise RuntimeError(f"not a Codeskys volume name: {name!r}")


def in_use(name) -> bool:
    _check(name)
    return bool(_docker("ps", "-aq", "--filter", f"volume={name}").strip())


def exists(name) -> bool:
    return bool(_docker("volume", "ls", "-q", "--filter", f"name=^{name}$").strip())


def size(name) -> int:
    _check(name)
    out = _docker("run", "--rm", "--pull", "never", "--network", "none", "-v", f"{name}:/v:ro", TOOL, "du", "-sb", "/v")
    return int(out.split()[0])


def backup(name, out_dir: Path) -> Path:
    _check(name)
    tar = _docker("run", "--rm", "--pull", "never", "--network", "none", "-v", f"{name}:/v:ro", TOOL, "tar", "czf", "-", "-C", "/v", ".")
    p = _platform()
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{name}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.cvol"
    header = json.dumps({"volume": name, "sha256": hashlib.sha256(tar).hexdigest(), "size": len(tar)}).encode()
    with open(target, "wb") as fh:
        w = p._Writer(fh, p._key())
        w.write(len(header).to_bytes(4, "big") + header + tar)
        w.close()
    return target


def _load(path: Path):
    p = _platform()
    plain = p._decrypt_stream(Path(path), p._key())
    n = int.from_bytes(plain[:4], "big")
    header = json.loads(plain[4:4 + n])
    tar = plain[4 + n:]
    if hashlib.sha256(tar).hexdigest() != header["sha256"]:
        raise RuntimeError("the backup does not match its checksum")
    return header, tar


def verify(path: Path) -> dict:
    header, tar = _load(path)
    import tarfile
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:gz") as t:
        files = sum(1 for m in t.getmembers() if m.isfile())
    return {"ok": True, "volume": header["volume"], "files": files, "bytes": header["size"]}


def restore(name, path: Path, force=False):
    _check(name)
    header, tar = _load(path)
    if in_use(name):
        raise RuntimeError(f"{name} is used by a container: stop the app first")
    if not exists(name):
        _docker("volume", "create", name)
    elif not force and _docker("run", "--rm", "--pull", "never", "--network", "none", "-v", f"{name}:/v:ro", TOOL,
                               "sh", "-c", "ls -A /v | head -1").strip():
        raise RuntimeError(f"{name} is not empty (use --force to replace its contents)")
    _docker("run", "--rm", "-i", "--pull", "never", "--network", "none", "-v", f"{name}:/v", TOOL,
            "sh", "-c", "find /v -mindepth 1 -delete && tar xzf - -C /v", data=tar)
    return header


def sync(url, token) -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/api/internal/volumes", headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=30) as r:          # noqa: S310 - operator-configured URL
        plan = json.loads(r.read())
    if plan.get("ok") is not True:
        return {"error": "the website did not confirm the list; nothing done"}
    sizes, removed, kept_busy = {}, [], []
    for name in plan.get("keep") or []:
        if NAME.match(name) and exists(name):
            sizes[name] = size(name)
    for name in plan.get("delete") or []:
        if not NAME.match(name) or not exists(name):
            removed.append(name) if NAME.match(name) else None
            continue
        if in_use(name):
            kept_busy.append(name)
            continue
        _docker("volume", "rm", name)
        removed.append(name)
    body = json.dumps({"sizes": sizes, "removed": removed}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/internal/volumes/report", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30):              # noqa: S310
        pass
    return {"measured": len(sizes), "removed": removed, "still_in_use": kept_busy}


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync")
    b = sub.add_parser("backup")
    b.add_argument("--volume", required=True)
    b.add_argument("--out", default="/var/backups/codeskys-volumes")
    r = sub.add_parser("restore")
    r.add_argument("--volume", required=True)
    r.add_argument("--file", required=True)
    r.add_argument("--force", action="store_true")
    sub.add_parser("verify").add_argument("--file", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "sync":
            print(json.dumps(sync(os.environ["CODESKYS_URL"], os.environ["CODESKYS_AGENT_TOKEN"])))
        elif a.cmd == "backup":
            print(backup(a.volume, Path(a.out)))
        elif a.cmd == "restore":
            print(json.dumps(restore(a.volume, Path(a.file), a.force)))
        else:
            print(json.dumps(verify(Path(a.file))))
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
