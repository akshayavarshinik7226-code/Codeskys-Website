"""Serverless functions: a project's small handlers, run on demand in throwaway, locked-down containers.

The website never runs customer code. Every invocation is sent to the function runner
(``infra/functions/runner.py``) on the host, which starts one container per invocation with no
network, a read-only root, no capabilities, user ``nobody``, and memory, CPU, process and time limits.
Nothing runs between invocations, so an idle function costs nothing (scale to zero by design).

Triggers:

* **HTTP** — ``/fn/<project>/<name>[/...]`` runs synchronously and returns the handler's result.
  The answer is served with ``Content-Security-Policy: sandbox`` and without cookies or redirects,
  because it shares the dashboard's origin.
* **Background / delayed** — ``POST .../invoke`` with ``background`` (and an optional ``delay``).
* **Scheduled** — a five-field cron expression, checked by the worker's scheduler every sweep.
* **Events** — the same project events as outgoing webhooks (``deploy.ready`` …).
* **Webhook** — ``POST /api/hooks/fn/<hook id>`` signed with HMAC-SHA256 of the body.

Queued invocations are rows in ``function_invocations`` driven by the platform job queue
(``kova.jobs``: atomic claim, lease, restart recovery). A failed attempt is retried with backoff up
to the function's ``retries``; after the last one the invocation is **dead** (the dead-letter list),
where its owner can read why and replay it. Versions are immutable; rollback points the function at
an older version. Off until the operator sets ``KOVA_FUNCTIONS_RUNNER_URL`` and ``..._TOKEN``.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

import requests
from flask import Blueprint, Response, current_app, g, jsonify, request

from .auth import current_user, login_required
from .crypto import Secrets
from .db import audit, get_db, utcnow
from .jobs import enqueue, handler
from .ratelimit import rate_limit
from .security import redact

bp = Blueprint("functions", __name__)
log = logging.getLogger("kova.functions")

RUNTIMES = {"python3.12": "Python 3.12", "node20": "Node.js 20"}
# Per plan: functions per project, invocations per calendar month (all projects), and the most a
# function may ask for. Administrators get the largest row.
PLAN_LIMITS = {
    "hobby": {"functions": 2, "invocations": 5000, "timeout": 10, "memory": 128, "concurrency": 2},
    "pro": {"functions": 20, "invocations": 100000, "timeout": 30, "memory": 512, "concurrency": 5},
    "team": {"functions": 50, "invocations": 500000, "timeout": 60, "memory": 1024, "concurrency": 10},
}
PLAN_LIMITS["premium"] = PLAN_LIMITS["team"]
MAX_RETRIES = 5
MAX_DELAY = 7 * 24 * 3600
MAX_CODE = 256 * 1024
MAX_EVENT = 256 * 1024
MAX_LOGS = 64 * 1024
MAX_SECRETS = 50
SYNC_TIMEOUT = 30            # an HTTP-triggered call holds a web worker; never longer than this
BUSY_RETRY = 5               # seconds before a queued invocation tries again when the function is busy
MAX_REQUEUES = 120
NAME = re.compile(r"[a-z][a-z0-9-]{0,38}[a-z0-9]")
ENV_KEY = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
FINAL = ("ok", "error", "timeout", "oom", "dead", "cancelled")
# Headers a function may set on its HTTP answer. No Set-Cookie (the dashboard's origin), no Location
# (an open redirect from codeskys.com), no CSP override.
PASS_HEADERS = {"content-type", "cache-control", "etag", "last-modified", "content-language", "vary"}
DROP_REQUEST_HEADERS = {"cookie", "authorization", "x-csrf-token", "proxy-authorization"}


class FunctionError(ValueError):
    """Safe to show to the project owner."""


class RunnerUnavailable(RuntimeError):
    pass


def settings(cfg) -> dict:
    return {"url": (cfg.get("FUNCTIONS_RUNNER_URL") or "").rstrip("/"),
            "token": cfg.get("FUNCTIONS_RUNNER_TOKEN") or "",
            "log_days": int(cfg.get("FUNCTIONS_LOG_DAYS", 14))}


def available(cfg) -> tuple:
    s = settings(cfg)
    if not (s["url"] and s["token"]):
        return False, "Functions are not available on this server yet."
    return True, ""


def _box(cfg):
    return cfg.get("_SECRETS") or Secrets(cfg["ENCRYPTION_KEY"])


def limits_for(db, owner_id) -> dict:
    owner = db.execute("SELECT plan, role FROM users WHERE id = ?", (owner_id,)).fetchone()
    if owner is not None and owner["role"] == "admin":
        return dict(PLAN_LIMITS["team"])
    return dict(PLAN_LIMITS.get(owner["plan"] if owner else "hobby", PLAN_LIMITS["hobby"]))


def month_start(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def used_this_month(db, owner_id) -> int:
    return db.execute("SELECT COUNT(*) FROM function_invocations WHERE owner_id = ? AND created_at >= ? "
                      "AND status != 'cancelled'", (owner_id, month_start())).fetchone()[0]


# ---------------------------------------------------------------- cron (minute hour day month weekday)

_CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _cron_field(text: str, lo: int, hi: int) -> set:
    out = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise ValueError
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
        if not (lo <= a <= b <= hi):
            raise ValueError
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: str) -> tuple:
    fields = (expr or "").split()
    if len(fields) != 5:
        raise FunctionError("A schedule has five fields: minute hour day-of-month month day-of-week, e.g. */15 * * * *.")
    try:
        sets = tuple(_cron_field(f, lo, hi) for f, (lo, hi) in zip(fields, _CRON_RANGES))
    except ValueError:
        raise FunctionError(f"The schedule {expr!r} is not a valid cron expression.") from None
    dow = {d % 7 for d in sets[4]}
    if len(sets[0]) > 12:                       # more often than every 5 minutes
        raise FunctionError("Schedules run at most every 5 minutes on Codeskys (e.g. */5 * * * *).")
    return sets[0], sets[1], sets[2], sets[3], dow, fields[2] != "*", fields[4] != "*"


def cron_matches(expr: str, when: datetime) -> bool:
    minute, hour, dom, month, dow, dom_set, dow_set = parse_cron(expr)
    if when.minute not in minute or when.hour not in hour or when.month not in month:
        return False
    weekday = (when.weekday() + 1) % 7          # cron: 0 = Sunday
    if dom_set and dow_set:                     # classic cron: either day field may match
        return when.day in dom or weekday in dow
    return when.day in dom and weekday in dow


# ---------------------------------------------------------------- runner

def call_runner(cfg, body: dict) -> dict:
    s = settings(cfg)
    try:
        r = requests.post(s["url"] + "/run", json=body, headers={"Authorization": "Bearer " + s["token"]},
                          timeout=body["timeout"] + 60, allow_redirects=False)
    except requests.RequestException as exc:
        raise RunnerUnavailable(exc.__class__.__name__) from None
    if r.status_code == 429:
        raise RunnerUnavailable("runner at capacity")
    if r.status_code != 200:
        raise RunnerUnavailable(f"runner HTTP {r.status_code}")
    return r.json()


RUNNER = call_runner


def _secrets_of(db, cfg, fn) -> dict:
    box = _box(cfg)
    return {r["key"]: box.decrypt(r["value_cipher"])
            for r in db.execute("SELECT key, value_cipher FROM function_secrets WHERE function_id = ?", (fn["id"],))}


def _clean_logs(text: str, secret_values) -> str:
    text = redact(text or "")
    for v in secret_values:
        if len(v) >= 4:
            text = text.replace(v, "********")
    return text[-MAX_LOGS:]


def _execute(db, cfg, fn, inv) -> dict:
    """One attempt of ``inv``. Records the outcome on the row and returns the runner's answer."""
    version = db.execute("SELECT * FROM function_versions WHERE id = ?", (fn["active_version_id"],)).fetchone()
    env = _secrets_of(db, cfg, fn)
    timeout = min(fn["timeout_s"], SYNC_TIMEOUT) if inv["trigger"] == "http" else fn["timeout_s"]
    db.execute("UPDATE function_invocations SET status = 'running', attempt = attempt + 1, version = ?, "
               "started_at = ? WHERE id = ?", (version["number"], utcnow(), inv["id"]))
    db.commit()
    body = {"runtime": fn["runtime"], "code": version["code"], "event": json.loads(inv["event_json"]),
            "env": env, "timeout": timeout, "memory_mb": fn["memory_mb"],
            "invocation_id": f"{fn['id']}-{inv['id']}-{secrets.token_hex(3)}"}
    try:
        out = RUNNER(cfg, body)
    except RunnerUnavailable as exc:
        log.warning("functions: runner unavailable: %s", exc)
        out = {"status": "unavailable", "error": "The function runner is unavailable. Try again shortly.",
               "logs": "", "duration_ms": None}
    status = out.get("status") if out.get("status") in ("ok", "error", "timeout", "oom") else "error"
    result = json.dumps(out.get("result"), default=str)[:MAX_EVENT] if status == "ok" else None
    error = "" if status == "ok" else _clean_logs(str(out.get("error") or ""), env.values())[:8000]
    db.execute("UPDATE function_invocations SET status = ?, result_json = ?, logs = ?, error = ?, duration_ms = ?, "
               "finished_at = ? WHERE id = ?",
               (status, result, _clean_logs(out.get("logs") or "", env.values()), error, out.get("duration_ms"),
                utcnow(), inv["id"]))
    db.commit()
    out["status"] = status
    return out


