"""Codeskys pipeline runner: executes one pipeline job's commands in a throwaway, locked-down container.

Runs on the HOST (it needs Docker); the website calls it over HTTP with a bearer token and never runs a
pipeline command itself. Standard library only.

    CODESKYS_PIPELINE_TOKEN=... python runner.py --bind 172.17.0.1 --port 8791 [--work /var/lib/codeskys-pipelines]

POST /run     {"run_key": "p12-r7", "job_key": "p12-r7-j3", "image": "node:20-alpine", "commands": ["npm ci"],
               "env": {...}, "source_b64": "<tar.gz, first job of a run only>", "timeout": 600, "memory_mb": 1024,
               "cpus": 1.0, "network": true, "cache_key": "p12", "artifacts": ["dist"], "mask": ["secret values"]}
           -> {"status": "success"|"failed"|"timeout"|"cancelled"|"error", "exit_code": n, "logs": "...",
               "duration_ms": n, "artifacts_b64": "<tar.gz of the listed paths>"|null}
POST /cancel  {"job_key": "..."}            -> {"ok": true}
POST /cleanup {"run_key": "..."}            -> {"ok": true}   (removes the run's workspace)
GET  /health                                -> {"ok": true, "free_slots": n}

Isolation of every job container: --pull never (only images the operator pulled), --cap-drop ALL,
--security-opt no-new-privileges, --user 65534:65534, --pids-limit 512, --memory = --memory-swap,
--cpus, --read-only root with a 512 MB /tmp, killed at the timeout. The run's workspace (a host folder
owned by this runner, never a customer-chosen path) is mounted at /workspace and shared by the jobs of
one run; a named volume ``codeskys-pl-cache-<project>`` at /cache holds dependency caches (npm, pip, yarn)
of that project only. Network: a dedicated bridge network without inter-container traffic
(``codeskys-pipelines``); the host firewall must drop traffic from its subnet to the host (README).
Secrets listed in "mask" are replaced by *** in the returned logs.
"""
from __future__ import annotations

import argparse
import base64
import hmac
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

NETWORK = os.environ.get("CODESKYS_PIPELINE_NETWORK", "codeskys-pipelines")
MAX_LOG = 400_000
MAX_ARTIFACTS = 50 * 1024 * 1024
MAX_SOURCE = 200 * 1024 * 1024
SLOTS = int(os.environ.get("CODESKYS_PIPELINE_SLOTS", "2"))
MAX_MEMORY = int(os.environ.get("CODESKYS_PIPELINE_MAX_MEMORY_MB", "8192"))
MIN_FREE_MB = int(os.environ.get("CODESKYS_MIN_FREE_MB", "0"))     # keep this much host RAM available (0 = off)
KEY = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Images the operator allows the runner to pull again when they are missing (same list as the website's
# KOVA_PIPELINE_IMAGES). The host's nightly image cleanup removes idle images; anything not listed stays refused.
PULLABLE = {i.strip() for i in os.environ.get("CODESKYS_PIPELINE_IMAGES", "").split(",") if i.strip()}
IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}(:[A-Za-z0-9._-]{1,64})?(@sha256:[0-9a-f]{64})?$")
_slots = threading.BoundedSemaphore(SLOTS)
_free = [SLOTS]


class RunnerError(Exception):
    pass


def job_memory(req: dict) -> int:
    return max(128, min(MAX_MEMORY, int(req.get("memory_mb") or 1024)))


