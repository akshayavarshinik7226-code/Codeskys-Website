"""Project reader: publishes a known program project from its live website and its GitHub repository.

New project accepts the address of a program project (``profiles/*.json``). Codeskys then

* confirms that the live website belongs to the signed-in person (it is licensed to this account), and that this
  person can write to the GitHub repository through the connected GitHub account;
* reads the saved results and the front end of the LIVE project, and compares the repository with the original kit;
* publishes a page with the front end, the completed work and the results as an ordinary uploaded site.

Nothing of the project is executed here: Python is only parsed. Everything shown as a result comes from the live
project, with the date it was read; what is missing is shown as missing and is never filled in from the original.
A profile holds fingerprints only (this repository is public), never kit text, data or solutions.
Any other repository or website is not handled here and follows the normal deployment.
"""
from __future__ import annotations

import ast
import hashlib
import html
import io
import json
import re
import secrets
import tarfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import requests
from flask import Blueprint, current_app, jsonify, request

from . import plans
from .auth import current_user, login_required
from .db import audit, get_db, utcnow
from .gitinfo import GitError, parse_repo
from .plans import PlanBlocked
from .ratelimit import rate_limit

bp = Blueprint("reader", __name__, url_prefix="/api/project-reader")

PROFILES = {p["id"]: p for p in (json.loads(f.read_text(encoding="utf-8")) for f in sorted((Path(__file__).parent / "profiles").glob("*.json")))}
FRONT_MAX_BYTES = 5 * 1024 * 1024
FRONT_MAX_FILES = 80
FILE_MAX = 3 * 1024 * 1024
REPO_MAX = 60 * 1024 * 1024
SOURCE_MAX = 400 * 1024
RUNS = 10
RESULTS_WAIT = 25
_slots = threading.BoundedSemaphore(4)
ASSET = r"[\w@./~-]+\.(?:js|mjs|css|svg|png|jpe?g|gif|webp|avif|ico|woff2?|ttf|json|webmanifest)"


class ReaderError(Exception):
    def __init__(self, message, status=422, code=None):
        super().__init__(message)
        self.status, self.code = status, code


def err(message, status=422, code=None):
    return jsonify(error=message, code=code), status


# ------------------------------------------------------------------ reading a live website

def origin_of(url: str) -> str:
    raw = str(url or "").strip()
    if raw and "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password or len(raw) > 300:
        raise ReaderError("Enter the full address of your live project, for example https://my-project.example.com")
    try:
        port = parts.port
    except ValueError:
        raise ReaderError("Enter the full address of your live project, for example https://my-project.example.com") from None
    host = parts.hostname.lower()
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != {"https": 443, "http": 80}[parts.scheme] else "")


def _host(url: str) -> str:
    parts = urlsplit(url)
    return (parts.netloc or parts.path).lower().rstrip("/")


class Site:
    """GET requests to one website. The address is checked once and pinned; redirects are never followed."""

    def __init__(self, origin: str):
        from .outhooks import HookError, checked_target
        self.origin = origin
        private = bool(current_app.config.get("READER_ALLOW_PRIVATE"))        # tests only
        if not private and not origin.startswith("https://"):
            raise ReaderError("Your live project must use https://.")
        try:
            self.addresses = checked_target(origin, private)[1]
        except HookError:
            raise ReaderError("That website address could not be reached. Check it and try again.") from None

    def get(self, path: str, limit: int = FILE_MAX, timeout: float = 20):
        """(status, content type, body); status 0 when there was no usable answer."""
        import certifi
        import urllib3
        parts = urlsplit(self.origin)
        options = dict(retries=False, timeout=urllib3.Timeout(connect=8, read=timeout), maxsize=1)
        if self.addresses:
            pool = urllib3.HTTPSConnectionPool(self.addresses[0], port=parts.port or 443, server_hostname=parts.hostname,
                                               assert_hostname=parts.hostname, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(), **options)
        else:
            pool = urllib3.HTTPConnectionPool(parts.hostname, port=parts.port or 80, **options)
        try:
            r = pool.urlopen("GET", path, headers={"Host": parts.netloc, "User-Agent": "Codeskys-Project-Reader", "Accept-Encoding": "identity"},
                             redirect=False, retries=False, preload_content=False)
            body, started = b"", time.monotonic()
            for chunk in r.stream(65536):
                body += chunk
                if len(body) > limit or time.monotonic() - started > 60:
                    return 0, "", b""
            return r.status, (r.headers.get("Content-Type") or "").split(";")[0].strip().lower(), body
        except urllib3.exceptions.HTTPError:
            return 0, "", b""
        finally:
            pool.close()

    def json(self, path: str, timeout: float = 20):
        status, _, body = self.get(path, timeout=timeout)
        if status != 200:
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None


