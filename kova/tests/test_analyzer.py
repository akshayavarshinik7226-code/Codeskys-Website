"""Framework analysis engine: detection per framework, monorepos, and remote tree fetching."""
import base64
import json
import unittest
from unittest import mock

from kova import analyzer, gitinfo
from kova.gitinfo import FRAMEWORKS


def pkg(deps=None, dev=None, scripts=None, **extra):
    return json.dumps({"name": "x", "dependencies": deps or {}, "devDependencies": dev or {},
                       "scripts": scripts or {}, **extra})


FIXTURES = {
    # expected preset, files
    "nextjs": {"package.json": pkg({"next": "15", "react": "19"}, scripts={"build": "next build", "start": "next start"})},
    "react": {"package.json": pkg({"react": "18"}, {"vite": "5"}, {"build": "vite build"}), "index.html": "<div id=root>"},
    "cra": {"package.json": pkg({"react-scripts": "5", "react": "18"}, scripts={"build": "react-scripts build"})},
    "vue": {"package.json": pkg({"vue": "3"}, {"vite": "5"}, {"build": "vite build"})},
    "nuxt": {"package.json": pkg({"nuxt": "3"}, scripts={"build": "nuxt build"})},
    "svelte": {"package.json": pkg(dev={"@sveltejs/kit": "2", "vite": "6"}, scripts={"build": "vite build"})},
    "angular": {"package.json": pkg({"@angular/core": "19"}, scripts={"build": "ng build"}),
                "angular.json": json.dumps({"projects": {"a": {"architect": {"build": {"options": {"outputPath": "dist/a"}}}}}})},
    "astro": {"package.json": pkg({"astro": "5"}, scripts={"build": "astro build"})},
    "gatsby": {"package.json": pkg({"gatsby": "5"}, scripts={"build": "gatsby build"})},
    "nestjs": {"package.json": pkg({"@nestjs/core": "10"}, scripts={"build": "nest build", "start": "node dist/main"})},
    "node": {"package.json": pkg({"express": "4"}, scripts={"start": "node server.js"}),
             "server.js": "app.listen(process.env.PORT || 4000)"},
    "flask": {"requirements.txt": "flask==3.1\ngunicorn\n", "app.py": "from flask import Flask\nserver = Flask(__name__)\n"},
    "django": {"requirements.txt": "Django>=5\n", "manage.py": "", "mysite/wsgi.py": "application = 1"},
    "fastapi": {"requirements.txt": "fastapi\n", "main.py": "from fastapi import FastAPI\napi = FastAPI()\n"},
    "streamlit": {"requirements.txt": "streamlit\npandas\n", "streamlit_app.py": "import streamlit"},
    "gradio": {"requirements.txt": "gradio\n", "app.py": "import gradio"},
    "static": {"index.html": "<h1>hi</h1>", "style.css": ""},
    "docker": {"Dockerfile": "FROM python:3.12-slim\nEXPOSE 9000\n", "app.py": ""},
    # Presets the live engine (projectscan) builds: the analysis must offer them, not "add a Dockerfile".
    "dash": {"requirements.txt": "dash\npandas\n", "app.py": "import dash\napp = dash.Dash(__name__)\n"},
    "spring": {"pom.xml": "<project><parent><artifactId>spring-boot-starter-parent</artifactId></parent></project>"},
    "laravel": {"composer.json": json.dumps({"require": {"laravel/framework": "^11"}}), "artisan": ""},
    "php": {"index.php": "<?php echo 'hi';", "composer.json": json.dumps({"require": {"php": ">=8.1"}})},
    "compose": {"docker-compose.yml": "services:\n  web:\n    build: .\n  db:\n    image: postgres:16\n",
                "Dockerfile": "FROM python:3.12-slim\n"},
    "docs": {"README.md": "# Notes", "analysis.ipynb": "{}"},
}
# A plain Vite project builds with the live "react" preset (vite build -> dist), as projectscan.choose decides.
PLAIN_VITE = {"package.json": pkg(dev={"vite": "5"}, scripts={"build": "vite build"})}


