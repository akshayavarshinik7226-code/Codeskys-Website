"""Static hosting for uploaded sites (ZIP or drag-and-drop), served by Codeskys itself.

A static site needs no container: the archive is extracted safely (``archive``),
published as an immutable, versioned artifact directory and served from disk.

Layout under ``ARTIFACT_DIR``::

    <project_id>/<deployment_id>/          # one immutable version per deployment
        site/...                           # the files that are served
        site/... .gz                       # precompressed copies of text assets
        manifest.json                      # path -> {etag, size, type, gz}
        rules.json                         # parsed _redirects / _headers

Publishing writes ``<deployment_id>.tmp`` and renames it into place, so a reader
never sees a half-written version. Rollback and promote just repoint
``projects.current_deployment_id`` — instant, nothing is rebuilt. The last
``ARTIFACT_RETENTION`` ready versions are kept; older ones are deleted.

Security: uploaded HTML/JS is untrusted. On the Codeskys origin (``/sites/<slug>/``)
every response carries ``Content-Security-Policy: sandbox`` *without*
``allow-same-origin``, so student scripts run in an opaque origin and cannot use
the visitor's Codeskys session. On a separate ``STATIC_SITES_DOMAIN`` the site
runs normally on its own subdomain.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import mimetypes
import os
import re
import shutil
from email.utils import formatdate

from flask import Blueprint, Response, current_app, jsonify, request

from . import analyzer, archive
from .auth import current_user, login_required
from .db import audit, get_db, utcnow
from .jobs import handler
from .ratelimit import rate_limit

bp = Blueprint("statichost", __name__)

STATIC = "static"
COMPRESSIBLE = {"text/html", "text/css", "text/plain", "text/xml", "application/javascript", "text/javascript",
                "application/json", "image/svg+xml", "application/xml", "application/manifest+json",
                "application/wasm"}
HASHED = re.compile(r"[.-][0-9A-Za-z_-]{8,}\.(?:js|mjs|css|woff2?|png|jpe?g|gif|svg|webp|avif)$")
BUILD_OUTPUTS = ("dist", "build", "out", "public", "_site", "site", "www")
MAX_RULES = 500
SANDBOX = ("sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox "
           "allow-modals allow-downloads")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")
mimetypes.add_type("application/manifest+json", ".webmanifest")


class PublishError(ValueError):
    """Safe to show to the uploader."""


# ---------------------------------------------------------------- rules (_redirects / _headers)

def parse_redirects(text: str) -> list:
    """Netlify ``_redirects``: ``/from /to [status][!]``. Splat ``*`` and ``:placeholders``."""
    rules = []
    for raw in (text or "").splitlines()[:MAX_RULES]:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2 or not parts[0].startswith("/"):
            continue
        src, dst = parts[0], parts[1]
        status, force = 301, False
        if len(parts) >= 3:
            m = re.match(r"^(\d{3})(!?)$", parts[2])
            if m:
                status, force = int(m.group(1)), bool(m.group(2))
        if status not in (200, 301, 302, 303, 307, 308, 404, 410):
            continue
        if status in (200, 404) and not dst.startswith("/"):
            continue                       # rewrites must stay inside the site (no proxying)
        if not (dst.startswith("/") or re.match(r"^https?://[^\s]+$", dst)):
            continue
        rules.append({"from": src, "to": dst, "status": status, "force": force})
    return rules


def parse_headers(text: str) -> list:
    """Netlify ``_headers``: a path line, then indented ``Name: value`` lines."""
    rules, current = [], None
    allowed = re.compile(r"^[A-Za-z0-9-]{1,64}$")
    blocked = {"set-cookie", "content-length", "transfer-encoding", "content-encoding", "content-security-policy"}
    for raw in (text or "").splitlines()[: MAX_RULES * 4]:
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        if not raw[0].isspace():
            current = {"for": raw.strip(), "headers": {}}
            if current["for"].startswith("/") and len(rules) < MAX_RULES:
                rules.append(current)
            else:
                current = None
            continue
        if current is not None and ":" in raw:
            name, value = raw.strip().split(":", 1)
            name, value = name.strip(), value.strip()
            if allowed.match(name) and name.lower() not in blocked and len(value) <= 1000 \
                    and "\r" not in value and "\n" not in value:
                current["headers"][name] = value
    return rules


def _pattern(src: str):
    """Compile a rule path into a regex with named groups; '*' becomes 'splat'."""
    out, names = "", []
    for token in re.split(r"(\*|:[A-Za-z_][A-Za-z0-9_]*)", src):
        if token == "*":
            out += "(?P<splat>.*)"
        elif token.startswith(":") and len(token) > 1:
            name = token[1:]
            if name in names:
                return None
            names.append(name)
            out += f"(?P<{name}>[^/]+)"
        else:
            out += re.escape(token)
    try:
        return re.compile("^" + out + "/?$")
    except re.error:
        return None


def match_rule(rules: list, path: str):
    for rule in rules:
        rx = _pattern(rule["from"])
        m = rx.match(path) if rx else None
        if m:
            dst = rule["to"]
            for key, val in m.groupdict().items():
                dst = dst.replace(":" + key, val or "")
            return rule, dst
    return None, None


def headers_for(rules: list, path: str) -> dict:
    out = {}
    for rule in rules:
        rx = _pattern(rule["for"])
        if rx and rx.match(path):
            out.update(rule["headers"])
    return out


# ---------------------------------------------------------------- publishing

def _dirs(app_config, project_id):
    return os.path.join(app_config["ARTIFACT_DIR"], str(int(project_id)))


def upload_path(app_config, digest: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", digest or ""):
        raise PublishError("Invalid upload reference.")
    return os.path.join(app_config["UPLOAD_DIR"], digest + ".zip")


def artifact_dir(app_config, project_id, dep_id) -> str:
    return os.path.join(_dirs(app_config, project_id), str(int(dep_id)))


def choose_publish_dir(files: list, read=None) -> str:
    """The folder that holds the site: root if it has index.html, else a single build output."""
    names = set(files)
    if "index.html" in names:
        return ""
    for d in BUILD_OUTPUTS:
        if f"{d}/index.html" in names:
            return d
    tops = {f.split("/", 1)[0] for f in files if "/" in f and f.endswith("/index.html") and f.count("/") == 1}
    if len(tops) == 1:
        return tops.pop()
    raise PublishError(_no_index_message(files, read))


def _no_index_message(files: list, read=None) -> str:
    wanted = set(analyzer.wanted_files(set(files))) if read else set()
    analysis = analyzer.analyze({f: (read(f) if f in wanted else None) for f in files})
    app = analysis["primary"] or (analysis["apps"][0] if analysis["apps"] else None)
    if app and not app.get("static", False) and app["detected"] != "static":
        return (f"This ZIP looks like {app['label']} source code. Uploads publish ready-made static files "
                "(with an index.html). Build the site first and upload the output folder, or deploy the "
                "project from GitHub, GitLab or Bitbucket so Codeskys builds it.")
    if app and app.get("build"):
        return ("This ZIP contains source code that needs a build step. Run the build locally and upload the "
                f"output folder (usually {app.get('output_dir') or 'dist'}), or deploy from Git.")
    return "No index.html was found in the archive. A static site needs an index.html at its top level."


def publish(app_config, project_id: int, dep_id: int, digest: str) -> dict:
    """Extract an uploaded archive into a new immutable version. Returns a summary."""
    base = _dirs(app_config, project_id)
    final = artifact_dir(app_config, project_id, dep_id)
    tmp = final + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(base, exist_ok=True)
    raw = os.path.join(tmp, "raw")
    limits = archive.Limits(max_total_bytes=app_config.get("UPLOAD_MAX_MB", 50) * 4 * 1024 * 1024)
    try:
        files = archive.extract(upload_path(app_config, digest), raw, limits)
        def read(rel):
            try:
                with open(os.path.join(raw, *rel.split("/")), encoding="utf-8", errors="replace") as fh:
                    return fh.read(256 * 1024)
            except OSError:
                return None
        sub = choose_publish_dir(files, read)
        site = os.path.join(tmp, "site")
        src = os.path.join(raw, *sub.split("/")) if sub else raw
        os.replace(src, site)
        shutil.rmtree(raw, ignore_errors=True)
        rules = {"redirects": [], "headers": []}
        for name, parser, key in (("_redirects", parse_redirects, "redirects"), ("_headers", parse_headers, "headers")):
            path = os.path.join(site, name)
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    rules[key] = parser(fh.read(200_000))
                os.remove(path)
        manifest, total, gz_count = {}, 0, 0
        for dirpath, _dirs_, names in os.walk(site):
            for name in names:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, site).replace(os.sep, "/")
                with open(full, "rb") as fh:
                    data = fh.read()
                ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                entry = {"etag": hashlib.sha256(data).hexdigest()[:32], "size": len(data), "type": ctype, "gz": False}
                if ctype in COMPRESSIBLE and len(data) >= 1024:
                    packed = gzip.compress(data, compresslevel=9, mtime=0)
                    if len(packed) < len(data) * 0.9:
                        with open(full + ".gz", "wb") as out:
                            out.write(packed)
                        entry["gz"] = True
                        gz_count += 1
                manifest[rel] = entry
                total += len(data)
        with open(os.path.join(tmp, "manifest.json"), "w") as fh:
            json.dump(manifest, fh)
        with open(os.path.join(tmp, "rules.json"), "w") as fh:
            json.dump(rules, fh)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
    except archive.ArchiveError as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        raise PublishError(str(exc)) from None
    except PublishError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return {"files": len(manifest), "bytes": total, "compressed": gz_count, "publish_dir": sub or ".",
            "redirects": len(rules["redirects"]), "header_rules": len(rules["headers"]),
            "has_404": "404.html" in manifest}


def prune(conn, app_config, project) -> int:
    """Delete versions beyond the retention window; never the live one or an in-flight one."""
    keep = max(1, int(app_config.get("ARTIFACT_RETENTION", 5)))
    rows = conn.execute("SELECT id, status FROM deployments WHERE project_id = ? AND provider = ? ORDER BY id DESC",
                        (project["id"], STATIC)).fetchall()
    ready = [r["id"] for r in rows if r["status"] == "ready"]
    keep_ids = set(ready[:keep]) | {project["current_deployment_id"]} | \
        {r["id"] for r in rows if r["status"] in ("queued", "building")}
    removed = 0
    base = _dirs(app_config, project["id"])
    if not os.path.isdir(base):
        return 0
    for name in os.listdir(base):
        stem = name.removesuffix(".tmp")
        if stem.isdigit() and int(stem) not in keep_ids:
            shutil.rmtree(os.path.join(base, name), ignore_errors=True)
            removed += 1
    # Uploads no remaining deployment refers to.
    live_digests = {r["artifact_digest"] for r in conn.execute(
        "SELECT artifact_digest FROM deployments WHERE provider = ? AND artifact_digest != '' "
        "AND status IN ('queued','building','ready')", (STATIC,)).fetchall()}
    for d in {r["artifact_digest"] for r in conn.execute(
            "SELECT artifact_digest FROM deployments WHERE project_id = ? AND artifact_digest != ''",
            (project["id"],)).fetchall()} - live_digests:
        try:
            os.remove(upload_path(app_config, d))
        except (OSError, PublishError):
            pass
    return removed


def remove_project(app_config, project_id: int):
    shutil.rmtree(_dirs(app_config, project_id), ignore_errors=True)


def run_static(conn, app_config, dep, project, beat):
    """Engine entry point for provider 'static' (called from engine.run_deployment)."""
    from .engine import _finish, _log, _set
    dep_id = dep["id"]
    _set(conn, dep_id, stage="unpacking")
    _log(conn, dep_id, "Static upload: extracting the archive safely (no code is executed)", stage="unpacking")
    beat()
    try:
        summary = publish(app_config, project["id"], dep_id, dep["artifact_digest"])
    except PublishError as exc:
        _log(conn, dep_id, str(exc), "error", "error")
        _finish(conn, dep, project, "failed", error=str(exc))
        return
    _set(conn, dep_id, stage="deploying")
    where = "the top-level folder" if summary["publish_dir"] == "." else f"\"{summary['publish_dir']}\""
    _log(conn, dep_id, f"Published {summary['files']} file(s) ({summary['bytes'] / 1024:.1f} KB) from {where}; "
                       f"{summary['compressed']} precompressed with gzip",
         stage="deploying")
    if summary["redirects"] or summary["header_rules"]:
        _log(conn, dep_id, f"Applied {summary['redirects']} redirect rule(s) and {summary['header_rules']} "
                           "header rule(s)", stage="deploying")
    if summary["has_404"]:
        _log(conn, dep_id, "Custom 404.html will be served for missing pages", stage="deploying")
    url = f"/sites/{project['slug']}/" if dep["target"] == "production" else \
        f"/sites/{project['slug']}/?deploy={dep_id}"
    _log(conn, dep_id, f"Live → {url} (expires in {project['ttl_hours'] or 24}h)", "success", "ready")
    _finish(conn, dep, project, "ready", url=url)
    removed = prune(conn, app_config, conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone())
    if removed:
        _log(conn, dep_id, f"Removed {removed} old version(s) beyond the retention window", stage="ready")


# ---------------------------------------------------------------- serving

def _load(app_config, project_id, dep_id):
    root = artifact_dir(app_config, project_id, dep_id)
    try:
        with open(os.path.join(root, "manifest.json")) as fh:
            manifest = json.load(fh)
        with open(os.path.join(root, "rules.json")) as fh:
            rules = json.load(fh)
    except (OSError, ValueError):
        return None, None, None
    return root, manifest, rules


def _cache_control(rel: str, ctype: str) -> str:
    if ctype == "text/html":
        return "public, max-age=0, must-revalidate"
    if HASHED.search(rel) or rel.startswith(("assets/", "_next/static/", "static/")):
        return "public, max-age=31536000, immutable"
    return "public, max-age=3600"


def _file_response(root, manifest, rel, status=200, extra=None, sandbox=True):
    entry = manifest[rel]
    etag = f'"{entry["etag"]}"'
    use_gz = entry["gz"] and "gzip" in (request.headers.get("Accept-Encoding") or "")
    headers = {"ETag": etag, "Cache-Control": _cache_control(rel, entry["type"]), "Vary": "Accept-Encoding",
               "X-Content-Type-Options": "nosniff", "Last-Modified": formatdate(usegmt=True)}
    headers.update(extra or {})
    if sandbox:
        headers["Content-Security-Policy"] = SANDBOX
    if status == 200 and etag in [t.strip() for t in (request.headers.get("If-None-Match") or "").split(",")]:
        return Response(status=304, headers=headers)
    path = os.path.join(root, "site", *rel.split("/")) + (".gz" if use_gz else "")
    with open(path, "rb") as fh:
        body = fh.read()
    if use_gz:
        headers["Content-Encoding"] = "gzip"
    ctype = entry["type"] + ("; charset=utf-8" if entry["type"].startswith("text/")
                             or entry["type"] in ("application/javascript", "application/json") else "")
    if request.method == "HEAD":
        body = b""
    return Response(body, status=status, headers=headers, content_type=ctype)


def _resolve(manifest, path):
    rel = path.lstrip("/")
    candidates = [rel] if rel and not rel.endswith("/") else []
    candidates += [(rel.rstrip("/") + "/index.html").lstrip("/"), rel.rstrip("/") + ".html"]
    for c in candidates:
        if c in manifest:
            return c
    return None


def serve(app_config, project, dep, path: str, sandbox=True):
    """Serve one request for a published static deployment."""
    root, manifest, rules = _load(app_config, project["id"], dep["id"])
    if root is None:
        return Response("This version is no longer available. Redeploy the project.", status=410,
                        content_type="text/plain; charset=utf-8")
    path = "/" + path.lstrip("/")
    if "\x00" in path or "/../" in path + "/" or "\\" in path:
        return Response("Bad request", status=400)
    extra = headers_for(rules["headers"], path)
    found = _resolve(manifest, path)
    rule, dst = match_rule(rules["redirects"], path)
    if rule and (rule["force"] or found is None):
        if rule["status"] in (301, 302, 303, 307, 308):
            if dst.startswith("/"):
                dst = request.script_root + _prefix() + dst
            r = Response(status=rule["status"], headers={"Location": dst, **extra})
            if sandbox:
                r.headers["Content-Security-Policy"] = SANDBOX
            return r
        if rule["status"] == 410:
            return Response("Gone", status=410)
        target = _resolve(manifest, dst.split("?", 1)[0])
        if target:
            return _file_response(root, manifest, target, status=rule["status"], extra=extra, sandbox=sandbox)
    if found:
        return _file_response(root, manifest, found, extra=extra, sandbox=sandbox)
    if "404.html" in manifest:
        return _file_response(root, manifest, "404.html", status=404, extra=extra, sandbox=sandbox)
    last = path.rsplit("/", 1)[-1]
    if project["spa_fallback"] and "." not in last and "index.html" in manifest:
        return _file_response(root, manifest, "index.html", extra=extra, sandbox=sandbox)
    return Response("Not found", status=404, content_type="text/plain; charset=utf-8")


def _prefix():
    from flask import g
    return g.get("static_prefix", "")


# ---------------------------------------------------------------- API

def err(message, code=400):
    return jsonify(error=message), code


def _save_upload():
    """Stream the uploaded file to disk under its sha256. Returns (digest, size) or an error response."""
    cfg = current_app.config
    limit = int(cfg.get("UPLOAD_MAX_MB", 50)) * 1024 * 1024
    if request.content_length and request.content_length > limit + 64 * 1024:
        return None, err(f"The upload is larger than {cfg.get('UPLOAD_MAX_MB', 50)} MB.", 413)
    f = request.files.get("file")
    if f is None or not f.filename:
        return None, err("Choose a .zip file to upload.")
    if not f.filename.lower().endswith(".zip"):
        return None, err("Upload a .zip archive of your site.")
    os.makedirs(cfg["UPLOAD_DIR"], exist_ok=True)
    h, size = hashlib.sha256(), 0
    tmp = os.path.join(cfg["UPLOAD_DIR"], f".incoming-{os.getpid()}-{os.urandom(6).hex()}")
    try:
        with open(tmp, "wb") as out:
            while True:
                chunk = f.stream.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise OverflowError
                h.update(chunk)
                out.write(chunk)
        digest = h.hexdigest()
        try:
            archive.inspect(tmp, archive.Limits(max_total_bytes=limit * 4))
        except archive.ArchiveError as exc:
            os.remove(tmp)
            return None, err(str(exc), 422)
        os.replace(tmp, upload_path(cfg, digest))
        return (digest, size), None
    except OverflowError:
        os.remove(tmp)
        return None, err(f"The upload is larger than {cfg.get('UPLOAD_MAX_MB', 50)} MB.", 413)


def _deploy_upload(db, project, digest, user):
    from .projects import trigger_deployment
    dep_id = trigger_deployment(db, project, trigger="upload", user_id=user["id"], commit_sha=digest[:40],
                                commit_message="ZIP upload", artifact_digest=digest)
    return dep_id


@bp.post("/api/projects/upload")
@login_required
def create_from_upload():
    """Create a new project from a ZIP (multipart field ``file``; optional ``name``)."""
    from .projects import MAX_TTL_HOURS, PLAN_LIMITS, _project_public, _system_domain, _unique_slug, slugify
    import secrets
    user, db = current_user(), get_db()
    if rate_limit(db, f"upload:{user['id']}", 10, 600):
        return err("Too many uploads. Wait a few minutes and try again.", 429)
    limit = PLAN_LIMITS.get(user["plan"], PLAN_LIMITS["hobby"])["projects"]
    if user["role"] != "admin":
        count = db.execute("SELECT COUNT(*) AS n FROM projects WHERE owner_id = ?", (user["id"],)).fetchone()["n"]
        if count >= limit:
            return err(f"Your {user['plan'].title()} plan allows {limit} projects. Delete one or upgrade.", 402)
    saved, problem = _save_upload()
    if problem:
        return problem
    digest, _size = saved
    upload_name = os.path.splitext(os.path.basename(request.files["file"].filename))[0]
    name = (request.form.get("name") or upload_name or "site").strip()[:64]
    slug = _unique_slug(db, slugify(name))
    now = utcnow()
    from .db import get_setting
    ttl = int(get_setting(db, "default_ttl_hours", "") or current_app.config.get("DEFAULT_TTL_HOURS", 24))
    ttl = max(1, min(ttl, MAX_TTL_HOURS))
    cur = db.execute(
        "INSERT INTO projects (owner_id, name, slug, description, repo_url, repo_full_name, branch, framework, "
        "hook_token, created_at, updated_at, git_provider, webhook_secret, ttl_hours, limits_memory, limits_cpus, "
        "source, provider) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (user["id"], name, slug, "Uploaded static site", f"upload://{slug}", "", "upload", "static",
         secrets.token_urlsafe(24), now, now, "upload", secrets.token_urlsafe(32), ttl,
         current_app.config.get("BUILD_MEMORY", "512M"), current_app.config.get("BUILD_CPUS", "0.5"),
         "upload", STATIC))
    pid = cur.lastrowid
    db.execute("INSERT INTO domains (project_id, hostname, is_primary, is_system, status, verify_token, created_at, "
               "verified_at) VALUES (?,?,?,?,?,?,?,?)",
               (pid, f"{slug}.{_system_domain(db)}", 1, 1, "active", secrets.token_hex(8), now, now))
    db.commit()
    audit("project.created", actor_id=user["id"], target=slug, ip=request.remote_addr, project_id=pid,
          detail="source=upload")
    project = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    dep_id = _deploy_upload(db, project, digest, user)
    project = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return jsonify(project=_project_public(project, db, full=True), deployment_id=dep_id), 201


@bp.post("/api/projects/<slug>/upload")
@login_required
def upload_new_version(slug):
    """Publish a new version of an uploaded site."""
    from .projects import _load_project
    user, db = current_user(), get_db()
    project = _load_project(slug)
    if project is None:
        return err("Project not found.", 404)
    if project["source"] != "upload":
        return err("This project deploys from Git. Push a commit or press Deploy instead.", 409)
    if rate_limit(db, f"upload:{user['id']}", 10, 600):
        return err("Too many uploads. Wait a few minutes and try again.", 429)
    saved, problem = _save_upload()
    if problem:
        return problem
    from .gitinfo import GitError
    try:
        dep_id = _deploy_upload(db, project, saved[0], user)
    except GitError as exc:
        return err(str(exc), 409)
    return jsonify(deployment_id=dep_id), 201


@bp.post("/api/upload/inspect")
@login_required
def inspect_upload():
    """Check a ZIP before deploying: safety, file count and what would be published. Nothing is kept."""
    cfg = current_app.config
    limit = int(cfg.get("UPLOAD_MAX_MB", 50)) * 1024 * 1024
    saved, problem = _save_upload()
    if problem:
        return problem
    digest, size = saved
    path = upload_path(cfg, digest)
    try:
        entries = archive.inspect(path, archive.Limits(max_total_bytes=limit * 4))
        names = [n for _, n in entries]
        prefix = archive.common_prefix(names)
        rel = [n[len(prefix):] for n in names]
        analysis = analyzer.analyze({n: None for n in rel})
        try:
            publish_dir, problem_text = choose_publish_dir(rel) or ".", ""
        except PublishError as exc:
            publish_dir, problem_text = None, str(exc)
    finally:
        db = get_db()
        in_use = db.execute("SELECT 1 FROM deployments WHERE artifact_digest = ? LIMIT 1", (digest,)).fetchone()
        if not in_use:
            try:
                os.remove(path)
            except OSError:
                pass
    return jsonify(upload={"bytes": size, "files": len(rel), "publish_dir": publish_dir, "problem": problem_text,
                           "has_redirects": "_redirects" in rel or f"{publish_dir}/_redirects" in rel,
                           "analysis": {"apps": analysis["apps"][:5], "warnings": analysis["warnings"]}})
