"""Codeskys metrics collector: posts `docker stats` samples of app containers to the website.

Runs on the HOST (it needs the Docker CLI; the website has no Docker access by design). Standard library only.

    CODESKYS_METRICS_URL=https://codeskys.com/api/internal/metrics \
    CODESKYS_METRICS_TOKEN=... python collector.py [--every 60] [--label coolify.managed=true]

Each sample: container name, CPU %, memory used and limit, network and block I/O totals (bytes). The
website matches containers to projects by their Coolify resource id and ignores everything else.
"""
from __future__ import annotations

import argparse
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
        out.append({"name": s.get("Name", ""), "cpu_pct": float((s.get("CPUPerc") or "0").rstrip("%") or 0),
                    "mem_bytes": used, "mem_limit": limit, "net_rx": rx, "net_tx": tx, "blk_read": rd, "blk_write": wr})
    return out


def sample(label: str = "") -> list:
    ids = []
    if label:
        ids = subprocess.run(["docker", "ps", "-q", "--filter", f"label={label}"], capture_output=True, text=True,
                             timeout=60, check=True).stdout.split()
        if not ids:
            return []
    r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *ids], capture_output=True,
                       text=True, timeout=120, check=True)
    return parse(r.stdout)


def post(url: str, token: str, samples: list) -> dict:
    req = urllib.request.Request(url, data=json.dumps({"samples": samples}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=30) as r:          # noqa: S310 - operator-configured URL
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, default=60)
    ap.add_argument("--label", default=os.environ.get("CODESKYS_METRICS_LABEL", "coolify.managed=true"))
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    url, token = os.environ["CODESKYS_METRICS_URL"], os.environ["CODESKYS_METRICS_TOKEN"]
    while True:
        try:
            print(json.dumps(post(url, token, sample(a.label))), flush=True)
        except Exception as exc:   # noqa: BLE001 - keep sampling; the next round may work
            print(f"collector: {exc.__class__.__name__}: {exc}", flush=True)
        if a.once:
            return
        time.sleep(max(15, a.every))


if __name__ == "__main__":
    main()
