"""Python batch / command-line projects: classified, run in an isolated container, results kept.

A project with Python scripts but no web entry point (data generators, analysis, ML training, release
tooling) is not a website. Codeskys used to refuse it ("no web application to run"). Here it becomes a
*job* deployment (``deployments.provider = 'job'``):

1. :func:`analyze` reads every script with ``ast`` (nothing is executed): imports, third-party
   packages, a ``__main__`` guard or top-level code, ``sys.argv`` / ``argparse`` arguments, the
   docstring's ``Usage:`` line.
2. The plan is, in order of precedence: the owner-approved plan saved in Codeskys
   (``<instance>/jobs/<project>/plan.json``), a ``codeskys.job.json`` in the upload, or a proposal
   from the analysis (marked ``proposed``; the Results Studio shows it for review).
3. :func:`run_job` copies the uploaded source into a fresh work directory and runs the steps in one
   container, on one of two backends (:func:`backend`): this machine's Docker (the laptop setup,
   ``KOVA_LOCAL_DOCKER=1``) or the host's pipeline runner (``infra/pipelines``, the VPS setup), which
   runs the same script in the same image with the same limits. Without either, Python job uploads
   are refused as before. Each container has no network, CPU / memory / PID limits, all capabilities dropped, read-only root
   filesystem, non-root user, per-step and total time limits. The uploaded archive is never changed.
4. Exit codes, standard output and error, every generated file (size + SHA-256) and the plan's
   acceptance checks (evaluated by Codeskys on the host, never by the project) are recorded. The
   deployment is ``ready`` only when every step exited 0 and every check passed.

Results live under the private instance directory and are served only to people who may see the
project (``/api/deployments/<id>/results``); nothing is reachable through a public app address.
"""
from __future__ import annotations

import ast
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

from flask import Blueprint, current_app, jsonify, request, send_file

JOB = "job"
PLAN_FILE = "codeskys.job.json"
IMAGE = "python:3.12-slim"
MAX_STEPS = 30
STEP_TIMEOUT = 900
TOTAL_TIMEOUT = 1800
LOG_LINES_PER_STEP = 300
PREVIEW_BYTES = 64 * 1024
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", "tests", "test", ".ipynb_checkpoints"}
PRIVATE_HINTS = ("private", "secret", "answer", "credential", "password", ".env", "token", "_key", "key.")
_ARG = re.compile(r"^[A-Za-z0-9_.,:=@%+/-]{1,300}$")

bp = Blueprint("pyjobs", __name__, url_prefix="/api")


class JobError(RuntimeError):
    pass


# ================================================================= analysis (no execution)

def _stdlib() -> set:
    return set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}


def analyze_script(path: str, text: str, local_modules: set) -> dict:
    """What one script needs and how it is started, from its syntax tree."""
    out = {"path": path, "imports": [], "third_party": [], "entry": False, "args": [], "usage": "",
           "argparse": False, "syntax_error": "", "options": [], "py_refs": [], "py_groups": [], "canonical": ""}
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        out["syntax_error"] = f"line {exc.lineno}: {exc.msg}"
        return out
    doc = ast.get_docstring(tree) or ""
    m = re.search(r"Usage:\s*(?:python3?\s+)?(\S+\.py)\s*([^\n]*)", doc)
    if m:
        out["usage"] = (m.group(1) + " " + m.group(2)).strip()
        out["args"] = [{"name": a.strip("<>[]"), "required": not a.startswith("[")}
                       for a in re.findall(r"<[^>]+>|\[[^\]]+\]", m.group(2))]
        if PurePosixPath(m.group(1)).name != PurePosixPath(path).name:
            out["canonical"] = PurePosixPath(m.group(1)).name     # the name it is meant to run under
    # .py names in the code (not the docstring): files it runs or reads next to itself, and per statement, so a
    # statement naming an uploaded script and a destination (add("scripts/x.py", open("x_src.py"))) is an install.
    docnode = tree.body[0] if tree.body and isinstance(tree.body[0], ast.Expr) and \
        isinstance(getattr(tree.body[0], "value", None), ast.Constant) else None
    for stmt in ast.walk(tree):
        if not isinstance(stmt, ast.stmt) or stmt is docnode or isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                                  ast.ClassDef, ast.If, ast.For, ast.While,
                                                                                  ast.With, ast.Try, ast.Module)):
            continue
        lits = [n.value for n in ast.walk(stmt) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and n.value.endswith(".py") and len(n.value) < 200 and "\n" not in n.value]
        if lits:
            out["py_groups"].append(lits)
            out["py_refs"].extend(x for x in lits if x not in out["py_refs"])
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods.add(node.module.split(".")[0])
    out["imports"] = sorted(mods)
    out["third_party"] = sorted(m for m in mods if m not in _stdlib() and m not in local_modules)
    body = [n for n in tree.body if not isinstance(n, (ast.Import, ast.ImportFrom, ast.FunctionDef,
                                                       ast.AsyncFunctionDef, ast.ClassDef))
            and not (isinstance(n, ast.Expr) and isinstance(getattr(n, "value", None), ast.Constant))]
    out["entry"] = any(isinstance(n, ast.If) and "__main__" in ast.unparse(n.test) for n in tree.body) or bool(body)
    # sys.argv[1], sys.argv[1:4], and names bound from it (kit, priv = sys.argv[1], sys.argv[2]).
    highest, names = 0, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) == "sys.argv":
            s = node.slice
            if isinstance(s, ast.Constant) and isinstance(s.value, int):
                highest = max(highest, s.value)
            elif isinstance(s, ast.Slice) and isinstance(s.upper, ast.Constant):
                highest = max(highest, int(s.upper.value) - 1)
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            t, v = node.targets[0], node.value
            pairs = list(zip(t.elts, v.elts)) if isinstance(t, ast.Tuple) and isinstance(v, ast.Tuple) else [(t, v)]
            for tt, vv in pairs:
                if isinstance(tt, ast.Name) and isinstance(vv, ast.Subscript) and ast.unparse(vv.value) == "sys.argv" \
                        and isinstance(vv.slice, ast.Constant):
                    names[vv.slice.value] = tt.id
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("add_argument") and node.args:
            out["argparse"] = True
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.startswith("--"):
                dflt = next((k.value.value for k in node.keywords if k.arg == "default" and isinstance(k.value, ast.Constant)), None)
                required = any(k.arg == "required" and isinstance(k.value, ast.Constant) and k.value.value for k in node.keywords)
                out["options"].append({"flag": first.value, "default": dflt if isinstance(dflt, (str, int, float)) else None,
                                       "required": required})
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and not first.value.startswith("-"):
                has_default = any(k.arg == "default" for k in node.keywords)
                nargs = next((k.value.value for k in node.keywords if k.arg == "nargs" and isinstance(k.value, ast.Constant)), None)
                if not any(a["name"] == first.value for a in out["args"]):
                    out["args"].append({"name": first.value, "required": not has_default and nargs not in ("?", "*")})
    if highest and not out["args"]:
        out["args"] = [{"name": names.get(i, f"arg{i}"), "required": True} for i in range(1, highest + 1)]
    return out


