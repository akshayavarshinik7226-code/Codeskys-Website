"""The Coolify API gateway forwards only what the Codeskys adapter sends."""
import base64
import copy
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kova import composegen, coolifygw
from kova.coolifygw import Refused, check

SHA = "a" * 40
CFG = {"upstream": "", "token_file": "", "project_uuid": "proj1234abcd", "server_uuid": "srv1234abcd",
       "destination_uuid": "dst1234abcd", "environment_name": "production", "base_domain": "apps.codeskys.com"}
UUID = "svc1234abcd5678"


def compose(**over):
    args = dict(slug="web-app", deployment=7, port=3000, env_keys=["API_URL"],
                app_context=composegen.build_context("https://github.com/octocat/Hello-World", SHA))
    args.update(over)
    return composegen.generate_service(**args)


def b64(doc):
    return base64.b64encode(composegen.render(doc).encode()).decode()


def create_body(**over):
    body = {"project_uuid": CFG["project_uuid"], "server_uuid": CFG["server_uuid"],
            "destination_uuid": CFG["destination_uuid"], "environment_name": "production", "name": "web-app",
            "instant_deploy": False, "connect_to_docker_network": False,
            "description": "Managed by Codeskys - project 3 (web-app). Do not edit.",
            "docker_compose_raw": b64(compose()),
            "urls": [{"name": "app", "url": "http://web-app.apps.codeskys.com:3000"}]}
    body.update(over)
    return body


