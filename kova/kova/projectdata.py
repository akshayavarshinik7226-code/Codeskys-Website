"""Project data, storage and reviews: what is really stored for a project, and an evidence-based review of it.

Data & storage (``/api/projects/<slug>/storage/...``):

* ``overview``: the deployment artifacts Codeskys keeps for the project (one archive per uploaded deployment, the
  unpacked site folders), their sizes over time, the server disk they live on and the upload limits.
* ``files``: the file explorer of the deployed source (the archive of the production deployment, or of the newest
  one): path, type, size, compressed size, modification time recorded in the archive and CRC-32.
* ``files/raw``: one file of it (developers and above; never more than ``MAX_DOWNLOAD_BYTES``).
* ``files/verify``: integrity: every member's CRC-32 is re-checked and the archive's SHA-1 is compared with the
  digest recorded when it was uploaded.
* ``datasets``: the data files: format, size, rows/columns (CSV/TSV), parse validation, CRC status, the source
  files that reference them, and their versions across the stored deployments.

Reviews (``/api/projects/<slug>/reviews``): a review runs the same analysis the deployment itself uses
(``kova.readiness``, ``kova.projectscan``) plus security, dependency, dataset and configuration checks, and stores
the findings. Every finding carries its evidence; severities come from fixed rules, never from a score. Git
projects have no source on this server, so their review covers configuration, security settings and deployments,
and says so.

Nothing here runs uploaded code. Reads are open to every project member (viewer), downloads and new reviews to
developers and above (kova.teams), exactly like the rest of the project API.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import posixpath
import re
import shutil
import time
import zipfile
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request

from .auth import current_user, login_required
from .db import audit, get_db, utcnow

bp = Blueprint("projectdata", __name__, url_prefix="/api")

MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_PROFILE_BYTES = 25 * 1024 * 1024       # data files larger than this are listed, not parsed
MAX_SCAN_BYTES = 512 * 1024                # text files scanned for secrets / references
MAX_VERSIONS = 10                          # stored deployments compared for dataset versions
SEVERITIES = ("critical", "high", "medium", "low", "info")
_SECRET_NAMES = re.compile(r"(^|/)(\.env(\.[\w-]+)?|id_rsa|id_ed25519|credentials\.json|service[-_]account.*\.json|"
                           r"[\w.-]+\.(pem|key|p12|pfx|keystore|jks))$", re.I)
_SECRET_EXAMPLES = re.compile(r"\.(example|sample|template|dist)$", re.I)
_SECRET_TEXT = (("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
                ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
                ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
                ("Stripe secret key", re.compile(r"\bsk_live_[A-Za-z0-9]{20,}\b")),
                ("Slack token", re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}\b")))
_TEXT_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg",
             ".env", ".txt", ".md", ".html", ".php", ".rb", ".go", ".java", ".sh", ".ipynb", ".conf", ".properties"}
_SECRETISH_KEY = re.compile(r"(PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE|CREDENTIAL|ACCESS_KEY)", re.I)


# ---------------------------------------------------------------------------------------------------- helpers

def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _not_found():
    return jsonify(error="Project not found."), 404


def _upload_root() -> Path:
    from .uploads import upload_root
    return upload_root(current_app.config)


def _artifacts(project) -> list:
    """The deployment archives kept for an uploaded project, newest first: [{deployment row fields, path, bytes}]."""
    folder = _upload_root() / str(project["id"])
    rows = get_db().execute("SELECT id, number, status, target, provider, commit_sha, created_at, finished_at "
                            "FROM deployments WHERE project_id = ? ORDER BY id DESC", (project["id"],)).fetchall()
    out = []
    for d in rows:
        # The kept source snapshot (kova.uploads.keep_snapshot), else the staged zip (Python jobs keep theirs).
        path = folder / f"{d['id']}.snapshot.zip"
        if not path.is_file():
            path = folder / f"{d['id']}.zip"
        if path.is_file():
            out.append({**{k: d[k] for k in d.keys()}, "path": path, "bytes": path.stat().st_size})
    return out


def _source(project):
    """(deployment row dict, archive path) of the source shown for the project: production, else the newest stored
    archive. (None, None) when nothing is stored (Git projects, or every archive was removed at expiry)."""
    arts = _artifacts(project)
    if not arts:
        return None, None
    prod_id = get_db().execute("SELECT current_deployment_id FROM projects WHERE id = ?", (project["id"],)).fetchone()
    prod_id = prod_id[0] if prod_id else None
    chosen = next((a for a in arts if a["id"] == prod_id), arts[0])
    return chosen, chosen["path"]


def _no_source(project) -> str:
    if project["source_type"] != "upload":
        return ("The source of this project lives in its Git repository; Codeskys does not keep a copy on this "
                "server, so there are no files to browse here.")
    return "No deployment archive is stored for this project (none was uploaded yet, or it was removed at expiry)."


def _members(zf) -> list:
    from .uploads import _members as members
    return members(zf)


def _root_of(names) -> str:
    from .uploads import _source_root
    return _source_root(list(names))


def _iso(date_time) -> str | None:
    try:
        y, mo, d, h, mi, s = date_time
        return f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}"
    except (TypeError, ValueError):
        return None


def _ext(path: str) -> str:
    name = posixpath.basename(path).lower()
    return posixpath.splitext(name)[1]


def _dir_size(path: Path, limit: int = 20000) -> tuple:
    total = count = 0
    for i, f in enumerate(path.rglob("*")):
        if i >= limit:
            break
        if f.is_file():
            count += 1
            total += f.stat().st_size
    return total, count


# ---------------------------------------------------------------------------------------------------- storage

@bp.get("/projects/<slug>/storage/overview")
@login_required
def storage_overview(slug):
    from .uploads import human_size
    p = _project(slug)
    if p is None:
        return _not_found()
    cfg = current_app.config
    arts = _artifacts(p)
    site_bytes = site_files = 0
    folder = _upload_root() / str(p["id"])
    if folder.is_dir():
        for d in folder.iterdir():
            if d.is_dir():
                b, c = _dir_size(d)
                site_bytes += b
                site_files += c
    archive_bytes = sum(a["bytes"] for a in arts)
    _dep, src = _source(p)
    files = dirs = unpacked = 0
    if src is not None:
        try:
            with zipfile.ZipFile(src) as zf:
                kept = _members(zf)
            files = len(kept)
            dirs = len({posixpath.dirname(n) for n, _ in kept if "/" in n})
            unpacked = sum(i.file_size for _, i in kept)
        except (zipfile.BadZipFile, OSError):
            pass
    try:
        disk = shutil.disk_usage(_upload_root() if _upload_root().exists() else Path(cfg["INSTANCE_DIR"]))
        disk = {"total_bytes": disk.total, "used_bytes": disk.used, "free_bytes": disk.free,
                "used_pct": round(disk.used * 100 / disk.total, 1) if disk.total else None}
    except OSError:
        disk = None
    used = archive_bytes + site_bytes
    history, running = [], 0
    for a in reversed(arts):            # oldest first: storage as each deployment added its archive
        running += a["bytes"]
        history.append({"deployment": a["number"], "id": a["id"], "at": a["created_at"], "bytes": a["bytes"],
                        "cumulative_bytes": running, "status": a["status"]})
    max_upload = int(cfg["MAX_UPLOAD_MB"]) * 1024 * 1024
    return jsonify(
        source_type=p["source_type"], available=bool(arts) or site_bytes > 0,
        reason=None if arts else _no_source(p),
        project={"used_bytes": used, "used": human_size(used), "archives": len(arts), "archive_bytes": archive_bytes,
                 "site_bytes": site_bytes, "site_files": site_files},
        source={"files": files, "directories": dirs, "unpacked_bytes": unpacked},
        limits={"upload_bytes": max_upload, "upload_files": int(cfg["MAX_UPLOAD_FILES"]),
                "upload_used_pct": round(unpacked * 100 / max_upload, 1) if max_upload else None},
        disk=disk, history=history,
        artifacts=[{"deployment": a["number"], "id": a["id"], "status": a["status"], "target": a["target"],
                    "at": a["created_at"], "bytes": a["bytes"], "sha1": a["commit_sha"]} for a in arts])


@bp.get("/projects/<slug>/storage/files")
@login_required
def storage_files(slug):
    from .readiness import file_kind
    p = _project(slug)
    if p is None:
        return _not_found()
    dep, src = _source(p)
    if src is None:
        return jsonify(available=False, reason=_no_source(p), files=[], deployment=None)
    try:
        with zipfile.ZipFile(src) as zf:
            kept = _members(zf)
    except (zipfile.BadZipFile, OSError):
        return jsonify(available=False, reason="The stored archive of this deployment cannot be read.", files=[],
                       deployment={"id": dep["id"], "number": dep["number"]})
    root = _root_of([n for n, _ in kept])
    files = [{"path": n[len(root):], "kind": file_kind(n), "ext": _ext(n), "bytes": i.file_size,
              "compressed_bytes": i.compress_size, "modified": _iso(i.date_time), "crc32": f"{i.CRC:08x}",
              "mode": oct((i.external_attr >> 16) & 0o777) if (i.external_attr >> 16) & 0o777 else None}
             for n, i in kept if n.startswith(root)]
    return jsonify(available=True, root=root.rstrip("/"), files=files,
                   deployment={"id": dep["id"], "number": dep["number"], "status": dep["status"], "at": dep["created_at"]},
                   can_download=_project(slug, "developer") is not None)


def _member(src: Path, rel: str):
    """(ZipFile, ZipInfo) for ``rel`` (a path as listed by storage_files), or (None, None)."""
    zf = zipfile.ZipFile(src)
    kept = dict(_members(zf))
    root = _root_of(list(kept))
    info = kept.get(root + rel)
    if info is None:
        zf.close()
        return None, None
    return zf, info


@bp.get("/projects/<slug>/storage/files/raw")
@login_required
def storage_file_raw(slug):
    p = _project(slug, "developer")
    if p is None:
        return _not_found()
    rel = str(request.args.get("path") or "")
    _dep, src = _source(p)
    if src is None or not rel or ".." in rel.split("/"):
        return jsonify(error="File not found."), 404
    try:
        zf, info = _member(src, rel)
    except (zipfile.BadZipFile, OSError):
        return jsonify(error="The stored archive cannot be read."), 500
    if info is None:
        return jsonify(error="File not found."), 404
    with zf:
        if info.file_size > MAX_DOWNLOAD_BYTES:
            return jsonify(error="This file is larger than 50 MB; download the whole project archive instead."), 413
        data = zf.read(info)
    audit("storage.file_downloaded", actor_id=current_user()["id"], target=rel[:200], project_id=p["id"])
    name = posixpath.basename(rel).replace('"', "") or "file"
    # Always a download, never rendered on the Codeskys origin (an uploaded .html must not run here).
    return Response(data, mimetype="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"})


@bp.post("/projects/<slug>/storage/files/verify")
@login_required
def storage_verify(slug):
    p = _project(slug, "developer")
    if p is None:
        return _not_found()
    dep, src = _source(p)
    if src is None:
        return jsonify(error=_no_source(p)), 404
    started = time.monotonic()
    h = hashlib.sha1()
    with open(src, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    try:
        with zipfile.ZipFile(src) as zf:
            bad = zf.testzip()
            count = len(zf.infolist())
    except (zipfile.BadZipFile, OSError) as exc:
        return jsonify(ok=False, archive_ok=False, error=f"The archive cannot be read: {exc}"[:300])
    recorded = (dep.get("commit_sha") or "").lower()
    matches = recorded == digest if re.fullmatch(r"[0-9a-f]{40}", recorded) else None
    return jsonify(ok=bad is None and matches is not False, archive_ok=bad is None, first_bad_member=bad,
                   members_checked=count, sha1=digest, recorded_sha1=recorded or None, matches_upload=matches,
                   deployment={"id": dep["id"], "number": dep["number"]},
                   duration_ms=int((time.monotonic() - started) * 1000))


# ---------------------------------------------------------------------------------------------------- datasets

DATA_FORMATS = {".csv": "CSV", ".tsv": "TSV", ".json": "JSON", ".jsonl": "JSON Lines", ".ndjson": "JSON Lines",
                ".parquet": "Parquet", ".xlsx": "Excel workbook", ".xls": "Excel 97 workbook", ".sqlite": "SQLite",
                ".sqlite3": "SQLite", ".db": "Database file", ".feather": "Feather", ".arrow": "Arrow",
                ".pkl": "Pickle", ".pickle": "Pickle", ".npy": "NumPy array", ".npz": "NumPy archive", ".h5": "HDF5",
                ".hdf5": "HDF5", ".xml": "XML", ".geojson": "GeoJSON", ".avro": "Avro", ".orc": "ORC",
                ".joblib": "joblib model", ".onnx": "ONNX model", ".pt": "PyTorch model", ".pth": "PyTorch model"}
_MAGIC = {".parquet": (b"PAR1", b"PAR1"), ".sqlite": (b"SQLite format 3\x00", None), ".sqlite3": (b"SQLite format 3\x00", None),
          ".xlsx": (b"PK\x03\x04", None), ".npy": (b"\x93NUMPY", None), ".h5": (b"\x89HDF\r\n\x1a\n", None),
          ".hdf5": (b"\x89HDF\r\n\x1a\n", None), ".feather": (b"ARROW1", b"ARROW1"), ".arrow": (b"ARROW1", b"ARROW1")}


def profile(path: str, data: bytes | None, size: int) -> dict:
    """Validation of one data file from its bytes (None when too large to read): what could be checked, and how."""
    ext = _ext(path)
    out = {"validation": "not_checked", "detail": "", "rows": None, "columns": None, "header": None}
    if data is None:
        out["detail"] = f"larger than {MAX_PROFILE_BYTES // (1024 * 1024)} MB: listed, not parsed"
        return out
    if size == 0:
        return out | {"validation": "invalid", "detail": "the file is empty"}
    if ext in (".csv", ".tsv"):
        text = data.decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(text), delimiter="\t" if ext == ".tsv" else ","))
        rows = [r for r in rows if r]
        if not rows:
            return out | {"validation": "invalid", "detail": "no rows"}
        width = len(rows[0])
        ragged = sum(1 for r in rows[1:] if len(r) != width)
        out.update(rows=len(rows) - 1, columns=width, header=rows[0][:40])
        if ragged:
            return out | {"validation": "warning", "detail": f"{ragged} row{'s' if ragged != 1 else ''} do not have "
                                                            f"{width} columns like the header"}
        return out | {"validation": "valid", "detail": "consistent column count on every row"}
    if ext in (".json", ".geojson"):
        try:
            doc = json.loads(data.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            return out | {"validation": "invalid", "detail": f"not valid JSON: {str(exc)[:120]}"}
        kind = type(doc).__name__.replace("dict", "object").replace("list", "array")
        if isinstance(doc, list):
            out["rows"] = len(doc)
            if doc and isinstance(doc[0], dict):
                out["columns"] = len(doc[0])
                out["header"] = list(doc[0])[:40]
        elif isinstance(doc, dict):
            out["columns"] = len(doc)
            out["header"] = list(doc)[:40]
        return out | {"validation": "valid", "detail": f"valid JSON ({kind})"}
    if ext in (".jsonl", ".ndjson"):
        lines = [ln for ln in data.decode("utf-8-sig", errors="replace").splitlines() if ln.strip()]
        bad = 0
        for ln in lines:
            try:
                json.loads(ln)
            except ValueError:
                bad += 1
        out["rows"] = len(lines)
        return out | ({"validation": "warning", "detail": f"{bad} line(s) are not valid JSON"} if bad
                      else {"validation": "valid", "detail": "every line is valid JSON"})
    if ext in _MAGIC:
        head, tail = _MAGIC[ext]
        ok = data.startswith(head) and (tail is None or data.endswith(tail))
        return out | ({"validation": "valid", "detail": "file signature matches the format"} if ok else
                      {"validation": "invalid", "detail": "file signature does not match the format"})
    return out | {"detail": "format not inspected (stored as is)"}


def _versions(project, names: set) -> dict:
    """{path: [{"deployment", "crc32"}...]} across the stored archives (newest first), to tell versions apart."""
    out = {n: [] for n in names}
    for a in _artifacts(project)[:MAX_VERSIONS]:
        try:
            with zipfile.ZipFile(a["path"]) as zf:
                kept = _members(zf)
        except (zipfile.BadZipFile, OSError):
            continue
        root = _root_of([n for n, _ in kept])
        for n, info in kept:
            rel = n[len(root):]
            if rel in out:
                out[rel].append({"deployment": a["number"], "crc32": f"{info.CRC:08x}", "bytes": info.file_size})
    return out


@bp.get("/projects/<slug>/storage/datasets")
@login_required
def storage_datasets(slug):
    from .readiness import file_kind
    p = _project(slug)
    if p is None:
        return _not_found()
    dep, src = _source(p)
    if src is None:
        return jsonify(available=False, reason=_no_source(p), datasets=[])
    try:
        zf = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError):
        return jsonify(available=False, reason="The stored archive of this deployment cannot be read.", datasets=[])
    with zf:
        kept = _members(zf)
        root = _root_of([n for n, _ in kept])
        rel = {n[len(root):]: i for n, i in kept if n.startswith(root)}
        data = {r: i for r, i in rel.items() if file_kind(r) == "data"}
        code = {r: i for r, i in rel.items() if _ext(r) in (".py", ".js", ".ts", ".ipynb", ".r", ".sql", ".php")
                and i.file_size <= MAX_SCAN_BYTES}
        texts = {}
        for r, i in code.items():
            try:
                texts[r] = zf.read(i).decode("utf-8", errors="replace")
            except (zipfile.BadZipFile, OSError):
                pass
        versions = _versions(p, set(data))
        out = []
        for r, info in sorted(data.items()):
            crc_ok = None
            blob = None
            try:
                if info.file_size <= MAX_PROFILE_BYTES:
                    blob = zf.read(info)          # reading checks the CRC-32
                    crc_ok = True
            except zipfile.BadZipFile:
                crc_ok = False
            name = posixpath.basename(r)
            used_by = sorted(s for s, t in texts.items() if name in t)[:12]
            seen = versions.get(r, [])
            distinct = []
            for v in seen:
                if not distinct or distinct[-1]["crc32"] != v["crc32"]:
                    distinct.append(v)
            out.append({"path": r, "name": name, "format": DATA_FORMATS.get(_ext(r), _ext(r).lstrip(".").upper() or "?"),
                        "bytes": info.file_size, "modified": _iso(info.date_time), "crc32": f"{info.CRC:08x}",
                        "integrity": "ok" if crc_ok else "corrupt" if crc_ok is False else "not_checked",
                        **profile(r, blob if crc_ok else None, info.file_size), "used_by": used_by,
                        "version": len(distinct), "first_seen": seen[-1]["deployment"] if seen else None,
                        "history": seen})
    return jsonify(available=True, deployment={"id": dep["id"], "number": dep["number"]}, datasets=out)


# ---------------------------------------------------------------------------------------------------- reviews

def _finding(code, severity, category, title, detail, evidence=None, fix=""):
    return {"code": code, "severity": severity, "category": category, "title": title, "detail": detail,
            "evidence": [str(e)[:300] for e in (evidence or [])][:20], "recommendation": fix,
            "fingerprint": hashlib.sha1((code + "|" + "|".join(sorted(map(str, evidence or [])))).encode()).hexdigest()[:16]}


def _review_source(project, dep: dict, src: Path, findings: list, passed: list) -> dict:
    """Findings from the stored source archive of ``dep``. Returns facts for the summary."""
    public_files = dep["provider"] == "static"          # published as files: anything in it can be fetched
    from . import projectscan, readiness
    from .uploads import source_builds_enabled
    cfg = current_app.config
    report = readiness.check(src, cfg, root_dir=project["root_dir"] or "",
                             builds=source_builds_enabled(get_db(), cfg))
    facts = {"kind": report["kind"], "label": report["label"], "framework": report["framework_name"] or report["framework"],
             "root_dir": report["root_dir"], "files": report["file_count"], "unpacked": report["unpacked"],
             "settings": report["settings"], "counts": report["counts"], "services": report["services"]}
    if report["kind"] == "unsafe":
        findings.append(_finding("source.unsafe", "critical", "security", "Project must not be deployed",
                                 report["summary"], [report["summary"]],
                                 "Remove the intentionally vulnerable or host-access configuration."))
    for prob in report["problems"]:
        if report["kind"] == "unsafe":
            continue
        findings.append(_finding("readiness." + prob["origin"], "high", "deployment readiness",
                                 "Deployment readiness check failed", prob["message"], [prob["message"]],
                                 report.get("missing") or "Correct the source so a deployable application is found."))
    for w in report["warnings"]:
        several = w.startswith("Several applications were found")
        findings.append(_finding("readiness.warning", "low" if several else "medium",
                                 "project structure" if several else "build compatibility",
                                 "Several applications in one upload" if several else "Build or runtime warning", w, [w],
                                 "Confirm the application root in Project → Configuration." if several else
                                 "Review the warning before the next deployment."))
    for ch in report["checks"]:
        (passed if ch["status"] == "pass" else []).append(f"{ch['name']}: {ch['detail']}")
    if report["confidential"]:
        public = public_files
        findings.append(_finding("security.confidential_documents", "high" if public else "medium", "security",
                                 "Documents marked confidential are in the deployed source",
                                 "These documents contain words such as 'confidential' or 'owner-only'."
                                 + (" The project is published as files, so they may be publicly reachable." if public else ""),
                                 report["confidential"], "Remove private documents from the upload."))
    with zipfile.ZipFile(src) as zf:
        kept = _members(zf)
        root = _root_of([n for n, _ in kept])
        rel = {n[len(root):]: i for n, i in kept if n.startswith(root)}
        app_root = (report["root_dir"] + "/") if report["root_dir"] else ""
        app = {r[len(app_root):]: i for r, i in rel.items() if r.startswith(app_root)}

        def read(name, base=app_root):
            info = rel.get(base + name)
            if info is None or info.file_size > MAX_SCAN_BYTES:
                return None
            try:
                return zf.read(info).decode("utf-8", errors="replace")
            except (zipfile.BadZipFile, OSError):
                return None

        bad = zf.testzip()
        if bad:
            findings.append(_finding("integrity.crc", "critical", "file integrity", "Damaged file in the archive",
                                     "A stored file does not match its CRC-32 checksum.", [bad],
                                     "Upload the project again from an intact copy."))
        else:
            passed.append(f"File integrity: {len(kept)} archive members match their CRC-32 checksums")
        exposed = sorted(r for r in rel if _SECRET_NAMES.search(r) and not _SECRET_EXAMPLES.search(r))
        if exposed:
            findings.append(_finding("security.secret_files", "critical" if public_files else "high",
                                     "security", "Secret or key files are part of the upload",
                                     "Files that normally hold credentials were uploaded with the source. Anyone with "
                                     "access to the project files (or the site, for static hosting) can read them.",
                                     exposed, "Remove them and set the values as secret environment variables."))
        hits = []
        for r, info in rel.items():
            if _ext(r) not in _TEXT_EXT or info.file_size > MAX_SCAN_BYTES or len(hits) >= 20:
                continue
            text = read(r, "") or ""
            for label, pattern in _SECRET_TEXT:
                if pattern.search(text):
                    hits.append(f"{r}: {label}")
        if hits:
            findings.append(_finding("security.secret_values", "high", "security", "Credentials written in source files",
                                     "Text that matches a credential format was found. The value itself is not shown.",
                                     hits, "Revoke these credentials and read them from environment variables."))
        else:
            passed.append("Secret scan: no private keys or known token formats in text files")
        files = set(app)
        try:
            paths = projectscan.machine_paths(files, read)
        except Exception:
            paths = []
        if paths:
            findings.append(_finding("runtime.machine_paths", "medium", "runtime compatibility",
                                     "Paths from the developer's computer",
                                     "The code opens files by absolute paths that do not exist on a server.",
                                     [f"{f}: {t}" for f, t in paths], "Use paths relative to the project folder."))
        if any(f.endswith(".py") for f in files):
            try:
                add, unknown = projectscan.missing_python_packages(files, read)
            except Exception:
                add, unknown = [], []
            if add and "requirements.txt" in files:
                findings.append(_finding("dependencies.unlisted", "medium", "dependencies",
                                         "Imported packages missing from requirements.txt",
                                         "Codeskys installs them at build time, without a version you chose.", add,
                                         "Add them to requirements.txt with versions."))
            if unknown:
                findings.append(_finding("dependencies.unknown_imports", "low", "dependencies",
                                         "Imports Codeskys cannot match to a package",
                                         "If one of these is not a module of the project, the app fails with "
                                         "ModuleNotFoundError.", unknown[:12], "List the providing package in requirements.txt."))
        reqs = read("requirements.txt")
        if reqs:
            loose = [ln.strip() for ln in reqs.splitlines()
                     if ln.strip() and not ln.strip().startswith(("#", "-")) and not re.search(r"[=<>~!]=|@", ln)]
            if loose:
                findings.append(_finding("dependencies.unpinned", "low", "dependencies", "Unpinned Python dependencies",
                                         f"{len(loose)} requirement(s) have no version, so a later build can install a "
                                         "different release.", loose[:15], "Pin versions (package==1.2.3)."))
            else:
                passed.append("Dependencies: every requirement in requirements.txt has a version")
        if "package.json" in files and not files & {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb"}:
            findings.append(_finding("dependencies.no_lockfile", "low", "dependencies", "No Node.js lockfile",
                                     "Without a lockfile every build resolves dependency versions again.",
                                     ["package.json"], "Commit package-lock.json (or the lockfile of your manager)."))
        empty = sorted(r for r, i in rel.items() if i.file_size == 0 and _ext(r) in DATA_FORMATS)
        if empty:
            findings.append(_finding("datasets.empty", "low", "dataset integrity", "Empty data files", "These data "
                                     "files contain no bytes.", empty, "Upload the complete dataset."))
        ragged = []
        for r, info in rel.items():
            if _ext(r) in (".csv", ".tsv", ".json") and 0 < info.file_size <= MAX_PROFILE_BYTES:
                try:
                    prof = profile(r, zf.read(info), info.file_size)
                except (zipfile.BadZipFile, OSError):
                    continue
                if prof["validation"] in ("warning", "invalid"):
                    ragged.append(f"{r}: {prof['detail']}")
        if ragged:
            findings.append(_finding("datasets.validation", "medium", "dataset integrity", "Data files that do not "
                                     "parse cleanly", "Validation found structural problems.", ragged,
                                     "Fix the rows or files listed."))
    return facts


def run_review(project, user_id) -> dict:
    """Run and store one review; returns the stored row as the API shows it."""
    from .projects import _dep_public
    db = get_db()
    started = time.monotonic()
    findings, passed = [], []
    facts, scope = {}, []
    dep, src = _source(project) if project["source_type"] == "upload" else (None, None)
    status = "completed"
    if src is not None:
        scope.append("source")
        try:
            facts = _review_source(project, dep, src, findings, passed)
        except (zipfile.BadZipFile, OSError) as exc:
            status = "failed"
            findings.append(_finding("review.source_unreadable", "high", "file integrity", "The stored source could "
                                     "not be read", str(exc)[:200], [], "Upload the project again."))
    else:
        findings.append(_finding("review.no_source", "info", "project structure", "Source code not analysed",
                                 _no_source(project), [], ""))
    # Configuration and security settings
    scope.append("configuration")
    env = db.execute("SELECT key, is_secret FROM env_vars WHERE project_id = ?", (project["id"],)).fetchall()
    plain = sorted(e["key"] for e in env if not e["is_secret"] and _SECRETISH_KEY.search(e["key"]))
    if plain:
        findings.append(_finding("config.plain_secrets", "high", "configuration", "Credentials stored as plain "
                                 "environment variables", "These variables look like credentials but are not marked "
                                 "secret, so their values are shown to everyone with access to the project.", plain,
                                 "Mark them as secret in Environment variables."))
    elif env:
        passed.append(f"Environment variables: {len(env)} set, credential-like names are all secret")
    if project["source_type"] != "upload" and not project["webhook_secret"]:
        findings.append(_finding("config.webhook_secret", "low", "security", "Webhook signing secret not set",
                                 "Push webhooks cannot be verified.", [], "Rotate the hook URLs in DevOps."))
    # Deployment state
    scope.append("deployments")
    latest = db.execute("SELECT * FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                        (project["id"],)).fetchone()
    if latest is None:
        findings.append(_finding("deploy.none", "medium", "application health", "Never deployed",
                                 "The project has no deployment yet.", [], "Deploy the project."))
    else:
        pub = _dep_public(latest)
        ident = f"deployment #{latest['number']}"
        if latest["status"] == "failed":
            findings.append(_finding("deploy.failed", "high", "application health", "Latest deployment failed",
                                     pub.get("error") or "The deployment failed.", [ident],
                                     "Open the deployment for its logs and diagnosis, correct it and redeploy."))
        elif latest["status"] == "expired":
            findings.append(_finding("deploy.expired", "info", "application health", "Latest deployment expired",
                                     "The deployment reached the end of its hosting period.", [ident], ""))
        elif latest["status"] == "ready":
            passed.append(f"Deployment: {ident} is ready")
        elif latest["status"] in ("queued", "building"):
            findings.append(_finding("deploy.in_progress", "info", "application health", "Deployment in progress",
                                     "The review reflects the archive of this deployment; its outcome is not known yet.",
                                     [ident], ""))
    order = {s: i for i, s in enumerate(SEVERITIES)}
    findings.sort(key=lambda f: (order[f["severity"]], f["category"], f["code"]))
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITIES}
    summary = {"counts": counts, "passed": passed, "facts": facts,
               "source_deployment": {"id": dep["id"], "number": dep["number"]} if dep else None}
    ms = int((time.monotonic() - started) * 1000)
    cur = db.execute("INSERT INTO project_reviews (project_id, deployment_id, status, scope, summary, findings, "
                     "created_by, created_at, duration_ms) VALUES (?,?,?,?,?,?,?,?,?)",
                     (project["id"], dep["id"] if dep else None, status, ",".join(scope), json.dumps(summary),
                      json.dumps(findings), user_id, utcnow(), ms))
    db.commit()
    return _review_public(db.execute("SELECT * FROM project_reviews WHERE id = ?", (cur.lastrowid,)).fetchone(), True)


def _review_public(row, full=False) -> dict:
    summary = json.loads(row["summary"])
    out = {"id": row["id"], "status": row["status"], "scope": row["scope"].split(","), "created_at": row["created_at"],
           "duration_ms": row["duration_ms"], "counts": summary["counts"],
           "source_deployment": summary.get("source_deployment")}
    if full:
        out.update(findings=json.loads(row["findings"]), passed=summary.get("passed", []), facts=summary.get("facts", {}))
    return out


@bp.get("/projects/<slug>/reviews")
@login_required
def list_reviews(slug):
    p = _project(slug)
    if p is None:
        return _not_found()
    rows = get_db().execute("SELECT * FROM project_reviews WHERE project_id = ? ORDER BY id DESC LIMIT 100",
                            (p["id"],)).fetchall()
    return jsonify(reviews=[_review_public(r) for r in rows], can_run=_project(slug, "developer") is not None)


@bp.post("/projects/<slug>/reviews")
@login_required
def create_review(slug):
    from .ratelimit import rate_limit
    p = _project(slug, "developer")
    if p is None:
        return _not_found()
    user, db = current_user(), get_db()
    if rate_limit(db, f"review:{p['id']}", limit=10, per_seconds=300):
        return jsonify(error="Reviews are running very frequently for this project. Wait a moment."), 429
    review = run_review(p, user["id"])
    audit("project.reviewed", actor_id=user["id"], target=f"review #{review['id']}", project_id=p["id"])
    return jsonify(review=review), 201


@bp.get("/projects/<slug>/reviews/<int:review_id>")
@login_required
def get_review(slug, review_id):
    p = _project(slug)
    if p is None:
        return _not_found()
    db = get_db()
    row = db.execute("SELECT * FROM project_reviews WHERE id = ? AND project_id = ?", (review_id, p["id"])).fetchone()
    if row is None:
        return jsonify(error="Review not found."), 404
    out = _review_public(row, True)
    against = request.args.get("compare", type=int)
    prev = db.execute("SELECT * FROM project_reviews WHERE project_id = ? AND id = ?", (p["id"], against)).fetchone() \
        if against else db.execute("SELECT * FROM project_reviews WHERE project_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
                                   (p["id"], review_id)).fetchone()
    if prev is not None:
        old = {f["fingerprint"]: f for f in json.loads(prev["findings"])}
        new = {f["fingerprint"]: f for f in out["findings"]}
        out["comparison"] = {"against": prev["id"], "against_at": prev["created_at"],
                             "new": [f["fingerprint"] for f in out["findings"] if f["fingerprint"] not in old],
                             "resolved": [old[k] for k in old if k not in new],
                             "unchanged": sum(1 for k in new if k in old)}
    return jsonify(review=out)
