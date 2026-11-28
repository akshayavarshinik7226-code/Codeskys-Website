"""Databases Codeskys runs next to a single-app project, and the one automatic retry after a safe fix.

A student's Flask/Django/Node app that needs PostgreSQL, MySQL, MongoDB or Redis deploys with no
settings when the owner has turned on KOVA_MANAGED_DATABASES: the database runs as a second
container of the same isolated service, with generated credentials that are never shown.
"""
import json
import unittest

from kova import composegen, diagnosis, dockerfiles, manageddb, projectscan
from kova.composegen import ComposeError

from .test_autoconfig import AutoDeploymentTests, DJANGO_MANAGE, FLASK_APP
from .test_coolify import FakeCoolify, compose_sent

PG_FLASK = {"requirements.txt": "flask\ngunicorn\npsycopg2-binary\n",
            "app.py": FLASK_APP + "import os\nDB = os.environ['DATABASE_URL']\n"}
PG_DJANGO_SETTINGS = ("import dj_database_url\nDATABASES = {'default': dj_database_url.config()}\n")
PG_DJANGO = {"requirements.txt": "django\ngunicorn\npsycopg2-binary\ndj-database-url\n", "manage.py": DJANGO_MANAGE,
             "mysite/__init__.py": "", "mysite/settings.py": PG_DJANGO_SETTINGS, "mysite/wsgi.py": "",
             "mysite/urls.py": ""}
PRISMA_NODE = {"package.json": json.dumps({"scripts": {"start": "node server.js"},
                                           "dependencies": {"express": "4", "@prisma/client": "5", "redis": "4"},
                                           "devDependencies": {"prisma": "5"}}),
               "server.js": "require('express')().listen(process.env.PORT)",
               "prisma/schema.prisma": 'datasource db {\n  provider = "postgresql"\n  url = env("DATABASE_URL")\n}\n',
               "prisma/migrations/0001_init/migration.sql": "CREATE TABLE t (id int);"}


def auto(framework, repo, env_keys=(), managed_db=True):
    project = {"framework": framework, "install_command": "", "build_command": "", "start_command": ""}
    return projectscan.auto_settings(project, set(repo), repo.get, env_keys=env_keys, managed_db=managed_db)


class PlanTests(unittest.TestCase):
    def test_a_postgres_flask_app_gets_a_database(self):
        _ov, options, notes = auto("flask", PG_FLASK)
        self.assertEqual(options["databases"], ["postgresql"])
        self.assertIn("Codeskys runs it for this deployment", notes[-1][0])
        self.assertEqual(notes[-1][1], "info")

    def test_django_tables_are_created_before_the_app_starts(self):
        overrides, options, notes = auto("django", PG_DJANGO)
        self.assertEqual(options["databases"], ["postgresql"])
        self.assertTrue(overrides["start_command"].startswith("python manage.py migrate --noinput && "))
        self.assertIn("creates its tables", notes[-1][0])

    def test_prisma_migrations_run_and_redis_comes_too(self):
        overrides, options, _notes = auto("node", PRISMA_NODE)
        self.assertEqual(options["databases"], ["postgresql", "redis"])
        self.assertTrue(overrides["start_command"].startswith("npx prisma migrate deploy && "))

    def test_a_start_command_that_already_migrates_is_kept(self):
        project = {"framework": "django", "install_command": "", "build_command": "",
                   "start_command": "python manage.py migrate && gunicorn mysite.wsgi"}
        overrides, _o, _n = projectscan.auto_settings(project, set(PG_DJANGO), PG_DJANGO.get, managed_db=True)
        self.assertNotIn("start_command", overrides)

    def test_a_database_the_student_configured_is_never_replaced(self):
        _ov, options, notes = auto("flask", PG_FLASK, env_keys=["DATABASE_URL"])
        self.assertNotIn("databases", options)
        self.assertEqual(notes, [])

    def test_switched_off_the_student_is_told_what_to_set(self):
        _ov, options, notes = auto("flask", PG_FLASK, managed_db=False)
        self.assertNotIn("databases", options)
        self.assertIn("does not run a database server", notes[-1][0])

    def test_connection_settings_are_references_never_values(self):
        env = manageddb.app_env(["postgresql", "redis"])
        self.assertEqual(env["DATABASE_URL"],
                         "postgresql://${MANAGED_POSTGRES_USER}:${MANAGED_POSTGRES_PASSWORD}@postgres:5432/"
                         "${MANAGED_POSTGRES_DB}")
        self.assertEqual(env["REDIS_URL"], "redis://:${MANAGED_REDIS_PASSWORD}@redis:6379/0")
        self.assertEqual(env["SPRING_DATASOURCE_URL"], "jdbc:postgresql://postgres:5432/${MANAGED_POSTGRES_DB}")
        self.assertEqual(manageddb.credentials(["postgresql", "redis"]),
                         {"MANAGED_POSTGRES_PASSWORD": "password", "MANAGED_POSTGRES_USER": "user",
                          "MANAGED_POSTGRES_DB": "database", "MANAGED_REDIS_PASSWORD": "password"})

    def test_mysql_is_primary_only_without_postgres(self):
        self.assertTrue(manageddb.app_env(["mysql"])["DATABASE_URL"].startswith("mysql://"))
        self.assertEqual(manageddb.app_env(["mysql"])["DB_CONNECTION"], "mysql")
        self.assertTrue(manageddb.app_env(["mongodb"])["DATABASE_URL"].startswith("mongodb://"))


