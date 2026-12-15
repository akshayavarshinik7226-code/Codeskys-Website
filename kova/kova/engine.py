"""Deployment engine: the state machine and its two providers.

    queued ──▶ building ──┬──▶ ready ──▶ expired (after the project's TTL)
                          ├──▶ failed
                          └──▶ cancelled

Work is driven by the durable queue in :mod:`kova.jobs`, so a deployment survives
a restart. Two providers implement the same contract:

``simulator``
    Runs the pipeline locally and writes realistic logs **without building or
    running any repository code**. Nothing it produces is ever labelled a real
    deployment: rows carry ``provider='simulator'`` and the UI badges them.

``coolify``
    Creates and drives a real Coolify *service* (one per project) over its v1 API.

Cancellation crosses process boundaries through the database: the API sets
``stage='cancelling'`` and the worker notices on its next checkpoint.
"""
import hashlib
import json
import random
import secrets
import shutil
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests

from . import authz_client, buildpolicy, runtime_secrets
from .db import get_setting, utcnow
from .crypto import Secrets
from .security import for_student, redact
from .gitinfo import FRAMEWORKS, latest_commit
from .jobs import enqueue, handler

SIMULATOR = "simulator"
COOLIFY = "coolify"
STATIC = "static"  # uploaded files, hosted directly by Codeskys (real)
JOB = "job"        # a Python batch / command-line project run in an isolated container (kova.pyjobs)


class CoolifyError(RuntimeError):
    """A Coolify call failed. Always surfaced to the user — never swallowed.

    ``str(exc)`` is safe for students; ``detail`` keeps the unredacted upstream text
    for administrators.
    """

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail or message


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- settings

def coolify_settings(conn, app_config) -> dict:
    """Environment variables win; the Integrations screen is the fallback store."""
    if app_config.get("LOCAL_DOCKER"):
        # kova/localdocker.py stands in for Coolify: same contract, this machine's Docker.
        return {"url": "local-docker", "token": "local", "project_uuid": "local", "server_uuid": "local",
                "environment_name": "local", "base_domain": "", "private_key_uuid": "", "github_app_uuid": "",
                "destination_uuid": "", "force_https": False, "tls_at_edge": False, "local": True,
                "ready_timeout": int(app_config.get("COOLIFY_READY_TIMEOUT") or 180), "probe_url": ""}
    return {
        "url": (app_config.get("COOLIFY_URL") or get_setting(conn, "coolify_url", "") or "").rstrip("/"),
        "token": app_config.get("COOLIFY_TOKEN") or get_setting(conn, "coolify_token", "") or "",
        "project_uuid": app_config.get("COOLIFY_PROJECT_UUID") or get_setting(conn, "coolify_project_uuid", "") or "",
        "server_uuid": app_config.get("COOLIFY_SERVER_UUID") or get_setting(conn, "coolify_server_uuid", "") or "",
        "environment_name": get_setting(conn, "coolify_environment", "production") or "production",
        "base_domain": (app_config.get("COOLIFY_BASE_DOMAIN") or get_setting(conn, "coolify_base_domain", "") or ""),
        "private_key_uuid": app_config.get("COOLIFY_PRIVATE_KEY_UUID") or get_setting(conn, "coolify_private_key_uuid", "") or "",
        "github_app_uuid": app_config.get("COOLIFY_GITHUB_APP_UUID") or get_setting(conn, "coolify_github_app_uuid", "") or "",
        # Dedicated Docker network "destination" for student apps, so they share no
        # network with Coolify's own database, Redis or API.
        "destination_uuid": app_config.get("COOLIFY_DESTINATION_UUID") or get_setting(conn, "coolify_destination_uuid", "") or "",
        "force_https": _force_https(conn, app_config),
        "tls_at_edge": bool(app_config.get("COOLIFY_TLS_AT_EDGE")) or get_setting(conn, "coolify_tls_at_edge", "") == "1",
        # Readiness check after a build: how long to wait, and where to send the HTTP
        # probe from inside the server (Traefik), instead of the public URL.
        "ready_timeout": int(app_config.get("COOLIFY_READY_TIMEOUT") or 180),
        "probe_url": (app_config.get("COOLIFY_PROBE_URL") or "").rstrip("/"),
    }


def app_domains(slug: str, settings) -> tuple:
    """(domain given to Coolify, public URL shown to the student), or (None, None).

    With TLS at the edge, Caddy holds the certificate and forwards plain HTTP to
    Traefik: Coolify must get an http:// domain (an https:// one makes Traefik
    request its own certificate and redirect to HTTPS, which loops behind Caddy).
    """
    base = (settings.get("base_domain") or "").strip().lower().strip(".")
    if not base:
        return None, None
    host = f"{slug}.{base}"
    if settings.get("tls_at_edge"):
        return f"http://{host}", f"https://{host}"
    scheme = "https" if settings.get("force_https", True) else "http"
    return f"{scheme}://{host}", f"{scheme}://{host}"


def _force_https(conn, app_config) -> bool:
    stored = get_setting(conn, "coolify_force_https", "")
    if stored in ("0", "1"):
        return stored == "1"
    return bool(app_config.get("COOLIFY_FORCE_HTTPS", True))


def coolify_ready(settings) -> bool:
    return bool(settings["url"] and settings["token"] and settings["project_uuid"] and settings["server_uuid"])


def active_provider(conn, app_config) -> str:
    """Coolify only when it is both selected and completely configured.

    A half-configured Coolify never silently becomes a real deployment, and never
    strands a build either — it falls back to the simulator, which the UI labels.
    """
    if app_config.get("LOCAL_DOCKER"):
        return COOLIFY                          # the real engine, backed by kova/localdocker.py
    if get_setting(conn, "deploy_provider", SIMULATOR) == COOLIFY and coolify_ready(coolify_settings(conn, app_config)):
        return COOLIFY
    return SIMULATOR


# ---------------------------------------------------------------- Coolify client

class Coolify:
    """Thin client over the Coolify v1 API. The token never leaves the backend."""

    def __init__(self, url: str, token: str, timeout: float = 20.0):
        self.base = url.rstrip("/") + "/api/v1"
        self.timeout = timeout
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                        "Content-Type": "application/json"}

    def _req(self, method, path, **kw):
        try:
            r = requests.request(method, self.base + path, headers=self.headers, timeout=self.timeout, **kw)
        except requests.RequestException as exc:
            raise CoolifyError(f"Could not reach the deployment engine: {exc.__class__.__name__}",
                               f"Could not reach Coolify at {self.base}: {exc}") from exc
        if r.status_code == 401:
            raise CoolifyError("The deployment engine rejected the API token (401). Check the token and its permissions.")
        if r.status_code == 403:
            raise CoolifyError("The deployment engine denied this action (403). The token is missing a required permission.")
        if r.status_code >= 400:
            try:
                body = r.json()
                msg = body.get("message") or body.get("error") or json.dumps(body)[:300]
            except ValueError:
                msg = r.text[:300]
            raise CoolifyError(f"The deployment engine returned {r.status_code}: {redact(msg)}",
                               f"Coolify returned {r.status_code}: {msg}")
        try:
            return r.json()
        except ValueError:
            return {"raw": r.text}

    # -- discovery
    def version(self):
        return self._req("GET", "/version")

    def servers(self):
        return self._req("GET", "/servers")

    def projects(self):
        return self._req("GET", "/projects")

    def private_keys(self):
        return self._req("GET", "/security/keys")

    # -- the project's app = one Coolify *service* (Services API, Coolify 4.7.5)
    #
    # 4.7.5 has no endpoint that creates an *application* from a raw compose file, and
    # its git/Dockerfile application build packs build with --network host. A service
    # made from docker_compose_raw is started with `docker compose up -d --build` on
    # exactly that file, which keeps the build isolation of the generated compose.
    # Paths, fields and abilities checked against openapi.yaml, routes/api.php and
    # ServicesController.php at the v4.7.5 tag (COOLIFY_SINGLE_VPS_PLAN.md §14).
    # Start, stop, restart and delete only queue work and return a message: progress
    # is read from the service's ``status`` ("starting:…" while the build runs).

    def services(self):
        return self._req("GET", "/services")

    def create_service(self, body: dict) -> str:
        return self._req("POST", "/services", json=body)["uuid"]

    def update_service(self, uuid: str, body: dict):
        return self._req("PATCH", f"/services/{uuid}", json=body)

    def get_app(self, uuid: str):
        return self._req("GET", f"/services/{uuid}")

    def bulk_envs(self, uuid: str, envs: list):
        if envs:
            return self._req("PATCH", f"/services/{uuid}/envs/bulk", json={"data": envs})

    def app_logs(self, uuid: str, lines: int = 200):
        """Output of the ``app`` container. Needs the read:sensitive ability, which the
        Codeskys token does not have: callers treat a refusal as "no logs"."""
        return self._req("GET", f"/services/{uuid}/logs", params={"sub_service_name": "app", "lines": lines})

    def stop_app(self, uuid: str):
        try:
            return self._req("POST", f"/services/{uuid}/stop", params={"docker_cleanup": "true"})
        except CoolifyError as exc:
            if "already stopped" in str(exc).lower():
                return {"message": "already stopped"}
            raise

    def start_app(self, uuid: str):
        """Builds and starts. Coolify refuses (400) a service that is already running."""
        return self._req("POST", f"/services/{uuid}/start")

    def restart_app(self, uuid: str):
        """Stops, then builds and starts again with the stored compose file."""
        return self._req("POST", f"/services/{uuid}/restart")

    def run_app(self, uuid: str):
        """Build and start the stored compose file: start, or restart when it is running."""
        try:
            return self.start_app(uuid)
        except CoolifyError as exc:
            if "already running" not in str(exc).lower():
                raise
        return self.restart_app(uuid)

    def delete_app(self, uuid: str):
        # delete_connected_networks removes only the service's own network (named after
        # its uuid), never the external codeskys-* networks the compose file joins.
        return self._req("DELETE", f"/services/{uuid}", params={
            "delete_configurations": "true", "delete_volumes": "true",
            "docker_cleanup": "true", "delete_connected_networks": "true"})


def client_for(conn, app_config):
    s = coolify_settings(conn, app_config)
    if s.get("local"):
        from .localdocker import LocalDocker
        return LocalDocker(app_config), s
    if not (s["url"] and s["token"]):
        raise CoolifyError("The deployment engine is not configured. An administrator must connect it in Integrations.")
    return Coolify(s["url"], s["token"]), s


# ---------------------------------------------------------------- db helpers

def _log(conn, dep_id, line, level="info", stage=""):
    from .logsafety import redact_for_deployment
    line = redact_for_deployment(conn, None, dep_id, str(line))
    conn.execute("INSERT INTO deploy_logs (deployment_id, ts, level, stage, line) VALUES (?,?,?,?,?)",
                 (dep_id, utcnow(), level, stage, line[:4000]))
    conn.commit()


def _set(conn, dep_id, **fields):
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE deployments SET {cols} WHERE id = ?", (*fields.values(), dep_id))
    conn.commit()


def _notify(conn, user_id, kind, title, body, link):
    if user_id:
        conn.execute("INSERT INTO notifications (user_id, kind, title, body, link, created_at) VALUES (?,?,?,?,?,?)",
                     (user_id, kind, title, for_student(body), link, utcnow()))
        conn.commit()


