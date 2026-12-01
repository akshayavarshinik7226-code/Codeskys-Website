"""Persistent application volumes.

A project's volumes are Docker named volumes ``csv-<project slug>-<name>`` added to the app service of every
deployment's compose document (``composegen.with_volumes``), so data survives redeploys and restarts:
the name never changes between deployments. Rules:

* mount paths only under /data, /srv, /var/lib, /app, /home, /uploads or /storage (never /, /etc, /proc,
  /run/secrets …); no host paths — only named volumes, so no project can mount another's data or the host;
* per-plan count and size (``PLAN_VOLUMES``; admins can override ``volumes`` / ``volume_mb``);
* size is a quota measured by the host agent (``infra/volumes/agent.py`` → ``/api/internal/volumes``):
  over it the owner is alerted; a hard limit needs filesystem quotas on the VPS (documented);
* detach keeps the data and stops mounting it; delete needs the typed name and an unprotected volume,
  and only marks it — the host agent removes exactly the listed names, and only when no container uses them;
* backup / restore / snapshot: ``infra/volumes/agent.py backup|restore`` (encrypted, verified).
Static uploaded sites have no container, so volumes apply to container apps only.
"""
from __future__ import annotations

import hmac
import re

from flask import Blueprint, current_app, jsonify, request

from .auth import current_user, login_required
from .db import audit, get_db, utcnow

bp = Blueprint("volumes", __name__, url_prefix="/api")

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,19}$")
MOUNT = re.compile(r"^/(data|srv|var/lib|app|home|uploads|storage)(/[A-Za-z0-9._-]+){0,6}$")
PLAN_VOLUMES = {"hobby": (1, 512), "pro": (5, 5120), "team": (20, 20480), "premium": (20, 20480)}


def volume_name(slug, name) -> str:
    return f"csv-{slug}-{name}"[:63]


def limits(db, owner) -> tuple:
    from . import plans
    from .entitlements import overrides
    if plans.is_admin(owner):
        return 100, 10 ** 6
    count, mb = PLAN_VOLUMES.get(owner["plan"] if plans.is_paid(db, owner) else "hobby", PLAN_VOLUMES["hobby"])
    o = overrides(db, owner["id"])
    return int(o.get("volumes", count)), int(o.get("volume_mb", mb))


def active_for(conn, project_id) -> list:
    return conn.execute("SELECT * FROM project_volumes WHERE project_id = ? AND status = 'active' ORDER BY id",
                        (project_id,)).fetchall()


def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _public(v, slug):
    return {"id": v["id"], "name": v["name"], "docker_name": volume_name(slug, v["name"]), "mount_path": v["mount_path"],
            "size_mb": v["size_mb"], "status": v["status"], "protected": bool(v["protected"]), "used_bytes": v["used_bytes"],
            "measured_at": v["measured_at"], "created_at": v["created_at"]}


@bp.get("/projects/<slug>/volumes")
@login_required
def list_volumes(slug):
    p = _project(slug)
    if p is None:
        return jsonify(error="Project not found."), 404
    db = get_db()
    owner = db.execute("SELECT * FROM users WHERE id = ?", (p["owner_id"],)).fetchone()
    count, mb = limits(db, owner)
    rows = db.execute("SELECT * FROM project_volumes WHERE project_id = ? AND status != 'deleted' ORDER BY id", (p["id"],)).fetchall()
    return jsonify(volumes=[_public(v, p["slug"]) for v in rows], limit={"volumes": count, "total_mb": mb},
                   enabled=bool(current_app.config.get("VOLUMES_ENABLED")),
                   applies=p["source_type"] != "upload" or p["provider"] != "static")


def _total_mb(db, project_id, exclude=None):
    return db.execute("SELECT COALESCE(SUM(size_mb), 0) FROM project_volumes WHERE project_id = ? AND status IN ('active','detached') "
                      "AND id IS NOT ?", (project_id, exclude)).fetchone()[0]


