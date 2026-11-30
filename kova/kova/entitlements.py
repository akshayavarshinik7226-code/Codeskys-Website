"""Plan entitlements that are measured and enforced, with administrator overrides and usage alerts.

Enforced, always with a message the person sees (never a silent failure):

* **Build minutes** (rolling 30 days, all of an owner's projects): a new deployment is refused once the
  plan's minutes are used, with the reset date; the owner is also notified, so a refused Git push is
  not silent. Builds already running finish.
* **Concurrent builds**: a deployment over the plan's limit is not refused — it stays *queued*, its log
  says it is waiting for a build slot, and the worker starts it when one frees up.

Measured and alerted (80 % and 100 %, at most once per 30 days per level): build minutes and bandwidth
of sites Codeskys serves itself (``site_traffic``). Bandwidth is not cut off: sites keep working.

A platform administrator can override any of these limits per person (``plan_overrides``); the
dashboard shows the effective limits. Prices and payments are not touched here.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from .db import audit, get_db, get_setting, set_setting, utcnow

bp = Blueprint("entitlements", __name__, url_prefix="/api")

OVERRIDABLE = ("build_minutes", "concurrent", "bandwidth_gb", "team_members")
WINDOW_DAYS = 30
SLOT_WAIT_SECONDS = 20
ALERT_LEVELS = (80, 100)


def _since(days=WINDOW_DAYS):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def overrides(db, user_id) -> dict:
    row = db.execute("SELECT limits_json FROM plan_overrides WHERE user_id = ?", (user_id,)).fetchone()
    return json.loads(row["limits_json"]) if row else {}


def effective(db, user) -> dict:
    from . import plans
    return {**plans.limits_for(db, user), **overrides(db, user["id"])}


def build_minutes_used(db, owner_id) -> float:
    ms = db.execute("SELECT COALESCE(SUM(d.duration_ms), 0) FROM deployments d JOIN projects p ON p.id = d.project_id "
                    "WHERE p.owner_id = ? AND d.created_at >= ?", (owner_id, _since())).fetchone()[0]
    return round(ms / 60000, 2)


def bandwidth_used(db, owner_id) -> int:
    return db.execute("SELECT COALESCE(SUM(t.bytes_out), 0) FROM site_traffic t JOIN projects p ON p.id = t.project_id "
                      "WHERE p.owner_id = ? AND t.hour >= ?", (owner_id, _since()[:13] + ":00")).fetchone()[0]


def usage(db, user) -> dict:
    lim = effective(db, user)
    running = db.execute("SELECT COUNT(*) FROM deployments d JOIN projects p ON p.id = d.project_id WHERE p.owner_id = ? "
                         "AND d.status = 'building'", (user["id"],)).fetchone()[0]
    return {"limits": lim, "overrides": overrides(db, user["id"]), "window_days": WINDOW_DAYS,
            "build_minutes": build_minutes_used(db, user["id"]), "bandwidth_bytes": bandwidth_used(db, user["id"]),
            "concurrent_builds": running}


def _alert_once(db, user_id, metric, level, title, body):
    key = f"usage_alert:{user_id}:{metric}:{level}"
    last = get_setting(db, key)
    if last and last > _since():
        return False
    set_setting(db, key, utcnow())
    from .engine import _notify
    _notify(db, user_id, "usage", title, body, "#/billing")
    return True


def check_alerts(db, user) -> list:
    """Send the 80 % / 100 % alerts that are due for this person. Returns the ones sent."""
    from . import plans
    if plans.is_admin(user):
        return []
    lim, sent = effective(db, user), []
    for metric, used, cap, unit in (("build_minutes", build_minutes_used(db, user["id"]), lim.get("build_minutes"), "build minutes"),
                                    ("bandwidth", bandwidth_used(db, user["id"]) / 1e9, lim.get("bandwidth_gb"), "GB of bandwidth")):
        if not cap:
            continue
        pct = 100 * used / cap
        for level in ALERT_LEVELS:
            if pct >= level and _alert_once(db, user["id"], metric, level,
                                            f"You have used {level} % of your {unit}" if level < 100 else f"You have used all your {unit}",
                                            f"{used:.1f} of {cap} {unit} in the last {WINDOW_DAYS} days."):
                sent.append((metric, level))
    return sent


def ensure_build_minutes(db, owner):
    """Raise plans.PlanBlocked when the owner's build minutes for the window are used up."""
    from . import plans
    if owner is None or plans.is_admin(owner):
        return
    cap = effective(db, owner).get("build_minutes")
    used = build_minutes_used(db, owner["id"])
    if cap and used >= cap:
        oldest = db.execute("SELECT MIN(d.created_at) FROM deployments d JOIN projects p ON p.id = d.project_id "
                            "WHERE p.owner_id = ? AND d.created_at >= ? AND d.duration_ms > 0", (owner["id"], _since())).fetchone()[0]
        frees = (datetime.fromisoformat(oldest) + timedelta(days=WINDOW_DAYS)).strftime("%d %b %Y") if oldest else "soon"
        message = (f"Your plan's {cap} build minutes for the last {WINDOW_DAYS} days are used ({used:.0f} min). "
                   f"Minutes start coming back on {frees}, or upgrade for more.")
        _alert_once(db, owner["id"], "build_minutes_block", 100, "A deployment was not started", message)
        raise plans.PlanBlocked(message)


