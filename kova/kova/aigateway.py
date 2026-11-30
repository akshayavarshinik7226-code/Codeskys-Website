"""Optional AI gateway: an OpenAI-compatible endpoint in front of configured model providers, and
AI assistance in the dashboard. **Off by default** (``KOVA_AI_GATEWAY=1`` turns it on) and useless until
an administrator adds a provider; nothing is sent anywhere before that.

* Providers (admin): OpenAI-compatible base URL (a local server such as Ollama or llama.cpp, or a
  hosted API the owner chose to pay for), encrypted API key, the models it serves, priority, price per
  1K tokens and a monthly budget. ``/models`` is called to check availability.
* Routing: the providers that serve the requested model (or all, for ``auto``) by priority; on an
  error, timeout or 5xx the next one is tried (fallback). Every call is metered (tokens, cost, latency).
* Limits: per-person monthly tokens by plan (``AI_TOKENS_<PLAN>``), per-key monthly tokens, max output
  tokens per request, 60 requests/minute per key, request timeout, global and per-provider monthly
  spending limits. Over a limit the request is refused with the reason (HTTP 402/429).
* ``POST /api/ai/v1/chat/completions`` and ``GET /api/ai/v1/models`` accept only project API keys
  (``csai_…``, created per project, shown once, stored hashed) — never a browser session — so they are
  exempt from CSRF. ``stream: true`` is proxied as server-sent events.
* Assistance (``POST /api/projects/<slug>/ai/assist``): failure explanation, build/start command and
  environment-variable suggestions, architecture, security findings, tests, code explanation and change
  suggestions. Prompts contain project settings, the analyser summary and **redacted** deployment logs.
  Source code is sent only as text the person pasted into that request. The rule-based diagnosis is
  always returned too, and is the whole answer when AI is off.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime, timezone

import requests
from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from .auth import current_user, login_required
from .db import audit, get_db, utcnow
from .ratelimit import rate_limit

bp = Blueprint("aigateway", __name__, url_prefix="/api")

PLAN_TOKENS = {"hobby": 50_000, "pro": 1_000_000, "team": 5_000_000, "premium": 5_000_000}
MAX_OUTPUT_TOKENS = 2048
TASKS = {
    "explain_failure": "Explain in plain language why this deployment failed and give the exact fix.",
    "build_commands": "Recommend install, build and start commands and the port for this project, with one line of reasoning each.",
    "env_vars": "List the environment variables this project most likely needs, what each is for, and safe example values.",
    "architecture": "Recommend a simple, low-cost architecture on Codeskys for this project (services, database, storage).",
    "dependencies": "Explain the dependency or package problem in these logs and how to fix it.",
    "security_finding": "Explain this security finding, its real risk and how to fix it.",
    "tests": "Write focused automated tests for the code or behaviour described.",
    "code_explain": "Explain what this code does, step by step, for a student.",
    "code_change": "Suggest a minimal code change for the request, as a unified diff.",
}


class AIError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def enabled(cfg) -> bool:
    return bool(cfg.get("AI_GATEWAY"))


def _box(cfg):
    from .crypto import Secrets
    return Secrets(cfg["ENCRYPTION_KEY"])


def _month():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def providers(db, model=None):
    rows = db.execute("SELECT * FROM ai_providers WHERE enabled = 1 ORDER BY priority, id").fetchall()
    if model and model != "auto":
        rows = [r for r in rows if model in [m.strip() for m in r["models"].split(",") if m.strip()]]
    return rows


def _spent(db, provider_id=None) -> float:
    q = "SELECT COALESCE(SUM(cost_micro), 0) FROM ai_usage WHERE substr(ts, 1, 7) = ?"
    args = [_month()]
    if provider_id:
        q += " AND provider_id = ?"
        args.append(provider_id)
    return db.execute(q, args).fetchone()[0] / 1e6


def tokens_used(db, *, user_id=None, key_id=None) -> int:
    col, val = ("key_id", key_id) if key_id else ("user_id", user_id)
    return db.execute(f"SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) FROM ai_usage WHERE {col} = ? "
                      "AND substr(ts, 1, 7) = ?", (val, _month())).fetchone()[0]


def user_limit(cfg, user) -> int:
    custom = (cfg.get("AI_TOKENS") or {}).get(user["plan"])
    return int(custom if custom is not None else PLAN_TOKENS.get(user["plan"], PLAN_TOKENS["hobby"]))


def _check_limits(db, cfg, user, key=None):
    if not enabled(cfg):
        raise AIError("The AI gateway is turned off on this server.", 409)
    if user["role"] != "admin" and tokens_used(db, user_id=user["id"]) >= user_limit(cfg, user):
        raise AIError("Your plan's AI tokens for this month are used up.", 402)
    if key is not None and key["monthly_tokens"] and tokens_used(db, key_id=key["id"]) >= key["monthly_tokens"]:
        raise AIError("This API key's monthly token limit is reached.", 402)
    budget = float(cfg.get("AI_MONTHLY_BUDGET_USD") or 0)
    if budget and _spent(db) >= budget:
        raise AIError("The platform's AI spending limit for this month is reached.", 402)


def _meter(db, user_id, project_id, key_id, provider_id, model, usage, latency_ms, status, estimated, price_in, price_out):
    pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    cost = int(round((pt * (price_in or 0) + ct * (price_out or 0)) / 1000 * 1e6))
    db.execute("INSERT INTO ai_usage (ts, user_id, project_id, key_id, provider_id, model, prompt_tokens, completion_tokens, "
               "cost_micro, latency_ms, status, estimated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (utcnow(), user_id, project_id, key_id, provider_id, model, pt, ct, cost, latency_ms, status, 1 if estimated else 0))
    db.commit()


def _post(cfg, prov, body, stream):
    key = _box(cfg).decrypt(prov["api_key_enc"]) if prov["api_key_enc"] else ""
    return requests.post(prov["base_url"].rstrip("/") + "/chat/completions", json=body, stream=stream,
                         timeout=int(cfg.get("AI_TIMEOUT", 60)),
                         headers={"Authorization": f"Bearer {key}"} if key else {})


def complete(db, cfg, user, messages, *, model="auto", max_tokens=1024, project_id=None, key=None, temperature=None):
    """Non-streaming completion with routing, fallback, limits and metering. Returns (response json, provider name)."""
    _check_limits(db, cfg, user, key)
    candidates = providers(db, model)
    if not candidates:
        raise AIError(f"No configured provider serves the model '{model}'.", 404)
    errors = []
    for prov in candidates:
        pbudget = prov["monthly_budget_usd"] or 0
        if pbudget and _spent(db, prov["id"]) >= pbudget:
            errors.append(f"{prov['name']}: monthly budget reached")
            continue
        use_model = model if model != "auto" else prov["models"].split(",")[0].strip()
        body = {"model": use_model, "messages": messages, "max_tokens": min(int(max_tokens or 1024), MAX_OUTPUT_TOKENS)}
        if temperature is not None:
            body["temperature"] = temperature
        started = time.monotonic()
        try:
            r = _post(cfg, prov, body, False)
            ms = int((time.monotonic() - started) * 1000)
            if r.status_code >= 500 or r.status_code == 429:
                errors.append(f"{prov['name']}: HTTP {r.status_code}")
                _meter(db, user["id"], project_id, key["id"] if key else None, prov["id"], use_model, {}, ms,
                       f"error {r.status_code}", False, 0, 0)
                continue
            data = r.json()
            if r.status_code >= 400:
                raise AIError(f"{prov['name']} refused the request: {str(data.get('error', data))[:200]}", 502)
            usage = data.get("usage") or {}
            estimated = not usage
            if estimated:
                text = "".join(c.get("message", {}).get("content") or "" for c in data.get("choices") or [])
                usage = {"prompt_tokens": sum(len(m.get("content") or "") for m in messages) // 4, "completion_tokens": len(text) // 4}
            _meter(db, user["id"], project_id, key["id"] if key else None, prov["id"], use_model, usage, ms, "ok", estimated,
                   prov["price_in_per_1k"], prov["price_out_per_1k"])
            return data, prov["name"]
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"{prov['name']}: {exc.__class__.__name__}")
    raise AIError("No AI provider answered (" + "; ".join(errors) + ").", 502)


def _stream(db_path, cfg, user, key, prov, body, messages, project_id):
    """Proxy one provider's server-sent events; meter at the end (usage chunk if sent, else an estimate)."""
    from .db import connect
    started, text, usage = time.monotonic(), [], {}
    r = _post(cfg, prov, body | {"stream": True, "stream_options": {"include_usage": True}}, True)
    try:
        for line in r.iter_lines():
            if not line:
                continue
            yield line + b"\n\n"
            if line.startswith(b"data: ") and line[6:].strip() != b"[DONE]":
                try:
                    chunk = json.loads(line[6:])
                except ValueError:
                    continue
                usage = chunk.get("usage") or usage
                for c in chunk.get("choices") or []:
                    text.append((c.get("delta") or {}).get("content") or "")
    finally:
        r.close()
        conn = connect(db_path)
        estimated = not usage
        if estimated:
            usage = {"prompt_tokens": sum(len(m.get("content") or "") for m in messages) // 4,
                     "completion_tokens": len("".join(text)) // 4}
        _meter(conn, user["id"], project_id, key["id"], prov["id"], body["model"], usage,
               int((time.monotonic() - started) * 1000), "ok", estimated, prov["price_in_per_1k"], prov["price_out_per_1k"])
        conn.close()


# ---------------------------------------------------------------- OpenAI-compatible endpoint (project keys)

def _key_auth():
    raw = request.headers.get("Authorization", "")
    token = raw[7:] if raw.startswith("Bearer ") else ""
    if not token.startswith("csai_"):
        return None, None
    db = get_db()
    key = db.execute("SELECT * FROM ai_keys WHERE key_hash = ? AND revoked_at IS NULL", (_hash(token),)).fetchone()
    if key is None:
        return None, None
    user = db.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (key["created_by"],)).fetchone()
    return (key, user) if user else (None, None)


