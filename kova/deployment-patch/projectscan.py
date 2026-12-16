"""What a project is, from its file list (and a few small files): one decision used by
GitHub deployments, ZIP uploads and the repository review.

``choose()`` picks the framework preset to build with (or None when there is nothing runnable),
``describe_non_web()`` says honestly what a project without a web application contains, and
``classify()`` sorts a project into the review categories. Nothing here builds or runs code.
"""
from __future__ import annotations

import json
import re

from . import multiservice
from .gitinfo import FRAMEWORKS, _requirement_names, detect_framework

# Python packages that serve a web page or an API.
PY_WEB = {"flask", "fastapi", "django", "streamlit", "gradio", "dash", "uvicorn", "gunicorn", "aiohttp",
          "bottle", "tornado", "panel", "voila", "starlette", "litestar", "sanic", "quart", "nicegui",
          "shiny", "chainlit", "falcon", "pyramid", "cherrypy", "waitress", "hypercorn"}
SITE_DIRS = ("dist", "build", "public", "out", "www", "site", "_site", "docs")
MARKERS = ("package.json", "requirements.txt", "manage.py", "Dockerfile", "pyproject.toml", "pom.xml", "build.gradle",
           "build.gradle.kts", "artisan", "composer.json", "index.php", *multiservice.COMPOSE_NAMES)
JAVA_BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts")
# Languages Codeskys has no preset for: (file that shows it, name). A Dockerfile builds any of them.
UNSUPPORTED = (("go.mod", "Go"), ("Cargo.toml", "Rust"), ("Gemfile", "Ruby"), ("mix.exs", "Elixir"),
               ("Package.swift", "Swift"), ("pubspec.yaml", "Dart/Flutter"))


def top_level(files) -> set:
    return {f for f in files if "/" not in f}


def compose_services(text: str | None) -> int:
    """Services that start by default (0 when the file is missing or unreadable)."""
    if not text:
        return 0
    try:
        doc = multiservice.parse(text)
    except multiservice.ComposePlanError:
        return 0
    return sum(1 for s in doc["services"].values() if isinstance(s, dict) and not s.get("profiles"))


def _has_site(files) -> bool:
    top = top_level(files)
    return "index.html" in top or any(f"{d}/index.html" in files for d in SITE_DIRS) \
        or any(f.endswith((".html", ".htm")) for f in top)


def _previewable(files) -> bool:
    return any(f.endswith(".ipynb") for f in files) or any(
        f.lower() in ("readme.md", "readme.markdown", "readme.txt", "readme") for f in top_level(files))


def compose_problem(files, read) -> str:
    """Why the top-level compose file (two or more services) can never be deployed here, or "". Only
    services that run a third-party image Codeskys does not run (and the project has no Dockerfile for)
    count: orbitops-master's file is a local development stack (API + Prometheus + Grafana), and the API
    it builds is the application. A compose file that only needs a setting (a password, a port) is the
    deployment, and its own error tells the student what to change."""
    compose = multiservice.find_compose(top_level(files))
    text = read(compose) if compose else None
    if compose_services(text) < 2:
        return ""
    try:
        services = multiservice.parse(text)["services"]
    except multiservice.ComposePlanError:
        return ""
    foreign = [(name, svc["image"]) for name, svc in services.items()
               if isinstance(svc, dict) and not svc.get("profiles") and svc.get("image") and not svc.get("build")
               and multiservice.image_repository(str(svc["image"]))[0] not in multiservice.DATA_IMAGES
               and not multiservice._own_dockerfile(set(files), multiservice.image_repository(str(svc["image"]))[0])]
    if not foreign:
        return ""
    try:
        multiservice.plan(multiservice.parse(text), set(files))
    except multiservice.ComposePlanError as exc:
        return str(exc)
    return ""


def choose(files: set, read) -> str | None:
    """The preset to build with, or None. ``read(path)`` returns a small file's text or None.
    A compose file Codeskys cannot deploy does not decide: what it builds is looked at instead
    (detect() falls back to it when nothing else runs, so its own error is still reported)."""
    top = top_level(files)
    compose = multiservice.find_compose(top)
    if compose and compose_services(read(compose)) >= 2 and not compose_problem(files, read):
        return "compose"
    pkg = None
    if "package.json" in top:
        try:
            pkg = json.loads(read("package.json") or "")
        except ValueError:
            pkg = {}
        pkg = pkg if isinstance(pkg, dict) else {}
    reqs = read("requirements.txt") or "" if "requirements.txt" in top else ""
    framework = detect_framework(pkg, top, reqs)
    if framework == "spring" and not _is_spring_boot(top, read):
        return None                         # Java without Spring Boot: unsupported_reason() explains
    if framework in _CODE_DECIDES and "Dockerfile" not in top:
        framework = _framework_in_code(_requirement_names(reqs), top, read) or framework
    if framework == "flask" and "Dockerfile" not in top:
        # detect_framework's Python fallback: only a web app when something serves a page.
        names = _requirement_names(reqs)
        app_py = (read("app.py") or "") if "app.py" in top else ""
        if not names & PY_WEB:
            # No web framework in requirements.txt (or no requirements.txt): the code's imports decide.
            for name in [f for f in ("app.py", "main.py", "streamlit_app.py") if f in top][:3]:
                text = app_py if name == "app.py" else (read(name) or "")
                for fw in ("streamlit", "gradio", "dash"):
                    if _ENTRY_MARK[fw].search(text):
                        return fw
        if not names & PY_WEB and not any(w in app_py for w in ("flask", "Flask", "fastapi", "FastAPI")):
            return web_framework_in_code(files, read) or ("docs" if _previewable(files) else None)
    if framework == "static":
        if _has_site(files):
            return "static"
        if unsupported_reason(files, read):
            return None                     # a Go/Rust/... app is not a README preview: refusal() explains
        # No requirements.txt: a top-level file that builds a FastAPI/Flask app or imports Streamlit... decides.
        return web_framework_in_code(files, read) or ("docs" if _previewable(files) else None)
    return framework


# Folders that never hold the application itself.
NOT_APP_DIRS = {"node_modules", ".git", "test", "tests", "examples", "example", "docs", "venv", ".venv", "env",
                "site-packages", "__pycache__", "vendor", "migrations", "build", "dist"}
_WEB_ORDER = ("streamlit", "gradio", "dash", "fastapi", "flask")


def _web_file(name: str, text: str) -> str | None:
    """The preset a Python file is the web entry point of, or None."""
    if name.rsplit("/", 1)[-1].startswith(("test_", "conftest")):
        return None
    for fw in _WEB_ORDER:
        if _app_match(fw, text):
            return fw
    return None


def web_framework_in_code(files, read) -> str | None:
    """The preset of the top-level Python file that is a web entry point (app.py, main.py... first)."""
    top = sorted(f for f in top_level(files) if f.endswith(".py"))
    for name in ([f for f in _ENTRY_ORDER if f in top] + [f for f in top if f not in _ENTRY_ORDER])[:12]:
        fw = _web_file(name, read(name) or "")
        if fw:
            return fw
    return None


def code_roots(files, read, limit: int = 80) -> list:
    """Folders (any depth) holding a Python file that serves a web page or API, shallowest first: where an
    app without requirements.txt, or deeper than nested_roots looks, lives (src/main.py, a/b/c/web/app.py)."""
    def rank(f):
        name = f.rsplit("/", 1)[-1]
        return (f.count("/"), _ENTRY_ORDER.index(name) if name in _ENTRY_ORDER else len(_ENTRY_ORDER), f)
    found = []
    candidates = [f for f in files if f.endswith(".py") and "/" in f
                  and not set(f.split("/")[:-1]) & NOT_APP_DIRS and f.count("/") <= 6]
    for f in sorted(candidates, key=rank)[:limit]:
        folder = f.rsplit("/", 1)[0]
        if folder not in found and _web_file(f, read(f) or ""):
            found.append(folder)
    return found


# Python presets a requirements.txt can name together (a FastAPI backend next to a Streamlit page...).
_CODE_DECIDES = ("streamlit", "gradio", "dash", "fastapi", "flask")


def _framework_in_code(names: set, top, read) -> str | None:
    """When requirements.txt lists several of these frameworks, the one the main file really uses
    (app.py first, in _ENTRY_ORDER): pulseiq lists fastapi and streamlit, and app.py is Streamlit.
    None when the requirements name at most one, or no top-level file shows which."""
    listed = [fw for fw in _CODE_DECIDES if fw in names]
    if len(listed) < 2:
        return None
    for name in [f for f in _ENTRY_ORDER if f in top][:6]:
        text = read(name) or ""
        for fw in listed:
            if _app_match(fw, text):
                return fw
    return None


