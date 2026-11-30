"""Live sites: Brotli/gzip compression with a per-deployment cache, image resizing and AVIF/WebP conversion."""
import gzip
import io
import zipfile
from pathlib import Path

import brotli
from PIL import Image

from kova.db import connect

from . import test_uploads as _uploads
from .base import STUDENT, AppTestCase

JS = "function hello(){return 'codeskys';}\n" * 200


def png_bytes(w=1600, h=900):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    buf.seek(0)
    return buf


class SitePerformance(AppTestCase):
    drain, upload, deployment = (_uploads.UploadTests.drain, _uploads.UploadTests.upload,
                                 _uploads.UploadTests.deployment)

    def setUp(self):
        super().setUp()
        self.login(STUDENT[0], STUDENT[2])
        r = self.upload(make_zip({"index.html": "<h1>hi</h1>" * 300, "app.js": JS, "tiny.css": "a{}",
                                  "img/photo.png": png_bytes()}), name="Perf", slug="perf")
        self.assertEqual(r.status_code, 201, r.get_json())
        self.drain()
        self.dep = self.deployment(r.get_json()["deployment_id"])
        self.assertEqual(self.dep["status"], "ready")

    def get(self, path, **headers):
        return self.client.get("/live/perf/" + path, headers=headers)

    def test_brotli_gzip_and_identity(self):
        r = self.get("app.js", **{"Accept-Encoding": "gzip, deflate, br"})
        self.assertEqual((r.status_code, r.headers["Content-Encoding"]), (200, "br"))
        self.assertIn("Accept-Encoding", r.headers["Vary"])
        self.assertEqual(brotli.decompress(r.data).decode(), JS)
        self.assertIn("Content-Security-Policy", r.headers)                  # site security headers still applied
        r = self.get("app.js", **{"Accept-Encoding": "gzip"})
        self.assertEqual(r.headers["Content-Encoding"], "gzip")
        self.assertEqual(gzip.decompress(r.data).decode(), JS)
        r = self.get("app.js", **{"Accept-Encoding": "gzip;q=0, identity"})
        self.assertNotIn("Content-Encoding", r.headers)
        self.assertEqual(r.data.decode(), JS)
        self.assertNotIn("Content-Encoding", self.get("tiny.css", **{"Accept-Encoding": "br"}).headers)   # under 1 KB
        self.assertNotIn("Content-Encoding", self.get("img/photo.png", **{"Accept-Encoding": "br"}).headers)
        self.assertNotIn("Content-Encoding", self.get("app.js", **{"Accept-Encoding": "br", "Range": "bytes=0-9"}).headers)

    def test_conditional_requests_on_the_encoded_copy(self):
        r = self.get("app.js", **{"Accept-Encoding": "br"})
        r2 = self.get("app.js", **{"Accept-Encoding": "br", "If-None-Match": r.headers["ETag"]})
        self.assertEqual(r2.status_code, 304)

    def test_images_resize_and_convert(self):
        r = self.get("_codeskys/image?url=/img/photo.png&w=600&fm=auto", Accept="image/avif,image/webp,*/*")
        self.assertEqual((r.status_code, r.mimetype), (200, "image/avif"))
        im = Image.open(io.BytesIO(r.data))
        self.assertEqual((im.format, im.width), ("AVIF", 640))                # 600 snaps up to the 640 step
        self.assertIn("Accept", r.headers["Vary"].split(", "))
        r = self.get("_codeskys/image?url=/img/photo.png&w=256", Accept="image/webp,*/*")
        self.assertEqual(Image.open(io.BytesIO(r.data)).format, "WEBP")
        r = self.get("_codeskys/image?url=/img/photo.png&w=128&fm=jpeg&q=63")
        im = Image.open(io.BytesIO(r.data))
        self.assertEqual((im.format, im.size), ("JPEG", (128, 72)))
        self.assertLess(len(self.get("_codeskys/image?url=/img/photo.png&w=640&fm=webp").data), len(png_bytes()))
        r = self.get("_codeskys/image?url=/img/photo.png&w=9000&fm=png")         # never upscaled
        self.assertEqual(Image.open(io.BytesIO(r.data)).width, 1600)

    def test_image_requests_are_confined_to_the_site(self):
        for q, status in (("url=https://example.com/a.png", 400), ("url=//evil.test/a.png", 400),
                          ("url=/../../secret_key", 404), ("url=/index.html", 415), ("url=/missing.png", 404),
                          ("url=/img/photo.png&w=abc", 400), ("url=/img/photo.png&fm=bmp", 400)):
            self.assertEqual(self.get("_codeskys/image?" + q).status_code, status, q)

    def test_decompression_bomb_is_refused(self):
        from kova import siteperf
        tmp = Path(self.tmp) / "bomb.png"
        Image.new("1", (9000, 9000)).save(tmp, "PNG")                      # 81 MP, small file
        with self.assertRaises(siteperf.ImageError) as cm:
            siteperf.render_image(tmp, 640, 75, "webp")
        self.assertEqual(cm.exception.status, 413)

    def test_cache_is_per_deployment_purged_and_swept(self):
        from kova import siteperf
        self.get("app.js", **{"Accept-Encoding": "br"})
        self.get("_codeskys/image?url=/img/photo.png&w=64&fm=webp")
        cache = Path(self.app.config["SITE_CACHE_DIR"]) / str(self.dep["id"])
        self.assertEqual(len([p for p in cache.rglob("*") if p.is_file()]), 2)
        other = self.app.test_client()
        r = other.post("/api/projects/perf/cache/purge", headers={"X-CSRF-Token": self.csrf(other)})
        self.assertEqual(r.status_code, 401)
        r = self.post("/api/projects/perf/cache/purge")
        self.assertEqual(r.get_json()["files"], 2)
        self.assertFalse(cache.exists())
        self.get("app.js", **{"Accept-Encoding": "br"})
        conn = connect(self.app.config["DATABASE"])
        conn.execute("UPDATE projects SET current_deployment_id = NULL")
        conn.commit()
        self.assertEqual(siteperf.sweep(conn, self.app.config), 1)
        conn.close()
        self.assertFalse(cache.exists())
