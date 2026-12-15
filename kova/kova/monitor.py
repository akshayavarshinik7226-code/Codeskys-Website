"""Monitoring: uptime probes, alerts, component health, the public status page, incidents, container
metrics from the host collector, and request counts for sites Codeskys serves itself.

Every number shown comes from a measurement stored here; nothing is estimated or filled in:

* **Uptime** — the worker GETs each live deployment's URL every ``MONITOR_INTERVAL`` seconds (default
  300) and records status code and latency. Two failures in a row open a *down* alert and notify the
  owner; the first success closes it and says so.
* **Container metrics** — ``infra/metrics/collector.py`` on the host posts ``docker stats`` samples
  (CPU %, memory, network, block I/O) for Codeskys-managed containers. Memory above 90 % of its limit or
  CPU above 90 % for three samples opens a resource alert. Without the collector there are no metrics,
  and the dashboard says so.
* **Traffic** — requests, 4xx/5xx and bytes for live uploaded sites and HTTP functions, counted per hour
  by this process (apps behind the proxy need proxy logs: not available here).
* **SSL expiry** — daily TLS handshake to each verified custom domain; under 14 days opens an alert.
* **Components** — website/database, build queue lag, deployment engine, managed databases, object
  storage and the function runner, each only when configured, checked every ``STATUS_INTERVAL`` seconds.
  The public page ``/status`` shows them with 90-day uptime, active incidents and maintenance.
"""
from __future__ import annotations

import logging
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests
from flask import Blueprint, current_app, g, jsonify, render_template, request

from .auth import current_user, login_required
from .db import audit, connect, get_db, utcnow

bp = Blueprint("monitor", __name__)
log = logging.getLogger("kova.monitor")

DOWN_AFTER = 2                 # consecutive failed probes
SSL_WARN_DAYS = 14
KEEP_DAYS = 90
PROBE_TIMEOUT = 10
COMPONENTS = {
    "web": "Dashboard and API",
    "queue": "Builds and deployments",
    "engine": "Application hosting",
    "databases": "Managed databases",
    "storage": "Object storage",
    "functions": "Functions",
}
INCIDENT_STATES = ("investigating", "identified", "monitoring", "resolved")
MAINTENANCE_STATES = ("scheduled", "in_progress", "completed")
IMPACTS = ("none", "minor", "major", "critical")


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _owner_notify(conn, project_id, title, body):
    from .engine import _notify
    p = conn.execute("SELECT owner_id, slug FROM projects WHERE id = ?", (project_id,)).fetchone()
    if p:
        _notify(conn, p["owner_id"], "monitoring", title, body, f"#/projects/{p['slug']}")


def _open_alert(conn, project_id, kind, subject, detail) -> bool:
    """Open an alert unless the same one is open. Returns True when it is new (notify once)."""
    if conn.execute("SELECT 1 FROM monitor_alerts WHERE project_id IS ? AND kind = ? AND subject = ? AND state = 'open'",
                    (project_id, kind, subject)).fetchone():
        return False
    conn.execute("INSERT INTO monitor_alerts (project_id, kind, subject, state, detail, opened_at) VALUES (?,?,?,?,?,?)",
                 (project_id, kind, subject, "open", detail[:500], utcnow()))
    conn.commit()
    return True


def _close_alert(conn, project_id, kind, subject) -> bool:
    cur = conn.execute("UPDATE monitor_alerts SET state = 'closed', closed_at = ? WHERE project_id IS ? AND kind = ? "
                       "AND subject = ? AND state = 'open'", (utcnow(), project_id, kind, subject))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------- uptime probes

def probe_url(cfg, url: str) -> dict:
    """One GET of a deployment URL. Private addresses are refused unless MONITOR_ALLOW_PRIVATE (tests)."""
    from .outhooks import HookError, checked_target, request_pinned
    if url.startswith("/"):
        base = cfg.get("PUBLIC_URL") or ""
        if not base:
            return {"ok": None, "error": "no public URL configured"}
        url = base + url
    if _local_app_url(cfg, url):
        # Local Docker backend: the app's own loopback port (set by the engine, never by a user).
        started = time.monotonic()
        try:
            r = requests.get(url, timeout=PROBE_TIMEOUT, allow_redirects=False, stream=True,
                             headers={"User-Agent": "Codeskys-Uptime/1"})
            r.close()
            return {"ok": r.status_code < 500, "status": r.status_code,
                    "latency_ms": int((time.monotonic() - started) * 1000), "error": ""}
        except requests.RequestException as exc:
            return {"ok": False, "status": None, "latency_ms": None, "error": exc.__class__.__name__}
    try:
        _, addresses = checked_target(url, cfg.get("MONITOR_ALLOW_PRIVATE", False))
    except HookError as exc:
        return {"ok": False, "status": None, "latency_ms": None, "error": str(exc).replace("Webhook", "Check")[:200]}
    started = time.monotonic()
    headers = {"User-Agent": "Codeskys-Uptime/1"}
    try:
        if addresses:                       # connect to the address that was checked: no DNS rebinding
            r = request_pinned("GET", url, addresses[0], None, headers, PROBE_TIMEOUT)
        else:                               # private targets allowed (tests): nothing to pin
            r = requests.get(url, timeout=PROBE_TIMEOUT, allow_redirects=False, stream=True, headers=headers)
            r.close()
        ms = int((time.monotonic() - started) * 1000)
        return {"ok": r.status_code < 500, "status": r.status_code, "latency_ms": ms, "error": ""}
    except requests.RequestException as exc:
        return {"ok": False, "status": None, "latency_ms": None, "error": exc.__class__.__name__}


