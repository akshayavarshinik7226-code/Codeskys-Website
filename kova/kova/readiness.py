"""Pre-deployment readiness: what an uploaded archive is, before any deployment exists.

``check()`` looks inside the ZIP (names and a few small files; nothing is extracted to disk
and no uploaded code runs) and returns the report the dashboard shows before the Deploy
button: project kind, framework, application root, build/start settings, runtime, required
services, the files that were found, and what is missing. The upload endpoints refuse an
archive whose report is not ``ready``, so a project with nothing to run never takes a build
slot, never reaches the static publisher and is never reported as deployed.

The decision is the one the deployment itself makes (``uploads.source_plan`` for apps,
``uploads.site_root_of`` for finished websites), so the report cannot promise a deployment
that the worker would then handle differently.

Kinds: ``application``, ``static``, ``documentation``, ``dataset``, ``notebooks``,
``scripts`` (code without a web entry point), ``unsupported`` (a language that needs a
Dockerfile), ``unsafe``, ``invalid`` (damaged or rejected archive), ``empty``.
Every problem names where it comes from (``origin``): ``source`` (the uploaded files),
``unsupported`` (something Codeskys does not do), ``infrastructure`` (this server) or
``configuration`` (a setting the student can change).
"""
from __future__ import annotations

import os
import posixpath
import re
import shutil
import zipfile
from pathlib import Path

DOC_EXT = {".md", ".markdown", ".mdown", ".txt", ".rst", ".adoc", ".pdf", ".doc", ".docx", ".odt", ".rtf",
           ".ppt", ".pptx", ".odp", ".key", ".pages", ".epub", ".tex"}
DOC_NAMES = {"readme", "license", "licence", "changelog", "notice", "authors", "contributing", "copying"}
DATA_EXT = {".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xlsx", ".xls", ".ods", ".parquet", ".feather",
            ".arrow", ".avro", ".orc", ".sqlite", ".sqlite3", ".db", ".h5", ".hdf5", ".npy", ".npz", ".pkl",
            ".pickle", ".joblib", ".pt", ".pth", ".onnx", ".safetensors", ".ckpt", ".xml", ".geojson", ".shp",
            ".dbf", ".mat", ".sav", ".dta", ".rds", ".rda"}
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".tif", ".tiff", ".mp3", ".wav",
             ".mp4", ".mov", ".webm", ".avi", ".mkv"}