class ComposeTests(unittest.TestCase):
    def doc(self, databases=("postgresql",)):
        inline, port = dockerfiles.generate({"framework": "flask"})
        single = composegen.generate_service(slug="demo", deployment=7, app_context="https://github.com/a/b.git#"
                                             + "f" * 40, port=port, dockerfile_inline=inline, env_keys=["SECRET_KEY"])
        return composegen.with_databases(single, slug="demo", deployment=7,
                                         databases=manageddb.data_services(list(databases)),
                                         app_env=manageddb.app_env(list(databases)) | {"SECRET_KEY": "nope"})

    def test_the_database_runs_next_to_the_app_and_passes_the_safety_check(self):
        doc = self.doc(("postgresql", "redis"))
        self.assertEqual(sorted(doc["services"]), ["app", "postgres", "redis"])
        app, pg = doc["services"]["app"], doc["services"]["postgres"]
        self.assertEqual(app["depends_on"], {"postgres": {"condition": "service_healthy"},
                                             "redis": {"condition": "service_healthy"}})
        self.assertEqual(app["environment"]["SECRET_KEY"], "${SECRET_KEY}", "a project variable keeps its value")
        self.assertNotIn("expose", pg, "only the app is reachable from the proxy")
        self.assertEqual(pg["cap_drop"], ["ALL"])
        self.assertEqual(pg["volumes"], [{"type": "volume", "source": "postgres-data",
                                          "target": "/var/lib/postgresql/data"}])
        self.assertEqual(doc["volumes"], {"postgres-data": {}, "redis-data": {}})
        composegen.assert_safe_service(doc)          # what the gateway checks

    def test_every_database_kind_is_accepted(self):
        for kind in manageddb.SPECS:
            with self.subTest(kind):
                self.doc((kind,))

    def test_a_tampered_document_is_refused(self):
        doc = self.doc()
        doc["services"]["postgres"]["image"] = "evil/postgres:16"
        with self.assertRaises(ComposeError):
            composegen.assert_safe_service(doc)
        doc = self.doc()
        doc["services"]["app"]["build"]["dockerfile_inline"] = "FROM x\nRUN --network=host curl x\n"
        with self.assertRaises(ComposeError):
            composegen.assert_safe_service(doc)
        doc = self.doc()
        doc["services"]["postgres"]["build"] = {"context": "https://github.com/a/b.git#" + "f" * 40,
                                                "dockerfile_inline": "FROM x\n"}
        with self.assertRaises(ComposeError, msg="only the app may use a generated Dockerfile"):
            composegen.assert_safe_service(doc)
        for key, value in (("mem_limit", "2048M"), ("cpus", 2.0)):
            doc = self.doc(("postgresql", "redis"))
            extra = dict(doc["services"]["redis"], **{key: value})
            doc["services"]["x"] = extra
            with self.assertRaises(ComposeError, msg=f"a database container keeps its image's {key}"):
                composegen.assert_safe_service(doc)