PROBE = probe_url


def _local_app_url(cfg, url: str) -> bool:
    """True only for http://127.0.0.1:<port> inside the local Docker backend's app port range, or a page
    of this Codeskys itself when it runs on loopback (uploaded static sites under /live/ and /sites/)."""
    if not cfg.get("LOCAL_DOCKER"):
        return False
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    own = (cfg.get("PUBLIC_URL") or "").rstrip("/")
    if own.startswith("http://127.0.0.1:") and url.startswith((own + "/live/", own + "/sites/")) and "@" not in url:
        return True
    base = int(cfg.get("LOCAL_DOCKER_PORT_BASE") or 20000)
    try:
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "http" and parts.hostname == "127.0.0.1" and port is not None
            and base < port < min(base + 40000, 65536) and not parts.username)


def probe_due(conn, cfg, now=None, limit=40) -> int:
    interval = int(cfg.get("MONITOR_INTERVAL", 300))
    if interval <= 0:
        return 0
    now = now or _now()
    cutoff = _iso(now - timedelta(seconds=interval))
    rows = conn.execute(
        "SELECT p.id, d.url FROM projects p JOIN deployments d ON d.id = p.current_deployment_id "
        "WHERE d.status = 'ready' AND p.is_paused = 0 AND d.url IS NOT NULL AND d.url != '' AND NOT EXISTS ("
        "SELECT 1 FROM uptime_checks u WHERE u.project_id = p.id AND u.ts > ?) LIMIT ?", (cutoff, limit)).fetchall()
    if not rows:
        return 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda r: (r["id"], PROBE(cfg, r["url"])), rows))
    for project_id, res in results:
        if res.get("ok") is None:
            continue
        conn.execute("INSERT INTO uptime_checks (project_id, ts, ok, status_code, latency_ms, error) VALUES (?,?,?,?,?,?)",
                     (project_id, _iso(now), 1 if res["ok"] else 0, res.get("status"), res.get("latency_ms"),
                      res.get("error") or ""))
        conn.commit()
        last = [r["ok"] for r in conn.execute("SELECT ok FROM uptime_checks WHERE project_id = ? ORDER BY ts DESC, id DESC "
                                              "LIMIT ?", (project_id, DOWN_AFTER))]
        if len(last) == DOWN_AFTER and not any(last):
            why = f"HTTP {res['status']}" if res.get("status") else (res.get("error") or "no answer")
            if _open_alert(conn, project_id, "down", "site", why):
                _owner_notify(conn, project_id, "Your app is down",
                              f"Two checks in a row failed ({why}). Codeskys will tell you when it is back.")
        elif res["ok"] and _close_alert(conn, project_id, "down", "site"):
            _owner_notify(conn, project_id, "Your app is back up", "The latest check succeeded.")
    return len(results)


# ---------------------------------------------------------------- SSL expiry

def cert_expiry(hostname: str, address: str, timeout=10) -> datetime:
    ctx = ssl.create_default_context()
    with socket.create_connection((address, 443), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=hostname) as tls:
            not_after = tls.getpeercert()["notAfter"]
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), timezone.utc)


CERT = cert_expiry


