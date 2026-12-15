# Codeskys feature parity and implementation status

This is the current engineering baseline for the Netlify-level programme. It records only
capabilities supported by the source code or verified infrastructure; a UI card is not treated
as an enabled feature by itself. Netlify's model separates production deploys, deploy previews,
branch deploys and preview servers, and supports context-specific build configuration. Codeskys
maps those concepts only where its current single-VPS isolation and Coolify transport can safely
provide them.

Source references: [Netlify deploy overview](https://docs.netlify.com/deploy/deploy-overview/),
[Deploy Previews](https://docs.netlify.com/deploy/deploy-types/deploy-previews/), and
[build configuration](https://docs.netlify.com/build/configure-builds/overview/).

Status vocabulary: `STAGED` means implemented and locally verified but not released; `LIVE` means
released and live-verified; `HOST READY` means the supporting service exists but website code is
not released; `PARTIAL` means only a safe subset is implemented; `NOT BUILT` means no candidate-facing
capability should be advertised.

| Capability | Netlify purpose | Codeskys status | Evidence / remaining work |
|---|---|---|---|
| Production deploys | Build and publish an immutable version | LIVE / STAGED upload readiness changes | Simulator, Coolify adapter, static publisher and upload readiness tests; live Coolify tests are limited to recorded V5 QA. |
| Deploy previews | Isolated reviewable deploy before production | PARTIAL | Preview target/history exists; independent Coolify preview lifecycle, access control and promotion remain. |
| Branch deploys | Stable deploy context for a branch | PARTIAL | Target support exists; provider/webhook wiring and live verification remain. |
| Preview testing | Verify availability, HTTP and browser behavior | STAGED | Local browser E2E exists; project-scoped live preview test runner remains. |
| File build configuration | Base/root, install/build/start/publish settings | STAGED | `projectscan`, `readiness`, Dockerfile generation and root selection are tested. |
| Monorepos | Select an app inside a repository | STAGED | Nested application detection and candidate roots are covered by readiness tests. |
| Framework adapters | Build supported web frameworks | STAGED | Framework matrix and local container tests; remaining framework rerun is tracked in V5. |
| Upload deployment | Deploy a finished site or supported source archive | STAGED | Readiness gates deployment before project/deployment creation; 85 targeted tests. |
| Documentation-only uploads | Publish docs only by explicit choice | STAGED | Sandboxed preview, confidentiality confirmation and docsite renderer. |
| Build lifecycle | Logs, queue, retry, cancellation, expiry | LIVE / PARTIAL | Durable queue and deployment state machine are implemented; full 20-stage verification is not yet complete. |
| Runtime health | Do not mark ready until app responds | PARTIAL | Coolify readiness probe exists; public DNS/HTTPS verification needs a complete live run per preview. |
| Logs and diagnostics | Searchable build/runtime failure details | STAGED | Redaction, log search/download and rule-based diagnosis exist; runtime log collector remains limited. |
| CI/CD pipelines | Triggered, staged jobs with approval gates | LIVE / STAGED | Pipeline runner and `codeskys.yml` support are implemented; more live repository deliveries remain. |
| Build runners | Leased workers, retries and resource limits | HOST READY / LIVE | VPS runners, memory caps and re-pull fix recorded in V5 tracker. |
| Managed databases | Tenant-scoped DB lifecycle and connectivity | LIVE | PostgreSQL/pgvector, MySQL, MariaDB, Redis and Mongo services were live-QA tested and cleaned up. |
| Object storage | Buckets, signed URLs and lifecycle | LIVE | Garage endpoint and signed PUT/GET were live-QA tested. |
| Persistent volumes | Durable app data across redeploys | STAGED | Volume agent and compose support exist; live Coolify persistence test remains. |
| Functions | Isolated invocation runtime | HOST READY / LIVE | Function runner and live invocation QA recorded; broader schedule/event lifecycle remains. |
| Monitoring | Uptime, metrics, incidents and status page | LIVE / PARTIAL | Collector, uptime and status components exist; request analytics and traces remain. |
| Security | Isolation, secrets, scans and controls | PARTIAL | Archive/build/runtime isolation and secret handling are implemented; Gitleaks/Trivy/OSV pipeline integration remains. |
| Domains and HTTPS | Custom domains and certificate health | PARTIAL | Domain records and verification exist; wildcard/certificate edge behavior needs continued live verification. |
| Forms | Submission endpoints and inbox | LIVE | Forms, validation, attachments, rate limits and CSV export are implemented and tested. |
| Teams and collaboration | RBAC, invites and project sharing | LIVE | Team/project roles and institution workflows are tested. |
| Billing | Plans, checkout, webhooks and history | PARTIAL | Razorpay test-mode integration exists; no real payment was initiated and provider sandbox verification needs owner keys. |
| Browser workspace/editor | Edit source and run authorized terminal | NOT BUILT | Must not be represented as available until isolated workspaces exist. |
| Global CDN/WAF | Distributed edge delivery and managed protection | INFEASIBLE HERE | Single VPS can provide caching/compression/routing only; no global CDN or managed WAF claim. |

## Permanent upload classification rule

Readiness runs before project or deployment creation. A one-document specification is classified as
`documentation`, has no `deploy_as` value, and is refused with missing-source guidance. A valid app
with documentation/data beside it is classified from the app markers and can proceed. Nested wrapper
folders and one-level nested ZIPs are normalized before detection. The platform never executes a
document as if it were application code and never generates a fake application from requirements.

## Release gate

The current branch is not a production release. Required before cutover: isolated staging build,
database backup/migration rehearsal, live browser QA with temporary accounts, external HTTPS checks,
resource measurement, rollback rehearsal, and owner approval.
