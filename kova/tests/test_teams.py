"""Teams, project sharing and invitations: every role boundary, cross-tenant refusals and plan limits."""
from kova.db import connect
from kova.users import create_user

from .base import STUDENT
from .test_platform import PlatformCase

PW = "member-pass-123456"


class _Base(PlatformCase):
    def setUp(self):
        super().setUp()
        conn = connect(self.app.config["DATABASE"])
        self.ids = {n: create_user(conn, f"{n}@example.test", n.title(), PW, role="student")
                    for n in ("vic", "dev", "adm", "out")}
        conn.close()
        self.clients = {}
        for n in self.ids:
            c = self.app.test_client()
            self.login(f"{n}@example.test", PW, client=c)
            self.clients[n] = c
        self.as_student()
        r = self.create(deploy=False)
        self.assertEqual(r.status_code, 201, r.get_json())

    def req(self, who, method, path, payload=None):
        c = self.client if who == "owner" else self.clients[who]
        return getattr(c, method)(path, json=payload or {}, headers={"X-CSRF-Token": self.csrf(c)})

    def share(self, who, role, via="owner"):
        r = self.req(via, "post", "/api/projects/web-app/members", {"email": f"{who}@example.test", "role": role})
        self.assertEqual(r.status_code, 201, r.get_json())
        inv = self.req(who, "get", "/api/invites").get_json()["invitations"]
        self.assertEqual(len(inv), 1)
        self.assertEqual(self.req(who, "post", f"/api/invites/{inv[0]['id']}/accept").status_code, 200)
        return r.get_json()["invitation"]


