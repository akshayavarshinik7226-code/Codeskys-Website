"""Python version per project and Django entrypoints (production 2026-11-18, deployment 83:
digitalocean/sample-django pins psycopg2-binary==2.9.3, which has no package for Python 3.12, and
its project package is mysite/, not the preset's config/)."""
import json
import unittest
from unittest import mock

from kova import composegen, dockerfiles, projectscan

from .test_coolify import FakeCoolify, compose_sent
from .test_coolify_readiness import PATCH, ReadinessCase

MANAGE = ('import os, sys\n\ndef main():\n    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mysite.settings")\n'
          '    from django.core.management import execute_from_command_line\n    execute_from_command_line(sys.argv)\n')
SAMPLE_REQS = "asgiref==3.5.0\nDjango==4.0.3\ngunicorn==20.1.0\npsycopg2-binary==2.9.3\nwhitenoise==6.0.0\n"


class PythonVersionTests(unittest.TestCase):
    def check(self, files, want):
        got, why = projectscan.python_version(set(files), files.get)
        self.assertEqual(got, want, f"{files} -> {why}")
        return why

    def test_nothing_set_keeps_the_default(self):
        self.assertIn("no Python version is set", self.check({"requirements.txt": "flask\n"}, "3.12"))
        self.check({"app.py": "print(1)\n"}, "3.12")

    def test_the_projects_own_setting_wins(self):
        self.check({".python-version": "3.10.13\n"}, "3.10")
        self.check({"runtime.txt": "python-3.9.18"}, "3.9")
        self.check({"Pipfile": '[requires]\npython_version = "3.11"\n'}, "3.11")
        self.check({".python-version": "3.13\n", "requirements.txt": "psycopg2-binary==2.9.3\n"}, "3.13")
        self.check({".python-version": "3.11", "runtime.txt": "python-3.9.1"}, "3.11")

    def test_an_unoffered_version_falls_back_and_says_so(self):
        self.assertIn("does not offer", self.check({"runtime.txt": "python-3.6.15"}, "3.12"))
        self.check({".python-version": "pypy3.10\n"}, "3.12")

    def test_pyproject_ranges(self):
        cases = {">=3.8,<3.11": "3.10", ">=3.13": "3.13", "^3.9": "3.12", "~3.10": "3.10", ">=3.9, <3.12": "3.11",
                 ">= 3.10 < 3.12": "3.11", "==3.11.*": "3.11", "~=3.10": "3.12", "~=3.10.4": "3.10",
                 "!=3.12.*,>=3.9": "3.11", "<=3.10": "3.10", "<3.11.4": "3.10", ">=2.7": "3.12",
                 "3.10 || 3.11": "3.12", "nonsense": "3.12"}
        for spec, want in cases.items():
            with self.subTest(spec=spec):
                self.check({"pyproject.toml": f'[project]\nname = "x"\nrequires-python = "{spec}"\n'}, want)
        self.check({"pyproject.toml": '[tool.poetry.dependencies]\npython = "^3.10"\n'}, "3.12")

    def test_old_exact_pins_lower_the_version_only_as_far_as_needed(self):
        why = self.check({"requirements.txt": SAMPLE_REQS}, "3.10")
        self.assertIn("psycopg2-binary==2.9.3", why)
        self.check({"requirements.txt": "numpy==1.24.4\npandas==2.0.3\n"}, "3.11")
        self.check({"requirements.txt": "numpy==1.26.4\npandas==2.2.2\nscikit-learn==1.5.0\n"}, "3.12")
        self.check({"requirements.txt": "Pillow==9.0.0\n"}, "3.10")
        self.check({"requirements.txt": "scipy==1.5.4\n"}, "3.9")
        # Ranges, extras, comments and environment markers.
        self.check({"requirements.txt": "numpy>=1.20\npandas<2\n"}, "3.12")
        self.check({"requirements.txt": "psycopg2-binary[foo]==2.9.3  # db\n"}, "3.10")
        self.check({"requirements.txt": 'numpy==1.21.0; python_version < "3.10"\nnumpy==1.26.4\n'}, "3.12")

    def test_a_pin_never_goes_below_what_another_pin_or_the_project_needs(self):
        why = self.check({"requirements.txt": "Django==6.0\nnumpy==1.24.4\n"}, "3.12")
        self.assertIn("needs Python 3.12 or newer", why)
        self.check({"pyproject.toml": 'requires-python = ">=3.12"\n', "requirements.txt": "numpy==1.24.4\n"}, "3.12")
        self.check({"requirements.txt": "Django==5.0.1\npsycopg2-binary==2.9.3\n"}, "3.10")


