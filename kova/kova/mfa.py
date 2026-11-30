"""Two-step sign-in (TOTP, RFC 6238) with recovery codes, and server-side session records.

* **Sessions.** Every signed-in browser has a row in ``user_sessions``; its random id is kept in the
  signed session cookie (``session["sid"]``) and only its SHA-256 is stored. ``auth.current_user``
  refuses a cookie whose session was revoked, so "sign out other devices" and revocation from the
  account page take effect on the next request. Cookies from before this change get a row on their
  next request (nobody is signed out by the upgrade). Changing the password revokes the others.
* **TOTP.** Opt-in per account: set-up stores an encrypted secret, enabling needs a valid code, and
  returns ten single-use recovery codes once (stored hashed). With it on, a correct password only
  starts a pending sign-in (5 minutes, 5 attempts); the session is created after a valid code. A
  code's time step can be used once (replay refused). Turning it off needs the password and a code.
  An administrator can reset it for a person who lost their device (audited).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.parse import quote

from flask import Blueprint, current_app, g, jsonify, request, session

from .db import audit, get_db, utcnow

bp = Blueprint("mfa", __name__, url_prefix="/api")

STEP = 30
DIGITS = 6
WINDOW = 1                      # accept the previous and next step for clock drift
PENDING_SECONDS = 300
PENDING_ATTEMPTS = 5
RECOVERY_CODES = 10
SEEN_EVERY = 300                # update last_seen_at at most every 5 minutes


# ---------------------------------------------------------------- TOTP

def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS
    return f"{code:0{DIGITS}d}"


def match_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The time step ``code`` belongs to (within the drift window), or None."""
    code = str(code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == DIGITS):
        return None
    current = int((now if now is not None else time.time()) // STEP)
    for step in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(totp(secret, step), code):
            return step
    return None


def _crypto():
    from .crypto import secrets_for
    return secrets_for(current_app)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _norm_recovery(code: str) -> str:
    return str(code or "").strip().lower().replace("-", "").replace(" ", "")


def _new_recovery_codes():
    codes = [secrets.token_hex(5) for _ in range(RECOVERY_CODES)]
    return [c[:5] + "-" + c[5:] for c in codes], [_hash(c) for c in codes]


def mfa_row(db, user_id):
    return db.execute("SELECT * FROM user_mfa WHERE user_id = ?", (user_id,)).fetchone()


def is_enabled(db, user_id) -> bool:
    row = mfa_row(db, user_id)
    return bool(row and row["enabled_at"])


def verify(db, user_id, code) -> str | None:
    """Check a TOTP or recovery code for an enabled account. Returns "totp", "recovery" or None.
    Consumes the time step / the recovery code."""
    row = mfa_row(db, user_id)
    if not row or not row["enabled_at"]:
        return None
    step = match_step(_crypto().decrypt(row["secret_enc"]), code)
    if step is not None:
        cur = db.execute("UPDATE user_mfa SET last_step = ? WHERE user_id = ? AND (last_step IS NULL OR last_step < ?)",
                         (step, user_id, step))
        db.commit()
        return "totp" if cur.rowcount else None          # same or older step: a replayed code
    hashes = json.loads(row["recovery_hashes"] or "[]")
    h = _hash(_norm_recovery(code))
    if h in hashes:
        hashes.remove(h)
        db.execute("UPDATE user_mfa SET recovery_hashes = ? WHERE user_id = ?", (json.dumps(hashes), user_id))
        db.commit()
        return "recovery"
    return None


# ---------------------------------------------------------------- sessions

def start(db, user_id):
    """Record a new signed-in session for the current (just cleared) Flask session."""
    sid = secrets.token_urlsafe(32)
    db.execute("INSERT INTO user_sessions (id, user_id, created_at, last_seen_at, ip, user_agent) VALUES (?,?,?,?,?,?)",
               (_hash(sid), user_id, utcnow(), utcnow(), (request.remote_addr or "")[:64],
                (request.headers.get("User-Agent") or "")[:200]))
    db.commit()
    session["sid"] = sid


def check(db, uid) -> bool:
    """Is the cookie's session still valid? Creates a row for cookies from before session records."""
    sid = session.get("sid")
    if not sid:
        start(db, uid)
        return True
    row = db.execute("SELECT user_id, revoked_at, last_seen_at FROM user_sessions WHERE id = ?", (_hash(sid),)).fetchone()
    if row is None or row["revoked_at"] or row["user_id"] != uid:
        return False
    if row["last_seen_at"] < _ago(SEEN_EVERY):
        db.execute("UPDATE user_sessions SET last_seen_at = ?, ip = ? WHERE id = ?",
                   (utcnow(), (request.remote_addr or "")[:64], _hash(sid)))
        db.commit()
    return True


def _ago(seconds):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def end_current(db):
    sid = session.get("sid")
    if sid:
        db.execute("UPDATE user_sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (utcnow(), _hash(sid)))
        db.commit()


def revoke_others(db, user_id) -> int:
    sid = session.get("sid")
    cur = db.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL AND id != ?",
                     (utcnow(), user_id, _hash(sid) if sid else ""))
    db.commit()
    return cur.rowcount


def _user():
    from .auth import current_user
    return current_user()


def _login_required(fn):
    from .auth import login_required
    return login_required(fn)


@bp.get("/account/sessions")
@_login_required
def list_sessions():
    db, user = get_db(), _user()
    mine = _hash(session.get("sid") or "")
    rows = db.execute("SELECT id, created_at, last_seen_at, ip, user_agent FROM user_sessions WHERE user_id = ? "
                      "AND revoked_at IS NULL ORDER BY last_seen_at DESC LIMIT 50", (user["id"],)).fetchall()
    return jsonify(sessions=[{"id": r["id"][:16], "created_at": r["created_at"], "last_seen_at": r["last_seen_at"],
                              "ip": r["ip"], "user_agent": r["user_agent"], "current": r["id"] == mine} for r in rows])


@bp.delete("/account/sessions/<sid_prefix>")
@_login_required
def revoke_session(sid_prefix):
    db, user = get_db(), _user()
    if len(sid_prefix) != 16 or not all(c in "0123456789abcdef" for c in sid_prefix):
        return jsonify(error="Session not found."), 404
    cur = db.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND substr(id, 1, 16) = ? "
                     "AND revoked_at IS NULL", (utcnow(), user["id"], sid_prefix))
    db.commit()
    if not cur.rowcount:
        return jsonify(error="Session not found."), 404
    audit("session.revoked", actor_id=user["id"], ip=request.remote_addr)
    return jsonify(ok=True)