def _running(db, fn_id) -> int:
    return db.execute("SELECT COUNT(*) FROM function_invocations WHERE function_id = ? AND status = 'running' "
                      "AND started_at >= ?", (fn_id, (datetime.now(timezone.utc) - timedelta(minutes=5))
                                              .isoformat(timespec="seconds"))).fetchone()[0]


def queue(db, cfg, fn, trigger: str, event=None, delay: int = 0) -> int | None:
    """Queue a background invocation. Returns its id, or None when the monthly allowance is used up."""
    project = db.execute("SELECT id, owner_id FROM projects WHERE id = ?", (fn["project_id"],)).fetchone()
    if used_this_month(db, project["owner_id"]) >= limits_for(db, project["owner_id"])["invocations"]:
        return None
    when = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds")
    cur = db.execute("INSERT INTO function_invocations (function_id, project_id, owner_id, trigger, status, "
                     "max_attempts, event_json, run_after, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (fn["id"], project["id"], project["owner_id"], trigger, "queued", fn["retries"] + 1,
                      json.dumps(event), when, utcnow()))
    db.commit()
    enqueue(db, "function", {"invocation_id": cur.lastrowid}, dedupe_key=f"fn:{cur.lastrowid}", delay=delay,
            max_attempts=fn["retries"] + 2)
    return cur.lastrowid