def _oai_error(message, status):
    return jsonify(error={"message": message, "type": "codeskys_error"}), status


@bp.get("/ai/v1/models")
def oai_models():
    key, _ = _key_auth()
    if key is None:
        return _oai_error("Invalid or missing Codeskys AI key.", 401)
    if not enabled(current_app.config):
        return _oai_error("The AI gateway is turned off on this server.", 409)
    names = sorted({m.strip() for p in providers(get_db()) for m in p["models"].split(",") if m.strip()})
    return jsonify(object="list", data=[{"id": n, "object": "model", "owned_by": "codeskys"} for n in names])


@bp.post("/ai/v1/chat/completions")
def oai_chat():
    key, user = _key_auth()
    if key is None:
        return _oai_error("Invalid or missing Codeskys AI key.", 401)
    db, cfg = get_db(), current_app.config
    if rate_limit(db, f"ai-key:{key['id']}", 60, 60):
        return _oai_error("Too many requests for this key (60 per minute).", 429)
    body = request.get_json(silent=True) or {}
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or len(json.dumps(messages)) > 200_000:
        return _oai_error("messages must be a non-empty list (at most 200 KB).", 400)
    model = str(body.get("model") or "auto")
    try:
        if body.get("stream"):
            _check_limits(db, cfg, user, key)
            cands = providers(db, model)
            if not cands:
                raise AIError(f"No configured provider serves the model '{model}'.", 404)
            prov = cands[0]
            out = {"model": model if model != "auto" else prov["models"].split(",")[0].strip(), "messages": messages,
                   "max_tokens": min(int(body.get("max_tokens") or 1024), MAX_OUTPUT_TOKENS)}
            gen = _stream(cfg["DATABASE"], cfg, dict(user), dict(key), dict(prov), out, messages, key["project_id"])
            return Response(stream_with_context(gen), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})
        data, _ = complete(db, cfg, user, messages, model=model, max_tokens=body.get("max_tokens") or 1024,
                           project_id=key["project_id"], key=key, temperature=body.get("temperature"))
        return jsonify(data)
    except AIError as exc:
        return _oai_error(exc.message, exc.status)