@bp.post("/account/sessions/revoke-others")
@_login_required
def revoke_other_sessions():
    db, user = get_db(), _user()
    n = revoke_others(db, user["id"])
    audit("session.revoked_others", actor_id=user["id"], ip=request.remote_addr, detail=str(n))
    return jsonify(ok=True, revoked=n)


# ---------------------------------------------------------------- MFA enrolment

@bp.get("/account/mfa")
@_login_required
def mfa_status():
    row = mfa_row(get_db(), _user()["id"])
    return jsonify(enabled=bool(row and row["enabled_at"]), enabled_at=row["enabled_at"] if row else None,
                   recovery_codes_left=len(json.loads(row["recovery_hashes"] or "[]")) if row and row["enabled_at"] else 0)


@bp.post("/account/mfa/setup")
@_login_required
def mfa_setup():
    db, user = get_db(), _user()
    if is_enabled(db, user["id"]):
        return jsonify(error="Two-step sign-in is already on. Turn it off first to use a new device."), 409
    secret = new_secret()
    db.execute("INSERT INTO user_mfa (user_id, secret_enc, created_at) VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
               "secret_enc = excluded.secret_enc, created_at = excluded.created_at, enabled_at = NULL, last_step = NULL, "
               "recovery_hashes = '[]'", (user["id"], _crypto().encrypt(secret), utcnow()))
    db.commit()
    issuer = current_app.config.get("PLATFORM_NAME", "Codeskys")
    uri = (f"otpauth://totp/{quote(issuer)}:{quote(user['email'])}?secret={secret}&issuer={quote(issuer)}"
           f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")
    return jsonify(secret=secret, otpauth_uri=uri)


@bp.post("/account/mfa/enable")
@_login_required
def mfa_enable():
    db, user = get_db(), _user()
    row = mfa_row(db, user["id"])
    if row is None or row["enabled_at"]:
        return jsonify(error="Start the set-up first."), 409
    step = match_step(_crypto().decrypt(row["secret_enc"]), (request.get_json(silent=True) or {}).get("code"))
    if step is None:
        return jsonify(error="That code is not correct. Check the time on your phone and try again."), 400
    codes, hashes = _new_recovery_codes()
    db.execute("UPDATE user_mfa SET enabled_at = ?, last_step = ?, recovery_hashes = ? WHERE user_id = ?",
               (utcnow(), step, json.dumps(hashes), user["id"]))
    db.commit()
    audit("mfa.enabled", actor_id=user["id"], ip=request.remote_addr)
    return jsonify(ok=True, recovery_codes=codes)


@bp.post("/account/mfa/disable")
@_login_required
def mfa_disable():
    from .security import verify_password
    db, user = get_db(), _user()
    d = request.get_json(silent=True) or {}
    if not verify_password(str(d.get("password", "")), user["password_hash"]):
        return jsonify(error="Your password is incorrect."), 400
    if not verify(db, user["id"], d.get("code")):
        return jsonify(error="That code is not correct."), 400
    db.execute("DELETE FROM user_mfa WHERE user_id = ?", (user["id"],))
    db.commit()
    audit("mfa.disabled", actor_id=user["id"], ip=request.remote_addr)
    return jsonify(ok=True)


@bp.post("/account/mfa/recovery-codes")
@_login_required
def mfa_new_codes():
    db, user = get_db(), _user()
    if not verify(db, user["id"], (request.get_json(silent=True) or {}).get("code")):
        return jsonify(error="That code is not correct."), 400
    codes, hashes = _new_recovery_codes()
    db.execute("UPDATE user_mfa SET recovery_hashes = ? WHERE user_id = ?", (json.dumps(hashes), user["id"]))
    db.commit()
    audit("mfa.recovery_regenerated", actor_id=user["id"], ip=request.remote_addr)
    return jsonify(recovery_codes=codes)


@bp.post("/admin/users/<int:user_id>/mfa/reset")
@_login_required
def admin_reset(user_id):
    admin = _user()
    if admin["role"] != "admin":
        return jsonify(error="Administrators only."), 403
    db = get_db()
    cur = db.execute("DELETE FROM user_mfa WHERE user_id = ?", (user_id,))
    db.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (utcnow(), user_id))
    db.commit()
    audit("mfa.reset_by_admin", actor_id=admin["id"], target=str(user_id), ip=request.remote_addr)
    return jsonify(ok=True, had_mfa=bool(cur.rowcount))