def profile_of_site(site: Site):
    """The program project that answers at this address, or None."""
    data = site.json("/.well-known/project-verify?nonce=" + secrets.token_hex(8), timeout=45)      # a sleeping free host wakes up
    return PROFILES.get(str(data.get("project_id"))) if isinstance(data, dict) else None


def read_results(site: Site, wait: float = RESULTS_WAIT) -> dict:
    """The project's own saved answers. A project started for the first time prepares them in the background."""
    until = time.monotonic() + wait
    while True:
        data = site.json("/.well-known/project-results")
        if not isinstance(data, dict):
            return {"status": "none", "answers": []}
        if data.get("status") != "preparing" or time.monotonic() > until:
            break
        time.sleep(2)
    answers = []
    for a in (data.get("answers") or [])[:10]:
        if not isinstance(a, dict):
            continue
        answers.append({"question": str(a.get("question") or "")[:300], "status": str(a.get("status") or ""), "answer": str(a.get("answer") or "")[:1500],
                        "key_numbers": [{"label": str(n.get("label"))[:80], "value": n.get("value")} for n in (a.get("key_numbers") or [])[:6]
                                        if isinstance(n, dict) and isinstance(n.get("value"), (int, float, str))],
                        "sources": [str(s)[:120] for s in (a.get("sources") or [])[:4]]})
    return {"status": str(data.get("status") or "none"), "answered_at": str(data.get("answered_at") or "")[:40], "answers": answers}


def read_saved_data(site: Site) -> dict:
    """The answers of the project's open GET addresses, for its own front end."""
    saved = {}
    for path in ("/health", "/api/agents", "/api/runs?limit=30", "/api/runs", "/api/approvals?status=pending", "/api/license/status",
                 "/api/metrics/overview", "/api/metrics/agents", "/api/metrics/approvals", "/api/metrics/branches"):
        data = site.json(path)
        if data is not None:
            saved[path] = data
    runs = saved.get("/api/runs?limit=30") or saved.get("/api/runs") or []
    done = [r for r in runs if isinstance(r, dict) and re.fullmatch(r"[\w-]{1,80}", str(r.get("run_id") or ""))] if isinstance(runs, list) else []
    done.sort(key=lambda r: str(r.get("status")) != "completed")
    for r in done[:RUNS]:
        data = site.json(f"/api/runs/{r['run_id']}")
        if data is not None:
            saved[f"/api/runs/{r['run_id']}"] = data
    return saved


# ------------------------------------------------------------------ the front end

def _refs(kind: str, text: str) -> set:
    found = set()
    if kind == "html":
        found |= set(re.findall(r"""(?:src|href)\s*=\s*["']((?!https?:|//|data:|#|mailto:)[^"'?#]+)""", text, re.I))
    if kind in ("html", "css"):
        found |= set(re.findall(r"""url\(\s*["']?((?!https?:|//|data:|#)[^"')?#]+)""", text, re.I))
    if kind == "js":
        found |= {m for m in re.findall(r"""["'`](/""" + ASSET + r""")["'`]""", text)}
        found |= {m for m in re.findall(r"""["'`](\./""" + ASSET + r""")["'`]""", text)}
        found |= {"/" + m for m in re.findall(r"""["'`](assets/""" + ASSET + r""")["'`]""", text)}
    return found


