"""GitHub import: branches (empty repositories, paging, the default first), automatic framework detection
(never a guessed preset) and the public service of a Docker Compose project."""
import os
import unittest
from unittest import mock

from kova import gitinfo
from kova.multiservice import parse, plan

from .base import STUDENT, AppTestCase

SHA = "a" * 40


def pkt(text: bytes) -> bytes:
    return b"%04x" % (len(text) + 4) + text


def refs_body(default, branches):
    """What github.com/<repo>.git/info/refs?service=git-upload-pack sends."""
    lines = [pkt(SHA.encode() + b" HEAD\0multi_ack symref=HEAD:refs/heads/" + default.encode() + b"\n")]
    lines += [pkt(SHA.encode() + b" refs/heads/" + b.encode() + b"\n") for b in branches]
    return pkt(b"# service=git-upload-pack\n") + b"0000" + b"".join(lines) + b"0000"


# An empty repository: a zero commit for the capabilities, and no HEAD symref.
EMPTY_BODY = pkt(b"# service=git-upload-pack\n") + b"0000" + pkt(b"0" * 40 + b" capabilities^{}\0multi_ack\n") + b"0000"


class Resp:
    def __init__(self, status=200, payload=None, content=b"", headers=None):
        self.status_code, self._payload, self.content, self.headers = status, payload, content, headers or {}

    def json(self):
        return self._payload


class BranchListTests(unittest.TestCase):
    def smart(self, body):
        return mock.patch("kova.gitinfo.requests.get", return_value=Resp(200, content=body))

    def test_public_repository_lists_every_branch_default_first_without_the_api(self):
        with self.smart(refs_body("develop", ["main", "develop", "feature/login"])), \
                mock.patch("kova.gitinfo._gh") as api:
            found = gitinfo.list_branches("acme/site")
        self.assertEqual(found["branches"], ["develop", "feature/login", "main"])
        self.assertEqual((found["default_branch"], found["empty"]), ("develop", False))
        self.assertEqual(found["heads"]["main"], SHA)
        api.assert_not_called()

    def test_empty_repository_is_reported_not_given_a_made_up_branch(self):
        with self.smart(EMPTY_BODY):
            found = gitinfo.list_branches("acme/empty")
        self.assertEqual((found["branches"], found["default_branch"], found["empty"]), ([], None, True))

    def api(self, pages, default="main", meta_status=200, headers=None):
        """smart_refs unavailable (a private repository): the API answers ``pages`` of branches."""
        def gh(path, timeout, token=None):
            if path.endswith("/branches?per_page=100&page=1") or "/branches?" in path:
                page = int(path.rsplit("page=", 1)[1])
                if isinstance(pages, int):
                    return Resp(pages, headers=headers)
                return Resp(200, [{"name": n, "commit": {"sha": SHA}} for n in pages[page - 1]] if page <= len(pages) else [])
            return Resp(meta_status, {"default_branch": default}, headers=headers)
        return mock.patch("kova.gitinfo.smart_refs", return_value=None), mock.patch("kova.gitinfo._gh", side_effect=gh)

    def test_private_repository_pages_through_the_api_and_finds_the_default_on_page_two(self):
        names = [f"b{i:03d}" for i in range(150)]
        a, b = self.api([names[:100], names[100:]], default="b120")
        with a, b:
            found = gitinfo.list_branches("acme/private", token="tok")
        self.assertEqual(len(found["branches"]), 150)
        self.assertEqual(found["branches"][0], "b120")

    def test_default_beyond_the_pages_read_is_still_offered(self):
        a, b = self.api([[f"x{p}-{i}" for i in range(100)] for p in range(gitinfo.MAX_BRANCH_PAGES)], default="zzz")
        with a, b:
            found = gitinfo.list_branches("acme/huge", token="tok")
        self.assertEqual(found["branches"][0], "zzz")

    def test_empty_private_repository(self):
        a, b = self.api(409)
        with a, b:
            self.assertTrue(gitinfo.list_branches("acme/private", token="tok")["empty"])

    def test_refusals_say_why(self):
        cases = {401: "Reconnect", 404: "not found"}
        for status, text in cases.items():
            a, b = self.api([], meta_status=status)
            with self.subTest(status=status), a, b, self.assertRaises(gitinfo.GitError) as ctx:
                gitinfo.list_branches("acme/x", token="tok")
            self.assertIn(text, str(ctx.exception))
        a, b = self.api([], meta_status=403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "0"})
        with a, b, self.assertRaises(gitinfo.GitError) as ctx:
            gitinfo.list_branches("acme/x")
        self.assertIn("limiting requests", str(ctx.exception))
        a, b = self.api([], meta_status=403)
        with a, b, self.assertRaises(gitinfo.GitError) as ctx:
            gitinfo.list_branches("acme/x")
        self.assertIn("refused access", str(ctx.exception))

    def test_gitlab_pages_and_empty(self):
        def gl(path, timeout, token=None, params=None):
            if path.endswith("/repository/branches"):
                page = params["page"]
                return Resp(200, [{"name": f"b{page}-{i}", "commit": {"id": SHA}} for i in range(100 if page == 1 else 3)])
            return Resp(200, {"default_branch": "b2-1"})
        with mock.patch("kova.gitinfo._gl", side_effect=gl):
            found = gitinfo.list_branches("group/app", "gitlab", "tok")
        self.assertEqual((len(found["branches"]), found["branches"][0]), (103, "b2-1"))
        with mock.patch("kova.gitinfo._gl", side_effect=lambda p, *a, **k: Resp(200, [] if "branches" in p else {})):
            self.assertTrue(gitinfo.list_branches("group/empty", "gitlab", "tok")["empty"])


