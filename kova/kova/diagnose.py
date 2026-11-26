"""Rule-based diagnosis of failed builds and deployments.

No AI provider is needed: each rule is a regular expression over the deployment's
log and error text with a plain-language cause and fix. Rules are ordered from
most to least specific; each category is reported once, with the first log line
that matched so the dashboard can jump to it.
"""
from __future__ import annotations

import re

R = re.compile

RULES = [
    # category, pattern, title, suggestion (may use {1} for the first capture group)
    ("dependency", R(r"npm ERR! code ERESOLVE|ERESOLVE unable to resolve dependency tree|peer dep(?:endency)? conflict", re.I),
     "Conflicting npm peer dependencies",
     "Two packages need incompatible versions of a shared dependency. Align the versions in package.json, or set the "
     "install command to \"npm install --legacy-peer-deps\" in Project → Settings."),
    ("dependency", R(r"(?:npm ERR! code E404|404 Not Found - GET https://registry\.npmjs\.org/(\S+))"),
     "An npm package does not exist",
     "A dependency name or version in package.json is wrong (or the package is private). Fix it and push again."),
    ("lockfile", R(r"npm ci.*can only install packages when your package\.json and package-lock\.json|"
                   r"lockfile.*(?:out of date|not in sync|needs to be updated)|ERR_PNPM_OUTDATED_LOCKFILE|"
                   r"Your lockfile needs to be updated", re.I),
     "package.json and the lockfile disagree",
     "Run your package manager's install locally, commit the updated lockfile, and push."),
    ("dependency", R(r"Cannot find module '([^']+)'|Module not found: (?:Error: )?Can't resolve '([^']+)'"),
     "A JavaScript module is missing",
     "\"{1}\" is imported but not installed. Add it to \"dependencies\" in package.json (not only devDependencies if "
     "it is needed at runtime). Check the import path's capitalisation: Linux file names are case-sensitive."),
    ("dependency", R(r"ModuleNotFoundError: No module named '([^']+)'"),
     "A Python module is missing",
     "\"{1}\" is imported but not installed. Add it to requirements.txt and push again."),
    ("dependency", R(r"No matching distribution found for (\S+)|Could not find a version that satisfies the requirement (\S+)"),
     "A Python package version cannot be installed",
     "\"{1}\" is not available for Python 3.12 on Linux. Loosen the version pin in requirements.txt."),
    ("dependency", R(r"error: subprocess-exited-with-error|Failed building wheel for (\S+)|gcc: (?:error|fatal)", re.I),
     "A Python package needs compiling",
     "A dependency has no ready-made wheel and needs system build tools. Pin a version that ships wheels for Linux "
     "(e.g. psycopg2-binary instead of psycopg2), or deploy with your own Dockerfile."),
    ("runtime", R(r"The engine \"node\" is incompatible|Unsupported engine|requires? (?:a )?node(?:\.js)? (?:version )?[>=^~]* ?(\d+)", re.I),
     "Node.js version mismatch",
     "The project asks for a different Node.js version. Choose 18.x, 20.x or 22.x in Project → Settings to match "
     "\"engines\" in package.json."),
    ("runtime", R(r"requires-python|Requires-Python|requires a different Python", re.I),
     "Python version mismatch",
     "A package needs a different Python version. Codeskys builds with Python 3.12: update the package or the pin."),
    ("script", R(r"npm ERR! Missing script: \"?(\w[\w:-]*)\"?|error Command \"(\w+)\" not found|"
                 r"ERR_PNPM_NO_SCRIPT.*?(\w+)"),
     "A package.json script is missing",
     "The \"{1}\" script does not exist in package.json. Add it, or change the command in Project → Settings."),
    ("memory", R(r"JavaScript heap out of memory|FATAL ERROR: Reached heap limit|MemoryError|exit code 137|"
                 r"\bKilled\b|OOMKilled|signal: killed", re.I),
     "The build ran out of memory",
     "The process exceeded its memory limit. Reduce the build (e.g. disable source maps), or ask an administrator "
     "for a higher memory limit. For Node builds, NODE_OPTIONS=--max-old-space-size=384 can help."),
    ("timeout", R(r"Timed out after \d+ minutes|ETIMEDOUT|timed out", re.I),
     "The build or a download timed out",
     "Retry the deployment. If it keeps happening, the build is too slow for the limit: cache-heavy steps or very "
     "large dependencies are the usual cause."),
    ("port", R(r"EADDRINUSE|address already in use", re.I),
     "The port is already in use",
     "The app starts two servers on the same port. Start only one, listening on the PORT environment variable."),
    ("port", R(r"(?:listening|running|started|serving)\s+(?:on|at)\s+(?:https?://)?(?:localhost|127\.0\.0\.1)", re.I),
     "The app only listens on localhost",
     "Bind to 0.0.0.0 (all interfaces) instead of localhost/127.0.0.1, and read the port from the PORT variable, "
     "e.g. app.listen(process.env.PORT || 3000, '0.0.0.0')."),
    ("port", R(r"did not become available within \d+ seconds|URL check failed|did not start within", re.I),
     "The app did not answer its health check",
     "The container built but nothing answered on the expected port. Make the app listen on 0.0.0.0 and on the "
     "port shown in Project → Settings (or $PORT), and check the app output above for a crash."),
    ("env", R(r"KeyError: '([A-Z][A-Z0-9_]{2,})'|environment variable \"?([A-Z][A-Z0-9_]{2,})\"? (?:is )?"
              r"(?:not set|missing|required|undefined)|Missing (?:required )?(?:environment|env) variable:? \"?([A-Z][A-Z0-9_]{2,})", re.I),
     "An environment variable is missing",
     "Add \"{1}\" in Project → Environment variables (for the right target: production or preview) and redeploy."),
    ("database", R(r"ECONNREFUSED (?:127\.0\.0\.1|localhost|::1):(5432|3306|27017|6379)|"
                   r"could not connect to server|Connection refused.*(?:5432|3306|27017|6379)|"
                   r"MongooseServerSelectionError|OperationalError: \(2003", re.I),
     "The app cannot reach its database",
     "The app tries to use a database on localhost, which does not exist inside its container. Create a hosted "
     "database and set its connection URL (e.g. DATABASE_URL) in Environment variables."),
    ("permission", R(r"EACCES: permission denied|PermissionError: \[Errno 13\]", re.I),
     "Permission denied writing a file",
     "Apps run as an unprivileged user and the project folder is read-mostly. Write temporary files to /tmp."),
    ("framework", R(r"Could not find a production build in the '\.next' directory", re.I),
     "Next.js was started without a build",
     "Set the build command to \"npm run build\" (next build) and the start command to \"npm start\"."),
    ("framework", R(r"no index\.html found after the build|No index\.html was found", re.I),
     "No index.html in the build output",
     "The output directory is wrong. Set it in Project → Settings to the folder your build creates (dist, build, out)."),
    ("framework", R(r"Failed to find attribute '(\w+)' in '([\w.]+)'|Error: class uri .* invalid or not found|"
                    r"ModuleNotFoundError: No module named '(?:config|app)\.wsgi'"),
     "Gunicorn cannot find your app object",
     "The start command points at the wrong module or variable. Use \"gunicorn <module>:<variable> -b 0.0.0.0:8000\", "
     "e.g. gunicorn app:app."),
    ("framework", R(r"DisallowedHost|Invalid HTTP_HOST header", re.I),
     "Django refuses the Codeskys host name",
     "Add your Codeskys domain to ALLOWED_HOSTS (or read it from an environment variable)."),
    ("framework", R(r"error TS\d{4}:"),
     "TypeScript compile errors",
     "The build stops on type errors. Fix them locally with your build command, then push."),
    ("framework", R(r"SyntaxError: ", re.I),
     "A syntax error stopped the build or the app",
     "Open the line shown in the log, fix the syntax error locally, and push again."),
    ("git", R(r"Repository not found|Authentication failed|could not read Username|fatal: couldn't find remote ref", re.I),
     "The repository or branch could not be fetched",
     "Check the repository URL and branch in Project → Settings. Private repositories are not supported for builds yet."),
    ("upload", R(r"source code\. Uploads publish|needs a build step", re.I),
     "The ZIP contains source code, not a built site",
     "Build the site locally and upload the output folder, or deploy from Git so Codeskys builds it."),
    ("engine", R(r"deployment engine is not configured|Could not reach the deployment engine|Lost contact with the deployment engine", re.I),
     "The deployment engine is unavailable",
     "This is a platform problem, not your code. Try again later; administrators are notified on the status page."),
]


GENERIC = {"A syntax error stopped the build or the app", "The build or a download timed out"}


def diagnose(log_rows, error: str = "") -> list:
    """``log_rows``: iterable of dicts/rows with ``id`` and ``line``. Returns a list of findings."""
    findings, seen = [], set()
    entries = [(r["id"], r["line"]) for r in log_rows]
    if error:
        entries.append((None, error))
    for category, pattern, title, suggestion in RULES:
        if (category, title) in seen:
            continue
        for line_id, line in entries:
            m = pattern.search(line or "")
            if not m:
                continue
            first = next((g for g in m.groups() if g), "") if m.groups() else ""
            findings.append({"category": category, "title": title,
                             "suggestion": suggestion.replace("{1}", first[:80] or "the value"),
                             "line_id": line_id, "evidence": (line or "")[:300]})
            seen.add((category, title))
            break
    # The most specific cause first; a generic SyntaxError or timeout is only kept when nothing else matched.
    specific = [f for f in findings if f["title"] not in GENERIC]
    return (specific or findings)[:6]
