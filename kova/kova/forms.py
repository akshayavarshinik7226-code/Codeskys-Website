"""Project-scoped form endpoints and submission inbox.

Forms may have ``file`` fields: uploads are checked against an extension allow-list and per-file
(``max_mb``, at most 10) and per-project (500 MB) caps, stored outside every site under a random name,
and only downloadable by people with access to the project, always as an attachment. A submission can
notify chosen people with access to the project by email (never arbitrary addresses, so a public form
cannot relay mail) and fires the ``form.submitted`` event for outgoing webhooks and functions.
"""
import hashlib
import hmac
import json
import logging
import mimetypes
import re
import secrets
from pathlib import Path
from types import SimpleNamespace

from flask import Blueprint, current_app, jsonify, request, send_file

from .auth import current_user, login_required
from .db import audit, get_db, utcnow
from .jobs import enqueue, handler
from .ratelimit import rate_limit

bp = Blueprint("forms", __name__, url_prefix="/api")
FIELD_KEY = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
FIELD_TYPES = {"text", "email", "textarea", "number", "url", "checkbox", "file"}
FILE_TYPES = {"pdf", "png", "jpg", "jpeg", "gif", "webp", "txt", "csv", "md", "doc", "docx", "xls", "xlsx", "ppt",
              "pptx", "odt", "ods", "zip"}
SAFE_NAME = re.compile(r"[^\w.\- ]+")
MAX_FILE_MB = 10
PROJECT_FILES_BYTES = 500 * 1024 * 1024
MAX_NOTIFY = 5
NOTIFY_PER_HOUR = 30


def _err(message, code=400):
    return jsonify(error=message), code


def _project(slug):
    from .projects import _load_project
    return _load_project(slug)


def _form_public(row):
    return {
        "id": row["id"], "name": row["name"], "slug": row["slug"],
        "public_key": row["public_key"], "fields": json.loads(row["fields_json"]),
        "success_message": row["success_message"], "is_active": bool(row["is_active"]),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "endpoint": f"/api/public/forms/{row['public_key']}",
        "notify_emails": [e for e in row["notify_emails"].split(",") if e],
        "submissions": get_db().execute("SELECT COUNT(*) AS n FROM form_submissions WHERE form_id = ?",
                                         (row["id"],)).fetchone()["n"],
    }


def _clean_fields(fields):
    if not isinstance(fields, list) or not fields or len(fields) > 30:
        raise ValueError("Add between 1 and 30 form fields.")
    out, seen = [], set()
    for item in fields:
        if not isinstance(item, dict):
            raise ValueError("Each field must be an object.")
        key = str(item.get("name", "")).strip()
        label = str(item.get("label", key)).strip()[:80]
        kind = str(item.get("type", "text")).strip().lower()
        if not FIELD_KEY.fullmatch(key) or key in seen:
            raise ValueError("Field names must be unique and use letters, numbers, underscores or hyphens.")
        if kind not in FIELD_TYPES:
            raise ValueError(f"Unsupported field type: {kind}.")
        if not label:
            raise ValueError("Every field needs a label.")
        seen.add(key)
        field = {"name": key, "label": label, "type": kind, "required": bool(item.get("required", False)),
                 "max_length": max(1, min(4000, int(item.get("max_length", 1000) or 1000)))}
        if kind == "file":
            accept = [str(x).lower().lstrip(".") for x in (item.get("accept") or sorted(FILE_TYPES))]
            if not accept or any(x not in FILE_TYPES for x in accept):
                raise ValueError("File fields accept: " + ", ".join(sorted(FILE_TYPES)) + ".")
            field.update(accept=sorted(set(accept)), max_mb=max(1, min(MAX_FILE_MB, int(item.get("max_mb", 5) or 5))))
        out.append(field)
    if sum(f["type"] == "file" for f in out) > 5:
        raise ValueError("A form can have at most 5 file fields.")
    return out


def _clean_notify(project, value):
    """Email addresses to notify: only people with access to the project."""
    raw = value if isinstance(value, list) else str(value or "").split(",")
    emails = [str(e).strip().lower() for e in raw if str(e).strip()]
    if len(emails) > MAX_NOTIFY:
        raise ValueError(f"Notify at most {MAX_NOTIFY} people.")
    allowed = {r["email"].lower() for r in get_db().execute(
        "SELECT email FROM users WHERE id = ? OR id IN (SELECT user_id FROM project_members WHERE project_id = ?) "
        "OR id IN (SELECT user_id FROM team_members WHERE team_id = ?)",
        (project["owner_id"], project["id"], project["team_id"] or -1))}
    bad = [e for e in emails if e not in allowed]
    if bad:
        raise ValueError("Notifications can only go to people who have access to this project: " + ", ".join(bad))
    return ",".join(dict.fromkeys(emails))


