"""Signed GitHub push and pull_request deliveries start pipelines (codeskys.yml), and fork PRs never do."""
import json

from kova.db import connect

from .test_platform import PlatformCase
from .test_providers import gh_sig

YAML = """
version: 1
on: {push: {branches: [main]}, pull_request: {branches: [main]}}
jobs:
  test: {image: python:3.12-alpine, run: ["true"]}
  production: {needs: [test], deploy: true}
"""


class PipelineWebhooks(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(PIPELINES_RUNNER_URL="http://127.0.0.1:9", PIPELINES_RUNNER_TOKEN="t" * 32,
                               PIPELINE_IMAGES="python:3.12-alpine")
        self.as_student()
        self.create(deploy=False)
        self.assertEqual(self.call("put", "/api/projects/web-app/pipelines/config", {"yaml": YAML}).status_code, 200)
        self.conn = self.app_conn()
        row = self.conn.execute("SELECT hook_token, webhook_secret FROM projects WHERE slug='web-app'").fetchone()
        self.hook, self.secret = row["hook_token"], row["webhook_secret"]
        self.anon = self.app.test_client()

    def deliver(self, event, payload, delivery):
        body = json.dumps(payload).encode()
        return self.anon.post(f"/api/hooks/github/{self.hook}", data=body, headers={
            "Content-Type": "application/json", "X-GitHub-Event": event, "X-GitHub-Delivery": delivery,
            "X-Hub-Signature-256": gh_sig(self.secret, body)}).get_json()

    def pr(self, action="opened", fork=False, delivery="p1"):
        head_repo = "someone/web-app" if fork else "acme/web-app"
        return self.deliver("pull_request", {"action": action, "number": 7, "pull_request": {
            "head": {"ref": "feature", "sha": "b" * 40, "repo": {"full_name": head_repo}},
            "base": {"ref": "main", "repo": {"full_name": "acme/web-app"}}}}, delivery)

    def test_push_starts_the_pipeline_instead_of_deploying(self):
        r = self.deliver("push", {"ref": "refs/heads/main", "after": "a" * 40, "head_commit": {"id": "a" * 40, "message": "x"}}, "d1")
        self.assertEqual(r["message"], "Pipeline started.")
        run = self.conn.execute("SELECT trigger, branch, commit_sha FROM pipeline_runs WHERE id = ?", (r["pipeline_run_id"],)).fetchone()
        self.assertEqual(tuple(run), ("github-push", "main", "a" * 40))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM deployments").fetchone()[0], 0)

    def test_pull_request_runs_without_production_deploys(self):
        r = self.pr()
        self.assertEqual(r["message"], "Pipeline started.", r)
        jobs = dict(self.conn.execute("SELECT name, status FROM pipeline_jobs").fetchall())
        self.assertEqual(jobs["production"], "skipped")
        run = self.conn.execute("SELECT trigger, pr_number, branch FROM pipeline_runs").fetchone()
        self.assertEqual(tuple(run), ("pull_request", 7, "feature"))
        self.assertIn("Duplicate", self.pr()["message"])                               # same delivery id

    def test_fork_and_closed_pull_requests_do_not_run(self):
        self.assertIn("forks", self.pr(fork=True, delivery="p2")["message"])
        self.assertIn("Ignored", self.pr(action="closed", delivery="p3")["message"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM pipeline_runs").fetchone()[0], 0)