def analyze(paths, read) -> dict:
    """{"scripts": [...], "entry_points": [...], "third_party": [...], "requirements": bool, "plan_file": bool}"""
    paths = sorted(p for p in paths if p.endswith(".py") and not (set(PurePosixPath(p).parts[:-1]) & SKIP_DIRS))
    local = {PurePosixPath(p).stem for p in paths} | {PurePosixPath(p).parts[0] for p in paths if "/" in p}
    scripts = []
    for p in paths[:200]:
        text = read(p)
        if text is None:
            continue
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        scripts.append(analyze_script(p, text, local))
    third = sorted({m for s in scripts for m in s["third_party"]})
    installs = find_installs(scripts)
    return {"scripts": scripts, "entry_points": [s["path"] for s in scripts if s["entry"] and not s["syntax_error"]],
            "third_party": third, "requirements": False, "plan_file": False, "installs": installs,
            "missing_refs": missing_refs(scripts, installs)}


def find_installs(scripts: list) -> list:
    """Scripts that copy another uploaded script to a new place: one statement naming exactly one uploaded script
    (the source) and exactly one other .py path (the destination, relative to the installer's output folder).
    [{"by": installer path, "source": uploaded path, "target": "scripts/x.py"}]"""
    by_name = {}
    for s in scripts:
        by_name.setdefault(PurePosixPath(s["path"]).name, []).append(s["path"])
    out = []
    for s in scripts:
        for group in s.get("py_groups", []):
            sources = [x for x in group if PurePosixPath(x).name in by_name and PurePosixPath(x).name != PurePosixPath(s["path"]).name]
            targets = [x for x in group if PurePosixPath(x).name not in by_name and not x.startswith("/") and ".." not in x.split("/")]
            if len(sources) == 1 and len(targets) == 1 and len(by_name[PurePosixPath(sources[0]).name]) == 1:
                rec = {"by": s["path"], "source": by_name[PurePosixPath(sources[0]).name][0], "target": targets[0]}
                if rec not in out:
                    out.append(rec)
    return out


def missing_refs(scripts: list, installs: list) -> dict:
    """Script path -> {"installed": [...], "absent": [...]}: the .py files it names next to itself that are not
    uploaded in its folder. "installed" ones are written by another script (run the installed copy); "absent"
    ones exist nowhere in the upload (running the script in place fails with "can't open file")."""
    uploaded = {s["path"] for s in scripts}
    installed = {PurePosixPath(i["target"]).name for i in installs}
    out = {}
    for s in scripts:
        folder = PurePosixPath(s["path"]).parent
        here = lambda r: (r if str(folder) == "." else f"{folder}/{r}") in uploaded  # noqa: E731
        refs = [r for r in s.get("py_refs", []) if "/" not in r and r != PurePosixPath(s["path"]).name and not here(r)]
        if refs:
            out[s["path"]] = {"installed": [r for r in refs if r in installed], "absent": [r for r in refs if r not in installed]}
    return out


def _slot(name: str) -> str:
    n = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return re.sub(r"_(dir|path|folder|directory)$", "", n) or "out"


# Proposal order: scripts that create things first, then the ones that transform, then the ones that check.
_ORDER = ((0, ("gen", "generate", "create", "make", "prepare", "download", "fetch", "seed")),
          (2, ("check", "verify", "validate", "test", "evaluate", "report", "audit")))


def _rank(path: str) -> int:
    words = re.split(r"[^a-z0-9]+", PurePosixPath(path).stem.lower())
    for rank, verbs in _ORDER:
        if words and words[0] in verbs:
            return rank
    return 1


def _link(slots: set) -> dict:
    """reference_pack -> pack, priv -> private: one folder for names that are clearly the same thing."""
    out = {}
    for a in slots:
        target = next((b for b in sorted(slots, key=len) if b != a and (a.endswith("_" + b) or
                       (len(a) >= 4 and b.startswith(a)))), a)
        out[a] = target
    return out


_GENERIC_SLOTS = {"out", "output", "outdir", "out_dir", "dest", "destination", "target", "dir", "folder", "path",
                  "result", "results", "build"}
_OUT_FLAGS = {"--out", "--output", "--into", "--dest", "--destination", "--out-dir", "--output-dir", "--outdir",
              "--target-dir"}
_ROOT_FLAGS = {"--project-dir", "--project", "--root", "--root-dir", "--base-dir", "--source-dir", "--src"}
_VERBS = {v for _, vs in _ORDER for v in vs} | {"build", "run", "write", "export", "package", "pack", "compile",
                                                 "install", "extract", "release", "publish", "deploy"}
_ARCHIVE_EXT = (".zip", ".tar", ".tgz", ".tar.gz", ".whl", ".jar")


def _noun(stem: str) -> str:
    """gen_kit -> kit, build_hub_content -> hub_content: what a script makes, for naming its output folder."""
    words = [w for w in re.split(r"[^a-z0-9]+", stem.lower()) if w and w != "src"]
    rest = [w for w in words if w not in _VERBS]
    return "_".join(rest or words) or "out"


def _tokens(text: str) -> set:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) >= 3} - {"dir", "path", "file", "src", "zip"}


def _script_root(path: str) -> str:
    """The project folder a script belongs to: the parent of scripts/ (or bin/, tools/), else its own folder."""
    parent = PurePosixPath(path).parent
    if parent.name in ("scripts", "bin", "tools"):
        parent = parent.parent
    return "" if str(parent) == "." else str(parent)


