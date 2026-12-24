import hmac
import os
import secrets

from flask import Flask, g, jsonify, request, session

from . import db as dbmod
from .config import build_config, load_dotenv
from .users import ValidationError, create_user

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _asset_version(app) -> str:
    """A short hash of the static files (names, sizes, times): it changes whenever a release changes them."""
    import hashlib
    h = hashlib.sha1()
    root = os.path.join(app.root_path, "static")
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(folder, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            h.update(f"{os.path.relpath(p, root)}|{st.st_size}|{int(st.st_mtime)}".encode())
    return h.hexdigest()[:10]


def create_app(test_config: dict | None = None) -> Flask:
    load_dotenv()
    app = Flask(__name__)
    app.config.update(build_config())
    if test_config:
        app.config.update(test_config)

    if app.config.get("TRUSTED_PROXIES"):
        # Behind Caddy every request arrives from the proxy; trust its X-Forwarded-For so each visitor is
        # counted by their own address (not one shared address for everybody).
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=int(app.config["TRUSTED_PROXIES"]))
    # Refuse oversized bodies before Flask spools them to disk (ZIP uploads are the largest request).
    if not app.config.get("MAX_CONTENT_LENGTH"):
        app.config["MAX_CONTENT_LENGTH"] = (max(int(app.config.get("MAX_UPLOAD_MB", 100)),
                                                int(app.config.get("UPLOAD_MAX_MB", 50))) + 1) * 1024 * 1024
    dbmod.migrate(app.config["DATABASE"])
    from . import logsafety
    logsafety.configure(app.config)
    app.teardown_appcontext(dbmod.close_db)
    _bootstrap_admin(app)

    from .auth import bp as auth_bp
    from .pages import bp as pages_bp
    from .status import bp as status_bp
    from .projects import bp as projects_bp
    from .account import bp as account_bp
    from .admin import bp as admin_bp
    from .sites import bp as sites_bp
    from .providers import bp as providers_bp
    from .webhooks import bp as webhooks_bp
    from .forms import bp as forms_bp
    from .billing import bp as billing_bp
    from .tlsask import bp as tlsask_bp
    from .uploads import bp as uploads_bp
    from .upi import bp as upi_bp
    from .statichost import bp as statichost_bp
    from .outhooks import bp as outhooks_bp
    from .sysmetrics import bp as sysmetrics_bp
    from .apidocs import VersionPrefix, bp as apidocs_bp
    from .dbservice import bp as dbservice_bp
    from .objectstore import bp as objectstore_bp
    from .functions import bp as functions_bp
    from .monitor import bp as monitor_bp
    from .teams import bp as teams_bp
    from .mfa import bp as mfa_bp
    from .siteperf import bp as siteperf_bp
    from .institutions import bp as institutions_bp
    from .entitlements import bp as entitlements_bp
    from .pipelines import bp as pipelines_bp
    from .aigateway import bp as aigateway_bp
    from .volumes import bp as volumes_bp
    from .mission import bp as mission_bp
    from .pyjobs import bp as pyjobs_bp
    from .projectdata import bp as projectdata_bp
    from .infra import bp as infra_bp
    from .licenses import bp as licenses_bp
    from .reader import bp as reader_bp

    for blueprint in (auth_bp, status_bp, pages_bp, projects_bp, account_bp, admin_bp, sites_bp,
                      providers_bp, webhooks_bp, forms_bp, billing_bp, tlsask_bp, uploads_bp, upi_bp,
                      statichost_bp, outhooks_bp, sysmetrics_bp, apidocs_bp, dbservice_bp, objectstore_bp,
                      functions_bp, monitor_bp, teams_bp, mfa_bp, siteperf_bp,
                      institutions_bp, entitlements_bp, pipelines_bp,
                      aigateway_bp, volumes_bp, mission_bp, pyjobs_bp, projectdata_bp, infra_bp,
                      licenses_bp, reader_bp):
        app.register_blueprint(blueprint)
    app.wsgi_app = VersionPrefix(app.wsgi_app)

    # Job handlers register themselves on import; the worker needs them loaded.
    from . import engine  # noqa: F401

    _start_inline_worker(app)

    # Uploaded files may only be requested by browsers, and the size of a request is capped.
    app.config["MAX_CONTENT_LENGTH"] = (int(app.config["MAX_UPLOAD_MB"]) + 5) * 1024 * 1024

    @app.before_request
    def sites_by_host():
        """<name>.<SITES_DOMAIN> serves that project's site, and nothing else (no dashboard, no API)."""
        from . import uploads
        slug = uploads.host_site_slug(app.config)
        if slug:
            return uploads.serve_site(slug, request.path)
        return None

    @app.errorhandler(413)
    def too_large(_e):
        return jsonify(error=f"That upload is larger than the {app.config['MAX_UPLOAD_MB']} MB limit."), 413

    @app.before_request
    def static_site_host():
        """<slug>.<STATIC_SITES_DOMAIN> serves that project's uploaded site (separate origin, no sandbox)."""
        domain = app.config.get("STATIC_SITES_DOMAIN")
        host = (request.host or "").split(":", 1)[0].lower()
        if not domain or not host.endswith("." + domain) or request.method not in ("GET", "HEAD"):
            return None
        slug = host[: -len(domain) - 1]
        if "." in slug:
            return None
        from .db import get_db
        from .statichost import serve
        db = get_db()
        p = db.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
        d = db.execute("SELECT * FROM deployments WHERE id = ? AND status = 'ready' AND provider = 'static' "
                       "AND artifact_digest != ''",
                       (p["current_deployment_id"],)).fetchone() if p and p["current_deployment_id"] else None
        if d is None:
            return ("No live site here.", 404, {"Content-Type": "text/plain; charset=utf-8"})
        g.static_prefix = ""
        return serve(app.config, p, d, request.path, sandbox=False)

    @app.before_request
    def bearer_token():
        header = request.headers.get("Authorization", "")
        if not (request.path.startswith("/api/") and header.startswith("Bearer kova_")):
            return None
        from .account import token_hash
        from .db import get_db, utcnow
        db = get_db()
        row = db.execute("SELECT * FROM api_tokens WHERE token_hash = ?", (token_hash(header[7:].strip()),)).fetchone()
        if row is None or (row["expires_at"] and row["expires_at"] < utcnow()):
            return jsonify(error="Invalid or expired API token."), 401
        scope = row["scope"] if "scope" in row.keys() else "full"
        if scope != "full":
            from .account import DEPLOY_WRITE
            writes = request.method not in SAFE_METHODS
            if request.path.startswith(("/api/admin", "/api/tokens", "/api/account", "/api/billing")) \
                    or request.path.rstrip("/") == "/api/projects/upload" or (
                    writes and (scope == "read" or not request.path.rstrip("/").endswith(DEPLOY_WRITE))):
                return jsonify(error=f"This API token has the '{scope}' scope and cannot do that."), 403
        db.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (utcnow(), row["id"]))
        db.commit()
        g.token_uid = row["user_id"]
        return None

    @app.before_request
    def csrf_protect():
        # Webhooks carry their own proof: a provider HMAC signature or a secret
        # URL token. They cannot send a session CSRF header, so they are exempt
        # here and authenticated in kova.webhooks instead.
        if (g.get("token_uid") or request.path.startswith("/api/hooks/")
                or request.path.startswith("/api/public/forms/")
                or request.path.startswith("/api/internal/")       # host collector: its own bearer token
                or request.path.startswith("/api/ai/v1/")):         # AI gateway: project keys only, never the session
            return None
        if request.path.startswith("/api/") and request.method not in SAFE_METHODS:
            sent = request.headers.get("X-CSRF-Token", "")
            expected = session.get("csrf", "")
            if not expected or not hmac.compare_digest(sent, expected):
                return jsonify(error="Your session expired. Reload the page and try again."), 403

    from .browsers import attach_cookie
    app.after_request(attach_cookie)

    # Always show people the newest screens after an update. Every static file address gets ?v=<hash of the
    # files>, so a new release is fetched at once instead of the browser re-using an old copy for hours.
    asset_version = _asset_version(app)
    app.config["ASSET_VERSION"] = asset_version      # shown to administrators as the "build" id

    @app.url_defaults
    def _version_static(endpoint, values):
        if endpoint == "static" and "v" not in values:
            values["v"] = asset_version

    @app.after_request
    def _static_caching(resp):
        if request.endpoint == "static" and resp.status_code == 200:
            resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if request.args.get("v")
                                             else "no-cache")        # un-versioned: always re-check
        return resp

    @app.after_request
    def security_headers(resp):
        if "static_prefix" in g:
            # An uploaded static site: its own (sandboxed) policy from kova.statichost stands; the
            # dashboard's CSP would both break the site and drop the sandbox that isolates it.
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
            resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            return resp
        resp.headers["X-Content-Type-Options"] = "nosniff"
        if getattr(g, "live_site", False):
            return resp  # uploaded sites set their own, stricter headers
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        # Razorpay Checkout (script + iframe) is allowed only on the signed-in app shell
        # and only when billing is configured.
        rzp = ""
        if request.path == "/":
            from .billing import get_config as billing_config
            bc = billing_config()
            if bc.enabled and bc.checkout_open and session.get("uid"):
                rzp = " https://checkout.razorpay.com"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:" + (" https:" if rzp else "") + "; "
            "style-src 'self' 'unsafe-inline'; font-src 'self'; "
            "script-src 'self'" + rzp + "; "
            "connect-src 'self'" + (" https://api.razorpay.com https://lumberjack.razorpay.com" if rzp else "") + "; "
            + ("frame-src 'self' https://api.razorpay.com https://checkout.razorpay.com; " if rzp else "")
            + "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(404)
    def not_found(_e):
        if request.path.startswith("/api/"):
            return jsonify(error="Not found."), 404
        return "Not found", 404


    @app.errorhandler(405)
    def not_allowed(_e):
        return jsonify(error="Method not allowed."), 405

    return app