def read_front_end(site: Site) -> dict:
    """{path: bytes} of the built web app, "index.html" first; empty when the website has none."""
    status, ctype, body = site.get("/", timeout=45)
    if status != 200 or ctype != "text/html" or b"<" not in body:
        return {}
    files, total, queue, seen = {"index.html": body}, len(body), [("/", "html", body)], {"/"}
    while queue:
        base, kind, raw = queue.pop(0)
        for ref in sorted(_refs(kind, raw.decode("utf-8", "replace"))):
            path = urlsplit(urljoin("http://x" + base, ref)).path
            if path in seen or ".." in path or not re.search(r"\.\w{2,12}$", path) or path.startswith(("/api/", "/.")):
                continue
            seen.add(path)
            if len(files) >= FRONT_MAX_FILES:
                raise ReaderError("The front end has too many files to publish. Build it for production and deploy it again.")
            status, ctype, data = site.get(quote(path, safe="/@~-._"))
            if status != 200 or (ctype == "text/html" and not path.endswith(".html")):       # a missing file answered with the app page
                continue
            total += len(data)
            if total > FRONT_MAX_BYTES:
                raise ReaderError("The front end is larger than 5 MB. Compress its images, deploy it again and retry.")
            files[path.lstrip("/")] = data
            sub = "css" if path.endswith(".css") else "js" if path.endswith((".js", ".mjs")) else ""
            if sub:
                queue.append((path, sub, data))
    return files


VIEW_JS = """(function(){"use strict";
var D=window.__PROJECT_DATA__||{saved:{},answers:[]};
try{history.replaceState(null,"","/");}catch(e){}
function reply(s,b){return Promise.resolve(new Response(JSON.stringify(b),{status:s,headers:{"Content-Type":"application/json"}}));}
var NEW="New requests can be made on the live project.";
var real=window.fetch.bind(window);
window.fetch=function(input,init){
 var raw=typeof input==="string"?input:(input&&input.url)||String(input);
 var u;try{u=new URL(raw,location.href);}catch(e){return real(input,init);}
 if(!/^\\/(api|health)(\\/|$)/.test(u.pathname))return real(input,init);
 var m=((init&&init.method)||(input&&input.method)||"GET").toUpperCase(),k=u.pathname+u.search;
 if(m==="GET"){var S=D.saved;if(k in S)return reply(200,S[k]);if(u.pathname in S)return reply(200,S[u.pathname]);
  for(var x in S)if(x.split("?")[0]===u.pathname)return reply(200,S[x]);
  return reply(404,{error:{code:"not_found",message:NEW}});}
 var q="";try{q=String(JSON.parse(init.body).question||"").trim().toLowerCase();}catch(e){}
 for(var i=0;q&&i<D.answers.length;i++){var a=D.answers[i];if(a.answer&&a.question.trim().toLowerCase()===q)
  return reply(200,{answer:a.answer,key_numbers:a.key_numbers,citations:(a.sources||[]).map(function(t){return{doc_id:"",title:t};}),caveats:[],sql_used:"",facts_used:[],confidence:"high",evidence_strength:"strong"});}
 return reply(403,{error:{code:"read_only",message:NEW}});
};})();
"""


def _js(value) -> str:
    """JSON that is safe inside a script file and inside a page."""
    return json.dumps(value, ensure_ascii=True).replace("<", "\\u003c")