class InspectTests(unittest.TestCase):
    def test_empty_repository(self):
        meta = Resp(200, {"default_branch": "main", "private": False, "id": 1})
        with mock.patch("kova.gitinfo._gh", return_value=meta), \
                mock.patch("kova.gitinfo.requests.get", return_value=Resp(200, content=EMPTY_BODY)):
            r = gitinfo.inspect_repo("https://github.com/acme/empty")
        self.assertTrue(r["empty"])
        self.assertEqual((r["branches"], r["default_branch"], r["framework"], r["detected"]), ([], None, "auto", False))
        self.assertIn("no commits yet", r["detection"])

    def detect(self, repo):
        meta = Resp(200, {"default_branch": "main", "private": False, "id": 1})
        with mock.patch("kova.gitinfo._gh", side_effect=lambda p, *a, **k: meta if p == "/repos/acme/app" else Resp(404)), \
                mock.patch("kova.gitinfo.smart_refs", return_value={"HEAD->": "main", "refs/heads/main": SHA}), \
                mock.patch("kova.buildpolicy.repository_files", return_value=set(repo)), \
                mock.patch("kova.buildpolicy.fetch_file", side_effect=lambda u, s, p, **k: repo.get(p)):
            return gitinfo.inspect_repo("https://github.com/acme/app")

    def test_nothing_runnable_is_automatic_never_a_preset(self):
        for repo in ({"main.go": "package main", "go.mod": "module x"}, {".gitignore": "x"}):
            r = self.detect(repo)
            with self.subTest(files=sorted(repo)):
                self.assertEqual((r["framework"], r["detected"]), ("auto", False))
                self.assertNotEqual(r["framework"], "nextjs")
        self.assertIn("Go", self.detect({"main.go": "", "go.mod": ""})["detection"])

    def test_app_in_a_folder_is_found_with_its_folder(self):
        r = self.detect({"README.md": "x", "service/app/requirements.txt": "streamlit\n",
                         "service/app/app.py": "import streamlit as st\n"})
        self.assertEqual((r["framework"], r["root_dir"], r["detected"]), ("streamlit", "service/app", True))

    def test_compose_publishes_the_students_dashboard_not_superset(self):
        r = self.detect({"docker-compose.yml": PULSEIQ_ETL, "Dockerfile": "FROM python:3.12\n",
                         "superset/Dockerfile": "FROM apache/superset\n", "app.py": "import streamlit as st\n",
                         "requirements.txt": "streamlit\n"})
        self.assertEqual((r["framework"], r["category"]), ("compose", "multi"))
        self.assertIn("public port 8501", r["detection"])

    def test_unsafe_project_is_not_offered(self):
        r = self.detect({"docker-compose.yml": "services:\n  app:\n    build: .\n    ports: ['80']\n"
                                               "    privileged: true\n", "Dockerfile": "FROM x\n"})
        self.assertEqual((r["category"], r["framework"], r["detected"]), ("unsafe", "auto", False))


PULSEIQ_ETL = """services:
  warehouse:
    image: postgres:16
    environment: {POSTGRES_USER: p, POSTGRES_PASSWORD: p, POSTGRES_DB: p}
  etl:
    build: .
    depends_on: [warehouse]
  superset:
    build: {context: ./superset, dockerfile: Dockerfile}
    ports: ["8088:8088"]
    depends_on: [warehouse]
  dashboard:
    build: .
    command: ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
    ports: ["8501:8501"]
    depends_on: [warehouse]
"""
FILES = {"Dockerfile", "superset/Dockerfile", "app.py"}


