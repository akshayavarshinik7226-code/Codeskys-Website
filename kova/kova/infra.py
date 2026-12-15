"""Infrastructure consoles: edge request log, web security events, database studio and build runners.

Everything here is measured or read, never estimated:

* **Edge request log** — every request Codeskys itself serves for a project (uploaded sites under ``/live/``,
  ``/sites/`` and their own host names, HTTP functions) is recorded: time, method, path, status, server time,
  bytes, encoding, cache outcome and a masked client address (IPv4 ``a.b.c.x``, IPv6 first four groups). Apps that
  run in their own container are reached directly on their port, not through Codeskys, so they have no request log
  and the console says so. Kept ``EDGE_KEEP_DAYS`` days and at most ``EDGE_MAX_ROWS`` rows per project.
* **Security events** — each logged request is matched against fixed detection rules (path traversal, probes for
  secret files and admin panels, SQL injection, script injection, command injection, scanner user agents). This is
  detection, not blocking: there is no web application firewall on this server, and the console says that too.
* **Database studio** — SQLite database files inside the project's stored deployment archive: schema, foreign keys,
  indexes, row counts and read-only SQL. Queries run on a private copy opened read-only and immutable, with an
  authorizer that allows only reads (no ATTACH, no writes, no PRAGMA other than introspection), a time limit and a
  row limit. Managed databases (kova.dbservice) are listed with their own state.
* **Build runners** — the workers that run this project's jobs, the job queue, deployment history with per-stage
  timing taken from the deployment log, and the host's CPU / memory samples (kova.sysmetrics, percentages only).
"""
from __future__ import annotations

import ipaddress
import logging
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

from flask import Blueprint, current_app, g, jsonify, request

from .auth import login_required
from .db import connect, get_db

bp = Blueprint("infra", __name__, url_prefix="/api")
log = logging.getLogger("kova.infra")

EDGE_KEEP_DAYS = 14
EDGE_MAX_ROWS = 20000
RANGES = {"1h": (1, 60), "24h": (24, 48), "7d": (168, 84)}     # hours, buckets

# ---------------------------------------------------------------------------------------------- detection rules

RULES = {
    "traversal": ("high", "Path traversal", re.compile(r"(\.\./|\.\.\\|%2e%2e|\.\.%2f)", re.I)),
    "sqli": ("high", "SQL injection pattern", re.compile(
        r"(union(\s|\+|/\*.*?\*/)+select|'\s*or\s+'?\d+'?\s*=\s*'?\d|\bsleep\s*\(\s*\d|benchmark\s*\(|information_schema|"
        r"\bor\s+1\s*=\s*1\b|;\s*drop\s+table)", re.I)),
    "cmd": ("high", "Command injection pattern", re.compile(r"(;|\||&&)\s*(cat|ls|id|whoami|wget|curl|nc|bash|sh)\b|\$\(|`", re.I)),
    "xss": ("medium", "Script injection pattern", re.compile(r"(<\s*script|javascript:|on(error|load)\s*=|<\s*svg[^>]*on\w+\s*=)", re.I)),
    "probe": ("medium", "Sensitive file or admin probe", re.compile(
        r"(^|/)(\.env(\.\w+)?$|\.git(/|$)|\.svn/|\.hg/|\.htaccess$|\.htpasswd$|\.ds_store$|wp-(login|admin|config)|xmlrpc\.php|"
        r"phpmyadmin|server-status|\.aws/|id_rsa|config\.php|web\.config$|[\w-]+\.(sql|bak|old|swp)$|backup\.(zip|tar|gz)$|"
        r"actuator/|\.well-known/security\.txt\.bak|cgi-bin/)", re.I)),
    "scanner": ("low", "Scanner user agent", re.compile(
        r"(sqlmap|nikto|nmap|masscan|zgrab|nuclei|acunetix|wpscan|dirbuster|gobuster|ffuf|wfuzz|hydra|netsparker|"
        r"burp|openvas|whatweb|jaeles|httpx)", re.I)),
}
SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
UA_CLASSES = (("scanner", RULES["scanner"][2]),
              ("bot", re.compile(r"(bot|crawler|spider|slurp|facebookexternalhit|preview|monitor|uptime)", re.I)),
              ("cli", re.compile(r"(curl|wget|python-requests|python-urllib|httpie|go-http-client|okhttp|axios|"
                                 r"node-fetch|powershell|java/|libwww|aiohttp|playwright|headless)", re.I)),
              ("browser", re.compile(r"mozilla/", re.I)))
BURST_PER_MIN = 120


def classify_ua(ua: str) -> str:
    if not ua:
        return "none"
    for name, rx in UA_CLASSES:
        if rx.search(ua):
            return name
    return "other"


