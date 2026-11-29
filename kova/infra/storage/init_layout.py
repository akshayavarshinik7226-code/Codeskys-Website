"""One-time: give the single Garage node its capacity so it starts storing data (admin API v1)."""
import os
import sys

import requests

url = os.environ.get("KOVA_STORAGE_ADMIN_URL", "http://172.17.0.1:3903")
h = {"Authorization": "Bearer " + os.environ["GARAGE_ADMIN_TOKEN"]}
gb = int(os.environ.get("GARAGE_CAPACITY_GB", "20"))
node = requests.get(url + "/v1/status", headers=h, timeout=10).json()["node"]
layout = requests.get(url + "/v1/layout", headers=h, timeout=10).json()
if layout.get("roles"):
    print("layout already assigned; nothing to do")
    sys.exit(0)
requests.post(url + "/v1/layout", headers=h, json=[{"id": node, "zone": "dc1", "capacity": gb * 10**9, "tags": []}],
              timeout=10).raise_for_status()
requests.post(url + "/v1/layout/apply", headers=h, json={"version": layout.get("version", 0) + 1},
              timeout=10).raise_for_status()
print(f"node {node[:16]} assigned {gb} GB")