def check_certificates(conn, cfg, now=None, limit=50) -> int:
    from .outhooks import HookError, checked_target
    now = now or _now()
    rows = conn.execute(
        "SELECT d.hostname, d.project_id FROM domains d LEFT JOIN ssl_checks s ON s.hostname = d.hostname "
        "WHERE d.status = 'verified' AND d.https = 1 AND d.is_system = 0 AND (s.checked_at IS NULL OR s.checked_at < ?) "
        "LIMIT ?", (_iso(now - timedelta(hours=24)), limit)).fetchall()
    for r in rows:
        expires, error = None, ""
        try:
            _, addresses = checked_target("https://" + r["hostname"] + "/", cfg.get("MONITOR_ALLOW_PRIVATE", False))
            expires = CERT(r["hostname"], addresses[0] if addresses else r["hostname"])
        except (HookError, OSError, ssl.SSLError, ValueError) as exc:
            error = f"{exc.__class__.__name__}: {exc}"[:200]
        conn.execute("INSERT INTO ssl_checks (hostname, checked_at, expires_at, error) VALUES (?,?,?,?) "
                     "ON CONFLICT(hostname) DO UPDATE SET checked_at = excluded.checked_at, expires_at = excluded.expires_at, "
                     "error = excluded.error", (r["hostname"], _iso(now), _iso(expires) if expires else None, error))
        conn.commit()
        if expires is not None:
            days = (expires - now).days
            if days < SSL_WARN_DAYS:
                if _open_alert(conn, r["project_id"], "ssl", r["hostname"], f"expires {expires:%Y-%m-%d}"):
                    _owner_notify(conn, r["project_id"], "Certificate expiring soon",
                                  f"The HTTPS certificate of {r['hostname']} expires in {max(days, 0)} day(s).")
            else:
                _close_alert(conn, r["project_id"], "ssl", r["hostname"])
    return len(rows)


# ---------------------------------------------------------------- components

def _http_ok(url, headers=None):
    started = time.monotonic()
    try:
        r = requests.get(url, timeout=5, allow_redirects=False, headers=headers or {})
        return r.status_code < 500, int((time.monotonic() - started) * 1000), f"HTTP {r.status_code}"
    except requests.RequestException as exc:
        return False, None, exc.__class__.__name__


def check_components(conn, cfg) -> dict:
    """Measure every configured component. Returns {component: (ok, latency_ms, detail)}."""
    out = {}
    started = time.monotonic()
    try:
        conn.execute("SELECT 1").fetchone()
        out["web"] = (True, int((time.monotonic() - started) * 1000), "")
    except Exception as exc:  # noqa: BLE001
        out["web"] = (False, None, exc.__class__.__name__)
    oldest = conn.execute("SELECT MIN(run_after) FROM jobs WHERE state = 'pending' AND run_after <= ?",
                          (utcnow(),)).fetchone()[0]
    lag = int((_now() - datetime.fromisoformat(oldest)).total_seconds()) if oldest else 0
    out["queue"] = (lag < 600, None, f"oldest waiting job {lag} s")
    from .engine import coolify_settings
    cs = coolify_settings(conn, cfg)
    if cs.get("local"):
        from .localdocker import engine_info
        started = time.monotonic()
        info = engine_info()
        out["engine"] = (bool(info.get("ok")), int((time.monotonic() - started) * 1000),
                         f"Docker {info.get('version')}" if info.get("ok") else str(info.get("error") or "")[:200])
    elif cs.get("url") and cs.get("token"):
        out["engine"] = _http_ok(cs["url"].rstrip("/") + "/api/health")
    from .dbservice import server_health
    servers = server_health(cfg)
    if servers:
        out["databases"] = (all(servers.values()), None, ", ".join(f"{k}: {'ok' if v else 'down'}" for k, v in servers.items()))
    if cfg.get("STORAGE_ADMIN_URL"):
        out["storage"] = _http_ok(cfg["STORAGE_ADMIN_URL"].rstrip("/") + "/health")
    if cfg.get("FUNCTIONS_RUNNER_URL"):
        out["functions"] = _http_ok(cfg["FUNCTIONS_RUNNER_URL"].rstrip("/") + "/health")
    return out


COMPONENT_CHECK = check_components


