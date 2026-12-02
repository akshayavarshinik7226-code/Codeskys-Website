"""Codeskys metrics collector: posts `docker stats` samples of app containers to the website.

Runs on the HOST (it needs the Docker CLI; the website has no Docker access by design). Standard library only.

    CODESKYS_METRICS_URL=https://codeskys.com/api/internal/metrics \
    CODESKYS_METRICS_TOKEN=... python collector.py [--every 60] [--label coolify.managed=true]

Each sample: container name, CPU %, memory used and limit, network and block I/O totals (bytes), process
count, and from ``docker inspect`` the enforced CPU/memory limits, restart count, uptime and health; disk use
(the container's writable layer) every ``--disk-every`` rounds. The website matches containers to projects by
their Coolify resource id and ignores everything else.
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import subprocess
import time
import urllib.request

UNITS = {"b": 1, "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3, "tb": 1000 ** 4,
         "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3, "tib": 1024 ** 4}


def size(text: str) -> int:
    m = re.fullmatch(r"\s*([\d.]+)\s*([a-zA-Z]*)\s*", text or "")
    if not m:
        return 0
    return int(float(m.group(1)) * UNITS.get(m.group(2).lower() or "b", 1))


def pair(text: str) -> tuple:
    a, _, b = (text or "").partition("/")
    return size(a), size(b)


def parse(lines: str) -> list:
    out = []
    for line in lines.splitlines():
        if not line.strip():
            continue
        s = json.loads(line)
        used, limit = pair(s.get("MemUsage", ""))
        rx, tx = pair(s.get("NetIO", ""))
        rd, wr = pair(s.get("BlockIO", ""))
        pids = str(s.get("PIDs") or "").strip()
        out.append({"name": s.get("Name", ""), "cpu_pct": float((s.get("CPUPerc") or "0").rstrip("%") or 0),
                    "mem_bytes": used, "mem_limit": limit, "net_rx": rx, "net_tx": tx, "blk_read": rd, "blk_write": wr,
                    "pids": int(pids) if pids.isdigit() else None})
    return out


def _uptime(started: str, now: float) -> int | None:
    """Seconds since Docker's State.StartedAt (RFC 3339 with nanoseconds), None if unknown."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", started or "")
    if not m or started.startswith("0001-"):
        return None
    return max(0, int(now - calendar.timegm(time.strptime(m.group(0), "%Y-%m-%dT%H:%M:%S"))))


def parse_inspect(text: str, now: float | None = None) -> dict:
    """``docker inspect`` JSON -> {container name: limits and state}. The limits are the ones Docker enforces."""
    now = time.time() if now is None else now
    out = {}
    for c in json.loads(text or "[]"):
        host, state = c.get("HostConfig") or {}, c.get("State") or {}
        cpus = (host.get("NanoCpus") or 0) / 1e9
        if not cpus and host.get("CpuQuota") and host.get("CpuPeriod"):
            cpus = host["CpuQuota"] / host["CpuPeriod"]
        out[(c.get("Name") or "").lstrip("/")] = {
            "cpu_limit": round(cpus, 3) or None, "mem_limit_set": host.get("Memory") or None,
            "restarts": int(c.get("RestartCount") or 0), "uptime_s": _uptime(state.get("StartedAt", ""), now),
            "health": (state.get("Health") or {}).get("Status") or ("running" if state.get("Running") else state.get("Status")),
        }
    return out


def parse_sizes(lines: str) -> dict:
    """``docker ps --size --format '{{json .}}'`` -> {name: bytes written by the container (its writable layer)}."""
    out = {}
    for line in lines.splitlines():
        if line.strip():
            s = json.loads(line)
            out[s.get("Names", "")] = size((s.get("Size") or "").split("(")[0])
    return out


def _docker(*args, timeout=120) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=True).stdout


def sample(label: str = "", with_disk: bool = False) -> list:
    ids = []
    if label:
        ids = _docker("ps", "-q", "--filter", f"label={label}", timeout=60).split()
        if not ids:
            return []
    out = parse(_docker("stats", "--no-stream", "--format", "{{json .}}", *ids))
    names = [s["name"] for s in out if s["name"]]
    if names:
        info = parse_inspect(_docker("inspect", *names))
        sizes = parse_sizes(_docker("ps", "--size", "--format", "{{json .}}", *(["--filter", f"label={label}"] if label else []),
                                    timeout=300)) if with_disk else {}
        for s in out:
            s.update(info.get(s["name"], {}))
            if s.get("mem_limit_set"):
                s["mem_limit"] = s.pop("mem_limit_set")     # what Docker enforces (docker stats shows host RAM if unset)
            else:
                s.pop("mem_limit_set", None)
            if s["name"] in sizes:
                s["disk_bytes"] = sizes[s["name"]]
    return out


def post(url: str, token: str, samples: list) -> dict:
    req = urllib.request.Request(url, data=json.dumps({"samples": samples}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=30) as r:          # noqa: S310 - operator-configured URL
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, default=60)
    ap.add_argument("--label", default=os.environ.get("CODESKYS_METRICS_LABEL", "coolify.managed=true"))
    ap.add_argument("--disk-every", type=int, default=10, help="measure container disk use every N rounds (docker ps --size is slow)")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    url, token = os.environ["CODESKYS_METRICS_URL"], os.environ["CODESKYS_METRICS_TOKEN"]
    rounds = 0
    while True:
        try:
            print(json.dumps(post(url, token, sample(a.label, with_disk=rounds % max(1, a.disk_every) == 0))), flush=True)
        except Exception as exc:   # noqa: BLE001 - keep sampling; the next round may work
            print(f"collector: {exc.__class__.__name__}: {exc}", flush=True)
        if a.once:
            return
        rounds += 1
        time.sleep(max(15, a.every))


if __name__ == "__main__":
    main()
