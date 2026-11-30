"""Teams, project sharing and invitations.

Roles, lowest to highest: ``viewer`` (read everything except secrets, change nothing), ``developer``
(deploy, settings, environment variables, domains, databases, storage, functions), ``admin`` (also
delete data resources and the project, rotate the deploy hook, share the project) and ``owner`` (the
project's ``owner_id``; also transfer and move it into a team). Platform administrators count as owner.

A person's role on a project is the highest of: owner, a direct project membership, and their
membership of the team the project belongs to. Everyone else gets "Project not found" — the same answer
as for a project that does not exist, so slugs of other people's projects are not confirmed.

Invitations are by email address, expire after seven days and can only be accepted by the signed-in
account with that (verified at sign-up) address. The token is shown once and stored hashed.
Plan limits on members are enforced here and reported by the API (``member_limit``); billing, project
counts and quotas stay with the project's owner.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request

from .auth import current_user, login_required
from .db import audit, get_db, utcnow
from .ratelimit import rate_limit

bp = Blueprint("teams", __name__, url_prefix="/api")

ROLES = ("viewer", "developer", "admin", "owner")
RANK = {r: i for i, r in enumerate(ROLES)}
GRANTABLE = ("viewer", "developer", "admin")
INVITE_DAYS = 7
TEAMS_PER_USER = 20
MEMBER_LIMIT_FREE = 3          # people besides the owner, per team or per shared project
MEMBER_LIMIT_PAID = 50


def _err(message, code=400):
    return jsonify(error=message), code


def at_least(role, need) -> bool:
    return role is not None and RANK[role] >= RANK[need]


def method_need() -> str:
    return "viewer" if request.method in ("GET", "HEAD", "OPTIONS") else "developer"


def project_role(db, user, project) -> str | None:
    if user is None or project is None:
        return None
    if user["role"] == "admin" or project["owner_id"] == user["id"]:
        return "owner"
    best = None
    row = db.execute("SELECT role FROM project_members WHERE project_id = ? AND user_id = ?",
                     (project["id"], user["id"])).fetchone()
    if row:
        best = row["role"]
    team_id = project["team_id"] if "team_id" in project.keys() else None
    if team_id:
        row = db.execute("SELECT role FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user["id"])).fetchone()
        if row:
            r = "admin" if row["role"] == "owner" else row["role"]       # team owner is admin of team projects
            best = r if best is None or RANK[r] > RANK[best] else best
    if best is None:
        from .institutions import reviews_project
        if reviews_project(db, user["id"], project["id"]):
            best = "viewer"                     # staff of an institution the project was submitted to
    return best


def visible_sql(user, alias="p") -> tuple[str, tuple]:
    """SQL condition: projects this (non-admin) person may see."""
    uid = user["id"]
    return (f"({alias}.owner_id = ? OR {alias}.id IN (SELECT project_id FROM project_members WHERE user_id = ?) "
            f"OR {alias}.team_id IN (SELECT team_id FROM team_members WHERE user_id = ?))", (uid, uid, uid))


def _member_limit(db, owner_id) -> int:
    from . import plans
    owner = db.execute("SELECT * FROM users WHERE id = ?", (owner_id,)).fetchone()
    if owner is None:
        return 0
    if plans.is_admin(owner):
        return 10 ** 6
    from .entitlements import overrides
    custom = overrides(db, owner_id).get("team_members")
    if custom is not None:
        return custom
    return MEMBER_LIMIT_PAID if plans.is_paid(db, owner) else MEMBER_LIMIT_FREE


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _clean_email(value) -> str:
    email = str(value or "").strip().lower()
    return email if "@" in email and len(email) <= 254 and " " not in email else ""


def _invite(db, user, email, role, team=None, project=None):
    """Create an invitation. Returns (json, status)."""
    now = datetime.now(timezone.utc)
    where, arg = ("team_id = ?", team["id"]) if team else ("project_id = ?", project["id"])
    db.execute(f"UPDATE invitations SET revoked_at = ? WHERE {where} AND email = ? AND accepted_at IS NULL "
               "AND revoked_at IS NULL", (utcnow(), arg, email))
    token = secrets.token_urlsafe(32)
    cur = db.execute("INSERT INTO invitations (team_id, project_id, email, role, token_hash, invited_by, created_at, "
                     "expires_at) VALUES (?,?,?,?,?,?,?,?)",
                     (team["id"] if team else None, project["id"] if project else None, email, role, _hash(token),
                      user["id"], utcnow(), (now + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")))
    db.commit()
    what = f"the team {team['name']}" if team else f"the project {project['name']}"
    link = (current_app.config.get("PUBLIC_URL") or request.host_url.rstrip("/")) + "/#/invite/" + token
    invitee = db.execute("SELECT id FROM users WHERE email = ? AND is_active = 1", (email,)).fetchone()
    if invitee:
        from .engine import _notify
        _notify(db, invitee["id"], "invite", "You were invited", f"{user['name']} invited you to {what} as {role}.",
                "#/invites")
    try:
        from .mailer import send_mail
        send_mail(current_app, email, f"Invitation to {what}",
                  f"{user['name']} invited you to {what} on {current_app.config.get('PLATFORM_NAME', 'Codeskys')} "
                  f"as {role}.\n\nAccept within {INVITE_DAYS} days: {link}\n")
    except Exception:  # noqa: BLE001 - the link is also returned to the inviter and shown in-app
        current_app.logger.warning("invitation mail not sent")
    audit("invite.created", actor_id=user["id"], target=email, detail=f"{role} {what}",
          project_id=project["id"] if project else None)
    return {"id": cur.lastrowid, "email": email, "role": role, "link": link, "expires_in_days": INVITE_DAYS}, 201


def _pending(db, where, arg):
    return [dict(r) for r in db.execute(
        f"SELECT id, email, role, created_at, expires_at FROM invitations WHERE {where} AND accepted_at IS NULL "
        "AND revoked_at IS NULL AND expires_at > ? ORDER BY id", (arg, utcnow()))]


def _check_grant(actor_role, role):
    if role not in GRANTABLE:
        return "Choose viewer, developer or admin."
    if role == "admin" and actor_role != "owner":
        return "Only the owner can make someone an admin."
    return None


# ---------------------------------------------------------------- teams

def _team(team_id, need="viewer"):
    db, user = get_db(), current_user()
    team = db.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if team is None:
        return None, None
    if user["role"] == "admin":
        return team, "owner"
    row = db.execute("SELECT role FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user["id"])).fetchone()
    if row is None or not at_least(row["role"], need):
        return None, None
    return team, row["role"]


@bp.get("/teams")
@login_required
def list_teams():
    user, db = current_user(), get_db()
    rows = db.execute("SELECT t.*, m.role AS my_role, (SELECT COUNT(*) FROM team_members x WHERE x.team_id = t.id) AS members, "
                      "(SELECT COUNT(*) FROM projects p WHERE p.team_id = t.id) AS projects FROM teams t JOIN team_members m "
                      "ON m.team_id = t.id AND m.user_id = ? ORDER BY t.name", (user["id"],)).fetchall()
    return jsonify(teams=[{"id": r["id"], "name": r["name"], "my_role": r["my_role"], "members": r["members"],
                           "projects": r["projects"], "created_at": r["created_at"]} for r in rows])


@bp.post("/teams")
@login_required
def create_team():
    user, db = current_user(), get_db()
    if rate_limit(db, f"teams:{user['id']}", 20, 3600):
        return _err("Too many teams created. Try again later.", 429)
    name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:80]
    if len(name) < 2:
        return _err("Give the team a name (at least 2 characters).", 422)
    if db.execute("SELECT COUNT(*) FROM teams WHERE owner_id = ?", (user["id"],)).fetchone()[0] >= TEAMS_PER_USER:
        return _err(f"You can own up to {TEAMS_PER_USER} teams.", 409)
    cur = db.execute("INSERT INTO teams (name, owner_id, created_at) VALUES (?,?,?)", (name, user["id"], utcnow()))
    db.execute("INSERT INTO team_members (team_id, user_id, role, added_at) VALUES (?,?,?,?)",
               (cur.lastrowid, user["id"], "owner", utcnow()))
    db.commit()
    audit("team.created", actor_id=user["id"], target=name)
    return jsonify(team={"id": cur.lastrowid, "name": name, "my_role": "owner"}), 201


@bp.get("/teams/<int:team_id>")
@login_required
def get_team(team_id):
    team, role = _team(team_id)
    if team is None:
        return _err("Team not found.", 404)
    db = get_db()
    members = db.execute("SELECT u.id, u.name, u.email, m.role, m.added_at FROM team_members m JOIN users u ON u.id = m.user_id "
                         "WHERE m.team_id = ? ORDER BY m.added_at", (team_id,)).fetchall()
    projects = db.execute("SELECT slug, name FROM projects WHERE team_id = ? ORDER BY name", (team_id,)).fetchall()
    return jsonify(team={"id": team["id"], "name": team["name"], "my_role": role, "created_at": team["created_at"],
                         "member_limit": _member_limit(db, team["owner_id"])},
                   members=[dict(m) for m in members], projects=[dict(p) for p in projects],
                   invitations=_pending(db, "team_id = ?", team_id) if at_least(role, "admin") else [])


@bp.patch("/teams/<int:team_id>")
@login_required
def rename_team(team_id):
    team, role = _team(team_id, "admin")
    if team is None:
        return _err("Team not found.", 404)
    name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:80]
    if len(name) < 2:
        return _err("Give the team a name (at least 2 characters).", 422)
    get_db().execute("UPDATE teams SET name = ? WHERE id = ?", (name, team_id))
    get_db().commit()
    audit("team.renamed", actor_id=current_user()["id"], target=name)
    return jsonify(ok=True)


@bp.delete("/teams/<int:team_id>")
@login_required
def delete_team(team_id):
    team, role = _team(team_id, "owner")
    if team is None:
        return _err("Team not found.", 404)
    db = get_db()
    db.execute("UPDATE projects SET team_id = NULL WHERE team_id = ?", (team_id,))     # projects stay with their owners
    db.execute("DELETE FROM teams WHERE id = ?", (team_id,))
    db.commit()
    audit("team.deleted", actor_id=current_user()["id"], target=team["name"])
    return jsonify(ok=True)


@bp.post("/teams/<int:team_id>/invites")
@login_required
def invite_to_team(team_id):
    team, role = _team(team_id, "admin")
    if team is None:
        return _err("Team not found.", 404)
    d, db = request.get_json(silent=True) or {}, get_db()
    if rate_limit(db, f"invites:{current_user()['id']}", 60, 3600):
        return _err("Too many invitations. Try again later.", 429)
    email, new_role = _clean_email(d.get("email")), d.get("role", "developer")
    if not email:
        return _err("Enter an email address.", 422)
    problem = _check_grant(role, new_role)
    if problem:
        return _err(problem, 422)
    if db.execute("SELECT 1 FROM team_members m JOIN users u ON u.id = m.user_id WHERE m.team_id = ? AND u.email = ?",
                  (team_id, email)).fetchone():
        return _err("That person is already in the team.", 409)
    used = db.execute("SELECT COUNT(*) FROM team_members WHERE team_id = ? AND role != 'owner'", (team_id,)).fetchone()[0] + \
        len([i for i in _pending(db, "team_id = ?", team_id) if i["email"].lower() != email])
    limit = _member_limit(db, team["owner_id"])
    if used >= limit:
        return _err(f"This team's plan allows {limit} members besides the owner (pending invitations count).", 402)
    body, code = _invite(db, current_user(), email, new_role, team=team)
    return jsonify(invitation=body), code


@bp.delete("/teams/<int:team_id>/invites/<int:inv_id>")
@login_required
def revoke_team_invite(team_id, inv_id):
    team, _ = _team(team_id, "admin")
    if team is None:
        return _err("Team not found.", 404)
    cur = get_db().execute("UPDATE invitations SET revoked_at = ? WHERE id = ? AND team_id = ? AND accepted_at IS NULL "
                           "AND revoked_at IS NULL", (utcnow(), inv_id, team_id))
    get_db().commit()
    return jsonify(ok=True) if cur.rowcount else _err("Invitation not found.", 404)


@bp.patch("/teams/<int:team_id>/members/<int:user_id>")
@login_required
def change_team_role(team_id, user_id):
    team, role = _team(team_id, "admin")
    if team is None:
        return _err("Team not found.", 404)
    db, me = get_db(), current_user()
    target = db.execute("SELECT role FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id)).fetchone()
    if target is None:
        return _err("Member not found.", 404)
    new_role = (request.get_json(silent=True) or {}).get("role")
    problem = _check_grant(role, new_role)
    if problem:
        return _err(problem, 422)
    if target["role"] == "owner" or user_id == me["id"]:
        return _err("The owner's role and your own role cannot be changed here.", 409)
    if target["role"] == "admin" and role != "owner":
        return _err("Only the owner can change an admin's role.", 403)
    db.execute("UPDATE team_members SET role = ? WHERE team_id = ? AND user_id = ?", (new_role, team_id, user_id))
    db.commit()
    audit("team.role_changed", actor_id=me["id"], target=str(user_id), detail=f"{team['name']}: {new_role}")
    return jsonify(ok=True)


@bp.delete("/teams/<int:team_id>/members/<int:user_id>")
@login_required
def remove_team_member(team_id, user_id):
    me = current_user()
    team, role = _team(team_id, "viewer" if user_id == me["id"] else "admin")
    if team is None:
        return _err("Team not found.", 404)
    db = get_db()
    target = db.execute("SELECT role FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id)).fetchone()
    if target is None:
        return _err("Member not found.", 404)
    if target["role"] == "owner":
        return _err("The owner cannot leave the team; delete it instead.", 409)
    if target["role"] == "admin" and role != "owner" and user_id != me["id"]:
        return _err("Only the owner can remove an admin.", 403)
    db.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id))
    db.commit()
    audit("team.member_removed", actor_id=me["id"], target=str(user_id), detail=team["name"])
    return jsonify(ok=True)


# ---------------------------------------------------------------- project sharing

def _project(slug, need):
    from .projects import _load_project
    p = _load_project(slug, need)
    return p, (project_role(get_db(), current_user(), p) if p else None)


@bp.get("/projects/<slug>/members")
@login_required
def project_members(slug):
    p, role = _project(slug, "viewer")
    if p is None:
        return _err("Project not found.", 404)
    db = get_db()
    owner = db.execute("SELECT id, name, email FROM users WHERE id = ?", (p["owner_id"],)).fetchone()
    members = db.execute("SELECT u.id, u.name, u.email, m.role, m.added_at FROM project_members m JOIN users u "
                         "ON u.id = m.user_id WHERE m.project_id = ? ORDER BY m.added_at", (p["id"],)).fetchall()
    team = db.execute("SELECT id, name FROM teams WHERE id = ?", (p["team_id"],)).fetchone() if p["team_id"] else None
    return jsonify(my_role=role, owner=dict(owner) if owner else None, members=[dict(m) for m in members],
                   team=dict(team) if team else None, member_limit=_member_limit(db, p["owner_id"]),
                   invitations=_pending(db, "project_id = ?", p["id"]) if at_least(role, "admin") else [])


@bp.post("/projects/<slug>/members")
@login_required
def invite_to_project(slug):
    p, role = _project(slug, "admin")
    if p is None:
        return _err("Project not found.", 404)
    d, db = request.get_json(silent=True) or {}, get_db()
    if rate_limit(db, f"invites:{current_user()['id']}", 60, 3600):
        return _err("Too many invitations. Try again later.", 429)
    email, new_role = _clean_email(d.get("email")), d.get("role", "developer")
    if not email:
        return _err("Enter an email address.", 422)
    problem = _check_grant(role, new_role)
    if problem:
        return _err(problem, 422)
    if db.execute("SELECT 1 FROM users WHERE id = ? AND email = ?", (p["owner_id"], email)).fetchone() or db.execute(
            "SELECT 1 FROM project_members m JOIN users u ON u.id = m.user_id WHERE m.project_id = ? AND u.email = ?",
            (p["id"], email)).fetchone():
        return _err("That person already has access.", 409)
    used = db.execute("SELECT COUNT(*) FROM project_members WHERE project_id = ?", (p["id"],)).fetchone()[0] + \
        len([i for i in _pending(db, "project_id = ?", p["id"]) if i["email"].lower() != email])
    limit = _member_limit(db, p["owner_id"])
    if used >= limit:
        return _err(f"This project's plan allows {limit} people besides the owner (pending invitations count).", 402)
    body, code = _invite(db, current_user(), email, new_role, project=p)
    return jsonify(invitation=body), code


@bp.delete("/projects/<slug>/invites/<int:inv_id>")
@login_required
def revoke_project_invite(slug, inv_id):
    p, _ = _project(slug, "admin")
    if p is None:
        return _err("Project not found.", 404)
    cur = get_db().execute("UPDATE invitations SET revoked_at = ? WHERE id = ? AND project_id = ? AND accepted_at IS NULL "
                           "AND revoked_at IS NULL", (utcnow(), inv_id, p["id"]))
    get_db().commit()
    return jsonify(ok=True) if cur.rowcount else _err("Invitation not found.", 404)


@bp.patch("/projects/<slug>/members/<int:user_id>")
@login_required
def change_project_role(slug, user_id):
    p, role = _project(slug, "admin")
    if p is None:
        return _err("Project not found.", 404)
    db, me = get_db(), current_user()
    target = db.execute("SELECT role FROM project_members WHERE project_id = ? AND user_id = ?", (p["id"], user_id)).fetchone()
    if target is None:
        return _err("Member not found.", 404)
    new_role = (request.get_json(silent=True) or {}).get("role")
    problem = _check_grant(role, new_role)
    if problem:
        return _err(problem, 422)
    if user_id == me["id"] or (target["role"] == "admin" and role != "owner"):
        return _err("Only the owner can change an admin's role, and nobody can change their own.", 403)
    db.execute("UPDATE project_members SET role = ? WHERE project_id = ? AND user_id = ?", (new_role, p["id"], user_id))
    db.commit()
    audit("project.role_changed", actor_id=me["id"], target=str(user_id), detail=new_role, project_id=p["id"])
    return jsonify(ok=True)


@bp.delete("/projects/<slug>/members/<int:user_id>")
@login_required
def remove_project_member(slug, user_id):
    me = current_user()
    p, role = _project(slug, "viewer" if user_id == me["id"] else "admin")
    if p is None:
        return _err("Project not found.", 404)
    db = get_db()
    target = db.execute("SELECT role FROM project_members WHERE project_id = ? AND user_id = ?", (p["id"], user_id)).fetchone()
    if target is None:
        return _err("Member not found.", 404)
    if target["role"] == "admin" and role != "owner" and user_id != me["id"]:
        return _err("Only the owner can remove an admin.", 403)
    db.execute("DELETE FROM project_members WHERE project_id = ? AND user_id = ?", (p["id"], user_id))
    db.commit()
    audit("project.member_removed", actor_id=me["id"], target=str(user_id), project_id=p["id"])
    return jsonify(ok=True)


@bp.post("/projects/<slug>/team")
@login_required
def set_project_team(slug):
    p, role = _project(slug, "owner")
    if p is None:
        return _err("Project not found.", 404)
    team_id = (request.get_json(silent=True) or {}).get("team_id")
    db, me = get_db(), current_user()
    if team_id is not None:
        team, team_role = _team(int(team_id), "admin") if str(team_id).isdigit() else (None, None)
        if team is None:
            return _err("Team not found (you must be an admin of the team).", 404)
    db.execute("UPDATE projects SET team_id = ?, updated_at = ? WHERE id = ?", (team_id, utcnow(), p["id"]))
    db.commit()
    audit("project.team_set", actor_id=me["id"], target=p["slug"], detail=str(team_id), project_id=p["id"])
    return jsonify(ok=True, team_id=team_id)


# ---------------------------------------------------------------- accepting invitations

def _usable(db, inv, user):
    if inv is None or inv["accepted_at"] or inv["revoked_at"] or inv["expires_at"] <= utcnow():
        return "This invitation is not valid any more."
    if inv["email"].lower() != user["email"].lower():
        return "This invitation was sent to a different email address. Sign in with that account."
    return None


@bp.get("/invites")
@login_required
def my_invites():
    user, db = current_user(), get_db()
    rows = db.execute("SELECT i.id, i.role, i.expires_at, t.name AS team, p.name AS project, u.name AS invited_by "
                      "FROM invitations i LEFT JOIN teams t ON t.id = i.team_id LEFT JOIN projects p ON p.id = i.project_id "
                      "LEFT JOIN users u ON u.id = i.invited_by WHERE i.email = ? AND i.accepted_at IS NULL "
                      "AND i.revoked_at IS NULL AND i.expires_at > ? ORDER BY i.id", (user["email"], utcnow())).fetchall()
    return jsonify(invitations=[dict(r) for r in rows])


def _accept(db, inv, user):
    now = utcnow()
    if inv["team_id"]:
        db.execute("INSERT INTO team_members (team_id, user_id, role, added_at) VALUES (?,?,?,?) ON CONFLICT(team_id, user_id) "
                   "DO NOTHING", (inv["team_id"], user["id"], inv["role"], now))
    else:
        owner = db.execute("SELECT owner_id FROM projects WHERE id = ?", (inv["project_id"],)).fetchone()
        if owner and owner["owner_id"] != user["id"]:
            db.execute("INSERT INTO project_members (project_id, user_id, role, added_by, added_at) VALUES (?,?,?,?,?) "
                       "ON CONFLICT(project_id, user_id) DO UPDATE SET role = excluded.role",
                       (inv["project_id"], user["id"], inv["role"], inv["invited_by"], now))
    db.execute("UPDATE invitations SET accepted_at = ? WHERE id = ?", (now, inv["id"]))
    db.commit()
    audit("invite.accepted", actor_id=user["id"], target=user["email"], detail=inv["role"], project_id=inv["project_id"])


@bp.post("/invites/<int:inv_id>/accept")
@login_required
def accept_by_id(inv_id):
    user, db = current_user(), get_db()
    inv = db.execute("SELECT * FROM invitations WHERE id = ?", (inv_id,)).fetchone()
    problem = _usable(db, inv, user)
    if problem:
        return _err("Invitation not found." if inv is None or inv["email"].lower() != user["email"].lower() else problem, 404)
    _accept(db, inv, user)
    return jsonify(ok=True)


@bp.post("/invites/accept")
@login_required
def accept_by_token():
    user, db = current_user(), get_db()
    if rate_limit(db, f"invite-accept:{user['id']}", 30, 3600):
        return _err("Too many attempts. Try again later.", 429)
    token = str((request.get_json(silent=True) or {}).get("token") or "")
    inv = db.execute("SELECT * FROM invitations WHERE token_hash = ?", (_hash(token),)).fetchone() if token else None
    problem = _usable(db, inv, user)
    if problem:
        return _err(problem, 403 if inv is not None else 404)
    _accept(db, inv, user)
    return jsonify(ok=True)


@bp.post("/invites/<int:inv_id>/decline")
@login_required
def decline(inv_id):
    user, db = current_user(), get_db()
    cur = db.execute("UPDATE invitations SET revoked_at = ? WHERE id = ? AND email = ? AND accepted_at IS NULL "
                     "AND revoked_at IS NULL", (utcnow(), inv_id, user["email"]))
    db.commit()
    return jsonify(ok=True) if cur.rowcount else _err("Invitation not found.", 404)