def mem_available_mb() -> int | None:
    """MemAvailable from /proc/meminfo in MB, None where it cannot be read (not Linux)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


def low_memory(want_mb: int) -> bool:
    """True when starting a job of ``want_mb`` would leave less than MIN_FREE_MB of host RAM available."""
    free = mem_available_mb()
    return bool(MIN_FREE_MB) and free is not None and free - want_mb < MIN_FREE_MB


def _safe_extract(data: bytes, dest: Path):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for m in tar.getmembers():
            p = PurePosixPath(m.name)              # tar names are POSIX paths on every host
            if (p.is_absolute() or ".." in p.parts or "\\" in m.name or ":" in m.name
                    or not (m.isfile() or m.isdir())):
                continue                                   # links, devices and escapes are dropped
            target = dest / p
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)


def _workspace(work: Path, run_key: str) -> Path:
    if not KEY.match(run_key):
        raise RunnerError("bad run_key")
    ws = work / "runs" / run_key
    ws.mkdir(parents=True, exist_ok=True)
    os.chmod(ws, 0o777)                                   # the job runs as nobody
    return ws


def _artifacts(ws: Path, paths) -> str | None:
    if not paths:
        return None
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel in paths[:20]:
            p = (ws / rel).resolve()
            if ws.resolve() not in p.parents and p != ws.resolve() or not p.exists():
                continue
            tar.add(p, arcname=str(p.relative_to(ws.resolve())), filter=lambda ti: None if ti.issym() or ti.islnk() else ti)
    data = buf.getvalue()
    if len(data) > MAX_ARTIFACTS:
        raise RunnerError(f"artifacts are larger than {MAX_ARTIFACTS // 1048576} MB")
    return base64.b64encode(data).decode()


def _mask(text: str, secrets_: list) -> str:
    for s in sorted((x for x in secrets_ if len(x) >= 4), key=len, reverse=True):
        text = text.replace(s, "***")
    return text


def docker_args(req: dict, ws: Path) -> list:
    image = str(req.get("image") or "")
    if not IMAGE.match(image):
        raise RunnerError("bad image name")
    cache_key = str(req.get("cache_key") or "")
    if not KEY.match(cache_key):
        raise RunnerError("bad cache_key")
    mem = job_memory(req)
    cpus = max(0.1, min(4.0, float(req.get("cpus") or 1.0)))
    env = {"HOME": "/tmp", "CI": "true", "CODESKYS": "1", "npm_config_cache": "/cache/npm", "PIP_CACHE_DIR": "/cache/pip",
           "YARN_CACHE_FOLDER": "/cache/yarn", "XDG_CACHE_HOME": "/cache/xdg"}
    for k, v in (req.get("env") or {}).items():
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", str(k)):
            env[str(k)] = str(v)
    args = ["docker", "run", "--rm", "--name", "cs-pl-" + req["job_key"], "--pull", "never", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", "65534:65534", "--pids-limit", "512",
            "--memory", f"{mem}m", "--memory-swap", f"{mem}m", "--cpus", str(cpus), "--read-only",
            "--tmpfs", "/tmp:rw,size=512m", "--network", NETWORK if req.get("network", True) else "none",
            "-v", f"{ws}:/workspace", "-v", f"codeskys-pl-cache-{cache_key}:/cache", "-w", "/workspace",
            "--label", "codeskys.pipeline=1"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    script = "set -e\n" + "\n".join(f"echo '$ '{json.dumps(c)}\n{c}" for c in req.get("commands") or [])
    return args + [image, "sh", "-c", script]


def run(req: dict, work: Path) -> dict:
    if not KEY.match(str(req.get("job_key") or "")):
        raise RunnerError("bad job_key")
    ws = _workspace(work, str(req.get("run_key") or ""))
    if req.get("source_b64"):
        data = base64.b64decode(req["source_b64"])
        if len(data) > MAX_SOURCE:
            raise RunnerError("source is too large")
        _safe_extract(data, ws)
        for root, dirs, files in os.walk(ws):
            for d in dirs:
                os.chmod(os.path.join(root, d), 0o777)
            for f in files:
                os.chmod(os.path.join(root, f), 0o666)
    args = docker_args(req, ws)
    ensure_image(str(req["image"]))
    _prepare_cache(str(req["cache_key"]), str(req["image"]))
    timeout = max(5, min(7200, int(req.get("timeout") or 600)))
    started = time.monotonic()
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    status = "success"
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", "cs-pl-" + req["job_key"]], capture_output=True, timeout=60)
        out, _ = proc.communicate()
        status = "timeout"
    code = proc.returncode
    if status == "success" and code != 0:
        status = "cancelled" if code in (137, 143) and _cancelled.pop(req["job_key"], False) else "failed"
    logs = _mask(out.decode("utf-8", "replace")[-MAX_LOG:], [str(x) for x in req.get("mask") or []])
    artifacts = None
    if status == "success" and req.get("artifacts"):
        try:
            artifacts = _artifacts(ws, req["artifacts"])
        except RunnerError as exc:
            logs += f"\n[codeskys] artifacts not kept: {exc}"
    return {"status": status, "exit_code": code, "logs": logs, "duration_ms": int((time.monotonic() - started) * 1000),
            "artifacts_b64": artifacts}


_cancelled = {}
_ready_caches = set()


_pull_lock = threading.Lock()


def ensure_image(image: str):
    """Jobs run with --pull never; pull an allowed image again if the host's cleanup removed it."""
    with _pull_lock:
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0:
            return
        if image not in PULLABLE:
            raise RunnerError(f"image {image} is not available on this server")
        try:
            ok = subprocess.run(["docker", "pull", "-q", image], capture_output=True, timeout=900).returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        if not ok:
            raise RunnerError(f"image {image} could not be pulled")