class Sharing(_Base):
    def test_outsider_sees_nothing(self):
        for path in ("/api/projects/web-app", "/api/projects/web-app/members", "/api/projects/web-app/env",
                     "/api/projects/web-app/databases", "/api/projects/web-app/storage",
                     "/api/projects/web-app/functions", "/api/projects/web-app/monitoring",
                     "/api/projects/web-app/webhooks", "/api/projects/web-app/forms"):
            self.assertEqual(self.req("out", "get", path).status_code, 404, path)
        self.assertEqual(self.req("out", "get", "/api/projects").get_json()["projects"], [])
        self.assertEqual(self.req("out", "post", "/api/projects/web-app/deploy").status_code, 404)

    def test_viewer_reads_but_cannot_change_or_see_secrets(self):
        r = self.call("post", "/api/projects/web-app/env", {"key": "API_KEY", "value": "s3cret-value", "secret": True})
        self.assertIn(r.status_code, (200, 201), r.get_json())
        env_id = self.client.get("/api/projects/web-app/env").get_json()["env"][0]["id"]
        self.share("vic", "viewer")
        p = self.req("vic", "get", "/api/projects/web-app").get_json()["project"]
        self.assertEqual(p["my_role"], "viewer")
        self.assertIsNone(p["hooks"])                                  # the deploy hook URL can start deployments
        self.assertTrue(p["shared"])
        self.assertEqual([x["slug"] for x in self.req("vic", "get", "/api/projects").get_json()["projects"]], ["web-app"])
        self.assertNotIn("s3cret-value", self.req("vic", "get", "/api/projects/web-app/env").get_data(as_text=True))
        self.assertEqual(self.req("vic", "get", f"/api/projects/web-app/env/{env_id}/reveal").status_code, 404)
        for method, path, body in (("post", "/api/projects/web-app/deploy", {}),
                                   ("patch", "/api/projects/web-app", {"description": "x"}),
                                   ("post", "/api/projects/web-app/env", {"key": "A", "value": "b"}),
                                   ("post", "/api/projects/web-app/members", {"email": "out@example.test"}),
                                   ("delete", "/api/projects/web-app", {"confirm": "web-app"})):
            self.assertEqual(self.req("vic", method, path, body).status_code, 404, path)

    def test_developer_deploys_but_cannot_delete_or_share(self):
        self.share("dev", "developer")
        r = self.req("dev", "post", "/api/projects/web-app/deploy")
        self.assertEqual(r.status_code, 201, r.get_json())
        dep = self.wait(r.get_json()["deployment"]["id"])
        self.assertEqual(self.req("dev", "get", f"/api/deployments/{dep['id']}").status_code, 200)
        self.assertEqual(self.req("out", "get", f"/api/deployments/{dep['id']}").status_code, 404)
        self.assertEqual([d["id"] for d in self.req("dev", "get", "/api/deployments").get_json()["deployments"]],
                         [dep["id"]])
        self.assertNotEqual(self.req("dev", "get", "/api/projects/web-app").get_json()["project"]["hooks"], None)
        self.assertEqual(self.req("dev", "delete", "/api/projects/web-app", {"confirm": "web-app"}).status_code, 404)
        self.assertEqual(self.req("dev", "post", "/api/projects/web-app/members",
                                  {"email": "out@example.test", "role": "viewer"}).status_code, 404)
        self.assertEqual(self.req("dev", "post", "/api/projects/web-app/transfer",
                                  {"email": "dev@example.test"}).status_code, 404)

    def test_admin_shares_but_cannot_grant_admin_or_transfer(self):
        self.share("adm", "admin")
        self.assertEqual(self.req("adm", "post", "/api/projects/web-app/members",
                                  {"email": "out@example.test", "role": "admin"}).status_code, 422)
        self.share("vic", "viewer", via="adm")
        self.assertEqual(self.req("adm", "patch", f"/api/projects/web-app/members/{self.ids['vic']}",
                                  {"role": "developer"}).status_code, 200)
        self.assertEqual(self.req("adm", "post", "/api/projects/web-app/transfer",
                                  {"email": "adm@example.test"}).status_code, 404)
        self.assertEqual(self.req("adm", "patch", f"/api/projects/web-app/members/{self.ids['adm']}",
                                  {"role": "viewer"}).status_code, 403)

    def test_revocation_removes_access_immediately(self):
        self.share("dev", "developer")
        self.assertEqual(self.req("dev", "get", "/api/projects/web-app").status_code, 200)
        self.assertEqual(self.call("delete", f"/api/projects/web-app/members/{self.ids['dev']}").status_code, 200)
        self.assertEqual(self.req("dev", "get", "/api/projects/web-app").status_code, 404)
        actions = [a["action"] for a in self.client.get("/api/projects/web-app/activity").get_json().get("activity", [])]
        self.assertIn("project.member_removed", actions)

    def test_invitations_bind_to_the_invited_email_and_expire(self):
        inv = self.call("post", "/api/projects/web-app/members", {"email": "vic@example.test", "role": "viewer"}).get_json()
        token = inv["invitation"]["link"].rsplit("/", 1)[1]
        self.assertEqual(self.req("out", "post", "/api/invites/accept", {"token": token}).status_code, 403)
        self.assertEqual(self.req("out", "post", f"/api/invites/{inv['invitation']['id']}/accept").status_code, 404)
        self.assertEqual(self.req("out", "post", "/api/invites/accept", {"token": "x" * 43}).status_code, 404)
        conn = self.app_conn()
        conn.execute("UPDATE invitations SET expires_at = '2000-01-01T00:00:00+00:00'")
        conn.commit()
        self.assertEqual(self.req("vic", "post", "/api/invites/accept", {"token": token}).status_code, 403)
        self.assertEqual(self.req("vic", "get", "/api/projects/web-app").status_code, 404)
        stored = conn.execute("SELECT token_hash FROM invitations").fetchone()[0]
        self.assertNotIn(token, stored)

    def test_free_plan_member_limit(self):
        for n in ("vic", "dev", "adm"):
            self.assertEqual(self.call("post", "/api/projects/web-app/members",
                                       {"email": f"{n}@example.test", "role": "viewer"}).status_code, 201)
        r = self.call("post", "/api/projects/web-app/members", {"email": "out@example.test", "role": "viewer"})
        self.assertEqual(r.status_code, 402)
        self.assertEqual(self.client.get("/api/projects/web-app/members").get_json()["member_limit"], 3)


