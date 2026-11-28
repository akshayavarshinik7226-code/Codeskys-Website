"""ZIP upload security, static artifact publishing, serving rules, rollback and retention."""
import gzip
import io
import os
import stat
import tempfile
import unittest
import zipfile

from kova import archive, statichost

from .base import STUDENT
from .test_platform import PlatformCase


def make_zip(files: dict, symlink=None, prefix="") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(prefix + name, data)
        if symlink:
            info = zipfile.ZipInfo(prefix + symlink[0])
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, symlink[1])
    return buf.getvalue()


class ArchiveSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)

    def write(self, data: bytes) -> str:
        path = os.path.join(self.tmp, f"a{len(os.listdir(self.tmp))}.zip")
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def raw_zip(self, names):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for n in names:
                zf.writestr(zipfile.ZipInfo(n), b"x")
        return buf.getvalue()

    def test_traversal_absolute_and_drive_paths_refused(self):
        for bad in ("../evil.txt", "a/../../evil.txt", "/etc/passwd", "C:/win.ini", "a\\..\\..\\x"):
            with self.subTest(bad=bad), self.assertRaises(archive.ArchiveError):
                archive.inspect(self.write(self.raw_zip(["index.html", bad])))

    def test_symlinks_refused(self):
        with self.assertRaises(archive.ArchiveError) as cm:
            archive.inspect(self.write(make_zip({"index.html": "x"}, symlink=("link", "/etc/passwd"))))
        self.assertIn("symbolic link", str(cm.exception))

    def test_zip_bomb_and_size_limits(self):
        bomb = make_zip({"index.html": "x", "big.txt": b"0" * (5 * 1024 * 1024)})
        with self.assertRaises(archive.ArchiveError) as cm:
            archive.inspect(self.write(bomb))
        self.assertIn("ZIP bomb", str(cm.exception))
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(make_zip({f"f{i}": "x" for i in range(30)})), archive.Limits(max_entries=10))
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(make_zip({"a": os.urandom(2000)})), archive.Limits(max_file_bytes=1000))
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(make_zip({"a": os.urandom(800), "b": os.urandom(800)})),
                            archive.Limits(max_total_bytes=1000))

    def test_lying_headers_are_caught_while_writing(self):
        data = bytearray(make_zip({"index.html": os.urandom(4000)}))
        path = self.write(bytes(data))
        dest = os.path.join(self.tmp, "out")
        with self.assertRaises(archive.ArchiveError):
            archive.extract(path, dest, archive.Limits(max_file_bytes=3000))
        self.assertFalse(os.path.exists(dest))

    def test_duplicates_encrypted_corrupt_and_empty(self):
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(self.raw_zip(["Index.html", "index.html"])))
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(self.raw_zip(["a", "a/b"])))
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(b"PK\x03\x04 not really a zip"))
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(self.raw_zip(["dir/"])))
        enc = bytearray(make_zip({"index.html": "x"}))
        # Set the "encrypted" general-purpose flag in both the local and central headers.
        for sig in (b"PK\x03\x04", b"PK\x01\x02"):
            i = enc.find(sig)
            off = i + (6 if sig == b"PK\x03\x04" else 8)
            enc[off] |= 0x1
        with self.assertRaises(archive.ArchiveError):
            archive.inspect(self.write(bytes(enc)))

    def test_extract_strips_single_top_folder(self):
        path = self.write(make_zip({"index.html": "x", "css/a.css": "y"}, prefix="site-main/"))
        dest = os.path.join(self.tmp, "out")
        self.assertEqual(sorted(archive.extract(path, dest)), ["css/a.css", "index.html"])
        self.assertTrue(os.path.isfile(os.path.join(dest, "css", "a.css")))


class Rules(unittest.TestCase):
    def test_redirects_parse_and_match(self):
        rules = statichost.parse_redirects(
            "# comment\n/old /new 301\n/blog/:year/:slug /posts/:year-:slug 302\n/app/* /app/index.html 200\n"
            "/ext https://example.com 302\n/bad javascript:alert(1)\n/proxy https://x.com 200\n/force /f 200!\n")
        self.assertEqual(len(rules), 5)
        _, dst = statichost.match_rule(rules, "/blog/2024/hello")
        self.assertEqual(dst, "/posts/2024-hello")
        rule, dst = statichost.match_rule(rules, "/app/deep/route")
        self.assertEqual((rule["status"], dst), (200, "/app/index.html"))
        self.assertEqual(statichost.match_rule(rules, "/nothing"), (None, None))

    def test_headers_parse_and_block_dangerous(self):
        rules = statichost.parse_headers("/*\n  X-Robots-Tag: noindex\n  Set-Cookie: a=b\n"
                                         "  Content-Security-Policy: none\n/assets/*\n  Cache-Control: max-age=60\n")
        self.assertEqual(statichost.headers_for(rules, "/assets/a.js"),
                         {"X-Robots-Tag": "noindex", "Cache-Control": "max-age=60"})
        self.assertNotIn("Set-Cookie", statichost.headers_for(rules, "/"))


