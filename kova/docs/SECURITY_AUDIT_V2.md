# Security review — platform upgrade v2

Scope: every change on `feature/platform-upgrade-v2`, plus the existing paths they touch. Reviewed
by reading the code and by tests; **not** an independent third-party review or a penetration test.

## New attack surface and how it is handled

| Surface | Threat | Control | Test |
|---|---|---|---|
| ZIP upload | path traversal, absolute/drive paths, NUL | names validated before writing; `realpath` containment check while writing | `ArchiveSafety.test_traversal…` |
| | symlinks, devices, FIFOs | refused when the archive records a file type | `test_symlinks_refused` |
| | ZIP bombs, lying headers | entry count, per-file, total and ratio limits; bytes counted while writing | `test_zip_bomb…`, `test_lying_headers…` |
| | duplicates / file-vs-folder clashes, encrypted entries | refused | `test_duplicates…` |
| | disk exhaustion | `MAX_CONTENT_LENGTH` (upload limit + 1 MB) refuses bodies before spooling; per-user upload rate limit; artifact retention | `test_size_limit…`, `SsrfExtra` |
| Hosted static sites on the Codeskys origin (`/sites/<slug>/`) | student JS acting with a visitor's Codeskys session (`/api/auth/me` returns the CSRF token) | every response carries `Content-Security-Policy: sandbox …` **without** `allow-same-origin`, so the page runs in an opaque origin: no cookies, no same-origin API reads, no service workers. The dashboard CSP is not applied to these responses (it would drop the sandbox). | `test_upload_publishes_and_serves_with_rules` |
| | `_headers` abuse | `Set-Cookie`, `Content-Security-Policy`, `Content-Encoding`, `Content-Length`, `Transfer-Encoding` blocked; CR/LF refused; sandbox set last | `test_headers_parse_and_block_dangerous` |
| | `_redirects` proxying to internal hosts | 200/404 rewrites must stay inside the site; only `http(s)://` absolute targets for 3xx; no server-side fetch | `test_redirects_parse_and_match` |
| | reading files outside the site | only paths present in the publish manifest are ever opened | `../../t.db` assertion |
| Separate sites domain (`KOVA_STATIC_SITES_DOMAIN`) | — | served without sandbox on its own host; use a **different registrable domain** (e.g. `codeskys.site`) so sites never share cookies with `codeskys.com` | `test_separate_static_domain…` |
| Outgoing webhooks | SSRF to metadata/internal services | HTTPS only; host resolved immediately before *each* delivery; refused if any address is non-global, private, loopback, link-local, multicast, reserved, unspecified or CGNAT; redirects not followed; 10 s timeout | `test_ssrf_and_scheme_rules`, `test_delivery_rechecks_target…`, `SsrfExtra` |
| | forged events | HMAC-SHA256 over `timestamp.body`, secret shown once, stored encrypted | `test_deploy_events_are_signed…` |
| | cross-tenant access | every route loads the project through the owner check | `test_disable_events_filter_delete_and_isolation` |
| Repository analysis | SSRF | requests go only to fixed hosts (api.github.com, gitlab.com, api.bitbucket.org); generic Git URLs refused; rate limited 20/min/user | test_analyzer |
| GitLab/Bitbucket build contexts | context injection into compose | one strict regex for host, path and 40-hex commit; `.`/`..`/empty segments refused in repo path and sub-directory; checked when generating *and* again in `assert_safe_service` | `test_only_pinned_public_git_host_contexts` |
| Logs | secret leakage | values of the project's secret env vars replaced with `[secret:KEY]` at write time and again at read/download; token/key/JWT/private-key/URL-credential patterns redacted | `Redaction`, `test_secret_env_values_never_appear_in_logs` |
| API tokens | over-privileged CI tokens | scopes `full`/`deploy`/`read`; non-full tokens can never reach admin, token, account or billing routes; existing tokens stay `full` | `test_scoped_tokens` |
| Admin metrics | path/infrastructure disclosure | admin-only; no filesystem paths in responses | `test_real_host_numbers…` |
| Config snapshots / compare | secret disclosure | env var **names** only | `test_compare_and_snapshot` |

## Fixed in existing code

* System-subdomain squatting via custom domains (HTTP 500 for the victim slug) — fixed.
* GitLab commit resolution and placeholder commits on real builds — fixed (see tracker).

## Residual risks (accepted or open)

1. ~~**DNS rebinding window** for outgoing webhooks~~ — **closed in V3** (28 Nov 2026): delivery connects
   to the exact address that passed the check, with SNI and certificate verification for the real host
   name (`outhooks.post_pinned`; tests in `test_outhooks.PinnedDelivery`). See `UPGRADE_TRACKER.md`.
2. **Open redirect** from `codeskys.com/sites/<slug>/…` via a student's `_redirects`. Students can
   already host arbitrary pages there; moving uploaded sites to a separate domain removes it.
3. **Path-based sites share the origin's address bar** (`codeskys.com/sites/x`) — phishing risk
   for the brand. Recommendation: enable `KOVA_STATIC_SITES_DOMAIN` on a separate domain and,
   later, stop serving uploads on the main origin.
4. Not covered by this work (unchanged from `FEATURE_STATUS.md`): volumetric DDoS protection,
   dependency/image vulnerability scanning, email verification, an external review.
5. SQLite remains the database; fine for one machine, not for multiple web processes under load.

## Verification

`python -m pytest -q` → 387 passed, 387 subtests (26 Nov 2026). `python -m compileall`, `node --check`
on all changed JS. Browser run of the new screens with no console errors.
