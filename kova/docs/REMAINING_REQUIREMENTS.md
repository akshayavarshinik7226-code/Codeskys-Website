# Remaining requirements — 30 Nov 2026

Everything not yet IMPLEMENTED AND VERIFIED, grouped by what unblocks it. Row-level status is in
`UPGRADE_TRACKER.md` (194 rows: 98 verified locally, 10 implemented but not live-verified, 7 partial,
75 not implemented, 4 blocked by infrastructure; 0 production-verified).

## A. Needs only development (no approval, no infrastructure) — in priority order

1. **CI/CD pipelines** — `codeskys.yml` (install/test/build/scan/deploy stages, variables, secret
   references, approval gate), validation, stage logs, retry/cancel, scheduled pipelines. Stages must run
   in the build path or an isolated runner container, never in the website.
2. **AI gateway (disabled by default)** — provider config (OpenAI-compatible URL + key, encrypted), model
   selection, routing + fallback, per-user metering and plan limits; local model first (Ollama /
   llama.cpp server). AI troubleshooting on top of the existing rule-based `diagnosis.py`; never send
   source code unless the owner turns it on per project.
3. **OpenAPI + SDKs** — add V4 routes to `docs/openapi.json`; Python and JavaScript SDKs generated from
   it; CLI commands for databases, storage, functions, teams, monitoring.
4. **Deployment strategies** — PR previews (GitHub `pull_request` webhook), protected preview URLs (signed
   cookie gate), promotion, approvals (reuse team roles), deployment expiry for previews.
5. **Organizations above teams**, org quotas, shared configuration.
6. **Website analytics** (privacy-preserving, from `site_traffic` + referrer counts).
7. Presets: Go, Rust, Ruby, .NET, Deno, Bun.
8. Uptime probe: pinned-address GET (residual risk in SECURITY_AUDIT).
9. Browser developer tools (editor, file explorer, Git, visual editor) — large; needs isolated
   workspace containers first.

## B. Needs the owner's approval on the VPS (code is ready)

| Step | Unblocks |
|---|---|
| Visual browser check of every V3/V4 screen (Chrome extension or by hand) | the release gate |
| Staging image of this branch; migrations 14 → 24 on a **copy** of production `kova.db` | release |
| Website + gateway release (gateway carries the V3 build-context fix) | everything below in production |
| `infra/dbservice` compose (profiles postgres/mysql/redis/mongo) + firewall ACCEPT rule + bridge port | apps reaching managed databases |
| `infra/storage` Garage + firewall tcp 3900 | apps reaching object storage |
| `infra/functions` runner service + token | functions in production |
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
