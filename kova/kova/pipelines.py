"""CI/CD pipelines defined by ``codeskys.yml`` (see docs/PIPELINES.md).

The website parses, validates, schedules and records pipelines; every command runs on the host's
**pipeline runner** (``infra/pipelines/runner.py``) in a throwaway container — never in this process.
Without ``KOVA_PIPELINES_RUNNER_URL`` the feature reports itself as unavailable.

* Triggers: Git push (branch filters), pull requests (GitHub), manual, cron schedule. With an ``on.push``
  section the push runs the pipeline instead of deploying directly; deployment then happens in a job
  with ``deploy: true``.
* Jobs: stage (build / test / scan / deploy / custom), image from the operator's allow-list, commands,
  ``needs`` (a DAG; independent jobs run in parallel up to the project's limit), per-job timeout,
  retries, ``allow_failure``, branch filters, artifacts (kept ``PIPELINE_ARTIFACT_DAYS``), dependency
  cache per project, variables, encrypted secrets (masked in logs), approval gates (production deploys
  need a project admin), cancellation and re-run of failed jobs.
* Results: logs and history, owner notification on failure, ``pipeline.succeeded`` / ``pipeline.failed``
  events (outgoing webhooks, functions), and the commit status on GitHub / GitLab when the project has a
  linked Git account.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import secrets
import tarfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml
from flask import Blueprint, current_app, jsonify, request, send_file

from .auth import current_user, login_required
from .db import audit, get_db, utcnow
from .jobs import enqueue, handler

bp = Blueprint("pipelines", __name__, url_prefix="/api")

STAGES = ("build", "test", "scan", "deploy", "custom")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
SECRET_KEY = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
MAX_JOBS = 20
MAX_COMMANDS = 50
DEFAULT_IMAGES = ("node:20-alpine", "node:22-alpine", "python:3.12-slim", "python:3.12-alpine", "golang:1.23-alpine",
                  "rust:1-slim", "ruby:3.3-alpine", "php:8.3-cli-alpine", "eclipse-temurin:21-jdk",
                  "mcr.microsoft.com/dotnet/sdk:8.0", "alpine:3.20")
FINAL = ("success", "failed", "cancelled", "skipped")


class PipelineError(ValueError):
    pass


def _cfg_images(cfg):
    extra = [x.strip() for x in str(cfg.get("PIPELINE_IMAGES") or "").split(",") if x.strip()]
    return tuple(extra) or DEFAULT_IMAGES


def _branch_ok(patterns, branch) -> bool:
    if not patterns:
        return True
    return any(re.fullmatch(re.escape(p).replace(r"\*", ".*"), branch or "") for p in patterns)


def _list(v, what):
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise PipelineError(f"{what} must be a list of strings")
    return v


def parse(text: str, cfg) -> dict:
    """Validate ``codeskys.yml``. Returns the normalised config or raises PipelineError (all problems)."""
    try:
        raw = yaml.safe_load(text or "")
    except yaml.YAMLError as exc:
        raise PipelineError(f"YAML: {str(exc).splitlines()[0]}") from None
    if not isinstance(raw, dict):
        raise PipelineError("codeskys.yml must be a mapping with version, on and jobs")
    problems = []
    if raw.get("version") != 1:
        problems.append("version: 1 is required")
    on = raw.get("on", raw.get(True)) or {}          # YAML 1.1 reads a bare `on` key as the boolean True
    if not isinstance(on, dict):
        problems.append("on must be a mapping")
        on = {}
    trig = {"manual": on.get("manual", True) is not False, "push": None, "pull_request": None, "schedule": None}
    for key in ("push", "pull_request"):
        if key in on:
            val = on[key] if isinstance(on[key], dict) else {}
            try:
                trig[key] = {"branches": _list(val.get("branches"), f"on.{key}.branches")}
            except PipelineError as exc:
                problems.append(str(exc))
    if on.get("schedule"):
        from .functions import cron_matches
        try:
            cron_matches(str(on["schedule"]), datetime.now(timezone.utc))
            trig["schedule"] = str(on["schedule"])
        except Exception:  # noqa: BLE001
            problems.append("on.schedule must be a 5-field cron expression")
    variables = raw.get("variables") or {}
    if not isinstance(variables, dict) or not all(SECRET_KEY.match(str(k)) for k in variables):
        problems.append("variables must map UPPER_CASE names to values")
        variables = {}
    defaults = raw.get("defaults") or {}
    images = _cfg_images(cfg)
    jobs_in = raw.get("jobs")
    if not isinstance(jobs_in, dict) or not jobs_in:
        problems.append("jobs must define at least one job")
        jobs_in = {}
    if len(jobs_in) > MAX_JOBS:
        problems.append(f"at most {MAX_JOBS} jobs")
    jobs = {}
    for name, j in jobs_in.items():
        name = str(name)
        if not NAME.match(name):
            problems.append(f"job name '{name}': use lower-case letters, digits, - and _")
            continue
        if not isinstance(j, dict):
            problems.append(f"{name}: must be a mapping")
            continue
        stage = j.get("stage", "custom")
        deploy = bool(j.get("deploy"))
        try:
            run = _list(j.get("run"), f"{name}.run")
            needs = _list(j.get("needs"), f"{name}.needs")
            artifacts = _list(j.get("artifacts"), f"{name}.artifacts")
            branches = _list(j.get("branches"), f"{name}.branches")
            secrets_ = _list(j.get("secrets"), f"{name}.secrets")
        except PipelineError as exc:
            problems.append(str(exc))
            continue
        image = str(j.get("image") or defaults.get("image") or images[0])
        if stage not in STAGES:
            problems.append(f"{name}: stage must be one of {', '.join(STAGES)}")
        if deploy and run:
            problems.append(f"{name}: a deploy job deploys the project; it has no run commands")
        if not deploy and not run:
            problems.append(f"{name}: give run commands (or deploy: true)")
        if len(run) > MAX_COMMANDS or any(len(c) > 2000 for c in run):
            problems.append(f"{name}: at most {MAX_COMMANDS} commands of 2000 characters")
        if not deploy and image not in images:
            problems.append(f"{name}: image '{image}' is not available on this server (allowed: {', '.join(images)})")
        if any(a.startswith("/") or ".." in a.split("/") for a in artifacts):
            problems.append(f"{name}: artifacts are paths inside the workspace")
        env_name = j.get("environment")
        if env_name not in (None, "preview", "production"):
            problems.append(f"{name}: environment must be preview or production")
        try:
            timeout = int(j.get("timeout", defaults.get("timeout", 600)))
            retries = int(j.get("retries", 0))
            memory = int(j.get("memory_mb", defaults.get("memory_mb", 1024)))
        except (TypeError, ValueError):
            problems.append(f"{name}: timeout, retries and memory_mb are numbers")
            continue
        if not 10 <= timeout <= 3600 or not 0 <= retries <= 3 or not 128 <= memory <= 4096:
            problems.append(f"{name}: timeout 10–3600 s, retries 0–3, memory_mb 128–4096")
        bad = [s for s in secrets_ if not SECRET_KEY.match(s)]
        if bad:
            problems.append(f"{name}: secret names are UPPER_CASE: {', '.join(bad)}")
        jobs[name] = {"stage": stage, "image": image, "run": run, "needs": needs, "timeout": timeout, "retries": retries,
                      "memory_mb": memory, "artifacts": artifacts, "branches": branches, "secrets": secrets_,
                      "deploy": deploy, "environment": env_name or ("production" if deploy else None),
                      "approval": bool(j.get("approval")), "allow_failure": bool(j.get("allow_failure")),
                      "network": j.get("network", True) is not False}
    for name, j in jobs.items():
        for n in j["needs"]:
            if n not in jobs:
                problems.append(f"{name}: needs unknown job '{n}'")
    seen, path = set(), set()

    def visit(n):
        if n in path:
            raise PipelineError(f"jobs have a cycle through '{n}'")
        if n in seen or n not in jobs:
            return
        path.add(n)
        for m in jobs[n]["needs"]:
            visit(m)
        path.discard(n)
        seen.add(n)
    try:
        for n in jobs:
            visit(n)
    except PipelineError as exc:
        problems.append(str(exc))
    if problems:
        raise PipelineError("; ".join(problems))
    return {"version": 1, "on": trig, "variables": {str(k): str(v) for k, v in variables.items()},
            "cache": raw.get("cache", True) is not False, "jobs": jobs}


# ---------------------------------------------------------------- storage helpers

def config_for(conn, project_id):
    row = conn.execute("SELECT yaml FROM pipeline_configs WHERE project_id = ?", (project_id,)).fetchone()
    return row["yaml"] if row else None


def _crypto(cfg):
    from .crypto import Secrets
    return Secrets(cfg["ENCRYPTION_KEY"])


def _secrets(conn, cfg, project_id) -> dict:
    out = {}
    for r in conn.execute("SELECT key, value_enc FROM pipeline_secrets WHERE project_id = ?", (project_id,)):
        out[r["key"]] = _crypto(cfg).decrypt(r["value_enc"])
    return out


def runner_available(cfg) -> bool:
    return bool(cfg.get("PIPELINES_RUNNER_URL") and cfg.get("PIPELINES_RUNNER_TOKEN"))


def _runner(cfg, path, body, timeout):
    r = requests.post(cfg["PIPELINES_RUNNER_URL"].rstrip("/") + path, json=body, timeout=timeout,
                      headers={"Authorization": "Bearer " + cfg["PIPELINES_RUNNER_TOKEN"]})
    if r.status_code == 429:
        return None
    try:
        return r.json()
    except ValueError:
        return {"status": "error", "error": f"runner HTTP {r.status_code}"}


RUNNER = _runner


def _repack(data: bytes, strip_top: bool, kind: str) -> bytes:
    """A gzip tar of the source with no top-level folder and no links."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as dst:
        if kind == "zip":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    if info.is_dir():
                        continue
                    ti = tarfile.TarInfo(info.filename)
                    ti.size = info.file_size
                    dst.addfile(ti, z.open(info))
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as src:
                for m in src.getmembers():
                    if not m.isfile():
                        continue
                    name = m.name.split("/", 1)[1] if strip_top and "/" in m.name else m.name
                    if not name:
                        continue
                    m.name = name
                    dst.addfile(m, src.extractfile(m))
    return out.getvalue()


