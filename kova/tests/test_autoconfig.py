"""Automatic deployment settings: a student connects a repository and deploys, with no commands set.

Each repository below has the shape of a real student project (contents shortened). The scan tests
check what Codeskys decides from the files; the deployment tests run the engine against the mocked
Coolify and check what is built. Nothing here runs repository code.
"""
import json
import unittest
from unittest import mock

from kova import composegen, diagnosis, dockerfiles, projectscan
from kova.gitinfo import FRAMEWORKS

from .test_coolify import FakeCoolify, compose_sent
from .test_coolify_readiness import PATCH, ReadinessCase

STREAMLIT_APP = "import streamlit as st\nst.title('Hi')\n"
FLASK_APP = "from flask import Flask\napp = Flask(__name__)\n\n@app.get('/')\ndef home():\n    return 'ok'\n"
FASTAPI_APP = "from fastapi import FastAPI\napp = FastAPI()\n"
DJANGO_SETTINGS = ("BASE_DIR = 1\nDATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', "
                   "'NAME': BASE_DIR / 'db.sqlite3'}}\nSTATIC_ROOT = BASE_DIR / 'staticfiles'\n")
DJANGO_MANAGE = ("import os, sys\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'mysite.settings')\n"
                 "from django.core.management import execute_from_command_line\n")
POM = ("<project><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent"
       "</artifactId></parent><properties><java.version>17</java.version></properties><dependencies>"
       "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId>"
       "</dependency></dependencies></project>")

REPOS = {
    "static": {"index.html": "<h1>Hi</h1>", "style.css": "h1{}", "script.js": ""},
    "react": {"package.json": json.dumps({"scripts": {"build": "vite build"},
                                          "dependencies": {"react": "18"}, "devDependencies": {"vite": "5"}}),
              "index.html": "<div id=root>", "src/main.jsx": ""},
    "node": {"package.json": json.dumps({"scripts": {"start": "node server.js"}, "dependencies": {"express": "4"}}),
             "server.js": "require('express')().listen(process.env.PORT)"},
    "flask": {"requirements.txt": "flask\ngunicorn\n", "app.py": FLASK_APP},
    "django": {"requirements.txt": "django\n", "manage.py": DJANGO_MANAGE, "mysite/__init__.py": "",
               "mysite/settings.py": DJANGO_SETTINGS, "mysite/wsgi.py": "", "mysite/urls.py": ""},
    "fastapi": {"requirements.txt": "fastapi\nuvicorn\n", "main.py": FASTAPI_APP},
    "streamlit": {"requirements.txt": "streamlit\npandas\n", "app.py": STREAMLIT_APP},
    "spring": {"pom.xml": POM, "mvnw": "#!/bin/sh", "src/main/java/demo/App.java": "class App {}"},
    "laravel": {"artisan": "<?php", "composer.json": "{}", "public/index.php": "<?php",
                "package.json": json.dumps({"scripts": {"build": "vite build"}, "devDependencies": {"vite": "5"}}),
                "routes/web.php": "<?php"},
    "php": {"public/index.php": "<?php echo 'hi';", "composer.json": "{}"},
}


def pulseiq_repo() -> dict:
    """akshayavarshinik7226-code/pulseiq at 3d53437: the Streamlit app two folders down, its data in a
    sibling folder, and its DuckDB database (gitignored) made by scripts."""
    s = "pulseiq-task-PQ-01/05_Starter/"
    return {"README.md": "# pulseiq",
            "pulseiq-task-PQ-01/03_Data/csv/dim_employee.csv": "employee_id\n1\n",
            s + "requirements.txt": "duckdb>=1.0\npandas>=2.0\nstreamlit>=1.35\nplotly>=5.20\nfastapi>=0.110\n"
                                    "uvicorn>=0.29\n",
            s + "app.py": ("from pathlib import Path\nimport duckdb\nimport streamlit as st\n"
                           "DB_PATH = Path(__file__).resolve().parent / \"pulseiq.duckdb\"\n"
                           "con = duckdb.connect(str(DB_PATH), read_only=True)\n"),
            s + "pages/4_Team_Productivity.py": ("from pathlib import Path\nimport pandas as pd\nimport streamlit as st\n"
                                                 "BASE_DIR = Path(__file__).resolve().parents[2]\n"
                                                 "DATA_DIR = BASE_DIR / \"03_Data\" / \"csv\"\n"),
            s + "load_to_duckdb.py": ("import duckdb\ncon = duckdb.connect('pulseiq.duckdb')\n"
                                      "con.execute('CREATE OR REPLACE TABLE raw.x AS SELECT * FROM read_csv_auto(?)')\n"),
            s + "create_workforce_views.py": ("import duckdb\ncon = duckdb.connect('pulseiq.duckdb')\n"
                                              "con.execute('CREATE OR REPLACE VIEW m29 AS SELECT 1')\n")}


