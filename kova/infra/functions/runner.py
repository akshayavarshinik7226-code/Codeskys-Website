"""Codeskys function runner: executes one function invocation in a throwaway, locked-down container.

Runs on the HOST (it needs Docker); the website calls it over HTTP with a bearer token and never runs
customer code itself. Standard library only.

    CODESKYS_RUNNER_TOKEN=... python runner.py --bind 172.17.0.1 --port 8790

POST /run   {"runtime": "python3.12"|"node20", "code": "...", "event": {...}, "env": {...},
             "timeout": 10, "memory_mb": 128, "invocation_id": "abc"}
         -> {"status": "ok"|"error"|"timeout"|"oom", "result": <json>, "logs": "...", "duration_ms": n}

GET /health -> {"ok": true, "runtimes": [...], "free_slots": n}   (no token; no secrets)

Every invocation container: --pull never, --network none, --ipc none, --read-only, --tmpfs /tmp (16 MB, noexec), --cap-drop ALL,
--security-opt no-new-privileges, --user 65534:65534, --pids-limit 64, --memory/--memory-swap equal
(no swap), --cpus 0.5, killed after the timeout. The code and the event arrive on stdin; the handler's
return value comes back on stdout behind a marker, so anything the code prints is treated as logs.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RUNTIMES = {
    "python3.12": {"image": os.environ.get("CODESKYS_FN_PYTHON_IMAGE", "python:3.12-alpine"),
                   "cmd": ["python", "-I", "-c"],
                   "boot": r'''
import io, json, os, signal, sys, traceback
req = json.loads(sys.stdin.read())
def _expired(*_):
    sys.stdout.write("\n@@CODESKYS-RESULT@@" + json.dumps({"ok": False, "timeout": True}))
    sys.stdout.flush()
    os._exit(124)                  # not sys.exit: the handler's code must not be able to catch it
signal.signal(signal.SIGALRM, _expired)
signal.alarm(req["timeout"])
ns = {"__name__": "codeskys_function"}
try:
    exec(compile(req["code"], "function.py", "exec"), ns)
    fn = ns.get("handler")
    if not callable(fn):
        raise RuntimeError("define handler(event, context)")
    out = fn(req["event"], {"invocation_id": req["invocation_id"], "env": req["env"]})
    sys.stdout.write("\n@@CODESKYS-RESULT@@" + json.dumps({"ok": True, "result": out}, default=str))
except BaseException:
    sys.stdout.write("\n@@CODESKYS-RESULT@@" + json.dumps({"ok": False, "error": traceback.format_exc(limit=5)}))
'''},
    "node20": {"image": os.environ.get("CODESKYS_FN_NODE_IMAGE", "node:20-alpine"),
               "cmd": ["node", "-e"],
               "boot": r'''
let buf = ""; process.stdin.on("data", d => buf += d); process.stdin.on("end", async () => {
  const req = JSON.parse(buf); const done = o => process.stdout.write("\n@@CODESKYS-RESULT@@" + JSON.stringify(o));
  setTimeout(() => { done({ ok: false, timeout: true }); process.exit(124); }, req.timeout * 1000).unref();
  try { const m = { exports: {} }; new Function("module", "exports", "require", req.code)(m, m.exports, require);
        const fn = m.exports.handler || m.exports; if (typeof fn !== "function") throw new Error("export handler(event, context)");
        done({ ok: true, result: await fn(req.event, { invocation_id: req.invocation_id, env: req.env }) }); }
  catch (e) { done({ ok: false, error: String(e && e.stack || e) }); } });
'''},
}
MARK = "@@CODESKYS-RESULT@@"
MAX_CODE, MAX_EVENT, MAX_OUTPUT = 256 * 1024, 256 * 1024, 1024 * 1024
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ENV_KEY = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")


MAX_MEMORY = int(os.environ.get("CODESKYS_FN_MAX_MEMORY_MB", "1024"))
MIN_FREE_MB = int(os.environ.get("CODESKYS_MIN_FREE_MB", "0"))     # keep this much host RAM available (0 = off)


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
    """True when starting a container of ``want_mb`` would leave less than MIN_FREE_MB of host RAM available."""
    free = mem_available_mb()
    return bool(MIN_FREE_MB) and free is not None and free - want_mb < MIN_FREE_MB


def run(req: dict) -> dict:
    rt = RUNTIMES.get(req.get("runtime"))
    if rt is None:
        return {"status": "error", "error": "unknown runtime"}
    code, inv = str(req.get("code") or ""), str(req.get("invocation_id") or "")
    if not code or len(code) > MAX_CODE or not ID.fullmatch(inv):
        return {"status": "error", "error": "bad request"}
    env = {k: str(v)[:4096] for k, v in (req.get("env") or {}).items() if ENV_KEY.fullmatch(str(k))}
    timeout = max(1, min(int(req.get("timeout") or 10), 60))
    memory = max(32, min(int(req.get("memory_mb") or 128), MAX_MEMORY))
    payload = json.dumps({"code": code, "event": req.get("event"), "env": env, "invocation_id": inv, "timeout": timeout})
    if len(payload) > MAX_CODE + MAX_EVENT:
        return {"status": "error", "error": "event too large"}
    name = f"cs-fn-{inv}"
    args = ["docker", "run", "--rm", "-i", "--pull", "never", "--name", name, "--network", "none", "--ipc", "none",
            "--hostname", "function", "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", "65534:65534", "--pids-limit", "64", "--memory", f"{memory}m", "--memory-swap", f"{memory}m",
            "--cpus", os.environ.get("CODESKYS_FN_CPUS", "0.5"), "--ulimit", "nofile=256:256",
            "--label", "codeskys.function=1", "--workdir", "/tmp"]
    if os.environ.get("CODESKYS_FN_RUNTIME"):          # e.g. runsc (gVisor) once installed on the host
        args += ["--runtime", os.environ["CODESKYS_FN_RUNTIME"]]
    args += [rt["image"], *rt["cmd"], rt["boot"]]
    if not ensure_image(rt["image"]):
        return {"status": "error", "error": "the runtime image is not available on this server"}
    started = time.monotonic()
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(payload.encode(), timeout=timeout + 5)   # +5 s for container start
        timed_out = False
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True, timeout=30)
        out, err = proc.communicate(timeout=30)
        timed_out = True
    duration = int((time.monotonic() - started) * 1000)
    text = out[:MAX_OUTPUT].decode("utf-8", "replace")
    logs, _, tail = text.rpartition(MARK) if MARK in text else (text, "", "")
    logs = (logs + err[:MAX_OUTPUT].decode("utf-8", "replace")).strip()[-64 * 1024:]
    if timed_out:
        return {"status": "timeout", "logs": logs, "duration_ms": duration, "error": f"exceeded {timeout} s"}
    if proc.returncode == 137 and not tail:
        return {"status": "oom", "logs": logs, "duration_ms": duration, "error": f"exceeded {memory} MB of memory"}
    try:
        res = json.loads(tail) if tail else {"ok": False, "error": f"exited with code {proc.returncode}"}
    except ValueError:
        res = {"ok": False, "error": "the function's result was not valid JSON"}
    if res.get("timeout"):
        return {"status": "timeout", "logs": logs, "duration_ms": duration, "error": f"exceeded {timeout} s"}
    if res.get("ok"):
        return {"status": "ok", "result": res.get("result"), "logs": logs, "duration_ms": duration}
    return {"status": "error", "error": str(res.get("error"))[-8000:], "logs": logs, "duration_ms": duration}


_pull_lock = threading.Lock()


def ensure_image(image: str) -> bool:
    """Pull a runtime image again if it is gone. The host's nightly image cleanup (Coolify "force Docker
    cleanup") removes images no container uses, which is every idle runtime. Runs before the invocation's
    clock starts, so a pull never eats the function's time budget; only images from RUNTIMES reach here."""
    with _pull_lock:
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0:
            return True
        try:
            return subprocess.run(["docker", "pull", "-q", image], capture_output=True, timeout=600).returncode == 0
        except subprocess.TimeoutExpired:
            return False