# ---------------------------------------------------------------- project keys, usage, assistance

def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


@bp.get("/projects/<slug>/ai")
@login_required
def project_ai(slug):
    p = _project(slug)
    if p is None:
        return jsonify(error="Project not found."), 404
    db, cfg, user = get_db(), current_app.config, current_user()
    keys = db.execute("SELECT id, prefix, name, monthly_tokens, created_at, revoked_at FROM ai_keys WHERE project_id = ? "
                      "ORDER BY id DESC", (p["id"],)).fetchall()
    usage = db.execute("SELECT model, COUNT(*) n, SUM(prompt_tokens) pt, SUM(completion_tokens) ct, SUM(cost_micro) c "
                       "FROM ai_usage WHERE project_id = ? AND substr(ts, 1, 7) = ? GROUP BY model", (p["id"], _month())).fetchall()
    return jsonify(enabled=enabled(cfg), providers=len(providers(db)) if enabled(cfg) else 0,
                   models=sorted({m.strip() for pr in providers(db) for m in pr["models"].split(",") if m.strip()}),
                   keys=[dict(k) for k in keys], usage=[dict(u) for u in usage], tasks=list(TASKS),
                   my_tokens={"used": tokens_used(db, user_id=user["id"]), "limit": user_limit(cfg, user)},
                   endpoint=(cfg.get("PUBLIC_URL") or request.host_url.rstrip("/")) + "/api/ai/v1")


