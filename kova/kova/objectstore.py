"""Managed S3-compatible object storage on a shared Garage server (https://garagehq.deuxfleurs.fr).

Each storage bucket of a project gets:

* its own bucket and its own access key, created through Garage's admin API (the admin token is
  never shown). The key is allowed read + write on that one bucket only, without "owner", so it
  cannot change the bucket's settings or reach any other bucket;
* a size and object-count quota enforced by Garage itself (writes beyond it are refused);
* the credentials written into the project's encrypted environment variables (S3_ENDPOINT,
  S3_BUCKET, S3_REGION, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY), the secret shown once;
* signed, time-limited URLs (AWS Signature V4, at most one hour) the owner can ask Codeskys for.

Off until the operator sets ``KOVA_STORAGE_ADMIN_URL`` and ``KOVA_STORAGE_ADMIN_TOKEN``.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import requests
from flask import Blueprint, current_app, jsonify, request

from .auth import current_user, login_required
from .crypto import Secrets
from .db import audit, get_db, utcnow
from .ratelimit import rate_limit
from .security import for_student

bp = Blueprint("objectstore", __name__, url_prefix="/api")

PLAN_BUCKETS = {"hobby": 1, "pro": 5, "team": 20, "premium": 20}
BUCKET = re.compile(r"^cs-[a-z0-9-]{3,58}[a-z0-9]$")
OBJECT_KEY = re.compile(r"^[^\x00-\x1f\x7f]{1,1024}$")
MAX_SIGN_SECONDS = 3600
ENV_NAMES = ("S3_ENDPOINT", "S3_BUCKET", "S3_REGION", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY")


class StorageError(ValueError):
    """Safe to show to the project owner."""


def settings(cfg) -> dict:
    return {"admin_url": (cfg.get("STORAGE_ADMIN_URL") or "").rstrip("/"),
            "admin_token": cfg.get("STORAGE_ADMIN_TOKEN") or "",
            "endpoint": (cfg.get("STORAGE_S3_ENDPOINT") or "").rstrip("/"),
            "public_endpoint": (cfg.get("STORAGE_S3_PUBLIC_ENDPOINT") or cfg.get("STORAGE_S3_ENDPOINT") or "").rstrip("/"),
            "region": cfg.get("STORAGE_REGION") or "garage",
            "quota_mb": int(cfg.get("STORAGE_QUOTA_MB", 1024)),
            "max_objects": int(cfg.get("STORAGE_MAX_OBJECTS", 100000))}


def available(cfg) -> tuple:
    s = settings(cfg)
    if not (s["admin_url"] and s["admin_token"] and s["endpoint"]):
        return False, "Object storage is not available on this server yet."
    return True, ""


# ---------------------------------------------------------------- Garage admin API (v1)

class GarageAdmin:
    def __init__(self, admin_url: str, token: str, timeout: float = 10):
        self.url, self.timeout = admin_url, timeout
        self.headers = {"Authorization": f"Bearer {token}"}

    def _call(self, method, path, **kw):
        r = requests.request(method, self.url + path, headers=self.headers, timeout=self.timeout,
                             allow_redirects=False, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"garage admin {method} {path.split('?')[0]}: HTTP {r.status_code}")
        return r.json() if r.content else {}

    def create(self, bucket: str, key_name: str, max_bytes: int, max_objects: int) -> dict:
        key = self._call("POST", "/v1/key", json={"name": key_name})
        try:
            b = self._call("POST", "/v1/bucket", json={"globalAlias": bucket})
            self._call("POST", "/v1/bucket/allow", json={
                "bucketId": b["id"], "accessKeyId": key["accessKeyId"],
                "permissions": {"read": True, "write": True, "owner": False}})
            self._call("PUT", f"/v1/bucket?id={b['id']}", json={"quotas": {"maxSize": max_bytes, "maxObjects": max_objects}})
        except Exception:
            self._call("DELETE", f"/v1/key?id={key['accessKeyId']}")
            raise
        return {"bucket_id": b["id"], "access_key_id": key["accessKeyId"], "secret": key["secretAccessKey"]}

    def usage(self, bucket_id: str) -> dict:
        b = self._call("GET", f"/v1/bucket?id={bucket_id}")
        return {"bytes": int(b.get("bytes") or 0), "objects": int(b.get("objects") or 0)}

    def new_key(self, bucket_id: str, key_name: str, old_key: str) -> dict:
        key = self._call("POST", "/v1/key", json={"name": key_name})
        self._call("POST", "/v1/bucket/allow", json={"bucketId": bucket_id, "accessKeyId": key["accessKeyId"],
                                                     "permissions": {"read": True, "write": True, "owner": False}})
        self._call("DELETE", f"/v1/key?id={old_key}")
        return {"access_key_id": key["accessKeyId"], "secret": key["secretAccessKey"]}

    def delete(self, bucket_id: str, key_id: str):
        self._call("DELETE", f"/v1/bucket?id={bucket_id}")
        self._call("DELETE", f"/v1/key?id={key_id}")


ADMIN = GarageAdmin


def admin(cfg):
    s = settings(cfg)
    return ADMIN(s["admin_url"], s["admin_token"])


# ---------------------------------------------------------------- AWS Signature V4 (query presign)

def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def presign(method: str, endpoint: str, region: str, access_key: str, secret: str, bucket: str, key: str = "",
            expires: int = 900, query: dict | None = None, now: datetime | None = None) -> str:
    """A path-style presigned URL (UNSIGNED-PAYLOAD), valid for ``expires`` seconds."""
    now = now or datetime.now(timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    parts = urlsplit(endpoint)
    host = parts.netloc
    path = (parts.path.rstrip("/") + ("/" + bucket if bucket else "")
            + ("/" + quote(key, safe="/~") if key else "")) or "/"
    scope = f"{day}/{region}/s3/aws4_request"
    params = dict(query or {})
    params.update({"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{access_key}/{scope}",
                   "X-Amz-Date": amz_date, "X-Amz-Expires": str(int(expires)), "X-Amz-SignedHeaders": "host"})
    canonical_query = "&".join(f"{quote(k, safe='-_.~')}={quote(str(v), safe='-_.~')}" for k, v in sorted(params.items()))
    canonical = "\n".join([method, path, canonical_query, f"host:{host}", "", "host", "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret).encode(), day), region), "s3"), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{parts.scheme}://{host}{path}?{canonical_query}&X-Amz-Signature={signature}"


# ---------------------------------------------------------------- operations

def _box(cfg):
    return cfg.get("_SECRETS") or Secrets(cfg["ENCRYPTION_KEY"])


def _set_env(db, cfg, project_id, values: dict):
    now = utcnow()
    for key, (value, is_secret) in values.items():
        cipher = _box(cfg).encrypt(value) if is_secret else None
        db.execute("INSERT INTO env_vars (project_id, key, value, value_cipher, is_secret, targets, created_at, updated_at) "
                   "VALUES (?,?,?,?,?,'production,preview',?,?) ON CONFLICT(project_id, key) DO UPDATE SET "
                   "value = excluded.value, value_cipher = excluded.value_cipher, is_secret = excluded.is_secret, "
                   "updated_at = excluded.updated_at",
                   (project_id, key, "" if is_secret else value, cipher, 1 if is_secret else 0, now, now))


def _server_error(exc) -> StorageError:
    current_app.logger.warning("objectstore: %s", exc)
    return StorageError("The storage server could not complete the request. Try again in a minute.")


def create(db, cfg, project, user) -> tuple:
    ok, reason = available(cfg)
    if not ok:
        raise StorageError(reason)
    owner = db.execute("SELECT plan, role FROM users WHERE id = ?", (project["owner_id"],)).fetchone()
    limit = PLAN_BUCKETS.get(owner["plan"], 1) if owner and owner["role"] != "admin" else 100
    count = db.execute("SELECT COUNT(*) FROM storage_buckets WHERE project_id = ? AND status = 'active'",
                       (project["id"],)).fetchone()[0]
    if count >= limit:
        raise StorageError(f"Your plan allows {limit} storage bucket(s) per project. Delete one or upgrade.")
    s = settings(cfg)
    slug = re.sub(r"[^a-z0-9-]", "-", project["slug"].lower())[:30].strip("-") or "app"
    name = f"cs-{slug}-{secrets.token_hex(3)}"
    assert BUCKET.fullmatch(name), name
    try:
        made = admin(cfg).create(name, f"cs-p{project['id']}-{secrets.token_hex(3)}", s["quota_mb"] * 1024 * 1024,
                                 s["max_objects"])
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    now = utcnow()
    cur = db.execute("INSERT INTO storage_buckets (project_id, bucket, bucket_id, access_key_id, secret_cipher, "
                     "quota_mb, max_objects, status, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (project["id"], name, made["bucket_id"], made["access_key_id"], _box(cfg).encrypt(made["secret"]),
                      s["quota_mb"], s["max_objects"], "active", user["id"], now, now))
    if count == 0:      # the first bucket fills the standard variables
        _set_env(db, cfg, project["id"], {"S3_ENDPOINT": (s["endpoint"], False), "S3_BUCKET": (name, False),
                                          "S3_REGION": (s["region"], False),
                                          "S3_ACCESS_KEY_ID": (made["access_key_id"], False),
                                          "S3_SECRET_ACCESS_KEY": (made["secret"], True)})
    db.commit()
    audit("storage.created", actor_id=user["id"], target=name, project_id=project["id"])
    row = db.execute("SELECT * FROM storage_buckets WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row, made["secret"]


def rotate(db, cfg, row, user) -> str:
    try:
        made = admin(cfg).new_key(row["bucket_id"], f"cs-p{row['project_id']}-{secrets.token_hex(3)}", row["access_key_id"])
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    db.execute("UPDATE storage_buckets SET access_key_id = ?, secret_cipher = ?, updated_at = ? WHERE id = ?",
               (made["access_key_id"], _box(cfg).encrypt(made["secret"]), utcnow(), row["id"]))
    cur = db.execute("SELECT value FROM env_vars WHERE project_id = ? AND key = 'S3_BUCKET'", (row["project_id"],)).fetchone()
    if cur is not None and cur["value"] == row["bucket"]:
        _set_env(db, cfg, row["project_id"], {"S3_ACCESS_KEY_ID": (made["access_key_id"], False),
                                              "S3_SECRET_ACCESS_KEY": (made["secret"], True)})
    db.commit()
    audit("storage.rotated", actor_id=user["id"], target=row["bucket"], project_id=row["project_id"])
    return made["access_key_id"], made["secret"]


def _signed(cfg, row, method, key="", query=None, expires=300, public=False):
    s = settings(cfg)
    return presign(method, s["public_endpoint"] if public else s["endpoint"], s["region"], row["access_key_id"],
                   _box(cfg).decrypt(row["secret_cipher"]), row["bucket"], key, expires, query)


def list_objects(cfg, row, prefix: str = "", limit: int = 100) -> list:
    """The bucket's objects, read with the bucket's OWN key (so Codeskys cannot list beyond it either)."""
    r = requests.get(_signed(cfg, row, "GET", query={"list-type": "2", "max-keys": str(limit), "prefix": prefix}),
                     timeout=10)
    if r.status_code != 200:
        raise StorageError(f"Listing failed (HTTP {r.status_code}).")
    items = re.findall(r"<Contents>(.*?)</Contents>", r.text, re.S)
    out = []
    for it in items:
        get = lambda tag: (re.search(rf"<{tag}>(.*?)</{tag}>", it, re.S) or [None, ""])[1]
        from html import unescape
        out.append({"key": unescape(get("Key")), "size": int(get("Size") or 0), "modified": get("LastModified")})
    return out


def empty(cfg, row, max_objects: int = 10000) -> int:
    n = 0
    while n < max_objects:
        objs = list_objects(cfg, row, limit=1000)
        if not objs:
            return n
        for o in objs:
            r = requests.delete(_signed(cfg, row, "DELETE", o["key"]), timeout=10)
            if r.status_code not in (200, 204):
                raise StorageError(f"Could not delete {o['key']} (HTTP {r.status_code}).")
            n += 1
    raise StorageError(f"The bucket holds more than {max_objects} objects; empty it with an S3 tool first.")


def remove(db, cfg, row, actor_id=None):
    try:
        empty(cfg, row)
        admin(cfg).delete(row["bucket_id"], row["access_key_id"])
    except StorageError:
        raise
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    db.execute("UPDATE storage_buckets SET status = 'deleted', secret_cipher = '', updated_at = ? WHERE id = ?",
               (utcnow(), row["id"]))
    cur = db.execute("SELECT value FROM env_vars WHERE project_id = ? AND key = 'S3_BUCKET'", (row["project_id"],)).fetchone()
    if cur is not None and cur["value"] == row["bucket"]:
        db.execute(f"DELETE FROM env_vars WHERE project_id = ? AND key IN ({','.join('?' * len(ENV_NAMES))})",
                   (row["project_id"], *ENV_NAMES))
    db.commit()
    audit("storage.deleted", actor_id=actor_id, target=row["bucket"], project_id=row["project_id"])


def remove_project(db, cfg, project_id: int) -> list:
    failed = []
    for row in db.execute("SELECT * FROM storage_buckets WHERE project_id = ? AND status = 'active'", (project_id,)).fetchall():
        try:
            remove(db, cfg, row)
        except StorageError:
            failed.append(row["bucket"])
    return failed


def measure(db, cfg, row) -> dict:
    try:
        u = admin(cfg).usage(row["bucket_id"])
    except Exception as exc:   # noqa: BLE001
        raise _server_error(exc) from None
    db.execute("UPDATE storage_buckets SET size_bytes = ?, objects = ?, size_checked_at = ?, updated_at = ? WHERE id = ?",
               (u["bytes"], u["objects"], utcnow(), utcnow(), row["id"]))
    db.commit()
    return dict(db.execute("SELECT * FROM storage_buckets WHERE id = ?", (row["id"],)).fetchone())


# ---------------------------------------------------------------- API

def err(message, code=400):
    return jsonify(error=message), code


def _public(row) -> dict:
    return {"id": row["id"], "bucket": row["bucket"], "access_key_id": row["access_key_id"],
            "quota_mb": row["quota_mb"], "max_objects": row["max_objects"], "size_bytes": row["size_bytes"],
            "objects": row["objects"], "size_checked_at": row["size_checked_at"], "created_at": row["created_at"]}


def _project(slug, need=None):
    from .projects import _load_project
    return _load_project(slug, need)


def _row(p, bucket_id):
    return get_db().execute("SELECT * FROM storage_buckets WHERE id = ? AND project_id = ? AND status = 'active'",
                            (bucket_id, p["id"])).fetchone() if p else None


def _say(exc):
    return str(exc) if current_user()["role"] == "admin" else for_student(str(exc))


@bp.get("/projects/<slug>/storage")
@login_required
def list_buckets(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    ok, reason = available(current_app.config)
    rows = get_db().execute("SELECT * FROM storage_buckets WHERE project_id = ? AND status = 'active' ORDER BY id",
                            (p["id"],)).fetchall()
    s = settings(current_app.config)
    return jsonify(buckets=[_public(r) for r in rows], available=ok, reason=reason,
                   endpoint=s["endpoint"] if ok else None, region=s["region"])


@bp.post("/projects/<slug>/storage")
@login_required
def create_bucket(slug):
    p = _project(slug)
    if p is None:
        return err("Project not found.", 404)
    user, db = current_user(), get_db()
    if rate_limit(db, f"storage:{user['id']}", 10, 3600):
        return err("Too many buckets created. Try again later.", 429)
    try:
        row, secret = create(db, current_app.config, p, user)
    except StorageError as exc:
        return err(_say(exc), 422)
    return jsonify(bucket=_public(row), secret_access_key=secret), 201


@bp.post("/projects/<slug>/storage/<int:bucket_id>/rotate")
@login_required
def rotate_bucket(slug, bucket_id):
    row = _row(_project(slug), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    try:
        key_id, secret = rotate(get_db(), current_app.config, row, current_user())
    except StorageError as exc:
        return err(_say(exc), 502)
    return jsonify(access_key_id=key_id, secret_access_key=secret)


@bp.post("/projects/<slug>/storage/<int:bucket_id>/usage")
@login_required
def bucket_usage(slug, bucket_id):
    row = _row(_project(slug), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    try:
        return jsonify(bucket=_public(measure(get_db(), current_app.config, row)))
    except StorageError as exc:
        return err(_say(exc), 502)


@bp.get("/projects/<slug>/storage/<int:bucket_id>/objects")
@login_required
def bucket_objects(slug, bucket_id):
    row = _row(_project(slug), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    try:
        return jsonify(objects=list_objects(current_app.config, row, (request.args.get("prefix") or "")[:512]))
    except StorageError as exc:
        return err(_say(exc), 502)


@bp.post("/projects/<slug>/storage/<int:bucket_id>/sign")
@login_required
def sign(slug, bucket_id):
    """A temporary URL to download (GET) or upload (PUT) one object, valid for up to an hour."""
    row = _row(_project(slug), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    body = request.get_json(silent=True) or {}
    key, method = str(body.get("key") or ""), str(body.get("method") or "GET").upper()
    if not OBJECT_KEY.fullmatch(key) or key.startswith("/"):
        return err("Give the object's key, e.g. uploads/photo.png.")
    if method not in ("GET", "PUT"):
        return err("method must be GET or PUT.")
    try:
        expires = max(1, min(int(body.get("expires") or 900), MAX_SIGN_SECONDS))
    except (TypeError, ValueError):
        return err("expires must be a number of seconds.")
    url = _signed(current_app.config, row, method, key, expires=expires, public=True)
    audit("storage.signed", actor_id=current_user()["id"], target=f"{row['bucket']}/{key}"[:200],
          project_id=row["project_id"], detail=method)
    return jsonify(url=url, method=method, expires_in=expires)


@bp.delete("/projects/<slug>/storage/<int:bucket_id>")
@login_required
def delete_bucket(slug, bucket_id):
    row = _row(_project(slug, "admin"), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    if (request.get_json(silent=True) or {}).get("confirm") != row["bucket"]:
        return err(f"Type the bucket name ({row['bucket']}) to confirm. Its files cannot be recovered.", 400)
    try:
        remove(get_db(), current_app.config, row, current_user()["id"])
    except StorageError as exc:
        return err(_say(exc), 502)
    return jsonify(ok=True)


# ---------------------------------------------------------------- lifecycle rules (S3 PutBucketLifecycleConfiguration)

def lifecycle_xml(expire_days, abort_days, prefix="") -> str:
    rule = f"<ID>codeskys</ID><Status>Enabled</Status><Filter><Prefix>{prefix}</Prefix></Filter>"
    if expire_days:
        rule += f"<Expiration><Days>{int(expire_days)}</Days></Expiration>"
    if abort_days:
        rule += f"<AbortIncompleteMultipartUpload><DaysAfterInitiation>{int(abort_days)}</DaysAfterInitiation></AbortIncompleteMultipartUpload>"
    return f'<?xml version="1.0" encoding="UTF-8"?><LifecycleConfiguration><Rule>{rule}</Rule></LifecycleConfiguration>'


def _lifecycle_call(cfg, row, method, body=b""):
    import base64
    url = _signed(cfg, row, method, query={"lifecycle": ""})
    headers = {"Content-MD5": base64.b64encode(hashlib.md5(body).digest()).decode()} if body else {}  # noqa: S324 - S3 requires MD5
    return requests.request(method, url, data=body or None, headers=headers, timeout=15)


@bp.get("/projects/<slug>/storage/<int:bucket_id>/lifecycle")
@login_required
def get_lifecycle(slug, bucket_id):
    row = _row(_project(slug), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    r = _lifecycle_call(current_app.config, row, "GET")
    if r.status_code == 404 or "<Rule>" not in r.text:
        return jsonify(rules=None)
    m = re.search(r"<Days>(\d+)</Days>", r.text)
    a = re.search(r"<DaysAfterInitiation>(\d+)</DaysAfterInitiation>", r.text)
    p = re.search(r"<Prefix>([^<]*)</Prefix>", r.text)
    return jsonify(rules={"expire_days": int(m.group(1)) if m else None, "abort_multipart_days": int(a.group(1)) if a else None,
                          "prefix": p.group(1) if p else ""}, status=r.status_code)


@bp.put("/projects/<slug>/storage/<int:bucket_id>/lifecycle")
@login_required
def set_lifecycle(slug, bucket_id):
    row = _row(_project(slug, "developer"), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    d = request.get_json(silent=True) or {}
    try:
        expire = int(d["expire_days"]) if d.get("expire_days") else None
        abort = int(d["abort_multipart_days"]) if d.get("abort_multipart_days") else None
    except (TypeError, ValueError):
        return err("Days must be whole numbers.")
    prefix = str(d.get("prefix") or "")
    if (expire is not None and not 1 <= expire <= 3650) or (abort is not None and not 1 <= abort <= 365) or not (expire or abort):
        return err("Give expire_days (1–3650) and/or abort_multipart_days (1–365).")
    if prefix and not OBJECT_KEY.fullmatch(prefix):
        return err("The prefix must look like an object key, e.g. tmp/.")
    r = _lifecycle_call(current_app.config, row, "PUT", lifecycle_xml(expire, abort, prefix).encode())
    if r.status_code != 200:
        return err(f"The storage server refused the rule (HTTP {r.status_code}).", 502)
    audit("storage.lifecycle_set", actor_id=current_user()["id"], target=row["bucket"], project_id=row["project_id"],
          detail=f"expire={expire} abort={abort} prefix={prefix}")
    return jsonify(ok=True)


@bp.delete("/projects/<slug>/storage/<int:bucket_id>/lifecycle")
@login_required
def delete_lifecycle(slug, bucket_id):
    row = _row(_project(slug, "developer"), bucket_id)
    if row is None:
        return err("Bucket not found.", 404)
    r = _lifecycle_call(current_app.config, row, "DELETE")
    return jsonify(ok=r.status_code in (200, 204)), (200 if r.status_code in (200, 204) else 502)