@handler("function")
def run_queued(conn, app_config, payload, beat):
    inv = conn.execute("SELECT * FROM function_invocations WHERE id = ?", (payload["invocation_id"],)).fetchone()
    if inv is None or inv["status"] not in ("queued", "retrying", "running"):
        return
    fn = conn.execute("SELECT * FROM functions WHERE id = ?", (inv["function_id"],)).fetchone()
    if fn is None or fn["status"] != "active" or not fn["active_version_id"]:
        conn.execute("UPDATE function_invocations SET status = 'cancelled', error = ?, finished_at = ? WHERE id = ?",
                     ("The function was paused or has no code.", utcnow(), inv["id"]))
        conn.commit()
        return
    if _running(conn, fn["id"]) >= fn["concurrency"]:
        if inv["requeues"] >= MAX_REQUEUES:
            conn.execute("UPDATE function_invocations SET status = 'dead', error = ?, finished_at = ? WHERE id = ?",
                         ("The function stayed at its concurrency limit for too long.", utcnow(), inv["id"]))
        else:
            conn.execute("UPDATE function_invocations SET requeues = requeues + 1 WHERE id = ?", (inv["id"],))
            enqueue(conn, "function", {"invocation_id": inv["id"]}, delay=BUSY_RETRY,
                    dedupe_key=f"fn:{inv['id']}:{inv['requeues'] + 1}", max_attempts=fn["retries"] + 2)
        conn.commit()
        return
    out = _execute(conn, app_config, fn, inv)
    if out["status"] == "ok":
        return
    attempt = inv["attempt"] + 1
    if attempt >= inv["max_attempts"]:
        conn.execute("UPDATE function_invocations SET status = 'dead' WHERE id = ?", (inv["id"],))
        conn.commit()
        return
    conn.execute("UPDATE function_invocations SET status = 'retrying' WHERE id = ?", (inv["id"],))
    conn.commit()
    raise RuntimeError(f"function invocation {inv['id']} attempt {attempt} {out['status']}; will retry")


# ---------------------------------------------------------------- scheduler and events (called by kova.jobs / outhooks)

def sweep(conn, app_config, now: datetime | None = None) -> int:
    """Queue scheduled functions due this minute (once per minute), and prune old invocation records."""
    now = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
    minute = now.isoformat(timespec="minutes")
    queued = 0
    try:
        rows = conn.execute("SELECT * FROM functions WHERE status = 'active' AND schedule != '' "
                            "AND active_version_id IS NOT NULL AND (last_scheduled IS NULL OR last_scheduled < ?)",
                            (minute,)).fetchall()
    except Exception:  # noqa: BLE001 - table missing on a very old database
        return 0
    for fn in rows:
        try:
            due = cron_matches(fn["schedule"], now)
        except FunctionError:
            continue
        if not due:
            continue
        if conn.execute("UPDATE functions SET last_scheduled = ? WHERE id = ? AND (last_scheduled IS NULL "
                        "OR last_scheduled < ?)", (minute, fn["id"], minute)).rowcount:
            conn.commit()
            if queue(conn, app_config, fn, "schedule", {"scheduled_for": minute}) is not None:
                queued += 1
    keep = (datetime.now(timezone.utc) - timedelta(days=settings(app_config)["log_days"])).isoformat(timespec="seconds")
    conn.execute("DELETE FROM function_invocations WHERE created_at < ? AND status IN "
                 f"({','.join('?' * len(FINAL))})", (keep, *FINAL))
    conn.commit()
    return queued


