"""Secret redaction for build and runtime logs.

Applied when a log line is written (``engine._log``) and again when logs are
read or downloaded, so a value that slipped into an older line is still hidden.

Two layers:

* **Known values** — the project's own secret environment variables. Any line
  containing one has it replaced by ``[secret:KEY]``.
* **Patterns** — well-known credential formats (GitHub/GitLab/Slack/Stripe/AWS
  tokens, JWTs, private-key blocks, ``password=…``, credentials inside URLs and
  Codeskys API tokens).
"""
from __future__ import annotations

import re
import threading

PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
     "[redacted private key]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[redacted github token]"),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"), "[redacted gitlab token]"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"), "[redacted slack token]"),
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"), "[redacted api key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted aws key]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[redacted google key]"),
    (re.compile(r"\bkova_[A-Za-z0-9_-]{16,}\b"), "[redacted codeskys token]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[redacted jwt]"),
    (re.compile(r"(?i)\b(bearer|token|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [redacted]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^\s:/@]+):([^\s@/]+)@"), r"\1\2:[redacted]@"),
    (re.compile(r"(?i)\b((?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|client[_-]?secret)"
                r"\s*[=:]\s*)(['\"]?)[^\s'\",;]{4,}\2"), r"\1\2[redacted]\2"),
]
MIN_SECRET_LEN = 6

_cache: dict = {}
CONFIG: dict = {}          # the running app's config (set by create_app), for writers without one
_lock = threading.Lock()


def redact(line: str, secrets: dict | None = None) -> str:
    text = str(line or "").replace("\x00", "")
    marks = []
    for key, value in sorted((secrets or {}).items(), key=lambda kv: -len(kv[1])):
        if value and len(value) >= MIN_SECRET_LEN and value in text:
            text = text.replace(value, f"\x00{len(marks)}\x00")
            marks.append(key)
    for pattern, repl in PATTERNS:
        text = pattern.sub(repl, text)
    for i, key in enumerate(marks):        # placeholders survive the patterns untouched
        text = text.replace(f"\x00{i}\x00", f"[secret:{key}]")
    return text


def project_secrets(conn, app_config, project_id) -> dict:
    """{KEY: plaintext} for a project's secret env vars. Cached until any of them changes."""
    stamp = conn.execute("SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), '') AS u FROM env_vars "
                         "WHERE project_id = ? AND is_secret = 1", (project_id,)).fetchone()
    key = (app_config.get("DATABASE"), project_id, stamp["n"], stamp["u"])
    with _lock:
        if key in _cache:
            return _cache[key]
    out = {}
    if stamp["n"]:
        from .crypto import EncryptionError, Secrets
        try:
            box = app_config.get("_SECRETS") or Secrets(app_config["ENCRYPTION_KEY"])
        except (KeyError, ValueError):
            box = None
        for row in conn.execute("SELECT key, value, value_cipher FROM env_vars WHERE project_id = ? "
                                "AND is_secret = 1", (project_id,)).fetchall():
            value = row["value"] or ""
            if row["value_cipher"] and box is not None:
                try:
                    value = box.decrypt(row["value_cipher"])
                except EncryptionError:
                    value = ""
            if value:
                out[row["key"]] = value
    with _lock:
        if len(_cache) > 512:
            _cache.clear()
        _cache[key] = out
    return out


def configure(app_config):
    CONFIG.clear()
    CONFIG.update({k: app_config.get(k) for k in ("DATABASE", "ENCRYPTION_KEY", "_SECRETS")})


def redact_for_deployment(conn, app_config, dep_id, line: str) -> str:
    app_config = app_config or CONFIG
    row = conn.execute("SELECT project_id FROM deployments WHERE id = ?", (dep_id,)).fetchone()
    secrets = project_secrets(conn, app_config, row["project_id"]) if row else {}
    return redact(line, secrets)
