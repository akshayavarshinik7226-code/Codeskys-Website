"""Project analysis engine: what is in a repository and how Codeskys would deploy it.

Pure functions over a *file map* (``{relative_path: text or None}``), so the same
analysis runs on a GitHub/GitLab/Bitbucket tree fetched over the API and on an
uploaded ZIP that was extracted safely. Nothing here executes repository code.

The analysis is honest about what Codeskys can do:

* ``deploy_path = "preset"``  — a Codeskys build preset exists and its generated
  Dockerfile has been exercised by ``tests/e2e/framework_builds.py``.
* ``deploy_path = "dockerfile"`` — the repository ships its own Dockerfile, which is
  built after ``buildpolicy`` checks it.
* ``deploy_path = None`` — detected, but there is no supported build path. The
  ``reason`` says what the student must add (usually a Dockerfile).

Ambiguous results (several apps in one repository, two frameworks in one folder,
missing start files) set ``needs_confirmation`` instead of guessing silently.
"""
from __future__ import annotations

import json
import posixpath
import re

from .gitinfo import FRAMEWORKS

# Files whose *contents* the analysis needs. Remote fetchers only download these.
MANIFESTS = (
    "package.json", "requirements.txt", "pyproject.toml", "Pipfile", "manage.py", "go.mod", "Cargo.toml",
    "composer.json", "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "Dockerfile",
    "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", ".nvmrc", ".node-version",
    ".python-version", "runtime.txt", ".env.example", ".env.sample", ".env.template", "Procfile",
    "pnpm-workspace.yaml", "angular.json", "netlify.toml", "_redirects", "_headers",
)
ENTRY_CANDIDATES = ("app.py", "main.py", "server.py", "wsgi.py", "application.py", "streamlit_app.py",
                    "index.js", "server.js", "app.js", "main.js", "src/index.js", "src/server.js",
                    "src/main.ts", "src/index.ts")
LOCKFILES = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm",
             "bun.lockb": "bun", "bun.lock": "bun"}
SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", ".next", ".nuxt", ".output", "__pycache__",
             ".venv", "venv", "env", "target", "coverage", ".svelte-kit", ".cache", "public/build"}
MAX_DEPTH = 3
SUPPORTED_NODE = ("18", "20", "22")
SUPPORTED_PYTHON = "3.12"

NODE_DB = {"pg": "postgresql", "postgres": "postgresql", "mysql": "mysql", "mysql2": "mysql",
           "mongoose": "mongodb", "mongodb": "mongodb", "redis": "redis", "ioredis": "redis",
           "sqlite3": "sqlite", "better-sqlite3": "sqlite", "@prisma/client": "prisma",
           "sequelize": "sql (sequelize)", "typeorm": "sql (typeorm)", "knex": "sql (knex)"}
PY_DB = {"psycopg2": "postgresql", "psycopg2-binary": "postgresql", "psycopg": "postgresql",
         "asyncpg": "postgresql", "pymysql": "mysql", "mysqlclient": "mysql", "pymongo": "mongodb",
         "motor": "mongodb", "redis": "redis", "sqlalchemy": "sql (sqlalchemy)"}

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9_.\-\[\]]+)")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
_PORT_JS = re.compile(r"(?:\.listen\(\s*|PORT\s*(?:\|\||\?\?)\s*)(\d{2,5})")
_PORT_PY = re.compile(r"port\s*=\s*(\d{2,5})")
_EXPOSE = re.compile(r"^\s*EXPOSE\s+(\d{2,5})", re.M | re.I)
_FLASK_APP = re.compile(r"^(\w+)\s*=\s*Flask\(", re.M)
_FASTAPI_APP = re.compile(r"^(\w+)\s*=\s*FastAPI\(", re.M)


# ---------------------------------------------------------------- helpers

def _norm(path: str) -> str:
    p = posixpath.normpath((path or "").replace("\\", "/"))
    while p.startswith("./"):
        p = p[2:]
    return "" if p in (".", "/") else p.lstrip("/")


def _json(text):
    try:
        value = json.loads(text or "")
        return value if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None


def _req_names(text: str) -> set:
    names = set()
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = _REQ_NAME.match(line)
        if m:
            names.add(m.group(1).split("[", 1)[0].lower().replace("_", "-"))
    return names


