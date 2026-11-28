#!/usr/bin/env python3
"""Codeskys command-line interface.

Uses only the Python standard library (3.9+). Authenticates with a Codeskys API
token (Settings → API tokens); the token is stored in ~/.codeskys/config.json
with owner-only permissions.

    codeskys login --url https://codeskys.com
    codeskys init my-project            # link this folder to a project
    codeskys deploy --wait              # Git projects: build the branch; upload projects: zip this folder
    codeskys logs --follow
"""
from __future__ import annotations

import argparse
import getpass
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

VERSION = "1.0.0"
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".codeskys")
CONFIG = os.path.join(CONFIG_DIR, "config.json")
LINK = "codeskys.json"
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".DS_Store", ".env", LINK}
TERMINAL = ("ready", "failed", "cancelled", "expired")


class CliError(Exception):
    pass


# ---------------------------------------------------------------- config

def load_config() -> dict:
    try:
        with open(CONFIG) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict):
    os.makedirs(CONFIG_DIR, mode=0o700, exist_ok=True)
    tmp = CONFIG + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(cfg, fh, indent=2)
    os.replace(tmp, CONFIG)


def linked_project() -> str | None:
    try:
        with open(LINK) as fh:
            return json.load(fh).get("project")
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- http

class Api:
    def __init__(self, url: str, token: str, timeout: float = 60):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    def call(self, method, path, body=None, raw=False, files=None):
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": f"codeskys-cli/{VERSION}",
                   "Accept": "application/json"}
        data = None
        if files is not None:
            boundary = uuid.uuid4().hex
            data = _multipart(boundary, body or {}, files)
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = resp.read()
                return payload.decode("utf-8", "replace") if raw else (json.loads(payload or b"{}"))
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read() or b"{}").get("error") or exc.reason
            except ValueError:
                message = exc.reason
            raise CliError(f"{message} (HTTP {exc.code})") from None
        except urllib.error.URLError as exc:
            raise CliError(f"Could not reach {self.url}: {exc.reason}") from None