def package_front_end(files: dict, base: str, data: dict) -> dict:
    """The app under ``app/``: its own files, with addresses that work below ``base`` and with its saved data."""
    out, names = {}, [n for n in files if n != "index.html"]
    for name, raw in files.items():
        if name.endswith((".html", ".js", ".mjs", ".css")):
            text = raw.decode("utf-8", "replace")
            for n in names:
                for q in ('"', "'", "`"):
                    text = text.replace(f"{q}/{n}{q}", f"{q}{base}{n}{q}")
                text = text.replace(f"url(/{n})", f"url({base}{n})")
            if name == "index.html":
                head = f'<base href="{html.escape(base, quote=True)}"><script src="{html.escape(base, quote=True)}_view/data.js"></script>' \
                       f'<script src="{html.escape(base, quote=True)}_view/view.js"></script>'
                text, n = re.subn(r"(<head[^>]*>)", lambda m: m.group(1) + head, text, count=1, flags=re.I)
                if not n:
                    text = head + text
            raw = text.encode()
        out["app/" + name] = raw
    out["app/_view/data.js"] = ("window.__PROJECT_DATA__=" + _js(data) + ";\n").encode()
    out["app/_view/view.js"] = VIEW_JS.encode()
    return out


# ------------------------------------------------------------------ the repository

def fingerprint(raw: bytes) -> str:
    """The same as master/tools/build_codeskys_profile.py: line ends and trailing spaces do not count."""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    return hashlib.sha256("\n".join(line.rstrip() for line in text.split("\n")).strip().encode()).hexdigest()


def github_token(db, user):
    from .providers import account_for, token_for
    return token_for(db, account_for(db, user["id"], "github"))


def _github(path, token, **kw):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Codeskys-Project-Reader"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        return requests.get("https://api.github.com" + path, headers=headers, timeout=(8, 60), **kw)
    except requests.RequestException:
        raise ReaderError("GitHub did not answer. Please try again in a minute.", 503) from None


def clean_github(url: str) -> dict:
    try:
        repo = parse_repo(str(url or ""))
    except GitError as exc:
        raise ReaderError(str(exc)) from None
    if repo["provider"] != "github":
        raise ReaderError("Enter the GitHub address of your project, for example https://github.com/your-name/your-project")
    return {"full_name": repo["full_name"], "url": "https://github.com/" + repo["full_name"]}


def install_url() -> str:
    """Where a person lets the read-only Codeskys GitHub App read one private repository."""
    slug = current_app.config.get("GITHUB_APP_SLUG") or ""
    return f"https://github.com/apps/{slug}/installations/new" if re.fullmatch(r"[a-z0-9-]{1,100}", slug) else ""


def read_repository(full_name: str, token, username: str = "", must_own: bool = True) -> dict:
    """{path: bytes} of the source files of the default branch. Only the owner or a collaborator with write access.
    A read-only GitHub App token may report no write access for the owner, so the owner's name counts too."""
    if must_own and not token:
        raise ReaderError("Connect your GitHub account first, so Codeskys can confirm that the repository is yours.", 409, "github")
    r = _github("/repos/" + full_name, token)
    if r.status_code in (401, 403, 404):
        if token and install_url():
            raise ReaderError("Codeskys cannot open this repository yet. Give it read-only access to this one repository on GitHub, then try again.", 409, "github_access")
        raise ReaderError("Codeskys cannot open this GitHub repository. Connect the GitHub account that owns it, then try again.", 409, "github")
    try:
        meta = r.json()
    except ValueError:
        meta = None
    if r.status_code != 200 or not isinstance(meta, dict):
        raise ReaderError("GitHub did not answer. Please try again in a minute.", 503)
    owner = str((meta.get("owner") or {}).get("login") or "").lower()
    if must_own and not (token and (owner and owner == username.lower() or (meta.get("permissions") or {}).get("push"))):
        raise ReaderError("This GitHub repository does not belong to your connected GitHub account.", 403, "github")
    r = _github(f"/repos/{full_name}/tarball/{quote(str(meta.get('default_branch') or 'main'), safe='')}", token, stream=True)
    if r.status_code != 200:
        raise ReaderError("Codeskys could not read this repository. Check that it has at least one commit.", 409)
    buf = io.BytesIO()
    for chunk in r.iter_content(1 << 16):
        buf.write(chunk)
        if buf.tell() > REPO_MAX:
            raise ReaderError("This repository is larger than 60 MB. Remove build folders and data files that are not needed.")
    buf.seek(0)
    return unpack_sources(buf)


