"""Infrastructure consoles (kova.infra): the edge request log and its detection rules, the read-only database studio
and the build runners report, with the project's access rules."""
import os
import sqlite3
import tempfile

from kova import infra
from .test_projectdata import ProjectDataCase

SITE = {"index.html": "<h1>Edge</h1>", "about.html": "<p>about</p>"}


def sqlite_bytes() -> bytes:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE teams (id INTEGER PRIMARY KEY, name TEXT NOT NULL);"
                       "CREATE TABLE players (id INTEGER PRIMARY KEY, team_id INTEGER REFERENCES teams(id), name TEXT);"
                       "CREATE INDEX idx_players_team ON players(team_id);"
                       "INSERT INTO teams (name) VALUES ('red'), ('blue');"
                       "INSERT INTO players (team_id, name) VALUES (1, 'a'), (1, 'b'), (2, 'c');")
    conn.commit()
    conn.close()
    with open(path, "rb") as fh:
        data = fh.read()
    os.unlink(path)
    return data


class DetectionTests(ProjectDataCase):
    def test_rules_match_attacks_and_not_normal_paths(self):
        self.assertEqual(infra.signals_for("/index.html", "q=shoes", "Mozilla/5.0"), [])
        self.assertIn("traversal", infra.signals_for("/../../etc/passwd", "", ""))
        self.assertIn("traversal", infra.signals_for("/x", "f=%2e%2e%2fetc", ""))
        self.assertIn("probe", infra.signals_for("/.env", "", ""))
        self.assertIn("probe", infra.signals_for("/wp-login.php", "", ""))
        self.assertIn("sqli", infra.signals_for("/item", "id=1%20UNION%20SELECT%20password", ""))
        self.assertIn("xss", infra.signals_for("/s", "q=<script>alert(1)</script>", ""))
        self.assertEqual(infra.signals_for("/", "", "sqlmap/1.7"), ["scanner"])

    def test_client_addresses_are_masked(self):
        self.assertEqual(infra.mask_client("8.8.4.77"), ("8.8.4.x", "public"))
        self.assertEqual(infra.mask_client("127.0.0.1"), ("127.0.0.x", "loopback"))
        self.assertEqual(infra.mask_client("10.1.2.3")[1], "private")
        self.assertTrue(infra.mask_client("2001:db8::1")[0].endswith("::/64"))


class EdgeTests(ProjectDataCase):
    def test_served_requests_are_logged_and_reported(self):
        slug = self.deploy(SITE)
        self.assertEqual(self.client.get(f"/live/{slug}/").status_code, 200)
        self.client.get(f"/live/{slug}/about")
        self.client.get(f"/live/{slug}/.env")
        self.client.get(f"/live/{slug}/x", query_string={"id": "1 UNION SELECT 1"}, headers={"User-Agent": "sqlmap/1.7"})
        e = self.client.get(f"/api/projects/{slug}/edge?range=1h").get_json()
        self.assertEqual(e["serving"]["mode"], "codeskys")
        self.assertEqual(e["totals"]["requests"], 4)
        self.assertEqual(e["totals"]["errors_4xx"], 2)
        self.assertIsNotNone(e["totals"]["p95_ms"])
        self.assertEqual(sum(b["requests"] for b in e["series"]), 4)
        self.assertEqual(len(e["series"]), 60)
        self.assertTrue(all(r["client"].endswith(".x") or "::" in r["client"] for r in e["recent"]))
        s = self.client.get(f"/api/projects/{slug}/security?range=24h").get_json()
        rules = {r["rule"]: r["count"] for r in s["rules"]}
        self.assertEqual(rules["probe"], 1)
        self.assertEqual(rules["sqli"], 1)
        self.assertEqual(rules["scanner"], 1)
        self.assertEqual(s["totals"]["events"], 2)
        self.assertFalse(s["firewall"]["available"])
        self.assertTrue(all(ev["blocked"] is False for ev in s["events"]))
        self.assertTrue(s["headers"])

    def test_other_people_cannot_read_the_log(self):
        slug = self.deploy(SITE)
        other = self.other_client()
        self.assertEqual(other.get(f"/api/projects/{slug}/edge").status_code, 404)
        self.assertEqual(other.get(f"/api/projects/{slug}/security").status_code, 404)
        self.assertEqual(other.get(f"/api/projects/{slug}/runners").status_code, 404)

    def test_retention_keeps_recent_rows(self):
        slug = self.deploy(SITE)
        self.client.get(f"/live/{slug}/")
        infra.flush(self.app.config["DATABASE"])
        from kova.db import connect
        conn = connect(self.app.config["DATABASE"])
        conn.execute("UPDATE edge_requests SET ts = '2000-01-01T00:00:00.000+00:00'")
        conn.commit()
        self.client.get(f"/live/{slug}/")
        infra.flush(self.app.config["DATABASE"])
        infra.sweep(conn, self.app.config)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM edge_requests").fetchone()[0], 1)
        conn.close()