def _pyproject_names(text: str) -> set:
    """Dependency names from PEP 621 ``dependencies = [...]`` and Poetry tables."""
    names = set()
    text = text or ""
    for block in re.findall(r"dependencies\s*=\s*\[(.*?)\]", text, re.S):
        for item in re.findall(r"[\"']([^\"']+)[\"']", block):
            m = _REQ_NAME.match(item)
            if m:
                names.add(m.group(1).split("[", 1)[0].lower().replace("_", "-"))
    poetry = re.search(r"\[tool\.poetry\.dependencies\](.*?)(?:\n\[|\Z)", text, re.S)
    if poetry:
        for line in poetry.group(1).splitlines():
            m = re.match(r"\s*([A-Za-z0-9_.-]+)\s*=", line)
            if m and m.group(1).lower() != "python":
                names.add(m.group(1).lower().replace("_", "-"))
    return names


def _env_keys(text: str) -> list:
    keys = []
    for line in (text or "").splitlines():
        m = _ENV_LINE.match(line)
        if m and m.group(1) not in keys:
            keys.append(m.group(1))
    return keys[:100]


def _node_major(raw: str) -> str | None:
    m = re.search(r"(\d{1,2})", raw or "")
    return m.group(1) if m else None


def _compose_services(text: str) -> list:
    """Top-level service names from a compose file without a YAML dependency."""
    services, inside = [], False
    for line in (text or "").splitlines():
        if re.match(r"^services\s*:\s*$", line):
            inside = True
            continue
        if inside:
            if re.match(r"^\S", line):
                break
            m = re.match(r"^  ([A-Za-z0-9._-]+)\s*:\s*$", line)
            if m:
                services.append(m.group(1))
    return services


def candidate_dirs(paths) -> list:
    """Folders (relative, '' = root) that look like the root of an application."""
    markers = set(MANIFESTS) | {"index.html", "manage.py"} | set(LOCKFILES)
    dirs = set()
    for raw in paths:
        p = _norm(raw)
        parts = p.split("/")
        if any(part in SKIP_DIRS or part.startswith(".") for part in parts[:-1]):
            continue
        if len(parts) - 1 > MAX_DEPTH:
            continue
        name = parts[-1]
        if name in markers or name.endswith((".csproj", ".ipynb")):
            dirs.add("/".join(parts[:-1]))
    return sorted(dirs, key=lambda d: (d.count("/") if d else -1, d))


def wanted_files(paths) -> list:
    """Which files a remote fetcher should download for :func:`analyze`."""
    want = []
    for d in candidate_dirs(paths):
        for name in MANIFESTS + ENTRY_CANDIDATES:
            p = f"{d}/{name}" if d else name
            if p in paths:
                want.append(p)
    return want


# ---------------------------------------------------------------- per-folder detection

def _in(files: dict, root: str, name: str):
    return files.get(f"{root}/{name}" if root else name)


def _has(files: dict, root: str, name: str) -> bool:
    return (f"{root}/{name}" if root else name) in files


def _listing(files: dict, root: str) -> set:
    prefix = f"{root}/" if root else ""
    return {p[len(prefix):] for p in files if p.startswith(prefix) and "/" not in p[len(prefix):]}


def _base(root, language, detected, label):
    return {"root": root, "language": language, "detected": detected, "framework": None, "label": label,
            "package_manager": None, "runtime": None, "install": "", "build": "", "start": "", "output_dir": "",
            "port": None, "static": False, "deploy_path": None, "reason": "", "databases": [],
            "env_required": [], "health_check": "/", "persistent_storage": False, "workers": [],
            "confidence": "high", "notes": []}


