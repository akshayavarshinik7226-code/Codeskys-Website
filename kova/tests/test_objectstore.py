"""Managed object storage: SigV4 signing, API, authorization, and real Garage isolation.

Real-server tests run when a Garage test server is given (skipped otherwise):
  KOVA_TEST_GARAGE_ADMIN=http://127.0.0.1:53903  KOVA_TEST_GARAGE_TOKEN=...  KOVA_TEST_GARAGE_S3=http://127.0.0.1:53900
"""
import os
import time
import unittest
from datetime import datetime, timezone

import requests

from kova import objectstore

from .test_platform import PlatformCase


class Signing(unittest.TestCase):
    def test_aws_published_presign_example(self):
        """AWS SigV4 documentation, "Example: presigned URL" (GET /test.txt, 86400 s)."""
        url = objectstore.presign("GET", "https://examplebucket.s3.amazonaws.com", "us-east-1", "AKIAIOSFODNN7EXAMPLE",
                                  "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "", "test.txt", 86400,
                                  now=datetime(2013, 5, 24, tzinfo=timezone.utc))
        self.assertTrue(url.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"))


class FakeGarage:
    def __init__(self, *a):
        self.calls, self.fail = [], set()

    def _do(self, op, *args):
        if op in self.fail:
            raise RuntimeError("garage admin DELETE /v1/bucket: HTTP 500 at 10.0.0.7")
        self.calls.append((op,) + args)

    def create(self, bucket, key_name, max_bytes, max_objects):
        self._do("create", bucket, max_bytes, max_objects)
        return {"bucket_id": "b-" + bucket, "access_key_id": "GK" + bucket[-6:], "secret": "s3cr3t-" + bucket[-6:]}

    def usage(self, bucket_id):
        return {"bytes": 2048, "objects": 3}

    def new_key(self, bucket_id, key_name, old_key):
        self._do("new_key", bucket_id, old_key)
        return {"access_key_id": "GKnew", "secret": "s3cr3t-new"}

    def delete(self, bucket_id, key_id):
        self._do("delete", bucket_id, key_id)


class StorageApi(PlatformCase):
    def setUp(self):
        super().setUp()
        self.garage = FakeGarage()
        orig = objectstore.ADMIN
        objectstore.ADMIN = lambda *a: self.garage
        self.addCleanup(setattr, objectstore, "ADMIN", orig)
        orig_empty = objectstore.empty
        objectstore.empty = lambda cfg, row, max_objects=10000: 0
        self.addCleanup(setattr, objectstore, "empty", orig_empty)
        self.app.config.update(STORAGE_ADMIN_URL="http://garage.internal:3903", STORAGE_ADMIN_TOKEN="admintok",
                               STORAGE_S3_ENDPOINT="http://codeskys-s3:3900",
                               STORAGE_S3_PUBLIC_ENDPOINT="https://s3.codeskys.example", STORAGE_QUOTA_MB=10)

    def env(self):
        return {e["key"]: e for e in self.client.get("/api/projects/web-app/env").get_json()["env"]}

    def test_unconfigured_is_unavailable(self):
        self.app.config["STORAGE_ADMIN_URL"] = ""
        self.as_student()
        self.create(deploy=False)
        self.assertFalse(self.client.get("/api/projects/web-app/storage").get_json()["available"])
        r = self.call("post", "/api/projects/web-app/storage")
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.garage.calls, [])

    def test_create_sets_the_s3_variables_and_shows_the_secret_once(self):
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/storage")
        self.assertEqual(r.status_code, 201, r.get_json())
        b, secret = r.get_json()["bucket"], r.get_json()["secret_access_key"]
        self.assertTrue(b["bucket"].startswith("cs-web-app-"))
        self.assertEqual(self.garage.calls[0][2:], (10 * 1024 * 1024, 100000))       # quota passed to Garage
        env = self.env()
        self.assertEqual(env["S3_BUCKET"]["value"], b["bucket"])
        self.assertEqual(env["S3_ENDPOINT"]["value"], "http://codeskys-s3:3900")
        self.assertTrue(env["S3_SECRET_ACCESS_KEY"]["is_secret"])
        self.assertIsNone(env["S3_SECRET_ACCESS_KEY"]["value"])
        self.assertNotIn(secret, str(self.client.get("/api/projects/web-app/storage").get_json()))
        self.assertNotIn("admintok", str(r.get_json()))

    def test_plan_limit(self):
        self.as_student()
        self.create(deploy=False)
        self.call("post", "/api/projects/web-app/storage")
        r = self.call("post", "/api/projects/web-app/storage")
        self.assertEqual(r.status_code, 422)
        self.assertIn("plan allows 1", r.get_json()["error"])

    def test_sign_validates_and_uses_the_public_endpoint(self):
        self.as_student()
        self.create(deploy=False)
        b = self.call("post", "/api/projects/web-app/storage").get_json()["bucket"]
        r = self.call("post", f"/api/projects/web-app/storage/{b['id']}/sign", {"key": "a/b c.png", "method": "PUT",
                                                                               "expires": 99999})
        body = r.get_json()
        self.assertEqual(body["expires_in"], 3600)                                   # capped at one hour
        self.assertTrue(body["url"].startswith(f"https://s3.codeskys.example/{b['bucket']}/a/b%20c.png?"))
        for bad in ({"key": ""}, {"key": "/abs"}, {"key": "x", "method": "DELETE"}, {"key": "x\n"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.call("post", f"/api/projects/web-app/storage/{b['id']}/sign", bad).status_code, 400)

    def test_other_students_cannot_reach_the_bucket(self):
        from kova.db import connect
        from kova.users import create_user
        self.as_student()
        self.create(deploy=False)
        b = self.call("post", "/api/projects/web-app/storage").get_json()["bucket"]
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        tok = {"X-CSRF-Token": self.csrf(eve)}
        self.assertEqual(eve.get("/api/projects/web-app/storage").status_code, 404)
        for path in ("sign", "rotate", "usage"):
            self.assertEqual(eve.post(f"/api/projects/web-app/storage/{b['id']}/{path}", json={"key": "x"},
                                      headers=tok).status_code, 404, path)
        self.assertEqual(eve.get(f"/api/projects/web-app/storage/{b['id']}/objects").status_code, 404)

    def test_rotate_delete_and_project_delete(self):
        self.as_student()
        self.create(deploy=False)
        b = self.call("post", "/api/projects/web-app/storage").get_json()["bucket"]
        r = self.call("post", f"/api/projects/web-app/storage/{b['id']}/rotate").get_json()
        self.assertEqual(r["access_key_id"], "GKnew")
        self.assertEqual(self.env()["S3_ACCESS_KEY_ID"]["value"], "GKnew")
        self.assertEqual(self.call("delete", f"/api/projects/web-app/storage/{b['id']}", {"confirm": "no"}).status_code, 400)
        self.assertEqual(self.call("post", f"/api/projects/web-app/storage/{b['id']}/usage").get_json()["bucket"]["objects"], 3)
        self.garage.fail.add("delete")
        r = self.call("delete", "/api/projects/web-app", {"confirm": "web-app"})
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("10.0.0.7", r.get_json()["error"])
        self.garage.fail.clear()
        self.assertEqual(self.call("delete", "/api/projects/web-app", {"confirm": "web-app"}).status_code, 200)
        self.assertIn(("delete", "b-" + b["bucket"], "GKnew"), self.garage.calls)


GA, GT, GS = (os.environ.get(k, "") for k in ("KOVA_TEST_GARAGE_ADMIN", "KOVA_TEST_GARAGE_TOKEN", "KOVA_TEST_GARAGE_S3"))


@unittest.skipUnless(GA and GT and GS, "set KOVA_TEST_GARAGE_ADMIN/_TOKEN/_S3 to run against a real Garage")
class RealGarage(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(STORAGE_ADMIN_URL=GA, STORAGE_ADMIN_TOKEN=GT, STORAGE_S3_ENDPOINT=GS,
                               STORAGE_S3_PUBLIC_ENDPOINT=GS, STORAGE_QUOTA_MB=2, STORAGE_MAX_OBJECTS=50)
        self._made = []

    def tearDown(self):
        for client, slug, b in self._made:        # before the base class removes the test database
            self._drop(client, slug, b)
        super().tearDown()

    def s3(self, key_id, secret):
        import boto3
        from botocore.config import Config
        return boto3.client("s3", endpoint_url=GS, region_name="garage", aws_access_key_id=key_id,
                            aws_secret_access_key=secret, config=Config(s3={"addressing_style": "path"},
                                                                       retries={"max_attempts": 1}))

    def bucket_for(self, client, slug):
        tok = {"X-CSRF-Token": self.csrf(client)}
        r = client.post(f"/api/projects/{slug}/storage", headers=tok)
        self.assertEqual(r.status_code, 201, r.get_json())
        body = r.get_json()
        self._made.append((client, slug, body["bucket"]))
        return body["bucket"], body["secret_access_key"]

    def _drop(self, client, slug, b):
        client.delete(f"/api/projects/{slug}/storage/{b['id']}", json={"confirm": b["bucket"]},
                      headers={"X-CSRF-Token": self.csrf(client)})

    def two_tenants(self):
        from kova.db import connect
        from kova.users import create_user
        self.as_student()
        self.create(deploy=False)
        a = self.bucket_for(self.client, "web-app")
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        eve.post("/api/projects", json={"name": "Eve App", "repo_url": "https://github.com/octocat/Hello-World",
                                        "framework": "static", "deploy": False}, headers={"X-CSRF-Token": self.csrf(eve)})
        return a, self.bucket_for(eve, "eve-app"), eve

    def test_isolation_multipart_and_quota(self):
        from botocore.exceptions import ClientError
        (ba, sa), (bb, sb), _eve = self.two_tenants()
        ca, cb = self.s3(ba["access_key_id"], sa), self.s3(bb["access_key_id"], sb)
        ca.put_object(Bucket=ba["bucket"], Key="notes/a.txt", Body=b"secret of A")
        self.assertEqual(ca.get_object(Bucket=ba["bucket"], Key="notes/a.txt")["Body"].read(), b"secret of A")
        for call in (lambda: cb.get_object(Bucket=ba["bucket"], Key="notes/a.txt"),
                     lambda: cb.list_objects_v2(Bucket=ba["bucket"]),
                     lambda: cb.put_object(Bucket=ba["bucket"], Key="x", Body=b"x"),
                     lambda: cb.delete_object(Bucket=ba["bucket"], Key="notes/a.txt"),
                     lambda: ca.put_bucket_policy(Bucket=ba["bucket"], Policy="{}"),
                     lambda: ca.create_bucket(Bucket="cs-not-allowed-xyz")):
            with self.subTest(call=call), self.assertRaises(ClientError):
                call()
        self.assertEqual(ca.get_object(Bucket=ba["bucket"], Key="notes/a.txt")["Body"].read(), b"secret of A")
        # Multipart upload (5 MiB parts) works within the quota... the quota is 2 MB, so use a fresh check:
        mp = ca.create_multipart_upload(Bucket=ba["bucket"], Key="big.bin")
        part = ca.upload_part(Bucket=ba["bucket"], Key="big.bin", UploadId=mp["UploadId"], PartNumber=1, Body=b"m" * 1024)
        ca.complete_multipart_upload(Bucket=ba["bucket"], Key="big.bin", UploadId=mp["UploadId"],
                                     MultipartUpload={"Parts": [{"ETag": part["ETag"], "PartNumber": 1}]})
        self.assertEqual(ca.head_object(Bucket=ba["bucket"], Key="big.bin")["ContentLength"], 1024)
        with self.assertRaises(ClientError):
            ca.put_object(Bucket=ba["bucket"], Key="too-big.bin", Body=b"z" * (3 * 1024 * 1024))   # quota 2 MB
        listed = self.client.get(f"/api/projects/web-app/storage/{ba['id']}/objects").get_json()["objects"]
        self.assertEqual(sorted(o["key"] for o in listed), ["big.bin", "notes/a.txt"])

    def test_lifecycle_rules_are_stored_by_garage(self):
        self.as_student()
        self.create(deploy=False)
        b, _ = self.bucket_for(self.client, "web-app")
        base = f"/api/projects/web-app/storage/{b['id']}/lifecycle"
        self.assertEqual(self.call("put", base, {"expire_days": 0}).status_code, 400)
        r = self.call("put", base, {"expire_days": 30, "abort_multipart_days": 2, "prefix": "tmp/"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.client.get(base).get_json()["rules"], {"expire_days": 30, "abort_multipart_days": 2, "prefix": "tmp/"})
        self.assertEqual(self.call("delete", base).status_code, 200)
        self.assertIsNone(self.client.get(base).get_json()["rules"])

    def test_signed_urls_rotation_and_delete(self):
        self.as_student()
        self.create(deploy=False)
        b, secret = self.bucket_for(self.client, "web-app")
        put = self.call("post", f"/api/projects/web-app/storage/{b['id']}/sign",
                        {"key": "up/photo.txt", "method": "PUT", "expires": 60}).get_json()["url"]
        self.assertEqual(requests.put(put, data=b"hello via signed url", timeout=10).status_code, 200)
        get = self.call("post", f"/api/projects/web-app/storage/{b['id']}/sign",
                        {"key": "up/photo.txt", "expires": 3}).get_json()["url"]
        self.assertEqual(requests.get(get, timeout=10).content, b"hello via signed url")
        time.sleep(4.5)
        self.assertIn(requests.get(get, timeout=10).status_code, (400, 403))          # expired: refused
        tampered = get.replace("up/photo.txt", "up/other.txt")
        self.assertIn(requests.get(tampered, timeout=10).status_code, (400, 403))
        usage = self.call("post", f"/api/projects/web-app/storage/{b['id']}/usage").get_json()["bucket"]
        self.assertEqual(usage["objects"], 1)
        new = self.call("post", f"/api/projects/web-app/storage/{b['id']}/rotate").get_json()
        from botocore.exceptions import ClientError
        with self.assertRaises(ClientError):
            self.s3(b["access_key_id"], secret).list_objects_v2(Bucket=b["bucket"])         # old key is gone
        self.s3(new["access_key_id"], new["secret_access_key"]).list_objects_v2(Bucket=b["bucket"])
        r = self.call("delete", f"/api/projects/web-app/storage/{b['id']}", {"confirm": b["bucket"]})
        self.assertEqual(r.status_code, 200, r.get_json())
        gone = requests.get(f"{GA}/v1/bucket?globalAlias={b['bucket']}", headers={"Authorization": f"Bearer {GT}"}, timeout=5)
        self.assertEqual(gone.status_code, 404)