def fetch_source(conn, cfg, project, run) -> bytes:
    """The project's source at the run's commit as a gzip tar (no top-level folder)."""
    if project["source_type"] == "upload":
        from . import uploads
        dep = project["current_deployment_id"]
        folder = uploads.site_dir(cfg, project["id"], dep) if dep else None
        if folder and folder.is_dir():
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for p in sorted(folder.rglob("*")):
                    if p.is_file() and not p.is_symlink():
                        tar.add(p, arcname=str(p.relative_to(folder)).replace("\\", "/"))
            return buf.getvalue()
        raise PipelineError("Upload your files again: the uploaded source is no longer stored for pipelines.")
    full, sha = project["repo_full_name"], run["commit_sha"]
    if not full or not re.fullmatch(r"[0-9a-f]{7,40}", sha or ""):
        raise PipelineError("A pipeline needs a repository and an exact commit.")
    from .providers import token_for_project
    try:
        token = token_for_project(conn, project)
    except Exception:  # noqa: BLE001 - public repositories need no token
        token = None
    provider = project["git_provider"] or "github"
    if provider == "gitlab":
        url = f"https://gitlab.com/api/v4/projects/{requests.utils.quote(full, safe='')}/repository/archive.tar.gz?sha={sha}"
        headers = {"PRIVATE-TOKEN": token} if token else {}
    else:
        url = f"https://codeload.github.com/{full}/tar.gz/{sha}"
        headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = requests.get(url, headers=headers, timeout=120, stream=True)
    if r.status_code != 200:
        raise PipelineError(f"Could not download the repository at {sha[:7]} (HTTP {r.status_code}).")
    data = r.raw.read(200 * 1024 * 1024 + 1, decode_content=True)
    if len(data) > 200 * 1024 * 1024:
        raise PipelineError("The repository archive is larger than 200 MB.")
    return _repack(data, True, "tar")


