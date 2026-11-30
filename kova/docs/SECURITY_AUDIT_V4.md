# Codeskys security audit — V4 (30 Nov 2026)

Supersedes `SECURITY_AUDIT_V2.md` (kept for history). Scope: the V3 + V4 code on branch
`feature/platform-upgrade-v4`. Method: code review while building each module, plus a test for every
boundary listed as "verified". Nothing here has been penetration-tested or checked on the live VPS.

## Fixed or added in V3/V4 (with tests)

| # | Area | Finding / control | Evidence |
|---|---|---|---|
| 1 | Outgoing webhooks | DNS rebinding: resolve once, check every address, connect to that address with SNI + hostname check | test_outhooks (real TLS handshake) |
| 2 | Build contexts | `https://github.com/…#` strings with `..`, unpinned refs or option-like text accepted by composegen + gateway → `is_pinned_context` | test_coolifygw, test_composegen |
| 3 | Live sites | Open redirect from the Codeskys origin via `_redirects` → external targets only on the site's own subdomain | test_upload_rules |
| 4 | Project authorization | Owner-or-admin checks replaced by one role check (`teams.project_role`) on every project, deployment, database, bucket, function, webhook, form, monitoring and sharing route; non-members get the same 404 as a missing project | test_teams.test_outsider_sees_nothing (9 resource kinds), role tests |
| 5 | Shared projects | Viewers could have received the deploy-hook URL (it starts deployments) → hidden below developer; secret reveal needs developer; deletes of data resources need admin | test_viewer_reads_but_cannot_change_or_see_secrets |
| 6 | Invitations | Bound to the invited email, 7-day expiry, token stored as SHA-256, accept refused for other accounts; admins cannot grant admin | test_invitations_bind_to_the_invited_email_and_expire |
| 7 | Sessions | Cookie sessions could not be revoked → server-side session rows; revocation, sign-out-others, password change ends other sessions; a revoked cookie is refused even if replayed | test_mfa.Sessions |
| 8 | Bug found while testing #7 | Dropping a revoked session cleared the CSRF token just issued, breaking the next sign-in → only identity keys are removed | test_revoke_others_and_password_change |
| 9 | MFA | TOTP (RFC 6238 vectors), encrypted secret, replayed time steps refused, 5 tries per pending sign-in, hashed single-use recovery codes, disable needs password + code, admin reset audited | test_mfa |
| 10 | Image endpoint | Only paths of the same site (no URLs, `//`, traversal), extension allow-list, 20 MB / 40 MP caps (decompression bombs refused), width/quality ladders so the cache cannot be flooded, new variants rate-limited | test_siteperf |
| 11 | Form uploads | Extension allow-list, per-file and per-project caps, random names outside every site, download only for project members as `application/octet-stream` attachment with `nosniff` + sandbox CSP | test_form_files |
| 12 | Form notifications | Recipients limited to people with access to the project → a public form cannot relay mail to arbitrary addresses; 30 mails per form per hour | test_notify_only_people_with_access |
| 13 | Reports | CSV formula injection (`=`, `+`, `-`, `@`) escaped in cohort reports | test_report_escapes_spreadsheet_formulas |
| 14 | Reviewer access | Institution staff get **viewer** on submitted projects only, never write; not listed in their project list | test_submission_is_verified_reviewed_and_reported |
| 15 | Metrics ingestion | `/api/internal/metrics` exempt from CSRF but needs a bearer token (constant-time compare); without the token configured it refuses everything | test_monitor |
| 16 | Uptime probes | Private/internal targets refused (same SSRF check as webhooks) | test_private_targets_are_refused_by_default |
| 17 | Functions | Fresh container per invocation: no network, read-only root, `nobody`, cap-drop ALL, memory/CPU/pids/time limits; secrets never logged | test_functions RealRunner (real containers) |
| 18 | Managed databases | Restricted role per tenant, CONNECT revoked from PUBLIC, connection limits, quota → read-only → suspend; tenants cannot see each other | Real* tests against PostgreSQL 16, MariaDB 11.4, MySQL 8.4, Redis 7, MongoDB 7 (30 Nov) |
| 19 | Backups | Fernet-encrypted chunks; tampering, truncation and wrong key detected; restore only into an empty folder, unsafe tar paths refused | test_platform_backup, test_dbbackup |
| 21 | Uptime probes | DNS rebinding: the probe resolved twice → it now connects to the checked address (`outhooks.request_pinned`) | test_probe_connects_to_the_checked_address_only |
| 20 | Billing enforcement | Limits refuse with a visible reason; nothing fails silently; bandwidth is never cut off | test_entitlements |

## Added 30 Nov (afternoon)

| # | Area | Control | Evidence |
|---|---|---|---|
| 22 | Pipelines | Commands only on the host runner: container as nobody, cap-drop ALL, read-only root, memory/CPU/pids limits, `--pull never` (operator-pulled images only), image names validated, tar entries escaping the workspace dropped (absolute, `..`, backslash, drive letters — a Windows-only escape was found and fixed), secrets masked in logs, fork pull requests never run | test_pipelines (real Docker) |
| 23 | Pipelines | Production deploy approval needs a project admin; viewers cannot start, approve or download artifacts | test_pipelines |
| 24 | AI gateway | Off by default; `/api/ai/v1` accepts only hashed project keys (no session → no CSRF exposure); provider keys encrypted and never returned; logs in prompts redacted with the project's secrets; source code only when pasted into a request; token, key, provider and platform spending limits | test_aigateway |
| 25 | Volumes | Named volumes only (no host paths), mount paths limited to data folders, deletion protected + typed name, host agent removes only listed `csv-*` volumes not used by any container and acts only on an explicit `ok: true` list | test_volumes |
| 26 | Dashboard | Secret dialogs (recovery codes, temporary passwords, rotated keys) closed immediately after opening — the old key was already revoked when the new secret vanished | browser_v4.py; fixed in `confirmModal` |
| 27 | Billing | Build-minute enforcement off (report-only) by default; impact report before enforcing | test_entitlements |

## Residual risks (not fixed)

| Risk | Severity | Why open / what is needed |
|---|---|---|
| No dependency / image / secret-history scanning in builds | Medium | Trivy + Syft on the build server (BLOCKED BY INFRASTRUCTURE); pipelines can run `npm audit` / `pip-audit` scan stages today |
| Pipeline network | Medium | jobs with network can reach the host unless the README's firewall rule is installed on the VPS |
| Volume size is a measured quota, not a hard limit | Low | XFS project quotas on the VPS |
| No gVisor / seccomp profile for customer containers | Medium | runtime choice on the VPS |
| No egress filtering for customer apps | Medium | firewall policy on the VPS |
| Temporary passwords from bulk import are shown once to the institution admin | Low (by design) | a set-password email flow would be better |
| Invitation mail is sent synchronously in the request | Low | move to the job queue (20 s SMTP timeout) |
| Restore reads the whole backup into memory | Low | streaming restore |
| SQLite single node: no HA for the control plane | Medium | documented limitation |
| DDoS protection | — | BLOCKED BY INFRASTRUCTURE (upstream provider) |
| New V4 screens not browser-tested | — | XSS review was by reading: all user text goes through `esc()`; a browser pass is still required |

## Not re-checked in V4

Items 1–5 of `SECURITY_AUDIT_V2.md` other than those above are unchanged; see that file.
