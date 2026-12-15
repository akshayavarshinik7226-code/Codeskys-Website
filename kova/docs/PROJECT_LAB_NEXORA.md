# Project Testing Lab — NEXORA master package (verification report)

Date: 15 Dec 2026 · local Codeskys (http://127.0.0.1:5000), local Docker engine 29.8.0 · no Bluehost, no DNS change.

## Source

| Item | Value |
|---|---|
| Archive | `Downloads/nexora-master-PRIVATE (1).zip` (identical to `nexora-master-PRIVATE.zip`) |
| Size / SHA-256 | 4,687,075 bytes · `beece1d674b3a935940870ce538d315c1a1db37c0c5fa6981756dd91ec5fe00a` |
| Untouched copy | `kova/instance-local/project-lab/nexora/original/` (read-only; `instance-local/` is git-ignored) |
| Contents | 7 Python scripts, 10 CSV tables + 2 JSON answer keys, 109 Markdown documents (128 files, 21.6 MB unpacked) |

## What Nexora is

An **owner-side command-line toolkit**, not a web application. `OWNER_BLUEPRINT.md` §7: *"The finished master
solution (working code for all 20 tasks, the real gateway, services and dashboard) is not built yet."* The
scripts (standard library only, Python 3.12) are:

| Script | Role | Arguments |
|---|---|---|
| `gen_reference_pack.py` | seeded generator of the fictional company dataset + private answer keys | `<pack_dir> <private_dir>` |
| `build_hub_content.py` | Hub packs and the reference-pack ZIP | `<reference_pack_dir> <private_dir> <out_dir>` |
| `gen_kit.py` | writes the Candidate Kit (installs the three release tools into it) | `<out_dir>` |
| `check_kit.py` | proves the kit contains nothing private (`KIT IS SAFE`) | `<kit> <priv>` |
| `release_build_src.py` | lossless release of exactly 52,428,800 bytes | `--project-dir --out` |
| `release_verify_src.py` | per-file SHA-256 verifier | `release --project-dir` |
| `release_extract_src.py` | verified extraction | `release --into` |

Missing for a *web* deployment: the master solution itself (gateway, services, dashboard), which the
blueprint says is not built. Nothing else is missing to run the toolkit.

## Root cause of "This project has no web application to run"

**Platform defect (fixed).** Upload readiness (`kova/readiness.py`) had two outcomes for source code: build a
web app, or publish a static site. Python scripts without a web entry point fell through to a refusal, and the
only alternative offered was document hosting. Codeskys never checked whether the scripts are executable and
had no way to run a batch / command-line project.

**Not a project defect.** In the master package the release tools are named `release_*_src.py`;
`release_extract_src.py` calls `verify_release.py` next to itself, a name that exists only inside the generated
Candidate Kit. The tools are therefore run from the kit, as designed. No Nexora file was modified.

## Platform corrections

| File | Change |
|---|---|
| `kova/pyjobs.py` (new) | `ast` analysis (entry points, `sys.argv` / `argparse` / `Usage:` arguments, third-party imports), plan proposal, plan validation (only `python` + a script under `src/` or `out/`, no absolute or `..` paths), isolated runner, file manifest with SHA-256, host-side acceptance checks, owner-only results API |
| `kova/readiness.py` | `_job()`: executable Python scripts → `kind: job`, `deploy_as: job` (modules without entry points are still refused) |
| `kova/uploads.py` | `_queue_upload(..., job=True)` → `deployments.provider = 'job'` |
| `kova/engine.py` | `JOB` provider dispatch to `pyjobs.run_job`; expiry removes job results |
| `kova/projects.py` | `is_job` in the project payload; no "live URL" for a job |
| `kova/static/js/results.js` (new) | Application Results Studio: Run summary, Generated files (CSV table / JSON / text / ZIP preview, private-file reveal), Execution logs, Acceptance checks, Job plan editor + Run job now |
| `kova/static/js/app.js`, `templates/app.html`, `static/css/app.css` | Results in the project menu; "View results" instead of "Visit Live Site" for jobs |
| `tests/test_pyjobs.py` (new) | 15 regression tests (classification of Nexora-like, wrapped and library-only archives, analysis, plan validation, check evidence, private-file guard, upload routing, cross-account isolation) |

## Isolation

`docker run --network none --memory 512M --memory-swap 512M --cpus 0.5 --pids-limit 256 --cap-drop ALL
--security-opt no-new-privileges --read-only --tmpfs /tmp --user 1000:1000 python:3.12-slim`, per-step and
1,800 s total limits. The source is a fresh copy per run (`instance-local/jobs/<project>/run-<id>/src`);
the uploaded archive is never changed. Results are served only to signed-in project members
(`/api/deployments/<id>/results`); `/live/nexora-master/` answers **404** and the results API answers **401**
without a session. Files that look private (answer keys, secrets) are shown only after an explicit reveal.

## Execution command (owner-approved plan)

Saved in Codeskys (`instance-local/jobs/<project>/plan.json`; source copy in
`instance-local/project-lab/nexora/nexora.job-plan.json`):

```
python src/scripts/gen_reference_pack.py out/reference_pack out/private
python src/scripts/build_hub_content.py out/reference_pack out/private out/hub_content
python src/scripts/gen_kit.py out/candidate_kit
python src/scripts/check_kit.py out/candidate_kit out/private
python out/candidate_kit/scripts/build_release.py --project-dir out/candidate_kit --out out/nexora-release.zip
python out/candidate_kit/scripts/verify_release.py out/nexora-release.zip --project-dir out/candidate_kit
python out/candidate_kit/scripts/extract_release.py out/nexora-release.zip --into out/deploy
```

## Runs

| Run | Plan | Result |
|---|---|---|
| Deployment 12 | Codeskys proposal (no plan yet) | 4 steps passed; step 5 failed: `can't open file '/job/src/scripts/verify_release.py'` (the tools must run from the kit) — recorded, not hidden |
| Deployment 13 | owner plan above | **READY — 7/7 steps exit 0, 8/8 checks PASS**, 239 files (75.9 MB), 1 min 19 s |
| Deployment 19 (`nexora`, 15 Dec) | old proposal | 4 steps passed; step 5 ran `src/scripts/release_extract_src.py` in place → `can't open file '/job/src/scripts/verify_release.py'` (and the release had packed the whole job folder) |
| Deployment 22 (`nexora`, same upload, 16 Dec) | **new proposal, no owner plan** | **READY — 7/7 steps exit 0, 2/2 platform checks PASS**: `KIT IS SAFE`, `RELEASE IS VALID` (49 files, every checksum), 52,428,800 bytes, extracted with `.release_sha256` = archive SHA-256; reference pack 118/118 files and both answer-key files identical to the shipped copies; 239 files (75.9 MB), 1 min 22 s |

### Planner fix (16 Dec 2026)

The proposal is now built from what the scripts say, with no project names in the engine (`kova/pyjobs.py`):
`find_installs` detects a script copying another uploaded script to a new path (`gen_kit.py`: `release_*_src.py` →
`scripts/*_release.py`) and the plan runs the **installed copy** after its installer; output options with defaults
(`--out`, `--into`) write under `out/`; `--project-dir` gets the folder the tool belongs to; a positional argument named
like an archive another step writes (`release` ↔ `nexora-release.zip`) receives it; steps are ordered by data
dependencies and by "runs a sibling script" (extract runs verify → verify first). `preflight` refuses a plan before
anything runs when a script is missing or an uploaded template is run in place; the job script corrects a wrong path
only when exactly one file has that name (recorded), otherwise stops with the reason; `archive_valid` checks every
archive the plan writes (CRC, safe paths, manifest SHA-256); `POST /api/projects/<slug>/job/run {"from_step": n}`
(Results → "Retry from step n") reuses the outputs of steps that passed with identical commands.
Tests: `tests/test_pyjobs_planning.py` (a differently named multi-stage project, executed end to end).

Acceptance checks of deployment 13 (evidence recorded by Codeskys):

1. Reference Pack reproduced exactly — 118 files identical to `reference_pack_source` (SHA-256 per file)
2. Answer keys reproduced exactly — `answer_keys.json` sha256 `13b88be4c3379215…` both sides
3. Incident keys reproduced exactly — `incidents.json` sha256 `e90dc1410a31d1eb…` both sides
4. Hub reference pack archive built — `out/hub_content/nexora-reference-pack.zip`
5. Candidate Kit contains nothing private — `check_kit.py` printed `KIT IS SAFE`
6. Release is exactly 50 MB — 52,428,800 bytes
7. Release verifies — `RELEASE IS VALID` (49 files, every checksum matches), release sha256 `da0cc4c6…5147`
8. Release extracted with checksum record — `out/deploy/.release_sha256`

Results: http://127.0.0.1:5000/#/projects/nexora-master/results (sign in as the local administrator).

Reproduce: `.venv\Scripts\python.exe tools\project_lab.py upload "<zip>" "Nexora Master"`, then
`tools\project_lab.py plan nexora-master instance-local\project-lab\nexora\nexora.job-plan.json` and
`tools\project_lab.py run nexora-master`.

## Not done / limits

- The Nexora *master solution* (20-task gateway, services, dashboard) does not exist in the archive, so there is
  no Nexora web interface to show. The Hub worker referenced in the blueprint is not in the package either.
- The license guard is part of the generated kit (shared/ code); this toolkit has no license validation of its
  own to run. It was not changed or bypassed.
- The proposed plan for an unknown project is a heuristic (folder names from argument names); owners review and
  save the plan in Results → Job plan. Only `python` steps are allowed.
