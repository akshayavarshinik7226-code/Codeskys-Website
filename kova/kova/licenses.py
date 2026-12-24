"""Project licenses: connect a live project, get its license key, check it, replace a lost key.

One person has one license key for all projects, and the license is active while the person's plan here is active: when
the plan ends the license stops, and after a renewal the same key works again. The steps of the page:
check (the live project is detected) -> connect (Team Pass, server request code and the person's own secret key match) ->
issue (the key, once). The project activates the license by itself when it starts with the key; "confirm" only shows it.
A lost key is replaced with the secret key, or with a 4-digit code sent to the account's email address.

Codeskys only passes the project's website address to the company's license server (the Hub), which checks the
live website and decides everything. It works for a website on any host. Rules:

* the shared secret (PORTAL_SECRET) stays on this server: it is never sent to a browser, logged or put in an error;
* license keys, Team Passes, codes and secret keys are never stored, logged or written to the audit log here;
* everything here needs a signed-in account. The license server gets the account's number, email address and plan end
  date, never a password or payment detail. The emailed code never reaches the browser or a log;
* plan changes are sent to the license server every few minutes (sync_plans, run by the job worker);
* the license server's own messages are shown exactly as they are.
Settings: HUB_URL and PORTAL_SECRET (or PORTAL_SECRET_FILE). Without them the page says licensing is not available.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests
from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request
from markupsafe import escape

from .auth import current_user
from .db import audit, get_db, utcnow
from .plans import paid_until
from .ratelimit import rate_limit

bp = Blueprint("licenses", __name__)

TIMEOUT = (10, 45)              # the license server waits up to 20 s for a sleeping free host to wake up
CALLS_PER_HOUR = 1500           # per visitor address; a whole college can share one address
HEALTH_SECONDS = 60
SYNC_SECONDS = 300              # how often plan changes are sent to the license server
UNAVAILABLE = "The license service is not available right now. Please try again in a few minutes."
BUSY = "Many licenses are being checked right now. Please try again in a minute."
ACTIONS = {"check": "check", "connect": "connect", "issue": "issue", "confirm": "confirm", "recover": "recover", "recover-code": "recover/start", "recover-finish": "recover/finish"}
VARIABLES = ("team_pass", "server_code", "secret_key")
_slots = threading.BoundedSemaphore(8)      # slow websites can never use up all of Codeskys' request threads
_health: dict = {}
_sync = {"at": 0.0}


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


def _call(method, path, body=None, timeout=TIMEOUT, cfg=None):
    ip = "worker" if cfg else request.remote_addr or "unknown"
    cfg = cfg or current_app.config
    missing = configured(cfg)
    if missing:
        raise HubProblem(missing)
    try:
        r = requests.request(method, cfg["HUB_URL"] + path, json=body, timeout=timeout, allow_redirects=False,
                             headers={"x-portal-secret": cfg["PORTAL_SECRET"], "x-client-ip": ip})
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise HubProblem(f"the license server did not answer ({type(exc).__name__})") from exc
    if r.status_code == 401:
        raise HubProblem("the license server refused PORTAL_SECRET: it must be the same on both servers")
    if r.status_code >= 500 or 300 <= r.status_code < 400 or not isinstance(data, dict):
        raise HubProblem(f"the license server answered {r.status_code}")
    return r.status_code, data


def _account(user) -> dict:
    return {"id": str(user["id"]), "email": user["email"], "plan_until": paid_until(user)[0]}


def _remember(conn, acc):
    """The last plan state the license server knows for an account that holds a license."""
    conn.execute("INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                 "updated_at = excluded.updated_at", ("license:" + acc["id"], json.dumps([acc["plan_until"], acc["email"]]), utcnow()))


def sync_plans(conn, cfg, force=False) -> int:
    """Sends new plan dates and email addresses of license holders to the license server. Run by the job worker."""
    if configured(cfg) or (not force and time.time() - _sync["at"] < SYNC_SECONDS):
        return 0
    _sync["at"] = time.time()
    changed = []
    for r in conn.execute("SELECT s.key, s.value, u.* FROM settings s LEFT JOIN users u ON u.id = CAST(substr(s.key, 9) AS INTEGER) "
                          "WHERE s.key LIKE 'license:%'").fetchall():
        old = json.loads(r["value"])
        acc = _account(r) if r["id"] else {"id": r["key"][8:], "email": "", "plan_until": 0}      # account deleted
        if [acc["plan_until"], acc["email"]] != old:
            changed.append(acc)
    for i in range(0, len(changed), 200):
        part = changed[i:i + 200]
        try:
            status, _ = _call("POST", "/partner/plans", {"accounts": part}, cfg=cfg)
        except HubProblem as exc:
            logging.getLogger("kova").warning("license service: plans not sent: %s", exc.reason)      # tried again next time
            return i
        if status != 200:
            return i
        for acc in part:
            _remember(conn, acc)
        conn.commit()
    return len(changed)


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


@bp.get("/api/license/account")
def account():
    """The license of the signed-in person: until when it is active and which projects it covers."""
    user = current_user()
    if user is None:
        return jsonify(error="Log in to manage your license.", code="login"), 401
    try:
        status, data = _call("POST", "/partner/account", {"account": _account(user)}, timeout=(5, 15))
    except HubProblem as exc:
        return _unavailable(exc)
    if status != 200 or not data.get("linked"):
        return jsonify(linked=False, plan=paid_until(user)[0] > 0)
    return jsonify(linked=True, plan=paid_until(user)[0] > 0, active=bool(data.get("active")), until=_shown(user, data.get("until")),
                   project_limit=data.get("project_limit"),
                   projects=[{k: p.get(k) for k in ("license_id", "url", "project", "status")} for p in data.get("projects") or []])


def _shown(user, until):
    """The end date to show: the plan's own end date when the plan decides, "" for no end."""
    mine, shown = paid_until(user)
    until = int(until or 0)
    if mine >= until:
        return shown
    return datetime.fromtimestamp(until, timezone.utc).isoformat(timespec="seconds")