def signals_for(path: str, query: str, ua: str) -> list:
    text = path + ("?" + query if query else "")
    decoded = unquote(unquote(text))
    out = [k for k, (_, _, rx) in RULES.items() if k != "scanner" and (rx.search(text) or rx.search(decoded))]
    if ua and RULES["scanner"][2].search(ua):
        out.append("scanner")
    return out


def mask_client(addr: str) -> tuple:
    """(masked address, scope) — never the full address."""
    try:
        ip = ipaddress.ip_address((addr or "").split("%")[0])
    except ValueError:
        return "unknown", "unknown"
    scope = "loopback" if ip.is_loopback else "private" if ip.is_private else "public"
    if ip.version == 4:
        a, b, c, _ = str(ip).split(".")
        return f"{a}.{b}.{c}.x", scope
    return ":".join(ip.exploded.split(":")[:4]) + "::/64", scope


# ---------------------------------------------------------------------------------------------- request log

_buf, _lock, _last = [], threading.Lock(), [time.monotonic()]


@bp.before_app_request
def _start_clock():
    g.edge_t0 = time.perf_counter()


@bp.after_app_request
def _record(resp):
    pid = g.get("traffic_project_id")
    if not pid:
        return resp
    try:
        ms = round((time.perf_counter() - g.get("edge_t0", time.perf_counter())) * 1000, 2)
        size = int(resp.headers.get("Content-Length") or (resp.calculate_content_length() if not resp.is_streamed else 0) or 0)
        ua = (request.headers.get("User-Agent") or "")[:300]
        client, scope = mask_client(request.remote_addr or "")
        path, query = request.path[:400], request.query_string.decode("latin-1", "replace")[:400]
        cc = resp.headers.get("Cache-Control", "")
        cache = "revalidated" if resp.status_code == 304 else "immutable" if "immutable" in cc else \
            "no-store" if "no-store" in cc else "no-cache" if "no-cache" in cc else ("max-age" if "max-age" in cc else "")
        ref = request.headers.get("Referer") or ""
        ref_host = re.sub(r"^[a-z]+://", "", ref, flags=re.I).split("/", 1)[0][:120] if ref else ""
        row = (pid, datetime.now(timezone.utc).isoformat(timespec="milliseconds"), request.method[:10], path, query,
               resp.status_code, ms, size, client, scope, ua, classify_ua(ua), ref_host,
               resp.headers.get("Content-Encoding", "") or "identity", cache,
               (resp.mimetype or "")[:80], ",".join(signals_for(path, query, ua)), (request.host or "")[:120])
        with _lock:
            _buf.append(row)
            due = len(_buf) >= 50 or time.monotonic() - _last[0] > 5
        if due:
            flush(current_app.config["DATABASE"])
    except Exception:  # noqa: BLE001 - logging a request must never break serving it
        log.exception("edge log")
    return resp


def flush(db_path) -> int:
    with _lock:
        rows = _buf[:]
        _buf.clear()
        _last[0] = time.monotonic()
    if not rows:
        return 0
    conn = connect(db_path)
    try:
        conn.executemany("INSERT INTO edge_requests (project_id, ts, method, path, query, status, ms, bytes, client, scope, "
                         "ua, ua_class, referer, encoding, cache, content_type, signals, host) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        conn.commit()
    except sqlite3.Error:      # e.g. a project was deleted meanwhile: the log is best effort
        conn.rollback()
    finally:
        conn.close()
    return len(rows)


def sweep(conn, cfg) -> int:
    """Retention: drop rows older than EDGE_KEEP_DAYS and keep at most EDGE_MAX_ROWS per project."""
    if cfg.get("DATABASE"):
        flush(cfg["DATABASE"])
    keep = (datetime.now(timezone.utc) - timedelta(days=EDGE_KEEP_DAYS)).isoformat(timespec="milliseconds")
    n = conn.execute("DELETE FROM edge_requests WHERE ts < ?", (keep,)).rowcount
    for r in conn.execute("SELECT project_id, COUNT(*) c FROM edge_requests GROUP BY project_id HAVING c > ?",
                          (EDGE_MAX_ROWS,)).fetchall():
        n += conn.execute("DELETE FROM edge_requests WHERE project_id = ? AND id <= (SELECT id FROM edge_requests "
                          "WHERE project_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                          (r["project_id"], r["project_id"], EDGE_MAX_ROWS)).rowcount
    conn.commit()
    return n


# ---------------------------------------------------------------------------------------------- helpers

def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _not_found():
    return jsonify(error="Project not found."), 404


def _range():
    key = request.args.get("range", "24h")
    hours, buckets = RANGES.get(key, RANGES["24h"])
    now = datetime.now(timezone.utc)
    return key if key in RANGES else "24h", now - timedelta(hours=hours), now, buckets


def _pct(sorted_vals, q):
    if not sorted_vals:
        return None
    return round(sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * q))], 2)