def _analyze_node(files, root, pkg, listing):
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    scripts = pkg.get("scripts") or {}
    pm = next((v for k, v in LOCKFILES.items() if k in listing), "npm")
    out = _base(root, "javascript" if "typescript" not in deps else "typescript", "node", "Node.js")
    out["package_manager"] = pm
    notes = out["notes"]
    if pm == "bun":
        notes.append("A Bun lockfile was found; Codeskys builds with npm (Bun is not in the build images).")
        pm = "npm"
    run = {"npm": "npm run", "yarn": "yarn", "pnpm": "pnpm run"}[pm]
    install = {"npm": "npm ci" if "package-lock.json" in listing else "npm install",
               "yarn": "yarn install --frozen-lockfile",
               "pnpm": "corepack enable && pnpm install --frozen-lockfile"}[pm]

    raw_node = (_in(files, root, ".nvmrc") or _in(files, root, ".node-version")
                or (pkg.get("engines") or {}).get("node") or "")
    major = _node_major(str(raw_node))
    runtime = {"name": "node", "version": f"{major}.x" if major in SUPPORTED_NODE else "20.x",
               "requested": str(raw_node).strip()[:30] or None}
    if major and major not in SUPPORTED_NODE:
        notes.append(f"Node {major} was requested; Codeskys builds with Node {', '.join(SUPPORTED_NODE)}. "
                     "Using 20.x — change it in Project → Settings if needed.")
        out["confidence"] = "medium"
    out["runtime"] = runtime

    order = (("next", "nextjs"), ("nuxt", "nuxt"), ("@sveltejs/kit", "svelte"), ("@angular/core", "angular"),
             ("astro", "astro"), ("gatsby", "gatsby"), ("react-scripts", "cra"), ("@nestjs/core", "nestjs"))
    preset = next((fw for dep, fw in order if dep in deps), None)
    if preset is None:
        if "vue" in deps and "vite" in deps:
            preset = "vue"
        elif "react" in deps and "vite" in deps:
            preset = "react"
        elif "vite" in deps:
            preset = "react"
        elif any(d in deps for d in ("express", "fastify", "koa", "hapi", "@hapi/hapi", "socket.io", "ws")) \
                or scripts.get("start"):
            preset = "node"
        elif "react" in deps or "vue" in deps:
            preset = "react" if "react" in deps else "vue"
            out["confidence"] = "low"
            notes.append("No bundler was detected; check the build command.")
    if preset is None:
        out["reason"] = "package.json has no framework dependency and no start script."
        out["confidence"] = "low"
        return out

    fw = FRAMEWORKS[preset]
    out.update(framework=preset, label=fw["name"], detected=preset, static=fw["static"],
               deploy_path="preset", install=install, output_dir=fw["output"])
    out["build"] = f"{run} build" if scripts.get("build") else ""
    if fw["static"]:
        out["start"] = ""
        if not out["build"]:
            out["confidence"] = "low"
            notes.append(f"{fw['name']} needs a \"build\" script in package.json.")
    else:
        out["start"] = (f"{run} start" if scripts.get("start") else fw["start"])
        if not out["start"]:
            out["reason"] = "No start command: add a \"start\" script to package.json."
            out["deploy_path"] = None
    if preset == "angular":
        ng = _json(_in(files, root, "angular.json"))
        if ng:
            for proj in (ng.get("projects") or {}).values():
                opt = ((proj.get("architect") or {}).get("build") or {}).get("options") or {}
                if isinstance(opt.get("outputPath"), str):
                    out["output_dir"] = opt["outputPath"]
                    break
    if "ws" in deps or "socket.io" in deps:
        notes.append("WebSockets detected. They work through the Codeskys proxy on the same port.")
    port = None
    for entry in ENTRY_CANDIDATES:
        text = _in(files, root, entry)
        if text and entry.endswith((".js", ".ts")):
            m = _PORT_JS.search(text)
            if m:
                port = int(m.group(1))
                break
    out["port"] = 8080 if fw["static"] else (port or fw["port"])
    out["databases"] = sorted({v for k, v in NODE_DB.items() if k in deps})
    if any(k in deps for k in ("bull", "bullmq", "agenda", "node-cron")):
        out["workers"].append("Background jobs library found (bull/bullmq/agenda/node-cron): run the worker as its "
                              "own project; Codeskys runs one process per project.")
    return out


def _python_entry(files, root, listing, regex):
    for entry in ("app.py", "main.py", "server.py", "wsgi.py", "application.py", "src/app.py", "src/main.py"):
        text = _in(files, root, entry)
        if text:
            m = regex.search(text)
            if m:
                return entry[:-3].replace("/", "."), m.group(1)
    return None, None


