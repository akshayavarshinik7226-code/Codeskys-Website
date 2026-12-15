"""Mission Control: one operational snapshot of the fleet, built only from recorded measurements.

``GET /api/mission-control`` returns, for the projects the signed-in person may see (all of them for
an administrator): the application fleet with each app's latest measured container sample and uptime
check, active deployments and the queue, the deployment timeline, open monitoring alerts, a merged
event feed, service dependencies and (administrators) the build engine, host and security events.
A value that was not measured is ``None``; nothing here is estimated or generated.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request

from .auth import current_user, login_required
from .db import get_db
from .security import for_student

bp = Blueprint("mission", __name__, url_prefix="/api")

ACTIVE = ("queued", "building")
SECURITY_ACTIONS = ("login.failed", "login.blocked", "login.ratelimited", "login.browser_linked",
                    "mfa.failed", "token.revoked", "user.disabled", "admin.role_changed")


def _ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


def _scope(db, user):
    """(SQL condition on alias p, args) for the projects this person may see."""
    if user["role"] == "admin" and request.args.get("scope") != "mine":
        return "1=1", ()
    from .teams import visible_sql
    return visible_sql(user)


def _dependencies(project, cfg) -> list:
    """Services this project's deployment runs with: compose services of a local Docker service, plus
    managed databases, buckets, functions and volumes recorded for the project."""
    db, out = get_db(), []
    ref = project["provider_ref"] or ""
    if cfg.get("LOCAL_DOCKER") and ref.startswith("loc"):
        from .localdocker import LocalDocker, LocalDockerError
        try:
            api = LocalDocker(cfg)
            doc = api._doc(api._meta(ref))
            for name, svc in (doc.get("services") or {}).items():
                if name != "app":
                    out.append({"kind": "service", "name": name, "image": svc.get("image") or "built"})
        except (LocalDockerError, ValueError, OSError, KeyError):
            pass
    for r in db.execute("SELECT engine, db_name, status FROM managed_databases WHERE project_id = ?", (project["id"],)):
        out.append({"kind": "database", "name": r["db_name"], "engine": r["engine"], "status": r["status"]})
    for r in db.execute("SELECT bucket, status FROM storage_buckets WHERE project_id = ?", (project["id"],)):
        out.append({"kind": "bucket", "name": r["bucket"], "status": r["status"]})
    for r in db.execute("SELECT name, runtime, http_enabled, schedule FROM functions WHERE project_id = ?", (project["id"],)):
        out.append({"kind": "function", "name": r["name"], "runtime": r["runtime"],
                    "trigger": "schedule" if r["schedule"] else "http" if r["http_enabled"] else "manual"})
    try:
        for r in db.execute("SELECT name, mount_path FROM project_volumes WHERE project_id = ? AND status = 'active'",
                            (project["id"],)):
            out.append({"kind": "volume", "name": r["name"], "mount": r["mount_path"]})
    except sqlite3.Error:        # older schema without volumes
        pass
    return out


@bp.get("/mission-control")
@login_required
def mission_control():
    db, user, cfg = get_db(), current_user(), current_app.config
    admin = user["role"] == "admin"
    cond, args = _scope(db, user)
    projects = db.execute(f"SELECT p.* FROM projects p WHERE {cond} ORDER BY p.updated_at DESC", args).fetchall()
    ids = [p["id"] for p in projects]
    marks = ",".join("?" * len(ids)) or "NULL"
    names = {p["id"]: p for p in projects}

    latest_metric = {r["project_id"]: dict(r) for r in db.execute(
        f"SELECT m.* FROM app_metrics m JOIN (SELECT project_id, MAX(ts) ts FROM app_metrics WHERE project_id IN ({marks}) "
        "GROUP BY project_id) x ON x.project_id = m.project_id AND x.ts = m.ts", ids)}
    latest_check = {r["project_id"]: dict(r) for r in db.execute(
        f"SELECT u.* FROM uptime_checks u JOIN (SELECT project_id, MAX(id) id FROM uptime_checks WHERE project_id IN ({marks}) "
        "GROUP BY project_id) x ON x.id = u.id", ids)}
    uptime = {r["project_id"]: (r["ok"], r["n"]) for r in db.execute(
        f"SELECT project_id, SUM(ok) ok, COUNT(*) n FROM uptime_checks WHERE project_id IN ({marks}) AND ts >= ? "
        "GROUP BY project_id", (*ids, _ago(24)))}
    current = {r["id"]: dict(r) for r in db.execute(
        f"SELECT id, status, url, number, finished_at, expires_at FROM deployments WHERE id IN "
        f"(SELECT current_deployment_id FROM projects WHERE id IN ({marks}))", ids)}
    open_alerts = [dict(r) for r in db.execute(
        f"SELECT * FROM monitor_alerts WHERE state = 'open' AND (project_id IN ({marks})"
        + (" OR project_id IS NULL" if admin else "") + ") ORDER BY opened_at DESC LIMIT 50", ids)]
    alerting = {a["project_id"] for a in open_alerts}

    fleet = []
    for p in projects:
        m, c, cur = latest_metric.get(p["id"]), latest_check.get(p["id"]), current.get(p["current_deployment_id"])
        ok, n = uptime.get(p["id"], (None, 0))
        fleet.append({
            "slug": p["slug"], "name": p["name"], "framework": p["framework"], "source": p["source_type"] or "git",
            "state": p["app_state"] or ("paused" if p["is_paused"] else "unknown"), "paused": bool(p["is_paused"]),
            "url": cur["url"] if cur and cur["status"] == "ready" else None,
            "deployment": {"number": cur["number"], "status": cur["status"], "finished_at": cur["finished_at"],
                           "expires_at": cur["expires_at"]} if cur else None,
            "limits": {"memory": p["limits_memory"], "cpus": p["limits_cpus"]},
            "metrics": {k: m[k] for k in ("ts", "cpu_pct", "mem_bytes", "mem_limit", "cpu_limit", "pids", "restarts",
                                          "uptime_s", "health")} if m else None,
            "check": {k: c[k] for k in ("ts", "ok", "status_code", "latency_ms")} if c else None,
            "uptime_24h": round(100 * ok / n, 2) if n else None, "checks_24h": n,
            "alert": p["id"] in alerting,
            "dependencies": _dependencies(p, cfg),
        })

    def dep_row(d):
        p = names.get(d["project_id"])
        err = d["error"] or ""
        return {"id": d["id"], "number": d["number"], "project": p["slug"] if p else None,
                "project_name": p["name"] if p else None, "status": d["status"], "stage": d["stage"],
                "trigger": d["trigger"], "target": d["target"], "branch": d["branch"],
                "commit": (d["commit_sha"] or "")[:7], "message": (d["commit_message"] or "")[:120],
                "created_at": d["created_at"], "started_at": d["started_at"], "finished_at": d["finished_at"],
                "duration_ms": d["duration_ms"], "url": d["url"] if d["status"] == "ready" else None,
                "error": (err if admin else for_student(err))[:300] if err else ""}

    active = [dep_row(d) for d in db.execute(
        f"SELECT * FROM deployments WHERE project_id IN ({marks}) AND status IN ('queued','building') ORDER BY id", ids)]
    recent = [dep_row(d) for d in db.execute(
        f"SELECT * FROM deployments WHERE project_id IN ({marks}) ORDER BY id DESC LIMIT 40", ids)]
    week = db.execute(
        f"SELECT status, COUNT(*) n, AVG(duration_ms) avg_ms FROM deployments WHERE project_id IN ({marks}) "
        "AND created_at >= ? GROUP BY status", (*ids, _ago(24 * 7))).fetchall()
    by_status = {r["status"]: r["n"] for r in week}
    settled = sum(by_status.get(s, 0) for s in ("ready", "failed", "expired"))
    ready_avg = next((r["avg_ms"] for r in week if r["status"] == "ready"), None)
    # One bucket per hour for the last 48 hours (deployments that finished, by result).
    timeline = {}
    for r in db.execute(f"SELECT substr(created_at, 1, 13) h, status, COUNT(*) n FROM deployments "
                        f"WHERE project_id IN ({marks}) AND created_at >= ? GROUP BY h, status", (*ids, _ago(48))):
        timeline.setdefault(r["h"], {})[r["status"]] = r["n"]

    events = [{"ts": d["finished_at"] or d["created_at"], "kind": "deploy." + d["status"], "project": d["project"],
               "title": f"{d['project_name']} #{d['number']} {d['status']}", "detail": d["error"] or d["message"]}
              for d in recent[:25]]
    events += [{"ts": a["opened_at"], "kind": "alert." + a["kind"], "project": names[a["project_id"]]["slug"]
                if a["project_id"] in names else None, "title": f"Alert: {a['kind']} ({a['subject']})",
                "detail": a["detail"] if admin else for_student(a["detail"] or "")} for a in open_alerts]
    out = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "scope": "platform" if admin and
           request.args.get("scope") != "mine" else "mine",
           "summary": {"projects": len(projects), "running": sum(1 for f in fleet if str(f["state"]).startswith("running")),
                       "alerts": len(open_alerts), "active_deployments": len(active),
                       "queued": sum(1 for d in active if d["status"] == "queued"),
                       "deploys_7d": sum(by_status.values()), "success_rate_7d":
                           round(100 * by_status.get("ready", 0) / settled, 1) if settled else None,
                       "avg_build_ms_7d": int(ready_avg) if ready_avg else None},
           "fleet": fleet, "active": active, "recent": recent, "timeline": timeline,
           "alerts": [{"id": a["id"], "project": names[a["project_id"]]["slug"] if a["project_id"] in names else None,
                       "kind": a["kind"], "subject": a["subject"], "opened_at": a["opened_at"],
                       "detail": a["detail"] if admin else for_student(a["detail"] or "")} for a in open_alerts]}
    if admin:
        from . import sysmetrics
        host = sysmetrics.host()
        engine = {"kind": "coolify", "state": "unknown"}
        if cfg.get("LOCAL_DOCKER"):
            from . import localdocker
            info = localdocker.cached_engine_info()
            engine = {"kind": "local-docker", "state": "running" if info.get("ok") else "unavailable", **info}
            if info.get("ok"):
                engine["reserved_mb"] = localdocker.cached_reserved_mb()
        jobs = db.execute("SELECT kind, state, COUNT(*) n FROM jobs WHERE state IN ('pending','running') "
                          "GROUP BY kind, state").fetchall()
        sec = [dict(r) for r in db.execute(
            f"SELECT ts, action, target, ip, detail FROM audit_log WHERE action IN ({','.join('?' * len(SECURITY_ACTIONS))}) "
            "AND ts >= ? ORDER BY id DESC LIMIT 30", (*SECURITY_ACTIONS, _ago(24 * 7)))]
        history = [dict(r) for r in db.execute(
            "SELECT ts, cpu_percent, mem_used_bytes, mem_total_bytes, disk_used_bytes, disk_total_bytes, queue_depth "
            "FROM metrics_samples WHERE ts >= ? ORDER BY ts", (_ago(6),))]
        out |= {"engine": engine, "host": host, "host_history": history[-180:],
                "jobs": [dict(j) for j in jobs], "security": sec}
        events += [{"ts": s["ts"], "kind": "security." + s["action"], "project": None,
                    "title": s["action"].replace(".", " "), "detail": f"{s['target'] or ''} {s['ip'] or ''}".strip()}
                   for s in sec[:15]]
    out["events"] = sorted((e for e in events if e["ts"]), key=lambda e: e["ts"], reverse=True)[:60]
    return jsonify(out)


@bp.post("/mission-control/alerts/<int:alert_id>/acknowledge")
@login_required
def acknowledge(alert_id):
    """Close an open alert by hand (it reopens on the next failing check)."""
    db, user = get_db(), current_user()
    a = db.execute("SELECT * FROM monitor_alerts WHERE id = ? AND state = 'open'", (alert_id,)).fetchone()
    if a is None:
        return jsonify(error="Alert not found."), 404
    if user["role"] != "admin":
        cond, args = _scope(db, user)
        if a["project_id"] is None or not db.execute(f"SELECT 1 FROM projects p WHERE p.id = ? AND {cond}",
                                                     (a["project_id"], *args)).fetchone():
            return jsonify(error="Alert not found."), 404
    db.execute("UPDATE monitor_alerts SET state = 'closed', closed_at = ? WHERE id = ?",
               (datetime.now(timezone.utc).isoformat(timespec="seconds"), alert_id))
    db.commit()
    from .db import audit
    audit("alert.acknowledged", actor_id=user["id"], target=str(alert_id), detail=json.dumps({"kind": a["kind"]}))
    return jsonify(ok=True)