def describe_non_web(files) -> str:
    """'12 Jupyter notebooks, 3 Terraform files and a README' style summary."""
    counts = [("Jupyter notebook", sum(f.endswith(".ipynb") for f in files)),
              ("Terraform file", sum(f.endswith((".tf", ".tfvars")) for f in files)),
              ("CI/CD workflow", sum(f.startswith(".github/workflows/") or f in (".gitlab-ci.yml", "Jenkinsfile")
                                     for f in files)),
              ("Ansible/YAML file", sum(f.endswith((".yml", ".yaml")) and not f.startswith(".github/") for f in files)),
              ("Python script", sum(f.endswith(".py") for f in files)),
              ("SQL file", sum(f.endswith(".sql") for f in files)),
              ("data file", sum(f.endswith((".csv", ".xlsx", ".parquet", ".json")) for f in files)),
              ("document", sum(f.endswith((".md", ".pdf", ".docx", ".pptx")) for f in files)),
              ("JavaScript file", sum(f.endswith((".js", ".mjs", ".cjs", ".ts")) for f in files)),
              ("web page", sum(f.lower().endswith((".html", ".htm")) for f in files)),
              ("archive", sum(f.lower().endswith((".zip", ".tar", ".tgz", ".gz", ".7z", ".rar")) for f in files))]
    parts = [f"{n} {what}{'s' if n != 1 else ''}" for what, n in counts if n]
    return ", ".join(parts[:5]) if parts else "no source files"


def refusal(files, read=None) -> str:
    """The message when a project has nothing to run or preview."""
    unsupported = unsupported_reason(files, read)
    if unsupported:
        return unsupported
    return (f"This project has no web application to run (it contains {describe_non_web(files)}). Codeskys "
            "searched every folder for a website, web app or API (Flask, Django, FastAPI, Streamlit, Gradio, Node.js, "
            "a Dockerfile...) and found none.")


def _is_spring_boot(top, read) -> bool:
    return any("spring-boot" in (read(f) or "") or "org.springframework.boot" in (read(f) or "")
               for f in JAVA_BUILD_FILES if f in top)


def unsupported_reason(files, read=None) -> str:
    """Why Codeskys cannot build the project without a Dockerfile (a language it has no preset for),
    or "". ``read`` is optional; without it a Java project is assumed to be Spring Boot."""
    top = top_level(files)
    if "Dockerfile" in top:
        return ""
    if top & set(JAVA_BUILD_FILES) and read is not None and not _is_spring_boot(top, read):
        return ("This is a Java project without Spring Boot. Codeskys builds Spring Boot apps automatically; "
                "for any other Java web app (servlets, Quarkus, Micronaut...), add a Dockerfile that builds it and "
                "starts its web server, then deploy again.")
    found = [name for marker, name in UNSUPPORTED if marker in top]
    if not found and any(f.endswith((".csproj", ".sln", ".fsproj")) for f in top):
        found = [".NET"]
    if found:
        return (f"This is a {found[0]} project. Codeskys has no automatic preset for {found[0]} yet; add a "
                "Dockerfile at the top level of the repository that builds the app and starts its web server "
                "(listening on all network interfaces), then deploy again.")
    return ""


def unsafe_reason(files: set, read) -> str:
    """Why the project must never be deployed (intentionally vulnerable labs, host access), or ""."""
    top = top_level(files)
    compose = multiservice.find_compose(top)
    if compose:
        text = read(compose)
        if text:
            try:
                multiservice.plan(multiservice.parse(text), None)
            except multiservice.ComposePlanError as exc:
                msg = str(exc)
                if "vulnerable" in msg or "access to the server" in msg or "Docker socket" in msg:
                    return msg
    if "package.json" in top:
        try:
            name = str((json.loads(read("package.json") or "{}") or {}).get("name") or "")
        except (ValueError, AttributeError):
            name = ""
        if multiservice.VULNERABLE.search(name):
            return str(multiservice.lab_refusal(f"This project is {name[:80]}", ", "))
    if "Dockerfile" in top:
        from .buildpolicy import dockerfile_problems
        problems = [p for p in dockerfile_problems(read("Dockerfile") or "FROM scratch") if "vulnerable" in p]
        if problems:
            return "The Dockerfile " + problems[0] + "."
    return ""


# Python presets whose start command names one file: what that file contains, and the common names.
_ENTRY_MARK = {"streamlit": re.compile(r"^\s*(?:import streamlit|from streamlit\b)", re.M),
               "gradio": re.compile(r"^\s*(?:import gradio|from gradio\b)", re.M),
               "dash": re.compile(r"^\s*(?:import dash|from dash\b)", re.M),
               "fastapi": re.compile(r"^(\w+)\s*=\s*FastAPI\(", re.M),
               "flask": re.compile(r"^(\w+)\s*=\s*Flask\(", re.M)}
_ENTRY_ORDER = ("app.py", "main.py", "streamlit_app.py", "Home.py", "dashboard.py", "server.py", "run.py",
                "application.py", "api.py", "wsgi.py")
# The app in a package (``uvicorn app.main:app``), looked at after the top-level files.
_PACKAGE_ENTRIES = ("app/main.py", "app/app.py", "api/main.py", "src/main.py", "src/app.py", "backend/main.py")
# ``app = create_app()`` at module level, in a file that builds a FastAPI/Flask app inside the factory.
_FACTORY = re.compile(r"^(\w+)\s*=\s*(?:create_app|make_app|build_app|get_app)\(\s*\)", re.M)


def _app_match(framework: str, text: str):
    m = _ENTRY_MARK[framework].search(text)
    if m or framework not in ("fastapi", "flask"):
        return m
    return _FACTORY.search(text) if ("FastAPI(" if framework == "fastapi" else "Flask(") in text else None


def entry_start(framework: str, files, read, keep_preset: bool = True) -> str | None:
    """A start command for the file that really holds the app, when the preset's default file is
    missing or is not that app (streamlit_app.py, main.py for Flask, app.py for FastAPI...). None: keep
    the preset (or, with ``keep_preset=False``, no app found). Top-level files come first, then
    app/main.py style packages; ``read`` returns a small file's text."""
    from .dockerfiles import settings
    if framework == "django":
        start = django_start(files, read)
        return None if not start or (start == settings({"framework": framework})["start"] and keep_preset) else start
    if _ENTRY_MARK.get(framework) is None:
        return None
    preset = settings({"framework": framework})["start"]
    top = sorted(f for f in top_level(files) if f.endswith(".py"))
    ordered = [f for f in _ENTRY_ORDER if f in top] + [f for f in top if f not in _ENTRY_ORDER]
    ordered += [f for f in _PACKAGE_ENTRIES if f in files]
    if framework in ("fastapi", "flask"):
        deeper = sorted((f for f in files if f.endswith(".py") and 1 <= f.count("/") <= 6
                         and not set(f.split("/")[:-1]) & NOT_APP_DIRS
                         and not any(part.startswith(".") for part in f.split("/"))
                         and all(part.isascii() and part.isidentifier() for part in f[:-3].split("/"))
                         and not f.rsplit("/", 1)[-1].startswith("test_")),
                        key=lambda f: (f.rsplit("/", 1)[-1] not in _ENTRY_ORDER, f.count("/"), f))
        ordered += [f for f in deeper if f not in ordered][:40]
    preset_file = next((w for w in preset.split() if w.endswith(".py")), "")
    if framework in ("streamlit", "gradio", "dash") and preset_file not in files \
            and top_level(files) & {"requirements.txt", "pyproject.toml"}:
        # The top is the project (its dependencies are here) but the preset would start a file that is not
        # there (ui/Home.py holds the Streamlit page): the page further down. "streamlit run" / "python" take
        # a path. Without dependencies at the top, the app's own folder is the root instead (nested_app).
        deeper = sorted((f for f in files if f.endswith(".py") and "/" in f and f.count("/") <= 3
                         and not set(f.split("/")[:-1]) & NOT_APP_DIRS),
                        key=lambda f: (f.count("/"), f.rsplit("/", 1)[-1] not in _ENTRY_ORDER, f))
        ordered[16:16] = [f for f in deeper if f not in ordered][:24]
    for name in ordered[:40]:
        m = _app_match(framework, read(name) or "")
        if not m:
            continue
        module = name[:-3].replace("/", ".")
        if framework == "streamlit":
            start = f"streamlit run {name} --server.port 8000 --server.address 0.0.0.0 --server.headless true"
        elif framework in ("gradio", "dash"):
            start = f"python {name}"
        elif not all(part.isidentifier() for part in module.split(".")):
            return None
        else:
            # A source-layout package may import its siblings by their top-level names.
            # Keep the build context (requirements/data) intact; move only the import base.
            parts = name.split("/")
            base = ""
            if len(parts) >= 3 and parts[0] in ("src", "backend") and \
                    f"{parts[0]}/{parts[1]}/__init__.py" in files and \
                    f"{parts[0]}/__init__.py" not in files:
                base = parts[0]
                module = ".".join(parts[1:])[:-3]
            if framework == "fastapi":
                start = f"uvicorn {module}:{m.group(1)} --host 0.0.0.0 --port 8000"
                if base:
                    start += f" --app-dir {base}"
            else:
                start = f"gunicorn {module}:{m.group(1)} -b 0.0.0.0:8000"
                if base:
                    start += f" --pythonpath {base}"
        return None if start == preset and keep_preset else start
    return None