def _cancel_requested(conn, dep_id) -> bool:
    row = conn.execute("SELECT stage, status FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    return bool(row) and (row["stage"] == "cancelling" or row["status"] == "cancelled")


def request_cancel(conn, dep_id):
    """Signal a running build to stop. Crosses process boundaries via the database."""
    conn.execute("UPDATE deployments SET stage = 'cancelling' WHERE id = ? AND status IN ('queued','building')",
                 (dep_id,))
    conn.commit()


def _ms_since(iso):
    return int((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() * 1000)


HOSTING_GRACE = timedelta(hours=24)       # after paid hosting ends, before the app is expired


def hosting_expiry(conn, user_id) -> str | None:
    """When a paid-hosting account's deployments expire (end of the paid period + grace), or None
    when the account has no paid hosting that still counts."""
    row = conn.execute("SELECT hosting_until FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not row["hosting_until"]:
        return None
    until = datetime.fromisoformat(row["hosting_until"]) + HOSTING_GRACE
    return until.isoformat(timespec="seconds") if until > datetime.now(timezone.utc) else None


def extend_for_hosting(conn, user_id) -> int:
    """After a paid-hosting payment: the account's live deployments stay up until the new end (+ grace).
    Only the expiry time changes (no rebuild, same URL, same data). A deployment the expiry worker has
    already claimed (stage 'expiring') is not touched: it is being removed and cannot be saved.
    Returns how many deployments were extended."""
    until = hosting_expiry(conn, user_id)
    if not until:
        return 0
    cur = conn.execute(
        "UPDATE deployments SET expires_at = ? WHERE status = 'ready' AND expired_at IS NULL AND stage != 'expiring' "
        "AND (expires_at IS NULL OR expires_at < ?) AND project_id IN (SELECT id FROM projects WHERE owner_id = ?)",
        (until, until, user_id))
    return cur.rowcount


def _finish(conn, dep, project, status, url=None, error=None):
    started = dep["started_at"] or dep["created_at"]
    fields = {"status": status, "stage": status, "finished_at": utcnow(), "duration_ms": _ms_since(started)}
    if url:
        fields["url"] = url
    if error:
        fields["error"] = error[:500]
    if status == "ready":
        # ONE clock per project (see plans.py): a free project's first successful deployment
        # starts its single window and every later deployment inherits the same expiry; paid
        # hosting lasts as long as it was paid for (+ the 24 h grace); an administrator's
        # deployments have no end date. None means "no end date".
        from . import plans
        expires = plans.expiry_for_new_deployment(conn, project)
        if expires:
            fields["expires_at"] = expires
    _set(conn, dep["id"], **fields)
    from .entitlements import check_alerts
    owner = conn.execute("SELECT * FROM users WHERE id = ?", (project["owner_id"],)).fetchone()
    if owner is not None:
        check_alerts(conn, owner)               # 80 % / 100 % of build minutes and bandwidth
    if status == "ready" and dep["target"] == "production":
        # A live app passed its health check just now: the "stopped" a failed or cancelled earlier
        # deployment left behind must not stay on the dashboard (Refresh reads Coolify's exact state).
        live = dep["provider"] != SIMULATOR
        conn.execute("UPDATE projects SET current_deployment_id = ?, updated_at = ?"
                     + (", app_state = 'running'" if live else "") + " WHERE id = ?",
                     (dep["id"], utcnow(), project["id"]))
        conn.commit()
    link = f"#/projects/{project['slug']}/deployments/{dep['id']}"
    if status in ("ready", "failed", "cancelled"):
        from .outhooks import deployment_event
        fresh = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep["id"],)).fetchone()
        deployment_event(conn, fresh or dep, project, f"deploy.{status}")
    sim = " (simulated)" if dep["provider"] == SIMULATOR else ""
    if status == "ready":
        _notify(conn, project["owner_id"], "deploy.ready", f"{project['name']} is live{sim}",
                f"Deploy #{dep['number']} published to {dep['target']}.", link)
    elif status == "failed":
        _notify(conn, project["owner_id"], "deploy.failed", f"{project['name']} failed to deploy",
                error or f"Deploy #{dep['number']} failed.", link)


# ---------------------------------------------------------------- producing work

def enqueue_deploy(conn, dep_id):
    return enqueue(conn, "deploy", {"deployment_id": dep_id}, dedupe_key=f"deploy:{dep_id}", max_attempts=3)


def resolve_commit(project, branch, token=None, exact=False):
    """Real head commit when the provider is reachable, else a placeholder (simulator only).
    ``exact``: a real build needs the real commit, so ``(None, "")`` instead of a placeholder."""
    provider = _col(project, "git_provider", "") or "github"
    c = latest_commit(project["repo_full_name"], branch, token=token, provider=provider)
    if c:
        return c["sha"], c["message"]
    return (None, "") if exact else (secrets.token_hex(20), "")


# ---------------------------------------------------------------- authorization (authz)

class AuthorizationRefused(RuntimeError):
    """authz said no (or could not be asked). The message is safe to show students."""


# Non-secret identifiers a deployment's app may read. The runtime SECRET is never
# an environment variable (build steps and the app could read it): it goes only
# to the runtime-proxy sidecar as a file, via :mod:`kova.runtime_secrets`.
RUNTIME_ENV = ("CODESKYS_DEPLOYMENT_ID", "CODESKYS_REPOSITORY_ID", "CODESKYS_RUNTIME_SECRET",
               "CODESKYS_RUNTIME_URL")


def _col(row, name, default=None):
    return row[name] if name in row.keys() else default


def authorize_deployment(conn, app_config, dep, project, with_credential=True):
    """Verify the repository with authz and, when a runtime-secret sink exists and
    ``with_credential``, obtain a deployment-bound credential for this REAL build.

    Returns NON-SECRET Coolify env entries (possibly empty). Raises
    :class:`AuthorizationRefused` with a student-facing message when the build
    must not go ahead (suspended project, repository mismatch, ...).
    """
    client = authz_client.client_from_config(app_config)
    linked = bool(_col(project, "authz_project_id", ""))
    if client is None or not linked:
        if app_config.get("AUTHZ_REQUIRED"):
            raise AuthorizationRefused(
                "This project is not linked to Codeskys authorization yet. Link it in the project's "
                "Settings (or ask an administrator) before deploying.")
        why = ("Project is not linked to Codeskys authorization" if not linked
               else "Codeskys authorization is not configured on this server")
        _log(conn, dep["id"], f"{why}: the app will run, but protected Codeskys services will refuse it.",
             "warn", "provisioning")
        return []
    pid = project["authz_project_id"]
    try:
        state = client.get_project(pid)
        if not state.get("can_deploy", True):
            raise authz_client.AuthzError(403, str(state.get("code") or authz_client.POLICY))
        repo_id = project["github_repo_id"]
        if not repo_id:
            reg = client.register_repository(pid, project["github_installation_id"])
            repo_id = int(reg["github_repo_id"])
            conn.execute("UPDATE projects SET github_repo_id = ? WHERE id = ?", (repo_id, project["id"]))
            conn.commit()
            _log(conn, dep["id"], f"Repository verified with GitHub: {reg.get('full_name')} (id {repo_id}, "
                                  f"{reg.get('verified_by')})", "success", "provisioning")
        if not with_credential:
            # authz checks the repository when it issues a credential; without one the
            # same rule is applied to the registered id in the project object.
            registered = (state.get("repository") or {}).get("github_repo_id")
            if project["github_repo_id"] and registered is not None and int(registered) != int(repo_id):
                raise authz_client.AuthzError(403, authz_client.REPO)
            _log(conn, dep["id"], "Repository verified. Protected Codeskys services are not enabled on this "
                                  "server, so the app runs without them.", "warn", "provisioning")
            return []
        if not runtime_secrets.enabled(app_config):
            _log(conn, dep["id"], "Repository verified. Protected Codeskys services are not enabled on this "
                                  "server, so the app runs without them.", "warn", "provisioning")
            return []
        out = client.create_deployment(pid, repo_id, dep["commit_sha"])
    except authz_client.AuthzError as exc:
        # Operator detail (status/code/reference) goes to the build log; never secrets.
        _log(conn, dep["id"], f"Authorization refused: {exc.describe()}", "error", "provisioning")
        raise AuthorizationRefused(exc.user_message()) from None
    dep_ref = str(out.get("deployment_id") or "")[:32]
    secret = out.pop("runtime_secret", "") or ""
    _set(conn, dep["id"], authz_deployment_id=dep_ref)
    try:
        if not secret:
            raise runtime_secrets.SinkError("authz returned no runtime secret")
        runtime_secrets.deliver(app_config, dep_ref, secret)
    except runtime_secrets.SinkError as exc:
        del secret
        _log(conn, dep["id"], f"Could not prepare protected Codeskys services ({exc.__class__.__name__}).",
             "error", "provisioning")
        raise AuthorizationRefused("Codeskys could not prepare this deployment. "
                                   "Try again; if it keeps failing, please contact support.") from None
    del secret
    # authz superseded the project's earlier deployments; drop their secret files.
    for prev in conn.execute("SELECT * FROM deployments WHERE project_id = ? AND id != ? "
                             "AND authz_deployment_id != '' AND authz_revoked_at IS NULL",
                             (project["id"], dep["id"])).fetchall():
        runtime_secrets.discard(app_config, prev["authz_deployment_id"])
        conn.execute("UPDATE deployments SET authz_revoked_at = ? WHERE id = ?", (utcnow(), prev["id"]))
    conn.commit()
    _log(conn, dep["id"], f"Repository verified. Protected Codeskys services enabled for this deployment "
                          f"(reference {dep_ref}).", "success", "provisioning")
    is_preview = dep["target"] == "preview"
    env = [{"key": "CODESKYS_DEPLOYMENT_ID", "value": dep_ref, "is_preview": is_preview},
           {"key": "CODESKYS_REPOSITORY_ID", "value": str(repo_id), "is_preview": is_preview}]
    if app_config.get("RUNTIME_URL"):
        env.append({"key": "CODESKYS_RUNTIME_URL", "value": app_config["RUNTIME_URL"], "is_preview": is_preview})
    return env


# A revocation that fails (authz unreachable) is retried by a durable job: every
# 5 minutes for ~25 hours, longer than authz's own backstop TTL
# (AUTHZ_DEPLOYMENT_TTL_DAYS=1), after which the credential is dead anyway.
REVOKE_RETRY_ATTEMPTS = 300


def schedule_revoke_retry(conn, dep_ref: str, deployment_id, reason: str):
    """Queue a durable revocation retry. Survives restarts and project deletion
    (the job carries the credential id itself, not just the deployment row)."""
    return enqueue(conn, "authz_revoke",
                   {"authz_deployment_id": dep_ref, "deployment_id": deployment_id, "reason": reason[:200]},
                   dedupe_key=f"authz-revoke:{dep_ref}", delay=15, max_attempts=REVOKE_RETRY_ATTEMPTS)


def _revoke_remote(app_config, dep_ref: str, reason: str):
    """Revoke at authz. Raises RuntimeError when authz did not confirm it."""
    client = authz_client.client_from_config(app_config)
    if client is None:
        raise RuntimeError("authz is not configured")
    try:
        client.revoke_deployment(dep_ref, reason)
    except authz_client.AuthzError as exc:
        if exc.status != 404:                  # 404 = already gone: nothing left to revoke
            raise RuntimeError(exc.describe()) from None


# Marks the note of a revocation authz has not confirmed yet (callers look for it).
REVOKE_PENDING = "confirmation will be retried automatically"


def revoke_authz_deployment(conn, app_config, dep, reason: str) -> str:
    """Revoke a deployment's credential. Idempotent; never raises.

    Local kill switch first: the sidecar's secret file is zeroed in place and
    removed, so this server stops using the credential at once, whether or not
    authz can be reached right now. Then authz is told; if that fails, a durable
    retry is queued.
    """
    dep_ref = _col(dep, "authz_deployment_id", "")
    if not dep_ref or _col(dep, "authz_revoked_at"):
        return ""
    runtime_secrets.discard(app_config, dep_ref)
    try:
        _revoke_remote(app_config, dep_ref, reason)
    except RuntimeError as exc:
        schedule_revoke_retry(conn, dep_ref, dep["id"], reason)
        return (f"Protected Codeskys services were switched off for this deployment; the {REVOKE_PENDING} "
                f"(reference {dep_ref}).")
    conn.execute("UPDATE deployments SET authz_revoked_at = ? WHERE id = ?", (utcnow(), dep["id"]))
    conn.commit()
    return f"Protected Codeskys services disabled (reference {dep_ref})."


def revoke_project_credentials(conn, app_config, project_id, reason: str) -> list:
    """Revoke every unrevoked credential of a project (deletion, suspension)."""
    notes = []
    rows = conn.execute("SELECT * FROM deployments WHERE project_id = ? AND authz_deployment_id != '' "
                        "AND authz_revoked_at IS NULL", (project_id,)).fetchall()
    for d in rows:
        n = revoke_authz_deployment(conn, app_config, d, reason)
        if n:
            notes.append(n)
    return notes


# ---------------------------------------------------------------- job handlers

@handler("deploy")
def run_deployment(conn, app_config, payload, beat):
    dep_id = payload["deployment_id"]
    dep = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    if dep is None or dep["status"] in ("ready", "failed", "cancelled", "expired"):
        return
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (dep["project_id"],)).fetchone()
    if project is None:
        return
    if _cancel_requested(conn, dep_id):
        _finish(conn, dep, project, "cancelled")
        return
    from .entitlements import admit
    if not dep["started_at"] and not admit(conn, dep, project, app_config):
        return                                  # stays queued until the owner has a free build slot
    if not dep["started_at"]:
        _set(conn, dep_id, status="building", stage="initializing", started_at=utcnow())
        from .outhooks import deployment_event
        deployment_event(conn, conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone(),
                         project, "deploy.started")
    else:
        _set(conn, dep_id, status="building")
    dep = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    try:
        if dep["provider"] == COOLIFY:
            _run_coolify(conn, app_config, dep, project, beat)
        elif dep["provider"] == STATIC:
            _run_static(conn, app_config, dep, project, beat)
        elif dep["provider"] == JOB:
            from .pyjobs import run_job
            run_job(conn, app_config, dep, project, beat)
        else:
            _run_simulator(conn, app_config, dep, project, beat)
    except Cancelled:
        _log(conn, dep_id, "Deployment cancelled by user", "warn", "cancelled")
        _finish(conn, dep, project, "cancelled")
    except AuthorizationRefused as exc:
        _log(conn, dep_id, str(exc), "error", "error")
        _finish(conn, dep, project, "failed", error=str(exc))
    except CoolifyError as exc:
        _log(conn, dep_id, str(exc), "error", "error")
        _finish(conn, dep, project, "failed", error=str(exc))
    # A build that did not go live must not leave a working credential behind.
    final = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    if final is not None and final["status"] in ("failed", "cancelled"):
        note = revoke_authz_deployment(conn, app_config, final, f"build {final['status']}")
        if note:
            _log(conn, dep_id, note, "info", final["status"])
        if final["provider"] == STATIC:
            from . import uploads
            uploads.discard_deployment(conn, app_config, final)
    if (final is not None and final["provider"] == COOLIFY and final["trigger"] == "upload"
            and final["status"] not in ("queued", "building")):
        # The image is built (or never will be): the uploaded source is no longer needed.
        from . import uploads
        uploads.remove_deployment_files(app_config, final)