class CheckTests(unittest.TestCase):
    def refused(self, method, path, body=None, query=None):
        with self.assertRaises(Refused):
            check(method, path, query or {}, body, CFG)

    def test_the_adapter_calls_pass(self):
        check("POST", "/services", {}, create_body(), CFG)
        patch = {k: create_body()[k] for k in ("description", "docker_compose_raw", "connect_to_docker_network", "urls")}
        check("PATCH", f"/services/{UUID}", {}, patch, CFG)
        check("PATCH", f"/services/{UUID}/envs/bulk", {}, {"data": [{"key": "API_URL", "value": "x", "is_literal": True}]}, CFG)
        for method, path, q in (("GET", "/version", {}), ("GET", "/services", {}), ("GET", f"/services/{UUID}", {}),
                                ("POST", f"/services/{UUID}/start", {}), ("POST", f"/services/{UUID}/restart", {}),
                                ("POST", f"/services/{UUID}/stop", {"docker_cleanup": "true"}),
                                ("GET", f"/services/{UUID}/logs", {"sub_service_name": "app", "lines": "40"}),
                                ("DELETE", f"/services/{UUID}", {"delete_configurations": "true", "delete_volumes": "true",
                                                                 "docker_cleanup": "true", "delete_connected_networks": "true"}),
                                ("GET", "/projects", {}), ("GET", "/servers", {}), ("GET", "/security/keys", {})):
            with self.subTest(method=method, path=path):
                check(method, path, q, None, CFG)

    def test_other_endpoints_are_refused(self):
        for method, path in (("PATCH", "/servers/abcdefgh1"), ("PUT", "/servers/abcdefgh1/proxy/configuration"),
                             ("POST", "/servers/abcdefgh1/proxy/restart"), ("POST", "/security/keys"),
                             ("PATCH", "/team"), ("POST", "/applications/dockerfile"), ("GET", "/applications"),
                             ("POST", "/projects"), ("DELETE", "/projects/abcdefgh1"), ("GET", "/services/../servers"),
                             ("POST", f"/services/{UUID}/envs"), ("GET", f"/services/{UUID}/envs")):
            with self.subTest(method=method, path=path):
                self.refused(method, path)
        self.refused("GET", "/services", query={"team": "0"})
        self.refused("POST", f"/services/{UUID}/start", body={"x": 1})

    def test_a_service_outside_the_codeskys_project_is_refused(self):
        for key, value in (("project_uuid", "other"), ("server_uuid", "localhostuuid"),
                           ("destination_uuid", "coolifynet"), ("environment_name", "staging")):
            with self.subTest(key=key):
                self.refused("POST", "/services", create_body(**{key: value}))
        body = create_body()
        del body["destination_uuid"]
        self.refused("POST", "/services", body)

    def test_unsafe_service_options_are_refused(self):
        self.refused("POST", "/services", create_body(connect_to_docker_network=True))
        self.refused("POST", "/services", create_body(instant_deploy=True))
        self.refused("POST", "/services", create_body(service_type="postgresql"))
        self.refused("PATCH", f"/services/{UUID}", {"connect_to_docker_network": True})
        self.refused("PATCH", f"/services/{UUID}", {"name": "other"})

    def test_privileged_or_host_compose_files_are_refused(self):
        mutations = {
            "privileged": lambda a: a.update(privileged=True),
            "host network": lambda a: a.update(network_mode="host"),
            "host pid": lambda a: a.update(pid="host"),
            "host mount": lambda a: a.update(volumes=["/:/host"]),
            "docker socket": lambda a: a.update(volumes=["/var/run/docker.sock:/var/run/docker.sock"]),
            "cap_add": lambda a: a.update(cap_add=["SYS_ADMIN"]),
            "devices": lambda a: a.update(devices=["/dev/kvm"]),
            "ports": lambda a: a.update(ports=["80:3000"]),
            "networks": lambda a: a.update(networks=["coolify"]),
            "capabilities kept": lambda a: a.update(cap_drop=[]),
            "new privileges": lambda a: a.update(security_opt=["seccomp=unconfined"]),
            "build network": lambda a: a["build"].update(network="host"),
            "build entitlements": lambda a: a["build"].update(entitlements=["security.insecure"]),
            "image instead of build": lambda a: (a.pop("build"), a.update(image="alpine")),
            "local build context": lambda a: a["build"].update(context="/"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                doc = copy.deepcopy(compose())
                mutate(doc["services"]["app"])
                self.refused("POST", "/services", create_body(docker_compose_raw=b64(doc)))
        extra = copy.deepcopy(compose())
        extra["services"]["db"] = {"image": "postgres"}
        self.refused("POST", "/services", create_body(docker_compose_raw=b64(extra)))
        self.refused("POST", "/services", create_body(docker_compose_raw="bm90IGpzb24="))
        self.refused("POST", "/services", create_body(docker_compose_raw="%%%"))

    def test_urls_must_be_the_projects_own_app_hostname(self):
        for url in ("http://other.apps.codeskys.com:3000", "http://web-app.apps.codeskys.com:8080",
                    "https://web-app.apps.codeskys.com:3000", "http://codeskys.com:3000",
                    "http://web-app.apps.codeskys.com.evil.test:3000", "http://coolify:8080",
                    "http://web-app.apps.codeskys.com:3000,http://codeskys.com"):
            with self.subTest(url=url):
                self.refused("POST", "/services", create_body(urls=[{"name": "app", "url": url}]))
        self.refused("POST", "/services", create_body(urls=[{"name": "app", "url": "http://web-app.apps.codeskys.com:3000"},
                                                           {"name": "app", "url": "http://x.apps.codeskys.com:3000"}]))
        self.refused("PATCH", f"/services/{UUID}", {"urls": [{"name": "app", "url": "http://web-app.apps.codeskys.com:3000"}]})

    def test_the_description_must_be_the_ownership_marker_of_the_same_slug(self):
        self.refused("POST", "/services", create_body(description="anything"))
        self.refused("POST", "/services", create_body(description="Managed by Codeskys - project 3 (other). Do not edit."))
        self.refused("PATCH", f"/services/{UUID}", {"description": "Managed by Codeskys - project 4 (other). Do not edit.",
                                                    "docker_compose_raw": b64(compose()),
                                                    "urls": [{"name": "app", "url": "http://web-app.apps.codeskys.com:3000"}]})

    def test_environment_variables_are_plain_and_literal(self):
        for item in ({"key": "SERVICE_FQDN_APP", "value": "x"}, {"key": "COOLIFY_URL", "value": "x"},
                     {"key": "CODESKYS_RUNTIME_URL", "value": "x"}, {"key": "BAD-NAME", "value": "x"},
                     {"key": "OK", "value": 1}, {"key": "OK", "value": "x", "is_literal": False},
                     {"key": "OK", "value": "x", "is_build_time": True},
                     {"key": "CODESKYS_RUNTIME_TOKEN", "value": "x"},
                     {"key": "CODESKYS_RUNTIME_TOKEN", "value": "cwt_" + "a" * 43 + "\nX=1"}):
            with self.subTest(item=item):
                self.refused("PATCH", f"/services/{UUID}/envs/bulk", {"data": [item]})

    def test_only_a_well_formed_workload_token_passes_as_a_platform_variable(self):
        from kova import coolifygw
        coolifygw.check_envs({"data": [{"key": "CODESKYS_RUNTIME_TOKEN", "value": "cwt_" + "a" * 43,
                                        "is_literal": True}]})


MARK = "Managed by Codeskys - project {} ({}). Do not edit."
STG_UUID, BARE_UUID, NEW_UUID = "stg1234abcd5678", "bare1234abcd567", "new1234abcd5678"
# Shapes of the installed Coolify 4.7.5 answers: GET /projects/{uuid}/environments -> [{id, name, uuid}],
# GET /services[/{uuid}] -> services with environment_id and description (id is hidden).
ENVIRONMENTS = [{"id": 1, "name": "production", "uuid": "envprod1"}, {"id": 2, "name": "staging", "uuid": "envstg1"}]
SERVICES = {UUID: {"uuid": UUID, "environment_id": 1, "description": MARK.format(3, "web-app")},
            STG_UUID: {"uuid": STG_UUID, "environment_id": 2, "description": MARK.format(9, "stg-app")},
            BARE_UUID: {"uuid": BARE_UUID, "environment_id": 1, "description": "made by hand"}}


class _Upstream(BaseHTTPRequestHandler):
    seen = []
    redirect = False

    def _any(self):
        n = int(self.headers.get("Content-Length") or 0)
        type(self).seen.append((self.command, self.path, self.headers.get("Authorization"), self.rfile.read(n)))
        status, out = (201 if self.command == "POST" else 200), {"ok": True, "path": self.path}
        path = self.path.split("?")[0]
        if path == "/api/v1/version" and type(self).redirect:
            self.send_response(302)
            self.send_header("Location", "/steal")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == f"/api/v1/projects/{CFG['project_uuid']}/environments":
            out = ENVIRONMENTS
        elif path == "/api/v1/services" and self.command == "GET":
            out = list(SERVICES.values())
        elif path == "/api/v1/services" and self.command == "POST":
            out = {"uuid": NEW_UUID, "domains": []}
        elif path == "/api/v1/projects":
            out = [{"uuid": CFG["project_uuid"], "name": "codeskys-students"}, {"uuid": "otherproj1", "name": "rag chatbot"}]
        elif path == "/api/v1/security/keys":
            out = [{"uuid": "key1", "name": "deploy", "private_key": "-----BEGIN PRIVATE KEY-----x"}]
        elif path.startswith("/api/v1/services/") and self.command == "GET" and path.count("/") == 4:
            item = SERVICES.get(path.rsplit("/", 1)[1])
            status, out = (200, item) if item else (404, {"message": "Service not found."})
        out = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PATCH = do_DELETE = _any

    def log_message(self, *a):
        pass


class GatewayHttpTests(unittest.TestCase):
    def setUp(self):
        _Upstream.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        fd, self.token_file = tempfile.mkstemp()
        os.write(fd, b"1|realtoken-from-file\n")
        os.close(fd)
        coolifygw.Handler.cfg = dict(CFG, upstream=f"http://127.0.0.1:{self.up.server_address[1]}",
                                     token_file=self.token_file, **getattr(self, "cfg_over", {}))
        coolifygw.Handler.scope = coolifygw.Scope(coolifygw.Handler.cfg)
        _Upstream.redirect = False
        coolifygw.Handler.log_message = lambda *a: None
        self.gw = ThreadingHTTPServer(("127.0.0.1", 0), coolifygw.Handler)
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.gw.server_address[1]}/api/v1"

    def tearDown(self):
        self.up.shutdown(); self.gw.shutdown()
        os.unlink(self.token_file)

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer caller-token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_allowed_calls_are_forwarded_with_the_gateways_token(self):
        status, out = self.call("POST", "/services", create_body())
        self.assertEqual(status, 201)
        method, path, auth, body = _Upstream.seen[-1]
        self.assertEqual((method, path), ("POST", "/api/v1/services"))
        self.assertEqual(auth, "Bearer 1|realtoken-from-file")
        self.assertEqual(json.loads(body)["name"], "web-app")
        self.assertNotIn("realtoken", json.dumps(out))

    def test_refused_calls_never_reach_coolify(self):
        status, out = self.call("PATCH", "/servers/abcdefgh1", {"description": "x"})
        self.assertEqual(status, 403)
        self.assertIn("Refused by the Codeskys gateway", out["message"])
        bad = copy.deepcopy(compose()); bad["services"]["app"]["privileged"] = True
        self.assertEqual(self.call("POST", "/services", create_body(docker_compose_raw=b64(bad)))[0], 403)
        self.assertIn(self.call("GET", "/../../api/v1/servers")[0], (403, 404))
        self.assertEqual(_Upstream.seen, [])

    def test_the_adapter_works_through_the_gateway(self):
        from kova.engine import Coolify
        api = Coolify(self.base[: -len("/api/v1")], "not-the-real-token")
        self.assertEqual(api.version()["path"], "/api/v1/version")
        api.stop_app(UUID)
        self.assertEqual(_Upstream.seen[-1][1], f"/api/v1/services/{UUID}/stop?docker_cleanup=true")
        self.assertTrue(all(s[2] == "Bearer 1|realtoken-from-file" for s in _Upstream.seen))


class GatewayScopeTests(GatewayHttpTests):
    """Option A: a gateway acts only on services of its own Coolify project AND environment that carry the
    Codeskys marker (fail closed). The staging gateway can never touch production, nor the reverse."""

    OPS = [("GET", "/services/{}", None), ("DELETE", "/services/{}", None),
           ("POST", "/services/{}/start", None), ("POST", "/services/{}/stop", None),
           ("POST", "/services/{}/restart", None), ("GET", "/services/{}/logs", None),
           ("PATCH", "/services/{}/envs/bulk", {"data": [{"key": "A", "value": "1"}]}),
           ("PATCH", "/services/{}", {"description": MARK.format(3, "web-app")})]

    def test_every_operation_on_its_own_service_is_forwarded(self):
        for method, path, body in self.OPS:
            with self.subTest(method + " " + path):
                self.assertEqual(self.call(method, path.format(UUID), body)[0], 201 if method == "POST" else 200)
        reads = [x for x in _Upstream.seen if x[0] == "GET" and x[1] == f"/api/v1/services/{UUID}"]
        self.assertEqual(len(reads), 2, "ownership is read once, then cached (plus the forwarded GET itself)")

    def test_a_service_codeskys_did_not_create_is_refused(self):
        for method, path, body in self.OPS:
            with self.subTest(method + " " + path):
                status, out = self.call(method, path.format(BARE_UUID), body)
                self.assertEqual(status, 403)
                self.assertIn("not created by Codeskys", out["message"])
        self.assertFalse([x for x in _Upstream.seen if BARE_UUID in x[1] and x[0] != "GET"])

    def test_an_unknown_service_id_is_not_forwarded_and_answers_404(self):
        # 404 as Coolify answers it: expiry treats it as "already gone" and clears the project's reference.
        status, out = self.call("DELETE", "/services/zzzz1234abcd99")
        self.assertEqual(status, 404)
        self.assertIn("404", out["message"])
        self.assertFalse([x for x in _Upstream.seen if x[0] == "DELETE"])
        from kova.engine import Coolify, CoolifyError
        with self.assertRaises(CoolifyError) as err:
            Coolify(self.base[: -len("/api/v1")], "x").get_app("zzzz1234abcd99")
        self.assertIn("404", str(err.exception), "the engine's already-gone check still matches")

    def test_the_production_gateway_cannot_touch_a_staging_service(self):
        for method, path, body in self.OPS:
            with self.subTest(method + " " + path):
                self.assertEqual(self.call(method, path.format(STG_UUID), body)[0], 403)
        self.assertEqual({x[0] for x in _Upstream.seen if STG_UUID in x[1]}, {"GET"}, "only ownership reads")

    def test_lists_show_only_this_gateways_resources_and_never_key_material(self):
        self.assertEqual([i["uuid"] for i in self.call("GET", "/services")[1]], [UUID])
        self.assertEqual([p["uuid"] for p in self.call("GET", "/projects")[1]], [CFG["project_uuid"]])
        self.assertEqual(self.call("GET", "/security/keys")[1], [{"uuid": "key1", "name": "deploy"}])

    def test_a_service_it_just_created_is_its_own(self):
        self.assertEqual(self.call("POST", "/services", create_body())[0], 201)
        self.assertEqual(self.call("DELETE", f"/services/{NEW_UUID}")[0], 200)
        self.assertFalse([x for x in _Upstream.seen if x[1] == f"/api/v1/services/{NEW_UUID}" and x[0] == "GET"])

    def test_path_tricks_never_reach_coolify(self):
        for path in (f"/services/{UUID}/../{STG_UUID}", f"/services/{STG_UUID}%2f..%2f{UUID}", f"//services/{STG_UUID}",
                     f"/services/{STG_UUID};x", f"/services/{STG_UUID.upper()}", f"/services/{UUID}/../../projects",
                     f"/services/{STG_UUID}/start/", f"/services/%73{STG_UUID[1:]}"):
            with self.subTest(path):
                self.assertIn(self.call("POST" if "start" in path else "DELETE", path)[0], (403, 404))
        self.assertFalse([x for x in _Upstream.seen if x[0] != "GET"])

    def test_a_redirect_is_never_followed_so_the_token_cannot_leave(self):
        _Upstream.redirect = True
        self.assertEqual(self.call("GET", "/version")[0], 502)
        self.assertNotIn("/steal", [x[1] for x in _Upstream.seen])

    def test_only_the_checked_query_is_forwarded(self):
        self.call("POST", f"/services/{UUID}/stop?docker_cleanup=true&docker_cleanup=false")
        stops = [x[1] for x in _Upstream.seen if x[1].startswith(f"/api/v1/services/{UUID}/stop")]
        self.assertEqual(stops, [f"/api/v1/services/{UUID}/stop?docker_cleanup=false"])


class StagingGatewayScopeTests(GatewayHttpTests):
    cfg_over = {"environment_name": "staging"}

    def test_the_staging_gateway_cannot_touch_production(self):
        for method, path, body in GatewayScopeTests.OPS:
            with self.subTest(method + " " + path):
                status, out = self.call(method, path.format(UUID), body)
                self.assertEqual(status, 403)
                self.assertIn("another environment", out["message"])
        self.assertEqual({x[0] for x in _Upstream.seen if UUID in x[1]}, {"GET"}, "only ownership reads reached Coolify")
        self.assertEqual([i["uuid"] for i in self.call("GET", "/services")[1]], [STG_UUID])

    def test_the_staging_gateway_works_on_staging_services(self):
        self.assertEqual(self.call("POST", f"/services/{STG_UUID}/restart")[0], 201)
        self.assertEqual(self.call("DELETE", f"/services/{STG_UUID}")[0], 200)

    def test_it_creates_only_in_staging(self):
        self.assertEqual(self.call("POST", "/services", create_body())[0], 403, "a production create body is refused")
        self.assertEqual(self.call("POST", "/services", create_body(environment_name="staging"))[0], 201)

    def test_a_missing_environment_refuses_everything_on_existing_services(self):
        coolifygw.Handler.scope = coolifygw.Scope(dict(coolifygw.Handler.cfg, environment_name="qa"))
        status, out = self.call("GET", f"/services/{STG_UUID}")
        self.assertEqual(status, 403)
        self.assertIn("environment does not exist", out["message"])
        self.assertEqual(self.call("GET", "/services")[0], 403)

    # The inherited production-gateway tests do not apply to a staging gateway.
    test_allowed_calls_are_forwarded_with_the_gateways_token = None
    test_the_adapter_works_through_the_gateway = None


class UploadContextTests(unittest.TestCase):
    """An uploaded project's build context must be the configured website address, nothing else."""
    BASE = "http://172.23.0.11:8000"

    def body(self, context):
        return create_body(docker_compose_raw=b64(compose(app_context=context)))

    def test_only_the_configured_build_source_address_passes(self):
        cfg = CFG | {"build_source_url": self.BASE}
        check("POST", "/services", {}, self.body(self.BASE + "/internal/build-source/7/" + "b" * 43 + ".tar.gz"), cfg)
        for host in ("http://169.254.169.254", "http://172.23.0.2:8080", "http://172.23.0.11:8001"):
            with self.assertRaises(Refused, msg=host):
                check("POST", "/services", {}, self.body(host + "/internal/build-source/7/" + "b" * 43 + ".tar.gz"),
                      cfg)

    def test_github_contexts_must_be_pinned_without_traversal(self):
        good = "https://github.com/a/b.git#" + "a" * 40
        doc = compose(app_context=good)
        check("POST", "/services", {}, create_body(docker_compose_raw=b64(doc)), CFG)
        for bad in ("https://github.com/a/../b.git#" + "a" * 40, "https://github.com/a/b.git#" + "a" * 40 + ":../x",
                    "https://github.com/a/b.git#main", "https://github.com/a/b.git#" + "a" * 40 + " --x"):
            with self.subTest(context=bad), self.assertRaises(Refused):
                text = composegen.render(doc).replace(good, bad)
                check("POST", "/services", {},
                      create_body(docker_compose_raw=base64.b64encode(text.encode()).decode()), CFG)

    def test_without_a_configured_address_no_upload_context_passes(self):
        with self.assertRaises(Refused):
            check("POST", "/services", {}, self.body(self.BASE + "/internal/build-source/7/" + "b" * 43 + ".tar.gz"),
                  CFG)

    def test_the_setting_comes_from_the_environment(self):
        self.assertEqual(coolifygw.settings({"GW_BUILD_SOURCE_URL": "http://10.0.0.5:8000/"})["build_source_url"],
                         "http://10.0.0.5:8000")
        self.assertEqual(coolifygw.settings({})["build_source_url"], self.BASE)     # the pinned website address
        self.assertEqual(coolifygw.settings({"GW_BUILD_SOURCE_URL": "none"})["build_source_url"], "")