def _serving(db, p) -> dict:
    """How the project's production traffic reaches it, which decides whether Codeskys can see requests."""
    from . import engine
    dep = db.execute("SELECT id, number, status, provider, url, expires_at FROM deployments WHERE id = ?",
                     (p["current_deployment_id"],)).fetchone() if p["current_deployment_id"] else None
    fns = db.execute("SELECT COUNT(*) FROM functions WHERE project_id = ? AND http_enabled = 1", (p["id"],)).fetchone()[0]
    if dep is None or dep["status"] != "ready":
        mode = "none"
    elif dep["provider"] == engine.STATIC or dep["provider"] == "simulator":
        mode = "codeskys"
    else:
        mode = "direct"
    return {"mode": mode, "http_functions": fns, "provider": dep["provider"] if dep else None,
            "deployment": {"id": dep["id"], "number": dep["number"], "status": dep["status"]} if dep else None}


def _site_rules(db, p, serving) -> dict:
    """The live site's own ``_redirects`` / ``_headers`` rules (kova.uploads.site_rules), when Codeskys serves it."""
    if serving["mode"] != "codeskys" or not p["current_deployment_id"]:
        return {"redirects": [], "headers": []}
    dep = db.execute("SELECT source_dir FROM deployments WHERE id = ?", (p["current_deployment_id"],)).fetchone()
    try:
        from .uploads import safe_site_path, site_rules
        root = safe_site_path(current_app.config, dep["source_dir"]) if dep and dep["source_dir"] else None
        if root is not None and root.is_dir():
            return site_rules(root)
    except Exception:  # noqa: BLE001 - a broken rules file must not break the console
        log.exception("site rules")
    return {"redirects": [], "headers": []}


def _origin(cfg) -> dict:
    tz = time.strftime("%Z") or ""
    offset = -time.timezone if not time.localtime().tm_isdst else -time.altzone
    public = cfg.get("PUBLIC_URL") or ""
    return {"timezone": tz, "utc_offset_minutes": offset // 60, "public_url": public,
            "https": public.startswith("https://"), "local": "127.0.0.1" in public or "localhost" in public}


# ---------------------------------------------------------------------------------------------- edge network