def scan(repo):
    return projectscan.detect(set(repo), repo.get)


def files_read(repo):
    return set(repo), repo.get


def auto(framework, repo, **project):
    row = {"framework": framework, "install_command": "", "build_command": "", "start_command": ""} | project
    return projectscan.auto_settings(row, set(repo), repo.get)


class DetectionTests(unittest.TestCase):
    def test_every_supported_kind_is_recognised_without_settings(self):
        for want, repo in REPOS.items():
            with self.subTest(want):
                self.assertEqual(scan(repo), (want, ""))
                self.assertEqual(projectscan.classify(set(repo), repo.get)["category"], "ready",
                                 projectscan.classify(set(repo), repo.get))

    def test_a_nested_app_is_found_two_folders_down(self):
        self.assertEqual(scan(pulseiq_repo()), ("streamlit", "pulseiq-task-PQ-01/05_Starter"))

    def test_the_main_file_decides_when_requirements_name_several_frameworks(self):
        # Found by the real build of pulseiq: its requirements.txt lists fastapi and streamlit.
        reqs = "duckdb\nstreamlit\nfastapi\nuvicorn\n"
        self.assertEqual(scan({"requirements.txt": reqs, "app.py": STREAMLIT_APP}), ("streamlit", ""))
        self.assertEqual(scan({"requirements.txt": reqs, "main.py": FASTAPI_APP, "app.py": "print(1)\n"}),
                         ("fastapi", ""))
        self.assertEqual(scan({"requirements.txt": reqs, "app.py": STREAMLIT_APP, "main.py": FASTAPI_APP}),
                         ("streamlit", ""), "app.py, the usual main file, comes first")
        self.assertEqual(scan({"requirements.txt": "fastapi\n", "main.py": FASTAPI_APP}), ("fastapi", ""))

    def test_gradle_and_java_without_spring_boot(self):
        gradle = {"build.gradle": "plugins { id 'org.springframework.boot' version '3.3.0' }\n"
                                  "java { toolchain { languageVersion = JavaLanguageVersion.of(21) } }", "gradlew": ""}
        self.assertEqual(scan(gradle), ("spring", ""))
        self.assertEqual(projectscan.java_version(set(gradle), gradle.get), ("21", "build.gradle asks for Java 21"))
        plain = {"pom.xml": "<project><artifactId>servlet-demo</artifactId></project>", "src/Main.java": ""}
        self.assertEqual(scan(plain), (None, ""))
        verdict = projectscan.classify(set(plain), plain.get)
        self.assertEqual(verdict["category"], "configure")
        self.assertIn("Java project without Spring Boot", verdict["detail"])
        self.assertIn("add a Dockerfile", verdict["detail"])

    def test_old_java_is_built_with_the_oldest_jdk_offered(self):
        repo = {"pom.xml": POM.replace("<java.version>17", "<java.version>1.8")}
        self.assertEqual(projectscan.java_version(set(repo), repo.get)[0], "17")

    def test_unsupported_languages_get_an_actionable_message(self):
        for files, lang in (({"go.mod", "main.go"}, "Go"), ({"Cargo.toml", "src/main.rs"}, "Rust"),
                            ({"Gemfile", "config.ru"}, "Ruby"), ({"Api.csproj", "Program.cs"}, ".NET")):
            with self.subTest(lang):
                verdict = projectscan.classify(files, lambda p: None)
                self.assertEqual(verdict["category"], "configure")
                self.assertIn(f"This is a {lang} project", verdict["detail"])
                self.assertIn("add a Dockerfile", verdict["detail"])
                self.assertIn(f"This is a {lang} project", projectscan.refusal(files))

    def test_a_repository_with_its_own_dockerfile_is_not_called_unsupported(self):
        self.assertEqual(projectscan.unsupported_reason({"go.mod", "Dockerfile"}), "")


