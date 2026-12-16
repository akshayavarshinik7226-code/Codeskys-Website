import unittest
from kova import projectscan, buildpolicy

class NestedPythonEntry(unittest.TestCase):
    def test_nested_source_layout(self):
        files = {'requirements.txt':'fastapi\nuvicorn', 'backend/app/__init__.py':'', 'backend/app/api/main.py':'from fastapi import FastAPI\napp=FastAPI()', 'scripts/check.py':'import app'}
        start = projectscan.entry_start('fastapi', set(files), files.get)
        self.assertEqual(start, 'uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --app-dir backend')
        settings = {'framework':'fastapi','start':start,'install':'pip install -r requirements.txt'}
        self.assertEqual(buildpolicy.entrypoint_problem({'root_dir':''}, settings, set(files)), '')
        self.assertTrue(buildpolicy.entrypoint_problem({'root_dir':''}, settings, set(files)-{'backend/app/api/main.py'}))
        self.assertNotIn('app', projectscan.python_imports(set(files), files.get))
    def test_root_preferred(self):
        files = {'main.py':'app=FastAPI()', 'backend/app/api/main.py':'app=FastAPI()'}
        self.assertIsNone(projectscan.entry_start('fastapi', set(files), files.get))
    def test_nested_flask(self):
        files = {'src/siteapp/__init__.py':'', 'src/siteapp/web/main.py':'app=Flask(__name__)'}
        start = projectscan.entry_start('flask', set(files), files.get)
        self.assertEqual(start, 'gunicorn siteapp.web.main:app -b 0.0.0.0:8000 --pythonpath src')
        self.assertIn('src/siteapp/web/main.py', buildpolicy.required_files('', start)[0][1])
    def test_excluded_dirs(self):
        files = {'tests/deep/main.py':'app=FastAPI()', 'dist/deep/main.py':'app=FastAPI()'}
        self.assertIsNone(projectscan.entry_start('fastapi', set(files), files.get))