def _analyze_python(files, root, listing):
    names = _req_names(_in(files, root, "requirements.txt") or "") | _pyproject_names(_in(files, root, "pyproject.toml") or "") \
        | _req_names((_in(files, root, "Pipfile") or "").replace(" = ", "=="))
    out = _base(root, "python", "python", "Python")
    out["package_manager"] = "pip"
    notes = out["notes"]
    raw = (_in(files, root, ".python-version") or _in(files, root, "runtime.txt") or "").strip()
    m = re.search(r"(\d)\.(\d{1,2})", raw)
    out["runtime"] = {"name": "python", "version": SUPPORTED_PYTHON, "requested": raw[:30] or None}
    if m and f"{m.group(1)}.{m.group(2)}" != SUPPORTED_PYTHON:
        notes.append(f"Python {m.group(1)}.{m.group(2)} was requested; Codeskys builds with Python {SUPPORTED_PYTHON}.")
        out["confidence"] = "medium"
    has_reqs = "requirements.txt" in listing
    if not has_reqs:
        if "pyproject.toml" in listing:
            install = "pip install ."
        else:
            install = ""
            notes.append("No requirements.txt was found. Add one listing your dependencies.")
    else:
        install = "pip install -r requirements.txt"

    def with_server(pkgname):
        if pkgname in names or not install:
            return install or f"pip install {pkgname}"
        notes.append(f"{pkgname} is not in your dependencies; Codeskys installs it to serve the app.")
        return f"{install} {pkgname}"

    if "manage.py" in listing or "django" in names:
        preset = "django"
        settings = None
        for path, text in files.items():
            if path.startswith(f"{root}/" if root else "") and path.endswith("wsgi.py") and text:
                rel = path[len(root) + 1:] if root else path
                settings = rel[:-3].replace("/", ".")
                break
        start = f"gunicorn {settings or 'config.wsgi'} -b 0.0.0.0:8000"
        if not settings:
            out["confidence"] = "low"
            notes.append("Could not find wsgi.py; check the start command.")
        out.update(install=with_server("gunicorn"), build="python manage.py collectstatic --noinput", start=start)
        if "dj-database-url" not in names and "psycopg2" not in names and "psycopg2-binary" not in names:
            out["persistent_storage"] = True
            notes.append("Django defaults to SQLite. Container files are lost on redeploy: use a database.")
    elif "streamlit" in names:
        preset = "streamlit"
        entry = next((e for e in ("streamlit_app.py", "app.py", "main.py") if e in listing), None)
        if not entry:
            out["confidence"] = "low"
        out.update(install=install or "pip install streamlit",
                   start=f"streamlit run {entry or 'app.py'} --server.port 8501 --server.address 0.0.0.0 "
                         "--server.headless true")
    elif "gradio" in names:
        preset = "gradio"
        entry = next((e for e in ("app.py", "main.py") if e in listing), None)
        if not entry:
            out["confidence"] = "low"
        out.update(install=install or "pip install gradio",
                   start=f"env GRADIO_SERVER_NAME=0.0.0.0 GRADIO_SERVER_PORT=7860 python {entry or 'app.py'}")
    elif "fastapi" in names:
        preset = "fastapi"
        module, var = _python_entry(files, root, listing, _FASTAPI_APP)
        if not module:
            out["confidence"] = "low"
            notes.append("Could not find `app = FastAPI()`; check the start command.")
        out.update(install=with_server("uvicorn"),
                   start=f"uvicorn {module or 'main'}:{var or 'app'} --host 0.0.0.0 --port 8000")
    elif "flask" in names or "app.py" in listing:
        preset = "flask"
        module, var = _python_entry(files, root, listing, _FLASK_APP)
        if not module:
            out["confidence"] = "low" if "flask" not in names else "medium"
            notes.append("Could not find `app = Flask(__name__)`; check the start command.")
        out.update(install=with_server("gunicorn"), start=f"gunicorn {module or 'app'}:{var or 'app'} -b 0.0.0.0:8000")
    else:
        out["reason"] = "Python project without a recognised web framework (Flask, Django, FastAPI, Streamlit, Gradio)."
        out["confidence"] = "low"
        return out
    fw = FRAMEWORKS[preset]
    out.update(framework=preset, detected=preset, label=fw["name"], deploy_path="preset", port=fw["port"])
    sources = [_in(files, root, e) or "" for e in ("app.py", "main.py", "server.py")]
    if preset == "flask" and any(_PORT_PY.search(t) for t in sources):
        notes.append("app.run(port=…) is ignored in production: gunicorn serves on port 8000.")
    out["databases"] = sorted({v for k, v in PY_DB.items() if k in names})
    if preset != "django" and any("sqlite3" in t for t in sources):
        out["persistent_storage"] = True
        notes.append("SQLite files inside the container are lost on every redeploy: use a database.")
    if {"celery", "rq", "dramatiq", "apscheduler"} & names:
        out["workers"].append("A task queue/scheduler library is listed: run the worker as its own project.")
    if {"torch", "tensorflow"} & names:
        notes.append("Large ML libraries detected. Builds are CPU-only and limited in memory; GPU is not available.")
    return out