class AutoSettingsTests(unittest.TestCase):
    def test_imports_missing_from_requirements_are_installed_too(self):
        repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP + "import pandas as pd\nfrom sklearn import tree\n"
                                                                     "import helpers\nimport numpy\n",
                "helpers.py": ""}
        overrides, _options, notes = auto("flask", repo)
        self.assertEqual(overrides["install_command"],
                         "pip install -r requirements.txt && pip install numpy pandas scikit-learn")
        self.assertIn("does not list numpy, pandas, scikit-learn", notes[0][0])

    def test_a_package_a_listed_one_brings_is_not_added(self):
        repo = {"requirements.txt": "streamlit\nscikit-learn\n",
                "app.py": STREAMLIT_APP + "import pandas\nimport numpy\nfrom sklearn import svm\n"}
        self.assertEqual(auto("streamlit", repo)[0], {})

    def test_no_requirements_file_installs_what_the_code_imports(self):
        repo = {"app.py": STREAMLIT_APP + "import plotly.express as px\nimport os, json\n"}
        overrides, _o, notes = auto("streamlit", repo)
        self.assertEqual(overrides["install_command"], "pip install plotly streamlit")
        self.assertEqual(notes[0][1], "warn")

    def test_unknown_imports_are_reported_never_installed(self):
        repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP + "import mystery_lib\nimport torch\n"}
        overrides, _o, notes = auto("flask", repo)
        self.assertEqual(overrides, {})
        self.assertIn("mystery_lib, torch", notes[-1][0])

    def test_a_command_the_student_set_is_never_changed(self):
        repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP + "import pandas\n"}
        self.assertEqual(auto("flask", repo, install_command="pip install --no-cache-dir -r requirements.txt")[0], {})

    def test_the_presets_defaults_sent_by_the_create_form_are_not_the_students_own(self):
        # The form fills every field with the preset's default (app.js applyFrameworkDefaults).
        repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP + "import pandas\n"}
        overrides, _o, _n = auto("flask", repo, install_command="pip install -r requirements.txt",
                                 start_command="gunicorn app:app -b 0.0.0.0:8000")
        self.assertIn("pip install pandas", overrides["install_command"])
        vite = {"package.json": json.dumps({"scripts": {"build": "vite build --outDir site"}}), "index.html": ""}
        overrides, _o, _n = auto("react", vite, install_command="npm install", build_command="npm run build",
                                 output_dir="dist")
        self.assertEqual(overrides["output_dir"], "site")
        self.assertEqual(projectscan.own_settings({"framework": "django", "start_command": " gunicorn config.wsgi -b 0.0.0.0:8000 ",
                                                   "install_command": "pip install -r requirements.txt gunicorn"}),
                         {"install_command": "pip install -r requirements.txt gunicorn", "build_command": "",
                          "output_dir": "", "start_command": ""})

    def test_sveltekit_adapters(self):
        def repo(adapter, extra=""):
            return {"package.json": json.dumps({"devDependencies": {"@sveltejs/kit": "2", adapter: "1"}}),
                    "svelte.config.js": (f"import adapter from '{adapter}';\n"
                                         f"export default {{kit: {{adapter: adapter({extra})}}}};\n")}
        self.assertEqual(projectscan.svelte_problem(*files_read(repo("@sveltejs/adapter-node"))), "")
        for adapter in ("@sveltejs/adapter-auto", "@sveltejs/adapter-vercel", "@sveltejs/adapter-netlify",
                        "@sveltejs/adapter-cloudflare"):
            with self.subTest(adapter):
                problem = projectscan.svelte_problem(*files_read(repo(adapter)))
                self.assertIn(f"uses {adapter}", problem)
                self.assertIn("@sveltejs/adapter-node", problem)
        self.assertIn("Static HTML preset", projectscan.svelte_problem(*files_read(repo("@sveltejs/adapter-static"))))
        self.assertEqual(projectscan.svelte_problem(*files_read({"package.json": "{}"})), "", "no config: no guess")
        overrides, _o, _n = auto("svelte", repo("@sveltejs/adapter-node", "{ out: 'server' }"))
        self.assertEqual(overrides["start_command"], "node server")
        self.assertNotIn("start_command", auto("svelte", repo("@sveltejs/adapter-node"))[0], "default build/ needs nothing")

    def test_node_ranges(self):
        allows = projectscan._node_allows
        for spec, ok in ((">=22.12.0", {"22"}), ("^18.18.0 || ^20.9.0 || >=21.1.0", {"18", "20", "22"}),
                         ("20.x", {"20"}), (">=18", {"18", "20", "22"}), ("18 - 20", {"18", "20"}),
                         ("<21", {"18", "20"}), ("lts/*", {"18", "20", "22"}), ("^20.19.0 || >=22.12.0", {"20", "22"})):
            with self.subTest(spec):
                self.assertEqual({v for v in ("18", "20", "22") if allows(spec, v)}, ok)

    def test_the_node_version_a_dependency_needs_is_used(self):
        # withastro/blog-tutorial-demo: astro 7 declares engines.node >=22.12.0 in package-lock.json only.
        repo = {"package.json": json.dumps({"scripts": {"build": "astro build"}, "dependencies": {"astro": "^7.0.3"}}),
                "package-lock.json": json.dumps({"packages": {"": {}, "node_modules/astro": {
                    "version": "7.0.3", "engines": {"node": ">=22.12.0"}}, "node_modules/deep-transitive": {
                    "engines": {"node": ">=99"}}}}), "src/pages/index.astro": ""}
        overrides, _o, notes = auto("astro", repo)
        self.assertEqual(overrides["node_version"], "22.x")
        self.assertIn("astro 7.0.3 needs Node >=22.12.0", notes[0][0])
        self.assertNotIn("node_version", auto("astro", repo, node_version="18.x")[0], "the student's own choice is kept")
        plain = {"package.json": json.dumps({"engines": {"node": ">=18"}, "dependencies": {"vite": "5"}})}
        self.assertNotIn("node_version", auto("react", plain)[0], "the default fits: nothing changes")
        self.assertEqual(auto("react", {"package.json": "{}", ".nvmrc": "v22.11.0\n"})[0]["node_version"], "22.x")

    def test_an_output_directory_the_build_script_contradicts_is_reported_not_changed(self):
        vite = {"package.json": json.dumps({"scripts": {"build": "vite build --outDir site"}}), "index.html": ""}
        overrides, options, notes = auto("react", vite, output_dir="build")
        self.assertNotIn("output_dir", overrides, "the student's own setting is kept")
        self.assertEqual(options["output_mismatch"], ("build", "site"))
        self.assertIn("Set the Output directory to site", notes[-1][0])
        plain = {"package.json": json.dumps({"scripts": {"build": "react-scripts build"}}), "index.html": ""}
        self.assertNotIn("output_mismatch", auto("react", plain, output_dir="build")[1],
                         "a build script that names no folder may well write to the student's folder")

    def test_django_with_sqlite_is_migrated_during_the_build(self):
        overrides, _o, notes = auto("django", REPOS["django"])
        self.assertEqual(overrides["build_command"],
                         "python manage.py collectstatic --noinput && python manage.py migrate --noinput")
        postgres = dict(REPOS["django"], **{"mysite/settings.py": "import dj_database_url\nDATABASES = "
                                                                  "{'default': dj_database_url.config()}\n"
                                                                  "STATIC_ROOT = 'staticfiles'\n"})
        self.assertNotIn("build_command", auto("django", postgres)[0])

    def test_a_local_database_is_built_by_its_build_script(self):
        repo = {"requirements.txt": "streamlit\nduckdb\n",
                "app.py": STREAMLIT_APP + "import duckdb\ncon = duckdb.connect('shop.duckdb')\n",
                "build_db.py": "import duckdb\nc = duckdb.connect('shop.duckdb')\nc.execute('CREATE TABLE t (x INT)')\n",
                "load_sales.py": "import duckdb\nc = duckdb.connect('shop.duckdb')\nc.execute('CREATE TABLE s (x INT)')\n"}
        overrides, _o, notes = auto("streamlit", repo)
        self.assertEqual(overrides["build_command"], "python build_db.py")
        self.assertIn("app.py opens shop.duckdb", notes[0][0])

    def test_several_possible_database_scripts_are_named_not_guessed(self):
        root = "pulseiq-task-PQ-01/05_Starter/"
        repo = {k[len(root):]: v for k, v in pulseiq_repo().items() if k.startswith(root)}
        overrides, _o, notes = auto("streamlit", repo)
        self.assertNotIn("build_command", overrides)
        text = " ".join(n for n, _ in notes)
        self.assertIn("app.py opens pulseiq.duckdb, which is not in the repository", text)
        self.assertIn("create_workforce_views.py, load_to_duckdb.py", text)

    def test_a_database_in_the_repository_or_made_by_the_app_needs_nothing(self):
        repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP + "import sqlite3\nc = sqlite3.connect('app.db')\n"
                                                                     "c.execute('CREATE TABLE IF NOT EXISTS t (x)')\n"}
        self.assertEqual(auto("flask", repo), ({}, {}, []))
        repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP + "import sqlite3\nc = sqlite3.connect('data/app.db')\n",
                "data/app.db": ""}
        self.assertEqual(auto("flask", repo), ({}, {}, []))

    def test_a_database_server_the_app_needs_is_explained(self):
        repo = {"requirements.txt": "flask\npsycopg2-binary\n",
                "app.py": FLASK_APP + "import os\nurl = os.environ['DATABASE_URL']\n"}
        _ov, _o, notes = auto("flask", repo)
        self.assertIn("The app uses PostgreSQL (psycopg2-binary)", notes[-1][0])
        self.assertIn("(DATABASE_URL)", notes[-1][0])
        self.assertIn("docker-compose.yml", notes[-1][0])
        node = {"package.json": json.dumps({"dependencies": {"express": "4", "mongoose": "8"}}), "server.js": ""}
        self.assertIn("MongoDB (mongoose)", auto("node", node)[2][-1][0])
        configured = projectscan.auto_settings({"framework": "flask", "install_command": "", "build_command": "",
                                                "start_command": ""}, set(repo), repo.get, env_keys=["DATABASE_URL"])
        self.assertEqual(configured[2], [], "a database the student configured is not reported")

    def test_spring_boot_uses_the_wrapper_and_the_projects_jdk(self):
        overrides, options, _notes = auto("spring", REPOS["spring"])
        self.assertEqual(overrides["build_command"],
                         "sed -i 's/\\r$//' mvnw && chmod +x mvnw && ./mvnw -B -q -DskipTests package")
        self.assertEqual(options["java"], "17")

    def test_php_installs_composer_packages_and_serves_public(self):
        overrides, _o, _n = auto("php", REPOS["php"])
        self.assertEqual(overrides["start_command"], "php -S 0.0.0.0:8000 -t public")
        self.assertTrue(overrides["install_command"].startswith("composer install"))

    def test_laravel_builds_its_assets(self):
        self.assertEqual(auto("laravel", REPOS["laravel"])[1], {"assets": True, "php": "8.4"})

    def test_the_php_version_follows_composer_json(self):
        # Composer chooses packages for this version, so a project allowing ^8.3 on 8.4 gets 8.4 code.
        for spec, want in (("^8.3", "8.4"), ("^8.2", "8.4"), ("~8.2.0", "8.2"), ("8.3.*", "8.3"),
                           (">=8.1 <8.4", "8.3"), ("^7.4|^8.2", "8.4"), ("^7.4", "8.4"), ("", "8.4")):
            with self.subTest(spec):
                repo = {"composer.json": json.dumps({"require": {"php": spec}} if spec else {})}
                self.assertEqual(projectscan.php_version(set(repo), repo.get)[0], want)

    def test_code_that_reads_a_sibling_folder_is_noticed(self):
        root = "pulseiq-task-PQ-01/05_Starter/"
        repo = {k[len(root):]: v for k, v in pulseiq_repo().items() if k.startswith(root)}
        self.assertTrue(projectscan.reaches_outside(set(repo), repo.get))
        for text, outside in (("Path(__file__).parent / 'x.csv'", False), ("Path(__file__).parents[1]", True),
                              ("Path(__file__).parent.parent / 'data'", True), ("open('../data/x.csv')", True),
                              ("open('data/x.csv')", False)):
            with self.subTest(text):
                self.assertEqual(projectscan.reaches_outside({"app.py"}, {"app.py": text}.get), outside)
        self.assertFalse(projectscan.reaches_outside({"pages/a.py"}, {"pages/a.py": "Path(__file__).parents[1]"}.get),
                         "from pages/a.py, parents[1] is the root directory itself")