SOURCE = fetch_source


def report_status(conn, cfg, project, run, state):
    """Commit status on GitHub / GitLab (best effort; needs a linked Git account)."""
    if not run["commit_sha"] or project["source_type"] != "git":
        return
    from .providers import token_for_project
    try:
        token = token_for_project(conn, project)
    except Exception:  # noqa: BLE001
        token = None
    if not token:
        return
    target = (cfg.get("PUBLIC_URL") or "") + f"/#/projects/{project['slug']}/pipelines/{run['id']}"
    try:
        if (project["git_provider"] or "github") == "gitlab":
            gl = {"pending": "pending", "running": "running", "success": "success", "failed": "failed", "cancelled": "canceled"}
            requests.post(f"https://gitlab.com/api/v4/projects/{requests.utils.quote(project['repo_full_name'], safe='')}"
                          f"/statuses/{run['commit_sha']}", headers={"PRIVATE-TOKEN": token}, timeout=10,
                          params={"state": gl.get(state, "failed"), "name": "codeskys/pipeline", "target_url": target})
        else:
            gh = {"pending": "pending", "running": "pending", "success": "success", "failed": "failure", "cancelled": "error"}
            requests.post(f"https://api.github.com/repos/{project['repo_full_name']}/statuses/{run['commit_sha']}",
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, timeout=10,
                          json={"state": gh.get(state, "failure"), "context": "codeskys/pipeline", "target_url": target,
                                "description": f"Codeskys pipeline #{run['number']} {state}"})
    except requests.RequestException:
        pass


STATUS = report_status


# ---------------------------------------------------------------- engine

def create_run(conn, cfg, project, *, trigger, branch, commit_sha="", user_id=None, pr_number=None, text=None):
    text = text if text is not None else config_for(conn, project["id"])
    if not text:
        raise PipelineError("This project has no codeskys.yml pipeline yet.")
    if not runner_available(cfg):
        raise PipelineError("Pipelines are not available on this server yet (no pipeline runner is configured).")
    conf = parse(text, cfg)
    number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM pipeline_runs WHERE project_id = ?",
                          (project["id"],)).fetchone()[0]
    cur = conn.execute("INSERT INTO pipeline_runs (project_id, number, trigger, branch, commit_sha, pr_number, status, "
                       "config_json, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (project["id"], number, trigger, branch or "", commit_sha or "", pr_number, "running",
                        json.dumps(conf), user_id, utcnow()))
    run_id = cur.lastrowid
    for name, j in conf["jobs"].items():
        skip = not _branch_ok(j["branches"], branch) or (j["deploy"] and trigger == "pull_request"
                                                       and j["environment"] == "production")
        conn.execute("INSERT INTO pipeline_jobs (run_id, name, stage, status, needs_json, spec_json, attempt) "
                     "VALUES (?,?,?,?,?,?,0)", (run_id, name, j["stage"], "skipped" if skip else "pending",
                                                json.dumps(j["needs"]), json.dumps(j)))
    conn.commit()
    run = conn.execute("SELECT * FROM pipeline_runs WHERE id = ?", (run_id,)).fetchone()
    STATUS(conn, cfg, project, run, "pending")
    schedule(conn, cfg, run_id)
    return run_id