def record_components(conn, cfg, now=None) -> int:
    interval = int(cfg.get("STATUS_INTERVAL", 120))
    now = now or _now()
    last = conn.execute("SELECT MAX(ts) FROM component_checks").fetchone()[0]
    if interval <= 0 or (last and last > _iso(now - timedelta(seconds=interval))):
        return 0
    results = COMPONENT_CHECK(conn, cfg)
    for comp, (ok, ms, detail) in results.items():
        conn.execute("INSERT INTO component_checks (component, ts, ok, latency_ms, detail) VALUES (?,?,?,?,?)",
                     (comp, _iso(now), 1 if ok else 0, ms, (detail or "")[:200]))
        prev = conn.execute("SELECT ok FROM component_checks WHERE component = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                            (comp, _iso(now))).fetchone()
        if not ok and prev is not None and not prev["ok"]:
            if _open_alert(conn, None, "component", comp, detail or "down"):
                _notify_admins(conn, f"{COMPONENTS[comp]} is failing", detail or "two checks in a row failed")
        elif ok:
            _close_alert(conn, None, "component", comp)
    conn.commit()
    return len(results)


def _notify_admins(conn, title, body):
    from .engine import _notify
    for a in conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchall():
        _notify(conn, a["id"], "monitoring", title, body, "#/admin")


# ---------------------------------------------------------------- traffic counting (sites served here)

_traffic, _traffic_lock, _last_flush = {}, threading.Lock(), [time.monotonic()]


def count_request(project_id: int, status: int, size: int):
    hour = _now().strftime("%Y-%m-%dT%H:00")
    with _traffic_lock:
        c = _traffic.setdefault((project_id, hour), [0, 0, 0, 0])
        c[0] += 1
        c[1] += 1 if 400 <= status < 500 else 0
        c[2] += 1 if status >= 500 else 0
        c[3] += max(0, size)


def flush_traffic(db_path) -> int:
    with _traffic_lock:
        items = list(_traffic.items())
        _traffic.clear()
        _last_flush[0] = time.monotonic()
    if not items:
        return 0
    conn = connect(db_path)
    try:
        for (pid, hour), (n, e4, e5, size) in items:
            conn.execute("INSERT INTO site_traffic (project_id, hour, requests, errors_4xx, errors_5xx, bytes_out) "
                         "VALUES (?,?,?,?,?,?) ON CONFLICT(project_id, hour) DO UPDATE SET requests = requests + excluded.requests, "
                         "errors_4xx = errors_4xx + excluded.errors_4xx, errors_5xx = errors_5xx + excluded.errors_5xx, "
                         "bytes_out = bytes_out + excluded.bytes_out", (pid, hour, n, e4, e5, size))
        conn.commit()
    except Exception:  # noqa: BLE001 - e.g. the project was deleted meanwhile; counts are best effort
        conn.rollback()
    finally:
        conn.close()
    return len(items)


@bp.after_app_request
def _count(resp):
    pid = g.get("traffic_project_id")
    if pid:
        size = resp.calculate_content_length() if not resp.is_streamed else None
        count_request(pid, resp.status_code, int(resp.headers.get("Content-Length") or size or 0))
        if time.monotonic() - _last_flush[0] > 10 or len(_traffic) > 500:
            flush_traffic(current_app.config["DATABASE"])
    return resp


# ---------------------------------------------------------------- container metrics (host collector)

# Worst wins when a project has several containers. Docker reports healthy/starting/unhealthy for
# containers with a health check, otherwise the plain state (running, restarting, exited...).
HEALTH_RANK = {"healthy": 0, "running": 0, "starting": 1, "created": 1, "paused": 2, "restarting": 3,
               "unhealthy": 4, "exited": 4, "dead": 4}


def _number(v, kind):
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        n = kind(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None

def ingest(conn, samples: list) -> int:
    """Store collector samples. Each: {"name": container name, "cpu_pct", "mem_bytes", "mem_limit", "net_rx",
    "net_tx", "blk_read", "blk_write"}. Containers are matched to projects by their Coolify resource id."""
    refs = {r["provider_ref"]: r["id"] for r in conn.execute(
        "SELECT id, provider_ref FROM projects WHERE provider_ref IS NOT NULL AND provider_ref != ''")}
    per_project = {}
    for s in samples[:2000]:
        name = str(s.get("name") or "")
        pid = next((refs[t] for t in name.replace("_", "-").split("-") if t in refs), None)
        if pid is None:
            continue
        acc = per_project.setdefault(pid, {"cpu_pct": 0.0, "mem_bytes": 0, "mem_limit": 0, "net_rx": 0, "net_tx": 0,
                                           "blk_read": 0, "blk_write": 0, "containers": 0, "cpu_limit": None,
                                           "pids": None, "restarts": None, "uptime_s": None, "health": None,
                                           "disk_bytes": None})
        for k in ("cpu_pct", "mem_bytes", "mem_limit", "net_rx", "net_tx", "blk_read", "blk_write"):
            try:
                acc[k] += float(s.get(k) or 0) if k == "cpu_pct" else int(s.get(k) or 0)
            except (TypeError, ValueError):
                pass
        # Optional fields (newer collectors): summed over the project's containers, uptime is the youngest
        # container's, health the worst one. A field no container reported stays NULL (never invented).
        for k in ("cpu_limit", "pids", "restarts", "disk_bytes"):
            v = _number(s.get(k), float if k == "cpu_limit" else int)
            if v is not None:
                acc[k] = (acc[k] or 0) + v
        up = _number(s.get("uptime_s"), int)
        if up is not None:
            acc["uptime_s"] = up if acc["uptime_s"] is None else min(acc["uptime_s"], up)
        h = str(s.get("health") or "")[:20] or None
        if h and HEALTH_RANK.get(h, 1) > HEALTH_RANK.get(acc["health"] or "", -1):
            acc["health"] = h
        acc["containers"] += 1
    now = utcnow()
    for pid, m in per_project.items():
        conn.execute("INSERT INTO app_metrics (project_id, ts, cpu_pct, mem_bytes, mem_limit, net_rx, net_tx, blk_read, "
                     "blk_write, containers, cpu_limit, pids, restarts, uptime_s, health, disk_bytes) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, now, round(m["cpu_pct"], 2), m["mem_bytes"], m["mem_limit"], m["net_rx"], m["net_tx"],
                      m["blk_read"], m["blk_write"], m["containers"],
                      round(m["cpu_limit"], 3) if m["cpu_limit"] is not None else None, m["pids"], m["restarts"],
                      m["uptime_s"], m["health"], m["disk_bytes"]))
        conn.commit()
        if m["mem_limit"] and m["mem_bytes"] > 0.9 * m["mem_limit"]:
            if _open_alert(conn, pid, "memory", "app", f"{m['mem_bytes'] // 1048576} MB of {m['mem_limit'] // 1048576} MB"):
                _owner_notify(conn, pid, "Your app is close to its memory limit",
                              f"It uses {m['mem_bytes'] // 1048576} MB of {m['mem_limit'] // 1048576} MB. It may be "
                              "restarted if it goes over.")
        elif m["mem_limit"]:
            _close_alert(conn, pid, "memory", "app")
        recent = [r["cpu_pct"] for r in conn.execute("SELECT cpu_pct FROM app_metrics WHERE project_id = ? "
                                                     "ORDER BY ts DESC LIMIT 3", (pid,))]
        if len(recent) == 3 and min(recent) > 90:
            if _open_alert(conn, pid, "cpu", "app", f"{recent[0]:.0f} % CPU"):
                _owner_notify(conn, pid, "Your app is using all its CPU", "Three samples in a row were above 90 %.")
        elif recent and recent[0] < 70:
            _close_alert(conn, pid, "cpu", "app")
    return len(per_project)


@bp.post("/api/internal/metrics")
def ingest_endpoint():
    import hmac
    token = current_app.config.get("METRICS_INGEST_TOKEN") or ""
    sent = request.headers.get("Authorization", "")
    if not token or not hmac.compare_digest(sent, "Bearer " + token):
        return jsonify(error="unauthorized"), 401
    body = request.get_json(silent=True) or {}
    samples = body.get("samples")
    if not isinstance(samples, list):
        return jsonify(error="samples must be a list"), 400
    return jsonify(projects=ingest(get_db(), samples))


# ---------------------------------------------------------------- sweep hook and retention

def sweep(conn, cfg) -> int:
    n = 0
    try:
        n += record_components(conn, cfg)
        n += probe_due(conn, cfg)
        n += check_certificates(conn, cfg)
    except Exception:  # noqa: BLE001 - monitoring must never break the worker loop
        log.exception("monitor sweep")
    flush_traffic(cfg["DATABASE"]) if cfg.get("DATABASE") else None
    try:
        from .infra import sweep as edge_sweep
        edge_sweep(conn, cfg)               # request log retention (kova.infra)
    except Exception:  # noqa: BLE001
        log.exception("edge log retention")
    keep = _iso(_now() - timedelta(days=int(cfg.get("METRICS_KEEP_DAYS", KEEP_DAYS))))
    for table, col in (("uptime_checks", "ts"), ("component_checks", "ts"), ("app_metrics", "ts"),
                       ("site_traffic", "hour"), ("monitor_alerts", "closed_at")):
        conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (keep,))
    conn.commit()
    return n