class GeneratedDockerfileTests(unittest.TestCase):
    """The new presets' Dockerfiles pass the same line-by-line check as every generated one."""

    def doc(self, framework, **kw):
        project = {"framework": framework, "repo_url": "https://github.com/acme/app", "root_dir": "web",
                   "port": None, "slug": "app", "limits_memory": "512M", "limits_cpus": "0.5", "install_command": "",
                   "build_command": "", "start_command": "", "output_dir": "", "node_version": "20"} | kw.pop("p", {})
        doc = composegen.for_service(project, {"id": 7, "commit_sha": "a" * 40}, **kw)
        composegen.assert_safe_service(json.loads(json.dumps(doc)))
        return doc["services"]["app"]

    def test_a_missing_output_folder_fails_the_build_instead_of_publishing_the_source(self):
        inline = self.doc("react", p={"output_dir": "build"})["build"]["dockerfile_inline"]
        guard, search = inline.find("does not exist after the build"), inline.find("find ")
        self.assertTrue(0 < guard < search, "the folder is checked before index.html is searched for")
        self.assertIn("d=/app/build;", inline)

    def test_new_presets_pass_the_safety_check(self):
        cases = [("spring", {"java": "17"}, "eclipse-temurin:17-jre"),
                 ("spring", {"p": {"build_command": "chmod +x gradlew && ./gradlew bootJar -x test --no-daemon"}},
                  "gradle:8.10.2-jdk21 AS build"),
                 ("laravel", {"assets": True, "host": "app.codeskys.com"}, "COPY --from=assets"),
                 ("php", {}, "php -S 0.0.0.0:8000 -t ."),
                 ("php", {"p": {"install_command": "composer install --no-dev"}}, "FROM composer:2.8 AS build")]
        for framework, kw, expect in cases:
            with self.subTest(framework=framework, expect=expect):
                inline = self.doc(framework, **kw)["build"]["dockerfile_inline"]
                self.assertIn(expect, inline.replace("$$", "$"))
                self.assertIn("USER 10001", inline, "the app never runs as root")

    def test_a_whole_repository_build_runs_in_the_root_directory(self):
        app = self.doc("streamlit", whole_repo=True)
        self.assertEqual(app["build"]["context"], "https://github.com/acme/app.git#" + "a" * 40,
                         "the context is the whole repository")
        self.assertIn("WORKDIR /app/web", app["build"]["dockerfile_inline"])
        plain = self.doc("streamlit")
        self.assertTrue(plain["build"]["context"].endswith(":web"), "without it nothing changes")
        self.assertNotIn("WORKDIR /app/web", plain["build"]["dockerfile_inline"])

    def test_the_check_refuses_a_working_directory_outside_the_app(self):
        inline = self.doc("streamlit", whole_repo=True)["build"]["dockerfile_inline"]
        for bad in ("WORKDIR /app/..", "WORKDIR /app/../etc", "WORKDIR /etc"):
            with self.subTest(bad):
                self.assertIn("unexpected instruction", composegen._inline_problem(inline.replace("WORKDIR /app/web", bad)))

    def test_a_static_or_java_project_never_gets_a_working_directory(self):
        with self.assertRaises(dockerfiles.DockerfileError):
            dockerfiles.generate({"framework": "spring"}, workdir="web")