@handler("expire")
def expire_deployment(conn, app_config, payload, beat):
    """TTL reached: tear the deployment down and mark it expired.

    The Coolify service is only removed when this deployment is the one it is
    currently serving. Codeskys deletes **only** services it created itself — the
    guard is that it must match the uuid Codeskys stored, the name Codeskys gave it and
    the ownership marker in its description.
    """
    dep_id = payload["deployment_id"]
    dep = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    if dep is None or dep["expired_at"]:
        return
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (dep["project_id"],)).fetchone()
    if project is None:
        return
    # Paid hosting bought since the sweep queued this: extend instead of expiring.
    force = bool(payload.get("force"))             # an administrator's "expire now"
    if not force and dep["stage"] != "expiring" and dep["status"] == "ready":
        extend_for_hosting(conn, project["owner_id"])
        conn.commit()
    # Claim: one conditional UPDATE that also checks paid hosting, so a payment and the expiry can never
    # both win. A payment committed first makes the claim match nothing; once the claim is committed,
    # extend_for_hosting leaves this deployment alone (it is being removed).
    grace_start = (datetime.now(timezone.utc) - HOSTING_GRACE).isoformat(timespec="seconds")
    claimed = conn.execute(
        "UPDATE deployments SET stage = 'expiring' WHERE id = ? AND expired_at IS NULL AND (stage = 'expiring' OR "
        "(status = 'ready' AND (? OR NOT EXISTS (SELECT 1 FROM users u JOIN projects p ON p.owner_id = u.id "
        "WHERE p.id = deployments.project_id AND u.hosting_until IS NOT NULL AND u.hosting_until > ?))))",
        (dep_id, 1 if force else 0, grace_start)).rowcount
    conn.commit()
    if not claimed:
        return                                  # not due any more (paid hosting) or already handled
    dep = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    note = "Deployment expired."
    is_live = project["current_deployment_id"] == dep["id"]
    if dep["trigger"] == "upload":
        from . import uploads
        uploads.remove_snapshot(app_config, dep)      # the kept source goes with the deployment
    # Credential first: even if removing the app fails below, it can no longer
    # reach protected Codeskys services.
    revoked = revoke_authz_deployment(conn, app_config, dep, "deployment expired")
    if dep["provider"] == STATIC:
        from . import uploads
        uploads.remove_deployment_files(app_config, dep)
        note = "Site expired and its files were removed. The link now shows 404."
    elif is_live and dep["provider"] == COOLIFY and project["provider_ref"]:
        note = teardown_coolify_app(conn, app_config, project)
        still = conn.execute("SELECT provider_ref FROM projects WHERE id = ?", (project["id"],)).fetchone()
        if still and still["provider_ref"] and "Refused" not in note:
            # Coolify could not be reached / refused the delete: the app may still be
            # serving. Retry until it is gone (the 24 h limit must actually end it).
            schedule_teardown_retry(conn, project["id"], still["provider_ref"])
            note = f"{note} Removal will be retried automatically."
    elif dep["provider"] == JOB:
        from .pyjobs import remove_results
        remove_results(app_config, dep)
        note = "Job results expired and their generated files were removed."
    elif dep["provider"] == SIMULATOR:
        note = "Simulated deployment expired; it no longer serves."
    elif dep["provider"] == "static":
        note = "Static site expired; it no longer serves. Its files are removed by the retention policy."
    if revoked:
        note = f"{note} {revoked}"
    conn.execute("UPDATE deployments SET status='expired', stage='expired', expired_at=?, teardown_note=? "
                 "WHERE id = ?", (utcnow(), note[:500], dep_id))
    if is_live:
        conn.execute("UPDATE projects SET current_deployment_id = NULL, updated_at = ? WHERE id = ?",
                     (utcnow(), project["id"]))
    conn.commit()
    _log(conn, dep_id, note, "warn", "expired")
    conn.execute("INSERT INTO audit_log (ts, action, target, detail, project_id) VALUES (?,?,?,?,?)",
                 (utcnow(), "deploy.expired", f"#{dep['number']}", note[:200], project["id"]))
    conn.commit()
    from .outhooks import deployment_event
    deployment_event(conn, conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone(),
                     project, "deploy.expired")
    _notify(conn, project["owner_id"], "deploy.expired", f"{project['name']} has expired",
            "Your free 24 hours have ended, so the link now shows a 404 page. "
            "Upgrade your plan to bring this project back online.",
            f"#/projects/{project['slug']}")


def teardown_coolify_app(conn, app_config, project) -> str:
    """Stop and delete the Coolify service Codeskys created for this project. Never raises."""
    uuid = project["provider_ref"]
    if not uuid:
        return "No live application was attached to this project."
    try:
        api, _ = client_for(conn, app_config)
    except CoolifyError as exc:
        return f"Expired, but the deployment engine could not be reached to remove the application: {exc}"
    # Guard: only ever touch an application Codeskys itself created and named.
    try:
        remote = api.get_app(uuid)
    except CoolifyError as exc:
        if "404" in str(exc):
            conn.execute("UPDATE projects SET provider_ref = NULL WHERE id = ?", (project["id"],))
            conn.execute("DELETE FROM managed_credentials WHERE project_id = ?", (project["id"],))
            conn.commit()
            return "The application was already gone."
        return f"Expired, but the application could not be inspected: {exc}"
    problem = ownership_problem(remote, project)
    if problem:
        return f"Expired. Refused to delete application {uuid}: {problem}."
    try:
        api.stop_app(uuid)
    except CoolifyError:
        pass  # a stopped or already-removed app still needs deleting
    try:
        api.delete_app(uuid)
    except CoolifyError as exc:
        return f"Expired and stopped, but deleting the application failed: {exc}"
    conn.execute("UPDATE projects SET provider_ref = NULL, coolify_app_name = '' WHERE id = ?", (project["id"],))
    # Its databases and their volumes are gone: the next deployment starts them with new settings.
    conn.execute("DELETE FROM managed_credentials WHERE project_id = ?", (project["id"],))
    conn.commit()
    return f"Expired. Application {uuid} was stopped and deleted."


# ---------------------------------------------------------------- durable retries

TEARDOWN_RETRY_ATTEMPTS = 300      # every 5 min for ~25 h per job


def schedule_teardown_retry(conn, project_id: int, app_ref: str):
    # Dedupe keys are unique forever, so the key carries the UTC day: if a job
    # exhausts its attempts, the sweep can still queue a new one the next day.
    # (Two overlapping jobs are harmless: the handler re-checks and is idempotent.)
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return enqueue(conn, "coolify_teardown", {"project_id": project_id, "app_ref": app_ref},
                   dedupe_key=f"coolify-teardown:{project_id}:{app_ref}:{day}", delay=15,
                   max_attempts=TEARDOWN_RETRY_ATTEMPTS)