def _start_inline_worker(app):
    """Run the queue worker in-process unless a dedicated worker is used.

    The queue itself is in the database, so this is only about who turns the
    crank. Tests and `manage.py worker` opt out and drive it explicitly.
    """
    if not app.config.get("INLINE_WORKER", True) or app.config.get("TESTING"):
        return
    # Flask's reloader runs the module twice; only the child process should work.
    if os.environ.get("WERKZEUG_RUN_MAIN") == "false":
        return
    from .jobs import Worker

    worker = Worker(app.config["DATABASE"], app.config)
    app.config["_WORKER"] = worker
    worker.start_thread()
    app.logger.info("Codeskys inline queue worker started (%s)", worker.id)
    if app.config.get("LOCAL_DOCKER"):
        from .localdocker import start_collector
        start_collector(app.config)                 # container metrics, as the VPS host collector does
        app.logger.info("Codeskys local Docker metrics collector started")


def ensure_csrf() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _bootstrap_admin(app: Flask):
    """Create the first admin from env vars only when no users exist."""
    email = os.environ.get("KOVA_ADMIN_EMAIL", "").strip()
    password = os.environ.get("KOVA_ADMIN_PASSWORD", "")
    if not email or not password:
        return
    conn = dbmod.connect(app.config["DATABASE"])
    try:
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
        try:
            create_user(conn, email, os.environ.get("KOVA_ADMIN_NAME", "Administrator"), password, "admin")
            app.logger.info("Bootstrap admin created for %s", email)
        except ValidationError as exc:
            app.logger.error("Bootstrap admin NOT created: %s", exc)
    finally:
        conn.close()
