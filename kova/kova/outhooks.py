"""Outgoing webhooks: signed deployment events delivered to a student's own URL.

* Events: ``deploy.started``, ``deploy.ready``, ``deploy.failed``, ``deploy.cancelled``, ``deploy.expired``
  (and ``ping`` from the Test button).
* Every request carries ``X-Codeskys-Signature: sha256=<hex>`` = HMAC-SHA256 of
  ``"<timestamp>.<raw body>"`` with the webhook's secret, plus ``X-Codeskys-Timestamp``,
  ``X-Codeskys-Event`` and ``X-Codeskys-Delivery`` (an id receivers can use to ignore duplicates).
  The secret is shown once when the webhook is created and stored encrypted.
* Delivery runs on the durable job queue: up to 4 attempts with backoff, then ``failed``.
* SSRF protection: HTTPS only; the host is resolved right before each request and refused
  if any address is private, loopback, link-local, multicast or reserved; redirects are
  not followed. The connection then goes to the very address that passed the check (no
  second DNS lookup, so DNS rebinding cannot swap in an internal address), while TLS still
  sends the real host name (SNI) and verifies the certificate against it.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
from urllib.parse import urlsplit

import requests
from flask import Blueprint, current_app, jsonify, request

from .auth import current_user, login_required
from .crypto import EncryptionError, Secrets, secrets_for
from .db import audit, get_db, utcnow
from .jobs import enqueue, handler

bp = Blueprint("outhooks", __name__, url_prefix="/api")

EVENTS = ("deploy.started", "deploy.ready", "deploy.failed", "deploy.cancelled", "deploy.expired", "form.submitted",
          "pipeline.succeeded", "pipeline.failed")
MAX_HOOKS = 5
MAX_ATTEMPTS = 4
TIMEOUT = 10


class HookError(ValueError):
    pass


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def check_url(url: str, allow_private: bool = False) -> str:
    """Validate a target URL. Raises HookError with a message safe to show."""
    return checked_target(url, allow_private)[0]


def checked_target(url: str, allow_private: bool = False) -> tuple:
    """``(url, addresses)``: the URL and every address its host resolved to, all of them public.
    ``addresses`` is empty when private targets are allowed (tests); then nothing is pinned."""
    url = (url or "").strip()
    parts = urlsplit(url)
    if len(url) > 500 or parts.scheme not in ("https",) + (("http",) if allow_private else ()):
        raise HookError("Webhook URLs must start with https://")
    if not parts.hostname or parts.username or parts.password:
        raise HookError("Enter a full URL without a user name or password in it.")
    if allow_private:
        return url, []
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise HookError("That host name does not resolve.") from None
    addresses = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or (ip.version == 6 and ip.ipv4_mapped and not ip.ipv4_mapped.is_global)):
            raise HookError("Webhooks cannot be sent to private or internal addresses.")
        if str(ip) not in addresses:
            addresses.append(str(ip))
    if not addresses:
        raise HookError("That host name does not resolve.")
    return url, addresses


class _Response:
    def __init__(self, status_code):
        self.status_code = status_code


def post_pinned(url: str, address: str, body: bytes, headers: dict, timeout: float = TIMEOUT, ca_certs=None):
    """POST to ``url`` over a connection to ``address`` (already checked)."""
    return request_pinned("POST", url, address, body, headers, timeout, ca_certs)


def request_pinned(method: str, url: str, address: str, body, headers: dict, timeout: float = TIMEOUT, ca_certs=None):
    """``method`` ``url`` over a connection to ``address`` (already checked): the host name is used only
    for SNI, certificate verification and the Host header, never resolved again."""
    import certifi
    import urllib3
    parts = urlsplit(url)
    port = parts.port or 443
    pool = urllib3.HTTPSConnectionPool(
        address, port=port, server_hostname=parts.hostname, assert_hostname=parts.hostname,
        cert_reqs="CERT_REQUIRED", ca_certs=ca_certs or certifi.where(), retries=False,
        timeout=urllib3.Timeout(connect=timeout, read=timeout), maxsize=1)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    host = parts.hostname if port == 443 else f"{parts.hostname}:{port}"
    try:
        r = pool.urlopen(method, path, body=body, headers={**headers, "Host": host}, redirect=False,
                         retries=False, preload_content=False)
        r.release_conn()
        return _Response(r.status)
    except urllib3.exceptions.HTTPError as exc:
        raise requests.ConnectionError(exc.__class__.__name__) from None
    finally:
        pool.close()


# ---------------------------------------------------------------- producing

def emit(conn, project_id: int, event: str, data: dict):
    """Queue one delivery per active webhook subscribed to ``event``. Never raises."""
    from .functions import on_event        # functions subscribe to the same project events
    on_event(conn, project_id, event, data)
    try:
        hooks = conn.execute("SELECT id, events FROM outgoing_webhooks WHERE project_id = ? AND is_active = 1",
                             (project_id,)).fetchall()
    except Exception:  # noqa: BLE001 - table missing on a very old database
        return 0
    n = 0
    for hook in hooks:
        if event != "ping" and event not in hook["events"].split(","):
            continue
        payload = json.dumps({"event": event, "created_at": utcnow(), "data": data}, sort_keys=True)
        cur = conn.execute("INSERT INTO outgoing_deliveries (webhook_id, event, payload_json, created_at) "
                           "VALUES (?,?,?,?)", (hook["id"], event, payload, utcnow()))
        conn.commit()
        enqueue(conn, "outhook", {"delivery_id": cur.lastrowid}, dedupe_key=f"outhook:{cur.lastrowid}",
                max_attempts=MAX_ATTEMPTS)
        n += 1
    return n


def deployment_event(conn, dep, project, event: str):
    emit(conn, project["id"], event, {
        "project": {"slug": project["slug"], "name": project["name"]},
        "deployment": {"id": dep["id"], "number": dep["number"], "status": event.split(".", 1)[1],
                       "target": dep["target"], "branch": dep["branch"], "commit_sha": dep["commit_sha"],
                       "url": dep["url"], "error": dep["error"] if event == "deploy.failed" else None},
    })


@handler("outhook")
def deliver(conn, app_config, payload, beat):
    row = conn.execute("SELECT d.*, w.url, w.secret_cipher, w.is_active FROM outgoing_deliveries d "
                       "JOIN outgoing_webhooks w ON w.id = d.webhook_id WHERE d.id = ?",
                       (payload["delivery_id"],)).fetchone()
    if row is None or row["status"] != "pending" or not row["is_active"]:
        return
    attempts = row["attempts"] + 1
    try:
        box = app_config.get("_SECRETS") or Secrets(app_config["ENCRYPTION_KEY"])
        secret = box.decrypt(row["secret_cipher"])
        url, addresses = checked_target(row["url"], app_config.get("WEBHOOK_ALLOW_PRIVATE", False))
        body = row["payload_json"].encode()
        ts = str(int(time.time()))
        headers = {"Content-Type": "application/json", "User-Agent": "Codeskys-Webhooks/1",
                   "X-Codeskys-Event": row["event"], "X-Codeskys-Delivery": str(row["id"]),
                   "X-Codeskys-Timestamp": ts, "X-Codeskys-Signature": sign(secret, ts, body)}
        if addresses:
            r = post_pinned(url, addresses[0], body, headers)
        else:
            r = requests.post(url, data=body, timeout=TIMEOUT, allow_redirects=False, headers=headers)
        code, ok, error = r.status_code, 200 <= r.status_code < 300, "" if 200 <= r.status_code < 300 \
            else f"HTTP {r.status_code}"
    except (HookError, EncryptionError) as exc:
        code, ok, error, attempts = None, False, str(exc), MAX_ATTEMPTS          # permanent: do not retry
    except requests.RequestException as exc:
        code, ok, error = None, False, exc.__class__.__name__
    status = "delivered" if ok else ("failed" if attempts >= MAX_ATTEMPTS else "pending")
    conn.execute("UPDATE outgoing_deliveries SET attempts = ?, response_code = ?, error = ?, status = ?, "
                 "delivered_at = ? WHERE id = ?", (attempts, code, error[:300], status,
                                                   utcnow() if ok else None, row["id"]))
    conn.execute("UPDATE outgoing_webhooks SET last_status = ?, last_delivery_at = ? WHERE id = ?",
                 ("ok" if ok else (error or "failed")[:60], utcnow(), row["webhook_id"]))
    conn.commit()
    if status == "pending":
        raise RuntimeError(f"webhook delivery {row['id']} failed ({error}); will retry")


# ---------------------------------------------------------------- API

def err(message, code=400):
    return jsonify(error=message), code


def _public(h):
    return {"id": h["id"], "url": h["url"], "events": h["events"].split(","), "is_active": bool(h["is_active"]),
            "last_status": h["last_status"] or None, "last_delivery_at": h["last_delivery_at"],
            "created_at": h["created_at"]}


def _project(slug):
    from .projects import _load_project
    return _load_project(slug)


@bp.get("/projects/<slug>/webhooks")
@login_required
def list_hooks(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    rows = get_db().execute("SELECT * FROM outgoing_webhooks WHERE project_id = ? ORDER BY id", (p["id"],)).fetchall()
    return jsonify(webhooks=[_public(h) for h in rows], events=list(EVENTS))


@bp.post("/projects/<slug>/webhooks")
@login_required
def add_hook(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    data = request.get_json(silent=True) or {}
    db = get_db()
    if db.execute("SELECT COUNT(*) AS n FROM outgoing_webhooks WHERE project_id = ?", (p["id"],)).fetchone()["n"] \
            >= MAX_HOOKS:
        return err(f"A project can have at most {MAX_HOOKS} webhooks.", 409)
    try:
        url = check_url(data.get("url", ""), current_app.config.get("WEBHOOK_ALLOW_PRIVATE", False))
    except HookError as exc:
        return err(str(exc), 422)
    events = [e for e in (data.get("events") or EVENTS) if e in EVENTS]
    if not events:
        return err("Choose at least one event.")
    secret = "whsec_" + secrets.token_urlsafe(32)
    now = utcnow()
    cur = db.execute("INSERT INTO outgoing_webhooks (project_id, url, secret_cipher, events, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?)", (p["id"], url, secrets_for(current_app).encrypt(secret),
                                              ",".join(events), now, now))
    db.commit()
    audit("webhook.created", actor_id=current_user()["id"], target=urlsplit(url).hostname, project_id=p["id"])
    row = db.execute("SELECT * FROM outgoing_webhooks WHERE id = ?", (cur.lastrowid,)).fetchone()
    # The signing secret is returned exactly once.
    return jsonify(webhook=_public(row), secret=secret), 201


def _hook(p, hook_id):
    return get_db().execute("SELECT * FROM outgoing_webhooks WHERE id = ? AND project_id = ?",
                            (hook_id, p["id"])).fetchone()


@bp.patch("/projects/<slug>/webhooks/<int:hook_id>")
@login_required
def update_hook(slug, hook_id):
    p = _project(slug)
    h = _hook(p, hook_id) if p else None
    if h is None:
        return err("Webhook not found.", 404)
    data = request.get_json(silent=True) or {}
    db = get_db()
    if "is_active" in data:
        db.execute("UPDATE outgoing_webhooks SET is_active = ?, updated_at = ? WHERE id = ?",
                   (1 if data["is_active"] else 0, utcnow(), h["id"]))
    if "events" in data:
        events = [e for e in data["events"] or [] if e in EVENTS]
        if not events:
            return err("Choose at least one event.")
        db.execute("UPDATE outgoing_webhooks SET events = ?, updated_at = ? WHERE id = ?",
                   (",".join(events), utcnow(), h["id"]))
    db.commit()
    return jsonify(webhook=_public(_hook(p, hook_id)))


@bp.delete("/projects/<slug>/webhooks/<int:hook_id>")
@login_required
def delete_hook(slug, hook_id):
    p = _project(slug)
    h = _hook(p, hook_id) if p else None
    if h is None:
        return err("Webhook not found.", 404)
    get_db().execute("DELETE FROM outgoing_webhooks WHERE id = ?", (h["id"],))
    get_db().commit()
    audit("webhook.deleted", actor_id=current_user()["id"], target=str(hook_id), project_id=p["id"])
    return jsonify(ok=True)


@bp.post("/projects/<slug>/webhooks/<int:hook_id>/test")
@login_required
def test_hook(slug, hook_id):
    p = _project(slug)
    h = _hook(p, hook_id) if p else None
    if h is None:
        return err("Webhook not found.", 404)
    db = get_db()
    payload = json.dumps({"event": "ping", "created_at": utcnow(),
                          "data": {"project": {"slug": p["slug"], "name": p["name"]}}}, sort_keys=True)
    cur = db.execute("INSERT INTO outgoing_deliveries (webhook_id, event, payload_json, created_at) VALUES (?,?,?,?)",
                     (h["id"], "ping", payload, utcnow()))
    db.commit()
    enqueue(db, "outhook", {"delivery_id": cur.lastrowid}, dedupe_key=f"outhook:{cur.lastrowid}",
            max_attempts=MAX_ATTEMPTS)
    return jsonify(delivery_id=cur.lastrowid), 202


@bp.get("/projects/<slug>/webhooks/<int:hook_id>/deliveries")
@login_required
def hook_deliveries(slug, hook_id):
    p = _project(slug)
    h = _hook(p, hook_id) if p else None
    if h is None:
        return err("Webhook not found.", 404)
    rows = get_db().execute("SELECT id, event, status, attempts, response_code, error, created_at, delivered_at "
                            "FROM outgoing_deliveries WHERE webhook_id = ? ORDER BY id DESC LIMIT 50",
                            (h["id"],)).fetchall()
    return jsonify(deliveries=[dict(r) for r in rows])
