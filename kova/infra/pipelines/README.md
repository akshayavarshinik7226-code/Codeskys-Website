# Pipeline runner (host service)

Runs CI/CD jobs from `codeskys.yml` in locked-down containers. Optional: without it the website shows
pipelines as unavailable. **Owner approval needed before installing on the VPS.**

1. Pull the images you allow (the runner never pulls): `docker pull node:20-alpine python:3.12-slim ...`
   and list them in the website's `KOVA_PIPELINE_IMAGES` (comma-separated).
2. `sudo mkdir -p /opt/codeskys-infra/pipelines /var/lib/codeskys-pipelines && sudo cp runner.py /opt/codeskys-infra/pipelines/`
3. Token: `python3 -c "import secrets;print(secrets.token_urlsafe(32))"` → `/etc/codeskys/pipelines.env` as
   `CODESKYS_PIPELINE_TOKEN=...` (and optionally `CODESKYS_PIPELINE_SLOTS=2`).
4. `sudo cp codeskys-pipelines.service /etc/systemd/system/ && sudo systemctl enable --now codeskys-pipelines`
5. Website: `KOVA_PIPELINES_RUNNER_URL=http://172.17.0.1:8791`, `KOVA_PIPELINES_RUNNER_TOKEN=<same token>`.
6. **Firewall (required):** the runner creates the Docker network `codeskys-pipelines` (no inter-container
   traffic). Drop traffic from its subnet to the host and to the other Docker networks, e.g. with the
   existing `codeskys-student-fw` chain: `iptables -I DOCKER-USER -s <subnet> -d 172.16.0.0/12 -j DROP` and
   an INPUT rule dropping that subnet to the host's own ports. Without this, a job could reach host-local
   services. `docker network inspect codeskys-pipelines` shows the subnet.

Resource use: each job container gets the job's `memory_mb` (128–4096) and `KOVA_PIPELINE_CPUS` (1.0)
CPUs; `CODESKYS_PIPELINE_SLOTS` caps concurrent jobs on the host. Dependency caches are Docker volumes
`codeskys-pl-cache-p<project>`; remove them with `docker volume rm` when a project is deleted (listed by
`docker volume ls --filter name=codeskys-pl-cache-`).
