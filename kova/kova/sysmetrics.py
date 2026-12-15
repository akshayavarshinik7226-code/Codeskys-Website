"""Host metrics, platform usage and capacity estimates for administrators.

Everything is read from the machine Codeskys runs on (``/proc``, ``statvfs``) and
from the database — no agent, no external service, negligible overhead. One
sample is stored per ``SAMPLE_EVERY`` seconds by the worker's sweep (for the
history chart) and kept for ``RETENTION_DAYS``.

Capacity numbers are **estimates** derived from measured totals and the
configured per-app limits; the response lists every assumption. They describe
*this* server — not a promise of what any number of users can run.
"""
from __future__ import annotations

import os
import shutil
import time
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request

from .auth import admin_required
from .db import get_db, utcnow

bp = Blueprint("sysmetrics", __name__, url_prefix="/api/admin/system")

SAMPLE_EVERY = 60
RETENTION_DAYS = 7
RESERVED_BYTES = 1536 * 1024 * 1024        # OS + Docker + Coolify + proxy + Codeskys itself
BUILD_BYTES = 1536 * 1024 * 1024           # a typical npm/Next.js/pip build peak
TYPICAL_APP_BYTES = 160 * 1024 * 1024      # what a small student app actually uses at rest
_last = {"cpu": None, "ts": 0.0}


def _units(value: str) -> int:
    value = value.strip().upper()
    mult = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}
    if value and value[-1] in mult:
        return int(float(value[:-1]) * mult[value[-1]])
    return int(float(value or 0))


def _win_cpu_times():
    """(idle, total) from GetSystemTimes (kernel time includes idle time)."""
    import ctypes
    from ctypes import wintypes
    idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    ft = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime
    return ft(idle), ft(kernel) + ft(user)


def _win_memory():
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    swap_total = max(0, m.ullTotalPageFile - m.ullTotalPhys)
    swap_free = max(0, m.ullAvailPageFile - m.ullAvailPhys)
    return {"total_bytes": m.ullTotalPhys, "available_bytes": m.ullAvailPhys, "used_bytes": m.ullTotalPhys - m.ullAvailPhys,
            "swap_total_bytes": swap_total, "swap_free_bytes": min(swap_free, swap_total)}