CONFIG_EXT = {".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".gitignore", ".gitattributes", ".editorconfig"}
NOTEBOOK_EXT = {".ipynb"}
# Not source code: archives inside the upload (looked into by pick_bundled) and web pages (an offline viewer).
ARCHIVE_EXT = {".zip", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".7z", ".rar"}
PAGE_EXT = {".html", ".htm", ".css"}
# Files that would make a folder an application (what the analyzer and the build engine look for).
APP_MARKERS = ("package.json, requirements.txt or pyproject.toml with an app file (app.py, main.py...), manage.py, "
               "a Dockerfile, composer.json, pom.xml / build.gradle, or an index.html website")
# Words in a document that mark it as not meant for the public.
CONFIDENTIAL = re.compile(r"\b(?:confidential|owner[- ]only|internal use only|do not (?:distribute|share)|"
                          r"proprietary|not for (?:public|distribution)|private and confidential)\b", re.I)
NESTED_ZIP_MAX_BYTES = 200 * 1024 * 1024
DISK_RESERVE = 512 * 1024 * 1024
MAX_LISTED = 100


def _ext(path: str) -> str:
    name = posixpath.basename(path).lower()
    return posixpath.splitext(name)[1] if "." in name.lstrip(".") else ("." + name if name.startswith(".") else "")


def file_kind(path: str) -> str:
    name = posixpath.basename(path).lower()
    ext = _ext(path)
    if ext in DOC_EXT or (not ext and name.split(".")[0] in DOC_NAMES):
        return "document"
    if ext in NOTEBOOK_EXT:
        return "notebook"
    if ext in DATA_EXT:
        return "data"
    if ext in MEDIA_EXT:
        return "media"
    if ext in CONFIG_EXT or name in (".env.example", ".env.sample"):
        return "config"
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext in PAGE_EXT:
        return "page"
    return "code"


def _job(report, rel, read, checks) -> bool:
    """Python scripts without a web entry point that can be executed (a ``__main__`` guard or top-level
    code, read with ``ast``): a ``job`` deployment (kova.pyjobs) instead of a refusal. False when no script
    is executable, so the upload is refused as before."""
    from flask import current_app, has_app_context
    from . import pyjobs
    if has_app_context() and pyjobs.backend(current_app.config) is None:
        return False                       # nowhere to run it on this server: refused as before
    analysis = pyjobs.analyze([p for p in rel if p.endswith(".py")], read)
    analysis["requirements"] = "requirements.txt" in rel
    analysis["plan_file"] = pyjobs.PLAN_FILE in rel
    if not pyjobs.is_job(analysis):
        return False
    plan = pyjobs.propose_plan(analysis)
    entries = analysis["entry_points"]
    report.update(kind="job", deploy_as="job", framework="python", framework_name="Python job",
                  label="Python batch / command-line project",
                  summary=(f"Ready to run: {len(entries)} executable Python script{'s' if len(entries) != 1 else ''} "
                           "as an isolated job. There is no website; the scripts' output and generated files are "
                           "shown in Project → Results."))
    report["settings"] = {"install": "pip install -r requirements.txt" if analysis["requirements"] else "",
                          "build": "", "start": " && ".join(" ".join(s["argv"]) for s in plan["steps"][:3])
                          + (" …" if len(plan["steps"]) > 3 else ""), "output": "", "port": None,
                          "runtime": "Python 3.12, isolated container without network"}
    report["job"] = {"analysis": analysis, "proposed_plan": plan,
                     "plan_source": "project file" if analysis["plan_file"] else "proposed"}
    for note in plan["notes"]:
        report["warnings"].append(note)
    bad = [s for s in analysis["scripts"] if s["syntax_error"]]
    for s in bad:
        report["warnings"].append(f"{s['path']} has a syntax error ({s['syntax_error']}) and is not run.")
    checks.append({"name": "Project type", "status": "pass", "detail": report["label"]})
    checks.append({"name": "Entry points", "status": "pass",
                   "detail": ", ".join(entries[:6]) + (f" (+{len(entries) - 6})" if len(entries) > 6 else "")})
    third = analysis["third_party"]
    checks.append({"name": "Dependencies", "status": "warn" if third and not analysis["requirements"] else "pass",
                   "detail": ("standard library only" if not third else ", ".join(third)
                              + ("" if analysis["requirements"] else " (no requirements.txt)"))})
    report["options"] = ["deploy"]
    return True


def _problem(origin: str, message: str) -> dict:
    return {"origin": origin, "message": message}


def unwrap_nested(zip_path: Path, max_bytes: int) -> Path | None:
    """When an archive holds nothing but one ZIP (project.zip inside upload.zip), that inner ZIP
    written next to it, or None. One level only, within ``max_bytes``; never raises."""
    from .uploads import SKIP_FILES, _clean_member, _skip_reason, UploadError
    try:
        with zipfile.ZipFile(zip_path) as zf:
            kept = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                try:
                    parts = _clean_member(info.filename)
                except UploadError:
                    return None
                if parts and not _skip_reason(parts, False) and parts[-1].lower() not in SKIP_FILES:
                    kept.append(info)
            if len(kept) != 1 or not kept[0].filename.lower().endswith(".zip") \
                    or kept[0].file_size > min(max_bytes, NESTED_ZIP_MAX_BYTES) or kept[0].flag_bits & 0x1:
                return None
            inner = zip_path.with_name(zip_path.stem + ".inner.zip")
            written = 0
            with zf.open(kept[0]) as src, open(inner, "wb") as out:
                for chunk in iter(lambda: src.read(1024 * 256), b""):
                    written += len(chunk)
                    if written > kept[0].file_size or written > max_bytes:
                        raise zipfile.BadZipFile("inner archive larger than declared")
                    out.write(chunk)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        return None
    if not zipfile.is_zipfile(inner):
        inner.unlink(missing_ok=True)
        return None
    return inner


BUNDLE_MAX_ARCHIVES = 8
_RANK = {"application": 3, "static": 2, "job": 1}


def _extract_member(zf, info, dest: Path, max_bytes: int) -> bool:
    """Copy one archive member to ``dest``, never more than it declares or ``max_bytes``."""
    written = 0
    try:
        with zf.open(info) as src, open(dest, "wb") as out:
            for chunk in iter(lambda: src.read(1024 * 256), b""):
                written += len(chunk)
                if written > info.file_size or written > max_bytes:
                    raise zipfile.BadZipFile("inner archive larger than declared")
                out.write(chunk)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        dest.unlink(missing_ok=True)
        return False
    if not zipfile.is_zipfile(dest):
        dest.unlink(missing_ok=True)
        return False
    return True


def pick_bundled(zip_path: Path, cfg, *, builds: bool = True) -> dict | None:
    """For an upload that bundles several archives (ORBITOPS: master.zip, candidate-kit.zip, hub.zip,
    dataset.zip and two documents): ``{"path", "used", "others"}`` with the inner archive that holds the
    application, written next to the upload, or None when the upload itself is the project or no inner
    archive holds anything Codeskys can deploy. Applications beat websites beat Python jobs; among
    equals the most complete one (most files) wins. Each inner archive is checked exactly like an upload
    (sizes, paths, symlinks, unsafe projects); nothing is executed. Never raises."""
    zip_path = Path(zip_path)
    max_bytes = int(cfg["MAX_UPLOAD_MB"]) * 1024 * 1024
    from . import uploads
    try:
        with zipfile.ZipFile(zip_path) as zf:
            kept = uploads.check_members(zf.infolist(), max_bytes=max_bytes, max_files=int(cfg["MAX_UPLOAD_FILES"]))
            inner = sorted(((parts, info) for parts, info in kept
                            if parts[-1].lower().endswith(".zip") and 0 < info.file_size <= NESTED_ZIP_MAX_BYTES),
                           key=lambda pi: "/".join(pi[0]))
            if not inner:
                return None
            outer = check(zip_path, cfg, builds=builds)
            if outer["ready"] and outer["kind"] in _RANK:
                return None                         # the upload itself is the project
            found = []
            for i, (parts, info) in enumerate(inner[:BUNDLE_MAX_ARCHIVES]):
                dest = zip_path.with_name(f"{zip_path.stem}.b{i}.zip")
                if not _extract_member(zf, info, dest, max_bytes):
                    continue
                wrapped = unwrap_nested(dest, max_bytes)     # project.zip inside dataset.zip: one more level
                if wrapped is not None:
                    os.replace(wrapped, dest)
                r = check(dest, cfg, builds=builds)
                found.append({"path": dest, "name": "/".join(parts), "kind": r["kind"], "label": r["label"],
                              "ready": r["ready"], "files": r["file_count"]})
    except (uploads.UploadError, zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        return None
    usable = [f for f in found if f["ready"] and f["kind"] in _RANK]
    best = max(usable, key=lambda f: (_RANK[f["kind"]], f["files"], f["name"]), default=None)
    for f in found:
        if f is not best:
            f["path"].unlink(missing_ok=True)
    if best is None:
        return None
    others = [{k: f[k] for k in ("name", "kind", "label", "ready")} for f in found if f is not best]
    others += [{"name": "/".join(p), "kind": "skipped", "label": "not checked (limit of "
                f"{BUNDLE_MAX_ARCHIVES} archives)", "ready": False} for p, _ in inner[BUNDLE_MAX_ARCHIVES:]]
    return {"path": best["path"], "used": best["name"], "label": best["label"], "others": others}


def _settings(framework: str, files: set, read) -> dict:
    """The install/build/start commands, port and runtime a deployment would use (what the engine
    works out from the files; the student can override them in Settings)."""
    from .dockerfiles import PYTHON_FRAMEWORKS, DockerfileError, settings
    from .gitinfo import FRAMEWORKS
    from . import projectscan
    fw = FRAMEWORKS[framework]
    out = {"install": "", "build": "", "start": "", "output": "", "port": fw["port"], "runtime": ""}
    if framework == "docker":
        m = re.search(r"^\s*EXPOSE\s+(\d{2,5})", read("Dockerfile") or "", re.M | re.I)
        out.update(start="from the Dockerfile (CMD / ENTRYPOINT)", port=int(m.group(1)) if m else fw["port"],
                   runtime="Dockerfile")
        return out
    if framework == "compose":
        out.update(start="every service in the compose file", runtime="Docker Compose")
        return out
    project = {"framework": framework, "install_command": "", "build_command": "",
               "start_command": projectscan.entry_start(framework, files, read) or "", "output_dir": "",
               "port": None, "node_version": "20", "root_dir": ""}
    try:
        project |= projectscan.auto_settings(project, files, read)[0]
    except Exception:          # the report must never fail because a heuristic did
        pass
    try:
        s = settings(project)
    except DockerfileError:
        return out
    out.update(install=s["install"], build=s["build"], start=s["start"], output=s["output"] if s["static"] else "",
               port=s["port"])
    if framework in PYTHON_FRAMEWORKS:
        out["runtime"] = "Python " + projectscan.python_version(files, read)[0]
    elif s.get("node_image"):
        out["runtime"] = "Node.js " + (projectscan.node_version(files, read)[0] or str(project["node_version"]))
    elif framework == "spring":
        out["runtime"] = "Java " + projectscan.java_version(files, read)[0]
    elif framework in ("php", "laravel"):
        out["runtime"] = "PHP " + projectscan.php_version(files, read)[0]
    return out


def _services(files: set, read) -> list:
    """Databases and services the code needs (from dependencies and configuration)."""
    from . import projectscan
    found = []
    try:
        found += [str(service) for service, _evidence in projectscan.external_services(files, read)]
    except Exception:
        pass
    try:
        db = projectscan.file_database(files, read) or {}
        if db.get("name"):
            found.append(f"local database file {db['name']}")
    except Exception:
        pass
    return sorted(set(found))[:10]


def check(zip_path: Path, cfg, *, root_dir: str = "", builds: bool = True, queue_depth: int | None = None) -> dict:
    """The readiness report for ``zip_path``. Never raises."""
    from . import projectscan, uploads
    zip_path = Path(zip_path)
    max_bytes = int(cfg["MAX_UPLOAD_MB"]) * 1024 * 1024
    size = zip_path.stat().st_size if zip_path.is_file() else 0
    report = {"ready": False, "kind": "invalid", "label": "", "summary": "", "deploy_as": None,
              "framework": None, "framework_name": "", "root": "", "root_dir": (root_dir or "").strip("/"),
              "settings": {}, "services": [], "files": [], "file_count": 0, "bytes": size,
              "size": uploads.human_size(size), "unpacked": "", "counts": {}, "problems": [], "warnings": [],
              "missing": "", "options": [], "candidates": [], "confidential": [], "checks": []}
    checks = report["checks"]

    def done(ready=False):
        report["ready"] = ready and not any(p["origin"] != "configuration" for p in report["problems"])
        return report

    if not zip_path.is_file() or not zipfile.is_zipfile(zip_path):
        report["summary"] = "That file is not a valid .zip. Compress your project folder as a ZIP and upload again."
        report["problems"].append(_problem("source", report["summary"]))
        checks.append({"name": "Archive integrity", "status": "fail", "detail": "not a ZIP archive"})
        return done()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            kept = uploads.check_members(zf.infolist(), max_bytes=max_bytes, max_files=int(cfg["MAX_UPLOAD_FILES"]))
            members = {"/".join(parts): info for parts, info in kept}
            root = uploads._source_root(list(members))
            rel = {p[len(root):]: info for p, info in members.items() if p.startswith(root)}

            read = (lambda name, base=root: read_member(zip_path, members, base + name))
            confidential = [p for p, info in rel.items() if file_kind(p) == "document" and info.file_size < 2_000_000
                            and _ext(p) in (".md", ".markdown", ".txt", ".rst") and CONFIDENTIAL.search(read(p) or "")]
            report["confidential"] = sorted(confidential)[:20]
            unsafe = projectscan.unsafe_reason(set(rel), read)
    except uploads.UploadError as exc:
        report["summary"] = str(exc)
        report["problems"].append(_problem("source", str(exc)))
        checks.append({"name": "Archive integrity", "status": "fail", "detail": str(exc)})
        return done()
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        report["summary"] = "The zip is damaged. Create it again and upload again."
        report["problems"].append(_problem("source", report["summary"]))
        checks.append({"name": "Archive integrity", "status": "fail", "detail": "damaged archive"})
        return done()

    unpacked = sum(i.file_size for i in rel.values())
    report.update(file_count=len(rel), unpacked=uploads.human_size(unpacked), root=root.rstrip("/"))
    kinds = {}
    for p in rel:
        kinds.setdefault(file_kind(p), []).append(p)
    report["counts"] = {k: len(v) for k, v in sorted(kinds.items())}
    report["files"] = [{"path": p, "bytes": rel[p].file_size, "size": uploads.human_size(rel[p].file_size),
                        "kind": file_kind(p)} for p in sorted(rel)[:MAX_LISTED]]
    checks.append({"name": "Archive integrity", "status": "pass",
                   "detail": f"{len(rel):,} file{'s' if len(rel) != 1 else ''}, {uploads.human_size(unpacked)} "
                             "unpacked; no unsafe paths"})
    if not rel:
        report.update(kind="empty", summary="The zip has no files Codeskys can use (only system or ignored files).")
        report["problems"].append(_problem("source", report["summary"]))
        return done()

    free = shutil.disk_usage(uploads.upload_root(cfg).parent if not uploads.upload_root(cfg).exists()
                             else uploads.upload_root(cfg)).free
    if free < unpacked * 2 + DISK_RESERVE:
        report["problems"].append(_problem("infrastructure", "The server does not have enough free disk space for "
                                           "this project right now. Please try again later."))
        checks.append({"name": "Disk space", "status": "fail", "detail": "not enough free space"})
    else:
        checks.append({"name": "Disk space", "status": "pass", "detail": "enough free space"})
    if queue_depth is not None:
        checks.append({"name": "Build capacity", "status": "pass",
                       "detail": ("a build slot is free" if not queue_depth else
                                  f"{queue_depth} deployment{'s' if queue_depth != 1 else ''} ahead in the queue")})

    if unsafe:
        report.update(kind="unsafe", summary=unsafe)
        report["problems"].append(_problem("unsupported", unsafe))
        return done()

    # 1. An application the deployment engine builds (exactly what _queue_upload will decide).
    plan = uploads.source_plan(zip_path, report["root_dir"]) if builds else None
    if plan is not None and plan["framework"] == "docs":
        plan = None             # a README/notebook preview is documentation hosting: only on request (below)
    if plan is not None:
        from .gitinfo import FRAMEWORKS
        sub = (report["root_dir"] or plan.get("root_dir") or "").strip("/")
        base = root + (sub + "/" if sub else "")
        app_files = {p[len(sub) + 1:] if sub else p for p in rel if not sub or p.startswith(sub + "/")}
        app_read = (lambda p, b=base: read_member(zip_path, members, b + p))
        framework = plan["framework"]
        report.update(kind="application", deploy_as="build", framework=framework,
                      framework_name=FRAMEWORKS[framework]["name"], root_dir=sub,
                      label=f"{FRAMEWORKS[framework]['name']} application")
        report["settings"] = _settings(framework, app_files, app_read)
        report["services"] = _services(app_files, app_read)
        checks.append({"name": "Project type", "status": "pass", "detail": report["label"]})
        checks.append({"name": "Application root", "status": "pass", "detail": (sub + "/") if sub else "top of the archive"})
        unusable = projectscan.compose_problem(set(rel), read) if framework != "compose" else ""
        if unusable:
            report["warnings"].append(f"docker-compose.yml is not used: {unusable} Codeskys deploys the application "
                                      f"it builds{' in ' + sub + '/' if sub else ''} on its own.")
        verdict = projectscan.classify(app_files, app_read)
        if verdict["category"] == "configure":
            report["warnings"].append(verdict["detail"])
            checks.append({"name": "Entry point", "status": "warn", "detail": verdict["detail"]})
        else:
            checks.append({"name": "Entry point", "status": "pass", "detail": report["settings"]["start"] or verdict["detail"]})
        # A page folder inside the chosen app (FastAPI's static/) is part of it, not another app.
        report["candidates"] = [c for c in _candidates(rel, zip_path, members, root) if not (
            c["framework"] == "static" and c["root"] != sub and (not sub or c["root"].startswith(sub + "/")))]
        if len([c for c in report["candidates"] if c["deployable"]]) > 1 and not (root_dir or "").strip("/"):
            report["warnings"].append("Several applications were found in this upload. Codeskys picked "
                                      f"{sub + '/' if sub else 'the top folder'}; choose another application root "
                                      "below if that is not the one to deploy.")
        report["summary"] = f"Ready to deploy: {report['label']}" + (f" in {sub}/" if sub else "") + "."
        report["options"] = ["deploy"]
        return done(True)

    # 2. A finished website, published as it is.
    site = uploads.site_root_of(rel)
    if site is not None:
        report.update(kind="static", deploy_as="static", framework="static", framework_name="Static website",
                      label="Static website", root_dir=site)
        report["settings"] = {"install": "", "build": "", "start": "", "output": site or ".", "port": None,
                              "runtime": "Codeskys static hosting"}
        checks.append({"name": "Project type", "status": "pass", "detail": "static website (HTML, CSS, JavaScript)"})
        checks.append({"name": "Entry point", "status": "pass", "detail": f"{site + '/' if site else ''}index.html"})
        report["summary"] = "Ready to publish: static website" + (f" from {site}/" if site else "") + "."
        report["options"] = ["deploy"]
        return done(True)

    # 3. Nothing to run: say exactly what is there and what is missing.
    app = projectscan.detect(set(rel), read)[0]
    unsupported = projectscan.unsupported_reason(set(rel), read)
    has = lambda k: bool(kinds.get(k))
    if app not in (None, "docs", "static") and not builds:
        report.update(kind="application", label="Application source code",
                      summary="This upload is application source code. Building applications from uploads is not "
                              "enabled on this server; deploy it from its Git repository, or upload its built site.")
        report["problems"].append(_problem("unsupported", report["summary"]))
    elif unsupported:
        report.update(kind="unsupported", label="Unsupported runtime", summary=unsupported)
        report["problems"].append(_problem("unsupported", unsupported))
    elif has("code") and not has("notebook") and _job(report, rel, read, checks):
        return done(True)
    elif has("code") and not has("notebook"):
        report.update(kind="scripts", label="Source code without a web application",
                      summary=projectscan.refusal(set(rel), read))
        report["missing"] = ("No web entry point was found. Codeskys looks for " + APP_MARKERS + ". Scripts that only "
                             "run once (training, data processing) cannot be served as a website.")
        report["problems"].append(_problem("source", report["summary"]))
    elif has("notebook"):
        report.update(kind="notebooks", label="Jupyter notebooks",
                      summary=f"This upload contains {projectscan.describe_non_web(set(rel))}, but no web application.")
        report["missing"] = ("Notebooks are not an application. To deploy an app, add one (for example a Streamlit or "
                             "Gradio app.py with requirements.txt). The notebooks can be published as documentation "
                             "with their saved outputs (nothing is executed).")
        report["problems"].append(_problem("source", report["summary"]))
    elif has("data") and not has("code"):
        report.update(kind="dataset", label="Dataset files only",
                      summary=f"This upload contains only data and documents ({projectscan.describe_non_web(set(rel))}); "
                              "there is no application to run.")
        report["missing"] = ("Add the application that uses this data (" + APP_MARKERS + ") and upload them together, "
                             "or publish the data as a dataset site: tables and documents shown as web pages, "
                             "nothing is executed.")
        report["problems"].append(_problem("source", report["summary"]))
    elif has("document"):
        docs = kinds["document"]
        report.update(kind="documentation", label="Documentation only",
                      summary=f"This upload contains documentation only ({len(docs)} document"
                              f"{'s' if len(docs) != 1 else ''}), so there is no application to deploy.")
        report["missing"] = ("No executable application source files were found: no " + APP_MARKERS + ". A project "
                             "specification describes an application; it is not the application. Upload the "
                             "project's source code, or publish these documents as a documentation site.")
        report["problems"].append(_problem("source", report["summary"]))
    else:
        report.update(kind="empty", label="Nothing to deploy", summary=projectscan.refusal(set(rel), read))
        report["missing"] = "Codeskys looks for " + APP_MARKERS + "."
        report["problems"].append(_problem("source", report["summary"]))
    checks.append({"name": "Project type", "status": "fail", "detail": report["label"]})
    checks.append({"name": "Application entry point", "status": "fail", "detail": "none found"})
    report["candidates"] = _candidates(rel, zip_path, members, root)
    report["options"] = ["replace"]
    from .docsite import LINKED, RENDERED
    if report["kind"] in ("documentation", "notebooks", "dataset") and any(
            p.lower().endswith(RENDERED + LINKED) for p in rel if file_kind(p) in ("document", "notebook", "data")):
        report["options"].append("docs")
    return done()


def read_member(zip_path: Path, members: dict, name: str):
    info = members.get(name)
    from .uploads import MAX_MANIFEST_BYTES
    if info is None or info.file_size > MAX_MANIFEST_BYTES:
        return None
    try:
        with zipfile.ZipFile(zip_path) as zf:
            return zf.read(info).decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, OSError, KeyError):
        return None


def _candidates(rel: dict, zip_path: Path, members: dict, root: str) -> list:
    """Every folder that looks like an application (for the application-root selector)."""
    from . import analyzer
    try:
        wanted = set(analyzer.wanted_files(set(rel)))
        result = analyzer.analyze({p: (read_member(zip_path, members, root + p) if p in wanted else None) for p in rel})
    except Exception:
        return []
    return [{"root": a["root"], "framework": a.get("framework") or a.get("detected"), "label": a.get("label") or "",
             "deployable": bool(a.get("deploy_path")), "reason": a.get("reason") or ""}
            for a in result["apps"][:12]]


def docs_files(zip_path: Path, cfg) -> dict:
    """``{path: bytes}`` of the documents and images a documentation site is made from."""
    from .docsite import LINKED, MAX_TOTAL_BYTES, RENDERED
    from . import uploads
    out, total = {}, 0
    with zipfile.ZipFile(zip_path) as zf:
        kept = uploads.check_members(zf.infolist(), max_bytes=int(cfg["MAX_UPLOAD_MB"]) * 1024 * 1024,
                                     max_files=int(cfg["MAX_UPLOAD_FILES"]))
        names = ["/".join(parts) for parts, _ in kept]
        root = uploads._source_root(names)
        for parts, info in kept:
            path = "/".join(parts)[len(root):]
            if not path.lower().endswith(RENDERED + LINKED) or total + info.file_size > MAX_TOTAL_BYTES:
                continue
            total += info.file_size
            out[path] = zf.read(info)
    return out