class DiagnosisTests(unittest.TestCase):
    def test_common_crashes_get_specific_advice(self):
        cases = [
            ("ModuleNotFoundError: No module named 'sklearn'", "add scikit-learn to requirements.txt"),
            ("Error: Cannot find module 'express'", "npm install express"),
            (" * Running on http://127.0.0.1:5000", "listens only on localhost"),
            ("INFO:     Uvicorn running on http://0.0.0.0:5000", "set the Port in Project → Settings to 5000"),
            ("sqlite3.OperationalError: no such table: users", "no table users"),
            ("duckdb.IOException: IO Error: Cannot open database \"pulseiq.duckdb\"", "pulseiq.duckdb does not exist"),
            ("psycopg2.OperationalError: connection to server at \"localhost\", port 5432 failed: Connection refused",
             "database on port 5432"),
            ("KeyError: 'SECRET_KEY'", "environment variable SECRET_KEY"),
            ("FileNotFoundError: [Errno 2] No such file or directory: 'C:/Users/me/data.csv'", "opens C:/Users/me/data.csv"),
            ("No application encryption key has been specified.", "APP_KEY"),
        ]
        for output, expect in cases:
            with self.subTest(output):
                self.assertIn(expect, " ".join(diagnosis.explain(output, 8000)))

    def test_the_right_port_and_unknown_output_give_no_advice(self):
        self.assertEqual(diagnosis.explain("Uvicorn running on http://0.0.0.0:8000", 8000), [])
        self.assertEqual(diagnosis.explain("all good\nserving", 8000), [])