def unpack_sources(fh) -> dict:
    files, total = {}, 0
    try:
        with tarfile.open(fileobj=fh, mode="r:gz") as tar:
            for n, m in enumerate(tar):
                total += max(m.size, 0)
                if n > 20000 or total > 400 * 1024 * 1024:
                    raise ReaderError("This repository is too large to read.")
                if not m.isfile() or m.size > SOURCE_MAX or "/node_modules/" in m.name or not m.name.endswith((".py", ".jsx", ".js", ".tsx", ".ts", ".css", ".html")):
                    continue
                name = m.name.split("/", 1)[-1]                      # GitHub puts everything in one folder
                files[name] = tar.extractfile(m).read()
    except (tarfile.TarError, EOFError, OSError):
        raise ReaderError("The repository could not be read. Please try again.", 503) from None
    return files


def _functions(raw: bytes):
    """(written, open) functions of a Python file: open = still raises NotImplementedError or has no body."""
    try:
        tree = ast.parse(raw.decode("utf-8", "replace"))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return 0, 0
    written = open_ = 0
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = [s for s in node.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) and not isinstance(s, ast.Pass)]
        stub = not body or (len(body) == 1 and isinstance(body[0], ast.Raise) and "NotImplementedError" in ast.dump(body[0]))
        written, open_ = written + (not stub), open_ + stub
    if not written and not open_:                       # only data structures (tables, state): a class needs real content
        real = any(isinstance(n, ast.ClassDef) and any(isinstance(s, (ast.Assign, ast.AnnAssign)) for s in n.body) for n in ast.walk(tree))
        return (1, 0) if real else (0, 1)
    return written, open_


def compare(profile: dict, files: dict) -> dict:
    """What this repository adds to the original kit."""
    mark = f"{profile['code_folder']}/{profile['signature']}"
    roots = [n[: -len(mark)] for n in files if n == mark or n.endswith("/" + mark)]
    if not roots:
        raise ReaderError(f"This repository does not look like a {profile['name']} project. Check the GitHub link.")
    root = min(roots, key=len) + profile["code_folder"] + "/"
    mine = {n[len(root):]: raw for n, raw in files.items() if n.startswith(root)}
    kit = profile["kit"]
    changed = {n for n, raw in mine.items() if kit.get(n) != fingerprint(raw)}
    caps = []
    for c in profile["capabilities"]:
        done = begun = 0
        for f in c["files"]:
            if f not in changed:
                continue
            written, open_ = _functions(mine[f])
            if written and not open_:
                done += 1
            elif written:
                begun += 1
        state = "completed" if done == len(c["files"]) else "partial" if done or begun else "none"
        caps.append({"name": c["name"], "summary": c["summary"], "state": state})
    screens = sorted({Path(n).stem for n in changed if n.startswith(profile["screens"]) and n.endswith((".jsx", ".tsx"))})
    tests = [n for n in changed if n.startswith("backend/tests/") and re.search(rb"def test_", mine[n])]
    return {"capabilities": caps, "screens": screens[:30], "tests": sum(len(re.findall(rb"def test_", mine[n])) for n in tests),
            "files": len([n for n in changed if n.endswith((".py", ".jsx", ".tsx", ".js", ".ts", ".css"))])}


# ------------------------------------------------------------------ ownership and saved links

def licensed_projects(user) -> list:
    from .licenses import HubProblem, _account, _call
    try:
        status, data = _call("POST", "/partner/account", {"account": _account(user)}, timeout=(5, 15))
    except HubProblem as exc:
        current_app.logger.warning("project reader: license server: %s", exc.reason)
        raise ReaderError("The license service is not available right now. Please try again in a few minutes.", 503) from None
    return [p for p in data.get("projects") or [] if isinstance(p, dict)] if status == 200 and data.get("linked") else []