class DockerfileImageTests(unittest.TestCase):
    PROJECT = {"framework": "flask", "start_command": "", "port": 8000}

    def test_the_default_image_is_unchanged(self):
        text, _ = dockerfiles.generate(self.PROJECT)
        self.assertIn("FROM python:3.12-slim-bookworm\n", text)

    def test_the_app_user_owns_the_project_folder(self):
        # Staging 2026-11-18 (digitalocean/sample-django): collectstatic, run as the app user, could not
        # create /app/staticfiles because /app itself belonged to root.
        lines = dockerfiles.generate({"framework": "django", "start_command": "gunicorn mysite.wsgi", "port": 8000})[0]
        lines = lines.splitlines()
        chown = lines.index('RUN ["/bin/sh", "-c", "chown 10001:10001 /app"]')
        self.assertLess(lines.index("WORKDIR /app"), chown)
        self.assertLess(chown, lines.index("USER 10001"))
        self.assertLess(lines.index("USER 10001"), lines.index('RUN ["/bin/sh", "-c", "python manage.py collectstatic --noinput"]'))

    def test_each_offered_version_is_an_approved_image(self):
        for v in projectscan.PYTHON_VERSIONS:
            with self.subTest(v=v):
                text, _ = dockerfiles.generate(self.PROJECT, python=v)
                self.assertIn(f"FROM python:{v}-slim-bookworm\n", text)
                self.assertEqual(composegen._inline_problem(composegen.compose_escape(text)), "")
        self.assertEqual(set(projectscan.PYTHON_VERSIONS), set(dockerfiles.PYTHON_IMAGES))
        with self.assertRaises(dockerfiles.DockerfileError):
            dockerfiles.generate(self.PROJECT, python="3.7")

    def test_node_and_static_projects_ignore_the_python_version(self):
        for fw in ("node", "nextjs", "nestjs", "static", "cra", "react", "vue", "angular", "svelte", "astro", "nuxt", "gatsby"):
            with self.subTest(fw=fw):
                self.assertNotIn("python:", dockerfiles.generate({"framework": fw, "port": 3000}, python="3.10")[0])

    def test_django_gets_its_public_address_as_a_default_only(self):
        p = {"framework": "django", "start_command": "gunicorn mysite.wsgi -b 0.0.0.0:8000", "port": 8000}
        text, _ = dockerfiles.generate(p, host="shop.apps.example.com")
        self.assertIn("DJANGO_ALLOWED_HOSTS=shop.apps.example.com,localhost,127.0.0.1", text)
        self.assertIn("CSRF_TRUSTED_ORIGINS=https://shop.apps.example.com", text)
        self.assertEqual(composegen._inline_problem(composegen.compose_escape(text)), "")
        self.assertNotIn("ALLOWED_HOSTS", dockerfiles.generate(p, host="bad host;rm")[0])
        self.assertNotIn("ALLOWED_HOSTS", dockerfiles.generate(self.PROJECT, host="shop.apps.example.com")[0])

    def test_the_service_document_carries_the_version_and_passes_the_gateway_checks(self):
        p = {"framework": "django", "repo_url": "https://github.com/acme/shop", "root_dir": "", "port": 8000,
             "slug": "shop", "limits_memory": "512M", "limits_cpus": "0.5", "start_command": "",
             "install_command": "", "build_command": "", "output_dir": "", "node_version": "20.x"}
        doc = composegen.for_service(p, {"id": 3, "commit_sha": "a" * 40}, python="3.10", host="shop.apps.example.com")
        composegen.assert_safe_service(json.loads(json.dumps(doc)))
        self.assertIn("FROM python:3.10-slim-bookworm", doc["services"]["app"]["build"]["dockerfile_inline"])


