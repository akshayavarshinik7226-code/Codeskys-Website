"""What an app's own output says went wrong, as plain advice for the build log.

``explain(text, port)`` reads the last lines an app printed before it stopped (when the deployment
engine lets Codeskys see them) and returns one sentence per problem it recognises, most specific
first. It never guesses: output it does not recognise gives no advice.
"""
from __future__ import annotations

import re

from .projectscan import PY_IMPORTS

_RULES = [
    # (pattern, advice; {0}, {1}... are the pattern's groups, {port} the app's port)
    (re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'"),
     "The app imports {0}, which is not installed: add {pkg} to requirements.txt."),
    (re.compile(r"Error: Cannot find module '([^'./][^']*)'"),
     "The app needs the npm package {0}: add it to the dependencies in package.json (npm install {0})."),
    (re.compile(r"Error: Cannot find module '(\.{0,2}/[^']+)'"),
     "Node.js cannot find {0}: check the start command and that the file is in the repository (names are "
     "case-sensitive on the server)."),
    (re.compile(r"(?:EADDRINUSE|Address already in use).*?:(\d{2,5})"),
     "Two things in the app try to listen on port {0}; start only one web server."),
    (re.compile(r"(?:Running on|Listening on|listening at|Uvicorn running on|Local URL:)\s*https?://"
                r"(?:127\.0\.0\.1|localhost)(?::(\d+))?", re.I),
     "The app listens only on localhost, so visitors cannot reach it: make it listen on 0.0.0.0 (all network "
     "interfaces) on port {port}."),
    (re.compile(r"(?:Running on|Listening on|listening at|Uvicorn running on|Local URL:)\s*https?://"
                r"(?:0\.0\.0\.0|\[::\]|[\w.-]+):(\d+)", re.I),
     "The app listens on port {0}: if that is not {port}, set the Port in Project → Settings to {0}."),
    (re.compile(r"(?:OperationalError|SQLITE_ERROR|sqlite3\.OperationalError|CatalogException).*?"
                r"(?:no such table|Table with name) ?:? ?(\w+)", re.I),
     "The database has no table {0}: it was never created. Set the Build command to the script or migration "
     "that creates it (for Django: python manage.py migrate)."),
    (re.compile(r"(?:IO Error|Cannot open database|unable to open database file|No such file or directory)"
                r"[^\n]*?([\w./-]+\.(?:duckdb|sqlite3?|db))", re.I),
     "The database file {0} does not exist in the deployed app: commit it, or set the Build command to the "
     "script that creates it."),
    (re.compile(r"(?:Connection refused|ECONNREFUSED|could not connect to server|connection to server at|"
                r"Can't connect to MySQL server)[^\n]*?(?::|port )(5432|3306|27017|6379)", re.I),
     "The app tries to reach a database on port {0}, but none is running for it: set its connection "
     "settings in Project → Settings → Environment variables, or add a docker-compose.yml with the database."),
    (re.compile(r"KeyError: '([A-Z][A-Z0-9_]{2,})'"),
     "The app reads the environment variable {0}, which is not set: add it in Project → Settings → "
     "Environment variables."),
    (re.compile(r"(?:ImproperlyConfigured|ValueError|RuntimeError)[^\n]*?(?:environment variable|env var)[^\n]*?"
                r"([A-Z][A-Z0-9_]{2,})"),
     "The app needs the environment variable {0}: add it in Project → Settings → Environment variables."),
    (re.compile(r"FileNotFoundError: \[Errno 2\] No such file or directory: '([^']+)'"),
     "The app opens {0}, which is not in the deployed app: commit it, use a path relative to the code, or "
     "create it in the Build command."),
    (re.compile(r"UnsupportedClassVersionError.*?class file version (\d+)"),
     "The jar was compiled for a newer Java than the one running it: set <java.version> in pom.xml (or the "
     "Gradle toolchain) to the version the code needs."),
    (re.compile(r"Web server failed to start\. Port (\d+) was already in use"),
     "Spring Boot could not use port {0}; remove server.port from application.properties so SERVER_PORT applies."),
    (re.compile(r"No application encryption key has been specified"),
     "Laravel has no APP_KEY: add APP_KEY in Project → Settings → Environment variables (php artisan key:generate "
     "--show prints one)."),
    (re.compile(r"Vite manifest not found"),
     "Laravel cannot find its built assets: make sure package.json has a \"build\" script (vite build)."),
    (re.compile(r"(?:Killed|MemoryError|JavaScript heap out of memory|OutOfMemoryError)"),
     "The app ran out of memory: use smaller models or data, or ask for a larger memory limit."),
    (re.compile(r"DisallowedHost: Invalid HTTP_HOST header: '([^']+)'"),
     "Django refused the address {0}: add it to ALLOWED_HOSTS (or read ALLOWED_HOSTS from the environment)."),
    (re.compile(r"(?:SyntaxError|IndentationError): ([^\n]{1,120})"),
     "The code has a syntax error ({0}): it must run with the Python version shown at the top of this log."),
]


def explain(text: str, port: int | str = "") -> list:
    """Advice for each recognised problem in an app's output (at most five, no repeats)."""
    advice = []
    for pattern, message in _RULES:
        m = pattern.search(text or "")
        if not m:
            continue
        groups = [g or "" for g in m.groups()]
        pkg = ""
        if groups and "{pkg}" in message:
            top = groups[0].split(".")[0]
            pkg = PY_IMPORTS.get(top, top)
        line = message.format(*groups, port=port, pkg=pkg)
        if "Port in Project" in line and groups and str(groups[0]) == str(port):
            continue                                        # it does listen on the right port
        if line not in advice:
            advice.append(line)
    return advice[:5]


_LISTENS = re.compile(r"(?:Running on|Listening on|listening at|listening on port|Uvicorn running on|Local URL:|"
                      r"Server (?:is )?(?:running|started|listening) (?:on|at)(?: port)?)\s*(?:https?://"
                      r"(?:0\.0\.0\.0|\[::\]|\*|[\w.-]+)?:)?(\d{2,5})\b", re.I)
_LOCAL_ONLY = re.compile(r"https?://(?:127\.0\.0\.1|localhost)(?::\d+)?", re.I)
_MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'")


def safe_fix(text: str, port, python: bool = False) -> tuple | None:
    """One change Codeskys may make by itself and deploy again, judged from the app's own output:
    ("port", N) when the app runs and listens on all interfaces on another port, ("package", name) when
    a Python app imports a package Codeskys knows the pip name of. None when the output does not show
    exactly one of those (anything else needs the student)."""
    text = text or ""
    ports = {int(m.group(1)) for m in _LISTENS.finditer(text) if not _LOCAL_ONLY.search(m.group(0))}
    ports = {p for p in ports if 1024 <= p <= 65535}
    if len(ports) == 1 and str(next(iter(ports))) != str(port):
        return "port", next(iter(ports))
    if python:
        m = _MISSING_MODULE.search(text)
        if m and m.group(1).split(".")[0] in PY_IMPORTS:
            return "package", PY_IMPORTS[m.group(1).split(".")[0]]
    return None