def admit(conn, dep, project) -> bool:
    """May this queued deployment start now? If not, re-queue it to wait for a build slot."""
    from . import plans
    from .jobs import enqueue
    owner = conn.execute("SELECT * FROM users WHERE id = ?", (project["owner_id"],)).fetchone()
    if owner is None or plans.is_admin(owner):
        return True
    cap = int(effective(conn, owner).get("concurrent") or 1)
    running = conn.execute("SELECT COUNT(*) FROM deployments d JOIN projects p ON p.id = d.project_id WHERE p.owner_id = ? "
                           "AND d.status = 'building' AND d.id != ?", (owner["id"], dep["id"])).fetchone()[0]
    if running < cap:
        return True
    waits = conn.execute("SELECT COUNT(*) FROM deploy_logs WHERE deployment_id = ? AND stage = 'waiting'", (dep["id"],)).fetchone()[0]
    if waits == 0:
        conn.execute("INSERT INTO deploy_logs (deployment_id, ts, level, stage, line) VALUES (?,?,?,?,?)",
                     (dep["id"], utcnow(), "info", "waiting",
                      f"Waiting for a build slot: your plan builds {cap} at a time and {running} are running."))
        conn.commit()
    enqueue(conn, "deploy", {"deployment_id": dep["id"]}, dedupe_key=f"deploy:{dep['id']}:slot:{waits + 1}",
            delay=SLOT_WAIT_SECONDS, max_attempts=3)
    return False


# ---------------------------------------------------------------- API

def _user():
    from .auth import current_user
    return current_user()


@bp.get("/account/usage")
def my_usage():
    user = _user()
    if user is None:
        return jsonify(error="Sign in to continue."), 401
    return jsonify(usage(get_db(), user))


@bp.get("/admin/users/<int:user_id>/limits")
def admin_get_limits(user_id):
    admin = _user()
    if admin is None or admin["role"] != "admin":
        return jsonify(error="Administrators only."), 403
    db = get_db()
    target = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if target is None:
        return jsonify(error="User not found."), 404
    return jsonify(usage(db, target))


@bp.put("/admin/users/<int:user_id>/limits")
def admin_set_limits(user_id):
    admin = _user()
    if admin is None or admin["role"] != "admin":
        return jsonify(error="Administrators only."), 403
    db = get_db()
    if db.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
        return jsonify(error="User not found."), 404
    d = request.get_json(silent=True) or {}
    out = {}
    for k, v in (d.get("limits") or {}).items():
        if k not in OVERRIDABLE:
            return jsonify(error="Limits that can be overridden: " + ", ".join(OVERRIDABLE)), 422
        if v is None:
            continue
        try:
            out[k] = max(0, int(v))
        except (TypeError, ValueError):
            return jsonify(error=f"{k} must be a whole number."), 422
    if out:
        db.execute("INSERT INTO plan_overrides (user_id, limits_json, note, set_by, set_at) VALUES (?,?,?,?,?) "
                   "ON CONFLICT(user_id) DO UPDATE SET limits_json = excluded.limits_json, note = excluded.note, "
                   "set_by = excluded.set_by, set_at = excluded.set_at",
                   (user_id, json.dumps(out), str(d.get("note") or "")[:300], admin["id"], utcnow()))
    else:
        db.execute("DELETE FROM plan_overrides WHERE user_id = ?", (user_id,))
    db.commit()
    audit("plan.override_set", actor_id=admin["id"], target=str(user_id), detail=json.dumps(out))
    return jsonify(ok=True, overrides=out)