def propose_plan(analysis: dict) -> dict:
    """A plan built from what the scripts themselves say, never from a project's names.

    * Each runnable script once. A script that another script installs (copies to a new place, see
      :func:`find_installs`) runs as the installed copy, after its installer: in place it would miss the files it
      expects next to it.
    * Output options (``--out``, ``--into``...) with a default write under ``out/``; ``--project-dir`` points at the
      folder the script belongs to. Positional arguments named like an archive another step writes receive that
      archive; folder arguments get one output folder per meaning (``<out_dir>`` of ``gen_kit`` is ``out/kit``).
    * Steps are ordered by what they need: producers before consumers, an installer before what it installs, a
      script before one that runs it; ties: creating scripts first, checking scripts last.
    * Each archive the plan writes gets platform checks (exists, valid archive with safe member paths).
    Marked ``proposed``: the owner reviews and saves it in the Results Studio."""
    notes = []
    scripts = {s["path"]: copy.deepcopy(s) for s in analysis["scripts"] if s["entry"] and not s["syntax_error"]}
    installs = [i for i in analysis.get("installs", []) if i["by"] in scripts and i["source"] in scripts]
    installed_by = {i["source"]: i for i in installs}
    steps = []
    for path, s in sorted(scripts.items()):
        inst = installed_by.get(path)
        stem = PurePosixPath(inst["target"] if inst else path).stem
        steps.append({"src": path, "s": s, "install": inst, "stem": stem, "rank": _rank(stem), "argv_tail": [],
                      "produces": set(), "needs": set(), "after": set()})
    by_src = {st["src"]: st for st in steps}

    # 1. options: outputs under out/ (files with an archive/data extension are artifacts other steps may consume)
    artifacts = {}                                     # out/<file> -> producing step
    for st in steps:
        for o in st["s"].get("options", []):
            d = o.get("default")
            if o["flag"] in _OUT_FLAGS and isinstance(d, str) and d not in ("", ".") and "/" not in d and ".." not in d:
                target = "out/" + d
                st["argv_tail"] += [o["flag"], target]
                st["produces"].add(target)
                if PurePosixPath(d).suffix:
                    artifacts[target] = st
    # 2. positional arguments
    slots = {}
    for st in steps:
        for a in st["s"]["args"]:
            if not a["required"] or a["name"].startswith("-"):
                continue
            want = _tokens(a["name"])
            match = [p for p, prod in artifacts.items() if prod is not st and want & _tokens(PurePosixPath(p).name)]
            if len(match) == 1:
                a["_value"] = match[0]
                st["needs"].add(match[0])
                continue
            base = _slot(a["name"])
            generic = base in _GENERIC_SLOTS or re.fullmatch(r"arg\d+", base)
            a["_slot"] = _noun(st["stem"]) if generic else base
            a["_out"] = bool(generic)
            slots[a["_slot"]] = True
    link = _link(set(slots))
    for st in steps:
        for a in st["s"]["args"]:
            if "_slot" in a:
                a["_value"] = "out/" + link[a["_slot"]]
                (st["produces"] if a["_out"] or st["rank"] == 0 else st["needs"]).add(a["_value"])
    # 3. the folder a script belongs to
    for st in steps:
        root = None
        if st["install"]:
            inst_step = by_src[st["install"]["by"]]
            out_arg = next((a["_value"] for a in inst_step["s"]["args"] if a.get("_out")), None)
            if out_arg is None:
                notes.append(f"{st['install']['by']} installs {st['src']} but has no output folder argument; "
                             f"{st['src']} runs in place.")
                st["install"] = None
            else:
                st["script"] = f"{out_arg}/{st['install']['target']}"
                st["after"].add(inst_step["src"])
                rel = _script_root(st["install"]["target"])
                root = out_arg + ("/" + rel if rel else "")
                notes.append(f"{st['src']} is installed by {st['install']['by']} as {st['install']['target']}: the "
                             f"installed copy ({st['script']}) runs, after the installer.")
        if not st["install"]:
            st["script"] = "src/" + st["src"]
            rel = _script_root(st["src"])
            root = "src" + ("/" + rel if rel else "")
        for o in st["s"].get("options", []):
            if o["flag"] in _ROOT_FLAGS and o.get("default") in (".", "./", None):
                st["argv_tail"] = [o["flag"], root] + st["argv_tail"]
                if root.startswith("out/"):
                    st["needs"].add(root)
    # 4. order: producers before consumers, installers before installed copies, a script before one that runs it
    producer = {}
    for st in steps:
        for p in st["produces"]:
            producer.setdefault(p, st)
    names = {PurePosixPath(st["script"]).name: st for st in steps}
    for st in steps:
        for n in st["needs"]:
            prod = producer.get(n) or next((producer[p] for p in producer if n.startswith(p + "/")), None)
            if prod is not None and prod is not st:
                st["after"].add(prod["src"])
        for ref in st["s"].get("py_refs", []):
            if "/" in ref:                              # a path it writes or reads, not a script next to it that it runs
                continue
            other = names.get(PurePosixPath(ref).name)
            if other is not None and other is not st and st["src"] not in other["after"]:
                st["after"].add(other["src"])
    ordered, done = [], set()
    while len(ordered) < len(steps):
        ready = [st for st in steps if st["src"] not in done and st["after"] <= done]
        if not ready:                                   # a cycle: fall back to the plain order for the rest
            ready = [st for st in steps if st["src"] not in done]
            notes.append("Some steps depend on each other in a cycle; check their order.")
        nxt = min(ready, key=lambda st: (st["rank"], st["stem"]))
        ordered.append(nxt)
        done.add(nxt["src"])
    plan_steps, checks = [], []
    for st in ordered:
        argv = ["python", st["script"]] + [a["_value"] for a in st["s"]["args"] if "_value" in a] + st["argv_tail"]
        plan_steps.append({"name": st["stem"].replace("_", " "), "argv": argv})
        guessed = [a for a in st["s"]["args"] if "_slot" in a]
        if guessed:
            notes.append(f"{st['src']}: {', '.join(a['name'] for a in guessed)} filled with output folders "
                         f"({', '.join(a['_value'] for a in guessed)}); check that they match what the script expects.")
        miss = (analysis.get("missing_refs") or {}).get(st["src"], {})
        if miss.get("absent") and not st["install"]:
            notes.append(f"{st['src']} names {', '.join(miss['absent'])} next to itself, which is not in the upload "
                         "and no step writes it: that step will fail unless the file is added.")
    for p, st in artifacts.items():
        if p.endswith(_ARCHIVE_EXT):
            checks += [{"type": "file_exists", "name": f"{PurePosixPath(p).name} written", "path": p},
                       {"type": "archive_valid", "name": f"{PurePosixPath(p).name} is a valid archive", "path": p}]
    if analysis["third_party"] and not analysis["requirements"]:
        notes.append("Imports without a requirements.txt: " + ", ".join(analysis["third_party"]) + ".")
    return {"source": "proposed", "steps": plan_steps[:MAX_STEPS], "checks": checks, "notes": notes}


def is_job(analysis: dict) -> bool:
    return bool(analysis["entry_points"]) or analysis["plan_file"]


def validate_plan(plan) -> dict:
    """The plan if it is safe to run, else JobError. Only ``python <script under src/> args``."""
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) or not plan["steps"]:
        raise JobError("The plan needs at least one step.")
    if len(plan["steps"]) > MAX_STEPS:
        raise JobError(f"At most {MAX_STEPS} steps.")
    clean = {"source": str(plan.get("source") or "owner")[:20], "steps": [], "checks": [],
             "notes": [str(n)[:300] for n in (plan.get("notes") or [])][:20],
             "total_timeout_s": min(int(plan.get("total_timeout_s") or TOTAL_TIMEOUT), 3600),
             "private": [str(p)[:200] for p in (plan.get("private") or [])][:50]}
    for i, st in enumerate(plan["steps"], 1):
        argv = st.get("argv") if isinstance(st, dict) else None
        if not isinstance(argv, list) or len(argv) < 2 or argv[0] not in ("python", "python3"):
            raise JobError(f"Step {i}: a step is python followed by a script under src/.")
        if not str(argv[1]).startswith(("src/", "out/")) or not str(argv[1]).endswith(".py"):
            raise JobError(f"Step {i}: the script must be a .py file under src/ (uploaded) or out/ (written by an "
                           "earlier step).")
        for a in argv[1:]:
            a = str(a)
            if not _ARG.match(a) or ".." in a.split("/") or a.startswith("/"):
                raise JobError(f"Step {i}: argument {a!r} is not allowed (relative paths and plain values only).")
        clean["steps"].append({"name": str(st.get("name") or f"step {i}")[:80], "argv": ["python"] + [str(a) for a in argv[1:]],
                               "timeout_s": min(int(st.get("timeout_s") or STEP_TIMEOUT), 3600)})
    for c in plan.get("checks") or []:
        kind = c.get("type") if isinstance(c, dict) else None
        if kind not in ("stdout_contains", "file_exists", "file_size", "same_tree", "same_file", "archive_valid"):
            raise JobError(f"Unknown check type {kind!r}.")
        for k in ("path", "a", "b"):
            v = c.get(k)
            if v is not None and (".." in str(v).split("/") or str(v).startswith("/")):
                raise JobError(f"Check path {v!r} is not allowed.")
        clean["checks"].append({k: c[k] for k in ("type", "name", "step", "text", "path", "bytes", "a", "b") if k in c})
    return clean


# ================================================================= storage

def jobs_root(cfg) -> Path:
    return Path(cfg["INSTANCE_DIR"]) / "jobs"


def project_dir(cfg, project_id) -> Path:
    return jobs_root(cfg) / str(int(project_id))


def run_dir(cfg, project_id, dep_id) -> Path:
    return project_dir(cfg, project_id) / f"run-{int(dep_id)}"