class ArtifactHosting(PlatformCase):
    """The V2 artifact engine (kova.statichost): publish, rules, caching, retention.

    Creating and re-uploading projects belongs to the live kova.uploads flow (tests/test_uploads.py,
    tests/test_upload_builds.py), so these tests publish an artifact deployment directly. The engine
    serves only deployments that carry an ``artifact_digest``; live uploads are never routed here.
    """
    SITE = {"index.html": "<h1>v1</h1>" + "x" * 2000, "about.html": "<p>about</p>",
            "assets/app.4f9a2c1b.js": "console.log(1);" * 200, "_redirects": "/old /about 301\n/spa/* /index.html 200\n",
            "_headers": "/*\n  X-Robots-Tag: noindex\n", "404.html": "<p>missing</p>"}

    def _project(self, slug="my-site"):
        import secrets as _s
        from kova.db import utcnow
        conn = self.app_conn()
        row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
        if row:
            return row
        owner = conn.execute("SELECT id FROM users WHERE email = ?", (STUDENT[0],)).fetchone()["id"]
        now = utcnow()
        conn.execute("INSERT INTO projects (owner_id, name, slug, repo_url, repo_full_name, branch, framework, "
                     "hook_token, created_at, updated_at, git_provider, source_type, provider, ttl_hours) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (owner, "My Site", slug, f"upload://{slug}", "", "upload", "static", _s.token_urlsafe(16),
                      now, now, "upload", "upload", "static", 24))
        conn.commit()
        return conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()

    def publish_site(self, files, slug="my-site", **kw):
        """Store the ZIP under its digest and run the artifact engine for a new deployment."""
        import hashlib
        from kova.db import utcnow
        data = make_zip(files, **kw)
        digest = hashlib.sha256(data).hexdigest()
        cfg = self.app.config
        os.makedirs(cfg["UPLOAD_DIR"], exist_ok=True)
        with open(statichost.upload_path(cfg, digest), "wb") as fh:
            fh.write(data)
        project = self._project(slug)
        conn = self.app_conn()
        number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM deployments WHERE project_id = ?",
                              (project["id"],)).fetchone()[0]
        cur = conn.execute("INSERT INTO deployments (project_id, number, status, target, branch, commit_sha, "
                           "commit_message, trigger, provider, created_at, artifact_digest) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (project["id"], number, "building", "production", "upload", digest[:40], "ZIP upload",
                            "upload", "static", utcnow(), digest))
        conn.commit()
        dep = conn.execute("SELECT * FROM deployments WHERE id = ?", (cur.lastrowid,)).fetchone()
        statichost.run_static(conn, cfg, dep, project, lambda: None)
        return conn.execute("SELECT * FROM deployments WHERE id = ?", (cur.lastrowid,)).fetchone()

    def test_publishes_and_serves_with_rules(self):
        self.as_student()
        d = self.publish_site(self.SITE)
        self.assertEqual(d["status"], "ready", d["error"])
        page = self.client.get("/sites/my-site/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"<h1>v1</h1>", page.data)
        csp = page.headers["Content-Security-Policy"]
        self.assertTrue(csp.startswith("sandbox"))
        self.assertNotIn("allow-same-origin", csp)
        self.assertEqual(page.headers["X-Robots-Tag"], "noindex")
        self.assertIn("must-revalidate", page.headers["Cache-Control"])
        etag = page.headers["ETag"]
        self.assertEqual(self.client.get("/sites/my-site/", headers={"If-None-Match": etag}).status_code, 304)
        asset = self.client.get("/sites/my-site/assets/app.4f9a2c1b.js", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(asset.headers["Content-Encoding"], "gzip")
        self.assertIn("immutable", asset.headers["Cache-Control"])
        self.assertEqual(gzip.decompress(asset.data), self.SITE["assets/app.4f9a2c1b.js"].encode())
        self.assertEqual(self.client.get("/sites/my-site/about").data, b"<p>about</p>")       # pretty URL
        moved = self.client.get("/sites/my-site/old")
        self.assertEqual((moved.status_code, moved.headers["Location"]), (301, "/sites/my-site/about"))
        self.assertIn(b"<h1>v1", self.client.get("/sites/my-site/spa/x/y").data)            # 200 rewrite
        missing = self.client.get("/sites/my-site/nope")
        self.assertEqual((missing.status_code, missing.data), (404, b"<p>missing</p>"))
        self.assertEqual(self.client.get("/sites/my-site/_redirects").status_code, 404)   # rules are not served
        self.assertIn(self.client.get("/sites/my-site/../../t.db").status_code, (400, 404))
        self.assertEqual(self.client.head("/sites/my-site/").status_code, 200)

    def test_spa_fallback_without_404_page(self):
        self.as_student()
        self.assertEqual(self.publish_site({"index.html": "<div id=root>"})["status"], "ready")
        self.assertEqual(self.client.get("/sites/my-site/dashboard/settings").status_code, 200)
        self.assertEqual(self.client.get("/sites/my-site/missing.png").status_code, 404)

    def test_build_output_folder_is_found_and_source_zip_explained(self):
        self.as_student()
        self.assertEqual(self.publish_site({"dist/index.html": "<h1>built</h1>", "README.md": "x"})["status"], "ready")
        self.assertIn(b"built", self.client.get("/sites/my-site/").data)
        d = self.publish_site({"package.json": '{"dependencies":{"react":"18","vite":"5"},"scripts":{"build":"vite build"}}',
                               "src/main.jsx": ""}, slug="src")
        self.assertEqual(d["status"], "failed")
        self.assertIn("needs a build step", d["error"])

    def test_unsafe_zip_fails_without_publishing(self):
        self.as_student()
        d = self.publish_site({"index.html": "x"}, symlink=("evil", "/etc/passwd"))
        self.assertEqual(d["status"], "failed")
        self.assertIn("symbolic link", d["error"])
        self.assertFalse(os.path.isdir(statichost.artifact_dir(self.app.config, d["project_id"], d["id"])))

    def test_versions_and_retention(self):
        self.as_student()
        self.app.config["ARTIFACT_RETENTION"] = 2
        ids = [self.publish_site({"index.html": f"v{n}"})["id"] for n in (1, 2, 3)]
        self.assertEqual(self.client.get("/sites/my-site/").data, b"v3")
        cfg, pid = self.app.config, self._project()["id"]
        self.assertFalse(os.path.isdir(statichost.artifact_dir(cfg, pid, ids[0])))        # beyond retention
        self.assertTrue(os.path.isdir(statichost.artifact_dir(cfg, pid, ids[1])))
        # The live product republishes only the latest deployment; older ones are history.
        r = self.call("post", f"/api/deployments/{ids[1]}/promote")
        self.assertEqual(r.status_code, 409)
        self.assertIn("latest deployment", r.get_json()["error"])

    def test_delete_removes_artifacts(self):
        self.as_student()
        d = self.publish_site({"index.html": "x"})
        base = os.path.join(self.app.config["ARTIFACT_DIR"], str(d["project_id"]))
        self.assertTrue(os.path.isdir(base))
        r = self.call("delete", "/api/projects/my-site", {"confirm": "my-site"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(os.path.isdir(base))

    def test_inspect_endpoint(self):
        self.as_student()
        token = self.csrf()
        r = self.client.post("/api/upload/inspect", data={"file": (io.BytesIO(make_zip({"build/index.html": "x", "README.md": ""})),
                                                                   "s.zip")},
                             headers={"X-CSRF-Token": token}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["upload"]["publish_dir"], "build")
        self.assertEqual(os.listdir(self.app.config["UPLOAD_DIR"]), [])       # nothing kept
        # The inspector's scratch folder is not the live uploads folder.
        self.assertNotEqual(os.path.abspath(self.app.config["UPLOAD_DIR"]),
                            os.path.abspath(os.path.join(self.app.config["INSTANCE_DIR"], "uploads")))

    def test_separate_static_domain_serves_without_sandbox(self):
        self.as_student()
        self.publish_site({"index.html": "<b>hi</b>"})
        self.app.config["STATIC_SITES_DOMAIN"] = "codeskys.site"
        r = self.client.get("/", headers={"Host": "my-site.codeskys.site"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, b"<b>hi</b>")
        self.assertNotIn("Content-Security-Policy", r.headers)
        self.assertEqual(self.client.get("/", headers={"Host": "nobody.codeskys.site"}).status_code, 404)

    def test_expiry_stops_serving(self):
        from kova import jobs
        self.as_student()
        d = self.publish_site({"index.html": "x"})
        conn = self.app_conn()
        conn.execute("UPDATE deployments SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (d["id"],))
        conn.commit()
        jobs.sweep(conn, self.app.config)
        self.work()
        self.work()
        self.assertEqual(self.client.get("/sites/my-site/").status_code, 404)

    def test_live_uploads_are_never_routed_to_the_artifact_engine(self):
        """A live static deployment (no artifact_digest) at /sites/<slug>/ keeps its old behaviour."""
        from unittest import mock
        self.as_student()
        d = self.publish_site({"index.html": "x"})
        conn = self.app_conn()
        conn.execute("UPDATE deployments SET artifact_digest = '' WHERE id = ?", (d["id"],))
        conn.commit()
        with mock.patch.object(statichost, "serve", side_effect=AssertionError("routed to statichost")):
            self.assertNotEqual(self.client.get("/sites/my-site/").status_code, 500)


class DomainSquatting(PlatformCase):
    def test_system_subdomains_cannot_be_claimed_and_slugs_avoid_taken_hosts(self):
        self.upgrade_student()
        self.as_student()
        self.create(deploy=False)
        for host in ("future.codeskys.com", "codeskys.com", "a.b.codeskys.com"):
            r = self.call("post", "/api/projects/web-app/domains", {"hostname": host})
            self.assertEqual(r.status_code, 422, host)
        # Even a hostname that predates the check cannot break project creation.
        conn = self.app_conn()
        conn.execute("INSERT INTO domains (project_id, hostname, status, verify_token, created_at) "
                     "VALUES (1, 'future.codeskys.com', 'pending', 'x', '2026-01-01')")
        conn.commit()
        r = self.create(name="future", deploy=False)
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual(r.get_json()["project"]["slug"], "future-2")