def on_event(conn, project_id: int, event: str, data: dict) -> int:
    """Queue every active function of the project subscribed to ``event``. Never raises."""
    try:
        rows = conn.execute("SELECT * FROM functions WHERE project_id = ? AND status = 'active' AND events != '' "
                            "AND active_version_id IS NOT NULL", (project_id,)).fetchall()
        cfg = current_app.config if current_app else {}
        n = 0
        for fn in rows:
            if event in fn["events"].split(","):
                if queue(conn, cfg, fn, "event", {"event": event, "data": data}) is not None:
                    n += 1
        return n
    except Exception:  # noqa: BLE001 - an event must never break the deployment that raised it
        return 0


# ---------------------------------------------------------------- operations

def _validate_settings(db, project, data: dict, current=None) -> dict:
    lim = limits_for(db, project["owner_id"])
    out = {}
    def num(key, lo, hi, default):
        raw = data.get(key, current[key] if current else default)
        try:
            v = int(raw)
        except (TypeError, ValueError):
            raise FunctionError(f"{key} must be a whole number.") from None
        if not lo <= v <= hi:
            raise FunctionError(f"{key} must be between {lo} and {hi} on your plan.")
        return v
    out["timeout_s"] = num("timeout_s", 1, lim["timeout"], min(10, lim["timeout"]))
    out["memory_mb"] = num("memory_mb", 32, lim["memory"], 128)
    out["concurrency"] = num("concurrency", 1, lim["concurrency"], 1)
    out["retries"] = num("retries", 0, MAX_RETRIES, 2)
    out["http_enabled"] = 1 if data.get("http_enabled", current["http_enabled"] if current else False) else 0
    schedule = str(data.get("schedule", current["schedule"] if current else "") or "").strip()
    if schedule:
        parse_cron(schedule)
    out["schedule"] = schedule
    from .outhooks import EVENTS
    events = data.get("events", current["events"].split(",") if current and current["events"] else [])
    if not isinstance(events, list) or any(e not in EVENTS for e in events):
        raise FunctionError("events must be a list of: " + ", ".join(EVENTS) + ".")
    out["events"] = ",".join(sorted(set(events)))
    return out


def _check_code(code) -> str:
    if not isinstance(code, str) or not code.strip():
        raise FunctionError("Add the function's code.")
    if len(code.encode()) > MAX_CODE:
        raise FunctionError("The code is larger than 256 KB.")
    return code


def create(db, project, user, data: dict):
    name = str(data.get("name") or "").strip().lower()
    if not NAME.fullmatch(name):
        raise FunctionError("Use 2–40 lower-case letters, digits and dashes for the name, e.g. send-email.")
    runtime = data.get("runtime")
    if runtime not in RUNTIMES:
        raise FunctionError("runtime must be one of: " + ", ".join(RUNTIMES) + ".")
    code = _check_code(data.get("code"))
    lim = limits_for(db, project["owner_id"])
    count = db.execute("SELECT COUNT(*) FROM functions WHERE project_id = ?", (project["id"],)).fetchone()[0]
    if count >= lim["functions"]:
        raise FunctionError(f"Your plan allows {lim['functions']} function(s) per project. Delete one or upgrade.")
    if db.execute("SELECT 1 FROM functions WHERE project_id = ? AND name = ?", (project["id"], name)).fetchone():
        raise FunctionError("This project already has a function with that name.")
    s = _validate_settings(db, project, data)
    now = utcnow()
    cur = db.execute("INSERT INTO functions (project_id, name, runtime, http_enabled, schedule, events, hook_id, "
                     "timeout_s, memory_mb, concurrency, retries, created_by, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (project["id"], name, runtime, s["http_enabled"], s["schedule"], s["events"],
                      secrets.token_urlsafe(18), s["timeout_s"], s["memory_mb"], s["concurrency"], s["retries"],
                      user["id"], now, now))
    fn = db.execute("SELECT * FROM functions WHERE id = ?", (cur.lastrowid,)).fetchone()
    new_version(db, fn, user, code, commit=False)
    db.commit()
    audit("function.created", actor_id=user["id"], target=name, project_id=project["id"])
    return db.execute("SELECT * FROM functions WHERE id = ?", (fn["id"],)).fetchone()


def new_version(db, fn, user, code: str, commit=True):
    code = _check_code(code)
    number = (db.execute("SELECT MAX(number) FROM function_versions WHERE function_id = ?", (fn["id"],)).fetchone()[0]
              or 0) + 1
    cur = db.execute("INSERT INTO function_versions (function_id, number, code, sha256, created_by, created_at) "
                     "VALUES (?,?,?,?,?,?)", (fn["id"], number, code, hashlib.sha256(code.encode()).hexdigest(),
                                              user["id"], utcnow()))
    db.execute("UPDATE functions SET active_version_id = ?, updated_at = ? WHERE id = ?",
               (cur.lastrowid, utcnow(), fn["id"]))
    if commit:
        db.commit()
        audit("function.version", actor_id=user["id"], target=fn["name"], project_id=fn["project_id"], detail=str(number))
    return number


