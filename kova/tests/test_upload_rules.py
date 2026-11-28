"""Live uploaded sites honour their own _redirects / _headers (Netlify format) without weakening isolation."""
from .base import AppTestCase, STUDENT
from . import test_uploads as _uploads
from .test_uploads import make_zip

SITE = {
    "index.html": "<h1>home</h1>",
    "about.html": "<p>about</p>",
    "404.html": "<p>custom missing</p>",
    "assets/app.4f9a2c1b.js": "console.log(1)",
    "assets/plain.js": "console.log(2)",
    "_redirects": "/old /about 301\n/blog/:slug /posts/:slug 302\n/app/* /index.html 200\n"
                  "/gone /x 410\n/ext https://example.com/ 302\n",
    "_headers": "/*\n  X-Robots-Tag: noindex\n  Content-Security-Policy: default-src *\n"
                "/about\n  Cache-Control: public, max-age=60\n",
}


class UploadRules(AppTestCase):
    def setUp(self):
        super().setUp()
        self.login(STUDENT[0], STUDENT[2])

    drain, upload, deployment = (_uploads.UploadTests.drain, _uploads.UploadTests.upload,
                                 _uploads.UploadTests.deployment)

    def publish(self, files, slug="rules-site"):
        r = self.upload(make_zip(files), name="Rules Site", slug=slug)
        self.assertEqual(r.status_code, 201, r.get_json())
        self.drain()
        self.assertEqual(self.deployment(r.get_json()["deployment_id"])["status"], "ready")
        return slug

    def test_redirects_rewrites_and_gone(self):
        s = self.publish(SITE)
        r = self.client.get(f"/live/{s}/old")
        self.assertEqual((r.status_code, r.headers["Location"]), (301, f"/live/{s}/about"))
        r = self.client.get(f"/live/{s}/blog/hello")
        self.assertEqual((r.status_code, r.headers["Location"]), (302, f"/live/{s}/posts/hello"))
        r = self.client.get(f"/live/{s}/app/settings/profile")            # SPA route
        self.assertEqual((r.status_code, r.data), (200, b"<h1>home</h1>"))
        self.assertEqual(self.client.get(f"/live/{s}/gone").status_code, 410)
        self.assertEqual(self.client.get(f"/live/{s}/about").data, b"<p>about</p>")   # pretty URL
        r = self.client.get(f"/live/{s}/nope")
        self.assertEqual((r.status_code, r.data), (404, b"<p>custom missing</p>"))

    def test_rule_files_are_not_served(self):
        s = self.publish(SITE)
        for name in ("_redirects", "_headers"):
            self.assertEqual(self.client.get(f"/live/{s}/{name}").status_code, 404, name)

    def test_no_open_redirect_from_the_codeskys_origin(self):
        s = self.publish(SITE)
        r = self.client.get(f"/live/{s}/ext")
        self.assertNotEqual(r.status_code, 302)
        self.assertNotIn("example.com", r.headers.get("Location", ""))

    def test_external_redirect_allowed_on_the_sites_own_subdomain(self):
        s = self.publish(SITE)
        self.app.config["SITES_DOMAIN"] = "apps.example.test"
        r = self.client.get("/ext", headers={"Host": f"{s}.apps.example.test"})
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "https://example.com/"))

    def test_headers_apply_but_cannot_weaken_the_sandbox(self):
        s = self.publish(SITE)
        r = self.client.get(f"/live/{s}/")
        self.assertEqual(r.headers["X-Robots-Tag"], "noindex")
        csp = r.headers["Content-Security-Policy"]
        self.assertTrue(csp.startswith("sandbox"))
        self.assertNotIn("allow-same-origin", csp)
        self.assertNotIn("default-src *", csp)
        self.assertEqual(self.client.get(f"/live/{s}/about").headers["Cache-Control"], "public, max-age=60")

    def test_hashed_assets_are_immutable_and_others_revalidate(self):
        s = self.publish(SITE)
        self.assertIn("immutable", self.client.get(f"/live/{s}/assets/app.4f9a2c1b.js").headers["Cache-Control"])
        self.assertEqual(self.client.get(f"/live/{s}/assets/plain.js").headers["Cache-Control"], "no-cache")
        etag = self.client.get(f"/live/{s}/").headers["ETag"]
        self.assertEqual(self.client.get(f"/live/{s}/", headers={"If-None-Match": etag}).status_code, 304)

    def test_a_site_without_rule_files_behaves_as_before(self):
        s = self.publish({"index.html": "<h1>plain</h1>"})
        self.assertEqual(self.client.get(f"/live/{s}/missing").status_code, 404)
        self.assertEqual(self.client.get(f"/live/{s}/").headers["Cache-Control"], "no-cache")

    def test_rewrites_cannot_leave_the_site(self):
        s = self.publish({"index.html": "x", "_redirects": "/a /../../../etc/passwd 200\n/b ../x 200\n"})
        self.assertEqual(self.client.get(f"/live/{s}/a").status_code, 404)
        self.assertEqual(self.client.get(f"/live/{s}/b").status_code, 404)