def _notify(conn, project, title, body, run_id):
    from .engine import _notify as notify
    notify(conn, project["owner_id"], "pipeline", title, body, f"#/projects/{project['slug']}/pipelines/{run_id}")


def schedule(conn, cfg, run_id):
    run = conn.execute("SELECT * FROM pipeline_runs WHERE id = ?", (run_id,)).fetchone()
    if run is None or run["status"] in FINAL:
        return
    jobs = {j["name"]: j for j in conn.execute("SELECT * FROM pipeline_jobs WHERE run_id = ?", (run_id,))}
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (run["project_id"],)).fetchone()
    changed = True
    while changed:                       # skipped/failed needs cascade through the DAG
        changed = False
        for name, j in jobs.items():
            if j["status"] != "pending":
                continue
            needs = [jobs[n] for n in json.loads(j["needs_json"]) if n in jobs]
            spec = json.loads(j["spec_json"])
            blocked = [n for n in needs if n["status"] in ("failed", "cancelled", "skipped")
                       and not (n["status"] == "failed" and json.loads(n["spec_json"]).get("allow_failure"))]
            if blocked:
                conn.execute("UPDATE pipeline_jobs SET status = 'skipped' WHERE id = ?", (j["id"],))
                changed = True
            elif all(n["status"] == "success" or (n["status"] == "failed" and json.loads(n["spec_json"]).get("allow_failure"))
                     for n in needs):
                if spec["approval"] and not j["approved_by"]:
                    conn.execute("UPDATE pipeline_jobs SET status = 'waiting_approval' WHERE id = ?", (j["id"],))
                    _notify(conn, project, f"Pipeline #{run['number']} is waiting for approval",
                            f"Job '{name}' ({spec['environment'] or spec['stage']}) needs approval.", run_id)
                else:
                    conn.execute("UPDATE pipeline_jobs SET status = 'queued' WHERE id = ?", (j["id"],))
                    enqueue(conn, "pipeline-job", {"job_id": j["id"]}, dedupe_key=f"pl-job:{j['id']}:{j['attempt']}")
                changed = True
        conn.commit()
        jobs = {j["name"]: j for j in conn.execute("SELECT * FROM pipeline_jobs WHERE run_id = ?", (run_id,))}
    states = [j["status"] for j in jobs.values()]
    if any(s in ("pending", "queued", "running", "waiting_approval") for s in states):
        return
    failed = [j for j in jobs.values() if j["status"] in ("failed", "cancelled")
              and not (j["status"] == "failed" and json.loads(j["spec_json"]).get("allow_failure"))]
    final = "cancelled" if run["status"] == "cancelling" else "failed" if failed else "success"
    conn.execute("UPDATE pipeline_runs SET status = ?, finished_at = ? WHERE id = ?", (final, utcnow(), run_id))
    conn.commit()
    run = conn.execute("SELECT * FROM pipeline_runs WHERE id = ?", (run_id,)).fetchone()
    STATUS(conn, cfg, project, run, final)
    from .outhooks import emit
    emit(conn, project["id"], f"pipeline.{'succeeded' if final == 'success' else 'failed'}",
         {"project": {"slug": project["slug"], "name": project["name"]},
          "pipeline": {"id": run_id, "number": run["number"], "status": final, "branch": run["branch"],
                       "commit_sha": run["commit_sha"], "trigger": run["trigger"]}})
    if final == "failed":
        _notify(conn, project, f"Pipeline #{run['number']} failed",
                "Failed: " + ", ".join(j["name"] for j in failed), run_id)
    if runner_available(cfg):
        try:
            RUNNER(cfg, "/cleanup", {"run_key": f"p{project['id']}-r{run_id}"}, 30)
        except requests.RequestException:
            pass


def _deploy_from_job(conn, cfg, project, run, job):
    from . import engine, plans
    plans.ensure_can_deploy(conn, project)
    if project["source_type"] != "git":
        raise PipelineError("Deploy jobs need a Git project (uploaded projects deploy by uploading).")
    number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM deployments WHERE project_id = ?",
                          (project["id"],)).fetchone()[0]
    target = "production" if json.loads(job["spec_json"])["environment"] == "production" else "preview"
    cur = conn.execute("INSERT INTO deployments (project_id, number, status, stage, target, branch, commit_sha, "
                       "commit_message, trigger, triggered_by, provider, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (project["id"], number, "queued", "queued", target, run["branch"] or project["branch"],
                        run["commit_sha"], f"Pipeline #{run['number']} ({job['name']})", "pipeline", run["created_by"],
                        engine.active_provider(conn, cfg), utcnow()))
    conn.commit()
    engine.enqueue_deploy(conn, cur.lastrowid)
    return cur.lastrowid, number