_DJANGO_SETTINGS = re.compile(r"""DJANGO_SETTINGS_MODULE["']\s*,\s*["']([A-Za-z_][\w.]*?)\.settings(?:\.\w+)?["']""")


def django_start(files, read) -> str | None:
    """The command that serves a Django project: its settings package (named in manage.py) holds
    wsgi.py (gunicorn) or, for Channels projects or without wsgi.py, asgi.py (uvicorn). None when
    it cannot be told for sure."""
    package = None
    if "manage.py" in files:
        m = _DJANGO_SETTINGS.search(read("manage.py") or "")
        if m:
            package = m.group(1)
    if package is None:
        # No usable manage.py: the one folder (up to two levels down) with both settings.py and wsgi.py.
        found = sorted({f.rsplit("/", 1)[0] for f in files if f.count("/") in (1, 2) and f.endswith("/settings.py")
                        and f.rsplit("/", 1)[0] + "/wsgi.py" in files})
        if len(found) != 1:
            return None
        package = found[0].replace("/", ".")
    if not all(part.isidentifier() for part in package.split(".")):
        return None
    folder = package.replace(".", "/")
    reqs = _requirement_names(read("requirements.txt") or "") if "requirements.txt" in files else set()
    asgi, wsgi = f"{folder}/asgi.py" in files, f"{folder}/wsgi.py" in files
    if asgi and ("channels" in reqs or not wsgi):
        return f"uvicorn {package}.asgi:application --host 0.0.0.0 --port 8000"
    if wsgi:
        return f"gunicorn {package}.wsgi -b 0.0.0.0:8000"
    return None


def suggest_start(files, read) -> tuple:
    """(preset, start command, port) of the FastAPI, Flask or Streamlit app the code defines (top-level
    files, then app/main.py style packages), or ("", "", 0)."""
    for fw in ("fastapi", "flask", "streamlit"):
        start = entry_start(fw, files, read, keep_preset=False)
        if start:
            return fw, start, 8000
    return "", "", 0


PYTHON_VERSIONS = ("3.8", "3.9", "3.10", "3.11", "3.12", "3.13")
DEFAULT_PYTHON = "3.12"
# For each package: the first release with ready-made packages (wheels) for a Python version. An exact
# pin (==) older than that cannot be installed there without compiling it (which fails without the build
# tools and libraries in the image), so the project is built with the newest Python the pin allows.
# Only packages whose release history is well established are listed.
_FIRST_WHEELS = {
    "numpy": {"3.10": "1.21.3", "3.11": "1.23.2", "3.12": "1.26.0", "3.13": "2.1.0"},
    "pandas": {"3.10": "1.3.4", "3.11": "1.5.0", "3.12": "2.1.1", "3.13": "2.2.3"},
    "psycopg2-binary": {"3.10": "2.9.2", "3.11": "2.9.5", "3.12": "2.9.9", "3.13": "2.9.10"},
    "scipy": {"3.10": "1.7.2", "3.11": "1.9.2", "3.12": "1.11.2", "3.13": "1.14.1"},
    "scikit-learn": {"3.10": "1.0.1", "3.11": "1.1.3", "3.12": "1.3.1", "3.13": "1.5.2"},
    "pillow": {"3.10": "8.4.0", "3.11": "9.3.0", "3.12": "10.1.0", "3.13": "11.0.0"},
}
# The oldest Python a pinned release supports (it refuses to install on an older one).
_NEEDS_PYTHON = {"django": [("5.0", "3.10"), ("6.0", "3.12")], "pandas": [("2.1.0", "3.9"), ("3.0.0", "3.11")],
                 "numpy": [("1.25.0", "3.9"), ("2.1.0", "3.10"), ("2.3.0", "3.11")]}