def cpu_times():
    if os.name == "nt":
        try:
            return _win_cpu_times()
        except (OSError, AttributeError):
            return None
    try:
        with open("/proc/stat") as fh:
            parts = [int(x) for x in fh.readline().split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        return idle, sum(parts)
    except (OSError, ValueError, IndexError):
        return None


def cpu_percent(interval: float = 0.2):
    """CPU use since the previous call, or over ``interval`` seconds on the first call."""
    first = _last["cpu"] if _last["cpu"] and time.time() - _last["ts"] < 600 else None
    if first is None:
        first = cpu_times()
        if first is None:
            return None
        time.sleep(interval)
    second = cpu_times()
    _last.update(cpu=second, ts=time.time())
    if not second or second[1] == first[1]:
        return None
    return round(100.0 * (1 - (second[0] - first[0]) / (second[1] - first[1])), 1)


def memory():
    if os.name == "nt":
        try:
            return _win_memory()
        except (OSError, AttributeError):
            return None
    info = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                key, value = line.split(":", 1)
                info[key] = int(value.split()[0]) * 1024
    except (OSError, ValueError):
        return None
    total, avail = info.get("MemTotal", 0), info.get("MemAvailable", info.get("MemFree", 0))
    return {"total_bytes": total, "available_bytes": avail, "used_bytes": total - avail,
            "swap_total_bytes": info.get("SwapTotal", 0), "swap_free_bytes": info.get("SwapFree", 0)}


def disk(path):
    try:
        usage = shutil.disk_usage(path)          # statvfs on Linux, GetDiskFreeSpaceEx on Windows
    except OSError:
        return None
    total, free = usage.total, usage.free
    return {"path_label": "instance", "total_bytes": total, "free_bytes": free, "used_bytes": total - free}


def dir_size(path, limit=200000) -> int:
    total, n = 0, 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            n += 1
            if n > limit:
                return total
    return total


def host():
    try:
        load = os.getloadavg()
    except (OSError, AttributeError):      # Windows has no load average
        load = (None, None, None)
    try:
        with open("/proc/uptime") as fh:
            uptime = int(float(fh.read().split()[0]))
    except (OSError, ValueError):
        uptime = None
    return {"cpu_cores": os.cpu_count() or 1, "cpu_percent": cpu_percent(), "load": list(load),
            "memory": memory(), "disk": disk(current_app.config["INSTANCE_DIR"]), "uptime_seconds": uptime}


def platform(db):
    def one(sql, *a):
        return db.execute(sql, a).fetchone()[0]
    cfg = current_app.config
    by_provider = {r["provider"]: r["n"] for r in db.execute(
        "SELECT d.provider, COUNT(*) AS n FROM projects p JOIN deployments d ON d.id = p.current_deployment_id "
        "WHERE d.status = 'ready' GROUP BY d.provider").fetchall()}
    return {
        "users": one("SELECT COUNT(*) FROM users"),
        "projects": one("SELECT COUNT(*) FROM projects"),
        "live_by_engine": by_provider,
        "building": one("SELECT COUNT(*) FROM deployments WHERE status IN ('queued','building')"),
        "queue_depth": one("SELECT COUNT(*) FROM jobs WHERE state IN ('pending','running')"),
        "failed_jobs_24h": one("SELECT COUNT(*) FROM jobs WHERE state = 'failed' AND updated_at >= ?",
                               (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")),
        "storage": {"database_bytes": _size(cfg["DATABASE"]) + _size(cfg["DATABASE"] + "-wal"),
                    "static_artifacts_bytes": dir_size(cfg["ARTIFACT_DIR"]),
                    "uploads_bytes": dir_size(os.path.join(cfg["INSTANCE_DIR"], "uploads")) + dir_size(cfg["UPLOAD_DIR"])},
    }


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def capacity(h, p):
    cfg = current_app.config
    mem = (h.get("memory") or {}).get("total_bytes") or 0
    cores = h["cpu_cores"]
    per_app = _units(cfg.get("BUILD_MEMORY", "512M") or "512M")
    per_cpu = float(cfg.get("BUILD_CPUS", "0.5") or 0.5)
    usable = max(0, mem - RESERVED_BYTES)
    static_count = p["live_by_engine"].get("static", 0)
    # Measured average, but never below 5 MB: a handful of tiny test sites would otherwise promise millions.
    avg_site = max(5 * 1024 * 1024, (p["storage"]["static_artifacts_bytes"] / static_count) if static_count else 0)
    free = (h.get("disk") or {}).get("free_bytes") or 0
    builds = max(1, min(max(1, cores - 1), usable // BUILD_BYTES)) if usable else 0
    return {
        "concurrent_builds": builds,
        "active_apps_guaranteed": int(usable // per_app) if per_app else None,
        "active_apps_typical": int(usable // TYPICAL_APP_BYTES),
        "cpu_oversubscription_at_guaranteed": round((usable // per_app) * per_cpu / cores, 1) if per_app else None,
        "static_sites_by_disk": int(free * 0.8 // max(avg_site, 1)),
        "assumptions": [
            f"{RESERVED_BYTES // 1024 ** 2} MB is reserved for the OS, Docker, Coolify, the proxy and Codeskys.",
            f"Each container app may use up to its limit of {cfg.get('BUILD_MEMORY', '512M')} RAM and "
            f"{per_cpu} CPU; 'typical' assumes {TYPICAL_APP_BYTES // 1024 ** 2} MB actually in use.",
            f"A build peaks at about {BUILD_BYTES // 1024 ** 2} MB RAM and one CPU core; one core stays free.",
            f"Static sites need no container and no RAM while idle; disk estimate uses "
            f"{avg_site / 1024 ** 2:.1f} MB per site (earlier versions kept for rollback add to this) and "
            "keeps 20% of the disk free. The real limits for static sites are request throughput and bandwidth.",
            "These are planning estimates for this one server. Measure under real load before admitting a cohort.",
        ],
    }


def maybe_sample(conn, app_config):
    """Store one sample every SAMPLE_EVERY seconds and prune old ones. Cheap; never raises."""
    try:
        row = conn.execute("SELECT MAX(ts) AS ts FROM metrics_samples").fetchone()
        now = datetime.now(timezone.utc)
        if row["ts"] and (now - datetime.fromisoformat(row["ts"])).total_seconds() < SAMPLE_EVERY:
            return False
        m = memory() or {}
        d = disk(app_config.get("INSTANCE_DIR") or ".") or {}
        live = conn.execute("SELECT COUNT(*) FROM projects p JOIN deployments d ON d.id = p.current_deployment_id "
                            "WHERE d.status = 'ready'").fetchone()[0]
        building = conn.execute("SELECT COUNT(*) FROM deployments WHERE status IN ('queued','building')").fetchone()[0]
        depth = conn.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('pending','running')").fetchone()[0]
        try:
            load1 = os.getloadavg()[0]
        except (OSError, AttributeError):
            load1 = None
        conn.execute("INSERT OR REPLACE INTO metrics_samples VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (now.isoformat(timespec="seconds"), cpu_percent(0.05), load1, m.get("used_bytes"),
                      m.get("total_bytes"), d.get("used_bytes"), d.get("total_bytes"), live, building, depth))
        conn.execute("DELETE FROM metrics_samples WHERE ts < ?",
                     ((now - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds"),))
        conn.commit()
        return True
    except Exception:  # noqa: BLE001 - metrics must never break the worker
        return False


@bp.get("")
@admin_required
def system():
    db = get_db()
    h = host()
    p = platform(db)
    alerts = []
    m, d = h.get("memory") or {}, h.get("disk") or {}
    if m.get("total_bytes") and m["available_bytes"] / m["total_bytes"] < 0.1:
        alerts.append({"level": "error", "text": "Less than 10% of memory is available."})
    if d.get("total_bytes") and d["free_bytes"] / d["total_bytes"] < 0.15:
        alerts.append({"level": "error", "text": "Less than 15% of disk space is free."})
    if h["load"][0] and h["load"][0] > h["cpu_cores"] * 1.5:
        alerts.append({"level": "warn", "text": "CPU load is above 1.5× the number of cores."})
    if p["queue_depth"] > 20:
        alerts.append({"level": "warn", "text": f"{p['queue_depth']} jobs are waiting in the queue."})
    return jsonify(host=h, platform=p, capacity=capacity(h, p), alerts=alerts, measured_at=utcnow())


@bp.get("/history")
@admin_required
def history():
    hours = max(1, min(request.args.get("hours", 24, type=int), 24 * RETENTION_DAYS))
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    rows = get_db().execute("SELECT * FROM metrics_samples WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
    return jsonify(samples=[dict(r) for r in rows], interval_seconds=SAMPLE_EVERY)