@handler("pipeline-job")
def run_job(conn, cfg, payload, beat):
    job = conn.execute("SELECT * FROM pipeline_jobs WHERE id = ?", (payload.get("job_id"),)).fetchone()
    if job is None or job["status"] not in ("queued",):
        return
    run = conn.execute("SELECT * FROM pipeline_runs WHERE id = ?", (job["run_id"],)).fetchone()
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (run["project_id"],)).fetchone()
    if run["status"] in FINAL or run["status"] == "cancelling" or project is None:
        conn.execute("UPDATE pipeline_jobs SET status = 'cancelled' WHERE id = ?", (job["id"],))
        conn.commit()
        return schedule(conn, cfg, run["id"])
    limit = int(cfg.get("PIPELINE_PARALLEL", 2))
    busy = conn.execute("SELECT COUNT(*) FROM pipeline_jobs j JOIN pipeline_runs r ON r.id = j.run_id WHERE r.project_id = ? "
                        "AND j.status = 'running'", (project["id"],)).fetchone()[0]
    if busy >= limit:
        enqueue(conn, "pipeline-job", {"job_id": job["id"]}, delay=10,
                dedupe_key=f"pl-job:{job['id']}:{job['attempt']}:wait:{secrets.token_hex(4)}")
        return
    spec = json.loads(job["spec_json"])
    conf = json.loads(run["config_json"])
    conn.execute("UPDATE pipeline_jobs SET status = 'running', started_at = ? WHERE id = ?", (utcnow(), job["id"]))
    conn.commit()
    STATUS(conn, cfg, project, run, "running")
    status, log, code, artifacts, dep_id = "failed", "", None, None, None
    started = datetime.now(timezone.utc)
    try:
        if spec["deploy"]:
            dep_id, number = _deploy_from_job(conn, cfg, project, run, job)
            status, log = "success", f"Deployment #{number} queued ({spec['environment']}) for commit {run['commit_sha'][:7]}."
        else:
            secret_values = _secrets(conn, cfg, project["id"])
            missing = [s for s in spec["secrets"] if s not in secret_values]
            if missing:
                raise PipelineError("missing pipeline secrets: " + ", ".join(missing))
            env = {**conf["variables"], "CODESKYS_BRANCH": run["branch"], "CODESKYS_COMMIT": run["commit_sha"],
                   "CODESKYS_PIPELINE": str(run["number"]), **{s: secret_values[s] for s in spec["secrets"]}}
            body = {"run_key": f"p{project['id']}-r{run['id']}", "job_key": f"p{project['id']}-r{run['id']}-j{job['id']}-a{job['attempt']}",
                    "image": spec["image"], "commands": spec["run"], "env": env, "timeout": spec["timeout"],
                    "memory_mb": spec["memory_mb"], "cpus": float(cfg.get("PIPELINE_CPUS", 1.0)), "network": spec["network"],
                    "cache_key": f"p{project['id']}" if conf["cache"] else f"p{project['id']}-r{run['id']}",
                    "artifacts": spec["artifacts"], "mask": [secret_values[s] for s in spec["secrets"]]}
            if not run["workspace_ready"]:
                body["source_b64"] = base64.b64encode(SOURCE(conn, cfg, project, run)).decode()
            res = RUNNER(cfg, "/run", body, spec["timeout"] + 60)
            if res is None:                                     # runner busy: try again shortly
                conn.execute("UPDATE pipeline_jobs SET status = 'queued' WHERE id = ?", (job["id"],))
                conn.commit()
                enqueue(conn, "pipeline-job", {"job_id": job["id"]}, delay=15,
                        dedupe_key=f"pl-job:{job['id']}:{job['attempt']}:busy:{secrets.token_hex(4)}")
                return
            conn.execute("UPDATE pipeline_runs SET workspace_ready = 1 WHERE id = ?", (run["id"],))
            status = {"success": "success", "cancelled": "cancelled", "timeout": "failed"}.get(res.get("status"), "failed")
            log, code, artifacts = res.get("logs") or res.get("error") or "", res.get("exit_code"), res.get("artifacts_b64")
            if res.get("status") == "timeout":
                log += f"\n[codeskys] stopped after the {spec['timeout']} s timeout"
    except PipelineError as exc:
        log = f"[codeskys] {exc}"
    except requests.RequestException as exc:
        log = f"[codeskys] the pipeline runner could not be reached ({exc.__class__.__name__})"
    except Exception as exc:  # noqa: BLE001 - e.g. plan limits; recorded on the job
        log = f"[codeskys] {getattr(exc, 'message', None) or exc}"
    current = conn.execute("SELECT status FROM pipeline_jobs WHERE id = ?", (job["id"],)).fetchone()
    if current and current["status"] == "cancelled":
        status = "cancelled"
    retry = status == "failed" and job["attempt"] < spec["retries"]
    ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    conn.execute("UPDATE pipeline_jobs SET status = ?, exit_code = ?, log = ?, finished_at = ?, duration_ms = ?, "
                 "deployment_id = ?, attempt = attempt + ? WHERE id = ?",
                 ("queued" if retry else status, code, (job["log"] or "") + (f"\n--- attempt {job['attempt'] + 1} ---\n" if
                  job["attempt"] or retry else "") + log, utcnow(), ms, dep_id, 1 if retry else 0, job["id"]))
    conn.commit()
    if retry:
        enqueue(conn, "pipeline-job", {"job_id": job["id"]}, delay=int(cfg.get("PIPELINE_RETRY_DELAY", 5)),
                dedupe_key=f"pl-job:{job['id']}:{job['attempt'] + 1}")
        return
    if artifacts:
        _store_artifacts(conn, cfg, project["id"], job["id"], base64.b64decode(artifacts))
    schedule(conn, cfg, run["id"])