def _multipart(boundary, fields, files) -> bytes:
    out = io.BytesIO()
    for name, value in fields.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    for name, (filename, content) in files.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                  "Content-Type: application/zip\r\n\r\n".encode())
        out.write(content)
        out.write(b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue()


def api_from_config(args) -> Api:
    cfg = load_config()
    url = os.environ.get("CODESKYS_URL") or cfg.get("url")
    token = os.environ.get("CODESKYS_TOKEN") or cfg.get("token")
    if not url or not token:
        raise CliError("Not logged in. Run: codeskys login --url https://codeskys.com")
    return Api(url, token)


def project_arg(args) -> str:
    slug = getattr(args, "project", None) or linked_project()
    if not slug:
        raise CliError("Which project? Pass --project <slug> or run `codeskys init <slug>` in this folder.")
    return slug


# ---------------------------------------------------------------- helpers

def zip_folder(path: str) -> bytes:
    buf, count = io.BytesIO(), 0
    root = os.path.abspath(path)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
            for f in files:
                if f in SKIP or f.startswith(".env"):
                    continue
                full = os.path.join(dirpath, f)
                if os.path.islink(full):
                    continue
                zf.write(full, os.path.relpath(full, root).replace(os.sep, "/"))
                count += 1
    if not count:
        raise CliError(f"{path} has no files to upload.")
    return buf.getvalue()


def table(rows, cols):
    if not rows:
        print("(none)")
        return
    widths = [max(len(c), *(len(str(r.get(c, "") or "")) for r in rows)) for c in cols]
    print("  ".join(c.upper().ljust(w) for c, w in zip(cols, widths)))
    for r in rows:
        print("  ".join(str(r.get(c, "") or "").ljust(w) for c, w in zip(cols, widths)))


def follow(api, dep_id, quiet=False):
    after, status = 0, None
    while True:
        body = api.call("GET", f"/api/deployments/{dep_id}?after={after}")
        for line in body["logs"]:
            after = line["id"]
            if not quiet:
                print(f"[{line['stage'] or '-':>12}] {line['line']}")
        status = body["deployment"]["status"]
        if status in TERMINAL:
            dep = body["deployment"]
            for hint in body.get("diagnosis") or []:
                print(f"\n  Likely cause: {hint['title']}\n  Fix: {hint['suggestion']}")
            print(f"\nDeployment #{dep['number']} {status}" + (f" → {dep['url']}" if dep.get("url") else "")
                  + (" (simulated)" if dep.get("is_simulated") else ""))
            return status
        time.sleep(1.5)


# ---------------------------------------------------------------- commands

def cmd_login(args):
    url = (args.url or load_config().get("url") or "").rstrip("/")
    if not url:
        raise CliError("Pass --url, for example --url https://codeskys.com")
    token = args.token or os.environ.get("CODESKYS_TOKEN") or getpass.getpass("API token (Settings → API tokens): ")
    if not token.startswith("kova_"):
        raise CliError("That does not look like a Codeskys API token (they start with kova_).")
    me = Api(url, token).call("GET", "/api/auth/me")
    if not me.get("user"):
        raise CliError("The token was not accepted.")
    save_config({"url": url, "token": token})
    print(f"Logged in to {url} as {me['user']['email']}")


def cmd_logout(args):
    if os.path.exists(CONFIG):
        os.remove(CONFIG)
    print("Logged out. (Revoke the token in Settings → API tokens if it should stop working.)")


def cmd_whoami(args):
    me = api_from_config(args).call("GET", "/api/auth/me")
    print(f"{me['user']['name']} <{me['user']['email']}> ({me['user']['role']})" if me.get("user") else "Not logged in")


def cmd_init(args):
    api = api_from_config(args)
    if args.repo:
        body = {"name": args.slug or "", "repo_url": args.repo, "framework": args.framework or "static",
                "branch": args.branch or "main", "deploy": False}
        if not args.framework:
            analysis = api.call("GET", "/api/git/analyze?" + urllib.parse.urlencode(
                {"url": args.repo, "branch": args.branch or ""}))["analysis"]
            app = analysis.get("primary")
            if not app:
                raise CliError("No deployable app was detected. " + " ".join(analysis.get("warnings", [])))
            body.update(framework=app["framework"], root_dir=app["root"], install_command=app["install"],
                        build_command=app["build"], start_command=app["start"], output_dir=app["output_dir"],
                        port=app["port"])
            print(f"Detected {app['label']} in /{app['root']}" + (" (please confirm the settings)"
                                                                 if analysis.get("needs_confirmation") else ""))
        slug = api.call("POST", "/api/projects", body)["project"]["slug"]
    else:
        if not args.slug:
            raise CliError("Pass a project slug, or --repo <url> to create a project.")
        slug = api.call("GET", f"/api/projects/{args.slug}")["project"]["slug"]
    with open(LINK, "w") as fh:
        json.dump({"project": slug}, fh, indent=2)
    print(f"Linked this folder to {slug} ({LINK}).")


def cmd_projects(args):
    rows = api_from_config(args).call("GET", "/api/projects")["projects"]
    table([{"slug": p["slug"], "framework": p["framework_name"], "status": (p.get("latest") or {}).get("status", "-"),
            "url": (p.get("production") or {}).get("url", "")} for p in rows], ["slug", "framework", "status", "url"])


def cmd_status(args):
    p = api_from_config(args).call("GET", f"/api/projects/{project_arg(args)}")["project"]
    prod, latest = p.get("production") or {}, p.get("latest") or {}
    print(f"{p['name']} ({p['slug']}) — {p['framework_name']}, source {p.get('repo_url')}")
    print(f"  production: #{prod.get('number', '-')} {prod.get('status', 'none')} {prod.get('url') or ''}")
    print(f"  latest:     #{latest.get('number', '-')} {latest.get('status', 'none')}"
          + (f" — {latest['error']}" if latest.get("error") else ""))


def cmd_deploy(args):
    api, slug = api_from_config(args), project_arg(args)
    p = api.call("GET", f"/api/projects/{slug}")["project"]
    if p.get("source") == "upload" or str(p.get("repo_url") or "").startswith("upload://"):
        data = zip_folder(args.dir or ".")
        print(f"Uploading {len(data) / 1024:.0f} KB …")
        r = api.call("POST", f"/api/projects/{slug}/upload", {}, files={"file": ("site.zip", data)})
        dep_id = (r.get("deployment") or {}).get("id") or r.get("deployment_id")
    else:
        body = {"target": "preview" if args.preview else "production"}
        if args.branch:
            body["branch"] = args.branch
        dep_id = api.call("POST", f"/api/projects/{slug}/deploy", body)["deployment"]["id"]
    print(f"Deployment {dep_id} started.")
    if args.wait:
        sys.exit(0 if follow(api, dep_id) == "ready" else 1)


def _latest_dep(api, slug):
    deps = api.call("GET", f"/api/projects/{slug}/deployments")["deployments"]
    if not deps:
        raise CliError("This project has no deployments yet.")
    return deps


def cmd_logs(args):
    api = api_from_config(args)
    dep_id = args.deployment or _latest_dep(api, project_arg(args))[0]["id"]
    if args.follow:
        follow(api, dep_id)
        return
    print(api.call("GET", f"/api/deployments/{dep_id}/logs?download=1", raw=True), end="")


def cmd_redeploy(args):
    api = api_from_config(args)
    dep_id = args.deployment or _latest_dep(api, project_arg(args))[0]["id"]
    new = api.call("POST", f"/api/deployments/{dep_id}/redeploy", {})["deployment"]["id"]
    print(f"Redeploy started: deployment {new}")
    if args.wait:
        sys.exit(0 if follow(api, new) == "ready" else 1)


def cmd_rollback(args):
    api, slug = api_from_config(args), project_arg(args)
    data = api.call("GET", f"/api/projects/{slug}/deployments")
    ready = [d for d in data["deployments"] if d["status"] == "ready" and d["target"] == "production"]
    if args.to:
        target = next((d for d in ready if d["number"] == args.to), None)
    else:
        target = next((d for d in ready if d["id"] != data["current_id"]), None)
    if not target:
        raise CliError("No earlier successful production deployment to roll back to.")
    r = api.call("POST", f"/api/deployments/{target['id']}/promote", {})
    print(f"Rolled back to #{target['number']} ({r['mode']}).")


def cmd_env(args):
    api, slug = api_from_config(args), project_arg(args)
    if args.action == "list":
        rows = api.call("GET", f"/api/projects/{slug}/env")["env"]
        table([{"key": e["key"], "value": "•" * 8 if e["is_secret"] else e["value"],
                "targets": ",".join(e["targets"])} for e in rows], ["key", "value", "targets"])
    elif args.action == "set":
        items = []
        for pair in args.values:
            if "=" not in pair:
                raise CliError(f"Use KEY=VALUE (got {pair!r}).")
            k, v = pair.split("=", 1)
            items.append({"key": k, "value": v, "is_secret": not args.plain})
        api.call("POST", f"/api/projects/{slug}/env", {"items": items})
        print(f"Saved {len(items)} variable(s). Redeploy to apply them.")
    elif args.action == "rm":
        rows = {e["key"]: e["id"] for e in api.call("GET", f"/api/projects/{slug}/env")["env"]}
        for k in args.values:
            if k not in rows:
                raise CliError(f"{k} is not set.")
            api.call("DELETE", f"/api/projects/{slug}/env/{rows[k]}")
        print("Removed.")


def cmd_domains(args):
    api, slug = api_from_config(args), project_arg(args)
    if args.action == "list":
        rows = api.call("GET", f"/api/projects/{slug}/domains")["domains"]
        table([{"hostname": d["hostname"], "status": d["status"], "primary": "yes" if d["is_primary"] else ""}
               for d in rows], ["hostname", "status", "primary"])
        return
    if not args.hostname:
        raise CliError("Pass the domain name.")
    if args.action == "add":
        rows = api.call("POST", f"/api/projects/{slug}/domains", {"hostname": args.hostname})["domains"]
        d = next(d for d in rows if d["hostname"] == args.hostname)
        print("Add these DNS records, then run `codeskys domains verify` :")
        for rec in (d.get("dns") or {}).values():
            print(f"  {rec['type']:5} {rec['name']}  →  {rec['value']}")
        return
    rows = {d["hostname"]: d["id"] for d in api.call("GET", f"/api/projects/{slug}/domains")["domains"]}
    if args.hostname not in rows:
        raise CliError("That domain is not attached to this project.")
    if args.action == "verify":
        r = api.call("POST", f"/api/projects/{slug}/domains/{rows[args.hostname]}/verify", {})
        print(json.dumps(r.get("domain", r), indent=2))
    elif args.action == "rm":
        api.call("DELETE", f"/api/projects/{slug}/domains/{rows[args.hostname]}")
        print("Removed.")


def cmd_app(args):
    api, slug = api_from_config(args), project_arg(args)
    r = api.call("POST", f"/api/projects/{slug}/app/{args.command}", {})
    print(f"{args.command}: application is now {r.get('app_state') or 'updated'}")


def cmd_delete(args):
    api, slug = api_from_config(args), project_arg(args)
    if not args.yes:
        if input(f"Type the project slug ({slug}) to delete it permanently: ").strip() != slug:
            raise CliError("Not deleted.")
    api.call("DELETE", f"/api/projects/{slug}", {"confirm": slug})
    print(f"Deleted {slug}.")


def parser():
    ap = argparse.ArgumentParser(prog="codeskys", description="Deploy and manage Codeskys projects.")
    ap.add_argument("--version", action="version", version=f"codeskys {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, project=True):
        p = sub.add_parser(name, help=help_)
        if project:
            p.add_argument("--project", "-p", help="project slug (default: from codeskys.json)")
        p.set_defaults(fn=fn)
        return p

    p = add("login", cmd_login, "store an API token", project=False)
    p.add_argument("--url")
    p.add_argument("--token", help="or set CODESKYS_TOKEN; prompted when omitted")
    add("logout", cmd_logout, "forget the stored token", project=False)
    add("whoami", cmd_whoami, "show the signed-in account", project=False)
    p = add("init", cmd_init, "link this folder to a project (or create one with --repo)", project=False)
    p.add_argument("slug", nargs="?")
    p.add_argument("--repo")
    p.add_argument("--branch")
    p.add_argument("--framework", help="skip detection and use this preset")
    add("projects", cmd_projects, "list your projects", project=False)
    add("status", cmd_status, "show a project's deployments")
    p = add("deploy", cmd_deploy, "deploy (Git projects build the branch; upload projects zip --dir)")
    p.add_argument("--preview", action="store_true")
    p.add_argument("--branch")
    p.add_argument("--dir", help="folder to upload for upload projects (default: .)")
    p.add_argument("--wait", action="store_true", help="stream the log until it finishes")
    p = add("logs", cmd_logs, "print or follow a deployment log")
    p.add_argument("deployment", nargs="?", type=int)
    p.add_argument("--follow", "-f", action="store_true")
    p = add("redeploy", cmd_redeploy, "rebuild a deployment's commit")
    p.add_argument("deployment", nargs="?", type=int)
    p.add_argument("--wait", action="store_true")
    p = add("rollback", cmd_rollback, "publish the previous successful production deployment")
    p.add_argument("--to", type=int, help="deployment number")
    p = add("env", cmd_env, "manage environment variables")
    p.add_argument("action", choices=("list", "set", "rm"))
    p.add_argument("values", nargs="*")
    p.add_argument("--plain", action="store_true", help="store as a non-secret value")
    p = add("domains", cmd_domains, "manage custom domains")
    p.add_argument("action", choices=("list", "add", "verify", "rm"))
    p.add_argument("hostname", nargs="?")
    for name in ("stop", "start", "restart"):
        p = add(name, cmd_app, f"{name} the running application")
        p.set_defaults(command=name)
    p = add("delete", cmd_delete, "delete a project")
    p.add_argument("--yes", action="store_true")
    return ap


def main(argv=None):
    ap = parser()
    # argparse (before 3.12) cannot give "values" the words after an option in the middle
    # (``env set -p web-app X=1``); collect them here instead of failing with a usage error.
    args, extra = ap.parse_known_args(argv)
    if extra:
        if getattr(args, "cmd", None) == "env" and not any(e.startswith("-") for e in extra):
            args.values = list(args.values) + extra
        else:
            ap.error("unrecognized arguments: " + " ".join(extra))
    try:
        args.fn(args)
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
