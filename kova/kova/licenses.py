"""Project licenses: get a license key, verify it on the live website, replace a lost key.

One person has one license key for all projects. The first key is issued after the live project is checked. A new key
(for a lost one) needs the 4-digit code sent to the email address registered with the license server.

Codeskys only passes the project's website address to the company's license server (the Hub), which checks the
live website and decides everything. It works for a website on any host. Rules:

* the shared secret (PORTAL_SECRET) stays on this server: it is never sent to a browser, logged or put in an error;
* license keys are shown once and never stored, logged or written to the audit log here;
* no Team Pass, employee ID or personal data is asked for; the registered email address is used only to send the
  code, and the browser sees it partly hidden. The code itself never reaches the browser or a log;
* the license server's own messages are shown exactly as they are.
Settings: HUB_URL and PORTAL_SECRET (or PORTAL_SECRET_FILE). Without them the page says licensing is not available.
"""
from __future__ import annotations

import threading
import time
from urllib.parse import urlsplit

import requests
from flask import Blueprint, current_app, jsonify, render_template, request

from .auth import current_user
from .db import audit, get_db
from .ratelimit import rate_limit

bp = Blueprint("licenses", __name__)

TIMEOUT = (10, 45)              # the license server waits up to 20 s for a sleeping free host to wake up
CALLS_PER_HOUR = 300            # per visitor address; a whole college can share one address
HEALTH_SECONDS = 60
UNAVAILABLE = "The license service is not available right now. Please try again in a few minutes."
BUSY = "Many licenses are being checked right now. Please try again in a minute."
ACTIONS = {"check": "check", "issue": "issue", "confirm": "confirm", "recover": "recover/start", "recover-finish": "recover/finish"}
_slots = threading.BoundedSemaphore(8)      # slow websites can never use up all of Codeskys' request threads
_health: dict = {}


class HubProblem(Exception):
    """The license server could not answer. ``reason`` is for administrators only."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def configured(cfg) -> str | None:
    """None when licensing is set up, otherwise what is missing (for administrators)."""
    url = urlsplit(cfg.get("HUB_URL") or "")
    if not url.hostname:
        return "HUB_URL is not set"
    if url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost"):
        return "HUB_URL must start with https://"
    if len(cfg.get("PORTAL_SECRET") or "") < 20:
        return "PORTAL_SECRET is not set or is shorter than 20 characters"
    return None


def _call(method, path, body=None, timeout=TIMEOUT):
    cfg = current_app.config
    missing = configured(cfg)
    if missing:
        raise HubProblem(missing)
    try:
        r = requests.request(method, cfg["HUB_URL"] + path, json=body, timeout=timeout, allow_redirects=False,
                             headers={"x-portal-secret": cfg["PORTAL_SECRET"], "x-client-ip": request.remote_addr or "unknown"})
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise HubProblem(f"the license server did not answer ({type(exc).__name__})") from exc
    if r.status_code == 401:
        raise HubProblem("the license server refused PORTAL_SECRET: it must be the same on both servers")
    if r.status_code >= 500 or 300 <= r.status_code < 400 or not isinstance(data, dict):
        raise HubProblem(f"the license server answered {r.status_code}")
    return r.status_code, data


def _unavailable(exc):
    current_app.logger.warning("license service: %s", exc.reason)
    _health.clear()
    return jsonify(error=UNAVAILABLE, code="unavailable"), 503


@bp.get("/license")
def page():
    return render_template("license.html", platform_name=current_app.config["PLATFORM_NAME"], signed_in=current_user() is not None)


@bp.get("/api/license/health")
def health():
    """Is licensing available? Checked at most once a minute. Only administrators see the reason."""
    if time.time() > _health.get("until", 0) or _health.get("url") != current_app.config.get("HUB_URL"):
        reason = None
        try:
            status, data = _call("GET", "/partner/health", timeout=(5, 8))
            if status != 200 or not data.get("ok"):
                reason = f"the license server answered {status}"
        except HubProblem as exc:
            reason = exc.reason
        _health.update(until=time.time() + HEALTH_SECONDS, url=current_app.config.get("HUB_URL"), reason=reason)
    out = {"available": _health["reason"] is None}
    user = current_user()
    if user is not None and user["role"] == "admin" and _health["reason"]:
        out["reason"] = _health["reason"]
    return jsonify(**out)


@bp.post("/api/license/<action>")
def act(action):
    if action not in ACTIONS:
        return jsonify(error="Not found."), 404
    sent = request.get_json(silent=True) or {}
    url, code = str(sent.get("url") or "").strip(), str(sent.get("code") or "").strip()
    if not url or len(url) > 300:
        return jsonify(error="Enter the full address of your project, for example https://my-project.example.com"), 422
    if action == "recover-finish" and not (len(code) == 4 and code.isdigit()):
        return jsonify(error="Enter the 4-digit code from the email."), 422
    if rate_limit(get_db(), f"license:{request.remote_addr}", limit=CALLS_PER_HOUR, per_seconds=3600):
        return jsonify(error="Too many requests from your network. Please try again later."), 429
    if not _slots.acquire(blocking=False):
        return jsonify(error=BUSY, code="busy"), 503
    try:
        status, data = _call("POST", f"/partner/{ACTIONS[action]}", {"url": url, "code": code} if code else {"url": url})
    except HubProblem as exc:
        return _unavailable(exc)
    finally:
        _slots.release()
    problem = data.get("error") if isinstance(data.get("error"), dict) else None
    if action != "check":
        user = current_user()
        audit(f"license.{action}", actor_id=user["id"] if user else None, target=url[:200], ip=request.remote_addr,
              detail=(problem or {}).get("code") if problem else data.get("license_id"))
    if status >= 400:
        return jsonify(error=str((problem or {}).get("message") or UNAVAILABLE), code=(problem or {}).get("code")), status
    if action == "check":
        return jsonify(ok=bool(data.get("ok")), message=data.get("message"),
                       lines=[{"text": str(x.get("text")), "ok": bool(x.get("ok"))} for x in data.get("lines") or []])
    if action == "confirm":
        return jsonify(ok=bool(data.get("ok")), message=data.get("message"), license_id=data.get("license_id"))
    if action == "recover":
        return _send_code(data)
    return jsonify(license_key=data.get("license_key"), license_id=data.get("license_id"), existing=bool(data.get("existing")))


def _send_code(data):
    """Emails the code. The answer to the browser holds neither the code nor the full address."""
    from . import mailer
    app, minutes = current_app._get_current_object(), int(data.get("minutes") or 10)
    subject, text, html = mailer.license_code_email(app.config, str(data["code"]), minutes)
    try:
        mailer.send_mail(app, data["email"], subject, text, html)
    except (mailer.MailNotConfigured, mailer.MailFailed):
        return jsonify(error="The email could not be sent right now. Please try again later.", code="mail"), 503
    return jsonify(sent=True, hint=data.get("hint"), minutes=minutes)