class SafeFixTests(unittest.TestCase):
    def test_only_proven_fixes(self):
        self.assertEqual(diagnosis.safe_fix(" * Running on http://0.0.0.0:5000", 8000), ("port", 5000))
        self.assertEqual(diagnosis.safe_fix("Server listening on port 8080", 3000), ("port", 8080))
        self.assertIsNone(diagnosis.safe_fix(" * Running on http://127.0.0.1:5000", 8000), "localhost: the code")
        self.assertIsNone(diagnosis.safe_fix("Uvicorn running on http://0.0.0.0:8000", 8000))
        self.assertIsNone(diagnosis.safe_fix("Running on http://0.0.0.0:5000\nlistening on port 9000", 8000),
                          "two ports: not a guess")
        self.assertEqual(diagnosis.safe_fix("ModuleNotFoundError: No module named 'sklearn.tree'", 8000, True),
                         ("package", "scikit-learn"))
        self.assertIsNone(diagnosis.safe_fix("ModuleNotFoundError: No module named 'mylib'", 8000, True))
        self.assertIsNone(diagnosis.safe_fix("ModuleNotFoundError: No module named 'pandas'", 3000, False))


class DjangoStaticRootTests(unittest.TestCase):
    """Local E2E 2026-11-18: render-examples/django sets STATIC_ROOT only "if not DEBUG" (on Render), so the
    preset's collectstatic failed the build. A new startproject has no STATIC_ROOT either."""

    def repo(self, settings):
        return {"requirements.txt": "django\ngunicorn\n", "manage.py": DJANGO_MANAGE, "mysite/__init__.py": "",
                "mysite/settings.py": settings, "mysite/wsgi.py": ""}

    def test_a_missing_or_conditional_static_root_does_not_fail_the_build(self):
        for settings in ("STATIC_URL = '/static/'\n",
                         "DEBUG = 'RENDER' not in os.environ\nif not DEBUG:\n    STATIC_ROOT = BASE_DIR / 's'\n"):
            overrides, _o, notes = auto("django", self.repo(settings))
            self.assertTrue(overrides["build_command"].startswith("python manage.py collectstatic --noinput || echo"))
            self.assertIn("STATIC_ROOT only in some cases", notes[0][0])

    def test_a_static_root_keeps_the_preset_build(self):
        overrides, _o, _n = auto("django", self.repo("STATIC_ROOT = BASE_DIR / 'staticfiles'\n"))
        self.assertNotIn("build_command", overrides)

    def test_render_guides_hostname_setting_gets_the_public_address(self):
        inline, _port = dockerfiles.generate({"framework": "django"}, host="demo.apps.codeskys.com")
        self.assertIn("RENDER_EXTERNAL_HOSTNAME=demo.apps.codeskys.com", inline)