def rollback(db, fn, user, number: int):
    v = db.execute("SELECT id FROM function_versions WHERE function_id = ? AND number = ?", (fn["id"], number)).fetchone()
    if v is None:
        raise FunctionError(f"Version {number} does not exist.")
    db.execute("UPDATE functions SET active_version_id = ?, updated_at = ? WHERE id = ?", (v["id"], utcnow(), fn["id"]))
    db.commit()
    audit("function.rollback", actor_id=user["id"], target=fn["name"], project_id=fn["project_id"], detail=str(number))


# ---------------------------------------------------------------- API (dashboard; owner or administrator)

def err(message, code=400):
    return jsonify(error=message), code


def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _fn(p, fn_id):
    return get_db().execute("SELECT * FROM functions WHERE id = ? AND project_id = ?", (fn_id, p["id"])).fetchone() \
        if p else None


def _public(db, fn, project_slug) -> dict:
    v = db.execute("SELECT number, sha256, created_at FROM function_versions WHERE id = ?",
                   (fn["active_version_id"],)).fetchone() if fn["active_version_id"] else None
    stats = db.execute("SELECT COUNT(*) n, SUM(status = 'ok') ok, SUM(status IN ('error','timeout','oom','dead')) bad, "
                       "AVG(duration_ms) avg_ms FROM function_invocations WHERE function_id = ? AND created_at >= ?",
                       (fn["id"], (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds"))).fetchone()
    dead = db.execute("SELECT COUNT(*) FROM function_invocations WHERE function_id = ? AND status = 'dead'",
                      (fn["id"],)).fetchone()[0]
    queued = db.execute("SELECT COUNT(*) FROM function_invocations WHERE function_id = ? AND status IN "
                        "('queued','retrying')", (fn["id"],)).fetchone()[0]
    return {"id": fn["id"], "name": fn["name"], "runtime": fn["runtime"], "status": fn["status"],
            "http_enabled": bool(fn["http_enabled"]), "url": f"/fn/{project_slug}/{fn['name']}" if fn["http_enabled"] else None,
            "schedule": fn["schedule"], "events": [e for e in fn["events"].split(",") if e],
            "webhook_url": f"/api/hooks/fn/{fn['hook_id']}" if fn["hook_secret_cipher"] else None,
            "timeout_s": fn["timeout_s"], "memory_mb": fn["memory_mb"], "concurrency": fn["concurrency"],
            "retries": fn["retries"], "version": v["number"] if v else None, "version_sha256": v["sha256"] if v else None,
            "last_24h": {"invocations": stats["n"] or 0, "ok": stats["ok"] or 0, "failed": stats["bad"] or 0,
                         "avg_ms": round(stats["avg_ms"]) if stats["avg_ms"] is not None else None},
            "dead_letters": dead, "queued": queued, "created_at": fn["created_at"], "updated_at": fn["updated_at"]}


def _inv_public(r, full=False) -> dict:
    out = {k: r[k] for k in ("id", "version", "trigger", "status", "attempt", "max_attempts", "duration_ms",
                             "created_at", "started_at", "finished_at")}
    out["error"] = r["error"][:300] if not full else r["error"]
    if full:
        out.update(logs=r["logs"], event=json.loads(r["event_json"]),
                   result=json.loads(r["result_json"]) if r["result_json"] else None)
    return out


@bp.get("/api/projects/<slug>/functions")
@login_required
def list_functions(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    db = get_db()
    ok, reason = available(current_app.config)
    rows = db.execute("SELECT * FROM functions WHERE project_id = ? ORDER BY name", (p["id"],)).fetchall()
    from .outhooks import EVENTS
    return jsonify(functions=[_public(db, f, p["slug"]) for f in rows], available=ok, reason=reason,
                   runtimes=RUNTIMES, events=list(EVENTS), limits=limits_for(db, p["owner_id"]),
                   used_this_month=used_this_month(db, p["owner_id"]))


@bp.post("/api/projects/<slug>/functions")
@login_required
def create_function(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    ok, reason = available(current_app.config)
    if not ok:
        return err(reason, 422)
    db, user = get_db(), current_user()
    if rate_limit(db, f"fn-create:{user['id']}", 20, 3600):
        return err("Too many functions created. Try again later.", 429)
    try:
        fn = create(db, p, user, request.get_json(silent=True) or {})
    except FunctionError as exc:
        return err(str(exc), 422)
    return jsonify(function=_public(db, fn, p["slug"])), 201


@bp.get("/api/projects/<slug>/functions/<int:fn_id>")
@login_required
def get_function(slug, fn_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    db = get_db()
    versions = db.execute("SELECT id, number, sha256, created_at FROM function_versions WHERE function_id = ? "
                          "ORDER BY number DESC LIMIT 50", (fn["id"],)).fetchall()
    code = db.execute("SELECT code FROM function_versions WHERE id = ?", (fn["active_version_id"],)).fetchone()
    keys = [r["key"] for r in db.execute("SELECT key FROM function_secrets WHERE function_id = ? ORDER BY key", (fn["id"],))]
    return jsonify(function=_public(db, fn, p["slug"]), code=code["code"] if code else "",
                   versions=[{"number": v["number"], "sha256": v["sha256"], "created_at": v["created_at"],
                              "active": v["id"] == fn["active_version_id"]} for v in versions], secrets=keys)


@bp.patch("/api/projects/<slug>/functions/<int:fn_id>")
@login_required
def update_function(slug, fn_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    db, data = get_db(), request.get_json(silent=True) or {}
    try:
        s = _validate_settings(db, p, data, fn)
    except FunctionError as exc:
        return err(str(exc), 422)
    status = data.get("status", fn["status"])
    if status not in ("active", "paused"):
        return err("status must be active or paused.", 422)
    db.execute("UPDATE functions SET http_enabled = ?, schedule = ?, events = ?, timeout_s = ?, memory_mb = ?, "
               "concurrency = ?, retries = ?, status = ?, updated_at = ? WHERE id = ?",
               (s["http_enabled"], s["schedule"], s["events"], s["timeout_s"], s["memory_mb"], s["concurrency"],
                s["retries"], status, utcnow(), fn["id"]))
    db.commit()
    audit("function.updated", actor_id=current_user()["id"], target=fn["name"], project_id=p["id"])
    return jsonify(function=_public(db, _fn(p, fn_id), p["slug"]))


@bp.post("/api/projects/<slug>/functions/<int:fn_id>/versions")
@login_required
def deploy_version(slug, fn_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    try:
        number = new_version(get_db(), fn, current_user(), (request.get_json(silent=True) or {}).get("code"))
    except FunctionError as exc:
        return err(str(exc), 422)
    return jsonify(version=number), 201


@bp.post("/api/projects/<slug>/functions/<int:fn_id>/rollback")
@login_required
def rollback_function(slug, fn_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    try:
        rollback(get_db(), fn, current_user(), int((request.get_json(silent=True) or {}).get("version") or 0))
    except (FunctionError, ValueError) as exc:
        return err(str(exc) if isinstance(exc, FunctionError) else "Give the version number.", 422)
    return jsonify(function=_public(get_db(), _fn(p, fn_id), p["slug"]))


@bp.put("/api/projects/<slug>/functions/<int:fn_id>/secrets")
@login_required
def set_secret(slug, fn_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    data, db = request.get_json(silent=True) or {}, get_db()
    key, value = str(data.get("key") or ""), data.get("value")
    if not ENV_KEY.fullmatch(key):
        return err("The name must be upper case letters, digits and underscores, e.g. API_KEY.", 422)
    if not isinstance(value, str) or len(value) > 4096:
        return err("The value must be text of at most 4096 characters.", 422)
    if db.execute("SELECT COUNT(*) FROM function_secrets WHERE function_id = ? AND key != ?", (fn["id"], key)).fetchone()[0] \
            >= MAX_SECRETS:
        return err(f"A function can have at most {MAX_SECRETS} secrets.", 422)
    db.execute("INSERT INTO function_secrets (function_id, key, value_cipher, updated_at) VALUES (?,?,?,?) "
               "ON CONFLICT(function_id, key) DO UPDATE SET value_cipher = excluded.value_cipher, "
               "updated_at = excluded.updated_at", (fn["id"], key, _box(current_app.config).encrypt(value), utcnow()))
    db.commit()
    audit("function.secret_set", actor_id=current_user()["id"], target=f"{fn['name']}:{key}", project_id=p["id"])
    return jsonify(ok=True)


@bp.delete("/api/projects/<slug>/functions/<int:fn_id>/secrets/<key>")
@login_required
def delete_secret(slug, fn_id, key):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    db = get_db()
    db.execute("DELETE FROM function_secrets WHERE function_id = ? AND key = ?", (fn["id"], key))
    db.commit()
    audit("function.secret_deleted", actor_id=current_user()["id"], target=f"{fn['name']}:{key}", project_id=p["id"])
    return jsonify(ok=True)


@bp.post("/api/projects/<slug>/functions/<int:fn_id>/webhook")
@login_required
def new_webhook_secret(slug, fn_id):
    """Turn on the signed webhook trigger (or replace its secret). The secret is shown once."""
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    db, secret = get_db(), "whsec_" + secrets.token_urlsafe(24)
    db.execute("UPDATE functions SET hook_id = ?, hook_secret_cipher = ?, updated_at = ? WHERE id = ?",
               (secrets.token_urlsafe(18), _box(current_app.config).encrypt(secret), utcnow(), fn["id"]))
    db.commit()
    audit("function.webhook_secret", actor_id=current_user()["id"], target=fn["name"], project_id=p["id"])
    fn = _fn(p, fn_id)
    return jsonify(webhook_url=f"/api/hooks/fn/{fn['hook_id']}", secret=secret)


@bp.post("/api/projects/<slug>/functions/<int:fn_id>/invoke")
@login_required
def invoke(slug, fn_id):
    """Run now and wait (default), or queue in the background (``background``, optional ``delay`` seconds)."""
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    ok, reason = available(current_app.config)
    if not ok:
        return err(reason, 422)
    data, db = request.get_json(silent=True) or {}, get_db()
    event = data.get("event")
    if len(json.dumps(event)) > MAX_EVENT:
        return err("The event is larger than 256 KB.", 413)
    if rate_limit(db, f"fn-invoke:{fn['id']}", 120, 60):
        return err("Too many invocations. Slow down.", 429)
    if data.get("background") or data.get("delay"):
        try:
            delay = max(0, min(int(data.get("delay") or 0), MAX_DELAY))
        except (TypeError, ValueError):
            return err("delay must be a number of seconds.", 422)
        inv_id = queue(db, current_app.config, fn, "manual", event, delay)
        if inv_id is None:
            return err(_quota_message(db, p), 429)
        return jsonify(invocation_id=inv_id, status="queued"), 202
    out, inv = _sync(db, fn, p, "manual", event)
    if inv is None:
        return err(out, 429)
    return jsonify(invocation=_inv_public(db.execute("SELECT * FROM function_invocations WHERE id = ?",
                                                     (inv,)).fetchone(), full=True))


def _quota_message(db, project) -> str:
    lim = limits_for(db, project["owner_id"])["invocations"]
    return f"This month's {lim:,} function invocations are used up. They reset on the 1st, or upgrade your plan."


def _sync(db, fn, project, trigger, event):
    """Run one invocation now. Returns (runner answer, invocation id) or (refusal text, None)."""
    if fn["status"] != "active" or not fn["active_version_id"]:
        return "This function is paused.", None
    if used_this_month(db, project["owner_id"]) >= limits_for(db, project["owner_id"])["invocations"]:
        return _quota_message(db, project), None
    if _running(db, fn["id"]) >= fn["concurrency"]:
        return f"The function is already running {fn['concurrency']} time(s) at once (its concurrency limit).", None
    cur = db.execute("INSERT INTO function_invocations (function_id, project_id, owner_id, trigger, status, max_attempts, "
                     "event_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (fn["id"], project["id"], project["owner_id"], trigger, "queued", 1, json.dumps(event), utcnow()))
    db.commit()
    inv = db.execute("SELECT * FROM function_invocations WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _execute(db, current_app.config, fn, inv), inv["id"]


@bp.get("/api/projects/<slug>/functions/<int:fn_id>/invocations")
@login_required
def invocations(slug, fn_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    status = request.args.get("status") or ""
    sql, args = "SELECT * FROM function_invocations WHERE function_id = ?", [fn["id"]]
    if status:
        sql += " AND status = ?"
        args.append(status)
    rows = get_db().execute(sql + " ORDER BY id DESC LIMIT 100", args).fetchall()
    return jsonify(invocations=[_inv_public(r) for r in rows])


@bp.get("/api/projects/<slug>/functions/<int:fn_id>/invocations/<int:inv_id>")
@login_required
def invocation(slug, fn_id, inv_id):
    p = _project(slug)
    fn = _fn(p, fn_id)
    r = get_db().execute("SELECT * FROM function_invocations WHERE id = ? AND function_id = ?",
                         (inv_id, fn["id"])).fetchone() if fn else None
    if r is None:
        return err("Invocation not found.", 404)
    return jsonify(invocation=_inv_public(r, full=True))


@bp.post("/api/projects/<slug>/functions/<int:fn_id>/invocations/<int:inv_id>/replay")
@login_required
def replay(slug, fn_id, inv_id):
    """Queue a dead-lettered (or any finished) invocation again with the same event."""
    p = _project(slug)
    fn = _fn(p, fn_id)
    r = get_db().execute("SELECT * FROM function_invocations WHERE id = ? AND function_id = ?",
                         (inv_id, fn["id"])).fetchone() if fn else None
    if r is None:
        return err("Invocation not found.", 404)
    if r["status"] not in FINAL:
        return err("That invocation has not finished yet.", 409)
    new_id = queue(get_db(), current_app.config, fn, "replay", json.loads(r["event_json"]))
    if new_id is None:
        return err(_quota_message(get_db(), p), 429)
    return jsonify(invocation_id=new_id, status="queued"), 202


@bp.delete("/api/projects/<slug>/functions/<int:fn_id>")
@login_required
def delete_function(slug, fn_id):
    p = _project(slug, "admin")
    fn = _fn(p, fn_id)
    if fn is None:
        return err("Function not found.", 404)
    if (request.get_json(silent=True) or {}).get("confirm") != fn["name"]:
        return err(f"Type the function name ({fn['name']}) to confirm.", 400)
    db = get_db()
    db.execute("DELETE FROM functions WHERE id = ?", (fn["id"],))
    db.commit()
    audit("function.deleted", actor_id=current_user()["id"], target=fn["name"], project_id=p["id"])
    return jsonify(ok=True)


# ---------------------------------------------------------------- public triggers

def _http_answer(out) -> Response:
    if out["status"] != "ok":
        code = {"timeout": 504, "oom": 502, "unavailable": 503}.get(out["status"], 500)
        resp = jsonify(error={"timeout": "The function timed out.", "oom": "The function ran out of memory.",
                              "unavailable": "The function runner is unavailable."}.get(out["status"],
                                                                                       "The function failed."))
        resp.status_code = code
    else:
        result = out.get("result")
        if isinstance(result, dict) and ("statusCode" in result or "body" in result):
            body = result.get("body", "")
            try:
                code = int(result.get("statusCode") or 200)
            except (TypeError, ValueError):
                code = 200
            code = code if 200 <= code <= 599 and not 300 <= code < 400 else 200
            headers = {k: str(v)[:1024] for k, v in (result.get("headers") or {}).items()
                       if isinstance(k, str) and (k.lower() in PASS_HEADERS or k.lower().startswith("x-fn-"))}
            if not isinstance(body, str):
                body = json.dumps(body, default=str)
                headers.setdefault("Content-Type", "application/json")
            resp = Response(body, status=code, headers=headers)
            resp.headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        else:
            resp = Response(json.dumps(result, default=str), status=200, mimetype="application/json")
    # Same origin as the dashboard: a function's answer must never run script there or set its cookies.
    g.live_site = True                          # the app-wide headers would replace this policy
    resp.headers["Content-Security-Policy"] = ("sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
                                               "frame-ancestors 'none'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = resp.headers.get("Cache-Control") or "no-store"
    return resp


@bp.route("/fn/<slug>/<name>", defaults={"rest": ""}, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@bp.route("/fn/<slug>/<name>/<path:rest>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def http_trigger(slug, name, rest):
    db = get_db()
    p = db.execute("SELECT id, slug, owner_id FROM projects WHERE slug = ?", (slug,)).fetchone()
    fn = db.execute("SELECT * FROM functions WHERE project_id = ? AND name = ? AND http_enabled = 1",
                    (p["id"], name)).fetchone() if p else None
    if fn is None or not available(current_app.config)[0]:
        return err("No function here.", 404)
    body = request.get_data(cache=False)
    if len(body) > MAX_EVENT:
        return err("The request body is larger than 256 KB.", 413)
    ip = request.headers.get("X-Real-IP") or request.remote_addr or "?"
    if rate_limit(db, f"fn-http:{fn['id']}", 600, 60) or rate_limit(db, f"fn-http:{fn['id']}:{ip}", 120, 60):
        return err("Too many requests.", 429)
    event = {"method": request.method, "path": "/" + rest, "query": request.args.to_dict(flat=True),
             "headers": {k.lower(): v for k, v in request.headers.items() if k.lower() not in DROP_REQUEST_HEADERS},
             "body": body.decode("utf-8", "replace")}
    g.traffic_project_id = p["id"]
    out, inv = _sync(db, fn, p, "http", event)
    if inv is None:
        return err(out, 429)
    return _http_answer(out)


@bp.post("/api/hooks/fn/<hook_id>")
def webhook_trigger(hook_id):
    """Signed webhook: ``X-Codeskys-Signature: sha256=<hex HMAC-SHA256 of the raw body>``. Queued, 202."""
    db = get_db()
    fn = db.execute("SELECT * FROM functions WHERE hook_id = ? AND hook_secret_cipher != ''", (hook_id,)).fetchone()
    if fn is None:
        return err("Not found.", 404)
    body = request.get_data(cache=False)
    if len(body) > MAX_EVENT:
        return err("The body is larger than 256 KB.", 413)
    secret = _box(current_app.config).decrypt(fn["hook_secret_cipher"])
    sent = request.headers.get("X-Codeskys-Signature", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sent, expected):
        return err("Bad signature.", 401)
    if rate_limit(db, f"fn-hook:{fn['id']}", 120, 60):
        return err("Too many requests.", 429)
    try:
        payload = json.loads(body) if body else None
    except ValueError:
        payload = body.decode("utf-8", "replace")
    p = db.execute("SELECT id, owner_id FROM projects WHERE id = ?", (fn["project_id"],)).fetchone()
    inv_id = queue(db, current_app.config, fn, "webhook", {"body": payload,
                                                          "delivery": request.headers.get("X-Delivery-Id", "")[:100]})
    if inv_id is None:
        return err(_quota_message(db, p), 429)
    return jsonify(invocation_id=inv_id, status="queued"), 202
