# Remaining requirements — 30 Nov 2026

Everything not yet IMPLEMENTED AND VERIFIED, grouped by what unblocks it. Row-level status is in
`UPGRADE_TRACKER.md` (205 rows: 126 verified locally, 14 implemented but not live-verified, 10 partial,
51 not implemented, 4 blocked by infrastructure; 0 staging- or production-verified).

## A. Needs only development (no approval, no infrastructure) — in priority order

1. Python and JavaScript SDKs from `docs/openapi.json` (+ request/response schemas); CLI commands for
   pipelines, volumes, AI, teams, monitoring; tested against a running local instance.
2. Test for the GitHub `pull_request` webhook → pipeline path; GitLab merge-request pipelines.
3. Redis-backed queues for customer apps; optional RabbitMQ.
4. Organizations above teams, organization quotas and billing, shared configuration.
5. Website analytics (visitors, referrers) from Codeskys-served traffic.
6. Presets: Go, Rust, Ruby, .NET, Deno, Bun (Dockerfile path works meanwhile).
7. Browser developer workspace (editor, file explorer, Git, live preview) — needs isolated workspace
   containers; the pipeline runner is the starting point for that isolation.
8. Template catalogue with versions and one-click deploy (starter repos exist via assignments).

## C2. Needs a staging Coolify (decision logic can be built locally, behaviour cannot be verified)

Health-checked replacement, blue-green, canary, rolling, traffic splitting, PR preview deployments with
protected URLs and expiry, application sleep/wake, image retention and cleanup.

## B. Needs the owner's approval on the VPS (code is ready)

| Step | Unblocks |
|---|---|
| Visual browser check of every V3/V4 screen (Chrome extension or by hand) | the release gate |
| Staging image of this branch; migrations 14 → 24 on a **copy** of production `kova.db` | release |
| Website + gateway release (gateway carries the V3 build-context fix) | everything below in production |
| `infra/dbservice` compose (profiles postgres/mysql/redis/mongo) + firewall ACCEPT rule + bridge port | apps reaching managed databases |
| `infra/storage` Garage + firewall tcp 3900 | apps reaching object storage |
| `infra/functions` runner service + token | functions in production |
| `infra/pipelines` runner + its firewall rule; `KOVA_PIPELINE_IMAGES` pulled | pipelines in production |
| `infra/volumes` agent (sync every 10 min) | volume sizes, removal, backups |
| An AI provider (local Ollama costs nothing) + `KOVA_AI_GATEWAY=1` | AI features |
| `manage.py build-minutes-impact` on a sanitized production copy | deciding on build-minute enforcement |
| `infra/metrics/collector.py` systemd service + `KOVA_METRICS_INGEST_TOKEN` | container metrics + resource alerts |
| `infra/platform` + `infra/dbservice` backup timers, key files copied off the server, off-site target | DR in production; then one restore drill on staging |
| Docker `default-address-pools` (31 pools exhausted once) | multi-service apps at scale |

## C. Needs infrastructure that does not exist yet

* Persistent application volumes with quotas/snapshots (Coolify volume API + disk quota on the VPS).
* BuildKit / dependency caching on the build server; image scanning (Trivy), SBOM (Syft).
* Blue-green / canary / rolling / traffic splitting (second app slot or a second server).
* Multi-server scheduling, node agents, load balancing (a second server).
* Global CDN / edge runtime (a CDN provider and DNS delegation).
* gVisor/seccomp runtime and egress filtering for customer containers.

## D. Needs external configuration

* GitHub App OAuth secret (private repositories).
* An OIDC / SAML provider (enterprise SSO).
* SMTP (already configured in production for sign-up codes; needed for invitations and form mail).
* An AI provider (optional; the gateway stays off without one).

## Tests not executed in V4

Browser E2E of any screen; real framework builds (the 19 Nov 46/46 set) after the V2–V4 changes;
GitLab/Bitbucket builds; Garage real tests (last run 29 Nov, not re-run after the 30 Nov role change);
staging load test for 20,000 registered students; any production or VPS command.
