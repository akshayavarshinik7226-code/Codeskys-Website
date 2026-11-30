"""Compression and image optimisation for live uploaded sites (served by ``uploads.serve_site``).

* **Compression.** Text responses (HTML, CSS, JS, JSON, SVG, XML, WASM, …) of at least 1 KB are sent
  Brotli- or gzip-encoded when the browser asks for it. Each encoded file is made once and cached on
  disk per deployment, so a new deployment starts with a fresh cache. ``Vary: Accept-Encoding`` is set.
  Brotli is used when the ``brotli`` package is installed, gzip always.
* **Images.** ``/_codeskys/image?url=/photo.jpg&w=640&q=75&fm=auto`` resizes a JPEG/PNG/WebP/GIF/AVIF
  file of the same site (never another origin) and converts it to AVIF or WebP when the browser
  accepts them (``fm=auto``), or to the format asked for. Widths snap to a fixed ladder and quality
  to steps of 5, so the cache cannot be flooded with variants; sources over 20 MB or 40 megapixels are
  refused; generating new variants is rate limited per project. Results are cached per deployment.
* **Cache invalidation.** A deployment's cache is dropped when it stops being current
  (``purge``) and the owner can purge it from the dashboard.

This is a cache on this server only. It is not a CDN: there are no edge locations.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import mimetypes
import shutil
from pathlib import Path

from flask import current_app, request, send_file

try:
    import brotli
except ImportError:                    # optional
    brotli = None

COMPRESSIBLE = ("text/", "application/javascript", "application/json", "application/xml", "image/svg+xml",
                "application/wasm", "application/manifest+json", "application/xhtml+xml", "font/ttf", "font/otf")
MIN_BYTES = 1024
MAX_COMPRESS_BYTES = 20 * 1024 * 1024
WIDTHS = (16, 32, 48, 64, 96, 128, 256, 384, 640, 750, 828, 1080, 1200, 1920, 2048, 3840)
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
MAX_SOURCE_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
NEW_VARIANTS_PER_MINUTE = 60
FORMATS = {"webp": ("WEBP", "image/webp"), "avif": ("AVIF", "image/avif"), "jpeg": ("JPEG", "image/jpeg"),
           "png": ("PNG", "image/png")}


def cache_root(cfg) -> Path:
    return Path(cfg.get("SITE_CACHE_DIR") or Path(current_app.instance_path) / "site-cache")


def _dep_cache(cfg, dep_id) -> Path:
    return cache_root(cfg) / str(int(dep_id))


def sweep(conn, cfg) -> int:
    """Drop the caches of deployments that are no longer any project's current one."""
    root = Path(cfg.get("SITE_CACHE_DIR") or "")
    if not cfg.get("SITE_CACHE_DIR") or not root.is_dir():
        return 0
    live = {r[0] for r in conn.execute("SELECT current_deployment_id FROM projects WHERE current_deployment_id IS NOT NULL")}
    n = 0
    for d in root.iterdir():
        if d.is_dir() and d.name.isdigit() and int(d.name) not in live:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


def purge(cfg, dep_id) -> int:
    d = _dep_cache(cfg, dep_id)
    if not d.is_dir():
        return 0
    n = sum(1 for _ in d.rglob("*") if _.is_file())
    shutil.rmtree(d, ignore_errors=True)
    return n


def _write_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _accepts(header: str, token: str) -> bool:
    for part in (header or "").lower().split(","):
        name, _, params = part.strip().partition(";")
        if name.strip() == token:
            return "q=0" not in params.replace(" ", "") or "q=0." in params.replace(" ", "")
    return False


# ---------------------------------------------------------------- compression