@bp.post("/projects/<slug>/volumes")
@login_required
def create_volume(slug):
    p = _project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    if not current_app.config.get("VOLUMES_ENABLED"):
        return jsonify(error="Persistent volumes are not available on this server yet."), 409
    d, db = request.get_json(silent=True) or {}, get_db()
    name, mount = str(d.get("name") or "").strip(), str(d.get("mount_path") or "").strip()
    if not NAME.match(name):
        return jsonify(error="Volume names use lower-case letters, digits and -, up to 20 characters."), 422
    if not MOUNT.match(mount) or ".." in mount.split("/"):
        return jsonify(error="Mount paths must be under /data, /srv, /var/lib, /app, /home, /uploads or /storage."), 422
    try:
        size = int(d.get("size_mb") or 256)
    except (TypeError, ValueError):
        return jsonify(error="size_mb must be a number."), 422
    owner = db.execute("SELECT * FROM users WHERE id = ?", (p["owner_id"],)).fetchone()
    count, mb = limits(db, owner)
    used = db.execute("SELECT COUNT(*) FROM project_volumes p JOIN projects x ON x.id = p.project_id WHERE x.owner_id = ? "
                      "AND p.status IN ('active','detached')", (owner["id"],)).fetchone()[0]
    if used >= count:
        return jsonify(error=f"Your plan allows {count} volume(s)."), 402
    if size < 64 or _total_mb(db, p["id"]) + size > mb:
        return jsonify(error=f"Volumes are 64 MB or more, and your plan allows {mb} MB in total per project."), 402
    if db.execute("SELECT 1 FROM project_volumes WHERE project_id = ? AND status != 'deleted' AND (name = ? OR mount_path = ?)",
                  (p["id"], name, mount)).fetchone():
        return jsonify(error="A volume with that name or mount path exists."), 409
    cur = db.execute("INSERT INTO project_volumes (project_id, name, mount_path, size_mb, status, protected, created_at) "
                     "VALUES (?,?,?,?, 'active', 1, ?)", (p["id"], name, mount, size, utcnow()))
    db.commit()
    audit("volume.created", actor_id=current_user()["id"], target=name, detail=mount, project_id=p["id"])
    return jsonify(volume=_public(db.execute("SELECT * FROM project_volumes WHERE id = ?", (cur.lastrowid,)).fetchone(),
                                  p["slug"]), note="It is attached from the next deployment."), 201


@bp.patch("/projects/<slug>/volumes/<int:vid>")
@login_required
def update_volume(slug, vid):
    p = _project(slug, "developer")
    db = get_db()
    v = db.execute("SELECT * FROM project_volumes WHERE id = ? AND project_id = ? AND status != 'deleted'", (vid, p["id"])).fetchone() if p else None
    if v is None:
        return jsonify(error="Volume not found."), 404
    d = request.get_json(silent=True) or {}
    if "size_mb" in d:
        owner = db.execute("SELECT * FROM users WHERE id = ?", (p["owner_id"],)).fetchone()
        _, mb = limits(db, owner)
        size = int(d["size_mb"])
        if size < 64 or _total_mb(db, p["id"], vid) + size > mb:
            return jsonify(error=f"Your plan allows {mb} MB of volumes per project."), 402
        if v["used_bytes"] and size * 1048576 < v["used_bytes"]:
            return jsonify(error="The volume already holds more data than that."), 409
        db.execute("UPDATE project_volumes SET size_mb = ? WHERE id = ?", (size, vid))
    if "status" in d:
        if d["status"] not in ("active", "detached"):
            return jsonify(error="status is active or detached."), 422
        db.execute("UPDATE project_volumes SET status = ? WHERE id = ?", (d["status"], vid))
    if "protected" in d:
        from .teams import at_least, project_role
        if not at_least(project_role(db, current_user(), p), "admin"):
            return jsonify(error="Only a project admin can change deletion protection."), 403
        db.execute("UPDATE project_volumes SET protected = ? WHERE id = ?", (1 if d["protected"] else 0, vid))
    db.commit()
    audit("volume.updated", actor_id=current_user()["id"], target=v["name"], detail=str(d)[:200], project_id=p["id"])
    return jsonify(ok=True, note="Attachment changes apply from the next deployment.")