class ChainedStartTests(unittest.TestCase):
    """Local E2E 2026-11-18: "exec python manage.py migrate && gunicorn ..." ended the container after the
    migration, so Django with a managed PostgreSQL never served a page."""

    def test_a_chained_start_command_runs_every_step(self):
        inline, _port = dockerfiles.generate({"framework": "django",
                                              "start_command": "python manage.py migrate --noinput && gunicorn mysite.wsgi"})
        cmd = json.loads(inline.strip().splitlines()[-1][4:])
        self.assertEqual(cmd, ["/bin/sh", "-c", "python manage.py migrate --noinput && gunicorn mysite.wsgi"])
        inline, _port = dockerfiles.generate({"framework": "flask", "start_command": "gunicorn app:app"})
        self.assertTrue(inline.strip().endswith('"exec gunicorn app:app"]'), "one command is still exec'd")

    def test_a_dockerfile_projects_chained_start_command_too(self):
        doc = composegen.generate_service(slug="demo", deployment=1, app_context="https://github.com/a/b.git#"
                                          + "f" * 40, port=8000, start="./migrate.sh && node server.js")
        self.assertEqual(doc["services"]["app"]["entrypoint"], ["/bin/sh", "-c", "./migrate.sh && node server.js"])


class BuildOutputTests(unittest.TestCase):
    """Local E2E 2026-11-18: digitalocean/sample-vuejs builds with "vue-cli-service build --dest _static";
    the Vue preset looked for dist/ and the build failed with "no index.html found after the build"."""

    def test_the_build_scripts_own_output_folder_is_published(self):
        for script, fw, out in (("vue-cli-service build --dest _static", "vue", "_static"),
                                ("node sammy.js; react-scripts build && mv build _static", "cra", "_static"),
                                ("vite build --outDir site", "react", "site")):
            repo = {"package.json": json.dumps({"scripts": {"build": script}}), "index.html": ""}
            overrides, _o, notes = auto(fw, repo)
            self.assertEqual(overrides.get("output_dir"), out, script)
            inline, _port = dockerfiles.generate({"framework": fw, **overrides})
            self.assertIn(f"d=/app/{out};", inline)

    def test_the_default_folder_and_a_students_own_setting_are_left_alone(self):
        repo = {"package.json": json.dumps({"scripts": {"build": "vite build"}}), "index.html": ""}
        self.assertNotIn("output_dir", auto("react", repo)[0])
        repo = {"package.json": json.dumps({"scripts": {"build": "vite build --outDir ../../etc"}})}
        self.assertNotIn("output_dir", auto("react", repo)[0], "never a folder outside the project")
        project = {"framework": "vue", "install_command": "", "build_command": "", "start_command": "",
                   "output_dir": "public_html"}
        repo = {"package.json": json.dumps({"scripts": {"build": "vue-cli-service build --dest _static"}})}
        self.assertNotIn("output_dir", projectscan.auto_settings(project, set(repo), repo.get)[0])