@bp.post("/projects/<slug>/ai/keys")
@login_required
def create_key(slug):
    p = _project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    d = request.get_json(silent=True) or {}
    raw = "csai_" + secrets.token_urlsafe(32)
    db = get_db()
    cur = db.execute("INSERT INTO ai_keys (project_id, name, prefix, key_hash, monthly_tokens, created_by, created_at) "
                     "VALUES (?,?,?,?,?,?,?)", (p["id"], str(d.get("name") or "key")[:60], raw[:12], _hash(raw),
                                                max(0, int(d.get("monthly_tokens") or 0)), current_user()["id"], utcnow()))
    db.commit()
    audit("ai.key_created", actor_id=current_user()["id"], target=raw[:12], project_id=p["id"])
    return jsonify(id=cur.lastrowid, key=raw), 201


@bp.delete("/projects/<slug>/ai/keys/<int:key_id>")
@login_required
def revoke_key(slug, key_id):
    p = _project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    cur = get_db().execute("UPDATE ai_keys SET revoked_at = ? WHERE id = ? AND project_id = ? AND revoked_at IS NULL",
                           (utcnow(), key_id, p["id"]))
    get_db().commit()
    return jsonify(ok=True) if cur.rowcount else (jsonify(error="Key not found."), 404)


def _context(db, p, deployment_id):
    from .projects import _safe_logs
    ctx = {k: p[k] for k in ("name", "framework", "source_type", "root_dir", "install_command", "build_command",
                             "start_command", "output_dir", "port", "node_version") if k in p.keys()}
    logs, rules, dep = "", [], None
    if deployment_id:
        dep = db.execute("SELECT * FROM deployments WHERE id = ? AND project_id = ?", (deployment_id, p["id"])).fetchone()
    if dep is None:
        dep = db.execute("SELECT * FROM deployments WHERE project_id = ? ORDER BY id DESC LIMIT 1", (p["id"],)).fetchone()
    if dep is not None:
        from .diagnose import diagnose
        from .security import for_student
        rows = _safe_logs(dep, p, 0, limit=4000)
        rules = diagnose(rows, dep["error"] or "")
        lines = [r["line"] if isinstance(r, dict) else r["line"] for r in rows][-150:]
        logs = for_student("\n".join(lines), fallback="(logs withheld)")
        ctx["deployment"] = {"number": dep["number"], "status": dep["status"], "error": for_student(dep["error"] or "", "")}
    return ctx, logs, rules


@bp.post("/projects/<slug>/ai/assist")
@login_required
def assist(slug):
    p = _project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    d = request.get_json(silent=True) or {}
    task = d.get("task")
    if task not in TASKS:
        return jsonify(error="task must be one of: " + ", ".join(TASKS)), 422
    db, cfg, user = get_db(), current_app.config, current_user()
    ctx, logs, rules = _context(db, p, d.get("deployment_id"))
    pasted = str(d.get("text") or "")[:20_000]                  # only what the person chose to send
    base = {"task": task, "rule_based": rules}
    if not enabled(cfg) or not providers(db):
        return jsonify(base | {"ai": None, "note": "AI assistance is not set up on this server; the rule-based "
                                                   "diagnosis is shown instead."})
    messages = [{"role": "system", "content": "You are Codeskys' deployment assistant. Be concrete and brief. "
                                              "Never invent commands that are not justified by the context."},
                {"role": "user", "content": f"{TASKS[task]}\n\nProject settings (JSON): {json.dumps(ctx)}\n\n"
                                            + (f"Recent deployment log (redacted):\n{logs}\n\n" if logs and task in (
                                                "explain_failure", "dependencies", "build_commands") else "")
                                            + (f"Rule-based findings: {json.dumps(rules)[:3000]}\n\n" if rules else "")
                                            + (f"Text from the user:\n{pasted}" if pasted else "")}]
    try:
        data, prov = complete(db, cfg, user, messages, model=str(d.get("model") or "auto"), max_tokens=900, project_id=p["id"])
    except AIError as exc:
        return jsonify(base | {"ai": None, "note": exc.message}), (200 if exc.status in (402, 404, 409, 502) else exc.status)
    answer = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    audit("ai.assist", actor_id=user["id"], target=task, project_id=p["id"], detail=prov)
    return jsonify(base | {"ai": {"provider": prov, "model": data.get("model"), "answer": answer}})