class StudioTests(ProjectDataCase):
    def setUp(self):
        super().setUp()
        self.slug = self.deploy({"index.html": "<h1>db</h1>", "data/app.db": sqlite_bytes(), "data/fake.db": "not a database" * 20})

    def test_sqlite_files_are_listed_by_content(self):
        d = self.client.get(f"/api/projects/{self.slug}/studio").get_json()
        self.assertEqual([f["path"] for f in d["files"]], ["data/app.db"])
        self.assertTrue(d["can_query"])

    def test_schema_has_tables_keys_indexes_and_counts(self):
        s = self.client.get(f"/api/projects/{self.slug}/studio/schema?path=data/app.db").get_json()
        t = {x["name"]: x for x in s["tables"]}
        self.assertEqual(t["players"]["rows"], 3)
        self.assertEqual(t["players"]["foreign_keys"][0]["table"], "teams")
        self.assertEqual(t["players"]["indexes"][0]["columns"], ["team_id"])
        self.assertTrue(next(c for c in t["teams"]["columns"] if c["name"] == "id")["pk"])

    def query(self, sql):
        return self.client.post(f"/api/projects/{self.slug}/studio/query", json={"path": "data/app.db", "sql": sql},
                                headers={"X-CSRF-Token": self.csrf()})

    def test_select_runs_and_returns_a_plan(self):
        r = self.query("SELECT t.name, COUNT(*) n FROM players p JOIN teams t ON t.id = p.team_id GROUP BY t.name ORDER BY n DESC")
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["columns"], ["name", "n"])
        self.assertEqual(body["rows"][0], ["red", 2])
        self.assertTrue(body["plan"])

    def test_writes_attach_and_pragma_changes_are_refused(self):
        for sql in ("DELETE FROM players", "INSERT INTO teams (name) VALUES ('x')", "DROP TABLE teams",
                    "ATTACH DATABASE 'x.db' AS x", "PRAGMA user_version = 5", "CREATE TABLE z (a)"):
            r = self.query(sql)
            self.assertEqual(r.status_code, 400, sql)
        self.assertEqual(self.query("SELECT COUNT(*) FROM players").get_json()["rows"], [[3]])

    def test_runaway_query_is_stopped(self):
        r = self.query("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c")
        self.assertEqual(r.status_code, 400)
        self.assertIn("stopped", r.get_json()["error"])

    def test_viewers_cannot_query(self):
        other = self.other_client("viewer", self.slug)
        self.assertFalse(other.get(f"/api/projects/{self.slug}/studio").get_json()["can_query"])
        r = other.post(f"/api/projects/{self.slug}/studio/query", json={"path": "data/app.db", "sql": "SELECT 1"},
                       headers={"X-CSRF-Token": self.csrf(other)})
        self.assertEqual(r.status_code, 404)


class RunnerTests(ProjectDataCase):
    def test_runner_report_has_deployments_queue_and_stages(self):
        slug = self.deploy(SITE)
        r = self.client.get(f"/api/projects/{slug}/runners").get_json()
        self.assertEqual(len(r["deployments"]), 1)
        self.assertTrue(any(q["kind"] == "deploy" for q in r["queue"]))
        self.assertIn({x["id"] for x in r["runners"]} >= {"deploy-worker", "pipelines", "functions"}, (True,))
        dep = str(r["deployments"][0]["id"])
        self.assertTrue(r["stages"].get(dep))