def teardown_pending(conn, project_id: int, app_ref: str | None = None) -> bool:
    """True while an expired project's Coolify app still exists and nothing new is
    deploying or live. Re-checked at run time so a retry never removes an app a
    newer deployment is using."""
    p = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if p is None or not p["provider_ref"] or p["current_deployment_id"] is not None:
        return False
    if app_ref is not None and p["provider_ref"] != app_ref:
        return False
    latest = conn.execute("SELECT status FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                          (project_id,)).fetchone()
    if latest is None or latest["status"] != "expired":
        return False
    busy = conn.execute("SELECT 1 FROM deployments WHERE project_id = ? AND status IN ('queued','building')",
                        (project_id,)).fetchone()
    return busy is None


@handler("coolify_teardown")
def retry_teardown(conn, app_config, payload, beat):
    pid, ref = payload["project_id"], payload.get("app_ref")
    if not teardown_pending(conn, pid, ref):
        return                                  # already gone, or a newer deployment owns it
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    note = teardown_coolify_app(conn, app_config, project)
    latest = conn.execute("SELECT id FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 1",
                          (pid,)).fetchone()
    if latest is not None:
        _log(conn, latest["id"], f"Retry: {note}", "warn", "expired")
    if "Refused" in note:
        return                                  # name guard: never retry into a foreign app
    if conn.execute("SELECT provider_ref FROM projects WHERE id = ?", (pid,)).fetchone()["provider_ref"]:
        raise RuntimeError(note)                # still there: back off and try again


QUIESCE_ATTEMPTS = 20           # with the queue's backoff: about 1.5 hours
QUIESCE_WINDOW = 60 * 50        # longer than a build may run on Coolify (45 min)


def schedule_quiesce(conn, project_id: int, app_ref: str, deployment_id: int):
    """Keep a cancelled build stopped. Coolify has no cancel for a service start: its
    stop marks the start cancelled, but a build already running on the server can
    still finish and start the container afterwards."""
    return enqueue(conn, "coolify_quiesce",
                   {"project_id": project_id, "app_ref": app_ref, "deployment_id": deployment_id},
                   dedupe_key=f"coolify-quiesce:{deployment_id}", delay=30, max_attempts=QUIESCE_ATTEMPTS)


@handler("coolify_quiesce")
def quiesce_cancelled_build(conn, app_config, payload, beat):
    """Stop the service again whenever it runs, until the build window is over.
    Raising means "look again later" (the queue's retry backoff)."""
    pid, ref, dep_id = payload["project_id"], payload["app_ref"], payload["deployment_id"]
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    if project is None or project["provider_ref"] != ref:
        return                                  # deleted, or the project has another service now
    if conn.execute("SELECT 1 FROM deployments WHERE project_id = ? AND id > ?", (pid, dep_id)).fetchone():
        return                                  # a newer deployment owns the service
    api, _ = client_for(conn, app_config)       # CoolifyError -> retried
    try:
        remote = api.get_app(ref)
    except CoolifyError as exc:
        if "404" in str(exc):
            return
        raise
    if ownership_problem(remote, project):
        return                                  # never touch a service Codeskys did not create
    status = str(remote.get("status") or "").lower()
    if not status.startswith(("exited", "stopped", "unknown")):
        if conn.execute("SELECT 1 FROM deployments WHERE project_id = ? AND id > ?", (pid, dep_id)).fetchone():
            return                              # a deploy started while Coolify was asked
        api.stop_app(ref)
        _log(conn, dep_id, f"The cancelled build's app was {status or 'running'}; stopped it again.",
             "warn", "cancelled")
        raise RuntimeError("stopped again; checking later")
    dep = conn.execute("SELECT finished_at FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    if dep is not None and dep["finished_at"] and _ms_since(dep["finished_at"]) < QUIESCE_WINDOW * 1000:
        raise RuntimeError("stopped; watching until the build window is over")


@handler("authz_revoke")
def retry_revoke(conn, app_config, payload, beat):
    dep_ref = payload["authz_deployment_id"]
    dep_id = payload.get("deployment_id")
    row = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone() if dep_id else None
    if row is not None and (row["authz_revoked_at"] or row["authz_deployment_id"] != dep_ref):
        return
    runtime_secrets.discard(app_config, dep_ref)        # idempotent
    _revoke_remote(app_config, dep_ref, payload.get("reason") or "revocation retry")   # raises -> retry
    if row is not None:
        conn.execute("UPDATE deployments SET authz_revoked_at = ? WHERE id = ?", (utcnow(), row["id"]))
        conn.commit()
        _log(conn, row["id"], f"Protected Codeskys services disabled (reference {dep_ref}, retry).", "info", row["status"])


# ---------------------------------------------------------------- simulator

def _run_simulator(conn, app_config, dep, project, beat):
    """Walks the pipeline and writes logs. Executes no repository code, ever."""
    fw = FRAMEWORKS.get(project["framework"], FRAMEWORKS["static"])
    dep_id = dep["id"]
    rnd = random.Random(dep_id)
    speed = float(app_config.get("SIM_SPEED", 1.0))

    def pause(lo, hi):
        end = time.time() + rnd.uniform(lo, hi) * speed
        while time.time() < end:
            if _cancel_requested(conn, dep_id):
                raise Cancelled()
            time.sleep(min(0.08, max(0.0, end - time.time())))
        if _cancel_requested(conn, dep_id):
            raise Cancelled()
        beat()

    def stage(name):
        _set(conn, dep_id, stage=name)

    env_count = conn.execute(
        "SELECT COUNT(*) AS n FROM env_vars WHERE project_id = ? AND (',' || targets || ',') LIKE ?",
        (project["id"], f"%,{dep['target']},%")).fetchone()["n"]
    install = project["install_command"] or fw["install"]
    build = project["build_command"] or fw["build"]
    out = project["output_dir"] or fw["output"] or "."

    stage("initializing")
    _log(conn, dep_id, "SIMULATOR — this build is not real. No repository code is fetched, built or run.",
         "warn", "initializing")
    _log(conn, dep_id, "Real deployments start once an administrator connects the deployment engine.", "warn", "initializing")
    pause(0.3, 0.7)
    stage("cloning")
    _log(conn, dep_id, f"Would clone {project['repo_url']} (branch: {dep['branch']})", stage="cloning")
    pause(0.5, 1.1)
    _log(conn, dep_id, f"Commit {dep['commit_sha'][:7]} — {dep['commit_message'] or 'latest commit'}", stage="cloning")
    if project["root_dir"]:
        _log(conn, dep_id, f"Root directory: {project['root_dir']}", stage="cloning")
    _log(conn, dep_id, f"Framework preset: {fw['name']}", stage="cloning")
    _log(conn, dep_id, f"{env_count} environment variable(s) would be injected for {dep['target']}", stage="cloning")
    if install:
        stage("installing")
        _log(conn, dep_id, f"Would run \"{install}\"", stage="installing")
        pause(0.8, 1.8)
        _log(conn, dep_id, f"(simulated) added {rnd.randint(180, 1350)} packages", stage="installing")
    stage("building")
    if build:
        _log(conn, dep_id, f"Would run \"{build}\"", stage="building")
        pause(1.0, 2.2)
        if "exit 1" in build or "--fail" in build:
            _log(conn, dep_id, "(simulated) Command failed with exit code 1", "error", "building")
            _finish(conn, dep, project, "failed", error=f"Build command \"{build}\" exited with code 1.")
            return
        for _ in range(rnd.randint(2, 5)):
            _log(conn, dep_id, f"  {out}/assets/{secrets.token_hex(4)}.js   {rnd.uniform(1.2, 180):.1f} kB", stage="building")
        _log(conn, dep_id, f"(simulated) built in {rnd.uniform(2.0, 14.0):.2f}s", "success", "building")
    else:
        _log(conn, dep_id, "No build command — files would be served as-is", stage="building")
        pause(0.2, 0.5)
    stage("deploying")
    _log(conn, dep_id, f"Would publish output from \"{out}\" with "
                       f"{project['limits_memory']} memory / {project['limits_cpus']} CPU limits", stage="deploying")
    pause(0.4, 0.9)
    url = f"/sites/{project['slug']}/" if dep["target"] == "production" else f"/sites/{project['slug']}/?deploy={dep['id']}"
    _log(conn, dep_id, f"Simulated deployment ready → {url}", "success", "ready")
    _finish(conn, dep, project, "ready", url=url)


# ---------------------------------------------------------------- static (uploaded files)

def _run_static(conn, app_config, dep, project, beat):
    """Check, unpack and publish an uploaded zip. Real hosting, no simulation."""
    from . import uploads
    dep_id = dep["id"]

    def check():
        if _cancel_requested(conn, dep_id):
            raise Cancelled()
        beat()

    def log(msg, level="info", stage=""):
        _log(conn, dep_id, msg, level, stage)

    _set(conn, dep_id, stage="initializing")
    log("Static website: Codeskys publishes your files directly (no build step).", "info", "initializing")
    check()
    zip_path = uploads.staged_zip(app_config, project["id"], dep_id)
    if not zip_path.is_file():
        msg = "The uploaded file is missing on the server. Please upload again."
        log(msg, "error", "error")
        _finish(conn, dep, project, "failed", error=msg)
        return
    _set(conn, dep_id, stage="cloning")
    log(f"Unpacking the upload ({uploads.human_size(zip_path.stat().st_size)})…", stage="cloning")
    check()
    dest = uploads.site_dir(app_config, project["id"], dep_id)
    try:
        root, stats = uploads.unpack(
            zip_path, dest, max_bytes=int(app_config["MAX_UPLOAD_MB"]) * 1024 * 1024,
            max_files=int(app_config["MAX_UPLOAD_FILES"]),
            log=lambda m, level="info": log(m, level, "cloning"))
    except uploads.UploadError as exc:
        shutil.rmtree(dest, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
        log(str(exc), "error", "error")
        _finish(conn, dep, project, "failed", error=str(exc))
        return
    check()
    _set(conn, dep_id, stage="building")
    rel_root = root.relative_to(dest).as_posix()
    log(f"Checked {stats['files']:,} files ({uploads.human_size(stats['bytes'])}). "
        f"index.html found{'' if rel_root == '.' else ' in ' + rel_root}.", "success", "building")
    _set(conn, dep_id, stage="deploying")
    stored = uploads.upload_root(app_config).resolve()
    _set(conn, dep_id, source_dir=root.resolve().relative_to(stored).as_posix())
    zip_path.unlink(missing_ok=True)
    url = uploads.site_url(app_config, project["slug"])
    check()
    log(f"Live at {url}", "success", "ready")
    fresh = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    _finish(conn, fresh, project, "ready", url=url)
    uploads.cleanup_superseded(conn, app_config, project, keep_dep_id=dep_id)
    if project["provider_ref"] and project["provider"] == COOLIFY:
        # An earlier upload of this project ran as an app: the static site replaces it.
        note = teardown_coolify_app(conn, app_config, project).replace("Expired. ", "", 1)
        log(f"The previous app version was removed: {note}", "info", "ready")


# ---------------------------------------------------------------- coolify

def coolify_refusal(app_config, project) -> str:
    """Why this project cannot be built on Coolify, or "" when it can.

    Only one build path exists: a Coolify service made from a compose file Codeskys
    generates (buildpolicy has why). Coolify's build packs run
    ``docker build --network host`` and are never used.

    A project need not be linked to Codeskys authorization: an unlinked app runs
    isolated with no access to protected Codeskys services (authorize_deployment
    logs that). ``CODESKYS_AUTHZ_REQUIRED=1`` makes the link mandatory again.
    """
    if app_config.get("AUTHZ_REQUIRED") and not _col(project, "authz_project_id", ""):
        return "Link this project to your Codeskys authorization before deploying (Project → Settings)."
    if project["is_private"]:
        return ("Private repositories cannot be deployed yet (the build needs a "
                "read-only clone path). Deploy a public repository.")
    if project["framework"] not in FRAMEWORKS:
        return "Unknown framework. Choose one of the frameworks in Project → Settings."
    return ""


def owner_marker(project) -> str:
    """Description Codeskys gives every Coolify service it creates (checked before any
    change, stop, start, restart or delete, together with the name). Coolify 4.7.5
    accepts letters, digits, spaces and - _ . , ! ? ( ) ' " + = * @ / & only."""
    return f"Managed by Codeskys - project {project['id']} ({project['slug']}). Do not edit."


def ownership_problem(remote: dict, project) -> str:
    """"" when ``remote`` is the service Codeskys created for ``project``, else why not."""
    expected = project["coolify_app_name"] or project["slug"]
    if (remote.get("name") or "") != expected:
        return f"its name {remote.get('name')!r} is not the one Codeskys created ({expected!r})"
    if (remote.get("description") or "") != owner_marker(project):
        return "it does not carry the Codeskys ownership marker"
    if remote.get("service_type"):
        return f"it is a template service ({remote.get('service_type')!r})"
    return ""


def verify_coolify_owner(api, app_uuid: str, project) -> dict:
    """The service, if it is the one Codeskys created for ``project``; else CoolifyError."""
    remote = api.get_app(app_uuid)
    problem = ownership_problem(remote, project)
    if problem:
        raise CoolifyError(f"Refusing to touch app service {app_uuid}: {problem}. "
                           "An administrator must check it.")
    return remote


def verify_coolify_app(api, app_uuid: str, project, expected_compose: dict | None = None) -> dict:
    """Refuse to touch, build or start a service that is not exactly ours, in a safe state."""
    remote = api.get_app(app_uuid)
    problems = [p for p in [ownership_problem(remote, project)] if p]
    problems += buildpolicy.coolify_service_problems(remote, expected_compose)
    if problems:
        raise CoolifyError("Refusing to build: the app service is not in the expected safe state ("
                           + "; ".join(problems) + "). An administrator must check it.")
    return remote


def service_url(remote: dict) -> str:
    """The ``app`` container's first URL as Coolify stored it (without the container
    port Codeskys appends for routing), or ""."""
    for sub in remote.get("applications") or []:
        if isinstance(sub, dict) and sub.get("name") == "app":
            first = (sub.get("fqdn") or "").split(",")[0].strip()
            parts = urlsplit(first)
            return f"{parts.scheme}://{parts.hostname}{parts.path.rstrip('/')}" if parts.hostname else ""
    return ""


def _run_coolify(conn, app_config, dep, project, beat):
    api, s = client_for(conn, app_config)
    dep_id = dep["id"]
    domain, public_url = app_domains(project["slug"], s)
    if s.get("local"):
        from .localdocker import app_url
        domain = public_url = app_url(app_config, project)
    remote = dep["provider_ref"]

    # Restart recovery: a deployment already handed to Coolify is resumed, not re-triggered.
    if remote:
        _log(conn, dep_id, f"Resuming deployment {remote} after a worker restart.", "warn", "building")
        return _poll_coolify(conn, api, dep, project, remote, public_url, beat, s, resumed=True)

    _set(conn, dep_id, stage="provisioning")
    refusal = coolify_refusal(app_config, project)
    if refusal:
        raise CoolifyError(refusal)
    if not domain:
        raise CoolifyError("This app has no public address configured: an administrator must set the "
                           "wildcard base domain before deployments can go live.")
    return _run_coolify_compose(conn, app_config, api, s, dep, project, domain, beat, public_url)


def _run_coolify_compose(conn, app_config, api, s, dep, project, domain, beat, public_url=None):
    """The student's app as one Coolify service, from a compose file Codeskys generates.

    Checks that need no Coolify call come first, then authz, then the service is
    created (or its compose file replaced), verified and started. A service this
    deployment created is deleted again when a step before the start fails. The
    student repository is never modified.
    """
    import base64
    from . import composegen
    dep_id = dep["id"]
    # An uploaded project: the same checks, read from the uploaded files instead of GitHub.
    source = _stage_upload(conn, app_config, dep, project) if _col(project, "source_type", "") == "upload" else None
    _refuse_vulnerable_lab(app_config, dep, project, source)
    if source is None:
        project = _autodetect(conn, app_config, dep, project)
    plan = contexts = None
    python = None                       # Python version for a Python preset (None: the default)
    auto = _NO_AUTO                     # automatic settings for a framework preset (_auto_settings)
    if project["framework"] == "compose":
        plan, contexts = _compose_plan(conn, app_config, dep, project, source)
    elif project["framework"] == "docker" and source is not None:
        from . import uploads
        text = uploads.read_source_file(app_config, project, dep, "Dockerfile")
        if text is None:
            raise CoolifyError("The uploaded project has no Dockerfile at its top level. Add one, or choose "
                               "a framework in Project → Settings, then upload again.")
        problems = buildpolicy.dockerfile_problems(text)
        if problems:
            raise CoolifyError("This Dockerfile cannot be built on Codeskys: " + "; ".join(problems) + ".")
        _log(conn, dep_id, "Dockerfile checked: no host networking, insecure mode or devices requested.",
             stage="provisioning")
        project = _adopt_exposed_port(conn, dep_id, project, text)
        _log_dockerfile_start(conn, dep_id, project, text)
    elif project["framework"] == "docker":
        # The repository's own Dockerfile (framework projects get one generated by Codeskys,
        # which composegen.assert_safe_service checks line by line).
        root = (project["root_dir"] or "").strip("/")
        try:
            text = buildpolicy.check_dockerfile(project["repo_url"], dep["commit_sha"],
                                                f"{root}/Dockerfile" if root else "Dockerfile")
        except buildpolicy.PolicyError as exc:
            raise CoolifyError(str(exc)) from None
        _log(conn, dep_id, "Dockerfile checked: no host networking, insecure mode or devices requested.",
             stage="provisioning")
        project = _adopt_exposed_port(conn, dep_id, project, text)
        _log_dockerfile_start(conn, dep_id, project, text)
    else:
        from . import dockerfiles
        try:
            build = dockerfiles.settings(project)                # fail before Coolify is asked anything
        except dockerfiles.DockerfileError as exc:
            raise CoolifyError(str(exc)) from None
        # The preset's commands must fit the repository at this commit (a missing app.py would
        # otherwise only show up as a crash after a full build).
        files = None
        if source is not None:
            from . import uploads
            project = _adapt_entry(conn, dep_id, project, source["files"],
                                   lambda p: uploads.read_source_file(app_config, project, dep, p))
            python = _python_for(conn, dep_id, project, source["files"],
                                 lambda p: uploads.read_source_file(app_config, project, dep, p))
            auto = _auto_settings(conn, dep, project, source["files"],
                                  lambda p: uploads.read_source_file(app_config, project, dep, p),
                                  managed_db=app_config.get("MANAGED_DATABASES", False))
            _refuse_unrunnable_preset(project, source["files"],
                                      lambda p: uploads.read_source_file(app_config, project, dep, p))
            build = dockerfiles.settings(_with_auto(project, auto))
            # Paths are relative to the build context (the root directory is already applied).
            problem = buildpolicy.entrypoint_problem(
                {"root_dir": ""}, build | {"label": FRAMEWORKS[project["framework"]]["name"]}, source["files"])
            if problem:
                raise CoolifyError(problem.replace("This repository", "The uploaded project", 1)
                                   .replace("the top level of the repository", "the top level of the upload"))
        elif app_config.get("GIT_LOOKUPS", True):
            files = buildpolicy.repository_files(project["repo_url"], dep["commit_sha"])
            root = (project["root_dir"] or "").strip("/")
            if files is not None:
                rel = {f[len(root) + 1:] if root else f for f in files if not root or f.startswith(root + "/")}
                read = (lambda p: buildpolicy.fetch_file(project["repo_url"], dep["commit_sha"],
                                                         f"{root}/{p}" if root else p))
                project = _adapt_entry(conn, dep_id, project, rel, read)
                python = _python_for(conn, dep_id, project, rel, read)
                auto = _auto_settings(conn, dep, project, rel, read, root=root,
                                      managed_db=app_config.get("MANAGED_DATABASES", False))
                _refuse_unrunnable_preset(project, rel, read)
                build = dockerfiles.settings(_with_auto(project, auto))
            problem = buildpolicy.entrypoint_problem(
                _with_auto(project, auto), build | {"label": FRAMEWORKS[project["framework"]]["name"]}, files)
            if problem:
                from . import projectscan
                root = (project["root_dir"] or "").strip("/")
                rel = {f[len(root) + 1:] if root else f for f in files if not root or f.startswith(root + "/")}
                if FRAMEWORKS[project["framework"]]["static"] and projectscan.choose(rel, lambda _p: None) is None:
                    problem = projectscan.refusal(rel)      # nothing runnable at all: say so plainly
                raise CoolifyError(problem)
            if files is None and build["static"] and not build["install"] and not build["build"]:
                # The file list needs the GitHub API (hourly limit); the home page is one raw read.
                out = (build.get("output") or "").strip("/")
                page = "/".join(p for p in (root, out, "index.html") if p)
                try:
                    missing = buildpolicy.fetch_file(project["repo_url"], dep["commit_sha"], page) is None
                except buildpolicy.PolicyError:
                    missing = False
                if missing:
                    raise CoolifyError(f"This repository has no {page}, so there is no home page to show. If it is "
                                       "an app (Python, Node, ...), choose its framework in Project → Settings.")
            if files is None:
                _log(conn, dep_id, "Could not list the repository files to check the start command; "
                                   "building anyway.", "warn", "provisioning")
        _warn_machine_paths(conn, app_config, dep, project, source, files)
        _log(conn, dep_id, f"Building with the Codeskys {FRAMEWORKS[project['framework']]['name']} "
                           "Dockerfile (isolated build, unprivileged container).", stage="provisioning")
    # A credential only when the shared runtime gateway holds it: the app never does.
    gateway = runtime_secrets.gateway_enabled(app_config)
    authorize_deployment(conn, app_config, dep, project, with_credential=gateway)   # raises AuthorizationRefused
    dep = conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()
    dep_ref = _col(dep, "authz_deployment_id", "") if gateway else ""
    keys = [r["key"] for r in conn.execute(
        "SELECT key FROM env_vars WHERE project_id = ? AND (',' || targets || ',') LIKE ?",
        (project["id"], f"%,{dep['target']},%"))]
    try:
        if plan is not None:
            doc = composegen.generate_multi(
                slug=project["slug"], deployment=int(dep["id"]), plan=plan, contexts=contexts, env_keys=keys,
                memory=project["limits_memory"] or "512M", cpus=project["limits_cpus"] or "0.5",
                runtime_url=app_config["RUNTIME_GATEWAY_URL"] if dep_ref else "")
        else:
            options = dict(auto["options"])
            databases = options.pop("databases", None)
            options.pop("missing_database", None)
            options.pop("output_mismatch", None)
            doc = composegen.for_service(_with_auto(project, auto), dep, env_keys=keys,
                                         runtime_url=app_config["RUNTIME_GATEWAY_URL"] if dep_ref else "",
                                         app_context=source["url"] if source else "",
                                         python=python, host=urlsplit(domain).hostname or "", **options)
            if databases:
                from . import manageddb
                doc = composegen.with_databases(doc, slug=project["slug"], deployment=int(dep["id"]),
                                                databases=manageddb.data_services(databases),
                                                app_env=manageddb.app_env(databases))
    except composegen.ComposeError as exc:
        raise CoolifyError(f"Could not prepare the deployment: {exc}.") from None
    from . import volumes as project_volumes
    attached = project_volumes.active_for(conn, project["id"]) if app_config.get("VOLUMES_ENABLED") else []
    if attached:
        try:
            doc = composegen.with_volumes(doc, volumes=[(project_volumes.volume_name(project["slug"], v["name"]), v["mount_path"])
                                                        for v in attached])
        except composegen.ComposeError as exc:
            raise CoolifyError(f"Could not attach the project's volumes: {exc}.") from None
        _log(conn, dep_id, "Persistent volumes: " + ", ".join(f"{v['name']} at {v['mount_path']}" for v in attached)
             + " (data kept across deployments).", stage="provisioning")
        s = dict(s, multi=True)
    if auto["overrides"].get("start_command"):
        s = dict(s, start_command=auto["overrides"]["start_command"])     # what really runs, for failure messages
    for hint in ("missing_database", "output_mismatch"):
        if auto["options"].get(hint):
            s = dict(s, **{hint: auto["options"][hint]})
    if plan is None and auto["options"].get("databases"):
        from . import manageddb
        needed = manageddb.credentials(auto["options"]["databases"])
        made = _managed_credentials(conn, app_config, project, needed)
        _log(conn, dep_id, "Databases for this deployment: " + ", ".join(
            f"{manageddb.SPECS[d]['name']} ({manageddb.SPECS[d]['image']})" for d in auto["options"]["databases"])
             + "; private credentials " + (f"generated ({made} new)" if made else "kept from the running database")
             + ". The app starts once they are ready.", stage="provisioning")
        s = dict(s, multi=True)
    skipped = sorted({k for k in keys if composegen.coolify_reserved(k)})
    if skipped:
        _log(conn, dep_id, "Not passed to the app (names reserved by Codeskys): " + ", ".join(skipped),
             "warn", "provisioning")
    raw = base64.b64encode(composegen.render(doc).encode("utf-8")).decode("ascii")
    _log(conn, dep_id, "Prepared the app as an isolated service (its own network, shared only with "
                       "the proxy; no route to Codeskys internals).", stage="provisioning")
    # The port tells Traefik which container port to use; the Host rule has no port.
    fields = {"description": owner_marker(project), "docker_compose_raw": raw, "connect_to_docker_network": False,
              "urls": [{"name": "app", "url": f"{domain}:{composegen.service_port(doc)}"}]}
    app_uuid, created = project["provider_ref"], False
    if app_uuid:
        verify_coolify_owner(api, app_uuid, project)             # never change a service that is not ours
        api.update_service(app_uuid, fields)
    else:
        body = {"project_uuid": s["project_uuid"], "server_uuid": s["server_uuid"],
                "environment_name": s["environment_name"], "name": project["slug"], "instant_deploy": False,
                **fields}
        if s.get("destination_uuid"):
            body["destination_uuid"] = s["destination_uuid"]
        app_uuid, created = api.create_service(body), True
        conn.execute("UPDATE projects SET provider_ref = ?, coolify_app_name = ?, provider = 'coolify' WHERE id = ?",
                     (app_uuid, project["slug"], project["id"]))
        conn.commit()
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()
        _log(conn, dep_id, f"App service {app_uuid} created.", stage="provisioning")
    try:
        box = Secrets(app_config["ENCRYPTION_KEY"])
        values = []
        for e in conn.execute("SELECT key, value, value_cipher, is_secret, targets FROM env_vars "
                              "WHERE project_id = ?", (project["id"],)).fetchall():
            if dep["target"] not in e["targets"].split(",") or composegen.coolify_reserved(e["key"]):
                continue
            v = box.decrypt(e["value_cipher"]) if e["is_secret"] and e["value_cipher"] else (e["value"] or "")
            # Literal: Coolify must not expand ${...} in a student's value.
            values.append({"key": e["key"], "value": v, "is_literal": True})
        # Generated database settings; a student's own variable of the same name always wins.
        values += managed_values(conn, app_config, project, skip={v["key"] for v in values})
        digest = ""
        if dep_ref:
            token, digest = runtime_secrets.new_workload_token()
            values.append({"key": "CODESKYS_RUNTIME_TOKEN", "value": token, "is_literal": True})
            del token
        api.bulk_envs(app_uuid, values)
        # A linked app gets a new workload token on every deploy, so its restart must really be
        # seen: no fingerprint, no fast-restart allowance (see _poll_coolify).
        _set(conn, dep_id, source_fingerprint="" if dep_ref else source_fingerprint(doc, values))
        if dep_ref:
            try:
                runtime_secrets.bind(app_config, dep_ref, app_uuid, int(project["github_repo_id"]), digest)
            except runtime_secrets.SinkError as exc:
                _log(conn, dep_id, f"Could not prepare protected Codeskys services ({exc}).", "error",
                     "provisioning")
                raise CoolifyError("Codeskys could not prepare this deployment. Try again; if it keeps "
                                   "failing, contact support.") from None
        was_running = _app_running(str(verify_coolify_app(api, app_uuid, project, doc).get("status") or ""))
        beat()
        if _cancel_requested(conn, dep_id):
            raise Cancelled()
    except (CoolifyError, Cancelled):
        if created:
            _remove_unstarted_service(conn, api, dep_id, project)
        raise
    _set(conn, dep_id, stage="building")
    api.run_app(app_uuid)
    _set(conn, dep_id, provider_ref=app_uuid)
    _log(conn, dep_id, "Building and starting the app. Build output is not reported for this kind of "
                       "deployment; the app's own output is shown if it fails to start.", stage="building")
    return _poll_coolify(conn, api, dep, project, app_uuid, public_url or domain, beat, s,
                         previous_running=was_running)


def _compose_plan(conn, app_config, dep, project, source):
    """(plan, {service: build context}) for a Docker Compose project, after every check that
    needs no Coolify call: the compose rules (multiservice) and each service's Dockerfile."""
    from . import composegen, multiservice, uploads
    dep_id, root = dep["id"], (project["root_dir"] or "").strip("/")
    under = (lambda p: f"{root}/{p}" if root else p)
    try:
        if source is not None:
            files = source["files"]
            read = (lambda p: uploads.read_source_file(app_config, project, dep, p))
        else:
            files = buildpolicy.repository_files(project["repo_url"], dep["commit_sha"]) \
                if app_config.get("GIT_LOOKUPS", True) else None
            if files is not None:
                files = {f[len(root) + 1:] if root else f for f in files if not root or f.startswith(root + "/")}
            read = (lambda p: buildpolicy.fetch_file(project["repo_url"], dep["commit_sha"], under(p)))
        name = multiservice.find_compose({f for f in files if "/" not in f}) if files is not None else None
        text = None
        for candidate in ([name] if name else [] if files is not None else multiservice.COMPOSE_NAMES):
            text = read(candidate)
            if text:
                break
        if not text:
            raise CoolifyError("This project is set to Docker Compose, but there is no docker-compose.yml (or "
                               "compose.yaml) at its top level. Add one, or choose another framework in Project → "
                               "Settings.")
        plan = multiservice.plan(multiservice.parse(text), files)
        for s in plan["services"]:
            if s["kind"] != "build":
                continue
            dockerfile = read(s["path"])
            if dockerfile is None:
                raise CoolifyError(f"The service {s['name']} is built from {s['path']}, which is not in the project.")
            problems = buildpolicy.dockerfile_problems(dockerfile)
            if problems:
                raise CoolifyError(f"The Dockerfile of {s['name']} ({s['path']}) cannot be built on Codeskys: "
                                   + "; ".join(problems) + ".")
            if s.get("source_mount"):
                inline = composegen.source_mount_dockerfile(dockerfile, s["source_mount"])
                if inline is None:
                    plan["warnings"].append(f"{s['name']}: the mount . -> {s['source_mount']} is not used (its "
                                            "Dockerfile is too large to extend; copy the files in the Dockerfile)")
                else:
                    s["dockerfile_inline"] = inline
                    own = plan["public"] if s["name"] == "app" else s["name"]
                    plan["warnings"].insert(0, f"{own} mounts its folder at {s['source_mount']}; Codeskys cannot "
                                            "mount server folders, so the files are copied into its image there")
    except multiservice.ComposePlanError as exc:
        raise CoolifyError(str(exc)) from None
    except buildpolicy.PolicyError as exc:
        raise CoolifyError(str(exc)) from None
    have = {r["key"] for r in conn.execute(
        "SELECT key FROM env_vars WHERE project_id = ? AND (',' || targets || ',') LIKE ?",
        (project["id"], f"%,{dep['target']},%"))}
    # The databases Codeskys runs for this project get their names, users and passwords from Codeskys
    # unless the student set them; values the student set are never replaced.
    needed = {k: role for k, role in plan["db_credentials"].items() if k not in have}
    if needed:
        made = _managed_credentials(conn, app_config, project, needed)
        _log(conn, dep_id, "Codeskys prepared private database settings for this deployment: " + ", ".join(sorted(needed))
             + (f" ({made} new)" if made else " (kept from the running database)")
             + ". They are not shown anywhere; set your own in Project → Settings → Environment variables to replace "
               "them on the next fresh start.", stage="provisioning")
    missing = [k for k in plan["required_db_env"] if k not in have and k not in plan["db_credentials"]]
    if missing:
        # A database setting Codeskys cannot safely choose (not a name, user or password): ask the student.
        raise CoolifyError(
            "The database settings in the docker-compose file use these environment variables without a default: "
            + ", ".join(missing[:20]) + ". Codeskys cannot choose them safely; add them in Project → Settings → "
              "Environment variables, then deploy again.")
    unset = [k for k in plan["required_env"] if k not in have and k not in plan["db_credentials"]]
    if unset:
        _log(conn, dep_id, "Note: the docker-compose file uses " + ", ".join(unset[:20]) + " without a default and the "
                           "project does not set them, so they are empty (as with docker compose). Set them in "
                           "Project → Settings → Environment variables if the app needs them.", "warn", "provisioning")
    contexts, staged = {}, {}
    for s in plan["services"]:
        if s["kind"] != "build":
            continue
        if source is None:
            contexts[s["name"]] = composegen.build_context(project["repo_url"], dep["commit_sha"], under(s["context"]))
        elif not s["context"]:
            contexts[s["name"]] = source["url"]
        else:
            if s["context"] not in staged:
                try:
                    staged[s["context"]] = uploads.stage_subcontext(app_config, project, dep, s["context"],
                                                                    len(staged) + 1)
                except uploads.UploadError as exc:
                    raise CoolifyError(str(exc)) from None
            contexts[s["name"]] = staged[s["context"]]
    parts = []
    for s in plan["services"]:
        what = s["image"] if s["kind"] == "data" else f"built from {s['path']}"
        public = f", public on port {plan['port']}" if s["name"] == "app" else ""
        parts.append(f"{s['name']} ({what}{public})")
    _log(conn, dep_id, f"Docker Compose project with {len(parts)} services: " + "; ".join(parts) + ".",
         stage="provisioning")
    for note in plan["warnings"][:10]:
        _log(conn, dep_id, f"Note: {note}.", "warn", "provisioning")
    _log(conn, dep_id, "Every Dockerfile checked: no host networking, insecure mode or devices requested.",
         stage="provisioning")
    return plan, contexts


def _adapt_entry(conn, dep_id, project, files, read):
    """A preset project with no start command of its own runs the file that really holds the app
    (streamlit_app.py, main.py, ...). The command is saved, so Project → Settings shows it and the
    student can change it. Returns the fresh project row."""
    from . import projectscan
    if projectscan.own_settings(project)["start_command"]:
        return project
    try:
        start = projectscan.entry_start(project["framework"], files, read)
    except buildpolicy.PolicyError:
        return project
    if not start:
        return project
    conn.execute("UPDATE projects SET start_command = ? WHERE id = ?", (start, project["id"]))
    conn.commit()
    _log(conn, dep_id, f"Start command set to \"{start}\": the app is not where the preset expects it. "
                       "Change it in Project → Settings.", stage="provisioning")
    return conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()


def _python_for(conn, dep_id, project, files, read) -> str | None:
    """The Python version a Python preset builds with (logged with the reason); None otherwise."""
    from . import dockerfiles, projectscan
    if project["framework"] not in dockerfiles.PYTHON_FRAMEWORKS:
        return None
    try:
        version, why = projectscan.python_version(files, read)
    except buildpolicy.PolicyError:
        return None
    _log(conn, dep_id, f"Python {version}: {why}.", stage="provisioning")
    return version


_NO_AUTO = {"overrides": {}, "options": {}}


def _refuse_unrunnable_preset(project, files, read):
    """Fail before the build when the project's own configuration cannot produce what the preset runs
    (a SvelteKit app built for Vercel has no Node.js server), with what to change. Nothing is guessed:
    the student's repository decides, and is never changed."""
    from . import projectscan
    if project["framework"] != "svelte" or projectscan.own_settings(project)["start_command"]:
        return
    try:
        problem = projectscan.svelte_problem(files, read)
    except buildpolicy.PolicyError:
        return
    if problem:
        raise CoolifyError(problem)


def _with_auto(project, auto):
    """The project row with the automatic command settings applied (the row itself when there are none)."""
    return dict(project) | auto["overrides"] if auto["overrides"] else project


def _memo(read):
    """``read`` that fetches each file once (the scans below read the same files several times)."""
    seen = {}

    def once(path):
        if path not in seen:
            seen[path] = read(path)
        return seen[path]
    return once


def _auto_settings(conn, dep, project, files, read, root: str = "", managed_db: bool = False) -> dict:
    """{"overrides", "options"} that let a framework project build without manual settings: missing
    Python packages, a database built at build time, Maven/Gradle and the JDK, Composer, Laravel
    assets, and (``root`` of a GitHub project) a whole-repository build when the code reads folders
    next to its root directory. Each one is logged; nothing is saved to the project."""
    from . import dockerfiles, projectscan
    keys = [r["key"] for r in conn.execute(
        "SELECT key FROM env_vars WHERE project_id = ? AND (',' || targets || ',') LIKE ?",
        (project["id"], f"%,{dep['target']},%"))]
    read = _memo(read)
    try:
        overrides, options, notes = projectscan.auto_settings(project, files, read, env_keys=keys,
                                                              managed_db=managed_db)
        if root and project["framework"] in dockerfiles.WORKDIR_FRAMEWORKS and projectscan.reaches_outside(files, read):
            options["whole_repo"] = True
            notes.append((f"The code in {root}/ also reads folders next to it (for example ../data), so the whole "
                          f"repository is built and the app runs in {root}/.", "info"))
    except buildpolicy.PolicyError:
        return _NO_AUTO
    for message, level in notes:
        _log(conn, dep["id"], message, level, "provisioning")
    if overrides:
        shown = {"install_command": "Install command", "build_command": "Build command", "start_command": "Start command",
                 "output_dir": "Output directory", "node_version": "Node.js version"}
        _log(conn, dep["id"], "Automatic settings for this deployment: " + "; ".join(
            f"{shown[k]} \"{v}\"" for k, v in overrides.items()) + ". Set your own in Project → Settings "
            "to replace them.", stage="provisioning")
    return {"overrides": overrides, "options": options}


def _adopt_exposed_port(conn, dep_id, project, dockerfile: str):
    """A Dockerfile project still on the preset's default port listens where its Dockerfile
    EXPOSEs (a port the student set themselves is never changed). Returns the fresh project row."""
    default = FRAMEWORKS["docker"]["port"]
    port = buildpolicy.exposed_port(dockerfile)
    if port is None or port == default or (project["port"] and int(project["port"]) != default):
        return project
    conn.execute("UPDATE projects SET port = ? WHERE id = ?", (port, project["id"]))
    conn.commit()
    _log(conn, dep_id, f"The Dockerfile exposes port {port}, so the app is reached on port {port} (change it in "
                       "Project → Settings).", stage="provisioning")
    return conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()


def _log_dockerfile_start(conn, dep_id, project, dockerfile: str):
    """What the app container will run and where visitors are sent, before the build: a Dockerfile
    that starts a script (not a web server) shows up here instead of only as a failed health check."""
    own = (project["start_command"] or "").strip()
    start = own or buildpolicy.start_instruction(dockerfile)
    if start:
        _log(conn, dep_id, f"Start command: {start} (from {'Project → Settings' if own else 'the Dockerfile'}).",
             stage="provisioning")
    if buildpolicy.exposed_port(dockerfile) is None:
        _log(conn, dep_id, f"The Dockerfile declares no port (no EXPOSE line), so visitors are sent to port "
                           f"{project['port']}. The start command must run a web server that keeps running and "
                           f"listens on port {project['port']} on all network interfaces; if it uses another port, "
                           "set the Port in Project → Settings.", "warn", "provisioning")


def _autodetect(conn, app_config, dep, project):
    """A GitHub project whose preset does not fit the repository at this commit ("Dockerfile" without a
    Dockerfile, "Docker Compose" without a compose file, "Static HTML" without a page) is built as what
    the repository really is, possibly from a folder. The change is saved (Project → Settings shows it)
    and logged. A preset that fits is never changed. Returns the fresh project row."""
    from . import multiservice, projectscan
    fw = project["framework"]
    if not app_config.get("GIT_LOOKUPS", True):
        return project
    if fw not in ("docker", "compose", "static", "docs"):
        return _autodetect_preset(conn, dep, project)
    if fw == "static" and (project["install_command"] or project["build_command"]):
        return project                                      # the student's own build makes the page
    root = (project["root_dir"] or "").strip("/")
    every = buildpolicy.repository_files(project["repo_url"], dep["commit_sha"])
    if every is None:
        return project                                      # unknown contents: the preset's own checks decide
    files = {f[len(root) + 1:] if root else f for f in every if not root or f.startswith(root + "/")}
    top = projectscan.top_level(files)
    where = f"the {root}/ folder" if root else "the top level of the repository"
    missing = {"docker": None if "Dockerfile" in top else f"there is no Dockerfile in {where}",
               "compose": None if multiservice.find_compose(top) else f"there is no docker-compose file in {where}",
               "static": None if projectscan._has_site(files) else f"there is no index.html in {where}",
               "docs": "the repository has an app in a folder"}[fw]
    if missing is None:
        return project
    try:
        detected, sub = projectscan.detect(
            files, lambda p: buildpolicy.fetch_file(project["repo_url"], dep["commit_sha"], f"{root}/{p}" if root else p))
    except buildpolicy.PolicyError:
        return project
    if detected is None or (detected == fw and not sub) or (fw == "docs" and not sub):
        return project                                      # a docs preview stays one unless an app is in a folder
    new_root = "/".join(p for p in (root, sub) if p)
    conn.execute("UPDATE projects SET framework = ?, root_dir = ?, port = ?, install_command = '', build_command = '', "
                 "output_dir = '', start_command = '' WHERE id = ?",
                 (detected, new_root, FRAMEWORKS[detected]["port"], project["id"]))
    conn.commit()
    _log(conn, dep["id"], f"The project was set to {FRAMEWORKS[fw]['name']}, but {missing}. Codeskys detected a "
                          f"{FRAMEWORKS[detected]['name']} project" + (f" in {new_root}/" if sub else "")
         + " and builds it that way (saved in Project → Settings; change it there if this is wrong).",
         "warn", "provisioning")
    return conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()


def _autodetect_preset(conn, dep, project):
    """A framework preset (Streamlit, Flask, Next.js, ...) whose files are not where it looks, with no
    command the student set: the repository is scanned and the app found there (often in a folder,
    e.g. project/05_Starter/app.py) is built instead. A preset that fits, or that the start command
    adaptation (_adapt_entry) or the automatic settings can make fit, is never changed."""
    from . import dockerfiles, projectscan
    fw = project["framework"]
    own = projectscan.own_settings(project)
    if fw not in FRAMEWORKS or any(own[k] for k in ("install_command", "build_command", "start_command")):
        return project
    root = (project["root_dir"] or "").strip("/")
    every = buildpolicy.repository_files(project["repo_url"], dep["commit_sha"])
    if every is None:
        return project
    files = {f[len(root) + 1:] if root else f for f in every if not root or f.startswith(root + "/")}
    read = _memo(lambda p: buildpolicy.fetch_file(project["repo_url"], dep["commit_sha"], f"{root}/{p}" if root else p))
    try:
        if projectscan.entry_start(fw, files, read, keep_preset=False) and fw != "django":
            return project                                  # the app is here, in another file
        overrides, _options, _notes = projectscan.auto_settings(project, files, read)
        fitted = dict(project) | overrides
        problem = buildpolicy.entrypoint_problem(
            fitted, dockerfiles.settings(fitted) | {"label": FRAMEWORKS[fw]["name"]}, every)
        if not problem:
            return project
        detected, sub = projectscan.detect(files, read)
    except (buildpolicy.PolicyError, dockerfiles.DockerfileError):
        return project
    if detected in (None, "docs") or (detected == fw and not sub):
        return project                                      # nothing better found: the preflight explains
    new_root = "/".join(p for p in (root, sub) if p)
    port = project["port"] if detected == fw and project["port"] else FRAMEWORKS[detected]["port"]
    conn.execute("UPDATE projects SET framework = ?, root_dir = ?, port = ?, install_command = '', build_command = '', "
                 "output_dir = '', start_command = '' WHERE id = ?", (detected, new_root, port, project["id"]))
    conn.commit()
    where = f"the {root}/ folder" if root else "the top level of the repository"
    _log(conn, dep["id"], f"The project was set to {FRAMEWORKS[fw]['name']}, but its files are not in {where}. "
                          f"Codeskys found a {FRAMEWORKS[detected]['name']} app"
         + (f" in {new_root}/" if sub else "") + " and builds that (saved in Project → Settings; change it there "
           "if this is wrong).", "warn", "provisioning")
    return conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()


def _refuse_vulnerable_lab(app_config, dep, project, source):
    """Intentionally vulnerable training apps (Juice Shop, DVWA, ...) never go on the internet,
    whatever their Dockerfile says: their own code is the vulnerability."""
    from . import multiservice, projectscan, uploads
    if source is not None:
        problem = projectscan.unsafe_reason(source["files"],
                                            lambda p: uploads.read_source_file(app_config, project, dep, p))
        if problem:
            raise CoolifyError(problem)
    else:
        repo = urlsplit(project["repo_url"] or "").path.strip("/").removesuffix(".git")
        if multiservice.VULNERABLE.search(repo):
            raise CoolifyError(str(multiservice.lab_refusal(f"The repository {repo[:100]}", " is ")))
        if not app_config.get("GIT_LOOKUPS", True):
            return
        # The same check the repository review and uploads make (local E2E 2026-11-18: a repository whose
        # compose file asks for privileged mode was built from its Dockerfile instead of being refused).
        root = (project["root_dir"] or "").strip("/")
        try:
            every = buildpolicy.repository_files(project["repo_url"], dep["commit_sha"])
            if every is None:
                return
            files = {f[len(root) + 1:] if root else f for f in every if not root or f.startswith(root + "/")}
            problem = projectscan.unsafe_reason(files, lambda p: buildpolicy.fetch_file(
                project["repo_url"], dep["commit_sha"], f"{root}/{p}" if root else p))
        except buildpolicy.PolicyError:
            return
        if problem:
            raise CoolifyError(problem)


def _warn_machine_paths(conn, app_config, dep, project, source, repo_files):
    """A warning (never a refusal) when the code opens a file by a path on the student's computer.
    ``repo_files`` is the repository listing the preflight already read (None: not known)."""
    from . import projectscan, uploads
    root = (project["root_dir"] or "").strip("/")
    try:
        if source is not None:
            files, read = source["files"], (lambda p: uploads.read_source_file(app_config, project, dep, p))
        elif repo_files is not None:
            files = {f[len(root) + 1:] if root else f for f in repo_files if not root or f.startswith(root + "/")}
            read = (lambda p: buildpolicy.fetch_file(project["repo_url"], dep["commit_sha"], f"{root}/{p}" if root else p))
        else:
            return
        found = projectscan.machine_paths(files, read)
    except buildpolicy.PolicyError:
        return
    for name, path in found[:3]:
        _log(conn, dep["id"], f"Warning: {name} opens {path}, a path on your own computer that does not exist in "
                              "the deployed app. Use a path relative to the project (for example "
                              "Path(__file__).parent / \"model.pt\").", "warn", "provisioning")


_ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_LOWER = "abcdefghijklmnopqrstuvwxyz0123456789"


def _managed_credentials(conn, app_config, project, needed: dict) -> int:
    """Keep (or create) the generated value of each ``{variable: role}``; returns how many are new.
    Letters and digits only, so they are safe in connection URLs, shells and config files."""
    box = Secrets(app_config["ENCRYPTION_KEY"])
    have = {r["key"] for r in conn.execute("SELECT key FROM managed_credentials WHERE project_id = ?", (project["id"],))}
    made = 0
    for key, role in sorted(needed.items()):
        if key in have:
            continue
        value = ("".join(secrets.choice(_ALNUM) for _ in range(32)) if role == "password" else
                 ("u" if role == "user" else "db") + "_" + "".join(secrets.choice(_LOWER) for _ in range(10)))
        conn.execute("INSERT INTO managed_credentials (project_id, key, value_cipher, created_at) VALUES (?,?,?,?)",
                     (project["id"], key, box.encrypt(value), utcnow()))
        made += 1
    conn.commit()
    return made


def managed_values(conn, app_config, project, skip=()) -> list:
    """The generated database settings as deployment-engine variables (decrypted only here)."""
    box = Secrets(app_config["ENCRYPTION_KEY"])
    return [{"key": r["key"], "value": box.decrypt(r["value_cipher"]), "is_literal": True}
            for r in conn.execute("SELECT key, value_cipher FROM managed_credentials WHERE project_id = ? ORDER BY key",
                                  (project["id"],)) if r["key"] not in skip]


def _stage_upload(conn, app_config, dep, project) -> dict:
    """Unpack an uploaded project and pack it as the build context the build server fetches."""
    from . import uploads
    _set(conn, dep["id"], stage="cloning")
    log = (lambda msg, level="info": _log(conn, dep["id"], msg, level, "cloning"))
    try:
        source = uploads.stage_build_source(app_config, project, dep, log)
    except uploads.UploadError as exc:
        raise CoolifyError(str(exc)) from None
    log(f"Prepared {source['count']:,} uploaded files ({uploads.human_size(source['bytes'])} compressed) "
        "for an isolated build.")
    _set(conn, dep["id"], stage="provisioning")
    return source


def _remove_unstarted_service(conn, api, dep_id, project):
    """Rollback: delete the service this deployment created before anything was started.
    If that fails the service stays attached to the project and the next deploy reuses it."""
    uuid = project["provider_ref"]
    try:
        verify_coolify_owner(api, uuid, project)
        api.delete_app(uuid)
    except CoolifyError as exc:
        _log(conn, dep_id, f"The new app service {uuid} could not be removed ({exc}); the next deploy "
                           "reuses it.", "warn", "provisioning")
        return
    conn.execute("UPDATE projects SET provider_ref = NULL, coolify_app_name = '' WHERE id = ?", (project["id"],))
    conn.commit()
    _log(conn, dep_id, f"The new app service {uuid} was removed again.", "warn", "provisioning")


POLL_SECONDS = 3            # between Coolify status reads (tests shorten it)
POLL_ERROR_LIMIT = 20       # consecutive failed reads (~1 minute) before giving up
START_GRACE = 90            # seconds Coolify's queue may take to begin a start
BUILD_TIMEOUT = 60 * 45


def source_fingerprint(doc: dict, values) -> str:
    """sha256 over the compose document and each variable's name + sha256(value): equal only when the
    app would run exactly the same thing. The per-deployment bookkeeping label is left out. No value
    is stored or logged."""
    import copy
    from . import composegen
    same = copy.deepcopy(doc)
    for svc in (same.get("services") or {}).values():
        (svc.get("labels") or {}).pop("codeskys.deployment", None)
    h = hashlib.sha256(composegen.render(same).encode("utf-8"))
    for item in sorted(values, key=lambda v: v["key"]):
        h.update(b"\0" + item["key"].encode() + b"=" + hashlib.sha256(str(item["value"]).encode()).digest())
    return h.hexdigest()


def _same_as_serving(conn, project, dep_id) -> bool:
    """True when this deployment would run exactly what the project already serves."""
    row = conn.execute(
        "SELECT d.commit_sha, d.source_fingerprint FROM projects p JOIN deployments d ON d.id = p.current_deployment_id "
        "WHERE p.id = ? AND d.status = 'ready'", (project["id"],)).fetchone()
    mine = conn.execute("SELECT commit_sha, source_fingerprint FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    return bool(row and mine and mine["source_fingerprint"] and row["commit_sha"] == mine["commit_sha"]
                and row["source_fingerprint"] == mine["source_fingerprint"])


def _poll_coolify(conn, api, dep, project, remote, domain, beat, settings=None, resumed=False,
                  previous_running=False):
    """Wait for Coolify's build/start (status "starting:…") to end, then check readiness.

    Coolify returns no deployment id for a service, so the only progress signal is the
    status. When the previous version was running before the start, "running" means
    nothing until Coolify has shown "starting" (the redeploy may still be queued).
    """
    dep_id = dep["id"]
    errors, seen_starting = 0, False
    begun = time.time()
    streamed = 0                        # build output lines already copied (local Docker backend only)
    while time.time() < begun + BUILD_TIMEOUT:
        if _cancel_requested(conn, dep_id):
            _cancel_coolify_build(conn, api, dep_id, project, beat)
            raise Cancelled()
        if hasattr(api, "build_lines"):
            for line in api.build_lines(remote, streamed):
                streamed += 1
                if line.strip():
                    _log(conn, dep_id, redact(line)[:2000], stage="building")
            failure = api.build_failure(remote)
            if failure:
                from . import diagnosis
                for advice in diagnosis.explain(failure, project["port"]):
                    _log(conn, dep_id, f"Diagnosis: {advice}", "warn", "building")
                last = failure.strip().splitlines()[-1][:300]
                note = _restore_previous(conn, api, dep_id, project)
                _finish(conn, dep, project, "failed", error=f"The build failed: {last}{note}")
                return
        try:
            status = str(api.get_app(remote).get("status") or "").lower()
        except CoolifyError as exc:
            # A short Coolify outage must not fail a build that is still running there.
            errors += 1
            if errors >= POLL_ERROR_LIMIT:
                raise CoolifyError(f"Lost contact with the deployment engine while building: {exc}") from None
            if errors == 1:
                _log(conn, dep_id, f"The deployment engine did not answer ({exc}); retrying.", "warn", "building")
            beat()
            time.sleep(POLL_SECONDS)
            continue
        errors = 0
        if status.startswith("starting"):
            seen_starting = True
        elif seen_starting or resumed:
            break
        elif previous_running:
            if time.time() - begun >= START_GRACE:
                if _same_as_serving(conn, project, dep_id):
                    # Same commit, same compose file, same variables as the running version: Coolify
                    # restarts it in seconds, often between two status updates, so "starting" is never
                    # seen. Nothing different can be passed off as this build; the readiness check decides.
                    _log(conn, dep_id, "The app restarted without reporting a start; it runs exactly the same "
                                       "commit and settings as the running version, so the app itself is checked now.",
                         stage="deploying")
                    break
                _finish(conn, dep, project, "failed",
                        error=f"The new version did not start within {START_GRACE} seconds; the "
                              "previous version is still running. Try again in a few minutes.")
                return
        elif _app_running(status) or time.time() - begun >= START_GRACE:
            break
        beat()
        time.sleep(POLL_SECONDS)
    else:
        _stop_unready_app(conn, api, dep_id, project)
        _finish(conn, dep, project, "failed", error="Timed out after 45 minutes waiting for the build.")
        return
    # The build finishing is not the app working: verify before "ready",
    # so the 24-hour window only starts once the URL actually serves the app.
    checks = dict(settings or {})
    problem = verify_app_ready(conn, api, dep, project, domain, beat, checks)
    if problem:
        _stop_unready_app(conn, api, dep_id, project)
        _finish(conn, dep, project, "failed", error=problem)
        _auto_retry(conn, dep, project, checks.get("app_output", ""))
        return
    if hasattr(api, "mark_healthy"):
        api.mark_healthy(remote, dep_id)          # an immutable version that may be restored later
    _log(conn, dep_id, f"Deployment ready → {domain}", "success", "ready")
    _finish(conn, dep, project, "ready", url=domain)


def _cancel_coolify_build(conn, api, dep_id, project, beat):
    """Stop the service (Coolify has no cancel for a service start), retrying a few
    times, then keep it stopped with a durable job."""
    if hasattr(api, "cancel_build"):
        api.cancel_build(project["provider_ref"])
    for attempt in range(3):
        try:
            api.stop_app(project["provider_ref"])
            break
        except CoolifyError as exc:
            if attempt == 2:
                _log(conn, dep_id, f"The deployment engine could not stop the build: {exc}", "warn", "cancelled")
            else:
                beat()
                time.sleep(POLL_SECONDS)
    conn.execute("UPDATE projects SET app_state = 'stopped' WHERE id = ?", (project["id"],))
    conn.commit()
    schedule_quiesce(conn, project["id"], project["provider_ref"], dep_id)


# ---------------------------------------------------------------- readiness

# Traefik's answer for a hostname it has no route for. A student app answering
# 404 at "/" is fine (it is running); this exact body means nothing is behind the URL.
_NO_ROUTE = "404 page not found"


def probe_app(url: str, probe_base: str = "", timeout: float = 5.0) -> tuple:
    """(ok, detail) for one HTTP request to the app.

    With ``probe_base`` (e.g. ``http://coolify-proxy:80``) the request goes there
    with the app's Host header, inside the server; otherwise to ``url`` itself.
    Redirects are not followed: a 3xx means the app answered.
    """
    parts = urlsplit(url)
    target, headers = url, {"User-Agent": "Codeskys-readiness/1"}
    if probe_base:
        target = probe_base.rstrip("/") + (parts.path or "/")
        headers["Host"] = parts.hostname or ""
    try:
        r = requests.get(target, headers=headers, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        return False, f"no answer ({exc.__class__.__name__})"
    if r.status_code == 404 and (r.text or "").strip() == _NO_ROUTE:
        return False, "the proxy has no route to the app yet"
    if r.status_code >= 500:
        return False, f"HTTP {r.status_code}"
    return True, f"HTTP {r.status_code}"


def _app_running(status: str) -> bool:
    status = (status or "").lower()
    return status.startswith("running") and "unhealthy" not in status


def verify_app_ready(conn, api, dep, project, url, beat, settings) -> str:
    """"" once the application is running and its URL answers, else why not.

    Two consecutive passing checks are required, so a container that starts and
    then crash-loops is not reported as live.
    """
    dep_id = dep["id"]
    if not url:
        return ("The build finished, but no public address is configured for this app. "
                "An administrator must set the wildcard base domain.")
    _set(conn, dep_id, stage="deploying")
    _log(conn, dep_id, f"Build finished. Checking that the app is running and answers at {url} …",
         stage="deploying")
    timeout = int(settings.get("ready_timeout") or 180)
    deadline = time.time() + timeout
    passes, last = 0, "the application did not report as running"
    container, probed, unread = "", False, False      # the app container's own status; URL checked; status unknown
    ever_up = False                                   # any sign that a container ran (not only "exited")
    while True:
        if _cancel_requested(conn, dep_id):
            _stop_unready_app(conn, api, dep_id, project)
            raise Cancelled()
        try:
            answer = api.get_app(project["provider_ref"])
            state, container, unread = str(answer.get("status") or ""), _container_status(answer) or container, False
            ever_up = ever_up or any(s and not s.lower().startswith("exited") for s in (state, container))
        except CoolifyError as exc:
            state, last, unread = "", f"could not read the application status ({exc})", True
        # Several containers: a finished one-off service (migrations, seeding) makes Coolify report
        # "degraded"; the URL check below decides whether the app itself works.
        if _app_running(state) or ((project["framework"] == "compose" or settings.get("multi"))
                                   and state.lower().startswith("degraded")):
            ok, detail = probe_app(url, settings.get("probe_url", ""))
            if ok and detail == "HTTP 400" and project["framework"] == "django":
                # Django's answer to a Host it does not allow: the page would show "Bad Request (400)".
                ok, detail = False, "HTTP 400, Django refused the address (it is not in ALLOWED_HOSTS)"
            probed = True
            if ok:
                passes += 1
                if passes >= 2:
                    _log(conn, dep_id, f"Health check passed ({detail}).", "success", "deploying")
                    return ""
            else:
                passes, last = 0, f"the URL check failed: {detail}"
        else:
            passes = 0
            if state:
                last = f"the application is {state}"
        if time.time() >= deadline:
            break
        beat()
        time.sleep(POLL_SECONDS)
    shown = _copy_app_logs(conn, api, dep_id, project)
    settings["app_output"] = shown
    port = project["port"]
    start = settings.get("start_command") or _start_command(project) or _dockerfile_start(project, dep)
    command = f"the start command ({start})" if start else "the start command (from the Dockerfile)"
    # Coolify's container status can lag; it counts only while the service itself is not running.
    stopped = container.lower().startswith(("exited", "restarting", "dead")) and not _app_running(state)
    built = "finished"
    if unread:
        # Codeskys could not see the app: a platform problem, not something the student can fix.
        stage, action = ("Container startup: unknown (the deployment engine did not answer)",
                         "Deploy again in a few minutes; if it keeps happening, contact support.")
    elif stopped and not ever_up and project["framework"] != "compose":
        # Coolify reports no build result: a failed build and a container that never ran both look like this.
        built = "not confirmed"
        stage, action = ("Container startup: failed (the deployment engine never reported the app container running; it stayed "
                         f"{container})",
                         "Either the build failed or the app ended at once. Check that every requirement installs "
                         "(an old pinned version may have no package for the Python or Node.js version used), and "
                         f"that {command} starts a web server that listens on port {port} on all network interfaces.")
    elif stopped and project["framework"] != "compose":
        stage, action = (f"Container startup: failed (the app container is {container}: it stopped by itself)",
                         f"A web app must keep running. Check that {command} starts a web server rather than a "
                         f"script that finishes, and that it listens on port {port} on all network interfaces.")
    elif probed and "ALLOWED_HOSTS" in last:
        stage, action = ("Container startup: running. Health check: failed (Django refused the address)",
                         "Codeskys sets DJANGO_ALLOWED_HOSTS and ALLOWED_HOSTS to this address; if settings.py "
                         "reads the list from another variable, add that variable in Project → Settings "
                         "with this app's address.")
    elif probed:
        check = last.removeprefix("the URL check failed: ")
        stage, action = (f"Container startup: running. Health check: failed ({check})",
                         f"Check that {command} listens on port {port} on all network interfaces, "
                         "not only on localhost, or set the Port in Project → Settings.")
    else:
        stage, action = (f"Container startup: not confirmed ({last})",
                         f"Check that {command} works in the repository and listens on port {port} on all "
                         "network interfaces.")
    if settings.get("missing_database") and (stopped or probed):
        # The scan found a database server the project does not configure: the most likely cause.
        action = (f"The app needs {settings['missing_database']}, which is not set up for this project, so it most "
                  "likely stopped when it tried to connect. Set the connection settings in Project → Settings → "
                  "Environment variables (for example from a hosted database), or add a docker-compose.yml with "
                  "the database service. " + action)
    if settings.get("output_mismatch") and stopped and not ever_up:
        mine, out = settings["output_mismatch"]
        action = (f"The build script writes the site to {out}/, but the Output directory is {mine}/, so the build most "
                  f"likely stopped. Set the Output directory to {out} in Project → Settings (or clear it). " + action)
    _log(conn, dep_id, f"Build: {built}. {stage}.", "error", "deploying")
    _log(conn, dep_id, f"Recommended action: {action}", "warn", "deploying")
    hint = ("The log above has its output." if shown else
            "The app's own output is not available to Codeskys for this deployment.")
    opening = "The build finished, but the app" if built == "finished" else "The app"
    return (f"{opening} did not become available within {timeout} seconds "
            f"({last}). {stage}. {action} {hint}")


def _dockerfile_start(project, dep) -> str:
    """What a GitHub project's own Dockerfile starts, for the failure message ("" when unknown)."""
    if project["framework"] != "docker" or _col(project, "source_type", "") == "upload":
        return ""
    root = (project["root_dir"] or "").strip("/")
    try:
        return buildpolicy.start_instruction(buildpolicy.fetch_dockerfile(
            project["repo_url"], dep["commit_sha"], f"{root}/Dockerfile" if root else "Dockerfile"))
    except buildpolicy.PolicyError:
        return ""


def _container_status(answer) -> str:
    """The ``app`` container's own status in a GET service answer ("exited", "running:healthy"), or ""."""
    for item in (answer.get("applications") or []) if isinstance(answer, dict) else []:
        if isinstance(item, dict) and item.get("name") == "app":
            return str(item.get("status") or "")
    return ""


def _start_command(project) -> str:
    if project["framework"] == "docker":
        return (project["start_command"] or "").strip()
    from . import dockerfiles
    try:
        return dockerfiles.settings(project)["start"]
    except dockerfiles.DockerfileError:
        return ""


def _copy_app_logs(conn, api, dep_id, project, lines=40) -> str:
    """The app's own output, so a crash at start-up is visible in the build log. Returns what was
    copied ("" when the deployment engine shows none)."""
    try:
        data = api.app_logs(project["provider_ref"], lines=lines)
    except CoolifyError:
        return ""
    text = data.get("logs") if isinstance(data, dict) else data
    if isinstance(text, str) and text.strip():
        from . import diagnosis
        _log(conn, dep_id, "Application output (last lines):", "warn", "deploying")
        for line in text.strip().splitlines()[-lines:]:
            _log(conn, dep_id, line, "error", "deploying")
        for advice in diagnosis.explain(text, project["port"]):
            _log(conn, dep_id, f"Diagnosis: {advice}", "warn", "deploying")
        return text
    return ""


AUTO_RETRY = "auto-retry"       # deployments.trigger of the one automatic second attempt


def _auto_retry(conn, dep, project, output: str):
    """After a failed start, apply the one fix the app's own output proves safe (the port it really
    listens on, or a Python package Codeskys knows the pip name of), save it to Project → Settings and
    deploy the same commit once more. The failed deployment stays failed; an automatic retry is never
    retried again."""
    from . import diagnosis, dockerfiles, plans, projectscan
    fw = project["framework"]
    if (not output or dep["trigger"] == AUTO_RETRY or _col(project, "source_type", "") == "upload"
            or fw == "compose" or FRAMEWORKS.get(fw, {}).get("static", True)):
        return
    python = fw in dockerfiles.PYTHON_FRAMEWORKS
    fix = diagnosis.safe_fix(output, project["port"], python=python)
    if fix is None or (fix[0] == "package" and projectscan.own_settings(project)["install_command"]):
        return
    try:
        plans.ensure_can_deploy(conn, project)
    except plans.PlanBlocked as exc:
        _log(conn, dep["id"], f"Not deploying again automatically: {exc.message}", "warn", "failed")
        return
    if fix[0] == "port":
        change, field, value = f"the app listens on port {fix[1]}, so the Port is now {fix[1]}", "port", fix[1]
    else:
        install = dockerfiles.settings({"framework": fw})["install"]
        value = f"{install} && pip install {fix[1]}" if install else f"pip install {fix[1]}"
        change, field = f"the app needs {fix[1]}, so the Install command is now \"{value}\"", "install_command"
    conn.execute(f"UPDATE projects SET {field} = ?, updated_at = ? WHERE id = ?", (value, utcnow(), project["id"]))
    number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 AS n FROM deployments WHERE project_id = ?",
                          (project["id"],)).fetchone()["n"]
    cur = conn.execute(
        "INSERT INTO deployments (project_id, number, status, stage, target, branch, commit_sha, commit_message, "
        "trigger, triggered_by, provider, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (project["id"], number, "queued", "queued", dep["target"], dep["branch"], dep["commit_sha"],
         dep["commit_message"] or "", AUTO_RETRY, dep["triggered_by"], dep["provider"], utcnow()))
    conn.commit()
    _log(conn, dep["id"], f"Automatic fix: {change} (Project → Settings). Deploying again once as #{number}.",
         "warn", "failed")
    _log(conn, cur.lastrowid, f"Deployment #{number} queued: automatic retry of #{dep['number']} after a safe fix "
                              f"({change}).", "info", "queued")
    enqueue_deploy(conn, cur.lastrowid)


def _restore_previous(conn, api, dep_id, project) -> str:
    """Local Docker backend: start the last healthy version again from its own image. Returns a note
    for the failure message ("" when there is nothing to restore or the backend cannot)."""
    if not hasattr(api, "restore_previous") or not project["provider_ref"]:
        return ""
    from .localdocker import LocalDockerError
    try:
        release = api.restore_previous(project["provider_ref"], dep_id)
    except (LocalDockerError, CoolifyError) as exc:
        _log(conn, dep_id, f"The previous version could not be started again: {exc}", "warn", "deploying")
        return ""
    if release is None:
        return ""
    _log(conn, dep_id, f"The last healthy version (deployment {release['deployment']}, image {release['image']}) "
                       "is running again.", "warn", "deploying")
    conn.execute("UPDATE projects SET app_state = 'running' WHERE id = ?", (project["id"],))
    conn.commit()
    return " The previous version is still live."


def _stop_unready_app(conn, api, dep_id, project):
    """A build that did not go live must not stay running (crash loops, half-started apps)."""
    if _restore_previous(conn, api, dep_id, project):
        return
    try:
        api.stop_app(project["provider_ref"])
        _log(conn, dep_id, "The application was stopped.", "warn", "deploying")
    except CoolifyError as exc:
        _log(conn, dep_id, f"The deployment engine could not stop the application: {exc}", "warn", "deploying")
    if project["current_deployment_id"] and project["current_deployment_id"] != dep_id:
        # Coolify replaced the previous containers with this build, so that version is gone too.
        _log(conn, dep_id, "The previously published version is no longer running. "
                           "Fix the problem and deploy again.", "warn", "deploying")
    conn.execute("UPDATE projects SET app_state = 'stopped' WHERE id = ?", (project["id"],))
    conn.commit()


# Handlers in other modules register on import; a stand-alone worker only imports this module.
from . import outhooks as _outhooks  # noqa: E402,F401