class Detection(unittest.TestCase):
    def test_every_preset_fixture_is_detected_and_deployable(self):
        self.assertEqual(set(FIXTURES), set(FRAMEWORKS))
        for expected, files in FIXTURES.items():
            with self.subTest(fw=expected):
                result = analyzer.analyze(files)
                self.assertIsNotNone(result["primary"], result)
                self.assertEqual(result["primary"]["framework"], expected)
                self.assertIn(result["primary"]["deploy_path"], ("preset", "dockerfile"))

    def test_commands_and_ports(self):
        a = analyzer.analyze(FIXTURES["flask"])["primary"]
        self.assertEqual(a["start"], "gunicorn app:server -b 0.0.0.0:8000")
        f = analyzer.analyze(FIXTURES["fastapi"])["primary"]
        self.assertEqual(f["start"], "uvicorn main:api --host 0.0.0.0 --port 8000")
        self.assertIn("uvicorn", f["install"])           # missing server dependency is installed
        d = analyzer.analyze(FIXTURES["django"])["primary"]
        self.assertEqual(d["start"], "gunicorn mysite.wsgi -b 0.0.0.0:8000")
        self.assertTrue(d["persistent_storage"])          # SQLite default warned about
        n = analyzer.analyze(FIXTURES["node"])["primary"]
        self.assertEqual(n["port"], 4000)
        self.assertEqual(analyzer.analyze(FIXTURES["docker"])["primary"]["port"], 9000)
        self.assertEqual(analyzer.analyze(FIXTURES["angular"])["primary"]["output_dir"], "dist/a")
        s = analyzer.analyze(FIXTURES["streamlit"])["primary"]
        self.assertIn("streamlit_app.py", s["start"])

    def test_package_manager_and_runtime(self):
        files = {"package.json": pkg({"next": "15"}, scripts={"build": "b", "start": "s"}, engines={"node": ">=22"}),
                 "pnpm-lock.yaml": ""}
        a = analyzer.analyze(files)["primary"]
        self.assertEqual(a["package_manager"], "pnpm")
        self.assertEqual(a["install"], "corepack enable && pnpm install --frozen-lockfile")
        self.assertEqual(a["build"], "pnpm run build")
        self.assertEqual(a["runtime"]["version"], "22.x")
        old = analyzer.analyze({"package.json": pkg({"express": "4"}, scripts={"start": "x"}), ".nvmrc": "v14"})
        self.assertEqual(old["primary"]["runtime"]["version"], "20.x")
        self.assertTrue(any("Node 14" in n for n in old["primary"]["notes"]))
        lock = analyzer.analyze({"package.json": pkg({"express": "4"}, scripts={"start": "x"}),
                                 "package-lock.json": "{}"})["primary"]
        self.assertEqual(lock["install"], "npm ci")
        py = analyzer.analyze({"requirements.txt": "flask", "app.py": "app = Flask(x)", "runtime.txt": "python-3.9.1"})
        self.assertTrue(any("3.9" in n for n in py["primary"]["notes"]))

    def test_env_databases_and_workers(self):
        files = {"package.json": pkg({"express": "4", "pg": "8", "ioredis": "5", "bullmq": "4"},
                                     scripts={"start": "node index.js"}),
                 ".env.example": "DATABASE_URL=\nexport REDIS_URL=redis://\n# comment\nJWT_SECRET=x\n"}
        a = analyzer.analyze(files)["primary"]
        self.assertEqual(a["env_required"], ["DATABASE_URL", "REDIS_URL", "JWT_SECRET"])
        self.assertEqual(a["databases"], ["postgresql", "redis"])
        self.assertTrue(a["workers"])

    def test_unsupported_languages_are_reported_not_guessed(self):
        cases = {"go": {"go.mod": "module x"}, "rust": {"Cargo.toml": "[package]"},
                 "rails": {"Gemfile": "gem 'rails'"}, "aspnet": {"Api.csproj": "<Project Sdk=\"Microsoft.NET.Sdk.Web\">"}}
        for detected, files in cases.items():
            with self.subTest(detected=detected):
                r = analyzer.analyze(files)
                self.assertIsNone(r["primary"])
                self.assertTrue(r["needs_confirmation"])
                self.assertEqual(r["apps"][0]["detected"], detected)
                self.assertIsNone(r["apps"][0]["deploy_path"])
                self.assertTrue(r["apps"][0]["reason"])
        # With a Dockerfile, the same Go project becomes deployable.
        r = analyzer.analyze({"go.mod": "module x", "Dockerfile": "FROM golang\nEXPOSE 8080"})
        self.assertEqual(r["primary"]["deploy_path"], "dockerfile")

    def test_nothing_recognised(self):
        r = analyzer.analyze({"README.md": "hi", "notes.txt": ""})
        self.assertEqual(r["apps"], [])
        self.assertIsNone(r["primary"])
        self.assertTrue(r["warnings"])

    def test_monorepo_with_workspaces_and_nested_apps(self):
        files = {"package.json": pkg(workspaces=["apps/*"]), "pnpm-workspace.yaml": "",
                 "apps/web/package.json": pkg({"next": "15"}, scripts={"build": "b", "start": "s"}),
                 "apps/api/requirements.txt": "fastapi", "apps/api/main.py": "app = FastAPI()",
                 "node_modules/foo/package.json": pkg({"express": "4"}, scripts={"start": "x"}),
                 "apps/web/node_modules/bar/index.html": ""}
        r = analyzer.analyze(files)
        self.assertTrue(r["monorepo"])
        roots = {a["root"]: a["framework"] for a in r["apps"]}
        self.assertEqual(roots, {"apps/web": "nextjs", "apps/api": "fastapi"})
        self.assertTrue(r["needs_confirmation"])
        settings = analyzer.project_settings(next(a for a in r["apps"] if a["root"] == "apps/api"))
        self.assertEqual(settings["root_dir"], "apps/api")
        self.assertEqual(settings["framework"], "fastapi")

    def test_depth_limit_and_hidden_dirs(self):
        r = analyzer.analyze({"a/b/c/d/package.json": pkg({"express": "4"}, scripts={"start": "x"}),
                              ".github/index.html": ""})
        self.assertEqual(r["apps"], [])

    def test_compose_is_reported(self):
        r = analyzer.analyze({"Dockerfile": "FROM x\nEXPOSE 3000", "docker-compose.yml":
                              "services:\n  web:\n    build: .\n  db:\n    image: postgres\nvolumes:\n  x:\n"})
        # The live engine builds every service of a multi-service compose file.
        self.assertEqual(r["primary"]["framework"], "compose")
        self.assertTrue(any("Every service in the compose file" in n for n in r["primary"]["notes"]))
        self.assertFalse(any("not started" in n for n in r["primary"]["notes"]))

    def test_plain_vite_uses_the_live_react_preset(self):
        self.assertEqual(analyzer.analyze(PLAIN_VITE)["primary"]["framework"], "react")

    def test_a_readme_in_a_sub_folder_is_not_an_extra_app(self):
        result = analyzer.analyze(dict(FIXTURES["flask"], **{"docs/README.md": "# docs"}))
        self.assertEqual([a["root"] for a in result["apps"]], [""])

    def test_invalid_package_json(self):
        r = analyzer.analyze({"package.json": "{not json"})
        self.assertIsNone(r["primary"])
        self.assertIn("invalid JSON", r["apps"][0]["reason"])

    def test_wanted_files_only_manifests(self):
        paths = {"package.json", "src/a.js", "server.js", "apps/x/requirements.txt", "apps/x/app.py",
                 "node_modules/y/package.json", "img.png"}
        self.assertEqual(sorted(analyzer.wanted_files(paths)),
                         ["apps/x/app.py", "apps/x/requirements.txt", "package.json", "server.js"])