@bp.post("/api/license/<action>")
def act(action):
    if action not in ACTIONS:
        return jsonify(error="Not found."), 404
    user = current_user()
    if user is None:
        return jsonify(error="Log in to manage your license.", code="login"), 401
    sent = request.get_json(silent=True) or {}
    url, code = str(sent.get("url") or "").strip(), str(sent.get("code") or "").strip()
    if not url or len(url) > 300:
        return jsonify(error="Enter the full address of your project, for example https://my-project.example.com"), 422
    github = ""
    if action in ("check", "issue"):
        from .reader import ReaderError, clean_github
        if not str(sent.get("github") or "").strip():
            return jsonify(error="Enter the GitHub repository of your project too, for example https://github.com/your-name/your-project"), 422
        try:
            github = clean_github(sent["github"])["url"]
        except ReaderError as exc:
            return jsonify(error=str(exc)), 422
    if action == "recover-finish" and not (len(code) == 4 and code.isdigit()):
        return jsonify(error="Enter the 4-digit code from the email."), 422
    fields = VARIABLES if action == "connect" else ("secret_key",) if action == "recover" else ()
    values = {k: str(sent.get(k) or "").strip() for k in fields}
    if any(not v or len(v) > 100 for v in values.values()):
        return jsonify(error="Enter your secret key." if action == "recover" else "Add all three variables first."), 422
    if rate_limit(get_db(), f"license:{request.remote_addr}", limit=CALLS_PER_HOUR, per_seconds=3600):
        return jsonify(error="Too many requests from your network. Please try again later."), 429
    if not _slots.acquire(blocking=False):
        return jsonify(error=BUSY, code="busy"), 503
    try:
        body = {"url": url, "account": _account(user), **({"code": code} if action == "recover-finish" else {}), **values}
        status, data = _call("POST", f"/partner/{ACTIONS[action]}", body)
    except HubProblem as exc:
        return _unavailable(exc)
    finally:
        _slots.release()
    problem = data.get("error") if isinstance(data.get("error"), dict) else None
    if action != "check":
        audit(f"license.{action}", actor_id=user["id"], target=url[:200], ip=request.remote_addr,
              detail=(problem or {}).get("code") if problem else data.get("license_id"))
    if action == "confirm" and (status == 200 or (problem or {}).get("code") == "inactive"):
        db = get_db()
        _remember(db, body["account"])
        db.commit()
    if status >= 400:
        return jsonify(error=str((problem or {}).get("message") or UNAVAILABLE), code=(problem or {}).get("code")), status
    if action == "issue":
        from .reader import ReaderError, save_links
        try:
            save_links(get_db(), user["id"], url, github)          # New project fills both links in
        except ReaderError:
            pass
    if action == "check":
        return jsonify(ok=bool(data.get("ok")), message=data.get("message"), project=data.get("project"), server_task=data.get("server_task"),
                       variables=[v.upper() for v in VARIABLES] if data.get("ok") else [],
                       has_key=bool(data.get("has_key")), reachable=data.get("reachable") is not False,
                       lines=[{"text": str(x.get("text")), "ok": bool(x.get("ok"))} for x in data.get("lines") or []])
    if action == "confirm":
        return jsonify(ok=bool(data.get("ok")), message=data.get("message"), license_id=data.get("license_id"), until=_shown(user, data.get("until")))
    if action == "connect":
        return jsonify(ok=bool(data.get("ok")), variable=data.get("variable"), message=data.get("message"))
    if action == "recover-code":
        return _send_code(data, user["email"])
    return jsonify(license_key=data.get("license_key"), license_id=data.get("license_id"), existing=bool(data.get("existing")))