class AutoDeploymentTests(ReadinessCase):
    """Deploy with no settings against the mocked Coolify."""

    def setUp(self):
        super().setUp()
        self.repo = pulseiq_repo()
        self.app.config["GIT_LOOKUPS"] = True
        for target, fn in (("kova.buildpolicy.fetch_file", lambda repo, sha, path, **k: self.repo.get(path)),
                           ("kova.buildpolicy.repository_files", lambda *a, **k: set(self.repo))):
            patcher = mock.patch(target, side_effect=fn)
            patcher.start()
            self.addCleanup(patcher.stop)
        resolve = mock.patch("kova.engine.resolve_commit", return_value=("f" * 40, "Complete GitHub merge"))
        resolve.start()
        self.addCleanup(resolve.stop)

    def run_deploy(self, framework, fake=None, form=False):
        fake = fake or FakeCoolify()
        payload = {"framework": framework}
        if form:        # what the create form sends untouched: the preset's defaults (app.js applyFrameworkDefaults)
            fw = FRAMEWORKS[framework]
            payload.update(install_command=fw["install"], build_command=fw["build"], output_dir=fw["output"],
                           start_command=fw["start"], port=fw["port"])
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.create(**payload).get_json()["deployment_id"])
        return d, fake, "\n".join(self.logs(d["id"]))

    def project(self):
        return self.app_conn().execute("SELECT * FROM projects").fetchone()

    def test_pulseiq_set_to_streamlit_is_found_in_its_folder_and_built_with_its_data(self):
        # The production error: "This repository does not match the Python (Streamlit) preset: requirements.txt
        # and app.py are not in the top level of the repository."
        d, fake, logs = self.run_deploy("streamlit")
        self.assertEqual(d["status"], "ready", d.get("error"))
        p = self.project()
        self.assertEqual((p["framework"], p["root_dir"]), ("streamlit", "pulseiq-task-PQ-01/05_Starter"))
        self.assertIn("Codeskys found a Python (Streamlit) app in pulseiq-task-PQ-01/05_Starter/", logs)
        build = compose_sent(fake)["services"]["app"]["build"]
        self.assertTrue(build["context"].endswith(".git#" + "f" * 40), "the whole repository, no :folder")
        self.assertIn("WORKDIR /app/pulseiq-task-PQ-01/05_Starter", build["dockerfile_inline"])
        self.assertIn("also reads folders next to it", logs)
        self.assertIn("opens pulseiq.duckdb, which is not in the repository", logs, "a warning, not a guess")
        self.assertEqual(self.repo, pulseiq_repo(), "the student repository is only read")

    def test_a_flask_app_missing_requirements_is_built_with_them(self):
        self.repo = {"requirements.txt": "flask\ngunicorn\n", "app.py": FLASK_APP + "import pandas as pd\n"}
        d, fake, logs = self.run_deploy("flask")
        self.assertEqual(d["status"], "ready", d.get("error"))
        self.assertIn("pip install pandas", compose_sent(fake)["services"]["app"]["build"]["dockerfile_inline"])
        self.assertIn("requirements.txt does not list pandas", logs)
        self.assertEqual(self.project()["install_command"], "", "nothing is saved in the student's settings")

    def test_the_create_forms_untouched_defaults_get_the_same_automatic_settings(self):
        self.repo = {"requirements.txt": "flask\ngunicorn\n", "app.py": FLASK_APP + "import pandas as pd\n"}
        d, fake, _logs = self.run_deploy("flask", form=True)
        self.assertEqual(d["status"], "ready", d.get("error"))
        self.assertIn("pip install pandas", compose_sent(fake)["services"]["app"]["build"]["dockerfile_inline"])

    def test_django_from_the_create_form_runs_its_own_wsgi_module(self):
        # The production failure: the form sent the preset's "gunicorn config.wsgi", kept as the student's own.
        self.repo = dict(REPOS["django"])
        d, fake, logs = self.run_deploy("django", form=True)
        self.assertEqual(d["status"], "ready", d.get("error"))
        inline = compose_sent(fake)["services"]["app"]["build"]["dockerfile_inline"]
        self.assertIn("gunicorn mysite.wsgi", inline)
        self.assertNotIn("config.wsgi", inline)
        self.assertIn('Start command set to "gunicorn mysite.wsgi', logs)

    def test_pulseiq_from_the_create_form_is_still_found_in_its_folder(self):
        d, _fake, _logs = self.run_deploy("streamlit", form=True)
        self.assertEqual(d["status"], "ready", d.get("error"))
        self.assertEqual(self.project()["root_dir"], "pulseiq-task-PQ-01/05_Starter")

    def test_a_contradicted_output_directory_is_named_when_the_build_stops(self):
        self.repo = {"package.json": json.dumps({"scripts": {"build": "vite build --outDir site"},
                                                 "devDependencies": {"vite": "5"}}),
                     "index.html": "<div id=root>", "src/main.js": ""}
        fake = FakeCoolify()
        fake.container_status = "exited"
        fake.app_statuses = ["exited"]
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.create(framework="react", output_dir="build").get_json()["deployment_id"])
        self.assertEqual(d["status"], "failed")
        self.assertIn("The build script writes the site to site/, but the Output directory is build/", d["error"])
        self.assertEqual(self.project()["output_dir"], "build", "the student's own setting is not changed")

    def test_sveltekit_for_vercel_from_the_create_form_fails_before_the_build_with_what_to_change(self):
        # sveltejs/realworld: @sveltejs/adapter-vercel; the preset's "node build" crash-looped for 300 s.
        self.repo = {"package.json": json.dumps({"scripts": {"build": "vite build"}, "devDependencies": {
                         "@sveltejs/kit": "^2", "@sveltejs/adapter-vercel": "^6.3.2"}}),
                     "svelte.config.js": "import adapter from '@sveltejs/adapter-vercel';\n"
                                         "export default { kit: { adapter: adapter() } };\n",
                     "src/routes/+page.svelte": ""}
        d, fake, _logs = self.run_deploy("svelte", form=True)
        self.assertEqual(d["status"], "failed")
        self.assertIn("uses @sveltejs/adapter-vercel, which builds it for Vercel", d["error"])
        self.assertFalse([c for c in fake.calls if c["method"] == "POST" and c["path"] == "/services"],
                         "refused before any Coolify service exists")

    def test_sveltekit_with_the_node_adapter_and_its_own_folder_starts_from_it(self):
        self.repo = {"package.json": json.dumps({"scripts": {"build": "vite build"}, "devDependencies": {
                         "@sveltejs/kit": "^2", "@sveltejs/adapter-node": "^5"}}),
                     "svelte.config.js": "import adapter from '@sveltejs/adapter-node';\n"
                                         "export default { kit: { adapter: adapter({ out: 'server' }) } };\n",
                     "src/routes/+page.svelte": ""}
        d, fake, _logs = self.run_deploy("svelte", form=True)
        self.assertEqual(d["status"], "ready", d.get("error"))
        self.assertIn("exec node server", compose_sent(fake)["services"]["app"]["build"]["dockerfile_inline"])

    def test_an_unsupported_language_fails_before_anything_is_built(self):
        self.repo = {"go.mod": "module demo", "main.go": "package main", "README.md": "# demo"}
        d, fake, _logs = self.run_deploy("static")
        self.assertEqual(d["status"], "failed")
        self.assertIn("This is a Go project", d["error"])
        self.assertIn("add a Dockerfile", d["error"])
        self.assertFalse([c for c in fake.calls if c["method"] == "POST" and c["path"] == "/services"],
                         "no Coolify service is created")

    def test_an_app_that_crashes_gets_a_diagnosis_from_its_output(self):
        self.repo = {"requirements.txt": "flask\ngunicorn\n", "app.py": FLASK_APP}
        fake = FakeCoolify()
        fake.sensitive = True
        fake.container_status = "exited"
        fake.app_statuses = ["starting:unknown", "exited"]
        fake.app_log_text = "Traceback (most recent call last):\nModuleNotFoundError: No module named 'cv2'\n"
        d, _fake, logs = self.run_deploy("flask", fake)
        self.assertEqual(d["status"], "failed")
        self.assertIn("Diagnosis: The app imports cv2, which is not installed: add opencv-python-headless", logs)


if __name__ == "__main__":
    unittest.main()