class ManagedDeploymentTests(AutoDeploymentTests):
    def project_creds(self):
        return self.app_conn().execute("SELECT key, value_cipher FROM managed_credentials").fetchall()

    def test_a_postgres_app_deploys_with_its_database_and_no_settings(self):
        self.app.config["MANAGED_DATABASES"] = True
        self.repo = dict(PG_FLASK)
        d, fake, logs = self.run_deploy("flask")
        self.assertEqual(d["status"], "ready", d.get("error"))
        doc = compose_sent(fake)
        self.assertEqual(sorted(doc["services"]), ["app", "postgres"])
        self.assertEqual(doc["services"]["postgres"]["image"], "postgres:16")
        self.assertIn("Databases for this deployment: postgres (postgres:16)", logs)
        rows = self.project_creds()
        self.assertEqual(sorted(r["key"] for r in rows),
                         ["MANAGED_POSTGRES_DB", "MANAGED_POSTGRES_PASSWORD", "MANAGED_POSTGRES_USER"])
        sent = {e["key"]: e["value"] for c in fake.calls if c["path"].endswith("/envs/bulk")
                for e in (c.get("json") or {}).get("data", [])}
        password = sent["MANAGED_POSTGRES_PASSWORD"]
        self.assertEqual(len(password), 32)
        self.assertNotIn(password, logs, "generated values are never logged")
        self.assertNotIn(password, json.dumps(doc), "the compose file holds references only")
        self.assertNotIn(password, rows[0]["value_cipher"], "stored encrypted")
        self.assertEqual(self.repo, PG_FLASK, "the student repository is only read")

    def test_switched_off_nothing_changes(self):
        self.repo = dict(PG_FLASK)
        d, fake, logs = self.run_deploy("flask")
        self.assertEqual(sorted(compose_sent(fake)["services"]), ["app"])
        self.assertIn("does not run a database server", logs)
        self.assertEqual(self.project_creds(), [])

    def test_switched_off_a_crash_names_the_missing_database_first(self):
        # Local E2E 2026-11-18 (fx-postgres-off): the error spoke only of start commands and ports.
        self.repo = dict(PG_FLASK)
        fake = FakeCoolify()
        fake.container_status = "exited"
        fake.app_statuses = ["starting:unknown", "running:unhealthy", "exited"]
        d, _fake, _logs = self.run_deploy("flask", fake)
        self.assertEqual(d["status"], "failed")
        self.assertIn("The app needs PostgreSQL (DATABASE_URL), which is not set up for this project", d["error"])

    def test_a_repository_with_a_privileged_compose_file_is_refused_before_anything_is_built(self):
        # Local E2E 2026-11-18 (fx-bad-compose): set to another preset, it was built from its Dockerfile.
        self.repo = {"docker-compose.yml": "services:\n  web:\n    build: .\n    privileged: true\n    ports: ['8000:8000']\n",
                     "Dockerfile": "FROM python:3.12-slim\nCMD [\"python\", \"-m\", \"http.server\"]\n"}
        d, fake, _logs = self.run_deploy("static")
        self.assertEqual(d["status"], "failed")
        self.assertIn("asks for privileged, which would give it access to the server", d["error"])
        self.assertFalse([c for c in fake.calls if c["method"] == "POST" and c["path"] == "/services"],
                         "no Coolify service is created")

    def test_a_wrong_port_is_fixed_and_deployed_again_once(self):
        self.repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP}
        fake = FakeCoolify()
        fake.sensitive = True
        fake.container_status = "exited"
        fake.app_statuses = ["starting:unknown", "exited"]
        fake.app_log_text = " * Serving Flask app 'app'\n * Running on http://0.0.0.0:5000\n"
        d, _fake, logs = self.run_deploy("flask", fake)
        self.assertEqual(d["status"], "failed", "the failure is reported, never hidden")
        self.assertIn("Automatic fix: the app listens on port 5000, so the Port is now 5000", logs)
        self.wait_all(fake)
        rows = self.app_conn().execute("SELECT number, trigger, status FROM deployments ORDER BY id").fetchall()
        self.assertEqual([(r["number"], r["trigger"]) for r in rows], [(1, "initial"), (2, "auto-retry")],
                         "exactly one automatic retry, never a loop")
        self.assertEqual(self.project()["port"], 5000)
        last = [c for c in fake.calls if c["method"] == "PATCH" and (c.get("json") or {}).get("docker_compose_raw")][-1]
        self.assertEqual(compose_sent(fake, last["json"])["services"]["app"]["expose"], ["5000"])
        self.assertEqual(rows[1]["status"], "failed", "the fake app still exits: the retry is not retried")

    def test_no_output_means_no_automatic_retry(self):
        self.repo = {"requirements.txt": "flask\n", "app.py": FLASK_APP}
        fake = FakeCoolify()
        fake.container_status = "exited"
        fake.app_statuses = ["starting:unknown", "exited"]
        d, _fake, logs = self.run_deploy("flask", fake)
        self.assertEqual(d["status"], "failed")
        self.assertNotIn("Automatic fix", logs)
        self.assertEqual(self.app_conn().execute("SELECT COUNT(*) FROM deployments").fetchone()[0], 1)

    def wait_all(self, fake):
        from unittest import mock
        from .test_coolify_readiness import PATCH
        with mock.patch(PATCH, side_effect=fake):
            self.work()


del AutoDeploymentTests          # not collected twice

if __name__ == "__main__":
    unittest.main()