# ---------------------------------------------------------------- project monitoring API

def _range():
    hours = {"1h": 1, "24h": 24, "7d": 168, "30d": 720, "90d": 2160}.get(request.args.get("range", "24h"), 24)
    return hours, _iso(_now() - timedelta(hours=hours))


@bp.get("/api/projects/<slug>/monitoring")
@login_required
def project_monitoring(slug):
    from .projects import _load_project
    p = _load_project(slug)
    if p is None:
        return jsonify(error="Project not found."), 404
    db = get_db()
    hours, since = _range()
    checks = db.execute("SELECT ts, ok, status_code, latency_ms, error FROM uptime_checks WHERE project_id = ? AND ts >= ? "
                        "ORDER BY ts", (p["id"], since)).fetchall()
    ok = [c for c in checks if c["ok"]]
    lat = sorted(c["latency_ms"] for c in ok if c["latency_ms"] is not None)
    metrics = db.execute("SELECT ts, cpu_pct, mem_bytes, mem_limit, net_rx, net_tx, blk_read, blk_write, containers "
                         "FROM app_metrics WHERE project_id = ? AND ts >= ? ORDER BY ts", (p["id"], since)).fetchall()
    traffic = db.execute("SELECT hour, requests, errors_4xx, errors_5xx, bytes_out FROM site_traffic WHERE project_id = ? "
                         "AND hour >= ? ORDER BY hour", (p["id"], since[:13] + ":00")).fetchall()
    alerts = db.execute("SELECT kind, subject, state, detail, opened_at, closed_at FROM monitor_alerts WHERE project_id = ? "
                        "ORDER BY id DESC LIMIT 20", (p["id"],)).fetchall()
    builds = db.execute("SELECT COUNT(*) n, AVG(duration_ms) avg_ms, SUM(status = 'failed') failed FROM deployments "
                        "WHERE project_id = ? AND created_at >= ?", (p["id"], since)).fetchone()
    certs = db.execute("SELECT s.hostname, s.expires_at, s.error, s.checked_at FROM ssl_checks s JOIN domains d "
                       "ON d.hostname = s.hostname WHERE d.project_id = ?", (p["id"],)).fetchall()
    total = sum(t["requests"] for t in traffic)
    return jsonify(
        range_hours=hours, interval_s=int(current_app.config.get("MONITOR_INTERVAL", 300)),
        uptime={"checks": len(checks), "up": len(ok), "percent": round(100 * len(ok) / len(checks), 3) if checks else None,
                "p50_ms": lat[len(lat) // 2] if lat else None,
                "p95_ms": lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else None,
                "series": [dict(c) for c in checks[-500:]]},
        metrics={"collector": bool(metrics), "series": [dict(m) for m in metrics[-500:]]},
        traffic={"requests": total, "errors_4xx": sum(t["errors_4xx"] for t in traffic),
                 "errors_5xx": sum(t["errors_5xx"] for t in traffic), "bytes_out": sum(t["bytes_out"] for t in traffic),
                 "error_rate": round(sum(t["errors_5xx"] for t in traffic) / total, 4) if total else None,
                 "series": [dict(t) for t in traffic]},
        builds={"count": builds["n"] or 0, "failed": builds["failed"] or 0,
                "avg_ms": round(builds["avg_ms"]) if builds["avg_ms"] is not None else None},
        certificates=[dict(c) for c in certs], alerts=[dict(a) for a in alerts])


COLLECTOR_FRESH_S = 300        # no sample from anyone for this long: the host collector is not running
MAX_POINTS = 240


def _ts(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def _rates(rows: list) -> list:
    """Per-sample network rates (bytes/s) from the cumulative docker counters. A drop means the container
    restarted (counters start again), so that interval has no rate rather than a negative or invented one."""
    out, prev = [], None
    for r in rows:
        rx = tx = None
        if prev is not None:
            dt = _ts(r["ts"]) - _ts(prev["ts"])
            if dt > 0 and r["net_rx"] >= prev["net_rx"] and r["net_tx"] >= prev["net_tx"]:
                rx, tx = (r["net_rx"] - prev["net_rx"]) / dt, (r["net_tx"] - prev["net_tx"]) / dt
        out.append((rx, tx))
        prev = r
    return out


def _cpu_of_limit(cpu_pct, cpu_limit):
    """docker stats CPU % is relative to one host CPU; as a share of the container's own CPU allowance."""
    return round(cpu_pct / cpu_limit, 1) if cpu_pct is not None and cpu_limit else None


def compute_report(db, p, hours: int) -> dict:
    since = _iso(_now() - timedelta(hours=hours))
    rows = db.execute("SELECT ts, cpu_pct, mem_bytes, mem_limit, net_rx, net_tx, blk_read, blk_write, containers, cpu_limit, "
                      "pids, restarts, uptime_s, health, disk_bytes FROM app_metrics WHERE project_id = ? AND ts >= ? "
                      "ORDER BY ts", (p["id"], since)).fetchall()
    newest_any = db.execute("SELECT MAX(ts) FROM app_metrics").fetchone()[0]
    collector = bool(newest_any) and (_now().timestamp() - _ts(newest_any)) < COLLECTOR_FRESH_S
    allocated = {"cpus": p["limits_cpus"] or None, "memory": p["limits_memory"] or None}
    if not p["provider_ref"]:
        state = "not_deployed"
    elif not collector:
        state = "collector_offline"
    elif not rows or (_now().timestamp() - _ts(rows[-1]["ts"])) > COLLECTOR_FRESH_S:
        state = "collecting"
    else:
        state = "live"
    rates = _rates(rows)
    latest = None
    if rows:
        r = rows[-1]
        latest = dict(r) | {
            "age_s": int(_now().timestamp() - _ts(r["ts"])),
            "cpu_of_limit_pct": _cpu_of_limit(r["cpu_pct"], r["cpu_limit"]),
            "mem_pct": round(100 * r["mem_bytes"] / r["mem_limit"], 1) if r["mem_limit"] else None,
            "net_rx_rate": rates[-1][0], "net_tx_rate": rates[-1][1]}
        disk = next((x["disk_bytes"] for x in reversed(rows) if x["disk_bytes"] is not None), None)
        latest["disk_bytes"] = disk
    def peak(vals):
        vals = [v for v in vals if v is not None]
        return max(vals) if vals else None
    peaks = {"cpu_pct": peak(r["cpu_pct"] for r in rows),
             "cpu_of_limit_pct": peak(_cpu_of_limit(r["cpu_pct"], r["cpu_limit"]) for r in rows),
             "mem_bytes": peak(r["mem_bytes"] for r in rows), "pids": peak(r["pids"] for r in rows),
             "net_rx_rate": peak(x[0] for x in rates), "net_tx_rate": peak(x[1] for x in rates)} if rows else None
    # Downsample to at most MAX_POINTS buckets: CPU averaged, memory and rates at their bucket maximum.
    series = []
    if rows:
        size = max(1, -(-len(rows) // MAX_POINTS))
        for i in range(0, len(rows), size):
            chunk, rchunk = rows[i:i + size], rates[i:i + size]
            cpus = [c["cpu_pct"] for c in chunk if c["cpu_pct"] is not None]
            series.append({"ts": chunk[-1]["ts"], "cpu_pct": round(sum(cpus) / len(cpus), 2) if cpus else None,
                           "cpu_of_limit_pct": _cpu_of_limit(sum(cpus) / len(cpus) if cpus else None, chunk[-1]["cpu_limit"]),
                           "mem_bytes": peak(c["mem_bytes"] for c in chunk), "mem_limit": chunk[-1]["mem_limit"],
                           "net_rx_rate": peak(x[0] for x in rchunk), "net_tx_rate": peak(x[1] for x in rchunk)})
    return {"state": state, "range_hours": hours, "samples": len(rows), "allocated": allocated,
            "enforced": {"cpus": latest["cpu_limit"] if latest else None, "memory_bytes": latest["mem_limit"] if latest else None},
            "latest": latest, "peaks": peaks, "series": series,
            "keep_days": int(current_app.config.get("METRICS_KEEP_DAYS", KEEP_DAYS))}


@bp.get("/api/projects/<slug>/compute")
@login_required
def project_compute(slug):
    from .projects import _load_project
    p = _load_project(slug)
    if p is None:
        return jsonify(error="Project not found."), 404
    hours, _ = _range()
    return jsonify(compute_report(get_db(), p, hours))


# ---------------------------------------------------------------- public status page and incidents

def component_status(db, days=90) -> list:
    since = _iso(_now() - timedelta(days=days))
    out = []
    for comp, label in COMPONENTS.items():
        last = db.execute("SELECT ok, ts FROM component_checks WHERE component = ? ORDER BY ts DESC LIMIT 1", (comp,)).fetchone()
        if last is None:
            continue
        daily = db.execute("SELECT substr(ts, 1, 10) d, AVG(ok) up, COUNT(*) n FROM component_checks WHERE component = ? "
                           "AND ts >= ? GROUP BY d ORDER BY d", (comp, since)).fetchall()
        total = db.execute("SELECT AVG(ok) FROM component_checks WHERE component = ? AND ts >= ?", (comp, since)).fetchone()[0]
        out.append({"id": comp, "name": label, "state": "operational" if last["ok"] else "outage", "checked_at": last["ts"],
                    "uptime_percent": round(100 * total, 3) if total is not None else None,
                    "days": [{"day": d["d"], "uptime_percent": round(100 * d["up"], 2), "checks": d["n"]} for d in daily]})
    return out


def _incidents(db, active_only=False):
    rows = db.execute("SELECT * FROM incidents WHERE " + (
        "status NOT IN ('resolved','completed')" if active_only else "created_at >= ?") + " ORDER BY id DESC LIMIT 50",
        () if active_only else (_iso(_now() - timedelta(days=14)),)).fetchall()
    out = []
    for r in rows:
        ups = db.execute("SELECT ts, status, body FROM incident_updates WHERE incident_id = ? ORDER BY id DESC", (r["id"],))
        out.append({"id": r["id"], "kind": r["kind"], "title": r["title"], "impact": r["impact"], "status": r["status"],
                    "components": [c for c in r["components"].split(",") if c], "starts_at": r["starts_at"],
                    "ends_at": r["ends_at"], "created_at": r["created_at"], "resolved_at": r["resolved_at"],
                    "updates": [dict(u) for u in ups]})
    return out


def public_status(db) -> dict:
    comps = component_status(db)
    active = _incidents(db, active_only=True)
    worst = max((IMPACTS.index(i["impact"]) for i in active if i["kind"] == "incident"), default=0)
    down = [c for c in comps if c["state"] != "operational"]
    overall = ("major_outage" if worst >= 2 or len(down) > 1 else "partial_outage" if down or worst == 1
               else "maintenance" if any(i["status"] == "in_progress" for i in active) else "operational")
    return {"status": overall, "components": comps, "active": active, "recent": _incidents(db), "generated_at": utcnow()}


@bp.get("/api/public/status")
def status_json():
    resp = jsonify(public_status(get_db()))
    resp.headers["Cache-Control"] = "public, max-age=30"
    return resp


@bp.get("/status")
def status_page():
    return render_template("status.html", s=public_status(get_db()), platform_name=current_app.config["PLATFORM_NAME"])


def _admin():
    u = current_user()
    return u if u and u["role"] == "admin" else None


@bp.post("/api/admin/incidents")
@login_required
def create_incident():
    user = _admin()
    if user is None:
        return jsonify(error="Administrators only."), 403
    d = request.get_json(silent=True) or {}
    kind = d.get("kind") if d.get("kind") in ("incident", "maintenance") else "incident"
    title, body = str(d.get("title") or "").strip()[:200], str(d.get("body") or "").strip()[:4000]
    impact = d.get("impact") if d.get("impact") in IMPACTS else ("none" if kind == "maintenance" else "minor")
    comps = [c for c in (d.get("components") or []) if c in COMPONENTS]
    if not title or not body:
        return jsonify(error="Give a title and a first update."), 422
    status = "scheduled" if kind == "maintenance" else "investigating"
    db, now = get_db(), utcnow()
    cur = db.execute("INSERT INTO incidents (kind, title, impact, status, components, starts_at, ends_at, created_by, "
                     "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (kind, title, impact, status, ",".join(comps), d.get("starts_at") or now, d.get("ends_at"),
                      user["id"], now, now))
    db.execute("INSERT INTO incident_updates (incident_id, ts, status, body, created_by) VALUES (?,?,?,?,?)",
               (cur.lastrowid, now, status, body, user["id"]))
    db.commit()
    if d.get("notify") and (impact in ("major", "critical") or kind == "maintenance"):
        _notify_owners(db, ("Scheduled maintenance: " if kind == "maintenance" else "Service incident: ") + title, body)
    audit("incident.created", actor_id=user["id"], target=title, detail=kind)
    return jsonify(incident=_incidents(db)[0]), 201


@bp.post("/api/admin/incidents/<int:incident_id>/updates")
@login_required
def update_incident(incident_id):
    user = _admin()
    if user is None:
        return jsonify(error="Administrators only."), 403
    db = get_db()
    inc = db.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if inc is None:
        return jsonify(error="Incident not found."), 404
    d = request.get_json(silent=True) or {}
    states = MAINTENANCE_STATES if inc["kind"] == "maintenance" else INCIDENT_STATES
    status, body = d.get("status"), str(d.get("body") or "").strip()[:4000]
    if status not in states or not body:
        return jsonify(error="Give a status (" + ", ".join(states) + ") and the update text."), 422
    now = utcnow()
    db.execute("INSERT INTO incident_updates (incident_id, ts, status, body, created_by) VALUES (?,?,?,?,?)",
               (incident_id, now, status, body, user["id"]))
    db.execute("UPDATE incidents SET status = ?, updated_at = ?, resolved_at = ? WHERE id = ?",
               (status, now, now if status in ("resolved", "completed") else None, incident_id))
    db.commit()
    audit("incident.updated", actor_id=user["id"], target=inc["title"], detail=status)
    return jsonify(ok=True)


def _notify_owners(db, title, body):
    from .engine import _notify
    for u in db.execute("SELECT DISTINCT owner_id FROM projects").fetchall():
        _notify(db, u["owner_id"], "status", title, body, "/status")


@bp.get("/api/admin/monitoring")
@login_required
def admin_monitoring():
    if _admin() is None:
        return jsonify(error="Administrators only."), 403
    db = get_db()
    alerts = db.execute("SELECT a.*, p.slug FROM monitor_alerts a LEFT JOIN projects p ON p.id = a.project_id "
                        "WHERE a.state = 'open' ORDER BY a.id DESC LIMIT 200").fetchall()
    return jsonify(components=component_status(db, 30), open_alerts=[dict(a) for a in alerts],
                   incidents=_incidents(db))