def compressed(cfg, dep_id, root: Path, rel: str):
    """A cached encoded copy of ``root/rel`` for this request, as ``(path, encoding)``, or None."""
    if request.headers.get("Range"):
        return None
    mime = mimetypes.guess_type(rel)[0] or ""
    if not mime.startswith(COMPRESSIBLE):
        return None
    src = root / rel
    try:
        st = src.stat()
    except OSError:
        return None
    if not MIN_BYTES <= st.st_size <= MAX_COMPRESS_BYTES:
        return None
    accept = request.headers.get("Accept-Encoding", "")
    encoding = "br" if brotli is not None and _accepts(accept, "br") else "gzip" if _accepts(accept, "gzip") else None
    if encoding is None:
        return None
    key = hashlib.sha256(f"{rel}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:32]
    out = _dep_cache(cfg, dep_id) / "enc" / f"{key}.{encoding}"
    if not out.is_file():
        data = src.read_bytes()
        packed = brotli.compress(data, quality=9) if encoding == "br" else gzip.compress(data, 9, mtime=0)
        if len(packed) >= len(data):
            return None
        _write_atomic(out, packed)
    return out, encoding, mime


def send_compressed(found):
    path, encoding, mime = found
    resp = send_file(path, mimetype=mime, conditional=True, max_age=0)
    resp.headers["Content-Encoding"] = encoding
    resp.headers["Vary"] = "Accept-Encoding"
    return resp


# ---------------------------------------------------------------- images

class ImageError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _snap_width(w) -> int | None:
    if w in (None, ""):
        return None
    try:
        w = int(w)
    except (TypeError, ValueError):
        raise ImageError("w must be a number") from None
    if w < 1:
        raise ImageError("w must be positive")
    return next((x for x in WIDTHS if x >= w), WIDTHS[-1])


def _quality(q) -> int:
    try:
        q = int(q or 75)
    except (TypeError, ValueError):
        raise ImageError("q must be a number") from None
    return max(30, min(95, round(q / 5) * 5))


def _format(fm, src_suffix, accept) -> str:
    fm = (fm or "auto").lower()
    if fm == "auto":
        from PIL import features
        if "image/avif" in accept and features.check("avif"):
            return "avif"
        if "image/webp" in accept:
            return "webp"
        return "png" if src_suffix in (".png", ".gif") else "jpeg"
    if fm == "jpg":
        fm = "jpeg"
    if fm not in FORMATS:
        raise ImageError("fm must be auto, avif, webp, jpeg or png")
    return fm


def render_image(src: Path, width, quality, fmt) -> bytes:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(src) as im:
            if im.width * im.height > MAX_PIXELS:
                raise ImageError("image is too large", 413)
            im = ImageOps.exif_transpose(im)
            if width and width < im.width:
                im = im.resize((width, max(1, round(im.height * width / im.width))), Image.Resampling.LANCZOS)
            pil_fmt, _ = FORMATS[fmt]
            if pil_fmt == "JPEG" and im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            elif im.mode == "P":
                im = im.convert("RGBA")
            buf = io.BytesIO()
            opts = {"quality": quality}
            if pil_fmt == "PNG":
                opts = {"optimize": True}
            elif pil_fmt == "JPEG":
                opts.update(optimize=True, progressive=True)
            im.save(buf, pil_fmt, **opts)
            return buf.getvalue()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageError("image is too large", 413) from None
    except (OSError, ValueError, SyntaxError) as exc:
        if isinstance(exc, ImageError):
            raise
        raise ImageError("not a readable image", 415) from None


def image(cfg, db, project, dep, root: Path, resolve):
    """Serve ``/_codeskys/image``. ``resolve(path)`` maps a site path to a file relative to ``root``."""
    from .ratelimit import rate_limit
    url = request.args.get("url", "")
    if not url.startswith("/") or url.startswith("//") or "\\" in url or "\x00" in url:
        raise ImageError("url must be a path on this site, such as /images/photo.jpg")
    rel, _ = resolve(url.split("?", 1)[0])
    if rel is None:
        raise ImageError("image not found", 404)
    src = root / rel
    if src.suffix.lower() not in IMAGE_TYPES:
        raise ImageError("only JPEG, PNG, WebP, GIF and AVIF images can be optimised", 415)
    st = src.stat()
    if st.st_size > MAX_SOURCE_BYTES:
        raise ImageError("image is too large", 413)
    width, quality = _snap_width(request.args.get("w")), _quality(request.args.get("q"))
    fmt = _format(request.args.get("fm"), src.suffix.lower(), request.headers.get("Accept", ""))
    key = hashlib.sha256(f"{rel}|{st.st_size}|{st.st_mtime_ns}|{width}|{quality}|{fmt}".encode()).hexdigest()[:32]
    out = _dep_cache(cfg, dep["id"]) / "img" / f"{key}.{fmt}"
    if not out.is_file():
        if rate_limit(db, f"siteimg:{project['id']}", NEW_VARIANTS_PER_MINUTE, 60):
            raise ImageError("too many new image sizes requested; try again in a minute", 429)
        _write_atomic(out, render_image(src, width, quality, fmt))
    resp = send_file(out, mimetype=FORMATS[fmt][1], conditional=True, max_age=0)
    if (request.args.get("fm") or "auto").lower() == "auto":
        resp.headers["Vary"] = "Accept"
    return resp


# ---------------------------------------------------------------- API

from flask import Blueprint, jsonify                      # noqa: E402

bp = Blueprint("siteperf", __name__, url_prefix="/api")


@bp.post("/projects/<slug>/cache/purge")
def purge_endpoint(slug):
    from .auth import current_user
    from .db import audit
    from .projects import _load_project
    if current_user() is None:
        return jsonify(error="Sign in to continue."), 401
    p = _load_project(slug, "developer")
    if p is None:
        return jsonify(error="Project not found."), 404
    n = purge(current_app.config, p["current_deployment_id"]) if p["current_deployment_id"] else 0
    audit("site.cache_purged", actor_id=current_user()["id"], target=p["slug"], detail=str(n), project_id=p["id"])
    return jsonify(ok=True, files=n)