_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([0-9][0-9A-Za-z.]*)\s*(?:#.*)?$")


def _vtuple(text: str) -> tuple:
    return tuple(int(p) for p in re.findall(r"\d+", text)[:3])


def _minor(text: str) -> str | None:
    m = re.match(r"^\s*(?:python-?)?(3)\.(\d{1,2})", (text or "").strip().lower())
    return f"3.{m.group(2)}" if m else None


def _range_allows(spec: str) -> list | None:
    """The offered versions a requires-python / Poetry range allows, oldest first; None when the range
    is not understood or allows none of them. Compared per minor version (each image is the newest
    patch release of its minor version), erring on the side of excluding a minor version."""
    spec = re.sub(r"(>=|<=|==|!=|~=|>|<)\s+", r"\1", (spec or "").strip().strip("\"'"))
    if not spec or "|" in spec:
        return None
    parts = [p for p in re.split(r"[,\s]+", spec) if p]
    allowed = list(PYTHON_VERSIONS)
    for part in parts:
        m = re.match(r"^(\^|~(?!=)|>=|<=|>|<|==|~=|!=)?(3)\.(\d{1,2})(?:\.(\d+|\*))?$", part)
        if not m:
            return None
        op, minor, patch = m.group(1) or "==", (3, int(m.group(3))), m.group(4)
        if op == "^":                                       # Poetry: ^3.9 is >=3.9,<4
            keep = lambda v: v >= minor
        elif op in ("~", "~=") and (op == "~" or patch is not None):   # ~3.9 / ~=3.9.2: that minor only
            keep = lambda v: v == minor
        elif op == "~=":                                    # ~=3.9 is >=3.9,<4
            keep = lambda v: v >= minor
        elif op in (">=", ">"):
            keep = lambda v: v >= minor
        elif op == "<":
            keep = lambda v: v < minor
        elif op == "<=":
            keep = lambda v: v <= minor
        elif op == "!=":
            keep = lambda v: v != minor or patch not in (None, "*")
        else:                                               # == (also a bare version)
            keep = lambda v: v == minor
        allowed = [v for v in allowed if keep(_vtuple(v))]
    return allowed or None


def python_version(files, read) -> tuple:
    """(Python version, why) for a Python project, e.g. ("3.10", "runtime.txt says python-3.10.13").
    The project's own setting wins; exact pins can then only lower the default; 3.12 otherwise."""
    top = top_level(files)
    explicit = None
    if ".python-version" in top:
        v = _minor((read(".python-version") or "").splitlines()[0] if read(".python-version") else "")
        explicit = (v, ".python-version") if v else None
    if not explicit and "runtime.txt" in top:
        v = _minor(read("runtime.txt") or "")
        explicit = (v, "runtime.txt") if v else None
    if not explicit and "Pipfile" in top:
        m = re.search(r'^\s*python_(?:full_)?version\s*=\s*["\']([^"\']+)', read("Pipfile") or "", re.M)
        v = _minor(m.group(1)) if m else None
        explicit = (v, "Pipfile") if v else None
    if explicit:
        version, source = explicit
        if version in PYTHON_VERSIONS:
            return version, f"{source} asks for Python {version}"
        return DEFAULT_PYTHON, (f"{source} asks for Python {version}, which Codeskys does not offer "
                                f"({', '.join(PYTHON_VERSIONS)}); building with {DEFAULT_PYTHON}")
    chosen, why, floor = DEFAULT_PYTHON, "", PYTHON_VERSIONS[0]
    if "pyproject.toml" in top:
        text = read("pyproject.toml") or ""
        m = re.search(r'^\s*requires-python\s*=\s*["\']([^"\']+)', text, re.M) \
            or re.search(r'^\s*python\s*=\s*["\']([^"\']+)', text, re.M)
        allowed = _range_allows(m.group(1)) if m else None
        if allowed:
            # The newest allowed version up to the default (the default is the best tested one).
            upto = [v for v in allowed if _vtuple(v) <= _vtuple(DEFAULT_PYTHON)]
            chosen, floor = (upto[-1] if upto else allowed[0]), allowed[0]
            why = f"pyproject.toml allows Python {m.group(1).strip()}"
    pins = {}
    if "requirements.txt" in top:
        for line in (read("requirements.txt") or "").splitlines():
            if ";" in line:                                  # environment markers are not evaluated here
                continue
            m = _PIN.match(line)
            if m:
                pins[m.group(1).lower().replace("_", "-")] = m.group(2)
    for name, need in _NEEDS_PYTHON.items():
        if name in pins:
            for release, py in need:
                if _vtuple(pins[name]) >= _vtuple(release) and _vtuple(py) > _vtuple(floor):
                    floor = py
    cap, reason = None, ""
    for name, firsts in _FIRST_WHEELS.items():
        if name not in pins:
            continue
        ok = [py for py, first in firsts.items() if _vtuple(pins[name]) >= _vtuple(first)]
        best = max(ok, key=_vtuple) if ok else "3.9"
        if cap is None or _vtuple(best) < _vtuple(cap):
            cap, reason = best, f"{name}=={pins[name]} has no ready-made package for newer Python"
    if cap and _vtuple(cap) < _vtuple(chosen):
        if _vtuple(cap) < _vtuple(floor):
            return chosen, (f"{reason}, but another pinned package needs Python {floor} or newer; "
                            f"building with {chosen}")
        return cap, reason
    return chosen, why or f"no Python version is set; building with {DEFAULT_PYTHON}"


_MACHINE_PATH = re.compile(r"""["'](?:[A-Za-z]:[\\/]+(?:Users|Documents and Settings)[\\/]+[^"'\\/]+|/(?:Users|home)/[A-Za-z0-9._-]+/)[^"']{0,120}""")


def machine_paths(files, read, limit: int = 8) -> list:
    """[(file, path)] where top-level source code names a file on the student's own computer
    (C:\\Users\\..., /home/<name>/...): it does not exist in the deployed app."""
    found = []
    for name in sorted(f for f in top_level(files) if f.endswith((".py", ".js", ".mjs", ".ts")))[:limit]:
        text = read(name) or ""
        m = _MACHINE_PATH.search(text)
        if m:
            found.append((name, m.group(0)[1:80]))
    return found


def nested_roots(files: set) -> list:
    """Folders (up to four levels down) that hold a project, shallowest first, then by name."""
    found = []
    skip = NOT_APP_DIRS - {"build", "dist", "migrations"}
    for f in sorted(files, key=lambda p: (p.count("/"), p)):
        parts = f.split("/")
        if 2 <= len(parts) <= 5 and parts[-1] in MARKERS + ("index.html",):
            folder = "/".join(parts[:-1])
            if folder not in found and not any(seg in skip for seg in parts[:-1]):
                found.append(folder)
    return found


_NUMBERED = re.compile(r"^(.*?)(\d{1,4})$")


def latest_first(roots: list) -> list:
    """Numbered sibling folders (phase-1/ phase-2/ phase-3/, part1/ part2/, v1/ v2/) are successive
    versions of one project: within each such group the highest number comes first, so the latest
    version is deployed (cortex.demo: phase-3 holds the finished app). Other folders keep their place."""
    groups = {}
    for i, root in enumerate(roots):
        parent, _, name = root.rpartition("/")
        m = _NUMBERED.match(name)
        if m:
            groups.setdefault((parent, m.group(1).lower()), []).append((i, int(m.group(2)), root))
    out = list(roots)
    for members in groups.values():
        if len(members) > 1:
            slots = [i for i, _, _ in members]
            for slot, (_, _, root) in zip(slots, sorted(members, key=lambda m: -m[1])):
                out[slot] = root
    return out


def nested_root(files: set) -> str:
    """A folder (up to two levels down) that holds a runnable project, or ""."""
    roots = nested_roots(files)
    return roots[0] if roots else ""


def _folder_app(framework: str, files: set, read) -> tuple:
    """(preset, serves a web page) for a project found in a folder. choose() already turns Python
    code without a web framework into docs or None, so only a Dockerfile can be a script runner: one
    that declares no port and starts something other than the web app its folder defines (a batch
    job) is built with that app's preset instead; the folder's code, not the Dockerfile, is the app."""
    if framework != "docker":
        return framework, True
    from .buildpolicy import exposed_port, start_instruction
    dockerfile = read("Dockerfile") or ""
    if exposed_port(dockerfile) is not None or "package.json" in top_level(files):
        return framework, True
    fw, start, _port = suggest_start(files, read)
    if fw and not _runs_entry(start_instruction(dockerfile), start):
        return fw, True
    return framework, bool(fw)


def _runs_entry(dockerfile_start: str, start: str) -> bool:
    """Whether the Dockerfile's start command already names the module or file of ``start``."""
    target = next((w for w in start.split()[1:] if ":" in w or w.endswith(".py")), "")
    module = target.split(":")[0].removesuffix(".py").replace("/", ".")
    return bool(module) and (module in dockerfile_start or module.replace(".", "/") in dockerfile_start)


def nested_app(files: set, read, skip=("docs",), limit: int = 6) -> tuple:
    """(preset, folder) of the app in a folder, or (None, ""). Several folders can hold a project
    (phase-1/, phase-2/, ...): the latest numbered version is tried first (latest_first), and one
    that serves a web page wins over one whose Dockerfile only runs a script (production 2026-11-18,
    cortex.demo: phase-1's Dockerfile runs a batch job)."""
    first = (None, "")
    roots = latest_first(nested_roots(files))[:limit]
    # Then folders whose Python code serves a page (no requirements.txt there, or deeper down).
    roots += [r for r in code_roots(files, read) if r not in roots][:limit]
    for sub in roots:
        inner_files = {f[len(sub) + 1:] for f in files if f.startswith(sub + "/")}
        inner_read = (lambda p, sub=sub: read(f"{sub}/{p}"))
        inner = choose(inner_files, inner_read)
        if not inner or inner in skip:
            continue
        inner, web = _folder_app(inner, inner_files, inner_read)
        if web:
            return inner, sub
        if first[0] is None:
            first = (inner, sub)
    return first


def detect(files: set, read, skip=("docs",)) -> tuple:
    """(preset, root folder) of the project: the top level, or the folder that holds the app when the
    top holds nothing runnable (only a README, notebooks, a compose file Codeskys cannot deploy...).
    (None, "") when nothing runs; ("compose", "") when only an undeployable compose file was found, so
    its own explanation is reported."""
    framework = choose(files, read)
    if framework not in (None, "docs"):
        return framework, ""
    inner, sub = nested_app(files, read, skip=skip)
    if inner:
        return inner, sub
    if compose_problem(files, read):
        return "compose", ""
    return framework, ""


def classify(files: set, read) -> dict:
    """{"category", "framework", "detail"} for the repository review.

    Categories: ready, configure, multi, non_web, unsafe, empty."""
    from .buildpolicy import entrypoint_problem
    from .dockerfiles import DockerfileError, settings
    if not files:
        return {"category": "empty", "framework": None, "detail": "the repository has no files"}
    unsafe = unsafe_reason(files, read)
    if unsafe:
        return {"category": "unsafe", "framework": None, "detail": unsafe}
    framework, sub = detect(files, read)
    if sub:
        # The app is in a folder: Codeskys sets the Root directory itself (engine._autodetect).
        inner = classify({f[len(sub) + 1:] for f in files if f.startswith(sub + "/")}, lambda p: read(f"{sub}/{p}"))
        return inner | {"root_dir": sub, "detail": f"in {sub}/: {inner['detail']}"}
    if framework is None:
        unsupported = unsupported_reason(files, read)
        if unsupported:
            return {"category": "configure", "framework": None, "detail": unsupported}
        return {"category": "non_web", "framework": None, "detail": describe_non_web(files)}
    if framework == "docs":
        return {"category": "non_web", "framework": "docs",
                "detail": f"{describe_non_web(files)} (a notebook/README preview can be published)"}
    if framework == "compose":
        try:
            plan = multiservice.plan(multiservice.parse(read(multiservice.find_compose(top_level(files))) or ""), files)
        except multiservice.ComposePlanError as exc:
            return {"category": "configure", "framework": "compose", "detail": str(exc)}
        names = ", ".join(f"{s['name']}" + (f" ({s['image']})" if s["kind"] == "data" else "")
                          for s in plan["services"])
        detail = f"services: {names}; public port {plan['port']}"
        unknown = [k for k in plan["required_db_env"] if k not in plan["db_credentials"]]
        if unknown:
            return {"category": "configure", "framework": "compose",
                    "detail": f"{detail}; needs environment variables {', '.join(unknown[:8])}"}
        if plan["db_credentials"]:
            detail += f"; Codeskys prepares {', '.join(sorted(plan['db_credentials'])[:8])}"
        return {"category": "multi", "framework": "compose", "detail": detail}
    if framework == "docker":
        return {"category": "ready", "framework": "docker", "detail": "builds from its own Dockerfile"}
    project = {"framework": framework, "install_command": "", "build_command": "",
               "start_command": entry_start(framework, files, read) or "",
               "output_dir": "", "port": None, "node_version": "20", "root_dir": ""}
    project |= auto_settings(project, files, read)[0]      # what a deployment works out by itself
    try:
        s = settings(project)
    except DockerfileError as exc:
        return {"category": "configure", "framework": framework, "detail": str(exc)}
    problem = entrypoint_problem(project, s | {"label": FRAMEWORKS[framework]["name"]}, files)
    if problem:
        return {"category": "configure", "framework": framework, "detail": problem}
    return {"category": "ready", "framework": framework, "detail": f"{FRAMEWORKS[framework]['name']} preset"}


# ---------------------------------------------------------------- automatic build settings

# Import name -> PyPI package, for imports a requirements.txt forgets. Only well-known packages: an
# unknown import may be a local module, so it is reported, never installed.
PY_IMPORTS = {
    "numpy": "numpy", "pandas": "pandas", "matplotlib": "matplotlib", "seaborn": "seaborn", "plotly": "plotly",
    "scipy": "scipy", "sklearn": "scikit-learn", "streamlit": "streamlit", "flask": "flask", "fastapi": "fastapi",
    "uvicorn": "uvicorn", "gunicorn": "gunicorn", "django": "django", "requests": "requests", "bs4": "beautifulsoup4",
    "yaml": "pyyaml", "dotenv": "python-dotenv", "PIL": "pillow", "cv2": "opencv-python-headless",
    "openpyxl": "openpyxl", "xlrd": "xlrd", "duckdb": "duckdb", "sqlalchemy": "sqlalchemy",
    "psycopg2": "psycopg2-binary", "psycopg": "psycopg[binary]", "pymysql": "pymysql", "pymongo": "pymongo",
    "redis": "redis", "joblib": "joblib", "statsmodels": "statsmodels", "altair": "altair", "dash": "dash",
    "gradio": "gradio", "jinja2": "jinja2", "pydantic": "pydantic", "httpx": "httpx", "aiohttp": "aiohttp",
    "nltk": "nltk", "textblob": "textblob", "wordcloud": "wordcloud", "folium": "folium",
    "streamlit_folium": "streamlit-folium", "reportlab": "reportlab", "pyarrow": "pyarrow", "tabulate": "tabulate",
    "tqdm": "tqdm", "xgboost": "xgboost", "lightgbm": "lightgbm", "flask_cors": "flask-cors",
    "flask_sqlalchemy": "flask-sqlalchemy", "flask_login": "flask-login", "flask_wtf": "flask-wtf",
    "wtforms": "wtforms", "markdown": "markdown", "docx": "python-docx", "pptx": "python-pptx", "pypdf": "pypdf",
    "PyPDF2": "PyPDF2", "fitz": "pymupdf", "openai": "openai", "anthropic": "anthropic",
    "dateutil": "python-dateutil", "pytz": "pytz", "networkx": "networkx", "sympy": "sympy", "polars": "polars",
    "shap": "shap", "fpdf": "fpdf2", "qrcode": "qrcode", "werkzeug": "werkzeug", "starlette": "starlette",
    "multipart": "python-multipart",
}
# Installed by pip under a different name than the import (requirements.txt lists the package name).
_PY_ALIASES = {"scikit-learn": {"sklearn"}, "beautifulsoup4": {"bs4"}, "pyyaml": {"yaml"}, "python-dotenv": {"dotenv"},
               "pillow": {"PIL"}, "opencv-python": {"cv2"}, "opencv-python-headless": {"cv2"},
               "opencv-contrib-python": {"cv2"}, "psycopg2-binary": {"psycopg2"}, "psycopg-binary": {"psycopg"},
               "python-docx": {"docx"}, "python-pptx": {"pptx"}, "pymupdf": {"fitz"}, "python-dateutil": {"dateutil"},
               "fpdf2": {"fpdf"}, "python-multipart": {"multipart"}, "flask-cors": {"flask_cors"},
               "flask-sqlalchemy": {"flask_sqlalchemy"}, "flask-login": {"flask_login"}, "flask-wtf": {"flask_wtf"},
               "streamlit-folium": {"streamlit_folium"}}
# Never added automatically: gigabytes, or a GPU build the student must choose.
_PY_TOO_BIG = {"torch", "tensorflow", "keras", "jax"}
# Packages that pull these in, so their imports are satisfied without being listed.
_PY_BRINGS = {"streamlit": {"pandas", "numpy", "altair", "PIL", "requests", "pyarrow"},
              "dash": {"flask", "plotly", "werkzeug"}, "fastapi": {"starlette", "pydantic"},
              "flask": {"jinja2", "werkzeug"}, "gradio": {"numpy", "pandas", "PIL", "httpx", "fastapi", "uvicorn"},
              "seaborn": {"matplotlib", "numpy", "pandas"}, "scikit-learn": {"numpy", "scipy", "joblib"},
              "pandas": {"numpy", "dateutil", "pytz"}, "statsmodels": {"numpy", "scipy", "pandas"},
              "matplotlib": {"numpy"}, "django": {"sqlparse"}, "streamlit-folium": {"folium"}}
_IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+([A-Za-z_]\w*)[\w.]*[ \t]+import\b|import[ \t]+([A-Za-z_][\w. \t,]*))", re.M)
_PY_SCAN_LIMIT = 50