def prepare_images():
    """Invocations run with --pull never (a pull must not eat a function's time budget), so pull once here."""
    for rt in RUNTIMES.values():
        if not ensure_image(rt["image"]):
            raise SystemExit(f"could not pull {rt['image']}")


class Handler(BaseHTTPRequestHandler):
    token = ""
    slots = threading.BoundedSemaphore(int(os.environ.get("CODESKYS_FN_MAX_PARALLEL", "4")))

    def _reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/health":
            return self._reply(404, {"error": "not found"})
        free = self.slots._value                      # noqa: SLF001 - read-only peek for the status page
        return self._reply(200, {"ok": True, "runtimes": sorted(RUNTIMES), "free_slots": free})

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        if not (self.token and hmac.compare_digest(auth, "Bearer " + self.token)):
            return self._reply(401, {"error": "unauthorized"})
        if self.path != "/run":
            return self._reply(404, {"error": "not found"})
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_CODE + MAX_EVENT + 64 * 1024:
            return self._reply(413, {"error": "too large"})
        try:
            req = json.loads(self.rfile.read(size))
        except ValueError:
            return self._reply(400, {"error": "bad json"})
        if not self.slots.acquire(timeout=1):
            return self._reply(429, {"status": "busy", "error": "the runner is at capacity"})
        if low_memory(max(32, min(int(req.get("memory_mb") or 128), MAX_MEMORY))):
            self.slots.release()
            return self._reply(429, {"status": "busy", "error": "the server is low on memory"})
        try:
            self._reply(200, run(req))
        finally:
            self.slots.release()

    def log_message(self, fmt, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8790)
    a = ap.parse_args()
    Handler.token = os.environ.get("CODESKYS_RUNNER_TOKEN", "")
    if len(Handler.token) < 32:
        raise SystemExit("set CODESKYS_RUNNER_TOKEN (at least 32 characters)")
    prepare_images()
    ThreadingHTTPServer((a.bind, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