@bp.get("/projects/<slug>/edge")
@login_required
def edge(slug):
    p = _project(slug)
    if p is None:
        return _not_found()
    flush(current_app.config["DATABASE"])
    db = get_db()
    key, since, now, buckets = _range()
    rows = db.execute("SELECT ts, method, path, query, status, ms, bytes, client, scope, ua_class, referer, encoding, cache, "
                      "content_type, signals, host FROM edge_requests WHERE project_id = ? AND ts >= ? ORDER BY ts",
                      (p["id"], since.isoformat(timespec="milliseconds"))).fetchall()
    span = (now - since).total_seconds() / buckets
    series = [{"t": (since + timedelta(seconds=span * i)).isoformat(timespec="seconds"), "requests": 0, "errors_4xx": 0,
               "errors_5xx": 0, "bytes": 0, "_ms": []} for i in range(buckets)]
    statuses, paths, enc, ctype, scopes, agents, cache, clients, hosts = {}, {}, {}, {}, {}, {}, {}, set(), {}
    ms_all = []
    for r in rows:
        t = datetime.fromisoformat(r["ts"])
        b = series[min(buckets - 1, max(0, int((t - since).total_seconds() // span)))]
        b["requests"] += 1
        b["bytes"] += r["bytes"] or 0
        b["errors_4xx"] += 1 if 400 <= r["status"] < 500 else 0
        b["errors_5xx"] += 1 if r["status"] >= 500 else 0
        b["_ms"].append(r["ms"] or 0)
        ms_all.append(r["ms"] or 0)
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
        pp = paths.setdefault(r["path"], {"path": r["path"], "requests": 0, "bytes": 0, "errors": 0, "_ms": 0.0})
        pp["requests"] += 1
        pp["bytes"] += r["bytes"] or 0
        pp["errors"] += 1 if r["status"] >= 400 else 0
        pp["_ms"] += r["ms"] or 0
        enc[r["encoding"]] = enc.get(r["encoding"], 0) + 1
        ctype[r["content_type"] or "—"] = ctype.get(r["content_type"] or "—", 0) + 1
        scopes[r["scope"]] = scopes.get(r["scope"], 0) + 1
        agents[r["ua_class"]] = agents.get(r["ua_class"], 0) + 1
        cache[r["cache"] or "none"] = cache.get(r["cache"] or "none", 0) + 1
        hosts[r["host"]] = hosts.get(r["host"], 0) + 1
        clients.add(r["client"])
    for b in series:
        ms = sorted(b.pop("_ms"))
        b["p50_ms"], b["p95_ms"] = _pct(ms, .5), _pct(ms, .95)
    ms_all.sort()
    top = sorted(paths.values(), key=lambda x: -x["requests"])[:25]
    for x in top:
        x["avg_ms"] = round(x.pop("_ms") / x["requests"], 2)
    checks = db.execute("SELECT ts, ok, status_code, latency_ms FROM uptime_checks WHERE project_id = ? AND ts >= ? ORDER BY ts",
                        (p["id"], since.isoformat(timespec="seconds"))).fetchall()
    lat = sorted(c["latency_ms"] for c in checks if c["ok"] and c["latency_ms"] is not None)
    certs = db.execute("SELECT d.hostname, d.status, d.is_system, s.expires_at, s.error, s.checked_at FROM domains d "
                       "LEFT JOIN ssl_checks s ON s.hostname = d.hostname WHERE d.project_id = ?", (p["id"],)).fetchall()
    n = len(rows)
    total_bytes = sum(r["bytes"] or 0 for r in rows)
    compressed = sum(v for k, v in enc.items() if k in ("br", "gzip"))
    recent = [dict(r) for r in rows[-150:]][::-1]
    serving = _serving(db, p)
    rules = _site_rules(db, p, serving)
    return jsonify(
        range=key, since=since.isoformat(timespec="seconds"), serving=serving, origin=_origin(current_app.config),
        rules={"redirects": [{k: r.get(k) for k in ("from", "to", "status", "force")} for r in rules["redirects"][:100]],
               "headers": [{"for": r.get("for"), "headers": r.get("headers")} for r in rules["headers"][:100]]},
        totals={"requests": n, "bytes": total_bytes, "clients": len(clients),
                "ok": sum(v for k, v in statuses.items() if k < 300), "redirects": sum(v for k, v in statuses.items() if 300 <= k < 400),
                "errors_4xx": sum(v for k, v in statuses.items() if 400 <= k < 500), "errors_5xx": sum(v for k, v in statuses.items() if k >= 500),
                "p50_ms": _pct(ms_all, .5), "p95_ms": _pct(ms_all, .95), "p99_ms": _pct(ms_all, .99),
                "avg_ms": round(sum(ms_all) / n, 2) if n else None,
                "compressed_share": round(compressed / n, 4) if n else None,
                "revalidated": cache.get("revalidated", 0),
                "rps_peak": round(max((b["requests"] for b in series), default=0) / span, 3) if n else 0},
        series=series, status_codes=[{"code": k, "count": v} for k, v in sorted(statuses.items())], top_paths=top,
        encodings=enc, content_types=dict(sorted(ctype.items(), key=lambda kv: -kv[1])[:10]), scopes=scopes, agents=agents,
        cache=cache, hosts=hosts, recent=recent,
        probes={"checks": len(checks), "up": sum(1 for c in checks if c["ok"]), "p50_ms": _pct(lat, .5), "p95_ms": _pct(lat, .95),
                "series": [dict(c) for c in checks[-300:]]},
        certificates=[dict(c) for c in certs])


# ---------------------------------------------------------------------------------------------- web security

SECURITY_HEADERS = [
    ("Content-Security-Policy", "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads",
     "Pages on the Codeskys origin run in an opaque origin and cannot act as the signed-in user."),
    ("X-Frame-Options", "SAMEORIGIN", "Other sites cannot frame the page."),
    ("Referrer-Policy", "no-referrer", "No referrer leaves the site."),
    ("Access-Control-Allow-Origin", "*", "Static files may be fetched cross-origin (no credentials)."),
    ("Cache-Control", "no-cache (content-hashed files: immutable)", "Unless the site's _headers sets its own."),
]


@bp.get("/projects/<slug>/security")
@login_required
def security(slug):
    p = _project(slug)
    if p is None:
        return _not_found()
    flush(current_app.config["DATABASE"])
    db = get_db()
    key, since, now, buckets = _range()
    sinces = since.isoformat(timespec="milliseconds")
    total = db.execute("SELECT COUNT(*) n, SUM(status >= 400 AND status < 500) e4, SUM(status >= 500) e5 FROM edge_requests "
                       "WHERE project_id = ? AND ts >= ?", (p["id"], sinces)).fetchone()
    ev = db.execute("SELECT ts, method, path, query, status, ms, client, scope, ua, ua_class, signals FROM edge_requests "
                    "WHERE project_id = ? AND ts >= ? AND signals != '' ORDER BY ts DESC LIMIT 1000", (p["id"], sinces)).fetchall()
    span = (now - since).total_seconds() / buckets
    series = [{"t": (since + timedelta(seconds=span * i)).isoformat(timespec="seconds"), "high": 0, "medium": 0, "low": 0}
              for i in range(buckets)]
    by_rule = {k: {"rule": k, "severity": v[0], "title": v[1], "count": 0, "last": None} for k, v in RULES.items()}
    by_client = {}
    events = []
    for r in ev:
        sigs = [s for s in r["signals"].split(",") if s in RULES]
        worst = min((RULES[s][0] for s in sigs), key=lambda s: SEVERITY_RANK[s], default="low")
        t = datetime.fromisoformat(r["ts"])
        series[min(buckets - 1, max(0, int((t - since).total_seconds() // span)))][worst] += 1
        for s in sigs:
            by_rule[s]["count"] += 1
            by_rule[s]["last"] = by_rule[s]["last"] or r["ts"]
        c = by_client.setdefault(r["client"], {"client": r["client"], "scope": r["scope"], "events": 0, "rules": set(), "last": r["ts"]})
        c["events"] += 1
        c["rules"].update(sigs)
        events.append({**dict(r), "signals": sigs, "severity": worst, "blocked": False})
    bursts = db.execute("SELECT client, scope, substr(ts, 1, 16) minute, COUNT(*) n FROM edge_requests WHERE project_id = ? AND ts >= ? "
                        "GROUP BY client, minute HAVING n > ? ORDER BY n DESC LIMIT 20", (p["id"], sinces, BURST_PER_MIN)).fetchall()
    status_clients = db.execute("SELECT client, scope, COUNT(*) n, SUM(status >= 400) errors FROM edge_requests WHERE project_id = ? "
                                "AND ts >= ? GROUP BY client ORDER BY n DESC LIMIT 15", (p["id"], sinces)).fetchall()
    # Posture: settings that are really in force for this project.
    env = db.execute("SELECT COUNT(*) n, SUM(is_secret) s FROM env_vars WHERE project_id = ?", (p["id"],)).fetchone()
    members = db.execute("SELECT role, COUNT(*) n FROM project_members WHERE project_id = ? GROUP BY role", (p["id"],)).fetchall() \
        if _table(db, "project_members") else []
    review = db.execute("SELECT id, created_at, findings FROM project_reviews WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                        (p["id"],)).fetchone() if _table(db, "project_reviews") else None
    sec_findings = []
    if review is not None:
        import json
        try:
            sec_findings = [f for f in json.loads(review["findings"] or "[]") if "security" in str(f.get("category", "")) or str(f.get("code", "")).startswith("security")]
        except (ValueError, TypeError):
            sec_findings = []
    serving = _serving(db, p)
    custom = [{"pattern": r.get("for") or "/*", "name": k, "value": v}
              for r in _site_rules(db, p, serving)["headers"] for k, v in (r.get("headers") or {}).items()]
    owner = db.execute("SELECT email FROM users WHERE id = ?", (p["owner_id"],)).fetchone()
    mfa = db.execute("SELECT 1 FROM user_mfa WHERE user_id = ? AND enabled_at IS NOT NULL", (p["owner_id"],)).fetchone() \
        if _table(db, "user_mfa") else None
    hook_secret = bool(p["webhook_secret"]) if "webhook_secret" in p.keys() else None
    return jsonify(
        range=key, serving=serving,
        totals={"requests": total["n"] or 0, "errors_4xx": total["e4"] or 0, "errors_5xx": total["e5"] or 0,
                "events": len(events), "high": sum(1 for e in events if e["severity"] == "high"),
                "medium": sum(1 for e in events if e["severity"] == "medium"), "low": sum(1 for e in events if e["severity"] == "low"),
                "clients_flagged": len(by_client)},
        series=series, rules=list(by_rule.values()), events=events[:300],
        clients=sorted(({**c, "rules": sorted(c["rules"])} for c in by_client.values()), key=lambda c: -c["events"])[:20],
        bursts=[dict(b) for b in bursts], top_clients=[dict(r) for r in status_clients], burst_threshold=BURST_PER_MIN,
        firewall={"available": False, "mode": "detect", "reason": "There is no web application firewall on this server: "
                  "requests are inspected and recorded, not blocked."},
        headers=[{"name": n, "value": v, "why": w} for n, v, w in SECURITY_HEADERS] if serving["mode"] == "codeskys" else [],
        custom_headers=custom[:50],
        posture={"https": _origin(current_app.config)["https"], "owner": owner["email"] if owner else None, "owner_mfa": bool(mfa),
                 "env_vars": env["n"] or 0, "secret_env_vars": env["s"] or 0, "webhook_secret": hook_secret,
                 "members": {m["role"]: m["n"] for m in members}, "paused": bool(p["is_paused"]),
                 "review": {"id": review["id"], "at": review["created_at"]} if review is not None else None,
                 "review_findings": sec_findings[:30]})


def _table(db, name) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


# ---------------------------------------------------------------------------------------------- database studio

SQLITE_EXT = (".sqlite", ".sqlite3", ".db", ".db3", ".s3db")
SQLITE_MAGIC = b"SQLite format 3\x00"
MAX_SQLITE_BYTES = 200 * 1024 * 1024
MAX_ROWS = 1000
MAX_CELL = 2000
QUERY_SECONDS = 4.0
_READ_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list", "page_size",
                 "page_count", "freelist_count", "user_version", "schema_version", "encoding", "journal_mode",
                 "auto_vacuum", "table_list", "compile_options", "collation_list", "database_list", "integrity_check",
                 "quick_check", "function_list", "pragma_list"}


class StudioError(ValueError):
    pass


def _sqlite_members(src: Path) -> list:
    from .projectdata import _members, _root_of
    out = []
    with zipfile.ZipFile(src) as zf:
        kept = _members(zf)
        root = _root_of([n for n, _ in kept])
        for name, info in kept:
            if not name.lower().endswith(SQLITE_EXT) or info.file_size < 100:
                continue
            with zf.open(info) as fh:
                if fh.read(16) != SQLITE_MAGIC:
                    continue
            out.append({"path": name[len(root):], "bytes": info.file_size, "crc32": f"{info.CRC:08x}"})
    return out


def _sqlite_copy(project, src: Path, dep_id: int, rel: str) -> Path:
    """A private, read-only copy of one SQLite file of the stored archive (cached by deployment and CRC)."""
    from .projectdata import _member
    zf, info = _member(src, rel)
    if info is None:
        raise StudioError("That database file is not in the stored deployment.")
    try:
        if info.file_size > MAX_SQLITE_BYTES:
            raise StudioError(f"The database file is larger than {MAX_SQLITE_BYTES // 1048576} MB.")
        folder = Path(current_app.config["INSTANCE_DIR"]) / "studio-cache" / str(project["id"])
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{dep_id}-{info.CRC:08x}.sqlite"
        if not target.is_file():
            for old in folder.glob("*.sqlite"):          # one cached copy set per project is enough
                if not old.name.startswith(f"{dep_id}-"):
                    old.unlink(missing_ok=True)
            tmp = target.with_suffix(".part")
            with zf.open(info) as fh, open(tmp, "wb") as out:
                shutil.copyfileobj(fh, out, 1024 * 1024)
            tmp.replace(target)
        return target
    finally:
        zf.close()


def _authorizer(action, arg1, arg2, _db, _trigger):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _READ_PRAGMAS and arg2 is None:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _open_ro(path: Path) -> sqlite3.Connection:
    uri = "file:" + path.resolve().as_posix() + "?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=1, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _cell(v):
    if isinstance(v, bytes):
        return f"<blob {len(v)} bytes>"
    if isinstance(v, str) and len(v) > MAX_CELL:
        return v[:MAX_CELL] + "…"
    return v


def _studio_source(slug, need=None):
    from .projectdata import _no_source, _source
    p = _project(slug, need)
    if p is None:
        return None, None, None, None
    dep, src = _source(p)
    return p, dep, src, (None if src is not None else _no_source(p))


@bp.get("/projects/<slug>/studio")
@login_required
def studio(slug):
    from . import dbservice
    p, dep, src, reason = _studio_source(slug)
    if p is None:
        return _not_found()
    files = []
    if src is not None:
        try:
            files = _sqlite_members(src)
        except (zipfile.BadZipFile, OSError):
            reason = "The stored archive of this deployment cannot be read."
    db = get_db()
    managed = [{"id": r["id"], "engine": r["engine"], "db_name": r["db_name"], "status": r["status"] if "status" in r.keys() else "",
                "size_bytes": r["size_bytes"] if "size_bytes" in r.keys() else None, "created_at": r["created_at"]}
               for r in db.execute("SELECT * FROM managed_databases WHERE project_id = ? ORDER BY id", (p["id"],)).fetchall()]
    try:
        engines = dbservice.availability(current_app.config)
    except Exception:  # noqa: BLE001
        engines = {}
    return jsonify(files=files, reason=reason if not files else None, sqlite_version=sqlite3.sqlite_version,
                   deployment={"id": dep["id"], "number": dep["number"]} if dep else None, managed=managed, engines=engines,
                   can_query=_project(slug, "developer") is not None,
                   limits={"rows": MAX_ROWS, "seconds": QUERY_SECONDS, "bytes": MAX_SQLITE_BYTES})


@bp.get("/projects/<slug>/studio/schema")
@login_required
def studio_schema(slug):
    p, dep, src, reason = _studio_source(slug, "developer")
    if p is None:
        return _not_found()
    if src is None:
        return jsonify(error=reason), 404
    try:
        path = _sqlite_copy(p, src, dep["id"], request.args.get("path", ""))
        conn = _open_ro(path)
    except (StudioError, sqlite3.Error, OSError, zipfile.BadZipFile) as exc:
        return jsonify(error=str(exc) if isinstance(exc, StudioError) else "The database file cannot be opened."), 400
    try:
        tables = []
        for t in conn.execute("SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
                              "ORDER BY type, name").fetchall():
            name = t[0]
            q = '"' + name.replace('"', '""') + '"'
            cols = [{"cid": c[0], "name": c[1], "type": c[2], "notnull": bool(c[3]), "default": c[4], "pk": c[5]}
                    for c in conn.execute(f"PRAGMA table_info({q})")]
            fks = [{"from": f[3], "table": f[2], "to": f[4], "on_delete": f[6]} for f in conn.execute(f"PRAGMA foreign_key_list({q})")]
            idx = []
            for i in conn.execute(f"PRAGMA index_list({q})"):
                iq = '"' + i[1].replace('"', '""') + '"'
                idx.append({"name": i[1], "unique": bool(i[2]), "origin": i[3],
                            "columns": [c[2] for c in conn.execute(f"PRAGMA index_info({iq})")]})
            try:
                rows = conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]
            except sqlite3.Error:
                rows = None
            tables.append({"name": name, "type": t[1], "sql": t[2], "columns": cols, "foreign_keys": fks, "indexes": idx, "rows": rows})
        info = {k: conn.execute(f"PRAGMA {k}").fetchone()[0] for k in ("page_size", "page_count", "freelist_count", "user_version",
                                                                       "encoding", "journal_mode", "auto_vacuum")}
        triggers = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")]
    finally:
        conn.close()
    return jsonify(path=request.args.get("path", ""), tables=tables, info=info, triggers=triggers, bytes=path.stat().st_size,
                   deployment={"id": dep["id"], "number": dep["number"]})


@bp.post("/projects/<slug>/studio/query")
@login_required
def studio_query(slug):
    p, dep, src, reason = _studio_source(slug, "developer")
    if p is None:
        return _not_found()
    if src is None:
        return jsonify(error=reason), 404
    body = request.get_json(silent=True) or {}
    sql = str(body.get("sql") or "").strip()
    if not sql:
        return jsonify(error="Write a query first."), 400
    if len(sql) > 20000:
        return jsonify(error="The query is longer than 20,000 characters."), 400
    try:
        path = _sqlite_copy(p, src, dep["id"], str(body.get("path") or ""))
        conn = _open_ro(path)
    except (StudioError, sqlite3.Error, OSError, zipfile.BadZipFile) as exc:
        return jsonify(error=str(exc) if isinstance(exc, StudioError) else "The database file cannot be opened."), 400
    deadline = time.monotonic() + QUERY_SECONDS
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2000)
    conn.set_authorizer(_authorizer)
    t0 = time.perf_counter()
    try:
        cur = conn.execute(sql)
        columns = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchmany(MAX_ROWS + 1)
        elapsed = round((time.perf_counter() - t0) * 1000, 2)
        plan = []
        try:
            plan = [{"id": r[0], "parent": r[1], "detail": r[3]} for r in conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()]
        except sqlite3.Error:
            plan = []
    except sqlite3.DatabaseError as exc:
        msg = str(exc)
        if "interrupted" in msg:
            msg = f"The query took longer than {QUERY_SECONDS:g} seconds and was stopped."
        elif "not authorized" in msg:
            msg = "Only reading queries are allowed here (SELECT, WITH, EXPLAIN and introspection PRAGMAs)."
        return jsonify(error=msg, elapsed_ms=round((time.perf_counter() - t0) * 1000, 2)), 400
    except sqlite3.Warning as exc:
        return jsonify(error=str(exc)), 400
    finally:
        conn.close()
    return jsonify(columns=columns, rows=[[_cell(v) for v in r] for r in rows[:MAX_ROWS]], truncated=len(rows) > MAX_ROWS,
                   row_count=min(len(rows), MAX_ROWS), elapsed_ms=elapsed, plan=plan)


# ---------------------------------------------------------------------------------------------- build runners

def _stage_timing(db, dep_ids) -> dict:
    out = {}
    if not dep_ids:
        return out
    marks = ",".join("?" * len(dep_ids))
    for r in db.execute(f"SELECT deployment_id, stage, MIN(ts) start, MAX(ts) end, COUNT(*) lines, SUM(level = 'error') errors "
                        f"FROM deploy_logs WHERE deployment_id IN ({marks}) AND stage != '' GROUP BY deployment_id, stage "
                        f"ORDER BY deployment_id, MIN(id)", dep_ids).fetchall():
        out.setdefault(r["deployment_id"], []).append({"stage": r["stage"], "start": r["start"], "end": r["end"],
                                                       "lines": r["lines"], "errors": r["errors"] or 0})
    return out


@bp.get("/projects/<slug>/runners")
@login_required
def runners(slug):
    import json
    from . import functions, localdocker, pipelines
    p = _project(slug)
    if p is None:
        return _not_found()
    cfg = current_app.config
    db = get_db()
    deps = db.execute("SELECT id, number, status, stage, target, branch, commit_sha, trigger, provider, created_at, started_at, "
                      "finished_at, duration_ms FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 60", (p["id"],)).fetchall()
    ids = {d["id"] for d in deps}
    jobs = []
    for j in db.execute("SELECT id, kind, payload, state, attempts, max_attempts, run_after, locked_by, last_error, created_at, updated_at "
                        "FROM jobs WHERE payload LIKE '%deployment_id%' ORDER BY id DESC LIMIT 2000").fetchall():
        try:
            dep_id = json.loads(j["payload"]).get("deployment_id")
        except (ValueError, AttributeError):
            continue
        if dep_id in ids:
            jobs.append({k: j[k] for k in j.keys() if k != "payload"} | {"deployment_id": dep_id,
                        "worker": (j["locked_by"] or "").split(":")[0] or None})
        if len(jobs) >= 80:
            break
    workers = db.execute("SELECT locked_by, MAX(updated_at) seen, COUNT(*) n FROM jobs WHERE locked_by IS NOT NULL GROUP BY locked_by").fetchall()
    recent_done = db.execute("SELECT MAX(updated_at) FROM jobs WHERE state IN ('done','failed')").fetchone()[0]
    inline = bool(cfg.get("INLINE_WORKER", True)) and not cfg.get("TESTING")
    fn_ok, fn_reason = functions.available(cfg)
    runners_list = [
        {"id": "deploy-worker", "name": "Deployment worker", "kind": "Queue worker", "state": "online" if inline else "external",
         "detail": "Runs in the Codeskys process: claims deploy, expire and teardown jobs with a lease and recovers them after a restart."
         if inline else "A separate worker process (manage.py worker) runs the queue.",
         "last_activity": recent_done, "active": [dict(w) for w in workers]},
    ]
    if localdocker.enabled(cfg):
        try:
            info = localdocker.cached_engine_info()
        except Exception:  # noqa: BLE001
            info = {}
        runners_list.append({"id": "docker", "name": "Local Docker engine", "kind": "Container builds",
                             "state": "online" if info.get("ok") or info.get("version") or info.get("server_version") else "offline",
                             "detail": "Builds images and runs app containers on this machine (loopback only).", "info": info,
                             "reserved_mb": localdocker.cached_reserved_mb()})
    runners_list.append({"id": "pipelines", "name": "Pipeline runner", "kind": "CI jobs",
                         "state": "online" if pipelines.runner_available(cfg) else "not_configured",
                         "detail": "Runs codeskys.yml jobs in isolated containers." if pipelines.runner_available(cfg)
                         else "No pipeline runner is configured on this server (PIPELINES_RUNNER_URL)."})
    runners_list.append({"id": "functions", "name": "Function runner", "kind": "Serverless invocations",
                         "state": "online" if fn_ok else "not_configured", "detail": fn_reason or "Runs function invocations."})
    since = (datetime.now(timezone.utc) - timedelta(hours=max(1, min(request.args.get("hours", 24, type=int), 168)))).isoformat(timespec="seconds")
    host = [{"ts": r["ts"], "cpu": r["cpu_percent"], "mem": round(100 * r["mem_used_bytes"] / r["mem_total_bytes"], 1)
             if r["mem_used_bytes"] and r["mem_total_bytes"] else None, "building": r["building"], "queue": r["queue_depth"]}
            for r in db.execute("SELECT ts, cpu_percent, mem_used_bytes, mem_total_bytes, building, queue_depth FROM metrics_samples "
                                "WHERE ts >= ? ORDER BY ts", (since,)).fetchall()]
    pruns = db.execute("SELECT id, number, status, trigger, branch, created_at, finished_at FROM pipeline_runs WHERE project_id = ? "
                       "ORDER BY id DESC LIMIT 30", (p["id"],)).fetchall()
    stage_ids = [d["id"] for d in deps[:12]]
    return jsonify(runners=runners_list, queue=jobs, deployments=[dict(d) for d in deps], pipeline_runs=[dict(r) for r in pruns],
                   stages={str(k): v for k, v in _stage_timing(db, stage_ids).items()}, host=host,
                   build_limits={"memory": cfg.get("BUILD_MEMORY", "512M"), "cpus": cfg.get("BUILD_CPUS", "0.5")})