def _python_sources(files) -> list:
    """The project's own Python files that run in the app: top level and one folder down (pages/,
    app/, ...), not tests, virtual environments or migrations."""
    skip = ("test", "tests", "venv", ".venv", "env", "node_modules", "migrations", "docs", "examples")
    found = [f for f in files if f.endswith(".py") and f.count("/") <= 1
             and not any(seg in skip or seg.startswith(".") for seg in f.split("/")[:-1])
             and not f.rsplit("/", 1)[-1].startswith("test_")]
    return sorted(found, key=lambda f: (f.count("/"), f))[:_PY_SCAN_LIMIT]


def python_imports(files, read) -> set:
    """Top-level module names the project's own Python code imports (its own modules left out)."""
    import sys
    local = {f.rsplit("/", 1)[-1][:-3] for f in files if f.endswith(".py")}
    local |= {f.split("/")[0] for f in files if "/" in f}
    # Packages below conventional source roots are local, not PyPI dependencies.
    for f in files:
        parts = f.split("/")
        if len(parts) >= 3 and parts[0] in ("src", "backend") and parts[-1] == "__init__.py":
            local.add(parts[1])
    names = set()
    for f in _python_sources(files):
        for m in _IMPORT.finditer(read(f) or ""):
            if m.group(1):
                names.add(m.group(1))
            else:
                names |= {part.split()[0].split(".")[0] for part in m.group(2).split(",") if part.split()}
    return {n for n in names if n and n not in sys.stdlib_module_names and n not in local and n != "__future__"}


def missing_python_packages(files, read) -> tuple:
    """(PyPI packages to add, unknown imports) for imports the project's requirements do not cover.
    Without a requirements.txt every known import is added."""
    from .gitinfo import _requirement_names
    listed = _requirement_names(read("requirements.txt") or "") if "requirements.txt" in files else set()
    covered = set()
    for name in listed:
        covered |= {name, name.replace("-", "_")} | _PY_ALIASES.get(name, set()) | _PY_BRINGS.get(name, set())
    add, unknown = [], []
    for name in sorted(python_imports(files, read)):
        if name in covered or name.lower() in covered or name.lower().replace("_", "-") in covered:
            continue
        package = PY_IMPORTS.get(name)
        if package and name not in _PY_TOO_BIG:
            if package not in add:
                add.append(package)
        else:
            unknown.append(name)
    return add, unknown


_FILE_DB = re.compile(r"""["']([\w./-]*?([\w-]+\.(?:duckdb|sqlite3?|db)))["']""")
_DB_SCRIPT = re.compile(r"^(?:build|init|create|setup|load|seed|prepare|make|populate)[_-]?\w*\.py$"
                        r"|^\w*_?(?:db|database)\.py$", re.I)
_PREFERRED_DB_SCRIPTS = ("build_db.py", "init_db.py", "setup_db.py", "create_db.py", "seed_db.py", "build_database.py",
                         "init_database.py", "create_database.py", "setup_database.py")