def _other(files, root, listing):
    """Languages Codeskys detects but has no preset for: they need a Dockerfile."""
    def need(lang, detected, label, hint):
        o = _base(root, lang, detected, label)
        o["reason"] = f"{label} is detected but Codeskys has no build preset for it yet. {hint}"
        o["confidence"] = "high"
        return o

    if "go.mod" in listing:
        return need("go", "go", "Go", "Add a Dockerfile (multi-stage golang → distroless) to deploy.")
    if "Cargo.toml" in listing:
        return need("rust", "rust", "Rust", "Add a Dockerfile (rust → debian-slim) to deploy.")
    comp = _json(_in(files, root, "composer.json"))
    if comp is not None:
        req = comp.get("require") or {}
        if "laravel/framework" in req:
            return need("php", "laravel", "Laravel", "Add a Dockerfile (php-fpm or FrankenPHP) to deploy.")
        return need("php", "php", "PHP", "Add a Dockerfile (php:apache) to deploy.")
    for name in ("pom.xml", "build.gradle", "build.gradle.kts"):
        text = _in(files, root, name)
        if text is not None or name in listing:
            label = "Spring Boot" if "spring-boot" in (text or "") else "Java"
            return need("java", "spring" if label == "Spring Boot" else "java", label,
                        "Add a Dockerfile (eclipse-temurin) to deploy.")
    gem = _in(files, root, "Gemfile")
    if gem is not None or "Gemfile" in listing:
        label = "Ruby on Rails" if "rails" in (gem or "") else "Ruby"
        return need("ruby", "rails" if "rails" in (gem or "") else "ruby", label, "Add a Dockerfile (ruby) to deploy.")
    if any(n.endswith(".csproj") for n in listing):
        return need("csharp", "aspnet", "ASP.NET Core", "Add a Dockerfile (mcr.microsoft.com/dotnet) to deploy.")
    return None


def analyze_dir(files: dict, root: str) -> dict | None:
    """One folder's analysis. The framework is the one the live build engine picks
    (``projectscan.choose``, exercised end to end); these rules add the metadata around it."""
    out = _analyze_dir(files, root)
    from .projectscan import choose
    prefix = f"{root}/" if root else ""
    rel = {k[len(prefix):]: v for k, v in files.items() if k.startswith(prefix)}
    try:
        live = choose(set(rel), rel.get)
    except Exception:       # a detection crash must never hide the analysis
        live = None
    if not live or live not in FRAMEWORKS or (out and out["framework"] == live):
        return out
    if out is None and root and live in ("docs", "static"):
        return None         # a README or page inside a sub-folder is not an app of its own
    fw = FRAMEWORKS[live]
    if out is None:
        out = _base(root, "", live, fw["name"])
    elif out["framework"]:
        out["notes"].append(f"Also looks like {out['label']}; Codeskys builds it as {fw['name']}.")
        out["confidence"] = "medium"
    out.update(framework=live, detected=live, label=fw["name"], reason="", static=fw["static"],
               deploy_path="dockerfile" if live == "docker" else "preset", port=out.get("port") or fw["port"],
               install=fw["install"], build=fw["build"], start=fw["start"], output_dir=fw["output"])
    if live == "compose":
        out["port"] = fw["port"]
        out["notes"] = [n for n in out["notes"] if "extra services are not started" not in n]
        out["notes"].append("Every service in the compose file is built and started together.")
    out["notes"].append("Install, build and start commands are finalised at build time from the project's files.")
    return out