def _artifact_dir(cfg, project_id) -> Path:
    return Path(cfg["INSTANCE_DIR"]) / "pipeline-artifacts" / str(int(project_id))


def _store_artifacts(conn, cfg, project_id, job_id, data):
    d = _artifact_dir(cfg, project_id)
    d.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(16) + ".tar.gz"
    (d / name).write_bytes(data)
    days = int(cfg.get("PIPELINE_ARTIFACT_DAYS", 7))
    conn.execute("INSERT INTO pipeline_artifacts (job_id, project_id, size, sha256, stored_name, created_at, expires_at) "
                 "VALUES (?,?,?,?,?,?,?)", (job_id, project_id, len(data), hashlib.sha256(data).hexdigest(), name, utcnow(),
                                            (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")))
    conn.commit()


def sweep(conn, cfg, now=None) -> int:
    """Scheduled pipelines, run timeouts and artifact retention (worker sweep)."""
    n = 0
    now = now or datetime.now(timezone.utc)
    for a in conn.execute("SELECT * FROM pipeline_artifacts WHERE expires_at < ?", (utcnow(),)).fetchall():
        try:
            (_artifact_dir(cfg, a["project_id"]) / a["stored_name"]).unlink()
        except OSError:
            pass
        conn.execute("DELETE FROM pipeline_artifacts WHERE id = ?", (a["id"],))
        n += 1
    limit = (now - timedelta(seconds=int(cfg.get("PIPELINE_RUN_TIMEOUT", 7200)))).isoformat(timespec="seconds")
    for r in conn.execute("SELECT id FROM pipeline_runs WHERE status IN ('running','cancelling') AND created_at < ?", (limit,)).fetchall():
        conn.execute("UPDATE pipeline_jobs SET status = 'cancelled' WHERE run_id = ? AND status NOT IN ('success','failed','skipped')",
                     (r["id"],))
        conn.execute("UPDATE pipeline_runs SET status = 'failed', error = 'run timed out' WHERE id = ?", (r["id"],))
        n += 1
    conn.commit()
    if not runner_available(cfg):
        return n
    from .functions import cron_matches
    minute = now.replace(second=0, microsecond=0).isoformat(timespec="seconds")
    for c in conn.execute("SELECT c.project_id, c.yaml FROM pipeline_configs c JOIN projects p ON p.id = c.project_id "
                          "WHERE p.is_paused = 0").fetchall():
        try:
            conf = parse(c["yaml"], cfg)
        except PipelineError:
            continue
        expr = conf["on"]["schedule"]
        if not expr or not cron_matches(expr, now):
            continue
        from .db import get_setting, set_setting
        key = f"pipeline_schedule:{c['project_id']}"
        if get_setting(conn, key) == minute:              # this minute was already started
            continue
        set_setting(conn, key, minute)
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (c["project_id"],)).fetchone()
        sha = conn.execute("SELECT commit_sha FROM deployments WHERE id = ?", (project["current_deployment_id"],)).fetchone() \
            if project["current_deployment_id"] else None
        try:
            create_run(conn, cfg, project, trigger="schedule", branch=project["branch"], commit_sha=sha[0] if sha else "",
                       text=c["yaml"])
            n += 1
        except PipelineError:
            pass
    return n


def on_push(conn, cfg, project, branch, sha, provider) -> int | None:
    """Run the pipeline for a verified push when codeskys.yml asks for it. None = not handled here."""
    text = config_for(conn, project["id"])
    if not text or not runner_available(cfg):
        return None
    try:
        conf = parse(text, cfg)
    except PipelineError:
        return None
    if conf["on"]["push"] is None or not _branch_ok(conf["on"]["push"]["branches"], branch):
        return None
    return create_run(conn, cfg, project, trigger=f"{provider}-push", branch=branch, commit_sha=sha, text=text)


def on_pull_request(conn, cfg, project, base, head_branch, sha, number) -> int | None:
    text = config_for(conn, project["id"])
    if not text or not runner_available(cfg):
        return None
    try:
        conf = parse(text, cfg)
    except PipelineError:
        return None
    if conf["on"]["pull_request"] is None or not _branch_ok(conf["on"]["pull_request"]["branches"], base):
        return None
    return create_run(conn, cfg, project, trigger="pull_request", branch=head_branch, commit_sha=sha, pr_number=number,
                      text=text)


# ---------------------------------------------------------------- API

def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _err(msg, code=400):
    return jsonify(error=msg), code


def _run_public(conn, r, with_logs=False):
    jobs = conn.execute("SELECT * FROM pipeline_jobs WHERE run_id = ? ORDER BY id", (r["id"],)).fetchall()
    out = {k: r[k] for k in ("id", "number", "trigger", "branch", "commit_sha", "pr_number", "status", "error",
                             "created_at", "finished_at")}
    out["jobs"] = []
    for j in jobs:
        spec = json.loads(j["spec_json"])
        art = conn.execute("SELECT id, size, expires_at FROM pipeline_artifacts WHERE job_id = ?", (j["id"],)).fetchone()
        out["jobs"].append({"id": j["id"], "name": j["name"], "stage": j["stage"], "status": j["status"],
                            "needs": json.loads(j["needs_json"]), "attempt": j["attempt"], "exit_code": j["exit_code"],
                            "duration_ms": j["duration_ms"], "approval": spec["approval"], "environment": spec["environment"],
                            "deploy": spec["deploy"], "approved_by": j["approved_by"], "deployment_id": j["deployment_id"],
                            "artifact": dict(art) if art else None,
                            "log": (j["log"] or "") if with_logs else (j["log"] or "")[-2000:]})
    return out


@bp.get("/projects/<slug>/pipelines")
@login_required
def overview(slug):
    p = _project(slug)
    if p is None:
        return _err("Project not found.", 404)
    db, cfg = get_db(), current_app.config
    text = config_for(db, p["id"])
    problem = None
    if text:
        try:
            parse(text, cfg)
        except PipelineError as exc:
            problem = str(exc)
    runs = db.execute("SELECT * FROM pipeline_runs WHERE project_id = ? ORDER BY id DESC LIMIT 30", (p["id"],)).fetchall()
    return jsonify(available=runner_available(cfg), yaml=text or "", problem=problem, images=list(_cfg_images(cfg)),
                   secrets=[r["key"] for r in db.execute("SELECT key FROM pipeline_secrets WHERE project_id = ? ORDER BY key",
                                                          (p["id"],))],
                   runs=[_run_public(db, r) for r in runs])


@bp.post("/projects/<slug>/pipelines/validate")
@login_required
def validate(slug):
    if _project(slug, "viewer") is None:
        return _err("Project not found.", 404)
    try:
        conf = parse(str((request.get_json(silent=True) or {}).get("yaml") or ""), current_app.config)
    except PipelineError as exc:
        return jsonify(ok=False, error=str(exc))
    return jsonify(ok=True, config=conf)


@bp.put("/projects/<slug>/pipelines/config")
@login_required
def save_config(slug):
    p = _project(slug, "developer")
    if p is None:
        return _err("Project not found.", 404)
    text = str((request.get_json(silent=True) or {}).get("yaml") or "")
    db = get_db()
    if not text.strip():
        db.execute("DELETE FROM pipeline_configs WHERE project_id = ?", (p["id"],))
        db.commit()
        return jsonify(ok=True, removed=True)
    if len(text) > 64_000:
        return _err("codeskys.yml is limited to 64 KB.", 413)
    try:
        parse(text, current_app.config)
    except PipelineError as exc:
        return _err(str(exc), 422)
    db.execute("INSERT INTO pipeline_configs (project_id, yaml, updated_by, updated_at) VALUES (?,?,?,?) ON CONFLICT(project_id) "
               "DO UPDATE SET yaml = excluded.yaml, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
               (p["id"], text, current_user()["id"], utcnow()))
    db.commit()
    audit("pipeline.config_saved", actor_id=current_user()["id"], target=p["slug"], project_id=p["id"])
    return jsonify(ok=True)


@bp.post("/projects/<slug>/pipelines/runs")
@login_required
def start_run(slug):
    p = _project(slug, "developer")
    if p is None:
        return _err("Project not found.", 404)
    db, cfg = get_db(), current_app.config
    text = config_for(db, p["id"])
    try:
        conf = parse(text or "", cfg) if text else None
        if conf is not None and not conf["on"]["manual"]:
            return _err("This pipeline cannot be started by hand (on.manual: false).", 409)
        branch = str((request.get_json(silent=True) or {}).get("branch") or p["branch"] or "")
        sha = ""
        if p["source_type"] == "git":
            from .projects import token_for_project
            from . import engine
            if cfg.get("GIT_LOOKUPS", True):
                sha, _ = engine.resolve_commit(p, branch, token=token_for_project(db, p), exact=True)
            else:
                row = db.execute("SELECT commit_sha FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 1", (p["id"],)).fetchone()
                sha = row[0] if row else secrets.token_hex(20)
            if not sha:
                return _err(f"Branch '{branch}' was not found.", 404)
        run_id = create_run(db, cfg, p, trigger="manual", branch=branch, commit_sha=sha, user_id=current_user()["id"])
    except PipelineError as exc:
        return _err(str(exc), 409 if "not available" in str(exc) or "no codeskys.yml" in str(exc) else 422)
    audit("pipeline.started", actor_id=current_user()["id"], target=p["slug"], detail=f"run {run_id}", project_id=p["id"])
    return jsonify(run=_run_public(db, db.execute("SELECT * FROM pipeline_runs WHERE id = ?", (run_id,)).fetchone())), 201


def _run(p, run_id):
    return get_db().execute("SELECT * FROM pipeline_runs WHERE id = ? AND project_id = ?", (run_id, p["id"])).fetchone()


@bp.get("/projects/<slug>/pipelines/runs/<int:run_id>")
@login_required
def get_run(slug, run_id):
    p = _project(slug)
    r = _run(p, run_id) if p else None
    if r is None:
        return _err("Pipeline run not found.", 404)
    return jsonify(run=_run_public(get_db(), r, with_logs=True))


@bp.post("/projects/<slug>/pipelines/runs/<int:run_id>/cancel")
@login_required
def cancel_run(slug, run_id):
    p = _project(slug, "developer")
    r = _run(p, run_id) if p else None
    if r is None:
        return _err("Pipeline run not found.", 404)
    if r["status"] in FINAL:
        return _err("This run has already finished.", 409)
    db, cfg = get_db(), current_app.config
    running = db.execute("SELECT * FROM pipeline_jobs WHERE run_id = ? AND status = 'running'", (run_id,)).fetchall()
    db.execute("UPDATE pipeline_runs SET status = 'cancelling' WHERE id = ?", (run_id,))
    db.execute("UPDATE pipeline_jobs SET status = 'cancelled' WHERE run_id = ? AND status IN ('pending','queued','waiting_approval','running')",
               (run_id,))
    db.commit()
    for j in running:
        try:
            RUNNER(cfg, "/cancel", {"job_key": f"p{p['id']}-r{run_id}-j{j['id']}-a{j['attempt']}"}, 30)
        except requests.RequestException:
            pass
    schedule(db, cfg, run_id)
    audit("pipeline.cancelled", actor_id=current_user()["id"], target=p["slug"], detail=f"run {run_id}", project_id=p["id"])
    return jsonify(ok=True)


@bp.post("/projects/<slug>/pipelines/runs/<int:run_id>/retry")
@login_required
def retry_run(slug, run_id):
    p = _project(slug, "developer")
    r = _run(p, run_id) if p else None
    if r is None:
        return _err("Pipeline run not found.", 404)
    if r["status"] not in ("failed", "cancelled"):
        return _err("Only failed or cancelled runs can be re-run.", 409)
    db = get_db()
    db.execute("UPDATE pipeline_jobs SET status = 'pending', attempt = attempt + 1, approved_by = NULL WHERE run_id = ? "
               "AND status IN ('failed','cancelled','skipped')", (run_id,))
    db.execute("UPDATE pipeline_runs SET status = 'running', finished_at = NULL, error = NULL WHERE id = ?", (run_id,))
    db.commit()
    schedule(db, current_app.config, run_id)
    return jsonify(ok=True)


@bp.post("/projects/<slug>/pipelines/runs/<int:run_id>/jobs/<int:job_id>/approve")
@login_required
def approve(slug, job_id, run_id):
    from .teams import at_least, project_role
    p = _project(slug, "developer")
    r = _run(p, run_id) if p else None
    j = get_db().execute("SELECT * FROM pipeline_jobs WHERE id = ? AND run_id = ?", (job_id, run_id)).fetchone() if r else None
    if j is None:
        return _err("Job not found.", 404)
    if j["status"] != "waiting_approval":
        return _err("This job is not waiting for approval.", 409)
    spec = json.loads(j["spec_json"])
    role = project_role(get_db(), current_user(), p)
    if spec["environment"] == "production" and not at_least(role, "admin"):
        return _err("Production deployments need a project admin or the owner to approve.", 403)
    db = get_db()
    db.execute("UPDATE pipeline_jobs SET status = 'pending', approved_by = ?, approved_at = ? WHERE id = ?",
               (current_user()["id"], utcnow(), job_id))
    db.commit()
    schedule(db, current_app.config, run_id)
    audit("pipeline.approved", actor_id=current_user()["id"], target=f"{p['slug']} run {run_id} {j['name']}", project_id=p["id"])
    return jsonify(ok=True)


@bp.put("/projects/<slug>/pipelines/secrets")
@login_required
def set_secret(slug):
    p = _project(slug, "developer")
    if p is None:
        return _err("Project not found.", 404)
    d = request.get_json(silent=True) or {}
    key, value = str(d.get("key") or ""), str(d.get("value") or "")
    if not SECRET_KEY.match(key) or not value or len(value) > 8000:
        return _err("Secret names are UPPER_CASE; values 1–8000 characters.", 422)
    db = get_db()
    db.execute("INSERT INTO pipeline_secrets (project_id, key, value_enc, created_at) VALUES (?,?,?,?) ON CONFLICT(project_id, key) "
               "DO UPDATE SET value_enc = excluded.value_enc, created_at = excluded.created_at",
               (p["id"], key, _crypto(current_app.config).encrypt(value), utcnow()))
    db.commit()
    audit("pipeline.secret_set", actor_id=current_user()["id"], target=key, project_id=p["id"])
    return jsonify(ok=True)


@bp.delete("/projects/<slug>/pipelines/secrets/<key>")
@login_required
def delete_secret(slug, key):
    p = _project(slug, "developer")
    if p is None:
        return _err("Project not found.", 404)
    get_db().execute("DELETE FROM pipeline_secrets WHERE project_id = ? AND key = ?", (p["id"], key))
    get_db().commit()
    return jsonify(ok=True)


@bp.get("/projects/<slug>/pipelines/artifacts/<int:art_id>")
@login_required
def download_artifact(slug, art_id):
    p = _project(slug, "developer")
    a = get_db().execute("SELECT * FROM pipeline_artifacts WHERE id = ? AND project_id = ?", (art_id, p["id"])).fetchone() if p else None
    path = _artifact_dir(current_app.config, p["id"]) / a["stored_name"] if a else None
    if a is None or not path.is_file():
        return _err("Artifact not found (artifacts are kept for a limited time).", 404)
    return send_file(path, mimetype="application/gzip", as_attachment=True, download_name=f"artifacts-{art_id}.tar.gz")