class DjangoStartTests(unittest.TestCase):
    def start(self, files):
        return projectscan.django_start(set(files), files.get)

    def test_the_settings_package_from_manage_py(self):
        files = {"manage.py": MANAGE, "mysite/settings.py": "", "mysite/wsgi.py": "", "mysite/asgi.py": ""}
        self.assertEqual(self.start(files), "gunicorn mysite.wsgi -b 0.0.0.0:8000")
        files["manage.py"] = MANAGE.replace("mysite.settings", "mysite.settings.production")
        self.assertEqual(self.start(files), "gunicorn mysite.wsgi -b 0.0.0.0:8000")

    def test_channels_projects_and_asgi_only_projects_use_uvicorn(self):
        files = {"manage.py": MANAGE, "mysite/wsgi.py": "", "mysite/asgi.py": "", "requirements.txt": "Django\nchannels\n"}
        self.assertEqual(self.start(files), "uvicorn mysite.asgi:application --host 0.0.0.0 --port 8000")
        self.assertEqual(self.start({"manage.py": MANAGE, "mysite/asgi.py": ""}),
                         "uvicorn mysite.asgi:application --host 0.0.0.0 --port 8000")

    def test_without_manage_py_only_one_unambiguous_folder(self):
        self.assertEqual(self.start({"core/settings.py": "", "core/wsgi.py": ""}), "gunicorn core.wsgi -b 0.0.0.0:8000")
        self.assertIsNone(self.start({"a/settings.py": "", "a/wsgi.py": "", "b/settings.py": "", "b/wsgi.py": ""}))
        self.assertIsNone(self.start({"manage.py": MANAGE}), "manage.py names a package that is not there")

    def test_the_preset_is_kept_when_it_already_fits(self):
        files = {"manage.py": MANAGE.replace("mysite", "config"), "config/wsgi.py": ""}
        self.assertIsNone(projectscan.entry_start("django", set(files), files.get))
        files = {"manage.py": MANAGE, "mysite/wsgi.py": ""}
        self.assertEqual(projectscan.entry_start("django", set(files), files.get), "gunicorn mysite.wsgi -b 0.0.0.0:8000")


class DjangoDeploymentTests(ReadinessCase):
    """The digitalocean/sample-django shape deployed against the mocked Coolify."""

    def setUp(self):
        super().setUp()
        self.repo = {"manage.py": MANAGE, "mysite/__init__.py": "", "mysite/settings.py": "", "mysite/wsgi.py": "",
                     "mysite/asgi.py": "", "mysite/urls.py": "", "requirements.txt": SAMPLE_REQS}
        self.app.config["GIT_LOOKUPS"] = True
        for target, fn in (("kova.buildpolicy.fetch_file", lambda repo, sha, path, **k: self.repo.get(path)),
                           ("kova.buildpolicy.repository_files", lambda *a, **k: set(self.repo))):
            patcher = mock.patch(target, side_effect=fn)
            patcher.start()
            self.addCleanup(patcher.stop)
        resolve = mock.patch("kova.engine.resolve_commit", return_value=("f" * 40, "sample"))
        resolve.start()
        self.addCleanup(resolve.stop)

    def test_entrypoint_python_version_and_allowed_hosts_come_from_the_project(self):
        fake = FakeCoolify()
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.create(framework="django").get_json()["deployment_id"])
        self.assertEqual(d["status"], "ready", d.get("error"))
        p = self.app_conn().execute("SELECT start_command FROM projects").fetchone()
        self.assertEqual(p["start_command"], "gunicorn mysite.wsgi -b 0.0.0.0:8000")
        inline = compose_sent(fake)["services"]["app"]["build"]["dockerfile_inline"]
        self.assertIn("FROM python:3.10-slim-bookworm", inline)
        self.assertIn("DJANGO_ALLOWED_HOSTS=web-app.apps.example.com,", inline)
        logs = "\n".join(self.logs(d["id"]))
        self.assertIn("Python 3.10: psycopg2-binary==2.9.3 has no ready-made package for newer Python.", logs)
        self.assertEqual(self.repo["requirements.txt"], SAMPLE_REQS, "the repository is only read")

    def test_a_django_400_is_not_reported_as_live(self):
        self.probe = lambda url, base="": (True, "HTTP 400")
        with mock.patch(PATCH, side_effect=FakeCoolify()):
            d = self.wait(self.create(framework="django").get_json()["deployment_id"])
        self.assertEqual(d["status"], "failed")
        self.assertIn("Django refused the address", d["error"])
        self.assertIn("ALLOWED_HOSTS", d["error"])

    def test_a_400_from_another_framework_still_counts_as_an_answer(self):
        self.repo = {"app.py": "from flask import Flask\napp = Flask(__name__)\n", "requirements.txt": "flask\n"}
        self.probe = lambda url, base="": (True, "HTTP 400")
        with mock.patch(PATCH, side_effect=FakeCoolify()):
            d = self.wait(self.create(framework="flask").get_json()["deployment_id"])
        self.assertEqual(d["status"], "ready", d.get("error"))