# ---------------------------------------------------------------- administration

def _admin():
    u = current_user()
    return u if u and u["role"] == "admin" else None


@bp.get("/admin/ai")
@login_required
def admin_ai():
    if _admin() is None:
        return jsonify(error="Administrators only."), 403
    db, cfg = get_db(), current_app.config
    rows = db.execute("SELECT * FROM ai_providers ORDER BY priority, id").fetchall()
    usage = db.execute("SELECT provider_id, COUNT(*) n, SUM(prompt_tokens + completion_tokens) tokens, SUM(cost_micro) c, "
                       "SUM(status != 'ok') errors FROM ai_usage WHERE substr(ts, 1, 7) = ? GROUP BY provider_id", (_month(),)).fetchall()
    return jsonify(enabled=enabled(cfg), monthly_budget_usd=float(cfg.get("AI_MONTHLY_BUDGET_USD") or 0), spent_usd=_spent(db),
                   providers=[{k: r[k] for k in r.keys() if k != "api_key_enc"} | {"has_key": bool(r["api_key_enc"])} for r in rows],
                   usage=[dict(u) for u in usage])


@bp.post("/admin/ai/providers")
@login_required
def add_provider():
    admin = _admin()
    if admin is None:
        return jsonify(error="Administrators only."), 403
    d = request.get_json(silent=True) or {}
    url = str(d.get("base_url") or "").strip().rstrip("/")
    if not url.startswith(("https://", "http://")) or len(url) > 300:
        return jsonify(error="base_url must be the provider's OpenAI-compatible URL, e.g. http://127.0.0.1:11434/v1"), 422
    models = ",".join(m.strip() for m in str(d.get("models") or "").split(",") if m.strip())
    if not models:
        return jsonify(error="List the models this provider serves."), 422
    db = get_db()
    key = str(d.get("api_key") or "")
    cur = db.execute("INSERT INTO ai_providers (name, base_url, api_key_enc, models, priority, enabled, price_in_per_1k, "
                     "price_out_per_1k, monthly_budget_usd, created_at) VALUES (?,?,?,?,?,1,?,?,?,?)",
                     (str(d.get("name") or url)[:60], url, _box(current_app.config).encrypt(key) if key else None, models,
                      int(d.get("priority") or 10), float(d.get("price_in_per_1k") or 0), float(d.get("price_out_per_1k") or 0),
                      float(d.get("monthly_budget_usd") or 0), utcnow()))
    db.commit()
    audit("ai.provider_added", actor_id=admin["id"], target=url)
    return jsonify(id=cur.lastrowid), 201


@bp.patch("/admin/ai/providers/<int:pid>")
@login_required
def update_provider(pid):
    if _admin() is None:
        return jsonify(error="Administrators only."), 403
    d, db = request.get_json(silent=True) or {}, get_db()
    for field, cast in (("enabled", lambda v: 1 if v else 0), ("priority", int), ("monthly_budget_usd", float)):
        if field in d:
            db.execute(f"UPDATE ai_providers SET {field} = ? WHERE id = ?", (cast(d[field]), pid))
    db.commit()
    return jsonify(ok=True)


@bp.delete("/admin/ai/providers/<int:pid>")
@login_required
def delete_provider(pid):
    if _admin() is None:
        return jsonify(error="Administrators only."), 403
    get_db().execute("DELETE FROM ai_providers WHERE id = ?", (pid,))
    get_db().commit()
    return jsonify(ok=True)


@bp.post("/admin/ai/providers/<int:pid>/check")
@login_required
def check_provider(pid):
    if _admin() is None:
        return jsonify(error="Administrators only."), 403
    prov = get_db().execute("SELECT * FROM ai_providers WHERE id = ?", (pid,)).fetchone()
    if prov is None:
        return jsonify(error="Provider not found."), 404
    key = _box(current_app.config).decrypt(prov["api_key_enc"]) if prov["api_key_enc"] else ""
    try:
        r = requests.get(prov["base_url"] + "/models", timeout=10, headers={"Authorization": f"Bearer {key}"} if key else {})
        served = [m.get("id") for m in (r.json().get("data") or [])] if r.status_code == 200 else []
        wanted = [m.strip() for m in prov["models"].split(",")]
        return jsonify(ok=r.status_code == 200, status=r.status_code, available=[m for m in wanted if m in served],
                       missing=[m for m in wanted if m not in served])
    except (requests.RequestException, ValueError) as exc:
        return jsonify(ok=False, error=exc.__class__.__name__)
