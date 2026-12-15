"""Local Docker backend: the deployment engine's Coolify contract on this machine's Docker.

``KOVA_LOCAL_DOCKER=1`` makes :func:`engine.client_for` return :class:`LocalDocker` instead of the
Coolify client, so a local deployment goes through exactly the same checks as production (build
policy, entry-point preflight, generated Dockerfiles, compose safety, readiness) and then really
builds and runs with ``docker compose`` on Docker Desktop.

What differs from Coolify, and why:

* each app is published on ``127.0.0.1:<LOCAL_DOCKER_PORT_BASE + project id>`` (loopback only,
  nothing is exposed to the network; one origin per app so websockets need no proxy);
* the build output is streamed into the deployment log (:meth:`LocalDocker.build_lines`);
* every deployment's app image keeps its own tag (``codeskys-local/<slug>:d<deployment>``), so a
  version that fails its health check is replaced by the last healthy one
  (:meth:`LocalDocker.restore_previous`) and older versions can be started again;
* an uploaded project's build context is the archive on disk, not a URL (BuildKit runs inside the
  Docker Desktop VM and cannot reach 127.0.0.1 on the host);
* before a build, the memory the app asks for is checked against what Docker has left.

Secrets: environment values are written only into ``<instance>/localdocker/<uuid>/compose.json``
(the instance directory is private and git-ignored) and never logged.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .engine import CoolifyError

_UUID = re.compile(r"^loc[0-9a-f]{16}$")
_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
_IMAGE_TAG = re.compile(r"^codeskys-local/[a-z0-9-]{1,50}:d[0-9]{1,12}$")
_UPLOAD_URL = re.compile(r"/internal/build-source/([0-9]{1,12})/([A-Za-z0-9_-]{43})(?:-([1-9][0-9]?))?\.tar\.gz$")
KEEP_IMAGES = 3                 # app images kept per project (the running one + two to go back to)
MEMORY_RESERVE_MB = 384         # left free inside the Docker VM for builds and the engine itself
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

_lock = threading.Lock()
_builds: dict = {}              # uuid -> {"proc", "lines", "done", "code", "release"}


class LocalDockerError(CoolifyError):
    """Shown to the user like any deployment engine error."""


def enabled(app_config) -> bool:
    return bool(app_config.get("LOCAL_DOCKER"))


def docker_binary() -> str:
    found = shutil.which("docker")
    if found:
        return found
    fallback = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/DockerDesktop/resources/bin/docker.exe"
    return str(fallback) if fallback.is_file() else "docker"


def _run(args, timeout=60, check=False) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run([docker_binary(), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, creationflags=flags)
    if check and proc.returncode != 0:
        raise LocalDockerError((proc.stderr or proc.stdout or "docker failed").strip()[-600:])
    return proc


def engine_info(timeout=8) -> dict:
    """{"ok", "version", "cpus", "memory_mb", "error"} for the local Docker engine."""
    try:
        p = _run(["info", "--format", "{{json .}}"], timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"docker CLI unavailable ({exc.__class__.__name__})"}
    if p.returncode != 0:
        return {"ok": False, "error": (p.stderr or "").strip().splitlines()[-1:] or ["engine not running"]}
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return {"ok": False, "error": "unreadable docker info"}
    return {"ok": True, "version": data.get("ServerVersion"), "cpus": data.get("NCPU"),
            "memory_mb": int((data.get("MemTotal") or 0) / 1048576), "os": data.get("OperatingSystem"),
            "containers_running": data.get("ContainersRunning")}


def reserved_mb(exclude_project: str = "") -> int:
    """Memory held by running containers: a container's limit when it has one, else what it uses now
    (measured with ``docker stats``). Containers of ``exclude_project`` (being replaced) are left out."""
    p = _run(["ps", "--format", "{{.ID}} {{.Label \"com.docker.compose.project\"}}"], timeout=20)
    ids = [ln.split()[0] for ln in (p.stdout or "").splitlines()
           if ln.strip() and (not exclude_project or ln.split()[1:2] != [exclude_project])]
    if not ids:
        return 0
    limits = {}
    q = _run(["inspect", "--format", "{{.Id}} {{.HostConfig.Memory}}", *ids], timeout=30)
    for ln in (q.stdout or "").splitlines():
        cid, _, limit = ln.partition(" ")
        limits[cid[:12]] = int(limit.strip() or 0) // 1048576
    total, unlimited = 0, []
    for cid in ids:
        if limits.get(cid[:12]):
            total += limits[cid[:12]]
        else:
            unlimited.append(cid)
    if unlimited:
        s = _run(["stats", "--no-stream", "--format", "{{.MemUsage}}", *unlimited], timeout=60)
        for ln in (s.stdout or "").splitlines():
            total += _mem_mb(ln.split("/")[0].replace("i", "").replace("B", ""))
    return total


def app_url(app_config, project) -> str:
    base = int(app_config.get("LOCAL_DOCKER_PORT_BASE") or 20000)
    return f"http://127.0.0.1:{base + int(project['id'])}"


def _mem_mb(value) -> int:
    m = re.match(r"^\s*([0-9.]+)\s*([kmgKMG]?)", str(value or "0"))
    if not m:
        return 0
    n, unit = float(m.group(1)), m.group(2).lower()
    return int(n / 1024 if unit == "k" else n * 1024 if unit == "g" else n if unit == "m" else n / 1048576)


def _literal(value: str) -> str:
    """A value compose must not interpolate."""
    return str(value).replace("$", "$$")


class LocalDocker:
    """The subset of :class:`engine.Coolify` the engine uses, backed by ``docker compose``."""

    def __init__(self, app_config):
        self.cfg = app_config
        self.root = Path(app_config.get("INSTANCE_DIR") or Path(app_config["DATABASE"]).parent) / "localdocker"
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ state
    def _dir(self, uuid: str) -> Path:
        if not _UUID.match(uuid or ""):
            raise LocalDockerError("invalid local service id")
        return self.root / uuid

    def _meta(self, uuid: str) -> dict:
        path = self._dir(uuid) / "meta.json"
        if not path.is_file():
            raise CoolifyError("The local app service does not exist (it may have been deleted).")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self, uuid: str, meta: dict):
        d = self._dir(uuid)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "meta.json.tmp"
        tmp.write_text(json.dumps(meta, indent=1), encoding="utf-8")
        os.replace(tmp, d / "meta.json")

    def _project(self, meta) -> str:
        return f"codeskys-{meta['name']}"

    # ------------------------------------------------------------ Coolify contract
    def version(self):
        info = engine_info()
        return f"local-docker {info.get('version') or 'unavailable'}"

    def services(self):
        out = []
        for d in sorted(self.root.glob("loc*")):
            if _UUID.match(d.name) and (d / "meta.json").is_file():
                out.append(self.get_app(d.name))
        return out

    def create_service(self, body: dict) -> str:
        name = body.get("name") or ""
        if not _SLUG.match(name):
            raise LocalDockerError("invalid service name")
        uuid = "loc" + secrets.token_hex(8)
        meta = {"name": name, "description": body.get("description") or "", "urls": body.get("urls") or [],
                "compose": body.get("docker_compose_raw") or "", "envs": {}, "releases": [], "created": time.time()}
        self._save(uuid, meta)
        return uuid

    def update_service(self, uuid: str, body: dict):
        meta = self._meta(uuid)
        for key, field in (("description", "description"), ("urls", "urls"), ("docker_compose_raw", "compose")):
            if key in body:
                meta[field] = body[key]
        self._save(uuid, meta)
        return {"uuid": uuid}

    def bulk_envs(self, uuid: str, envs: list):
        meta = self._meta(uuid)
        meta["envs"] = {e["key"]: str(e.get("value") or "") for e in envs or []}
        self._save(uuid, meta)

    def get_app(self, uuid: str):
        meta = self._meta(uuid)
        state = self._build_state(uuid)
        url = self._public(meta)[0]
        containers = self._ps(meta)
        apps = [{"name": c["Service"], "status": self._one_status(c), "fqdn": url if c["Service"] == "app" else ""}
                for c in containers]
        if state == "building":
            status = "starting:building"
        elif not containers:
            status = "exited"
        else:
            states = [a["status"] for a in apps]
            if all(s.startswith("running") and "unhealthy" not in s for s in states):
                status = "running:healthy"
            elif any(s.startswith("running") for s in states):
                status = "degraded:unhealthy"
            else:
                status = "exited:unhealthy"
        if not apps:
            apps = [{"name": n, "status": "exited", "fqdn": url if n == "app" else ""}
                    for n in (self._doc(meta).get("services") or {"app": {}})]
        return {"uuid": uuid, "name": meta["name"], "description": meta["description"], "status": status,
                "applications": apps, "databases": [], "service_type": None, "connect_to_docker_network": False}

    def app_logs(self, uuid: str, lines: int = 200):
        meta = self._meta(uuid)
        p = _run(["compose", "-p", self._project(meta), "logs", "--no-color", "--tail", str(int(lines)), "app"],
                 timeout=30)
        text = _ANSI.sub("", p.stdout or "")
        # "app-1  | message" -> "message"
        text = "\n".join(re.sub(r"^[a-z0-9_-]+-\d+\s+\|\s?", "", ln) for ln in text.splitlines())
        return {"logs": text}

    def run_app(self, uuid: str):
        meta = self._meta(uuid)
        with _lock:
            current = _builds.get(uuid)
            if current and not current["done"]:
                raise LocalDockerError("a build is already running for this app")
        self._check_capacity(meta)
        compose_path, release = self._write_compose(uuid, meta)
        cmd = [docker_binary(), "compose", "-p", self._project(meta), "-f", str(compose_path), "up", "-d",
               "--build", "--remove-orphans"]                # returns once the containers are created
        env = dict(os.environ, DOCKER_BUILDKIT="1", BUILDKIT_PROGRESS="plain", COMPOSE_PROGRESS="plain")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", env=env, creationflags=flags, cwd=str(self._dir(uuid)))
        build = {"proc": proc, "lines": [], "done": False, "code": None, "release": release, "started": time.time()}
        with _lock:
            _builds[uuid] = build

        def pump():
            log = self._dir(uuid) / f"build-{release['deployment']}.log"
            with open(log, "w", encoding="utf-8") as fh:
                for raw in proc.stdout:
                    line = _ANSI.sub("", raw.rstrip("\r\n"))
                    fh.write(line + "\n")
                    with _lock:
                        build["lines"].append(line)
            code = proc.wait()
            with _lock:
                build["code"], build["done"] = code, True
            if code == 0:
                fresh = self._meta(uuid)
                fresh["releases"] = [r for r in fresh.get("releases", [])
                                     if r["deployment"] != release["deployment"]] + [release]
                self._prune_images(uuid, fresh)
                self._save(uuid, fresh)

        threading.Thread(target=pump, name=f"localdocker-{uuid}", daemon=True).start()
        return {"message": "build started"}

    start_app = run_app

    def restart_app(self, uuid: str):
        meta = self._meta(uuid)
        p = _run(["compose", "-p", self._project(meta), "restart"], timeout=120)
        if p.returncode != 0 or not self._ps(meta):
            return self.run_app(uuid)                         # nothing to restart: build and start
        return {"message": "restarted"}

    def stop_app(self, uuid: str):
        meta = self._meta(uuid)
        _run(["compose", "-p", self._project(meta), "stop"], timeout=120)
        return {"message": "stopped"}

    def delete_app(self, uuid: str):
        meta = self._meta(uuid)
        self.cancel_build(uuid)
        _run(["compose", "-p", self._project(meta), "down", "-v", "--remove-orphans"], timeout=180)
        for release in meta.get("releases", []):
            tag = release.get("image") or ""
            if _IMAGE_TAG.match(tag):                     # exact, validated tags only (never a pattern)
                _run(["image", "rm", tag], timeout=60)
        shutil.rmtree(self._dir(uuid), ignore_errors=True)
        return {"message": "deleted"}

    # ------------------------------------------------------------ local extras the engine uses
    def build_lines(self, uuid: str, start: int) -> list:
        with _lock:
            b = _builds.get(uuid)
            return list(b["lines"][start:]) if b else []

    def build_failure(self, uuid: str) -> str:
        """The last meaningful lines of a build that ended with an error, else ""."""
        with _lock:
            b = _builds.get(uuid)
            if not b or not b["done"] or b["code"] == 0:
                return ""
            lines = [ln for ln in b["lines"] if ln.strip()]
        errors = [ln for ln in lines if re.search(r"error|failed|not found|cannot|denied", ln, re.I)]
        return "\n".join((errors or lines)[-12:])

    def cancel_build(self, uuid: str):
        with _lock:
            b = _builds.get(uuid)
        if b and not b["done"]:
            b["proc"].terminate()

    def releases(self, uuid: str) -> list:
        return list(self._meta(uuid).get("releases", []))

    def restore_previous(self, uuid: str, failed_deployment: int) -> dict | None:
        """Start the newest earlier release again from its own image. None when there is none."""
        meta = self._meta(uuid)
        earlier = [r for r in meta.get("releases", []) if r["deployment"] != int(failed_deployment)
                   and r.get("healthy")]
        if not earlier:
            return None
        return self.start_release(uuid, earlier[-1]["deployment"])

    def start_release(self, uuid: str, deployment: int) -> dict:
        meta = self._meta(uuid)
        release = next((r for r in meta.get("releases", []) if r["deployment"] == int(deployment)), None)
        if release is None:
            raise LocalDockerError(f"deployment {deployment} has no kept image")
        path = self._dir(uuid) / f"compose-{release['deployment']}.json"
        if not path.is_file():
            raise LocalDockerError(f"deployment {deployment} has no kept compose file")
        p = _run(["compose", "-p", self._project(meta), "-f", str(path), "up", "-d", "--no-build",
                  "--remove-orphans"], timeout=300)
        if p.returncode != 0:
            raise LocalDockerError((p.stderr or p.stdout or "").strip()[-400:])
        url = self._public(meta)[0]
        if url:
            from .engine import probe_app
            deadline, ok, detail = time.time() + 90, False, ""
            while time.time() < deadline and not ok:
                ok, detail = probe_app(url)
                if not ok:
                    time.sleep(2)
            if not ok:
                raise LocalDockerError(f"deployment {deployment} was started again but does not answer ({detail})")
        return release

    def mark_healthy(self, uuid: str, deployment: int):
        meta = self._meta(uuid)
        for r in meta.get("releases", []):
            if r["deployment"] == int(deployment):
                r["healthy"] = True
        self._save(uuid, meta)

    def stats(self, uuid: str) -> list:
        """Live CPU/memory/network/block I/O of this app's containers (docker stats, one sample)."""
        meta = self._meta(uuid)
        ids = [c["ID"] for c in self._ps(meta) if c.get("State") == "running"]
        if not ids:
            return []
        p = _run(["stats", "--no-stream", "--format", "{{json .}}", *ids], timeout=30)
        return [json.loads(ln) for ln in (p.stdout or "").splitlines() if ln.strip().startswith("{")]

    # ------------------------------------------------------------ helpers
    def _doc(self, meta) -> dict:
        raw = meta.get("compose") or ""
        if not raw:
            return {}
        try:
            return json.loads(base64.b64decode(raw).decode("utf-8"))
        except ValueError:
            return {}

    @staticmethod
    def _build_state(uuid: str) -> str:
        """"building" while this process runs ``docker compose up --build`` for the app, else ""."""
        with _lock:
            b = _builds.get(uuid)
            return "building" if b and not b["done"] else ""

    def _public(self, meta) -> tuple:
        """(public URL, host port, container port) from the service URL ``http://127.0.0.1:<host>:<container>``."""
        for u in meta.get("urls") or []:
            value = u.get("url") if isinstance(u, dict) else str(u)
            base, _, container = value.rpartition(":")
            parts = urlsplit(base)
            if parts.port and container.isdigit():
                return base, parts.port, int(container)
        return "", 0, 0

    def _ps(self, meta) -> list:
        try:
            p = _run(["compose", "-p", self._project(meta), "ps", "-a", "--format", "json"], timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return []
        out = []
        for ln in (p.stdout or "").splitlines():
            ln = ln.strip()
            if ln.startswith("["):
                out += json.loads(ln)
            elif ln.startswith("{"):
                out.append(json.loads(ln))
        return out

    @staticmethod
    def _one_status(c) -> str:
        state, health = (c.get("State") or "").lower(), (c.get("Health") or "").lower()
        if state == "running":
            return f"running:{health or 'healthy'}" if health != "starting" else "starting:health"
        return state or "unknown"

    def _check_capacity(self, meta):
        info = engine_info()
        if not info.get("ok"):
            raise CoolifyError("The local Docker engine is not running. Start Docker Desktop and deploy again.")
        doc = self._doc(meta)
        wanted = sum(_mem_mb(s.get("mem_limit") or "512M") for s in (doc.get("services") or {}).values())
        used = reserved_mb(exclude_project=self._project(meta))
        free = info["memory_mb"] - used - MEMORY_RESERVE_MB
        if wanted > free:
            raise CoolifyError(f"Not enough memory on the local Docker engine: this app asks for {wanted} MB, "
                               f"{max(free, 0)} MB is free ({info['memory_mb']} MB total, {used} MB reserved by "
                               "running containers). Stop another app or lower its memory limit.")

    def _context_for(self, uuid: str, context: str, release_dir: Path) -> str:
        """A local directory for an uploaded project's build-source URL; any other context unchanged."""
        m = _UPLOAD_URL.search(context or "")
        if not m:
            return context
        from . import uploads
        dep_id, token, n = int(m.group(1)), m.group(2), int(m.group(3) or 0)
        found = None
        for project_dir in uploads.upload_root(self.cfg).glob("*"):
            tar_path, sha_path, _ = uploads._source_files(self.cfg, project_dir.name, dep_id, n)
            if tar_path.is_file() and sha_path.is_file():
                found = (tar_path, sha_path.read_text().strip())
                break
        if found is None or uploads.build_source_token(self.cfg, dep_id, found[1], n) != token:
            raise LocalDockerError("the uploaded project's build source is missing or does not match")
        dest = release_dir / f"context-{n}"
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        with tarfile.open(found[0], "r:gz") as tar:
            tar.extractall(dest, filter="data")
        return str(dest)

    def _write_compose(self, uuid: str, meta) -> tuple:
        doc = self._doc(meta)
        services = doc.get("services") or {}
        if "app" not in services:
            raise LocalDockerError("the compose file has no app service")
        app = services["app"]
        deployment = int((app.get("labels") or {}).get("codeskys.deployment") or 0)
        release_dir = self._dir(uuid)
        for svc in services.values():
            build = svc.get("build")
            if isinstance(build, dict) and build.get("context"):
                build["context"] = self._context_for(uuid, build["context"], release_dir)
            env = svc.get("environment")
            if isinstance(env, dict):
                for key, value in list(env.items()):
                    m = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", str(value))
                    if m:
                        env[key] = _literal(meta["envs"].get(m.group(1), ""))
        _, host_port, container_port = self._public(meta)
        if not host_port:
            raise LocalDockerError("no local address for this app")
        app["ports"] = [f"127.0.0.1:{host_port}:{container_port}"]
        image = f"codeskys-local/{meta['name']}:d{deployment}"
        if not _IMAGE_TAG.match(image):
            raise LocalDockerError("invalid image tag")
        app["image"] = image
        path = release_dir / f"compose-{deployment}.json"
        path.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        return path, {"deployment": deployment, "image": image, "built_at": time.time(), "healthy": False}

    def _prune_images(self, uuid: str, meta):
        """Keep the newest KEEP_IMAGES releases (image + compose file); remove older ones by exact tag."""
        releases = meta.get("releases", [])
        for r in releases[:-KEEP_IMAGES]:
            tag = r.get("image") or ""
            if _IMAGE_TAG.match(tag):
                _run(["image", "rm", tag], timeout=60)
            (self._dir(uuid) / f"compose-{int(r['deployment'])}.json").unlink(missing_ok=True)
        meta["releases"] = releases[-KEEP_IMAGES:]


# ------------------------------------------------------------ metrics (the host collector, locally)

_SIZE = re.compile(r"^\s*([0-9.]+)\s*([kKMGT]?i?B)?\s*$")
_FACTOR = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12,
           "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}


def _bytes(text) -> int | None:
    m = _SIZE.match(str(text or ""))
    if not m:
        return None
    return int(float(m.group(1)) * _FACTOR.get(m.group(2) or "B", 1))


def _pair(text) -> tuple:
    a, _, b = str(text or "").partition("/")
    return _bytes(a), _bytes(b)


def collect_samples(app_config) -> list:
    """One sample per running local app container, in the shape :func:`monitor.ingest` stores. The name
    carries the service id (the project's ``provider_ref``) so ingest matches it to its project."""
    api = LocalDocker(app_config)
    owners = {}
    for d in api.root.glob("loc*"):
        if _UUID.match(d.name) and (d / "meta.json").is_file():
            try:
                owners[f"codeskys-{json.loads((d / 'meta.json').read_text(encoding='utf-8'))['name']}"] = d.name
            except (ValueError, KeyError, OSError):
                continue
    if not owners:
        return []
    p = _run(["ps", "--filter", "label=codeskys.deployment", "--format",
              "{{.ID}} {{.Label \"com.docker.compose.project\"}} {{.Names}}"], timeout=20)
    mine = {}
    for ln in (p.stdout or "").splitlines():
        parts = ln.split()
        if len(parts) == 3 and parts[1] in owners:
            mine[parts[0]] = (owners[parts[1]], parts[2])
    if not mine:
        return []
    stats = _run(["stats", "--no-stream", "--format", "{{json .}}", *mine], timeout=60)
    info = _run(["inspect", "--format", "{{json .}}", *mine], timeout=30)
    details = {}
    for ln in (info.stdout or "").splitlines():
        if ln.strip().startswith("{"):
            c = json.loads(ln)
            details[c["Id"][:12]] = c
    now = time.time()
    out = []
    for ln in (stats.stdout or "").splitlines():
        if not ln.strip().startswith("{"):
            continue
        s = json.loads(ln)
        cid = (s.get("ID") or s.get("Container") or "")[:12]
        if cid not in mine:
            continue
        uuid, name = mine[cid]
        used, limit = _pair(s.get("MemUsage"))
        rx, tx = _pair(s.get("NetIO"))
        rd, wr = _pair(s.get("BlockIO"))
        c = details.get(cid, {})
        state = c.get("State") or {}
        started = state.get("StartedAt") or ""
        uptime = None
        if started and not started.startswith("0001"):
            from datetime import datetime
            try:
                uptime = int(now - datetime.fromisoformat(started[:26].rstrip("Z") + "+00:00").timestamp())
            except ValueError:
                uptime = None
        nano = (c.get("HostConfig") or {}).get("NanoCpus") or 0
        try:
            cpu = float(str(s.get("CPUPerc") or "0").rstrip("%"))
        except ValueError:
            cpu = None
        out.append({"name": f"{uuid}-{name}", "cpu_pct": cpu, "mem_bytes": used, "mem_limit": limit,
                    "net_rx": rx, "net_tx": tx, "blk_read": rd, "blk_write": wr,
                    "pids": int(s["PIDs"]) if str(s.get("PIDs") or "").isdigit() else None,
                    "cpu_limit": nano / 1e9 if nano else None, "restarts": c.get("RestartCount"),
                    "uptime_s": uptime, "health": (state.get("Health") or {}).get("Status") or state.get("Status")})
    return out


def start_collector(app_config, every: float = 15.0):
    """Sample the local app containers every ``every`` seconds into app_metrics (Compute, Observability)."""
    from .db import connect
    from . import monitor

    def loop():
        while True:
            try:
                # Keep the dashboards' engine figures warm so a page load never waits for docker.
                _cache["engine_info"] = (time.time(), engine_info())
                if _cache["engine_info"][1].get("ok"):
                    _cache["reserved_mb"] = (time.time(), reserved_mb())
                samples = collect_samples(app_config)
                if samples:
                    conn = connect(app_config["DATABASE"])
                    try:
                        monitor.ingest(conn, samples)
                    finally:
                        conn.close()
            except Exception:                       # a missing engine must never stop the website
                pass
            time.sleep(every)

    threading.Thread(target=loop, name="localdocker-metrics", daemon=True).start()


# ------------------------------------------------------------ short cache for dashboards
# Status, Mission Control and Compute read the engine on every page load; each docker call takes
# ~0.5-2 s on Docker Desktop. The pre-build capacity check never uses this cache.
_cache: dict = {}
CACHE_SECONDS = 45            # the collector refreshes every 15 s


def _cached(key: str, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = fn()
    _cache[key] = (time.time(), value)
    return value


def cached_engine_info() -> dict:
    return _cached("engine_info", engine_info)


def cached_reserved_mb() -> int:
    return _cached("reserved_mb", reserved_mb)
