import os
from datetime import timedelta
import secrets
from pathlib import Path

from .crypto import load_key

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path=None):
    """Tiny .env loader (no extra dependency). Real environment wins."""
    path = Path(path or ROOT / ".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _secret_key(instance_dir: Path, env: str) -> str:
    configured = os.environ.get("KOVA_SECRET_KEY", "").strip()
    if configured:
        return configured
    if env == "production":
        raise RuntimeError("KOVA_SECRET_KEY must be set when KOVA_ENV=production")
    key_file = instance_dir / "secret_key"
    if key_file.is_file():
        return key_file.read_text(encoding="utf-8").strip()
    instance_dir.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    key_file.write_text(key, encoding="utf-8")
    return key


def _file_or_env(name: str) -> str:
    """``NAME_FILE`` (a mounted secret file) wins over ``NAME``."""
    path = os.environ.get(f"{name}_FILE", "").strip()
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return os.environ.get(name, "").strip()


def build_config() -> dict:
    env = os.environ.get("KOVA_ENV", "development").lower()
    instance = Path(os.environ.get("KOVA_INSTANCE_DIR") or ROOT / "instance")
    instance.mkdir(parents=True, exist_ok=True)
    return {
        "ENV_NAME": env,
        "PLATFORM_NAME": os.environ.get("KOVA_PLATFORM_NAME", "Codeskys"),
        "SECRET_KEY": _secret_key(instance, env),
        "DATABASE": str(instance / "kova.db"),
        "INSTANCE_DIR": str(instance),
        "SITE_CACHE_DIR": os.environ.get("KOVA_SITE_CACHE_DIR") or str(instance / "site-cache"),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": os.environ.get("KOVA_COOKIE_SECURE", "0") == "1",
        # Stay signed in for this many days (renewed on every visit) instead of until the browser closes.
        "PERMANENT_SESSION_LIFETIME": timedelta(days=max(1, int(os.environ.get("KOVA_SESSION_DAYS", "30") or 30))),
        # How many reverse proxies sit in front of the app (Caddy = 1). Needed to see each visitor's REAL
        # address; without it every visitor shares the proxy's address and the sign-in limits trip for everyone.
        "TRUSTED_PROXIES": int(os.environ.get("KOVA_TRUSTED_PROXIES", "1" if env == "production" else "0") or 0),
        # One account per browser for ordinary users (administrators are exempt, so they can test other accounts).
        "ONE_ACCOUNT_PER_BROWSER": os.environ.get("KOVA_ONE_ACCOUNT_PER_BROWSER", "1") == "1",
        # A very high ceiling for guessing an ADMINISTRATOR password (it is never locked out, so nobody can lock you out).
        "ADMIN_LOGIN_FAILS_PER_HOUR": 60,
        "ENCRYPTION_KEY": load_key(instance, env),
        # Coolify. Environment variables win over anything stored in the database.
        "COOLIFY_URL": os.environ.get("COOLIFY_URL", "").strip().rstrip("/"),
        "COOLIFY_TOKEN": os.environ.get("COOLIFY_TOKEN", "").strip(),
        "COOLIFY_PROJECT_UUID": os.environ.get("COOLIFY_PROJECT_UUID", "").strip(),
        "COOLIFY_SERVER_UUID": os.environ.get("COOLIFY_SERVER_UUID", "").strip(),
        "COOLIFY_BASE_DOMAIN": os.environ.get("COOLIFY_BASE_DOMAIN", "").strip().lower().strip("."),
        "COOLIFY_PRIVATE_KEY_UUID": os.environ.get("COOLIFY_PRIVATE_KEY_UUID", "").strip(),
        # Coolify "GitHub App" source (private repositories through the read-only
        # codeskys-deploy App, instead of a per-repository deploy key).
        "COOLIFY_GITHUB_APP_UUID": os.environ.get("COOLIFY_GITHUB_APP_UUID", "").strip(),
        # Coolify destination (Docker network) for student apps; see docs/COOLIFY_INSTALL_PLAN.md.
        "COOLIFY_DESTINATION_UUID": os.environ.get("COOLIFY_DESTINATION_UUID", "").strip(),
        # Until codeskys.com has HTTPS, test apps are served over plain HTTP.
        "COOLIFY_FORCE_HTTPS": os.environ.get("COOLIFY_FORCE_HTTPS", "1") == "1",
        # Caddy terminates TLS for app hostnames (on-demand certificates, approved by
        # /internal/tls-ask). Coolify/Traefik then get plain http:// domains, so Traefik
        # never requests certificates or redirects, while students see https:// URLs.
        "COOLIFY_TLS_AT_EDGE": os.environ.get("COOLIFY_TLS_AT_EDGE", "0") == "1",
        # A deployment is "ready" only once its app runs and answers HTTP. Seconds to wait
        # after the build, and an optional in-server probe target (Traefik, e.g.
        # http://coolify-proxy:80) used with the app's Host header instead of its public URL.
        "COOLIFY_READY_TIMEOUT": int(os.environ.get("COOLIFY_READY_TIMEOUT", "180") or 180),
        "COOLIFY_PROBE_URL": os.environ.get("COOLIFY_PROBE_URL", "").strip().rstrip("/"),
        # Local Docker backend (kova/localdocker.py): real builds with docker compose on this machine,
        # each app on 127.0.0.1:<port base + project id>. For a laptop without a Coolify server.
        "LOCAL_DOCKER": os.environ.get("KOVA_LOCAL_DOCKER", "0") == "1",
        "LOCAL_DOCKER_PORT_BASE": int(os.environ.get("KOVA_LOCAL_DOCKER_PORT_BASE", "20000") or 20000),
        # Codeskys authorization service (ForgeOps authz), see
        # forgeops/authz/WEBSITE_INTEGRATION.md. Server-side only; the website key opens
        # /internal/website/* only and never reaches a browser.
        "AUTHZ_URL": os.environ.get("CODESKYS_AUTHZ_URL", "").strip().rstrip("/"),
        "AUTHZ_WEBSITE_KEY": _file_or_env("CODESKYS_AUTHZ_WEBSITE_KEY"),
        # 1 = a real (Coolify) deployment is refused unless the project is linked to authz
        #     and its repository is GitHub-verified.
        "AUTHZ_REQUIRED": os.environ.get("CODESKYS_AUTHZ_REQUIRED", "0") == "1",
        # Where deployment-bound runtime secrets are handed to the runtime-proxy
        # sidecar: a root-owned directory mounted (read-only) into that sidecar only.
        # Empty = no runtime credential is requested at all, so none can leak.
        # NEVER a build env var, the student app's env, the website DB or a log.
        "RUNTIME_SECRET_DIR": os.environ.get("CODESKYS_RUNTIME_SECRET_DIR", "").strip(),
        # Non-secret URL of the runtime proxy as seen from a deployed app (sidecar).
        "RUNTIME_URL": os.environ.get("CODESKYS_RUNTIME_URL", "").strip().rstrip("/"),
        # Coolify deployments (Phase 5): the shared runtime gateway as seen from an app,
        # e.g. http://coolify-proxy. Set together with RUNTIME_SECRET_DIR (the gateway's
        # read-only secret store) to give Coolify apps protected Codeskys services.
        "RUNTIME_GATEWAY_URL": os.environ.get("CODESKYS_RUNTIME_GATEWAY_URL", "").strip().rstrip("/"),
        # Member-less group that may read runtime secret files (the sidecar gets it
        # via group_add). Empty = files are owner-only (0600).
        "RUNTIME_SECRET_GID": os.environ.get("CODESKYS_RUNTIME_SECRET_GID", "").strip(),
        # Sidecar wiring for generated deployments (docs/COOLIFY_INSTALL_PLAN.md §5).
        "RUNTIME_IMAGE": os.environ.get("CODESKYS_RUNTIME_IMAGE", "").strip(),
        "RUNTIME_SECRET_HOST_DIR": os.environ.get("CODESKYS_RUNTIME_SECRET_HOST_DIR", "").strip(),
        "APPS_NETWORK": os.environ.get("CODESKYS_APPS_NETWORK", "codeskys-apps").strip(),
        "RUNTIME_LINK_NETWORK": os.environ.get("CODESKYS_RUNTIME_LINK_NETWORK", "codeskys-runtime-link").strip(),
        # MUST differ per website instance on one Docker host (prod vs staging), and must
        # be excluded from Docker/Coolify default-address-pools.
        "RUNTIME_SUBNET_POOL": os.environ.get("CODESKYS_RUNTIME_SUBNET_POOL", "10.213.0.0/16").strip(),
        "WEBSITE_INSTANCE": os.environ.get("CODESKYS_WEBSITE_INSTANCE", "default").strip().lower(),
        # Project licenses (kova/licenses.py): the company's license server and the secret shared with it.
        # Server side only. Empty = the License page says licensing is not available.
        "HUB_URL": os.environ.get("HUB_URL", "").strip().rstrip("/"),
        "PORTAL_SECRET": _file_or_env("PORTAL_SECRET"),
        # Git provider OAuth. Secrets stay server-side and are never sent to the browser.
        "GITHUB_CLIENT_ID": os.environ.get("GITHUB_CLIENT_ID", "").strip(),
        "GITHUB_CLIENT_SECRET": _file_or_env("GITHUB_CLIENT_SECRET"),
        "GITHUB_OAUTH_SCOPE": os.environ.get("KOVA_GITHUB_OAUTH_SCOPE", "").strip(),
        # The public name of the read-only GitHub App (github.com/apps/<slug>), for private program repositories (kova/reader.py).
        "GITHUB_APP_SLUG": os.environ.get("GITHUB_APP_SLUG", "").strip().lower(),
        "GITLAB_CLIENT_ID": os.environ.get("GITLAB_CLIENT_ID", "").strip(),
        "GITLAB_CLIENT_SECRET": _file_or_env("GITLAB_CLIENT_SECRET"),
        "PUBLIC_URL": os.environ.get("KOVA_PUBLIC_URL", "").strip().rstrip("/"),
        # Email sign-up verification (a 6-digit code). 1 = required (the default).
        "EMAIL_OTP_REQUIRED": os.environ.get("KOVA_EMAIL_OTP", "1") == "1",
        "OTP_MINUTES": int(os.environ.get("KOVA_OTP_MINUTES", "10")),
        # Outgoing mail (SMTP). Works with Gmail, Brevo, SendGrid, Zoho or any SMTP server.
        "SMTP_HOST": os.environ.get("KOVA_SMTP_HOST", "").strip(),
        "SMTP_PORT": int(os.environ.get("KOVA_SMTP_PORT", "587") or 587),
        "SMTP_USER": os.environ.get("KOVA_SMTP_USER", "").strip(),
        "SMTP_PASSWORD": _file_or_env("KOVA_SMTP_PASSWORD"),
        "SMTP_FROM": os.environ.get("KOVA_SMTP_FROM", "").strip(),
        "SMTP_SECURITY": os.environ.get("KOVA_SMTP_SECURITY", "starttls").strip().lower(),
        # Manual UPI payments (the owner approves each payment after checking the bank app).
        "UPI_ENABLED": os.environ.get("KOVA_UPI", "1") == "1",
        "UPI_ID": os.environ.get("KOVA_UPI_ID", "codeskysindia@okhdfcbank").strip(),
        "UPI_NAME": os.environ.get("KOVA_UPI_NAME", "Codeskys").strip(),
        "UPI_AID": os.environ.get("KOVA_UPI_AID", "uGICAgKCg58W_aw").strip(),
        "LOGIN_MAX_FAILURES": 5,
        "LOGIN_LOCK_MINUTES": 15,
        "VERSION": "1.1.0",
        "SIM_SPEED": float(os.environ.get("KOVA_SIM_SPEED", "1")),
        "SYSTEM_DOMAIN": os.environ.get("KOVA_SYSTEM_DOMAIN", "codeskys.com"),
        "GIT_LOOKUPS": os.environ.get("KOVA_GIT_LOOKUPS", "1") == "1",
        # Run the PostgreSQL/MySQL/MongoDB/Redis a single-app project needs next to it (manageddb.py).
        # Off until the owner turns it on: such projects are then told to set their own settings.
        "MANAGED_DATABASES": os.environ.get("KOVA_MANAGED_DATABASES", "0") == "1",
        # Deployment lifetime and per-build resource ceilings.
        "DEFAULT_TTL_HOURS": int(os.environ.get("KOVA_TTL_HOURS", "24")),
        "BUILD_MEMORY": os.environ.get("KOVA_BUILD_MEMORY", "512M").strip(),
        "BUILD_CPUS": os.environ.get("KOVA_BUILD_CPUS", "0.5").strip(),
        # Run the queue worker inside the web process. Convenient for one machine;
        # set to 0 and run `python manage.py worker` separately in production.
        "INLINE_WORKER": os.environ.get("KOVA_INLINE_WORKER", "1") == "1",
        # Direct file upload (zip). The free-plan ceiling; see uploads.py.
        "MAX_UPLOAD_MB": int(os.environ.get("KOVA_MAX_UPLOAD_MB", "100")),
        "MAX_UPLOAD_FILES": int(os.environ.get("KOVA_MAX_UPLOAD_FILES", "20000")),
        # Where the build server fetches an uploaded application's source (an address of this
        # website only the build server can reach, e.g. http://172.23.0.11:8000), and the
        # caller addresses allowed (comma-separated CIDRs). Empty URL = uploads stay static-only.
        # The local Docker backend reads upload archives from disk; the URL only carries the token.
        "BUILD_SOURCE_URL": (os.environ.get("KOVA_BUILD_SOURCE_URL", "").strip().rstrip("/")
                             or ("http://127.0.0.1:5000" if os.environ.get("KOVA_LOCAL_DOCKER") == "1" else "")),
        "BUILD_SOURCE_PEERS": os.environ.get("KOVA_BUILD_SOURCE_PEERS", "").strip(),
        # Wildcard domain for live links, e.g. "apps.codeskys.com" gives
        # https://<name>.apps.codeskys.com/. Empty = links look like /live/<name>/.
        "SITES_DOMAIN": os.environ.get("KOVA_SITES_DOMAIN", "").strip().lower().strip("."),
        # Static hosting for ZIP / drag-and-drop uploads (served by Codeskys itself, no container).
        "UPLOAD_MAX_MB": int(os.environ.get("KOVA_UPLOAD_MAX_MB", "50")),
        "ARTIFACT_DIR": os.environ.get("KOVA_ARTIFACT_DIR", "").strip() or str(instance / "artifacts"),
        "UPLOAD_DIR": os.environ.get("KOVA_UPLOAD_DIR", "").strip() or str(instance / "artifact-uploads"),
        # Keep this many published static versions per project for instant rollback.
        "ARTIFACT_RETENTION": int(os.environ.get("KOVA_ARTIFACT_RETENTION", "5")),
        # Optional separate registrable domain for uploaded sites, e.g. "codeskys.site": sites are then
        # also served at https://<slug>.codeskys.site/ (needs wildcard DNS + proxy route to Codeskys).
        "STATIC_SITES_DOMAIN": os.environ.get("KOVA_STATIC_SITES_DOMAIN", "").strip().lower().strip("."),
        # Outgoing webhooks: refuse private/loopback targets (SSRF). Only tests turn this off.
        # Managed databases on shared servers (kova.dbservice). Empty admin URL = engine unavailable.
        # The admin URL is the server's superuser connection and is never shown to anyone; *_HOST is the
        # host:port the apps reach it on (a private network name), defaulting to the admin URL's host.
        "DBSERVICE_POSTGRES_ADMIN_URL": os.environ.get("KOVA_DBSERVICE_POSTGRES_ADMIN_URL", "").strip(),
        "DBSERVICE_POSTGRES_HOST": os.environ.get("KOVA_DBSERVICE_POSTGRES_HOST", "").strip(),
        "DBSERVICE_PGVECTOR": os.environ.get("KOVA_DBSERVICE_PGVECTOR", "0") == "1",
        "DBSERVICE_MYSQL_ADMIN_URL": os.environ.get("KOVA_DBSERVICE_MYSQL_ADMIN_URL", "").strip(),
        "DBSERVICE_MYSQL_HOST": os.environ.get("KOVA_DBSERVICE_MYSQL_HOST", "").strip(),
        "DBSERVICE_MARIADB_ADMIN_URL": os.environ.get("KOVA_DBSERVICE_MARIADB_ADMIN_URL", "").strip(),
        "DBSERVICE_MARIADB_HOST": os.environ.get("KOVA_DBSERVICE_MARIADB_HOST", "").strip(),
        "DBSERVICE_REDIS_ADMIN_URL": os.environ.get("KOVA_DBSERVICE_REDIS_ADMIN_URL", "").strip(),
        "DBSERVICE_REDIS_HOST": os.environ.get("KOVA_DBSERVICE_REDIS_HOST", "").strip(),
        "DBSERVICE_MONGO_ADMIN_URL": os.environ.get("KOVA_DBSERVICE_MONGO_ADMIN_URL", "").strip(),
        "DBSERVICE_MONGO_HOST": os.environ.get("KOVA_DBSERVICE_MONGO_HOST", "").strip(),
        "DBSERVICE_QUOTA_MB": int(os.environ.get("KOVA_DBSERVICE_QUOTA_MB", "256")),
        "DBSERVICE_CONNECTION_LIMIT": int(os.environ.get("KOVA_DBSERVICE_CONNECTION_LIMIT", "10")),
        # Managed object storage on a Garage server (kova.objectstore). Empty = unavailable.
        # STORAGE_S3_ENDPOINT is what apps use; STORAGE_S3_PUBLIC_ENDPOINT what signed URLs (browsers) use.
        "STORAGE_ADMIN_URL": os.environ.get("KOVA_STORAGE_ADMIN_URL", "").strip(),
        "STORAGE_ADMIN_TOKEN": os.environ.get("KOVA_STORAGE_ADMIN_TOKEN", "").strip(),
        "STORAGE_S3_ENDPOINT": os.environ.get("KOVA_STORAGE_S3_ENDPOINT", "").strip(),
        "STORAGE_S3_PUBLIC_ENDPOINT": os.environ.get("KOVA_STORAGE_S3_PUBLIC_ENDPOINT", "").strip(),
        "STORAGE_REGION": os.environ.get("KOVA_STORAGE_REGION", "garage").strip(),
        "STORAGE_QUOTA_MB": int(os.environ.get("KOVA_STORAGE_QUOTA_MB", "1024")),
        "STORAGE_MAX_OBJECTS": int(os.environ.get("KOVA_STORAGE_MAX_OBJECTS", "100000")),
        # Serverless functions (kova.functions): the host runner (infra/functions/runner.py). Empty = unavailable.
        "FUNCTIONS_RUNNER_URL": os.environ.get("KOVA_FUNCTIONS_RUNNER_URL", "").strip(),
        "FUNCTIONS_RUNNER_TOKEN": os.environ.get("KOVA_FUNCTIONS_RUNNER_TOKEN", "").strip(),
        "FUNCTIONS_LOG_DAYS": int(os.environ.get("KOVA_FUNCTIONS_LOG_DAYS", "14")),
        # Monitoring (kova.monitor): probe interval per live app, component checks, collector token, retention.
        "MONITOR_INTERVAL": int(os.environ.get("KOVA_MONITOR_INTERVAL", "300")),
        "STATUS_INTERVAL": int(os.environ.get("KOVA_STATUS_INTERVAL", "120")),
        "METRICS_INGEST_TOKEN": os.environ.get("KOVA_METRICS_INGEST_TOKEN", "").strip(),
        "METRICS_KEEP_DAYS": int(os.environ.get("KOVA_METRICS_KEEP_DAYS", "90")),
        # Build minutes (kova.entitlements): "report" (default) measures, shows and alerts but never blocks;
        # "enforce" refuses new deployments above allowance + grace. Accounts created before ENFORCE_FROM
        # stay report-only for EXISTING_GRACE_DAYS after it. Allowances per plan can be set here.
        # Optional AI gateway (kova.aigateway): off unless KOVA_AI_GATEWAY=1 and a provider is added.
        "AI_GATEWAY": os.environ.get("KOVA_AI_GATEWAY", "0") == "1",
        "AI_TIMEOUT": int(os.environ.get("KOVA_AI_TIMEOUT", "60")),
        "AI_MONTHLY_BUDGET_USD": float(os.environ.get("KOVA_AI_MONTHLY_BUDGET_USD", "0") or 0),
        "AI_TOKENS": {plan: int(v) for plan, v in ((p, os.environ.get(f"KOVA_AI_TOKENS_{p.upper()}", ""))
                                                   for p in ("hobby", "pro", "team", "premium")) if v},
        # CI/CD pipelines (kova.pipelines): commands run only on the host pipeline runner.
        "PIPELINES_RUNNER_URL": os.environ.get("KOVA_PIPELINES_RUNNER_URL", "").strip(),
        "PIPELINES_RUNNER_TOKEN": os.environ.get("KOVA_PIPELINES_RUNNER_TOKEN", "").strip(),
        "PIPELINE_IMAGES": os.environ.get("KOVA_PIPELINE_IMAGES", "").strip(),
        "PIPELINE_PARALLEL": int(os.environ.get("KOVA_PIPELINE_PARALLEL", "2")),
        "PIPELINE_ARTIFACT_DAYS": int(os.environ.get("KOVA_PIPELINE_ARTIFACT_DAYS", "7")),
        "PIPELINE_RUN_TIMEOUT": int(os.environ.get("KOVA_PIPELINE_RUN_TIMEOUT", "7200")),
        # Release safety (production 2026-12): new restrictions and unverified services are opt-in.
        # CONCURRENCY_MODE "report" (default) never makes a deployment wait; "enforce" queues it for a slot.
        "CONCURRENCY_MODE": os.environ.get("KOVA_CONCURRENCY_MODE", "report").strip().lower(),
        # Persistent volumes change the generated compose file; off until verified on this Coolify.
        "VOLUMES_ENABLED": os.environ.get("KOVA_VOLUMES", "0") == "1",
        "BUILD_MINUTES_MODE": os.environ.get("KOVA_BUILD_MINUTES_MODE", "report").strip().lower(),
        "BUILD_MINUTES_GRACE_PCT": int(os.environ.get("KOVA_BUILD_MINUTES_GRACE_PCT", "10")),
        "BUILD_MINUTES_ENFORCE_FROM": os.environ.get("KOVA_BUILD_MINUTES_ENFORCE_FROM", "").strip(),
        "BUILD_MINUTES_EXISTING_GRACE_DAYS": int(os.environ.get("KOVA_BUILD_MINUTES_EXISTING_GRACE_DAYS", "30")),
        "BUILD_MINUTES_ALLOWANCE": {plan: int(v) for plan, v in (
            (p, os.environ.get(f"KOVA_BUILD_MINUTES_{p.upper()}", "")) for p in ("hobby", "pro", "team", "premium")) if v},
        "WEBHOOK_ALLOW_PRIVATE": os.environ.get("KOVA_WEBHOOK_ALLOW_PRIVATE", "0") == "1",
    }
