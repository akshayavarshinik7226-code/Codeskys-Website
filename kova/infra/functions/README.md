# Codeskys function runner

`runner.py` executes serverless-function invocations for `kova/functions.py`. It runs on the **host**
(it needs the Docker CLI); the website talks to it over HTTP with a bearer token and never executes
customer code itself. Standard library only.

## What each invocation gets

One fresh container per invocation, removed afterwards (`--rm`), started with:

| Control | Flag |
|---|---|
| No network at all | `--network none` |
| No shared IPC, own hostname | `--ipc none --hostname function` |
| Read-only root, small noexec `/tmp` | `--read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m` |
| No capabilities, no privilege gain | `--cap-drop ALL --security-opt no-new-privileges` |
| Unprivileged user | `--user 65534:65534` (nobody) |
| Memory without swap | `--memory N --memory-swap N` (from the function, ≤ 1024 MB) |
| CPU | `--cpus 0.5` (`CODESKYS_FN_CPUS`) |
| Processes / files | `--pids-limit 64 --ulimit nofile=256:256` |
| Wall-clock time | in-container alarm + `docker kill` after timeout + 5 s |
| No image pulls during a run | `--pull never` (images are pulled when the runner starts) |

Only the function's own secrets are passed as environment; no platform variable reaches the container.
At most `CODESKYS_FN_MAX_PARALLEL` (default 4) invocations run at once; more get HTTP 429 and queued
invocations are retried by the website's job queue. Nothing runs between invocations (scale to zero).

Verified on Docker 29.8 (Windows, 29 Nov 2026) by `tests/test_functions.py::RealRunner` — uid 65534,
network blocked, root read-only, `/tmp` not executable, no Docker socket, no leaked variables, timeout and
out-of-memory reported, no containers left behind.

## Install (VPS — owner approval required)

```bash
install -d -m 0750 /opt/codeskys-infra/functions
install -m 0644 runner.py /opt/codeskys-infra/functions/runner.py
openssl rand -hex 32 > /etc/codeskys-functions.token && chmod 600 /etc/codeskys-functions.token
install -m 0644 codeskys-functions.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now codeskys-functions
curl -s http://172.17.0.1:8790/health
```

Then on the website (Coolify environment of the Codeskys app):

```
KOVA_FUNCTIONS_RUNNER_URL=http://172.17.0.1:8790     # the docker0 gateway, reachable from the website container
KOVA_FUNCTIONS_RUNNER_TOKEN=<contents of /etc/codeskys-functions.token>
```

The runner binds to the docker0 address only, never a public interface. If the website container is not
on the default bridge, bind to that network's gateway instead and allow it in the host firewall.

## Known limits (documented, not hidden)

* Functions have **no outbound network**. Calling an external API from a function needs a filtered egress
  network (an allow-list proxy) — BLOCKED BY INFRASTRUCTURE until one is set up.
* Docker's default seccomp profile and namespaces are the isolation boundary; gVisor (`--runtime runsc`)
  can be added with `CODESKYS_FN_RUNTIME` once installed on the host (not installed today).
* Cold start is a container start (~0.5–1.5 s on the test machine); there is no warm pool.