class FakeResp:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code, self._data, self.content = status, data, content

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


class Remote(unittest.TestCase):
    def test_github_tree_is_analysed(self):
        files = {"package.json": pkg({"next": "15"}, scripts={"build": "b", "start": "s"})}

        def fake(url, **kw):
            if url.endswith("/git/trees/main?recursive=1"):
                return FakeResp(data={"tree": [{"type": "blob", "path": "package.json"},
                                               {"type": "blob", "path": "app/page.js"},
                                               {"type": "tree", "path": "app"}], "truncated": False})
            if "/contents/package.json" in url:
                return FakeResp(data={"size": 50, "content": base64.b64encode(files["package.json"].encode()).decode()})
            return FakeResp(404, {})

        with mock.patch.object(gitinfo.requests, "get", side_effect=fake):
            r = gitinfo.analyze_remote("https://github.com/acme/site", branch="main")
        self.assertEqual(r["primary"]["framework"], "nextjs")
        self.assertEqual(r["provider"], "github")
        self.assertEqual(r["file_count"], 2)

    def test_gitlab_tree_pagination(self):
        def fake(url, params=None, **kw):
            if url.endswith("/repository/tree"):
                return FakeResp(data=[{"type": "blob", "path": "requirements.txt"}, {"type": "blob", "path": "main.py"}])
            if "/files/requirements.txt/raw" in url:
                return FakeResp(content=b"fastapi\nuvicorn\n")
            if "/files/main.py/raw" in url:
                return FakeResp(content=b"app = FastAPI()\n")
            return FakeResp(404, {})

        with mock.patch.object(gitinfo.requests, "get", side_effect=fake):
            r = gitinfo.analyze_remote("https://gitlab.com/group/sub/api", branch="dev")
        self.assertEqual(r["primary"]["framework"], "fastapi")
        self.assertEqual(r["primary"]["install"], "pip install -r requirements.txt")
        self.assertEqual(r["ref"], "dev")

    def test_bitbucket_parse_inspect_and_tree(self):
        self.assertEqual(gitinfo.parse_repo("https://bitbucket.org/team/repo.git")["provider"], "bitbucket")

        def fake(url, params=None, **kw):
            if url.endswith("/repositories/team/repo"):
                return FakeResp(data={"mainbranch": {"name": "trunk"}, "is_private": False, "uuid": "{u}"})
            if url.endswith("/refs/branches"):
                return FakeResp(data={"values": [{"name": "trunk"}, {"name": "dev"}]})
            if "/commits/trunk" in url:
                return FakeResp(data={"values": [{"hash": "a" * 40, "message": "init\nbody"}]})
            if url.endswith("/src/trunk/"):
                return FakeResp(data={"values": [{"type": "commit_file", "path": "index.html"},
                                                 {"type": "commit_directory", "path": "css"}], "next": None})
            if url.endswith("/src/trunk/index.html"):
                return FakeResp(content=b"<h1>x</h1>")
            return FakeResp(404, {})

        with mock.patch.object(gitinfo.requests, "get", side_effect=fake):
            meta = gitinfo.inspect_repo("https://bitbucket.org/team/repo")
            self.assertEqual(meta["default_branch"], "trunk")
            self.assertEqual(meta["branches"], ["trunk", "dev"])
            self.assertEqual(meta["latest_commit"]["sha"], "a" * 40)
            r = gitinfo.analyze_remote("https://bitbucket.org/team/repo")
        self.assertEqual(r["primary"]["framework"], "static")
        self.assertEqual(r["ref"], "trunk")

    def test_missing_branch_is_a_clear_error(self):
        with mock.patch.object(gitinfo.requests, "get", return_value=FakeResp(404, {})):
            with self.assertRaises(gitinfo.GitError):
                gitinfo.analyze_remote("https://github.com/acme/site", branch="nope")
        with self.assertRaises(gitinfo.GitError):
            gitinfo.analyze_remote("https://git.example.com/x/y")


if __name__ == "__main__":
    unittest.main()