class ComposePublicServiceTests(unittest.TestCase):
    def test_the_students_app_is_public_and_an_unused_admin_tool_is_not_started(self):
        p = plan(parse(PULSEIQ_ETL), FILES)
        self.assertEqual((p["public"], p["port"]), ("dashboard", 8501))
        self.assertNotIn("superset", {s["name"] for s in p["services"]})
        self.assertTrue(any("superset was not started" in w for w in p["warnings"]))

    def test_an_admin_tool_another_service_needs_is_kept(self):
        text = ("services:\n  superset:\n    build: ./superset\n    ports: ['8088']\n"
                "  dashboard:\n    build: .\n    ports: ['8501']\n    depends_on: [superset]\n")
        p = plan(parse(text), FILES)
        self.assertEqual(p["public"], "dashboard")
        self.assertIn("superset", {s["name"] for s in p["services"]})

    def test_a_tool_that_is_the_only_web_service_is_still_public(self):
        p = plan(parse("services:\n  grafana:\n    build: ./grafana\n    ports: ['3000']\n"), {"grafana/Dockerfile"})
        self.assertEqual((p["public"], p["port"]), ("grafana", 3000))

    def test_a_known_web_name_still_wins(self):
        p = plan(parse("services:\n  worker:\n    build: .\n    ports: ['9000']\n  web:\n    build: ./web\n"
                       "    ports: ['3000']\n"), {"Dockerfile", "web/Dockerfile"})
        self.assertEqual(p["public"], "web")


class CreateTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.app.config["GIT_LOOKUPS"] = True
        self.login(STUDENT[0], STUDENT[2])

    def create(self, seen, **extra):
        with mock.patch("kova.projects.inspect_repo", return_value=seen) as ins:
            r = self.post("/api/projects", {"name": "x", "repo_url": "https://github.com/acme/app", "framework": "auto",
                                            "deploy": False, **extra})
        return r, ins

    def seen(self, **kw):
        base = {"empty": False, "detected": True, "framework": "streamlit", "root_dir": "service/app",
                "default_branch": "develop", "detection": "Python (Streamlit) app", "category": "ready"}
        return base | kw

    def test_automatic_takes_the_detected_framework_folder_and_default_branch(self):
        r, _ = self.create(self.seen())
        self.assertEqual(r.status_code, 201, r.get_json())
        p = r.get_json()["project"]
        self.assertEqual((p["framework"], p["root_dir"], p["branch"]), ("streamlit", "service/app", "develop"))

    def test_the_students_branch_and_folder_are_kept(self):
        r, _ = self.create(self.seen(), branch="release", root_dir="web")
        p = r.get_json()["project"]
        self.assertEqual((p["branch"], p["root_dir"]), ("release", "web"))

    def test_empty_repository_creates_nothing(self):
        r, _ = self.create(self.seen(empty=True, detected=False, framework="auto"))
        self.assertEqual(r.status_code, 422)
        self.assertIn("no commits yet", r.get_json()["error"])
        self.assertEqual(self.client.get("/api/projects").get_json()["projects"], [])

    def test_nothing_runnable_is_explained_not_guessed(self):
        r, _ = self.create(self.seen(detected=False, framework="auto", detection="This is a Go project. ..."))
        self.assertEqual(r.status_code, 422)
        self.assertIn("Go project", r.get_json()["error"])

    def test_an_explicit_preset_is_not_looked_up(self):
        with mock.patch("kova.projects.inspect_repo") as ins:
            r = self.post("/api/projects", {"name": "x", "repo_url": "https://github.com/acme/app",
                                            "framework": "flask", "deploy": False})
        self.assertEqual(r.status_code, 201)
        ins.assert_not_called()

    def test_deploying_an_empty_repository_says_so(self):
        with mock.patch("kova.projects.inspect_repo") as _ins:
            r = self.post("/api/projects", {"name": "x", "repo_url": "https://github.com/acme/app",
                                            "framework": "flask", "deploy": False})
        slug = r.get_json()["project"]["slug"]
        empty = {"branches": [], "default_branch": None, "empty": True, "heads": {}}
        with mock.patch("kova.engine.resolve_commit", return_value=(None, "")), \
                mock.patch("kova.projects.list_branches", return_value=empty):
            d = self.post(f"/api/projects/{slug}/deploy", {})
        self.assertIn("no commits yet", d.get_json()["error"])


class ImportFormTests(unittest.TestCase):
    """The browser code: the connected-account import never falls back to the first preset."""

    def setUp(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "kova", "static", "js", "app.js"), encoding="utf-8") as fh:
            self.js = fh.read()
        start = self.js.index("async function importRepo(")
        self.modal = self.js[start:self.js.index("function renderImport(", start)]

    def test_automatic_is_the_first_option_and_detection_runs(self):
        self.assertIn("<option value='auto'>Automatic (recommended)</option>", self.modal)
        self.assertIn("/api/git/inspect?url=", self.modal)
        self.assertIn("seen.empty", self.modal)
        self.assertIn("go1.disabled = true", self.modal)

    def test_branch_picker_keeps_the_default_and_allows_typing(self):
        self.assertIn("branchPicker(", self.modal)
        picker = self.js[self.js.index("function branchPicker("):]
        self.assertIn("Other branch…", picker[:1500])
        self.assertIn("No branches yet", picker[:1500])


if __name__ == "__main__":
    unittest.main()
