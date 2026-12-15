from urllib.parse import urlparse

from flask import Blueprint, current_app, jsonify

from .auth import current_user, login_required
from .db import get_db, utcnow

bp = Blueprint("status", __name__, url_prefix="/api")


@bp.get("/health")
def health():
    """Unauthenticated liveness probe (no sensitive data)."""
    try:
        get_db().execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:  # pragma: no cover - defensive
        db_ok = False
    code = 200 if db_ok else 503
    return jsonify(status="ok" if db_ok else "degraded", database=db_ok,
                   version=current_app.config["VERSION"], time=utcnow()), code


def capabilities(db, cfg, provider_ready: bool) -> dict:
    """Which optional services are actually running on this server, from each module's own check.
    The dashboard uses this instead of fixed labels, so a feature is shown as working only when it is."""
    from . import aigateway, functions, objectstore, pipelines
    from .dbservice import availability
    from .monitor import COLLECTOR_FRESH_S, _now, _ts
    newest = db.execute("SELECT MAX(ts) FROM app_metrics").fetchone()[0]
    ai = aigateway.enabled(cfg) and bool(aigateway.providers(db))
    return {
        "deployments": provider_ready,
        "databases": sorted(e for e, v in availability(cfg).items() if v.get("available")),
        "storage": objectstore.available(cfg)[0],
        "volumes": bool(cfg.get("VOLUMES_ENABLED")),
        "functions": functions.available(cfg)[0],
        "pipelines": pipelines.runner_available(cfg),
        "ai": ai,
        "metrics": bool(newest) and (_now().timestamp() - _ts(newest)) < COLLECTOR_FRESH_S,
    }


@bp.get("/platform/status")
@login_required
def platform_status():
    """Real status only. The engine is reported as not_configured until Phase 5 adds the live check.

    Students get neutral ``engine`` fields only; the ``coolify`` block (with its
    internal host) is for administrators."""
    from .engine import active_provider, coolify_settings
    cs = coolify_settings(get_db(), current_app.config)
    url, token = cs["url"], cs["token"]
    configured = bool(url and token)
    engine = {"configured": configured, "state": "unchecked" if configured else "not_configured"}
    if cs.get("local"):
        from . import localdocker
        info = localdocker.cached_engine_info()
        engine = {"configured": True, "kind": "local-docker", "state": "running" if info.get("ok") else "unavailable"}
        if current_user()["role"] == "admin":
            engine |= {k: info.get(k) for k in ("version", "cpus", "memory_mb", "containers_running", "error")}
    row = get_db().execute("SELECT COUNT(*) AS n FROM users").fetchone()
    is_admin = current_user()["role"] == "admin"
    out = dict(
        capabilities=capabilities(get_db(), current_app.config, provider_ready=configured),
        platform=current_app.config["PLATFORM_NAME"],
        version=current_app.config["VERSION"],
        database={"ok": True},
        engine=engine,
        provider=active_provider(get_db(), current_app.config),
        users=row["n"] if is_admin else None,
        build=current_app.config.get("ASSET_VERSION") if is_admin else None,
    )
    if is_admin:
        out["coolify"] = engine | {"host": urlparse(url).netloc if url else None}
    return jsonify(**out)