def _send_code(data, email):
    """Emails the code to the signed-in person. The answer to the browser never holds the code."""
    from . import mailer
    app, minutes = current_app._get_current_object(), int(data.get("minutes") or 10)
    subject, text, html = mailer.license_code_email(app.config, str(data["code"]), minutes)
    try:
        mailer.send_mail(app, email, subject, text, html)
    except (mailer.MailNotConfigured, mailer.MailFailed):
        return jsonify(error="The email could not be sent right now. Please try again later.", code="mail"), 503
    return jsonify(sent=True, email=email, minutes=minutes)


# ------------------------------------------------------------------ the public guide, also for AI assistants
def _guide_values() -> dict:
    from .reader import install_url
    return {"base": _base(), "name": current_app.config["PLATFORM_NAME"], "install": install_url() or "https://github.com/settings/installations"}


@bp.get("/help/<name>")
def guide(name):
    from . import license_guide
    if name not in license_guide.GUIDES:
        abort(404)
    return render_template("_license_guide.html" if request.args.get("part") else "license_guide.html",
                           platform_name=current_app.config["PLATFORM_NAME"], **license_guide.view(name, _guide_values()))


@bp.get("/help/<name>.md")
def guide_text(name):
    from . import license_guide
    if name not in license_guide.GUIDES:
        abort(404)
    return Response(license_guide.markdown(name, _guide_values()), content_type="text/markdown; charset=utf-8")


@bp.get("/llms.txt")
def llms():
    base = _base()
    return Response(f"# {current_app.config['PLATFORM_NAME']}\n\n> Hosting for projects, and project licenses.\n\n## Guides\n\n"
                    f"- [How to get your project license]({base}/help/license.md): complete steps, from the live project to the active license\n"
                    f"- [Connect GitHub]({base}/help/github.md): connect the account, give read-only access, create the project\n", content_type="text/plain; charset=utf-8")


@bp.get("/robots.txt")
def robots():
    return Response(f"User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /live/\n\nSitemap: {_base()}/sitemap.xml\n", content_type="text/plain; charset=utf-8")


@bp.get("/sitemap.xml")
def sitemap():
    urls = "".join(f"<url><loc>{escape(_base() + p)}</loc></url>" for p in ("/", "/license", "/help/license", "/help/github"))
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>', content_type="application/xml")


def _base() -> str:
    return current_app.config.get("PUBLIC_URL") or request.url_root.rstrip("/")