def _files_dir(project_id) -> Path:
    return Path(current_app.config["INSTANCE_DIR"]) / "form-files" / str(int(project_id))


def _remove_files(rows):
    for r in rows:
        try:
            (_files_dir(r["project_id"]) / r["stored_name"]).unlink()
        except OSError:
            pass


@bp.get("/projects/<slug>/forms")
@login_required
def list_forms(slug):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    rows = get_db().execute("SELECT * FROM project_forms WHERE project_id = ? ORDER BY id DESC",
                            (project["id"],)).fetchall()
    return jsonify(forms=[_form_public(r) for r in rows])


@bp.post("/projects/<slug>/forms")
@login_required
def create_form(slug):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()[:100]
    if not name:
        return _err("Enter a form name.")
    try:
        fields = _clean_fields(data.get("fields"))
    except (ValueError, TypeError) as exc:
        return _err(str(exc))
    base = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:50] or "form"
    db = get_db()
    slug_part, count = base, 2
    while db.execute("SELECT 1 FROM project_forms WHERE project_id = ? AND slug = ?",
                     (project["id"], slug_part)).fetchone():
        slug_part = f"{base}-{count}"; count += 1
    try:
        notify = _clean_notify(project, data.get("notify_emails"))
    except ValueError as exc:
        return _err(str(exc))
    now = utcnow()
    cur = db.execute("INSERT INTO project_forms (project_id, name, slug, public_key, fields_json, success_message, "
                      "created_at, updated_at, notify_emails) VALUES (?,?,?,?,?,?,?,?,?)",
                      (project["id"], name, slug_part, secrets.token_urlsafe(32), json.dumps(fields),
                       str(data.get("success_message") or "Thanks — your response has been received.")[:240], now, now,
                       notify))
    db.commit()
    audit("form.created", actor_id=current_user()["id"], target=name, project_id=project["id"])
    row = db.execute("SELECT * FROM project_forms WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(form=_form_public(row)), 201


@bp.patch("/projects/<slug>/forms/<int:form_id>")
@login_required
def update_form(slug, form_id):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    db = get_db()
    row = db.execute("SELECT * FROM project_forms WHERE id = ? AND project_id = ?",
                     (form_id, project["id"])).fetchone()
    if row is None:
        return _err("Form not found.", 404)
    data = request.get_json(silent=True) or {}
    fields = json.loads(row["fields_json"])
    if "fields" in data:
        try:
            fields = _clean_fields(data["fields"])
        except (ValueError, TypeError) as exc:
            return _err(str(exc))
    name = str(data.get("name", row["name"])).strip()[:100]
    message = str(data.get("success_message", row["success_message"]))[:240]
    active = 1 if data.get("is_active", bool(row["is_active"])) else 0
    if not name:
        return _err("Enter a form name.")
    try:
        notify = _clean_notify(project, data["notify_emails"]) if "notify_emails" in data else row["notify_emails"]
    except ValueError as exc:
        return _err(str(exc))
    db.execute("UPDATE project_forms SET name=?, fields_json=?, success_message=?, is_active=?, updated_at=?, "
               "notify_emails=? WHERE id=?", (name, json.dumps(fields), message, active, utcnow(), notify, form_id))
    db.commit()
    audit("form.updated", actor_id=current_user()["id"], target=name, project_id=project["id"])
    return jsonify(form=_form_public(db.execute("SELECT * FROM project_forms WHERE id = ?", (form_id,)).fetchone()))


@bp.delete("/projects/<slug>/forms/<int:form_id>")
@login_required
def delete_form(slug, form_id):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    db = get_db()
    row = db.execute("SELECT name FROM project_forms WHERE id = ? AND project_id = ?",
                     (form_id, project["id"])).fetchone()
    if row is None:
        return _err("Form not found.", 404)
    _remove_files(db.execute("SELECT project_id, stored_name FROM form_attachments WHERE form_id = ?", (form_id,)).fetchall())
    db.execute("DELETE FROM project_forms WHERE id = ?", (form_id,))
    db.commit()
    audit("form.deleted", actor_id=current_user()["id"], target=row["name"], project_id=project["id"])
    return jsonify(ok=True)


@bp.get("/projects/<slug>/forms/<int:form_id>/submissions")
@login_required
def form_submissions(slug, form_id):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    db = get_db()
    form = db.execute("SELECT id FROM project_forms WHERE id = ? AND project_id = ?",
                      (form_id, project["id"])).fetchone()
    if form is None:
        return _err("Form not found.", 404)
    rows = db.execute("SELECT * FROM form_submissions WHERE form_id = ? ORDER BY id DESC LIMIT 500",
                      (form_id,)).fetchall()
    files = {}
    for a in db.execute("SELECT id, submission_id, field, filename, size, mime FROM form_attachments WHERE form_id = ?",
                        (form_id,)):
        files.setdefault(a["submission_id"], []).append({
            "id": a["id"], "field": a["field"], "filename": a["filename"], "size": a["size"], "mime": a["mime"],
            "url": f"/api/projects/{project['slug']}/forms/{form_id}/files/{a['id']}"})
    return jsonify(submissions=[{"id": r["id"], "data": json.loads(r["payload_json"]),
                                 "created_at": r["created_at"], "user_agent": r["user_agent"],
                                 "files": files.get(r["id"], [])}
                                for r in rows], total=db.execute(
                                    "SELECT COUNT(*) AS n FROM form_submissions WHERE form_id = ?",
                                    (form_id,)).fetchone()["n"])


@bp.get("/projects/<slug>/forms/<int:form_id>/files/<int:file_id>")
@login_required
def download_file(slug, form_id, file_id):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    a = get_db().execute("SELECT * FROM form_attachments WHERE id = ? AND form_id = ? AND project_id = ?",
                         (file_id, form_id, project["id"])).fetchone()
    path = _files_dir(project["id"]) / a["stored_name"] if a else None
    if a is None or not path.is_file():
        return _err("File not found.", 404)
    resp = send_file(path, mimetype="application/octet-stream", as_attachment=True, download_name=a["filename"],
                     max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return resp


@bp.delete("/projects/<slug>/forms/<int:form_id>/submissions/<int:sub_id>")
@login_required
def delete_submission(slug, form_id, sub_id):
    project = _project(slug)
    if project is None:
        return _err("Project not found.", 404)
    db = get_db()
    row = db.execute("SELECT id FROM form_submissions WHERE id = ? AND form_id = ? AND project_id = ?",
                     (sub_id, form_id, project["id"])).fetchone()
    if row is None:
        return _err("Submission not found.", 404)
    _remove_files(db.execute("SELECT project_id, stored_name FROM form_attachments WHERE submission_id = ?",
                             (sub_id,)).fetchall())
    db.execute("DELETE FROM form_submissions WHERE id = ?", (sub_id,))
    db.commit()
    audit("form.submission_deleted", actor_id=current_user()["id"], target=str(sub_id), project_id=project["id"])
    return jsonify(ok=True)


def _size_limit(form) -> int:
    file_mb = sum(f.get("max_mb", 5) for f in json.loads(form["fields_json"]) if f["type"] == "file")
    return 32768 + file_mb * 1024 * 1024


def _read_upload(field, errors):
    """(safe file name, bytes) of an uploaded file field, or None (errors appended)."""
    f = request.files.get(field["name"])
    if f is None or not f.filename:
        if field["required"]:
            errors.append(f"{field['label']} is required.")
        return None
    name = SAFE_NAME.sub("_", Path(f.filename.replace("\\", "/")).name)[:120].strip() or "file"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    cap = field["max_mb"] * 1024 * 1024
    data = f.read(cap + 1)
    if ext not in field["accept"]:
        errors.append(f"{field['label']}: allowed file types are " + ", ".join(field["accept"]) + ".")
    elif len(data) > cap:
        errors.append(f"{field['label']} is larger than {field['max_mb']} MB.")
    elif not data:
        errors.append(f"{field['label']} is empty.")
    else:
        return name, data
    return None


@bp.post("/public/forms/<public_key>")
def submit_public_form(public_key):
    db = get_db()
    form = db.execute("SELECT * FROM project_forms WHERE public_key = ? AND is_active = 1",
                      (public_key,)).fetchone()
    if request.content_length and request.content_length > (_size_limit(form) if form else 32768):
        return _err("Submission is too large.", 413)
    if form is None:
        return _err("This form is unavailable.", 404)
    ip = request.remote_addr or "unknown"
    if rate_limit(db, f"public-form:{form['id']}:{ip}", limit=10, per_seconds=60):
        return _err("Too many submissions. Please try again shortly.", 429)
    incoming = request.get_json(silent=True)
    if incoming is None:
        incoming = request.form.to_dict(flat=True)
    if not isinstance(incoming, dict):
        return _err("Send form data as a JSON object or form fields.")
    # Optional honeypot field for basic bot mitigation.
    if incoming.get("_kova_website"):
        return jsonify(ok=True, message="Thanks.")
    fields = json.loads(form["fields_json"])
    cleaned = {}
    errors = []
    uploads = []
    for field in fields:
        key = field["name"]
        if field["type"] == "file":
            got = _read_upload(field, errors)
            cleaned[key] = got[0] if got else None
            if got:
                uploads.append((key, *got))
            continue
        value = incoming.get(key)
        if field["type"] == "checkbox":
            value = bool(value) if value is not None else False
            if field["required"] and not value:
                errors.append(f"{field['label']} is required.")
            cleaned[key] = value
            continue
        value = "" if value is None else str(value).strip()
        if field["required"] and not value:
            errors.append(f"{field['label']} is required.")
        if len(value) > field["max_length"]:
            errors.append(f"{field['label']} is too long.")
        if field["type"] == "email" and value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            errors.append(f"{field['label']} must be a valid email address.")
        cleaned[key] = value
    if errors:
        return jsonify(error=" ".join(errors)), 422
    if uploads:
        used = db.execute("SELECT COALESCE(SUM(size), 0) FROM form_attachments WHERE project_id = ?",
                          (form["project_id"],)).fetchone()[0]
        if used + sum(len(d) for _, _, d in uploads) > PROJECT_FILES_BYTES:
            return _err("This form cannot accept more files right now (storage is full).", 507)
    secret = current_app.config.get("SECRET_KEY", "")
    ip_hash = hmac.new(secret.encode(), ip.encode(), hashlib.sha256).hexdigest() if secret else ""
    cur = db.execute("INSERT INTO form_submissions (form_id, project_id, payload_json, ip_hash, user_agent, created_at) "
                     "VALUES (?,?,?,?,?,?)", (form["id"], form["project_id"], json.dumps(cleaned, ensure_ascii=False),
                                              ip_hash, request.headers.get("User-Agent", "")[:300], utcnow()))
    sub_id, files = cur.lastrowid, []
    folder = _files_dir(form["project_id"])
    for key, name, data in uploads:
        folder.mkdir(parents=True, exist_ok=True)
        stored = secrets.token_hex(16)
        (folder / stored).write_bytes(data)
        db.execute("INSERT INTO form_attachments (submission_id, form_id, project_id, field, filename, size, mime, sha256, "
                   "stored_name, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (sub_id, form["id"], form["project_id"], key, name, len(data),
                    (mimetypes.guess_type(name)[0] or "application/octet-stream")[:100],
                    hashlib.sha256(data).hexdigest(), stored, utcnow()))
        files.append({"field": key, "filename": name, "size": len(data)})
    db.commit()
    project = db.execute("SELECT slug, name FROM projects WHERE id = ?", (form["project_id"],)).fetchone()
    from .outhooks import emit
    emit(db, form["project_id"], "form.submitted", {
        "project": {"slug": project["slug"], "name": project["name"]}, "form": {"id": form["id"], "name": form["name"]},
        "submission": {"id": sub_id, "data": cleaned, "files": files}})
    if form["notify_emails"]:
        enqueue(db, "form-notify", {"submission_id": sub_id}, dedupe_key=f"form-notify:{sub_id}")
    return jsonify(ok=True, message=form["success_message"])


@handler("form-notify")
def notify_job(conn, app_config, payload, beat):
    """Email a new submission to the form's chosen recipients (at most NOTIFY_PER_HOUR per form)."""
    from .mailer import MailFailed, MailNotConfigured, send_mail
    sub = conn.execute("SELECT s.*, f.name AS form_name, f.notify_emails, f.fields_json, p.name AS pname, p.slug "
                       "FROM form_submissions s JOIN project_forms f ON f.id = s.form_id JOIN projects p ON p.id = s.project_id "
                       "WHERE s.id = ?", (payload.get("submission_id"),)).fetchone()
    if sub is None or not sub["notify_emails"]:
        return
    if rate_limit(conn, f"form-notify:{sub['form_id']}", NOTIFY_PER_HOUR, 3600):
        return                                  # the inbox still has it; no flood of mail
    labels = {f["name"]: f["label"] for f in json.loads(sub["fields_json"])}
    lines = [f"{labels.get(k, k)}: {v}" for k, v in json.loads(sub["payload_json"]).items()]
    n = conn.execute("SELECT COUNT(*) FROM form_attachments WHERE submission_id = ?", (sub["id"],)).fetchone()[0]
    base = (app_config.get("PUBLIC_URL") or "").rstrip("/")
    text = (f"New response to \"{sub['form_name']}\" on {sub['pname']}.\n\n" + "\n".join(lines)
            + (f"\n\n{n} file(s) attached; download them from the dashboard." if n else "")
            + f"\n\n{base}/#/projects/{sub['slug']}/forms/{sub['form_id']}\n")
    app = SimpleNamespace(config=app_config, logger=logging.getLogger("kova.forms"))
    for email in sub["notify_emails"].split(","):
        try:
            send_mail(app, email, f"New form response: {sub['form_name']}", text)
        except (MailNotConfigured, MailFailed):
            pass
