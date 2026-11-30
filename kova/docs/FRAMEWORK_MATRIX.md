# Framework compatibility matrix (v2, 26 November 2026)

> **30 November 2026 (afternoon), real re-run:** `tests/e2e/framework_builds.py` → 13/15 pass; **Streamlit and Gradio
> fail** (details in TEST_RESULTS_V4.md). Until fixed, do not claim those two as working.
>
> **30 November 2026 — V4:** no framework preset changed in V3/V4 and the real builds below were **not
> re-run** after the V2–V4 merges (Docker builds of the 46-case set need a staging run). New in V4 for
> uploaded/static sites: Brotli/gzip and `/_codeskys/image` (see `UPGRADE_TRACKER.md` §7).


Columns: **Detected** — analyzer test fixture recognises it · **Build path** — how Codeskys would
build it · **Commands run** — the generated install/build/start commands were executed for real ·
**Container built + served** — real image build and hardened container answering HTTP 200 with the
app's marker (`tests/e2e/framework_builds.py`) · **Live** — deployed through Coolify on the VPS.

| Framework | Detected | Build path | Commands run | Container built + served | Live on Coolify |
|---|---|---|---|---|---|
| Static HTML | yes | preset (nginx-unprivileged) / **ZIP static hosting** | ZIP: yes (tests + browser) | per owner run 6 Nov | not yet |
| React (Vite) | yes | preset | — | per owner run | not yet |
| Create React App | yes | preset | — | per owner run | not yet |
| Vue | yes | preset | — | per owner run | not yet |
| Nuxt | yes | preset | — | per owner run | not yet |
| SvelteKit | yes | preset | — | per owner run | not yet |
| Angular | yes (reads angular.json outputPath) | preset | — | per owner run | not yet |
| Astro | yes | preset | — | per owner run | not yet |
| Gatsby | yes | preset | — | per owner run | not yet |
| Next.js | yes | preset | — | per owner run | not yet |
| Node.js / Express | yes (port from `.listen()`) | preset | — | per owner run | not yet |
| Flask | yes (finds `x = Flask(`) | preset | — | per owner run | not yet |
| Django | yes (finds wsgi module) | preset | — | per owner run | not yet |
| Dockerfile | yes (EXPOSE → port) | own Dockerfile + buildpolicy | — | per owner run | not yet |
| **FastAPI** (new) | yes (finds `x = FastAPI(`) | preset (python 3.12) | **yes — HTTP 200, marker** | pending (Docker Hub blocked here) | not yet |
| **Streamlit** (new) | yes | preset | **yes — HTTP 200** (UI renders client-side) | pending | not yet |
| **Gradio** (new) | yes | preset | **yes — HTTP 200, marker** | pending | not yet |
| **NestJS** (new) | yes | preset (node) | **yes — HTTP 200, marker** | pending | not yet |
| **Vite, any UI library** (new) | yes | preset (static) | **yes — built dist/index.html** | pending | not yet |
| Go | yes | **Dockerfile required** | — | — | — |
| Rust | yes | Dockerfile required | — | — | — |
| PHP / Laravel | yes | Dockerfile required | — | — | — |
| Java / Spring Boot | yes | Dockerfile required | — | — | — |
| Ruby / Rails | yes | Dockerfile required | — | — | — |
| ASP.NET Core | yes | Dockerfile required | — | — | — |
| Jupyter notebooks | yes | **unsupported** (convert to Streamlit/Gradio) | — | — | — |
| Docker Compose (multi-container) | yes (lists services) | **unsupported**: one container per project | — | — | — |
| Background workers / cron | reported as a note | unsupported | — | — | — |

"Commands run" was done on 26 Nov 2026 in the Codeskys build sandbox with
`tests/e2e/preset_commands_host.py` (real `pip`/`npm` installs, real servers, host — not a
container). "Per owner run" refers to the 19/19 container pass recorded in `FEATURE_STATUS.md`
(6 Nov) for the 14 original presets; it was not repeated here because Docker Hub is not reachable
from this sandbox.

**To complete the matrix on a machine with Docker:**

```bash
cd kova
python tests/e2e/framework_builds.py            # all 18 presets: real image build + hardened container
python tests/e2e/framework_builds.py fastapi streamlit gradio nestjs vite
```

Detection without a build path is never presented as support: the dashboard shows the reason and
what to add.