def _analyze_dir(files: dict, root: str) -> dict | None:
    listing = _listing(files, root)
    if not listing:
        return None
    if "Dockerfile" in listing:
        text = _in(files, root, "Dockerfile") or ""
        out = _base(root, "docker", "docker", "Dockerfile")
        out.update(framework="docker", deploy_path="dockerfile")
        m = _EXPOSE.search(text)
        out["port"] = int(m.group(1)) if m else FRAMEWORKS["docker"]["port"]
        if not m:
            out["notes"].append("The Dockerfile has no EXPOSE line; set the port in Project → Settings.")
            out["confidence"] = "medium"
        inner = None
        if "package.json" in listing:
            pkg = _json(_in(files, root, "package.json"))
            inner = _analyze_node(files, root, pkg, listing) if pkg else None
        elif listing & {"requirements.txt", "pyproject.toml", "manage.py"}:
            inner = _analyze_python(files, root, listing)
        if inner:
            out["language"] = inner["language"]
            out["databases"] = inner["databases"]
            out["notes"].append(f"Also looks like {inner['label']}; the Dockerfile takes priority.")
        for c in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
            if c in listing:
                svcs = _compose_services(_in(files, root, c))
                out["notes"].append(f"{c} defines {len(svcs)} service(s) ({', '.join(svcs[:6])}). Codeskys builds "
                                    "one container from the Dockerfile; extra services are not started.")
        return out
    if "package.json" in listing:
        pkg = _json(_in(files, root, "package.json"))
        if pkg is None:
            o = _base(root, "javascript", "node", "Node.js")
            o["reason"] = "package.json could not be read (invalid JSON)."
            o["confidence"] = "low"
            return o
        if pkg.get("workspaces") and not (pkg.get("dependencies") or {}):
            return None  # an orchestrator for the workspace packages, not an app
        return _analyze_node(files, root, pkg, listing)
    if listing & {"requirements.txt", "pyproject.toml", "Pipfile", "manage.py"} or "app.py" in listing:
        return _analyze_python(files, root, listing)
    other = _other(files, root, listing)
    if other:
        return other
    if any(n.endswith(".ipynb") for n in listing):
        o = _base(root, "python", "jupyter", "Jupyter notebooks")
        o["reason"] = "Notebooks cannot be served directly. Turn the notebook into a Streamlit or Gradio app."
        return o
    if "index.html" in listing:
        o = _base(root, "html", "static", "Static HTML")
        o.update(framework="static", deploy_path="preset", static=True, port=8080)
        return o
    return None


def analyze(files: dict) -> dict:
    """Analyse a whole file map. Returns the apps found and the one Codeskys would pick."""
    files = {_norm(k): v for k, v in files.items() if _norm(k)}
    paths = set(files)
    apps = []
    for root in candidate_dirs(paths):
        result = analyze_dir(files, root)
        if result:
            for key in (".env.example", ".env.sample", ".env.template"):
                if _has(files, root, key):
                    result["env_required"] = _env_keys(_in(files, root, key))
                    break
            apps.append(result)
    # A static index.html that is only a framework's source template is not a separate app.
    apps = [a for a in apps if not (a["detected"] == "static" and any(
        b is not a and b["root"] == a["root"] for b in apps))]
    root_pkg = _json(files.get("package.json"))
    workspaces = []
    if root_pkg and root_pkg.get("workspaces"):
        ws = root_pkg["workspaces"]
        workspaces = ws if isinstance(ws, list) else (ws.get("packages") or [])
    monorepo = bool(workspaces) or "pnpm-workspace.yaml" in paths or "turbo.json" in paths \
        or "nx.json" in paths or "lerna.json" in paths or len([a for a in apps if a["deploy_path"]]) > 1
    deployable = [a for a in apps if a["deploy_path"]]
    primary = next((a for a in deployable if a["root"] == ""), deployable[0] if deployable else None)
    warnings = []
    if not apps:
        warnings.append("No application was recognised. Codeskys looks for package.json, requirements.txt, "
                        "a Dockerfile or index.html (up to three folders deep).")
    if len(deployable) > 1:
        warnings.append(f"{len(deployable)} deployable apps were found. Pick the root directory to deploy; "
                        "each app needs its own Codeskys project.")
    needs_confirmation = (primary is None or len(deployable) > 1 or primary["confidence"] != "high")
    return {"apps": apps, "primary": primary, "monorepo": monorepo, "workspaces": list(workspaces)[:20],
            "needs_confirmation": needs_confirmation, "warnings": warnings,
            "file_count": len(paths)}


def project_settings(app: dict) -> dict:
    """The project fields an analysed app maps to (for create/update)."""
    if not app or not app.get("framework"):
        return {}
    return {"framework": app["framework"], "root_dir": app["root"], "install_command": app["install"],
            "build_command": app["build"], "start_command": app["start"], "output_dir": app["output_dir"],
            "port": app["port"] or FRAMEWORKS[app["framework"]]["port"],
            "node_version": (app["runtime"] or {}).get("version", "20.x") if app["language"] in
            ("javascript", "typescript") else "20.x"}