class Teams(_Base):
    def test_team_projects_are_shared_with_team_roles(self):
        t = self.call("post", "/api/teams", {"name": "Capstone A"}).get_json()["team"]
        r = self.call("post", f"/api/teams/{t['id']}/invites", {"email": "dev@example.test", "role": "developer"})
        self.assertEqual(r.status_code, 201)
        inv = self.req("dev", "get", "/api/invites").get_json()["invitations"][0]
        self.assertEqual(inv["team"], "Capstone A")
        self.req("dev", "post", f"/api/invites/{inv['id']}/accept")
        self.assertEqual(self.req("dev", "get", "/api/projects/web-app").status_code, 404)    # not in the team yet
        self.assertEqual(self.call("post", "/api/projects/web-app/team", {"team_id": t["id"]}).status_code, 200)
        self.assertEqual(self.req("dev", "get", "/api/projects/web-app").get_json()["project"]["my_role"], "developer")
        self.assertEqual(self.req("dev", "get", f"/api/teams/{t['id']}").get_json()["invitations"], [])
        self.assertEqual(self.req("out", "get", f"/api/teams/{t['id']}").status_code, 404)
        # a team member cannot move their own project into a team they are not admin of
        self.assertEqual(self.req("dev", "delete", f"/api/teams/{t['id']}").status_code, 404)
        # leaving the team removes access
        self.assertEqual(self.req("dev", "delete", f"/api/teams/{t['id']}/members/{self.ids['dev']}").status_code, 200)
        self.assertEqual(self.req("dev", "get", "/api/projects/web-app").status_code, 404)
        # deleting the team keeps the project with its owner
        self.assertEqual(self.call("delete", f"/api/teams/{t['id']}").status_code, 200)
        self.assertIsNone(self.client.get("/api/projects/web-app").get_json()["project"]["team_id"])

    def test_owner_cannot_be_removed_and_only_owner_manages_admins(self):
        t = self.call("post", "/api/teams", {"name": "Ops"}).get_json()["team"]
        for n, role in (("adm", "admin"), ("dev", "developer")):
            self.call("post", f"/api/teams/{t['id']}/invites", {"email": f"{n}@example.test", "role": role})
            inv = self.req(n, "get", "/api/invites").get_json()["invitations"][0]
            self.req(n, "post", f"/api/invites/{inv['id']}/accept")
        self.assertEqual(self.req("adm", "delete", f"/api/teams/{t['id']}/members/{self.student_id}").status_code, 409)
        self.assertEqual(self.req("adm", "patch", f"/api/teams/{t['id']}/members/{self.ids['dev']}",
                                  {"role": "admin"}).status_code, 422)
        self.assertEqual(self.req("adm", "patch", f"/api/teams/{t['id']}/members/{self.ids['dev']}",
                                  {"role": "viewer"}).status_code, 200)
        self.assertEqual(self.req("dev", "post", f"/api/teams/{t['id']}/invites",
                                  {"email": "out@example.test", "role": "viewer"}).status_code, 404)
        # a team admin cannot attach someone else's project
        self.assertEqual(self.req("adm", "post", "/api/projects/web-app/team", {"team_id": t["id"]}).status_code, 404)

    def test_student_cannot_attach_a_project_to_someone_elses_team(self):
        t = self.req("out", "post", "/api/teams", {"name": "Not yours"}).get_json()["team"]
        self.assertEqual(self.call("post", "/api/projects/web-app/team", {"team_id": t["id"]}).status_code, 404)
        self.assertEqual(STUDENT[0], self.client.get("/api/auth/me").get_json()["user"]["email"])