_SELF_INIT = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)|\.to_sql\(|run_path\(|executescript\("
                        r"|create_all\(", re.I)


def file_database(files, read) -> dict:
    """{"name", "file", "script", "candidates"} when the app opens a local database file (DuckDB,
    SQLite) that is not in the repository and does not create it itself; {} otherwise. ``script`` is
    the one script that builds it ("" when none or several could)."""
    present = {f.rsplit("/", 1)[-1] for f in files}
    sources = _python_sources(files)
    for f in sources:
        text = read(f) or ""
        if "connect(" not in text:
            continue
        m = _FILE_DB.search(text)
        if not m or m.group(2) in present:
            continue
        if _SELF_INIT.search(text):
            return {}                                       # the app makes its own tables
        candidates = []
        for g in sources:
            if g == f or "/" in g or not _DB_SCRIPT.match(g):
                continue
            body = read(g) or ""
            if "connect(" in body and (_SELF_INIT.search(body) or "read_csv" in body or "INSERT" in body.upper()):
                candidates.append(g)
        preferred = [c for c in candidates if c in _PREFERRED_DB_SCRIPTS]
        script = preferred[0] if preferred else (candidates[0] if len(candidates) == 1 else "")
        return {"name": m.group(2), "file": f, "script": script, "candidates": candidates}
    return {}


def django_static_root(files, read) -> bool:
    """Whether a Django settings file sets STATIC_ROOT at its top level (so collectstatic can always run).
    True when no settings file is found (nothing to judge: the preset's build stays as it is)."""
    found = sorted(f for f in files if f.endswith("/settings.py") and f.count("/") <= 2)[:3]
    if not found:
        return True
    return any(re.search(r"^STATIC_ROOT\s*=", read(f) or "", re.M) for f in found)


def django_sqlite(files, read) -> bool:
    """A Django project whose settings use the default SQLite database (and no database URL)."""
    for f in sorted(f for f in files if f.endswith("/settings.py") and f.count("/") <= 2)[:3]:
        text = read(f) or ""
        if "sqlite3" in text and not re.search(r"DATABASE_URL|dj_database_url|postgres|mysql|oracle", text, re.I):
            return True
    return False


# Database and cache servers an app's dependencies need: the packages (or Maven groups) that show it.
_SERVICE_PY = {"postgresql": {"psycopg2", "psycopg2-binary", "psycopg", "asyncpg", "pg8000"},
               "mysql": {"mysqlclient", "pymysql", "mysql-connector-python", "aiomysql"},
               "mongodb": {"pymongo", "motor", "mongoengine", "beanie"}, "redis": {"redis", "aioredis", "rq", "celery"}}
_SERVICE_NODE = {"postgresql": {"pg", "postgres", "pg-promise"}, "mysql": {"mysql", "mysql2"},
                 "mongodb": {"mongoose", "mongodb"}, "redis": {"redis", "ioredis", "bull", "bullmq"}}
_SERVICE_JAVA = {"postgresql": ("org.postgresql",), "mysql": ("mysql-connector", "com.mysql"),
                 "mongodb": ("spring-boot-starter-data-mongodb",), "redis": ("spring-boot-starter-data-redis",)}
SERVICE_NAMES = {"postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "redis": "Redis"}
_SERVICE_ENV = re.compile(r"\b(DATABASE_URL|DB_[A-Z_]+|POSTGRES_[A-Z_]+|MYSQL_[A-Z_]+|MONGO[A-Z_]*|"
                          r"REDIS_[A-Z_]+|SPRING_DATASOURCE_[A-Z_]+)\b")


def external_services(files, read) -> list:
    """[(service, evidence)] for databases/caches the project's dependencies need a server for."""
    from .gitinfo import _requirement_names
    top, found = top_level(files), []
    reqs = _requirement_names(read("requirements.txt") or "") if "requirements.txt" in top else set()
    deps = set()
    if "package.json" in top:
        try:
            pkg = json.loads(read("package.json") or "{}")
            deps = set(pkg.get("dependencies") or {}) if isinstance(pkg, dict) else set()
        except (ValueError, AttributeError):
            deps = set()
    java = " ".join(read(f) or "" for f in JAVA_BUILD_FILES if f in top)
    for service in SERVICE_NAMES:
        hit = sorted(reqs & _SERVICE_PY[service]) or sorted(deps & _SERVICE_NODE[service])
        if not hit and "com.h2database" not in java:          # H2 is the app's own in-memory database
            hit = [w for w in _SERVICE_JAVA[service] if w in java][:1]
        if not hit and "@prisma/client" in deps and "prisma/schema.prisma" in files:
            if re.search(rf'provider\s*=\s*"{service}"', read("prisma/schema.prisma") or ""):
                hit = ["@prisma/client"]
        if hit:
            found.append((service, hit[0]))
    return found


def service_env_names(files, read) -> list:
    """Environment variable names for databases/caches that the project's code reads."""
    names = set()
    sources = _python_sources(files) + sorted(f for f in top_level(files) if f.endswith((".js", ".mjs", ".ts")))[:10]
    sources += [f for f in (".env.example", ".env.sample", "src/main/resources/application.properties") if f in files]
    for f in sources:
        names |= set(_SERVICE_ENV.findall(read(f) or ""))
    return sorted(names)[:12]


_PARENT_REF = re.compile(r"""\.parents\[(\d)\]|((?:\.parent){2,})\b|["'](?:\.\./)+[\w.-]"""
                         r"""|path\.(?:join|resolve)\(__dirname,\s*["']\.\.["']""")


def reaches_outside(files, read) -> bool:
    """Whether the code (in its root directory) opens files in folders next to it: ``../data``,
    ``Path(__file__).parents[2]`` from pages/x.py, ``path.join(__dirname, '..')``."""
    for f in _python_sources(files) + sorted(f for f in top_level(files) if f.endswith((".js", ".mjs", ".cjs")))[:10]:
        depth = f.count("/")                                # parents[depth] is the root directory itself
        for m in _PARENT_REF.finditer(read(f) or ""):
            if m.group(1) is not None:
                if int(m.group(1)) > depth:
                    return True
            elif m.group(2):
                if m.group(2).count(".parent") - 1 > depth:
                    return True
            else:
                return True
    return False


_JAVA_VERSION = re.compile(r"<(?:java\.version|maven\.compiler\.(?:release|source|target))>\s*(?:1\.)?(\d+)"
                           r"|JavaLanguageVersion\.of\(\s*(\d+)\s*\)|JavaVersion\.VERSION_(?:1_)?(\d+)"
                           r"|sourceCompatibility\s*=\s*['\"]?(?:1\.)?(\d+)")


def java_version(files, read) -> tuple:
    """(JDK, why): the project's Java version, raised to 17 (the oldest offered; Spring Boot 3 needs it)."""
    from .dockerfiles import DEFAULT_JAVA, JAVA_VERSIONS
    for f in JAVA_BUILD_FILES:
        if f in top_level(files):
            m = _JAVA_VERSION.search(read(f) or "")
            if m:
                asked = int(next(g for g in m.groups() if g))
                chosen = next((v for v in JAVA_VERSIONS if int(v) >= asked), JAVA_VERSIONS[-1])
                why = f"{f} asks for Java {asked}" + ("" if str(asked) == chosen else f"; building with Java {chosen}")
                return chosen, why
    return DEFAULT_JAVA, f"no Java version is set; building with Java {DEFAULT_JAVA}"


def _php_allows(spec: str, version: str) -> bool:
    """Whether a Composer constraint ("^8.2", ">=8.1 <8.4", "~8.2.0", "8.3.*", "^8.1|^8.2") allows a
    PHP minor version. Unknown forms allow it (the build then reports the real problem)."""
    v = _vtuple(version)[:2]
    for alternative in re.split(r"\s*\|\|?\s*", spec.strip()):
        ok = True
        for part in re.split(r"[\s,]+", alternative.strip()):
            m = re.match(r"^(\^|~|>=|<=|>|<|==?|!=)?v?(\d+)(?:\.(\d+|\*))?(?:\.(\d+|\*))?$", part)
            if not m:
                continue
            op, major = m.group(1) or "=", int(m.group(2))
            minor = int(m.group(3)) if m.group(3) and m.group(3) != "*" else None
            base = (major, minor or 0)
            if op == "^":
                ok &= v[0] == major and v >= base
            elif op == "~":
                ok &= (v[0] == major and v >= base) if m.group(4) is None else v == base
            elif op == ">=":
                ok &= v >= base
            elif op == ">":
                ok &= v > base if minor is not None else v[0] > major
            elif op == "<=":
                ok &= v <= base
            elif op == "<":
                ok &= v < base
            elif op == "!=":
                ok &= v != base
            else:
                ok &= v[0] == major and (minor is None or v[1] == minor)
        if ok:
            return True
    return False


def php_version(files, read) -> tuple:
    """(PHP version, why): the newest offered version composer.json's "php" requirement allows."""
    from .dockerfiles import DEFAULT_PHP, PHP_VERSIONS
    spec = ""
    if "composer.json" in top_level(files):
        try:
            spec = str(((json.loads(read("composer.json") or "{}") or {}).get("require") or {}).get("php") or "")
        except (ValueError, AttributeError):
            spec = ""
    if not spec:
        return DEFAULT_PHP, f"no PHP version is set; building with PHP {DEFAULT_PHP}"
    allowed = [v for v in PHP_VERSIONS if _php_allows(spec, v)]
    if not allowed:
        return DEFAULT_PHP, (f"composer.json asks for PHP {spec[:40]}, which Codeskys does not offer "
                             f"({', '.join(PHP_VERSIONS)}); building with {DEFAULT_PHP}")
    return allowed[-1], f"composer.json allows PHP {spec[:40]}"


_SVELTE_CONFIGS = ("svelte.config.js", "svelte.config.mjs", "svelte.config.cjs", "svelte.config.ts")
_SVELTE_ADAPTER = re.compile(r"""(?:from\s+|require\(\s*)["'](@sveltejs/adapter-[\w-]+|svelte-adapter-[\w-]+)["']""")
_SVELTE_OUT = re.compile(r"""adapter\(\s*\{[^}]*\bout\s*:\s*["']([A-Za-z0-9._/-]+)["']""", re.S)


def svelte_adapter(files, read) -> tuple:
    """(adapter package or "", its output folder or ""): what svelte.config.* builds with."""
    config = next((f for f in _SVELTE_CONFIGS if f in top_level(files)), None)
    text = (read(config) or "") if config else ""
    m = _SVELTE_ADAPTER.search(text)
    out = _SVELTE_OUT.search(text)
    folder = out.group(1).strip("/").removeprefix("./") if out else ""
    return (m.group(1) if m else ""), (folder if folder and ".." not in folder.split("/") else "")


def svelte_problem(files, read) -> str:
    """Why a SvelteKit project cannot run as a Node server here, or "". Only @sveltejs/adapter-node
    builds a server ("node build"); the others build for one hosting platform (or a static site)."""
    adapter, _out = svelte_adapter(files, read)
    if adapter in ("", "@sveltejs/adapter-node"):
        return ""                                   # no adapter found: the build reports the real problem
    if adapter == "@sveltejs/adapter-static":
        return ("This SvelteKit app uses @sveltejs/adapter-static, so it builds a static site, not a server. "
                "In Project → Settings choose the Static HTML preset with Install command \"npm install\", Build "
                "command \"npm run build\" and Output directory \"build\" (or the folder set in svelte.config.js), "
                "then deploy again.")
    platform = "the platform it auto-detects (Vercel, Netlify, Cloudflare ...)" if adapter.endswith("adapter-auto") \
        else adapter.rsplit("adapter-", 1)[-1].replace("-", " ").title()
    return (f"This SvelteKit app uses {adapter}, which builds it for {platform}, so there is no Node.js server to "
            "run on Codeskys. Codeskys runs SvelteKit with @sveltejs/adapter-node: in your repository run "
            "\"npm install -D @sveltejs/adapter-node\" and import it in svelte.config.js instead of "
            f"{adapter} (import adapter from '@sveltejs/adapter-node'), then deploy again.")


_NODE_PART = re.compile(r"(>=|<=|>|<|=|\^|~)?\s*v?(\d+)(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?")


def _node_allows(spec: str, major: str) -> bool:
    """Whether an npm "engines.node" range ("^18.18.0 || >=20.9.0", ">=22.12.0", "20.x", "18 - 22") allows
    the newest release of a Node major (the images follow the latest minor). Unknown forms allow it."""
    v = (int(major), 999, 999)
    for alternative in str(spec).split("||"):
        alternative = alternative.strip()
        hyphen = re.match(r"^v?(\d+)\S*\s+-\s+v?(\d+)", alternative)
        if hyphen:
            if int(hyphen.group(1)) <= v[0] <= int(hyphen.group(2)):
                return True
            continue
        parts = [m for m in _NODE_PART.finditer(alternative) if m.group(0).strip()]
        if not parts:
            return True
        ok = True
        for m in parts:
            op, a = m.group(1) or "=", int(m.group(2))
            wild = not (m.group(3) or "").isdigit()
            base = (a, 0 if wild else int(m.group(3)), int(m.group(4)) if (m.group(4) or "").isdigit() else 0)
            if op in ("=", "^", "~"):
                ok &= v[0] == a and v >= base
            elif op == ">=":
                ok &= v >= base
            elif op == ">":
                ok &= v[0] > a if wild else v > base
            elif op == "<":
                ok &= v[0] < a if wild else v < base
            elif op == "<=":
                ok &= v[0] <= a if wild else v <= base
        if ok:
            return True
    return False


def node_version(files, read) -> tuple:
    """(Node major or None, why): the offered Node version the project needs when the default does not
    fit: package.json "engines", .nvmrc/.node-version, and the engines of its direct dependencies in
    package-lock.json (e.g. astro 7 needs Node >=22.12). None when the default fits or nothing is known."""
    from .dockerfiles import DEFAULT_NODE, NODE_IMAGES
    top = top_level(files)
    needs = []
    try:
        pkg = json.loads(read("package.json") or "{}") if "package.json" in top else {}
    except ValueError:
        pkg = {}
    pkg = pkg if isinstance(pkg, dict) else {}
    engines = pkg.get("engines") if isinstance(pkg.get("engines"), dict) else {}
    if isinstance(engines.get("node"), str):
        needs.append((engines["node"], "package.json engines"))
    for f in (".nvmrc", ".node-version"):
        if f in top:
            m = re.match(r"^\s*v?(\d+)", read(f) or "")
            if m:
                needs.append((m.group(1), f))
    if "package-lock.json" in top:
        direct = set(pkg.get("dependencies") or {}) | set(pkg.get("devDependencies") or {})
        try:
            locked = (json.loads(read("package-lock.json") or "{}") or {}).get("packages") or {}
        except (ValueError, AttributeError):
            locked = {}
        for dep in sorted(direct):
            entry = locked.get(f"node_modules/{dep}") if isinstance(locked, dict) else None
            spec = ((entry or {}).get("engines") or {}).get("node") if isinstance((entry or {}).get("engines"), dict) else None
            if isinstance(spec, str):
                needs.append((spec, f"{dep} {entry.get('version', '')} needs Node {spec}".replace("  ", " ")))
    if not needs or all(_node_allows(s, DEFAULT_NODE) for s, _w in needs):
        return None, ""
    fits = [v for v in NODE_IMAGES if all(_node_allows(s, v) for s, _w in needs)]
    why = "; ".join(w for s, w in needs if not _node_allows(s, DEFAULT_NODE))
    if not fits:
        return None, why
    above = [v for v in fits if int(v) > int(DEFAULT_NODE)]
    return (min(above, key=int) if above else max(fits, key=int)), why


_OUT_FLAG = re.compile(r"(?:--dest|--outDir|--out-dir|--output-path|--output)[=\s]+[\"']?([A-Za-z0-9._/-]+)")
_MOVE = re.compile(r"\b(?:mv|cp\s+-r)\s+([A-Za-z0-9._-]+)/?\s+([A-Za-z0-9._-]+)/?\s*(?:$|&&|;)")


def _get(row, key):
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


_PRESET_FIELDS = {"install_command": "install", "build_command": "build", "output_dir": "output",
                  "start_command": "start"}


def own_settings(project) -> dict:
    """The command settings the student chose: each field's value, or "" when it is empty or exactly
    the preset's default. The create form fills the preset's defaults in, so an untouched form sends
    them; they must not count as the student's own (which automatic settings never replace)."""
    preset = FRAMEWORKS.get(_get(project, "framework") or "", {})
    out = {}
    for field, key in _PRESET_FIELDS.items():
        value = (_get(project, field) or "").strip()
        out[field] = "" if value == (preset.get(key) or "").strip() else value
    return out


def build_output(package_json: str | None, default: str) -> str:
    """The folder package.json's build script writes the site to, when the script says so
    (``vite build --outDir site``, ``vue-cli-service build --dest _static``, ``... && mv build _static``),
    else ""."""
    try:
        pkg = json.loads(package_json or "{}")
        script = str(((pkg.get("scripts") or {}) if isinstance(pkg, dict) else {}).get("build") or "")
    except (ValueError, AttributeError):
        return ""
    out = ""
    m = _OUT_FLAG.search(script)
    if m:
        out = m.group(1)
    for src, dest in _MOVE.findall(script):
        if src.strip("./") in (default, out):
            out = dest
    out = out.strip().removeprefix("./").strip("/")
    return out if out and ".." not in out.split("/") and not out.startswith("/") else ""


def auto_settings(project, files, read, env_keys=(), managed_db: bool = False) -> tuple:
    """(overrides, generate options, notes) that make a framework project build without manual
    settings. ``overrides`` fill command fields the student left empty (a command the student set is
    never changed); ``generate options`` go to dockerfiles.generate (java, assets); ``notes`` are
    (message, level) lines for the build log. ``env_keys``: the project's environment variable names
    (a database the student already configured is not reported). ``managed_db``: Codeskys may run the
    databases the project needs next to it (options["databases"], see manageddb). Nothing is saved: it
    is worked out again on every deploy."""
    from .dockerfiles import PYTHON_FRAMEWORKS, settings
    fw = project["framework"]
    own = own_settings(project)
    overrides, options, notes = {}, {}, []
    if fw not in FRAMEWORKS or fw in ("docker", "compose", "docs", "static"):
        return overrides, options, notes
    preset = settings({"framework": fw})
    top = top_level(files)
    if preset["static"] and preset["build"] and not own["output_dir"] and not own["build_command"] \
            and "package.json" in top:
        out = build_output(read("package.json"), preset["output"])
        if out and out != preset["output"]:
            overrides["output_dir"] = out
            notes.append((f"The build script writes the site to {out}/ (not {preset['output']}/), so the site is "
                          f"published from {out}/.", "info"))
    elif preset["static"] and preset["build"] and own["output_dir"] and not own["build_command"] and "package.json" in top:
        # The student's own Output directory is kept; when the build script names another folder, say so before
        # the build (a build failure has no output Codeskys can show).
        out, mine = build_output(read("package.json"), preset["output"]), own["output_dir"].strip("/")
        if out and out != mine:
            notes.append((f"The Output directory is {mine}/, but the build script writes the site to {out}/, so the "
                          f"build will stop when {mine}/ does not exist. Set the Output directory to {out} in Project → "
                          "Settings (or clear it).", "warn"))
            options["output_mismatch"] = (mine, out)
    own_node = str(_get(project, "node_version") or "").strip().lower()
    if fw not in PYTHON_FRAMEWORKS and fw not in ("spring", "php", "laravel") and "package.json" in top \
            and own_node in ("", "20", "20.x"):
        node, why = node_version(files, read)
        if node:
            overrides["node_version"] = f"{node}.x"
            notes.append((f"Node.js {node}: {why}.", "info"))
        elif why:
            notes.append((f"No offered Node.js version fits ({why}); building with Node.js 20.", "warn"))
    if fw == "svelte" and not own["start_command"]:
        adapter, out = svelte_adapter(files, read)
        if adapter == "@sveltejs/adapter-node" and out and out != "build":
            overrides["start_command"] = f"node {out}"
            notes.append((f"svelte.config.js builds the server into {out}/, so it starts with \"node {out}\".", "info"))
    if fw in PYTHON_FRAMEWORKS and not own["install_command"]:
        add, unknown = missing_python_packages(files, read)
        if "requirements.txt" not in top and "pyproject.toml" in top:
            overrides["install_command"] = "pip install ."
            notes.append(("There is no requirements.txt; installing the project from pyproject.toml.", "info"))
        elif "requirements.txt" not in top:
            # "true": nothing to install (an empty command would mean the preset's pip install -r requirements.txt).
            overrides["install_command"] = ("pip install " + " ".join(add)) if add else "true"
            notes.append(("There is no requirements.txt; " + (
                f"installing the packages the code imports: {', '.join(add)}." if add
                else "the code imports no packages Codeskys knows to install."), "warn"))
        elif add:
            overrides["install_command"] = preset["install"] + " && pip install " + " ".join(add)
            notes.append((f"requirements.txt does not list {', '.join(add)}, which the code imports; installing "
                          "them too. Add them to requirements.txt to choose their versions.", "warn"))
        if unknown:
            notes.append(("The code also imports " + ", ".join(unknown[:8]) + ", which requirements.txt does not "
                          "list. If the app fails with ModuleNotFoundError, add the package that provides it.", "warn"))
    if fw == "django" and not own["build_command"] and not django_static_root(files, read):
        # STATIC_ROOT only for another host (Render, Heroku: "if not DEBUG:"): collectstatic cannot run, and
        # in DEBUG mode Django serves the static files itself. The build log keeps collectstatic's error.
        overrides["build_command"] = (preset["build"] + " || echo 'Codeskys: collectstatic did not run (STATIC_ROOT is "
                                      "not set for this server); continuing.' >&2")
        notes.append(("settings.py sets STATIC_ROOT only in some cases, so \"collectstatic\" may not run here; the "
                      "build continues without it. Set STATIC_ROOT unconditionally (for example BASE_DIR / "
                      "\"staticfiles\") if the app needs collected static files.", "warn"))
    if fw == "django" and not own["build_command"] and django_sqlite(files, read):
        overrides["build_command"] = overrides.get("build_command", preset["build"]) + " && python manage.py migrate --noinput"
        notes.append(("The Django settings use SQLite: the database is created with \"python manage.py migrate\" "
                      "during the build (it starts empty on every deployment).", "info"))
    elif fw in PYTHON_FRAMEWORKS and fw != "django" and not own["build_command"]:
        db = file_database(files, read)
        if db and db["script"]:
            overrides["build_command"] = f"python {db['script']}"
            notes.append((f"{db['file']} opens {db['name']}, which is not in the repository: it is built during the "
                          f"build with \"python {db['script']}\". Change the Build command in Project → Settings if "
                          "that is the wrong script.", "info"))
        elif db:
            which = f"Scripts that may build it: {', '.join(db['candidates'][:5])}. " if db["candidates"] else ""
            notes.append((f"{db['file']} opens {db['name']}, which is not in the repository and is not created by "
                          f"the app. {which}Set the Build command in Project → Settings to the command that "
                          "creates it, or commit the database file.", "warn"))
    if fw == "spring":
        options["java"], why = java_version(files, read)
        notes.append((f"Java {options['java']}: {why}.", "info"))
        if not own["build_command"]:
            # The wrapper may have been committed from Windows (CRLF): its copy in the build is fixed first.
            if "gradlew" in top:
                overrides["build_command"] = ("sed -i 's/\\r$//' gradlew && chmod +x gradlew && "
                                              "./gradlew bootJar -x test --no-daemon")
            elif top & {"build.gradle", "build.gradle.kts"} and "pom.xml" not in top:
                overrides["build_command"] = "gradle bootJar -x test --no-daemon"
            elif "mvnw" in top:
                overrides["build_command"] = ("sed -i 's/\\r$//' mvnw && chmod +x mvnw && "
                                              "./mvnw -B -q -DskipTests package")
    if fw in ("php", "laravel"):
        options["php"], why = php_version(files, read)
        notes.append((f"PHP {options['php']}: {why}.", "info"))
    if fw == "php":
        if not own["install_command"] and "composer.json" in top:
            overrides["install_command"] = FRAMEWORKS["laravel"]["install"]
        if not own["start_command"] and "index.php" not in top and "public/index.php" in files:
            overrides["start_command"] = "php -S 0.0.0.0:8000 -t public"
    if fw == "laravel" and "package.json" in top:
        try:
            pkg = json.loads(read("package.json") or "{}")
            options["assets"] = bool(isinstance(pkg, dict) and (pkg.get("scripts") or {}).get("build"))
        except (ValueError, AttributeError):
            options["assets"] = False
    services = external_services(files, read)
    env = service_env_names(files, read) if services else []
    configured = [k for k in env_keys if _SERVICE_ENV.fullmatch(k) or k in env]
    if services and not configured and managed_db:
        from . import manageddb
        options["databases"] = [s for s, _why in services]
        names = ", ".join(f"{SERVICE_NAMES[s]} ({why})" for s, why in services)
        notes.append((f"The app uses {names}: Codeskys runs {'it' if len(services) == 1 else 'them'} for this "
                      "deployment, private to the app, with generated credentials (not shown anywhere). The app "
                      "receives the connection settings as environment variables (DATABASE_URL, "
                      + ", ".join(sorted({"postgresql": "PGHOST", "mysql": "MYSQL_HOST", "mongodb": "MONGODB_URI",
                                          "redis": "REDIS_URL"}[s] for s, _w in services))
                      + ", ...). Set your own connection settings in Project → Settings → Environment variables to "
                        "use another database instead.", "info"))
        migrate = manageddb.migrate_command(fw, files, read) if set(options["databases"]) - {"redis"} else ""
        start = own["start_command"] or overrides.get("start_command") or preset["start"]
        if migrate and start and not re.search(r"\bmigrate\b|\bdb push\b|\bdb upgrade\b", start):
            overrides["start_command"] = f"{migrate} && {start}"
            notes.append((f"The database starts empty: \"{migrate}\" creates its tables before the app starts.",
                          "info"))
    elif services and not configured:
        names = ", ".join(f"{SERVICE_NAMES[s]} ({why})" for s, why in services)
        notes.append((f"The app uses {names}. Codeskys does not run a database server for a single-app project: "
                      "set the connection settings " + (f"({', '.join(env)}) " if env else "") + "in Project → "
                      "Settings → Environment variables (for example from a hosted database), or add a "
                      "docker-compose.yml with the database service and Codeskys runs it with generated "
                      "credentials.", "warn"))
        # Not a Dockerfile option: engine._auto_settings moves it to the readiness check, so a failed start
        # names the missing database first instead of only the generic start/port advice.
        options["missing_database"] = (" and ".join(SERVICE_NAMES[s] for s, _w in services)
                                       + (f" ({', '.join(env)})" if env else ""))
    return overrides, options, notes