def license_for(user, origin: str):
    return next((p for p in licensed_projects(user) if _host(str(p.get("url") or "")) == _host(origin)), None)


def save_links(db, user_id: int, live_url: str, github_url: str):
    db.execute("INSERT INTO project_links (user_id, live_url, github_url, updated_at) VALUES (?,?,?,?) ON CONFLICT(user_id, live_url) "
               "DO UPDATE SET github_url = excluded.github_url, updated_at = excluded.updated_at", (user_id, origin_of(live_url), github_url, utcnow()))
    db.commit()


def links_of(db, user_id: int) -> list:
    return [dict(r) for r in db.execute("SELECT live_url, github_url FROM project_links WHERE user_id = ? ORDER BY updated_at DESC", (user_id,))]


# ------------------------------------------------------------------ the page

def _day(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d %B %Y").lstrip("0")
    except ValueError:
        return ""


def _has_answer(a) -> bool:
    return a["status"] == "answered" and bool(a["answer"]) and not str(a["answer"]).lower().startswith("not found")


def build_page(profile, name, live, work, results, saved, lic, has_app, read_at) -> bytes:
    from flask import render_template
    runs = []
    for path, r in saved.items():
        if path.startswith("/api/runs/") and isinstance(r, dict) and r.get("status") == "completed":
            report = r.get("report") or r.get("final_report") or ""
            if isinstance(report, dict):
                report = report.get("summary") or report.get("text") or ""
            runs.append({"goal": str(r.get("goal") or "")[:300], "report": re.sub(r"[#*`|_]+", "", str(report))[:600].strip()})
    metrics = []
    overview = saved.get("/api/metrics/overview")
    if isinstance(overview, dict):
        for k, v in overview.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and len(metrics) < 6:
                metrics.append({"label": k.replace("_", " ").capitalize()[:40], "value": f"{v:,.1f}".rstrip("0").rstrip(".") if isinstance(v, float) else f"{v:,}"})
    metrics = metrics if any(m["value"] not in ("0", "") for m in metrics) else []          # a row of zeros says nothing
    answered = [a for a in results["answers"] if _has_answer(a)]
    missing = [a for a in results["answers"] if a not in answered]
    return render_template("project_page.html", p=profile, name=name, live=live, work=work, answers=answered, missing=missing, runs=runs[:3],
                           metrics=metrics, license=lic, has_app=has_app, read_on=_day(read_at), answered_on=_day(results.get("answered_at") or "")).encode()


def read_project(db, user, slug: str, name: str, live_url: str, github_url: str) -> tuple:
    """(zip path parts, summary) for one project: reads both links, compares and builds the pages."""
    from .uploads import site_url
    origin, admin = origin_of(live_url), user["role"] == "admin"
    repo = clean_github(github_url)
    site = Site(origin)
    profile = profile_of_site(site)
    if profile is None:
        raise ReaderError("No program project answered at this website address. If it was asleep, open it once in your browser and try again.")
    lic = license_for(user, origin)
    if lic is None and not admin:
        raise ReaderError("This live project is not licensed to your account yet. Get and verify its license first, then create the project here.", 403, "license")
    from .providers import account_for
    account = account_for(db, user["id"], "github")
    files = read_repository(repo["full_name"], github_token(db, user), account["username"] if account else "", must_own=not admin)
    work = compare(profile, files)
    results, saved, front = read_results(site), read_saved_data(site), read_front_end(site)
    read_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    base = urlsplit(site_url(current_app.config, slug)).path + "app/"
    out = package_front_end(front, base, {"saved": saved, "answers": results["answers"]}) if front else {}
    shown = {"id": str(lic.get("license_id") or ""), "status": str(lic.get("status") or "")} if lic else None
    out["index.html"] = build_page(profile, name, origin, work, results, saved, shown, bool(front), read_at)
    summary = {"project": profile["id"], "live_url": origin, "github_url": repo["url"], "read_at": read_at, "front_end": bool(front),
               "answers": sum(_has_answer(a) for a in results["answers"]), "completed": sum(c["state"] == "completed" for c in work["capabilities"]),
               "capabilities": len(work["capabilities"])}
    return out, summary


def _zip(files: dict) -> Path:
    from .uploads import upload_root
    folder = upload_root(current_app.config) / "_incoming"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{secrets.token_hex(12)}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, raw in files.items():
            z.writestr(name, raw)
    return path


def _publish(db, project, user, files, summary) -> int:
    from .uploads import _queue_upload
    dep = _queue_upload(db, project, user["id"], _zip(files), f"{project['name']}.zip")
    db.execute("INSERT INTO project_reads (project_id, profile, live_url, github_url, summary, read_at) VALUES (?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET "
               "live_url = excluded.live_url, github_url = excluded.github_url, summary = excluded.summary, read_at = excluded.read_at",
               (project["id"], summary["project"], summary["live_url"], summary["github_url"], json.dumps(summary), summary["read_at"]))
    db.commit()
    return dep


# ------------------------------------------------------------------ API

@bp.post("/inspect")
@login_required
def inspect():
    """Is this address a program project? ``known: false`` = continue with the normal deployment."""
    user, db = current_user(), get_db()
    if rate_limit(db, f"reader-inspect:{user['id']}", limit=60, per_seconds=600):
        return err("Too many checks. Please wait a few minutes.", 429)
    url = str((request.get_json(silent=True) or {}).get("url") or "").strip()
    links = links_of(db, user["id"])
    is_repo = False
    try:
        repo = clean_github(url)
        is_repo = True
    except ReaderError:
        is_repo = bool(re.match(r"^(?:https?://)?(?:www\.)?(?:gitlab\.com|bitbucket\.org|github\.com)/", url, re.I)) or url.startswith("git@")
        repo = None
    try:
        if repo:
            profile = None
            saved = next((x for x in links if x["github_url"].lower() == repo["url"].lower()), None)
            token = github_token(db, user)
            r = _github(f"/repos/{repo['full_name']}/git/trees/HEAD?recursive=1", token)
            names = [str(t.get("path")) for t in (r.json().get("tree") or [])] if r.status_code == 200 else []
            for p in PROFILES.values():
                mark = f"{p['code_folder']}/{p['signature']}"
                if any(n == mark or n.endswith("/" + mark) for n in names):
                    profile = p
            if profile is None and saved:
                profile = next(iter(PROFILES.values()))
            live, github = (saved or {}).get("live_url", ""), repo["url"]
        elif is_repo:
            return jsonify(known=False, repository=True)
        else:
            live = origin_of(url)
            profile = profile_of_site(Site(live))
            github = next((x["github_url"] for x in links if x["live_url"] == live), "")
    except ReaderError as exc:
        return err(str(exc), exc.status) if not is_repo else jsonify(known=False, repository=True)
    except ValueError:
        return jsonify(known=False, repository=is_repo)
    if profile is None:
        return jsonify(known=False, repository=is_repo)
    try:
        licensed = license_for(user, origin_of(live)) is not None if live else None        # None: not known yet
    except ReaderError:
        licensed = None
    return jsonify(known=True, licensed=licensed, project={"id": profile["id"], "name": profile["name"], "title": profile["title"]}, live_url=live, github_url=github,
                   github_connected=github_token(db, user) is not None, github_access_url=install_url())


def _read_guarded(db, user, *args):
    if rate_limit(db, f"reader:{user['id']}", limit=20, per_seconds=3600):
        raise ReaderError("You have read this project many times. Please wait an hour and try again.", 429)
    if not _slots.acquire(blocking=False):
        raise ReaderError("Many projects are being read right now. Please try again in a minute.", 503, "busy")
    try:
        return read_project(db, user, *args)
    finally:
        _slots.release()


@bp.post("/create")
@login_required
def create():
    from .projects import RESERVED_SLUGS, _clean_ttl, _project_public, _unique_slug, slugify
    user, db, sent = current_user(), get_db(), request.get_json(silent=True) or {}
    live, github = str(sent.get("live_url") or "").strip(), str(sent.get("github_url") or "").strip()
    if not live or not github:
        return err("Enter both links: your live project and your GitHub repository.")
    limit = plans.project_limit(db, user)
    if user["role"] != "admin":
        try:
            plans.ensure_can_create(db, user)
        except PlanBlocked as exc:
            return err(exc.message, 402)
        if db.execute("SELECT COUNT(*) AS n FROM projects WHERE owner_id = ?", (user["id"],)).fetchone()["n"] >= limit:
            return err(f"Your plan allows {limit} project{'s' if limit != 1 else ''}. Delete one or upgrade.", 402)
    try:
        name = str(sent.get("name") or clean_github(github)["full_name"].split("/")[-1]).strip()[:64]
        base = slugify(name)
        slug = _unique_slug(db, base + "-site" if base in RESERVED_SLUGS else base)
        files, summary = _read_guarded(db, user, slug, name, live, github)
    except ReaderError as exc:
        return err(str(exc), exc.status, exc.code)
    now, cfg = utcnow(), current_app.config
    cur = db.execute(
        "INSERT INTO projects (owner_id, name, slug, description, repo_url, repo_full_name, branch, framework, port, hook_token, webhook_secret, ttl_hours, "
        "limits_memory, limits_cpus, source_type, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (user["id"], name, slug, PROFILES[summary["project"]]["title"], f"upload://{slug}", summary["github_url"].removeprefix("https://github.com/"), "upload",
         "static", 80, secrets.token_urlsafe(24), secrets.token_urlsafe(32), _clean_ttl(None, db)[0], cfg.get("BUILD_MEMORY", "512M"), cfg.get("BUILD_CPUS", "0.5"),
         "upload", now, now))
    pid = cur.lastrowid
    if cfg.get("SITES_DOMAIN"):
        db.execute("INSERT INTO domains (project_id, hostname, is_primary, is_system, status, verify_token, created_at, verified_at) VALUES (?,?,?,?,?,?,?,?)",
                   (pid, f"{slug}.{cfg['SITES_DOMAIN']}", 1, 1, "active", secrets.token_hex(8), now, now))
    db.commit()
    project = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    dep = _publish(db, project, user, files, summary)
    save_links(db, user["id"], summary["live_url"], summary["github_url"])
    audit("project.created", actor_id=user["id"], target=slug, ip=request.remote_addr, project_id=pid, detail="program project")
    project = db.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return jsonify(project=_project_public(project, db, full=True), deployment_id=dep, summary=summary), 201


@bp.get("/<slug>")
@login_required
def state(slug):
    project, row = _mine(slug)
    if row is None:
        return jsonify(known=False)
    return jsonify(known=True, summary=json.loads(row["summary"]))


@bp.post("/<slug>/refresh")
@login_required
def refresh(slug):
    """Reads the live project and the repository again and publishes a new version."""
    user, db = current_user(), get_db()
    project, row = _mine(slug)
    if row is None or (project["owner_id"] != user["id"] and user["role"] != "admin"):
        return err("Project not found.", 404)
    try:
        plans.ensure_can_deploy(db, project)
        files, summary = _read_guarded(db, user, slug, project["name"], row["live_url"], row["github_url"])
    except PlanBlocked as exc:
        return err(exc.message, 402)
    except ReaderError as exc:
        return err(str(exc), exc.status, exc.code)
    return jsonify(deployment_id=_publish(db, project, user, files, summary), summary=summary)


def _mine(slug):
    from .projects import _load_project
    project = _load_project(slug)
    row = get_db().execute("SELECT * FROM project_reads WHERE project_id = ?", (project["id"],)).fetchone() if project else None
    return project, row