def _prepare_cache(key: str, image: str):
    """A new named cache volume is root-owned: open it once for the nobody user (no customer code runs here)."""
    if key in _ready_caches:
        return
    subprocess.run(["docker", "run", "--rm", "--pull", "never", "--network", "none", "--user", "0:0",
                    "-v", f"codeskys-pl-cache-{key}:/cache", "--entrypoint", "chmod", image, "0777", "/cache"],
                   capture_output=True, timeout=120)
    _ready_caches.add(key)


def cancel(job_key: str):
    if KEY.match(job_key or ""):
        _cancelled[job_key] = True
        subprocess.run(["docker", "kill", "cs-pl-" + job_key], capture_output=True, timeout=60)


def cleanup(work: Path, run_key: str):
    if KEY.match(run_key or ""):
        shutil.rmtree(work / "runs" / run_key, ignore_errors=True)


def ensure_network():
    if subprocess.run(["docker", "network", "inspect", NETWORK], capture_output=True).returncode:
        subprocess.run(["docker", "network", "create", "--driver", "bridge", "-o",
                        "com.docker.network.bridge.enable_icc=false", NETWORK], capture_output=True, check=True)


def make_handler(token: str, work: Path):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True, "free_slots": _free[0]})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
                return self._send(401, {"error": "unauthorized"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_SOURCE * 2:
                return self._send(413, {"error": "too large"})
            try:
                req = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/run":
                    if not _slots.acquire(timeout=1):
                        return self._send(429, {"error": "no free slot"})
                    if low_memory(job_memory(req)):
                        _slots.release()
                        return self._send(429, {"error": "the server is low on memory"})
                    _free[0] -= 1
                    try:
                        return self._send(200, run(req, work))
                    finally:
                        _free[0] += 1
                        _slots.release()
                if self.path == "/cancel":
                    cancel(str(req.get("job_key") or ""))
                    return self._send(200, {"ok": True})
                if self.path == "/cleanup":
                    cleanup(work, str(req.get("run_key") or ""))
                    return self._send(200, {"ok": True})
                self._send(404, {"error": "not found"})
            except RunnerError as exc:
                self._send(400, {"status": "error", "error": str(exc)})
            except (ValueError, KeyError, TypeError) as exc:
                self._send(400, {"status": "error", "error": exc.__class__.__name__})

        def log_message(self, *a):
            pass
    return Handler


def serve(bind: str, port: int, token: str, work: Path):
    ensure_network()
    server = ThreadingHTTPServer((bind, port), make_handler(token, work))
    return server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--work", default="/var/lib/codeskys-pipelines")
    a = ap.parse_args()
    token = os.environ["CODESKYS_PIPELINE_TOKEN"]
    if len(token) < 24:
        raise SystemExit("CODESKYS_PIPELINE_TOKEN must be at least 24 characters")
    serve(a.bind, a.port, token, Path(a.work)).serve_forever()


if __name__ == "__main__":
    main()