@bp.delete("/projects/<slug>/volumes/<int:vid>")
@login_required
def delete_volume(slug, vid):
    p = _project(slug, "admin")
    db = get_db()
    v = db.execute("SELECT * FROM project_volumes WHERE id = ? AND project_id = ? AND status != 'deleted'", (vid, p["id"])).fetchone() if p else None
    if v is None:
        return jsonify(error="Volume not found."), 404
    if v["protected"]:
        return jsonify(error="This volume is protected. Turn protection off first."), 409
    if (request.get_json(silent=True) or {}).get("confirm") != v["name"]:
        return jsonify(error="Type the volume's name to confirm. Its data will be deleted."), 422
    db.execute("UPDATE project_volumes SET status = 'deleting', deleted_at = ? WHERE id = ?", (utcnow(), vid))
    db.commit()
    audit("volume.deleted", actor_id=current_user()["id"], target=v["name"], project_id=p["id"])
    return jsonify(ok=True, note="The data is removed by the server shortly, once no container uses it.")


def remember_for_deletion(conn, project):
    """Before a project row is deleted (its volume rows go with it): keep the names for the host agent."""
    for v in conn.execute("SELECT name FROM project_volumes WHERE project_id = ? AND status != 'deleted'", (project["id"],)):
        conn.execute("INSERT INTO deleted_volume_names (name, project_slug, deleted_at) VALUES (?,?,?)",
                     (v["name"], project["slug"], utcnow()))


# ---------------------------------------------------------------- host agent (bearer token)

def _agent_ok():
    token = current_app.config.get("METRICS_INGEST_TOKEN") or ""
    return bool(token) and hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + token)


@bp.get("/internal/volumes")
def agent_list():
    if not _agent_ok():
        return jsonify(error="unauthorized"), 401
    db = get_db()
    rows = db.execute("SELECT v.*, p.slug FROM project_volumes v JOIN projects p ON p.id = v.project_id "
                      "WHERE v.status IN ('active','detached','deleting')").fetchall()
    gone = db.execute("SELECT name, project_slug FROM deleted_volume_names").fetchall()
    return jsonify(ok=True, keep=[volume_name(r["slug"], r["name"]) for r in rows if r["status"] != "deleting"],
                   delete=[volume_name(r["slug"], r["name"]) for r in rows if r["status"] == "deleting"]
                   + [volume_name(g["project_slug"], g["name"]) for g in gone])


@bp.post("/internal/volumes/report")
def agent_report():
    """{"sizes": {docker name: bytes}, "removed": [docker names]}"""
    if not _agent_ok():
        return jsonify(error="unauthorized"), 401
    body, db = request.get_json(silent=True) or {}, get_db()
    rows = db.execute("SELECT v.*, p.slug, p.owner_id, p.name AS pname FROM project_volumes v JOIN projects p ON p.id = v.project_id "
                      "WHERE v.status != 'deleted'").fetchall()
    by_name = {volume_name(r["slug"], r["name"]): r for r in rows}
    sizes = body.get("sizes") or {}
    for docker_name, size in sizes.items():
        r = by_name.get(docker_name)
        if r is None:
            continue
        db.execute("UPDATE project_volumes SET used_bytes = ?, measured_at = ? WHERE id = ?", (int(size), utcnow(), r["id"]))
        if int(size) > r["size_mb"] * 1048576:
            from .monitor import _open_alert, _owner_notify
            if _open_alert(db, r["project_id"], "volume", r["name"], f"{int(size) // 1048576} MB of {r['size_mb']} MB"):
                _owner_notify(db, r["project_id"], "A volume is over its size",
                              f"Volume {r['name']} holds {int(size) // 1048576} MB; its size is {r['size_mb']} MB.")
    for docker_name in body.get("removed") or []:
        r = by_name.get(docker_name)
        if r is not None and r["status"] == "deleting":
            db.execute("UPDATE project_volumes SET status = 'deleted' WHERE id = ?", (r["id"],))
        db.execute("DELETE FROM deleted_volume_names WHERE ? = 'csv-' || project_slug || '-' || name", (docker_name,))
    db.commit()
    return jsonify(ok=True)


@bp.get("/admin/volumes")
@login_required
def admin_volumes():
    u = current_user()
    if u is None or u["role"] != "admin":
        return jsonify(error="Administrators only."), 403
    rows = get_db().execute("SELECT v.*, p.slug FROM project_volumes v JOIN projects p ON p.id = v.project_id "
                            "WHERE v.status != 'deleted' ORDER BY v.id DESC LIMIT 500").fetchall()
    return jsonify(volumes=[_public(r, r["slug"]) | {"project": r["slug"]} for r in rows])