# ---------------------------------------------------------------- second sign-in step

def begin_pending(user_id):
    session.clear()
    g.pop("kova_user", None)
    session["mfa_pending"] = {"uid": user_id, "at": int(time.time()), "tries": 0}


@bp.post("/auth/login/mfa")
def login_second_step():
    from .auth import finish_login
    pending = session.get("mfa_pending")
    if not pending or time.time() - pending.get("at", 0) > PENDING_SECONDS:
        session.pop("mfa_pending", None)
        return jsonify(error="Your sign-in timed out. Enter your password again."), 401
    db = get_db()
    method = verify(db, pending["uid"], (request.get_json(silent=True) or {}).get("code"))
    if not method:
        pending["tries"] = pending.get("tries", 0) + 1
        if pending["tries"] >= PENDING_ATTEMPTS:
            session.pop("mfa_pending", None)
            audit("login.mfa_failed", actor_id=pending["uid"], ip=request.remote_addr, detail="too many codes")
            return jsonify(error="Too many wrong codes. Enter your password again."), 401
        session["mfa_pending"] = pending
        audit("login.mfa_failed", actor_id=pending["uid"], ip=request.remote_addr)
        return jsonify(error="That code is not correct."), 400
    user = db.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (pending["uid"],)).fetchone()
    if user is None:
        session.pop("mfa_pending", None)
        return jsonify(error="Your sign-in timed out. Enter your password again."), 401
    return finish_login(db, user, detail="mfa " + method)