def saved_plan(cfg, project_id):
    p = project_dir(cfg, project_id) / "plan.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def save_plan(cfg, project_id, plan, user_id) -> dict:
    plan = validate_plan(plan) | {"source": "owner", "approved_by": user_id, "approved_at": _now()}
    d = project_dir(cfg, project_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "plan.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    return plan


def _now():
    from .db import utcnow
    return utcnow()


def _private(path: str, plan: dict) -> bool:
    low = path.lower()
    return any(h in low for h in PRIVATE_HINTS) or any(fnmatch.fnmatch(path, g) for g in plan.get("private", []))


# ================================================================= execution

RUNNER = r'''
import json, os, subprocess, sys, time
base = os.environ.get("CODESKYS_JOB_DIR", "/job")
plan = json.load(open(base + "/plan.json"))
os.makedirs(base + "/logs", exist_ok=True)
start = int(plan.get("start_step") or 1)
res = {"steps": [], "started": time.time()}
if start > 1:                                  # resumed: the earlier steps' records and outputs were kept
    try:
        prev = json.load(open(base + "/logs/progress.json")).get("steps", [])
    except (OSError, ValueError):
        prev = []
    res["steps"] = [dict(s, reused=True) for s in prev if s.get("n", 0) < start]
def save():
    tmp = base + "/logs/progress.json.tmp"; json.dump(res, open(tmp, "w")); os.replace(tmp, base + "/logs/progress.json")
def find(name):
    hits = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in ("logs", ".deps", "__pycache__")]
        hits += [os.path.relpath(os.path.join(root, f), base).replace(os.sep, "/") for f in files if f == name]
    return sorted(hits)
for i, st in enumerate(plan["steps"], 1):
    if i < start:
        continue
    argv = [sys.executable] + st["argv"][1:]
    rec = {"n": i, "name": st["name"], "argv": st["argv"], "status": "running", "started": time.time()}
    res["steps"].append(rec); save()
    with open(f"{base}/logs/{i}.out", "wb") as out, open(f"{base}/logs/{i}.err", "wb") as err:
        script = st["argv"][1]
        if not os.path.isfile(os.path.join(base, script)):
            hits = find(os.path.basename(script))
            if len(hits) == 1:                 # one file with that name: an unambiguous correction, recorded
                rec["resolved"] = {"from": script, "to": hits[0]}
                argv[1] = hits[0]
                out.write(f"[codeskys] {script} does not exist; running {hits[0]} (the only file with that name)\n".encode())
            else:
                why = (f"{len(hits)} files have that name ({', '.join(hits[:5])}), so the right one is not certain"
                       if hits else "no earlier step wrote it and it is not in the upload")
                rec["exit"], rec["status"] = None, "missing"
                rec["error"] = f"{script} does not exist: {why}"
                err.write(("[codeskys] " + rec["error"] + "\n").encode())
        if rec["status"] == "running":
            try:
                p = subprocess.run(argv, cwd=base, stdout=out, stderr=err, timeout=st["timeout_s"],
                                   env={"PATH": os.environ["PATH"], "HOME": "/tmp", "PYTHONUNBUFFERED": "1",
                                        "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8",
                                        "PYTHONPATH": os.environ.get("PYTHONPATH", "")})
                rec["exit"] = p.returncode
                rec["status"] = "passed" if p.returncode == 0 else "failed"
            except subprocess.TimeoutExpired:
                rec["exit"], rec["status"] = None, "timeout"
    rec["duration_ms"] = int((time.time() - rec["started"]) * 1000); save()
    if rec["status"] != "passed":
        break
res["finished"] = time.time(); save()
'''


def _docker():
    from .localdocker import docker_binary
    return docker_binary()


def _run(args, timeout=120):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run([_docker(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, creationflags=flags)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(work: Path, plan: dict) -> list:
    """Every file the job produced (anything under the work directory except the source and logs)."""
    files = []
    for p in sorted(work.rglob("*")):
        rel = p.relative_to(work).as_posix()
        if not p.is_file() or rel.split("/")[0] in ("src", "logs") or rel in ("plan.json", "runner.py"):
            continue
        files.append({"path": rel, "bytes": p.stat().st_size, "sha256": _sha256(p),
                      "kind": p.suffix.lower().lstrip(".") or "file", "private": _private(rel, plan)})
    return files


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): _sha256(p) for p in sorted(root.rglob("*")) if p.is_file()} \
        if root.is_dir() else {}


def restore_steps(work: Path, prev: Path, plan: dict, from_step: int) -> int:
    """Copy what steps 1..from_step-1 of an earlier run produced into ``work`` so the run starts at ``from_step``.
    Only when those steps passed there and run exactly the same commands now (else JobError). Returns from_step."""
    if from_step < 2 or from_step > len(plan["steps"]):
        raise JobError(f"step {from_step} is not a step of the plan")
    res = json.loads((prev / "results.json").read_text("utf-8"))
    done = {s["n"]: s for s in res.get("steps", [])}
    for n in range(1, from_step):
        old = done.get(n)
        if old is None or old.get("status") != "passed":
            raise JobError(f"step {n} did not pass in deployment {prev.name.split('-')[-1]}")
        if old.get("argv") != plan["steps"][n - 1]["argv"]:
            raise JobError(f"step {n} runs a different command now")
    for item in prev.iterdir():
        if item.name in ("src", "runner.py", "plan.json", "results.json", "logs", ".deps"):
            continue
        dest = work / item.name
        if item.is_dir():
            shutil.copytree(item, dest, symlinks=False, dirs_exist_ok=True)
        elif item.is_file():
            shutil.copy2(item, dest)
    (work / "logs").mkdir(parents=True, exist_ok=True)
    for n in range(1, from_step):
        for ext in ("out", "err"):
            if (prev / "logs" / f"{n}.{ext}").is_file():
                shutil.copy2(prev / "logs" / f"{n}.{ext}", work / "logs" / f"{n}.{ext}")
    kept = [s for s in res.get("steps", []) if s["n"] < from_step]
    (work / "logs" / "progress.json").write_text(json.dumps({"steps": kept}), encoding="utf-8")
    return from_step


def preflight(plan: dict, analysis: dict, work: Path) -> tuple:
    """(errors, warnings) for a plan before anything runs. Errors: a script under src/ that is not in the upload, a
    script under out/ that no earlier step can write, an uploaded script run in place although the files it runs
    next to itself exist only as installed copies. Warnings: what can only be confirmed when the step starts."""
    errors, warnings = [], []
    installs = analysis.get("installs", [])
    refs = analysis.get("missing_refs") or {}
    earlier = []                                          # argv of the steps before this one
    for i, st in enumerate(plan["steps"], 1):
        script = st["argv"][1]
        if script.startswith("src/"):
            rel = script[4:]
            if not (work / script).is_file():
                errors.append(f"step {i} runs {script}, which is not in the upload.")
            miss = refs.get(rel, {})
            if miss.get("installed"):
                inst = next((x for x in installs if x["source"] == rel), None)
                where = (f" {inst['by']} installs this script as {inst['target']} together with them: run that copy from "
                         "its output folder (the proposed plan does)") if inst else ""
                errors.append(f"step {i} runs {script} in place, but it runs {', '.join(miss['installed'])} next to itself, "
                              f"which exist only as copies written by another script.{where}")
            if miss.get("absent"):
                warnings.append(f"step {i}: {script} names {', '.join(miss['absent'])} next to itself, which is not in "
                                "the upload; the step fails if it really needs it.")
        else:
            written = any(f"{a}/{x['target']}" == script for prev in earlier for a in prev[2:] for x in installs
                          if prev[1] == "src/" + x["by"])
            produced_dir = any(script.startswith(a.rstrip("/") + "/") for prev in earlier for a in prev[2:]
                               if a.startswith("out/"))
            if not written and not produced_dir:
                errors.append(f"step {i} runs {script}, which no earlier step writes.")
            elif not written:
                warnings.append(f"step {i} runs {script}, written by an earlier step; checked again when it starts.")
        earlier.append(st["argv"])
    return errors, warnings


def archive_report(path: Path) -> tuple:
    """(valid, evidence) for a generated archive, checked by Codeskys on the host (the project's own verifier, if
    it has one, runs as a step): it opens, every member's CRC matches, no member is absolute or climbs out with
    ``..``, and a manifest of SHA-256 sums inside it (``*MANIFEST*.json``), if present, matches the members."""
    import tarfile
    import zipfile
    if not path.is_file():
        return False, "missing"
    size = path.stat().st_size
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
                bad = zf.testzip()
                if bad:
                    return False, f"damaged member {bad!r} (CRC mismatch)"
                unsafe = [n for n in names if n.startswith("/") or ".." in PurePosixPath(n).parts or ":" in n.split("/")[0]]
                if unsafe:
                    return False, f"unsafe member path {unsafe[0]!r}"
                note = ""
                man = next((n for n in names if re.search(r"manifest[^/]*\.json$", n, re.I)), None)
                if man:
                    try:
                        data = json.loads(zf.read(man))
                    except ValueError:
                        return False, f"{man} is not valid JSON"
                    sums = data.get("files") if isinstance(data, dict) else None
                    entries = sums.items() if isinstance(sums, dict) else [(e.get("path"), e.get("sha256")) for e in sums or []
                                                                          if isinstance(e, dict)]
                    checked = wrong = 0
                    for name, digest in entries:
                        if isinstance(name, str) and isinstance(digest, str) and name in names:
                            checked += 1
                            wrong += hashlib.sha256(zf.read(name)).hexdigest() != digest.lower()
                    if wrong:
                        return False, f"{wrong} of {checked} files differ from {man}"
                    if checked:
                        note = f"; {checked} files match the SHA-256 sums in {man}"
                return True, f"valid ZIP, {len(names)} members, CRC-32 verified, safe paths, {size:,} bytes{note}"
        with tarfile.open(path) as tf:
            members = tf.getmembers()
            unsafe = [m.name for m in members if m.name.startswith("/") or ".." in PurePosixPath(m.name).parts
                      or m.issym() or m.islnk()]
            if unsafe:
                return False, f"unsafe member {unsafe[0]!r}"
            return True, f"valid tar archive, {len(members)} members, safe paths, {size:,} bytes"
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        return False, f"not a readable archive ({exc.__class__.__name__})"


def evaluate_checks(work: Path, plan: dict, steps: list) -> list:
    """Each acceptance check with the evidence it was decided on."""
    out = []
    for c in plan.get("checks", []):
        kind, ok, evidence = c["type"], False, ""
        if kind == "stdout_contains":
            st = next((s for s in steps if s["name"] == c.get("step")), None)
            text = (work / "logs" / f"{st['n']}.out").read_text("utf-8", "replace") if st else ""
            ok = bool(st) and c.get("text", "") in text
            evidence = f"step {c.get('step')!r} output {'contains' if ok else 'does not contain'} {c.get('text')!r}"
        elif kind == "file_exists":
            ok = (work / c["path"]).is_file()
            evidence = f"{c['path']} {'exists' if ok else 'is missing'}"
        elif kind == "file_size":
            p = work / c["path"]
            size = p.stat().st_size if p.is_file() else None
            ok = size == int(c["bytes"])
            evidence = f"{c['path']}: {size if size is not None else 'missing'} bytes, expected {int(c['bytes']):,}"
        elif kind == "archive_valid":
            ok, evidence = archive_report(work / c["path"])
            evidence = f"{c['path']}: {evidence}"
        elif kind in ("same_tree", "same_file"):
            a, b = work / c["a"], work / c["b"]
            if kind == "same_file":
                ha = _sha256(a) if a.is_file() else None
                hb = _sha256(b) if b.is_file() else None
                ok = ha is not None and ha == hb
                evidence = f"sha256 {c['a']} = {(ha or 'missing')[:16]}…, {c['b']} = {(hb or 'missing')[:16]}…"
            else:
                ta, tb = _tree(a), _tree(b)
                diff = sorted(k for k in set(ta) | set(tb) if ta.get(k) != tb.get(k))
                ok = bool(ta) and not diff
                evidence = (f"{len(ta)} files in {c['a']} identical to {c['b']} (SHA-256 per file)" if ok else
                            f"{len(diff)} of {len(set(ta) | set(tb))} files differ: " + ", ".join(diff[:5]))
        out.append({"name": c.get("name") or kind, "type": kind, "passed": ok, "evidence": evidence})
    return out


def run_job(conn, app_config, dep, project, beat):
    """The engine's handler for a ``job`` deployment."""
    from . import uploads
    from .engine import Cancelled, _cancel_requested, _finish, _log, _set
    dep_id = dep["id"]
    log = (lambda msg, level="info", stage="running": _log(conn, dep_id, msg, level, stage))
    pdir = project_dir(app_config, project["id"])
    work = run_dir(app_config, project["id"], dep_id)
    source_zip = pdir / f"source-{dep_id}.zip"
    staged = uploads.staged_zip(app_config, project["id"], dep_id)
    if staged.is_file():
        pdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(staged, source_zip)                      # kept for re-runs; the original upload is not changed
    elif dep["commit_sha"] and (pdir / f"source-{dep['commit_sha'][:16]}.zip").is_file():
        source_zip = pdir / f"source-{dep['commit_sha'][:16]}.zip"
    if not source_zip.is_file():
        latest = sorted(pdir.glob("source-*.zip"), key=lambda p: p.stat().st_mtime)
        if not latest:
            _finish(conn, dep, project, "failed", error="The project's uploaded source is no longer on the server. Upload it again.")
            return
        source_zip = latest[-1]
    _set(conn, dep_id, stage="preparing")
    shutil.rmtree(work, ignore_errors=True)
    src = work / "src"
    try:
        uploads.unpack(source_zip, src, max_bytes=int(app_config["MAX_UPLOAD_MB"]) * 1024 * 1024 * 4,
                       max_files=int(app_config["MAX_UPLOAD_FILES"]), site=False)
    except uploads.UploadError as exc:
        _finish(conn, dep, project, "failed", error=str(exc))
        return
    import zipfile
    with zipfile.ZipFile(source_zip) as zf:
        wrapper = uploads._source_root([p for p, _ in uploads._members(zf)]).rstrip("/")
    if wrapper:                                               # one wrapper folder: its contents become src/
        inner = src.joinpath(*wrapper.split("/"))
        tmp = work / "_src"
        inner.rename(tmp)
        shutil.rmtree(src, ignore_errors=True)
        tmp.rename(src)
    files = [p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()]
    log(f"Source copied into an isolated work directory: {len(files):,} files (the uploaded archive is not changed).", stage="preparing")
    analysis = analyze(files, lambda p: (src / p).read_text("utf-8", "replace") if (src / p).is_file() else None)
    log("Analysis: " + ", ".join(f"{s['path']} ({'entry point' if s['entry'] else 'module'}"
                                  + (f"; args: {' '.join(a['name'] for a in s['args'])}" if s['args'] else "") + ")"
                                  for s in analysis["scripts"]), stage="preparing")
    plan = saved_plan(app_config, project["id"])
    if plan is None and (src / PLAN_FILE).is_file():
        try:
            plan = validate_plan(json.loads((src / PLAN_FILE).read_text("utf-8")) | {"source": "project file"})
        except (ValueError, JobError) as exc:
            _finish(conn, dep, project, "failed", error=f"{PLAN_FILE} is not a valid job plan: {exc}")
            return
    if plan is None:
        analysis["requirements"] = (src / "requirements.txt").is_file()
        plan = validate_plan(propose_plan(analysis))
        plan["source"] = "proposed"
        log("No approved job plan yet: running the plan Codeskys proposed from the scripts. Review it in the Results "
            "Studio (Plan) and save your own if the arguments differ.", "warn", "preparing")
    else:
        log(f"Job plan: {plan['source']} ({len(plan['steps'])} step(s)).", stage="preparing")
    for note in plan.get("notes", []):
        log(f"Plan note: {note}", stage="preparing")
    errors, warnings = preflight(plan, analysis, work)
    for w in warnings:
        log(f"Check before running: {w}", "warn", "preparing")
    if errors:
        for e in errors:
            log(f"Check before running: {e}", "error", "preparing")
        _finish(conn, dep, project, "failed", error="The job plan cannot run as written (nothing was executed): " + errors[0])
        return
    log(f"Checked before running: {len(plan['steps'])} step(s), every script exists in the upload or is written by an "
        "earlier step.", "success", "preparing")
    resume_file = pdir / f"resume-{int(dep_id)}.json"
    if resume_file.is_file():
        try:
            req = json.loads(resume_file.read_text("utf-8"))
            n = restore_steps(work, run_dir(app_config, project["id"], int(req["from_deployment"])), plan, int(req["from_step"]))
            plan = dict(plan, start_step=n)
            log(f"Resumed from step {n}: steps 1-{n - 1} passed in deployment {int(req['from_deployment'])} with the same "
                "commands; their outputs and logs were reused.", "success", "preparing")
        except (JobError, OSError, ValueError, KeyError) as exc:
            log(f"Could not resume ({exc}); running every step.", "warn", "preparing")
        resume_file.unlink(missing_ok=True)
    (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (work / "runner.py").write_text(RUNNER, encoding="utf-8")
    copy_logs = _log_copier(work, log)
    run = _execute_on_runner if backend(app_config) == "runner" else _execute_local
    out = run(conn, app_config, dep, project, work, src, plan, log, beat, copy_logs)
    if out is None:
        return
    image, mem, cpus, started, tail = out
    progress = work / "logs" / "progress.json"
    if (work / "logs").is_dir():
        copy_logs(final=True)
    steps = json.loads(progress.read_text("utf-8")).get("steps", []) if progress.is_file() else []
    if tail and not steps:
        for line in tail.splitlines()[-30:]:
            log(line[:500], "error")
    files = manifest(work, plan)
    checks = evaluate_checks(work, plan, steps) if steps else []
    ran_all = len(steps) == len(plan["steps"]) and all(s["status"] == "passed" for s in steps)
    result = {"deployment": int(dep_id), "plan": plan, "analysis": analysis, "steps": steps, "checks": checks,
              "files": files, "image": image, "limits": {"memory": mem, "cpus": cpus, "network": "none"},
              "duration_ms": int((time.time() - started) * 1000), "generated_at": _now(),
              "passed": ran_all and all(c["passed"] for c in checks)}
    (work / "results.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    for s in steps:
        log(f"Step {s['n']} {s['name']}: {s['status']} (exit {s.get('exit')}, {s.get('duration_ms', 0) / 1000:.1f} s)"
            + (" - reused from the earlier run" if s.get("reused") else "")
            + (f" - ran {s['resolved']['to']} because {s['resolved']['from']} does not exist" if s.get("resolved") else "")
            + (f" - {s['error']}" if s.get("error") else ""),
            "success" if s["status"] == "passed" else "error", "results")
    for c in checks:
        log(f"Check {c['name']}: {'PASS' if c['passed'] else 'FAIL'} - {c['evidence']}",
            "success" if c["passed"] else "error", "results")
    log(f"{len(files)} generated file(s), {sum(f['bytes'] for f in files):,} bytes. Results: Project → Results.", stage="results")
    if result["passed"]:
        _finish(conn, dep, project, "ready")
    else:
        bad = next((s for s in steps if s["status"] != "passed"), None)
        why = (f"Step {bad['n']} ({bad['name']}) could not start: {bad['error']}" if bad and bad.get("error") else
               f"Step {bad['n']} ({bad['name']}) {bad['status']} with exit code {bad.get('exit')}" if bad else
               "The job stopped before all steps ran" if len(steps) < len(plan["steps"]) else
               "Acceptance check failed: " + next(c["name"] for c in checks if not c["passed"]))
        _finish(conn, dep, project, "failed", error=why + ". The output is in the log and in Project → Results.")


def backend(cfg) -> str | None:
    """Where Python jobs run: ``local`` (this machine's Docker, ``KOVA_LOCAL_DOCKER=1``), ``runner`` (the host's
    pipeline runner, when it is configured and allows the Python image) or None: job uploads are then refused."""
    if cfg.get("LOCAL_DOCKER"):
        return "local"
    from . import pipelines
    if pipelines.runner_available(cfg) and IMAGE in pipelines._cfg_images(cfg):
        return "runner"
    return None


def _log_copier(work, log):
    """Copies new lines of each step's stdout / stderr into the deployment log (a bounded number per step)."""
    shown = {}

    def copy_logs(final=False):
        for f in sorted((work / "logs").glob("*.out")) + sorted((work / "logs").glob("*.err")):
            n = shown.get(f.name, 0)
            lines = f.read_text("utf-8", "replace").splitlines()
            if final or len(lines) > n:
                for line in lines[n:n + LOG_LINES_PER_STEP]:
                    log(f"[step {f.stem}{' stderr' if f.suffix == '.err' else ''}] {line[:500]}",
                        "error" if f.suffix == ".err" else "info")
                shown[f.name] = max(n, min(len(lines), n + LOG_LINES_PER_STEP))
    return copy_logs


def _execute_local(conn, app_config, dep, project, work, src, plan, log, beat, copy_logs):
    """Run the job with this machine's Docker (the laptop setup). (image, memory, cpus, started, output tail), or
    None when the deployment was already finished as failed."""
    from .engine import Cancelled, _cancel_requested, _finish, _set
    dep_id = dep["id"]
    image = IMAGE
    if (src / "requirements.txt").is_file():
        image = f"codeskys-local/job-{project['slug']}:d{int(dep_id)}"
        _set(conn, dep_id, stage="installing")
        log("Installing requirements.txt into a job image (the only step with network access).", stage="installing")
        dockerfile = f"FROM {IMAGE}\nCOPY requirements.txt /tmp/requirements.txt\nRUN pip install --no-cache-dir -r /tmp/requirements.txt\n"
        (work / "Dockerfile.codeskys").write_text(dockerfile, encoding="utf-8")
        b = _run(["build", "-t", image, "-f", str(work / "Dockerfile.codeskys"), str(src)], timeout=1200)
        for line in (b.stdout + b.stderr).splitlines()[-60:]:
            log(line[:500], stage="installing")
        if b.returncode != 0:
            _finish(conn, dep, project, "failed", error="Installing requirements.txt failed; see the log.")
            return None
    elif not _run(["image", "inspect", IMAGE], timeout=30).returncode == 0:
        log(f"Pulling {IMAGE}.", stage="preparing")
        if _run(["pull", IMAGE], timeout=600).returncode != 0:
            _finish(conn, dep, project, "failed", error=f"The Python runtime image {IMAGE} is not available.")
            return None
    mem = project["limits_memory"] or "512M"
    cpus = str(project["limits_cpus"] or "1")
    name = f"codeskys-job-{int(dep_id)}"
    cmd = ["run", "--rm", "--name", name, "--network", "none", "--memory", mem, "--memory-swap", mem, "--cpus", cpus,
           "--pids-limit", "256", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
           "--tmpfs", "/tmp:rw,size=256m", "--user", "1000:1000", "-v", f"{work}:/job", "-w", "/job",
           "--label", f"codeskys.job={int(dep_id)}", image, "python", "/job/runner.py"]
    _set(conn, dep_id, stage="running")
    log(f"Running {len(plan['steps'])} step(s) in an isolated container: no network, {mem} memory, {cpus} CPU, "
        f"256 processes, read-only system, non-root user, {plan['total_timeout_s']} s limit.", stage="running")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([_docker(), *cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    started = time.time()
    try:
        while proc.poll() is None:
            if _cancel_requested(conn, dep_id):
                _run(["kill", name], timeout=30)
                raise Cancelled()
            if time.time() - started > plan["total_timeout_s"]:
                _run(["kill", name], timeout=30)
                log(f"Stopped: the job ran longer than {plan['total_timeout_s']} s.", "error")
                break
            if (work / "logs").is_dir():
                copy_logs()
            beat()
            time.sleep(1)
    finally:
        if proc.poll() is None:
            proc.kill()
    tail = (proc.stdout.read() if proc.stdout else "").strip()
    return image, mem, cpus, started, tail


def _extract_results(data: bytes, work: Path) -> int:
    """Unpack the runner's artifact archive into the work directory: regular files only, inside it, never the
    source or installed packages."""
    import io
    import tarfile
    root, n = work.resolve(), 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            name = m.name
            while name.startswith("./"):
                name = name[2:]
            rel = PurePosixPath(name)
            if not m.isfile() or rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.parts[0] in ("src", ".deps"):
                continue
            dest = (root / Path(*rel.parts)).resolve()
            if root not in dest.parents:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(m) as fh, open(dest, "wb") as out:
                shutil.copyfileobj(fh, out)
            n += 1
    return n


def _execute_on_runner(conn, app_config, dep, project, work, src, plan, log, beat, copy_logs):
    """Run the job on the host's pipeline runner (the VPS setup): the same script, image and limits as the local
    backend, in the runner's locked-down container. requirements.txt is installed first into the job's own
    workspace (the only call with network access); the steps then run without network, and the files they
    generate come back as the runner's artifacts. (image, memory, cpus, started, output tail) or None."""
    import base64
    import io
    import tarfile
    from concurrent.futures import ThreadPoolExecutor
    import requests
    from . import pipelines
    from .engine import Cancelled, _cancel_requested, _finish, _set
    from .localdocker import _mem_mb
    dep_id = dep["id"]
    key = f"j{int(project['id'])}-d{int(dep_id)}"
    mem_mb = max(128, min(4096, _mem_mb(project["limits_memory"] or "512M")))
    mem, cpus = f"{mem_mb}M", str(project["limits_cpus"] or "1")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for item in sorted(work.iterdir()):                  # the source, plan and script, and a resumed run's outputs
            if item.name != "results.json":
                tar.add(item, arcname=item.name, filter=lambda ti: None if ti.issym() or ti.islnk() else ti)
    common = {"run_key": key, "image": IMAGE, "env": {"CODESKYS_JOB_DIR": "/workspace", "PYTHONPATH": "/workspace/.deps"},
              "memory_mb": mem_mb, "cpus": float(cpus), "cache_key": f"p{int(project['id'])}", "mask": []}
    started = time.time()

    def call(part, body, timeout):
        # The runner answers when the container ends; meanwhile the worker keeps its lease and honours a cancel.
        job_key = f"{key}-{part}"
        with ThreadPoolExecutor(1) as pool:
            fut = pool.submit(pipelines._runner, app_config, "/run", {**common, "job_key": job_key, **body}, timeout + 60)
            while not fut.done():
                if _cancel_requested(conn, dep_id):
                    try:
                        pipelines._runner(app_config, "/cancel", {"job_key": job_key}, 30)
                    except requests.RequestException:
                        pass
                    fut.result()
                    raise Cancelled()
                beat()
                time.sleep(2)
            res = fut.result()
        if res is None:
            raise JobError("The job runner is busy with other jobs. Run the job again in a few minutes.")
        return res

    try:
        source = {"source_b64": base64.b64encode(buf.getvalue()).decode()}
        if (src / "requirements.txt").is_file():
            _set(conn, dep_id, stage="installing")
            log("Installing requirements.txt into the job's workspace (the only step with network access).", stage="installing")
            res = call("install", {**source, "network": True, "timeout": 900, "artifacts": [],
                                   "commands": ["pip install --no-cache-dir --disable-pip-version-check --target /workspace/.deps "
                                                "-r /workspace/src/requirements.txt"]}, 900)
            for line in (res.get("logs") or "").splitlines()[-60:]:
                log(line[:500], stage="installing")
            if res.get("status") != "success":
                _finish(conn, dep, project, "failed", error="Installing requirements.txt failed; see the log.")
                return None
            source = {}
        _set(conn, dep_id, stage="running")
        log(f"Running {len(plan['steps'])} step(s) on the job runner in an isolated container: no network, {mem} memory, "
            f"{cpus} CPU, read-only system, non-root user, {plan['total_timeout_s']} s limit.", stage="running")
        res = call("run", {**source, "network": False, "timeout": plan["total_timeout_s"], "artifacts": ["."],
                           "commands": ["python /workspace/runner.py || true", "rm -rf /workspace/.deps /workspace/src"]},
                   plan["total_timeout_s"])
    except requests.RequestException as exc:
        _finish(conn, dep, project, "failed", error=f"The job runner could not be reached ({exc.__class__.__name__}).")
        return None
    except JobError as exc:
        _finish(conn, dep, project, "failed", error=str(exc))
        return None
    finally:
        try:
            pipelines._runner(app_config, "/cleanup", {"run_key": key}, 60)
        except requests.RequestException:
            pass
    if res.get("status") == "timeout":
        log(f"Stopped: the job ran longer than {plan['total_timeout_s']} s.", "error")
    if res.get("artifacts_b64"):
        _extract_results(base64.b64decode(res["artifacts_b64"]), work)
    return f"{IMAGE} (job runner)", mem, cpus, started, (res.get("logs") or "").strip()


def remove_results(cfg, dep):
    shutil.rmtree(run_dir(cfg, dep["project_id"], dep["id"]), ignore_errors=True)


# ================================================================= API (signed-in, project visibility)

def _project_and_dep(dep_id):
    from .db import get_db
    from .projects import _load_project
    d = get_db().execute("SELECT * FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    if d is None:
        return None, None
    p = get_db().execute("SELECT slug FROM projects WHERE id = ?", (d["project_id"],)).fetchone()
    project = _load_project(p["slug"], "viewer") if p else None
    return (project, d) if project is not None else (None, None)


def _results(project, d):
    path = run_dir(current_app.config, project["id"], d["id"]) / "results.json"
    return json.loads(path.read_text("utf-8")) if path.is_file() else None


@bp.get("/deployments/<int:dep_id>/results")
def deployment_results(dep_id):
    from .auth import current_user
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    project, d = _project_and_dep(dep_id)
    if project is None:
        return jsonify(error="Not found."), 404
    res = _results(project, d)
    if res is None:
        return jsonify(error="This deployment has no results (yet).", status=d["status"]), 404
    return jsonify(res | {"status": d["status"], "error": d["error"]})


@bp.get("/deployments/<int:dep_id>/results/log/<int:step>/<stream>")
def step_log(dep_id, step, stream):
    from .auth import current_user
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    project, d = _project_and_dep(dep_id)
    if project is None or stream not in ("out", "err"):
        return jsonify(error="Not found."), 404
    p = run_dir(current_app.config, project["id"], d["id"]) / "logs" / f"{int(step)}.{stream}"
    text = p.read_text("utf-8", "replace") if p.is_file() else ""
    return jsonify(text=text[-200000:], truncated=len(text) > 200000, bytes=len(text))


@bp.get("/deployments/<int:dep_id>/results/file")
def result_file(dep_id):
    """Preview (default) or download (?download=1) one generated file. Private-looking files (answer keys,
    secrets) are previewed only with ?reveal=1 so they are not shown on screen by accident."""
    from .auth import current_user
    from .db import audit
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    project, d = _project_and_dep(dep_id)
    if project is None:
        return jsonify(error="Not found."), 404
    res = _results(project, d) or {}
    rel = str(request.args.get("path") or "")
    entry = next((f for f in res.get("files", []) if f["path"] == rel), None)
    if entry is None:
        return jsonify(error="No such generated file."), 404
    work = run_dir(current_app.config, project["id"], d["id"]).resolve()
    path = (work / rel).resolve()
    if not str(path).startswith(str(work) + os.sep) or not path.is_file():
        return jsonify(error="No such generated file."), 404
    if request.args.get("download") == "1":
        audit("job.file_downloaded", actor_id=current_user()["id"], target=rel[:200], project_id=project["id"])
        return send_file(path, as_attachment=True, download_name=PurePosixPath(rel).name)
    if entry["private"] and request.args.get("reveal") != "1":
        return jsonify(private=True, path=rel, bytes=entry["bytes"], sha256=entry["sha256"])
    raw = path.open("rb").read(PREVIEW_BYTES + 1)
    binary = b"\x00" in raw[:4096] or entry["kind"] in ("zip", "bin", "gz", "png", "jpg", "pdf")
    body = {"path": rel, "bytes": entry["bytes"], "sha256": entry["sha256"], "kind": entry["kind"], "binary": binary,
            "truncated": len(raw) > PREVIEW_BYTES}
    if binary:
        if entry["kind"] == "zip":
            import zipfile
            try:
                with zipfile.ZipFile(path) as zf:
                    infos = zf.infolist()
                    body["zip"] = {"entries": len(infos), "uncompressed": sum(i.file_size for i in infos),
                                   "sample": [{"name": i.filename, "bytes": i.file_size} for i in infos[:60]]}
            except zipfile.BadZipFile:
                body["zip"] = None
        return jsonify(body)
    text = raw[:PREVIEW_BYTES].decode("utf-8", "replace")
    if entry["kind"] == "csv":
        import csv
        import io
        rows = list(csv.reader(io.StringIO(text)))
        body["table"] = {"header": rows[0] if rows else [], "rows": rows[1:51]}
        with path.open("rb") as fh:
            body["rows_total"] = max(0, sum(1 for _ in fh) - 1)
    body["text"] = text
    return jsonify(body)


@bp.route("/projects/<slug>/job", methods=["GET"])
def job_overview(slug):
    from .auth import current_user
    from .db import get_db
    from .projects import _load_project
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    p = _load_project(slug, "viewer")
    if p is None:
        return jsonify(error="Project not found."), 404
    runs = [dict(r) for r in get_db().execute(
        "SELECT id, number, status, stage, error, created_at, finished_at, duration_ms FROM deployments "
        "WHERE project_id = ? AND provider = ? ORDER BY id DESC LIMIT 30", (p["id"], JOB))]
    latest = None
    for r in runs:
        path = run_dir(current_app.config, p["id"], r["id"]) / "results.json"
        r["has_results"] = path.is_file()
        if latest is None and r["has_results"]:
            latest = r["id"]
    return jsonify(plan=saved_plan(current_app.config, p["id"]), runs=runs, latest_results=latest,
                   sources=len(list(project_dir(current_app.config, p["id"]).glob("source-*.zip"))))


@bp.route("/projects/<slug>/job/plan", methods=["PUT"])
def put_plan(slug):
    from .auth import current_user
    from .db import audit
    from .projects import _load_project
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    p = _load_project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    try:
        plan = save_plan(current_app.config, p["id"], request.get_json(silent=True) or {}, current_user()["id"])
    except (JobError, ValueError, TypeError) as exc:
        return jsonify(error=str(exc)), 422
    audit("job.plan_saved", actor_id=current_user()["id"], target=slug, project_id=p["id"],
          detail=f"{len(plan['steps'])} steps, {len(plan['checks'])} checks")
    return jsonify(plan=plan)


@bp.route("/projects/<slug>/job/run", methods=["POST"])
def run_again(slug):
    """Run the job again on the newest uploaded source with the current plan."""
    from .auth import current_user
    from .db import get_db, utcnow
    from .engine import enqueue_deploy
    from .projects import _load_project
    if current_user() is None:
        return jsonify(error="Sign in first."), 401
    p = _load_project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    pdir = project_dir(current_app.config, p["id"])
    if not list(pdir.glob("source-*.zip")):
        return jsonify(error="Upload the project first."), 409
    db = get_db()
    if db.execute("SELECT 1 FROM deployments WHERE project_id = ? AND status IN ('queued','building')", (p["id"],)).fetchone():
        return jsonify(error="A run is already in progress."), 409
    # Optional {"from_step": n}: keep steps 1..n-1 of the newest run (they must have passed with the same commands).
    body = request.get_json(silent=True) or {}
    resume = None
    if body.get("from_step") not in (None, "", 1, "1"):
        try:
            from_step = int(body["from_step"])
        except (TypeError, ValueError):
            return jsonify(error="from_step must be a step number."), 422
        prev = db.execute("SELECT id FROM deployments WHERE project_id = ? AND provider = ? ORDER BY id DESC LIMIT 1",
                          (p["id"], JOB)).fetchone()
        prev_dir = run_dir(current_app.config, p["id"], prev["id"]) if prev else None
        if prev_dir is None or not (prev_dir / "results.json").is_file():
            return jsonify(error="There is no earlier run to continue from."), 409
        steps = json.loads((prev_dir / "results.json").read_text("utf-8")).get("steps", [])
        if from_step < 2 or any(s.get("status") != "passed" for s in steps if s["n"] < from_step) \
                or len([s for s in steps if s["n"] < from_step]) != from_step - 1:
            return jsonify(error=f"Steps 1 to {from_step - 1} must have passed in the last run to continue from step {from_step}."), 409
        resume = {"from_deployment": prev["id"], "from_step": from_step}
    number = db.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM deployments WHERE project_id = ?", (p["id"],)).fetchone()[0]
    cur = db.execute("INSERT INTO deployments (project_id, number, status, stage, target, branch, commit_sha, commit_message, "
                     "trigger, triggered_by, provider, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (p["id"], number, "queued", "queued", "production", "upload", "",
                      f"Run the job again from step {resume['from_step']}" if resume else "Run the job again with the current plan",
                      "rerun", current_user()["id"], JOB, utcnow()))
    db.commit()
    if resume:
        (pdir / f"resume-{cur.lastrowid}.json").write_text(json.dumps(resume), encoding="utf-8")
    enqueue_deploy(db, cur.lastrowid)
    return jsonify(deployment_id=cur.lastrowid), 201
