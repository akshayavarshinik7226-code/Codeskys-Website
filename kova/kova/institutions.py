"""Institutions, cohorts, assignments and verified project submissions.

* A platform administrator creates an **institution** and names its first staff. Staff roles:
  ``admin`` (cohorts, students, assignments, staff), ``mentor`` (everything a reviewer does, plus
  assignments) and ``reviewer`` (read submissions, review them). Staff see the projects submitted to their
  institution's assignments read-only: ``kova.teams.project_role`` gives them ``viewer`` — they never get
  write access to a student's project, and nothing else of the student is visible to them.
* **Cohorts** hold students. Bulk onboarding takes CSV (``name,email``; at most 1,000 rows per request):
  existing accounts are added, new ones are created with a temporary password that is returned once.
  A cohort may carry a plan (set by a platform administrator only): students on the free plan get it
  until the cohort ends, through the existing ``plan`` / ``plan_expires_at`` columns — prices and
  payments are untouched.
* **Assignments** have a starter repository, a deadline and requirements. A student submits one of
  their own projects; Codeskys verifies it automatically at that moment (owner, live deployment, the URL
  answers, the deployed commit, a Git source if required, on time) and stores the evidence. Staff
  review (approve / request changes, grade, note). Approved submissions are completion records; a
  cohort report is downloadable as CSV.
"""
from __future__ import annotations

import csv
import io
import json
import secrets

from flask import Blueprint, Response, current_app, jsonify, request

from .auth import current_user, login_required
from .db import audit, get_db, utcnow

bp = Blueprint("institutions", __name__, url_prefix="/api")

STAFF_ROLES = ("admin", "mentor", "reviewer")
MAX_IMPORT_ROWS = 1000
REVIEW_STATES = ("approved", "changes_requested")
PLANS = ("pro", "team")


def _err(message, code=400):
    return jsonify(error=message), code


def _is_platform_admin(user) -> bool:
    return user is not None and user["role"] == "admin"


def staff_role(db, user, institution_id) -> str | None:
    if _is_platform_admin(user):
        return "admin"
    row = db.execute("SELECT role FROM institution_staff WHERE institution_id = ? AND user_id = ?",
                     (institution_id, user["id"])).fetchone()
    return row["role"] if row else None


def reviews_project(db, user_id, project_id) -> bool:
    """Is this person staff of an institution one of whose assignments this project was submitted to?"""
    return db.execute(
        "SELECT 1 FROM assignment_submissions s JOIN assignments a ON a.id = s.assignment_id JOIN cohorts c "
        "ON c.id = a.cohort_id JOIN institution_staff st ON st.institution_id = c.institution_id AND st.user_id = ? "
        "WHERE s.project_id = ? LIMIT 1", (user_id, project_id)).fetchone() is not None


def _institution(inst_id, need=("admin",)):
    db, user = get_db(), current_user()
    inst = db.execute("SELECT * FROM institutions WHERE id = ?", (inst_id,)).fetchone()
    if inst is None:
        return None, None
    role = staff_role(db, user, inst_id)
    return (inst, role) if role in need else (None, None)


def _cohort(cohort_id, need=("admin",)):
    db = get_db()
    c = db.execute("SELECT * FROM cohorts WHERE id = ?", (cohort_id,)).fetchone()
    if c is None:
        return None, None
    inst, role = _institution(c["institution_id"], need)
    return (c, role) if inst else (None, None)


def _assignment(aid, need=("admin", "mentor", "reviewer")):
    a = get_db().execute("SELECT * FROM assignments WHERE id = ?", (aid,)).fetchone()
    if a is None:
        return None, None
    c, role = _cohort(a["cohort_id"], need)
    return (a, role) if c else (None, None)


def _date(value):
    v = str(value or "").strip()
    if not v:
        return None
    from datetime import datetime, timezone
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("Dates must look like 2026-12-31 or 2026-12-31T18:00:00+05:30.") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- institutions and staff

@bp.get("/institutions")
@login_required
def list_institutions():
    db, user = get_db(), current_user()
    if _is_platform_admin(user):
        rows = db.execute("SELECT i.*, 'admin' AS my_role FROM institutions i ORDER BY i.name").fetchall()
    else:
        rows = db.execute("SELECT i.*, s.role AS my_role FROM institutions i JOIN institution_staff s ON s.institution_id = i.id "
                          "AND s.user_id = ? ORDER BY i.name", (user["id"],)).fetchall()
    return jsonify(institutions=[{"id": r["id"], "name": r["name"], "my_role": r["my_role"], "created_at": r["created_at"],
                                  "cohorts": db.execute("SELECT COUNT(*) FROM cohorts WHERE institution_id = ?",
                                                        (r["id"],)).fetchone()[0]} for r in rows])


@bp.post("/institutions")
@login_required
def create_institution():
    user = current_user()
    if not _is_platform_admin(user):
        return _err("Only Codeskys administrators can create institutions.", 403)
    name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:120]
    if len(name) < 2:
        return _err("Give the institution a name.", 422)
    db = get_db()
    cur = db.execute("INSERT INTO institutions (name, created_by, created_at) VALUES (?,?,?)", (name, user["id"], utcnow()))
    db.commit()
    audit("institution.created", actor_id=user["id"], target=name)
    return jsonify(institution={"id": cur.lastrowid, "name": name}), 201


@bp.get("/institutions/<int:inst_id>")
@login_required
def get_institution(inst_id):
    inst, role = _institution(inst_id, STAFF_ROLES)
    if inst is None:
        return _err("Institution not found.", 404)
    db = get_db()
    staff = db.execute("SELECT u.id, u.name, u.email, s.role FROM institution_staff s JOIN users u ON u.id = s.user_id "
                       "WHERE s.institution_id = ? ORDER BY s.role, u.name", (inst_id,)).fetchall()
    cohorts = db.execute("SELECT c.*, (SELECT COUNT(*) FROM cohort_students x WHERE x.cohort_id = c.id) AS students, "
                         "(SELECT COUNT(*) FROM assignments a WHERE a.cohort_id = c.id) AS assignments FROM cohorts c "
                         "WHERE c.institution_id = ? ORDER BY c.id DESC", (inst_id,)).fetchall()
    return jsonify(institution={"id": inst["id"], "name": inst["name"], "my_role": role},
                   staff=[dict(s) for s in staff], cohorts=[dict(c) for c in cohorts])


@bp.post("/institutions/<int:inst_id>/staff")
@login_required
def add_staff(inst_id):
    inst, _ = _institution(inst_id)
    if inst is None:
        return _err("Institution not found.", 404)
    d, db = request.get_json(silent=True) or {}, get_db()
    role = d.get("role", "reviewer")
    if role not in STAFF_ROLES:
        return _err("Role must be admin, mentor or reviewer.", 422)
    target = db.execute("SELECT id FROM users WHERE email = ? AND is_active = 1",
                        (str(d.get("email") or "").strip().lower(),)).fetchone()
    if target is None:
        return _err("No active account uses that email. Ask the person to sign up first.", 404)
    db.execute("INSERT INTO institution_staff (institution_id, user_id, role, added_at) VALUES (?,?,?,?) "
               "ON CONFLICT(institution_id, user_id) DO UPDATE SET role = excluded.role", (inst_id, target["id"], role, utcnow()))
    db.commit()
    audit("institution.staff_set", actor_id=current_user()["id"], target=str(target["id"]), detail=f"{inst['name']}: {role}")
    return jsonify(ok=True), 201


@bp.delete("/institutions/<int:inst_id>/staff/<int:user_id>")
@login_required
def remove_staff(inst_id, user_id):
    inst, _ = _institution(inst_id)
    if inst is None:
        return _err("Institution not found.", 404)
    db = get_db()
    db.execute("DELETE FROM institution_staff WHERE institution_id = ? AND user_id = ?", (inst_id, user_id))
    db.commit()
    audit("institution.staff_removed", actor_id=current_user()["id"], target=str(user_id), detail=inst["name"])
    return jsonify(ok=True)


# ---------------------------------------------------------------- cohorts and students

@bp.post("/institutions/<int:inst_id>/cohorts")
@login_required
def create_cohort(inst_id):
    inst, _ = _institution(inst_id)
    if inst is None:
        return _err("Institution not found.", 404)
    d, user = request.get_json(silent=True) or {}, current_user()
    name = str(d.get("name") or "").strip()[:120]
    if len(name) < 2:
        return _err("Give the cohort a name.", 422)
    try:
        starts, ends = _date(d.get("starts_at")), _date(d.get("ends_at"))
    except ValueError as exc:
        return _err(str(exc), 422)
    plan = d.get("plan") or None
    if plan is not None and (plan not in PLANS or not _is_platform_admin(user) or not ends):
        return _err("Only a Codeskys administrator can give a cohort a plan, and it needs an end date.", 403)
    db = get_db()
    cur = db.execute("INSERT INTO cohorts (institution_id, name, starts_at, ends_at, plan, created_at) VALUES (?,?,?,?,?,?)",
                     (inst_id, name, starts, ends, plan, utcnow()))
    db.commit()
    audit("cohort.created", actor_id=user["id"], target=name, detail=f"{inst['name']} plan={plan}")
    return jsonify(cohort={"id": cur.lastrowid, "name": name}), 201


@bp.get("/cohorts/<int:cohort_id>")
@login_required
def get_cohort(cohort_id):
    c, role = _cohort(cohort_id, STAFF_ROLES)
    if c is None:
        return _err("Cohort not found.", 404)
    db = get_db()
    students = db.execute("SELECT u.id, u.name, u.email, x.added_at FROM cohort_students x JOIN users u ON u.id = x.user_id "
                          "WHERE x.cohort_id = ? ORDER BY u.name LIMIT 5000", (cohort_id,)).fetchall()
    assignments = db.execute("SELECT a.*, (SELECT COUNT(*) FROM assignment_submissions s WHERE s.assignment_id = a.id) AS submitted "
                             "FROM assignments a WHERE a.cohort_id = ? ORDER BY a.due_at", (cohort_id,)).fetchall()
    return jsonify(cohort=dict(c) | {"my_role": role}, students=[dict(s) for s in students],
                   assignments=[_assignment_public(a) | {"submitted": a["submitted"]} for a in assignments])


def _apply_cohort_plan(db, cohort, user_id):
    if not cohort["plan"] or not cohort["ends_at"] or cohort["ends_at"] <= utcnow():
        return False
    cur = db.execute("UPDATE users SET plan = ?, plan_expires_at = ? WHERE id = ? AND plan = 'hobby'",
                     (cohort["plan"], cohort["ends_at"], user_id))
    return cur.rowcount > 0


@bp.post("/cohorts/<int:cohort_id>/students/import")
@login_required
def import_students(cohort_id):
    """CSV with a header row containing ``email`` (and optionally ``name``), as a file or as text."""
    from .users import ValidationError, create_user
    c, _ = _cohort(cohort_id)
    if c is None:
        return _err("Cohort not found.", 404)
    f = request.files.get("file")
    text = f.read(2_000_000).decode("utf-8-sig", "replace") if f else str((request.get_json(silent=True) or {}).get("csv") or "")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "email" not in {k.strip().lower() for k in rows[0].keys() if k}:
        return _err("Send CSV with a header row that has an 'email' column (and optionally 'name').", 422)
    if len(rows) > MAX_IMPORT_ROWS:
        return _err(f"Import at most {MAX_IMPORT_ROWS} students per file; split larger lists.", 413)
    db, actor = get_db(), current_user()
    added, created, skipped, plans = 0, [], [], 0
    for i, raw in enumerate(rows, start=2):
        row = {str(k).strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        email = row.get("email", "").lower()
        if not email:
            continue
        user = db.execute("SELECT id, role FROM users WHERE email = ?", (email,)).fetchone()
        if user is None:
            temp = secrets.token_urlsafe(12)
            try:
                uid = create_user(db, email, row.get("name") or email.split("@")[0], temp)
            except ValidationError as exc:
                skipped.append({"line": i, "email": email, "reason": str(exc)})
                continue
            created.append({"email": email, "temporary_password": temp})
        elif user["role"] == "admin":
            skipped.append({"line": i, "email": email, "reason": "administrator accounts are not added to cohorts"})
            continue
        else:
            uid = user["id"]
        cur = db.execute("INSERT INTO cohort_students (cohort_id, user_id, added_at) VALUES (?,?,?) "
                         "ON CONFLICT(cohort_id, user_id) DO NOTHING", (cohort_id, uid, utcnow()))
        added += cur.rowcount
        plans += _apply_cohort_plan(db, c, uid)
    db.commit()
    audit("cohort.imported", actor_id=actor["id"], target=c["name"],
          detail=f"added {added}, created {len(created)}, skipped {len(skipped)}, plans {plans}")
    return jsonify(added=added, created=created, skipped=skipped, plans_applied=plans)


@bp.delete("/cohorts/<int:cohort_id>/students/<int:user_id>")
@login_required
def remove_student(cohort_id, user_id):
    c, _ = _cohort(cohort_id)
    if c is None:
        return _err("Cohort not found.", 404)
    db = get_db()
    db.execute("DELETE FROM cohort_students WHERE cohort_id = ? AND user_id = ?", (cohort_id, user_id))
    db.commit()
    audit("cohort.student_removed", actor_id=current_user()["id"], target=str(user_id), detail=c["name"])
    return jsonify(ok=True)


# ---------------------------------------------------------------- assignments

def _assignment_public(a):
    return {"id": a["id"], "cohort_id": a["cohort_id"], "title": a["title"], "description": a["description"],
            "starter_repo_url": a["starter_repo_url"], "due_at": a["due_at"],
            "requirements": json.loads(a["requirements_json"]), "created_at": a["created_at"]}


@bp.post("/cohorts/<int:cohort_id>/assignments")
@login_required
def create_assignment(cohort_id):
    c, _ = _cohort(cohort_id, ("admin", "mentor"))
    if c is None:
        return _err("Cohort not found.", 404)
    d = request.get_json(silent=True) or {}
    title = str(d.get("title") or "").strip()[:160]
    if len(title) < 2:
        return _err("Give the assignment a title.", 422)
    starter = str(d.get("starter_repo_url") or "").strip()[:300]
    if starter and not starter.startswith("https://"):
        return _err("The starter repository must be an https:// Git URL.", 422)
    try:
        due = _date(d.get("due_at"))
    except ValueError as exc:
        return _err(str(exc), 422)
    req = {"live": bool(d.get("require_live", True)), "git": bool(d.get("require_git", False)),
           "responds": bool(d.get("require_responds", True))}
    db = get_db()
    cur = db.execute("INSERT INTO assignments (cohort_id, title, description, starter_repo_url, due_at, requirements_json, "
                     "created_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (cohort_id, title, str(d.get("description") or "")[:4000], starter or None, due, json.dumps(req),
                      current_user()["id"], utcnow()))
    db.commit()
    audit("assignment.created", actor_id=current_user()["id"], target=title, detail=c["name"])
    return jsonify(assignment=_assignment_public(db.execute("SELECT * FROM assignments WHERE id = ?",
                                                            (cur.lastrowid,)).fetchone())), 201


def verify(db, cfg, assignment, project, now=None) -> dict:
    """Automated checks of a submission. Every check records what was found."""
    from . import monitor
    from .projects import live_url
    now = now or utcnow()
    req = json.loads(assignment["requirements_json"])
    dep = db.execute("SELECT * FROM deployments WHERE id = ?", (project["current_deployment_id"],)).fetchone() \
        if project["current_deployment_id"] else None
    live = bool(dep and dep["status"] == "ready" and not (dep["expires_at"] and dep["expires_at"] <= now)
                and not project["is_paused"])
    # The deployment's own address (what the uptime monitor checks), else the address the dashboard shows.
    url = (dep["url"] if dep["url"] and dep["url"].startswith(("http://", "https://")) else live_url(project, dep)) if dep else None
    checks = {"live": {"ok": live, "required": req.get("live", True),
                       "detail": f"deployment #{dep['number']} {dep['status']}" if dep else "no deployment"},
              "git": {"ok": project["source_type"] == "git" and bool(project["repo_url"]), "required": req.get("git", False),
                      "detail": project["repo_full_name"] or project["repo_url"] or "uploaded files"},
              "commit": {"ok": bool(dep and dep["commit_sha"]), "required": req.get("git", False),
                         "detail": (dep["commit_sha"] or "")[:40] if dep else ""},
              "on_time": {"ok": not assignment["due_at"] or now <= assignment["due_at"], "required": False,
                          "detail": f"due {assignment['due_at']}" if assignment["due_at"] else "no deadline"}}
    if req.get("responds", True) and live and url:
        res = monitor.PROBE(cfg, url)
        checks["responds"] = {"ok": bool(res.get("ok")), "required": True,
                              "detail": f"HTTP {res.get('status')}" if res.get("status") else (res.get("error") or "")}
    elif req.get("responds", True):
        checks["responds"] = {"ok": False, "required": True, "detail": "not live"}
    passed = all(c["ok"] for c in checks.values() if c["required"])
    return {"passed": passed, "late": not checks["on_time"]["ok"], "url": url,
            "commit_sha": dep["commit_sha"] if dep else None, "deployment_id": dep["id"] if dep else None,
            "checked_at": now, "checks": checks}


def _submission_public(s):
    return {"id": s["id"], "assignment_id": s["assignment_id"], "user_id": s["user_id"], "project_id": s["project_id"],
            "status": s["status"], "late": bool(s["late"]), "live_url": s["live_url"], "commit_sha": s["commit_sha"],
            "verification": json.loads(s["verification_json"]), "submitted_at": s["submitted_at"],
            "review": {"state": s["review_state"], "grade": s["grade"], "note": s["review_note"],
                       "reviewed_at": s["reviewed_at"]} if s["review_state"] else None}


@bp.get("/my/assignments")
@login_required
def my_assignments():
    db, user = get_db(), current_user()
    rows = db.execute("SELECT a.*, c.name AS cohort, i.name AS institution FROM assignments a JOIN cohorts c ON c.id = a.cohort_id "
                      "JOIN institutions i ON i.id = c.institution_id JOIN cohort_students x ON x.cohort_id = c.id AND x.user_id = ? "
                      "ORDER BY a.due_at", (user["id"],)).fetchall()
    out = []
    for a in rows:
        s = db.execute("SELECT s.*, p.slug FROM assignment_submissions s JOIN projects p ON p.id = s.project_id "
                       "WHERE s.assignment_id = ? AND s.user_id = ?", (a["id"], user["id"])).fetchone()
        out.append(_assignment_public(a) | {"cohort": a["cohort"], "institution": a["institution"],
                                            "submission": _submission_public(s) | {"project_slug": s["slug"]} if s else None})
    return jsonify(assignments=out)


@bp.post("/assignments/<int:aid>/submit")
@login_required
def submit(aid):
    db, user = get_db(), current_user()
    a = db.execute("SELECT a.* FROM assignments a JOIN cohort_students x ON x.cohort_id = a.cohort_id AND x.user_id = ? "
                   "WHERE a.id = ?", (user["id"], aid)).fetchone()
    if a is None:
        return _err("Assignment not found.", 404)
    slug = str((request.get_json(silent=True) or {}).get("project") or "")
    p = db.execute("SELECT * FROM projects WHERE slug = ? AND owner_id = ?", (slug, user["id"])).fetchone()
    if p is None:
        return _err("Choose one of your own projects.", 404)
    prev = db.execute("SELECT review_state FROM assignment_submissions WHERE assignment_id = ? AND user_id = ?",
                      (aid, user["id"])).fetchone()
    if prev and prev["review_state"] == "approved":
        return _err("This submission was already approved.", 409)
    v = verify(db, current_app.config, a, p)
    status = "verified" if v["passed"] else "failed"
    db.execute("INSERT INTO assignment_submissions (assignment_id, user_id, project_id, status, late, live_url, commit_sha, "
               "verification_json, submitted_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(assignment_id, user_id) DO UPDATE SET "
               "project_id = excluded.project_id, status = excluded.status, late = excluded.late, live_url = excluded.live_url, "
               "commit_sha = excluded.commit_sha, verification_json = excluded.verification_json, "
               "submitted_at = excluded.submitted_at, review_state = NULL, grade = NULL, review_note = NULL, "
               "reviewer_id = NULL, reviewed_at = NULL",
               (aid, user["id"], p["id"], status, 1 if v["late"] else 0, v["url"], v["commit_sha"], json.dumps(v), utcnow()))
    db.commit()
    audit("assignment.submitted", actor_id=user["id"], target=a["title"], detail=status, project_id=p["id"])
    s = db.execute("SELECT * FROM assignment_submissions WHERE assignment_id = ? AND user_id = ?", (aid, user["id"])).fetchone()
    return jsonify(submission=_submission_public(s)), 201


@bp.get("/assignments/<int:aid>/submissions")
@login_required
def list_submissions(aid):
    a, role = _assignment(aid)
    if a is None:
        return _err("Assignment not found.", 404)
    db = get_db()
    rows = db.execute("SELECT s.*, u.name, u.email, p.slug, p.name AS pname FROM assignment_submissions s JOIN users u "
                      "ON u.id = s.user_id JOIN projects p ON p.id = s.project_id WHERE s.assignment_id = ? ORDER BY s.submitted_at",
                      (aid,)).fetchall()
    return jsonify(assignment=_assignment_public(a), my_role=role,
                   submissions=[_submission_public(s) | {"student": {"name": s["name"], "email": s["email"]},
                                                         "project": {"slug": s["slug"], "name": s["pname"]}} for s in rows])


@bp.post("/assignments/<int:aid>/reverify")
@login_required
def reverify(aid):
    a, _ = _assignment(aid, ("admin", "mentor"))
    if a is None:
        return _err("Assignment not found.", 404)
    db, n = get_db(), 0
    for s in db.execute("SELECT * FROM assignment_submissions WHERE assignment_id = ?", (aid,)).fetchall():
        p = db.execute("SELECT * FROM projects WHERE id = ?", (s["project_id"],)).fetchone()
        v = verify(db, current_app.config, a, p, now=s["submitted_at"]) | {"rechecked_at": utcnow()}
        db.execute("UPDATE assignment_submissions SET status = ?, verification_json = ?, live_url = ?, commit_sha = ? WHERE id = ?",
                   ("verified" if v["passed"] else "failed", json.dumps(v), v["url"], v["commit_sha"], s["id"]))
        n += 1
    db.commit()
    return jsonify(ok=True, rechecked=n)


@bp.post("/submissions/<int:sid>/review")
@login_required
def review(sid):
    db, user = get_db(), current_user()
    s = db.execute("SELECT * FROM assignment_submissions WHERE id = ?", (sid,)).fetchone()
    a, _ = _assignment(s["assignment_id"]) if s else (None, None)
    if a is None:
        return _err("Submission not found.", 404)
    d = request.get_json(silent=True) or {}
    state = d.get("state")
    if state not in REVIEW_STATES:
        return _err("State must be approved or changes_requested.", 422)
    grade = str(d.get("grade") or "").strip()[:20] or None
    db.execute("UPDATE assignment_submissions SET review_state = ?, grade = ?, review_note = ?, reviewer_id = ?, reviewed_at = ? "
               "WHERE id = ?", (state, grade, str(d.get("note") or "")[:4000], user["id"], utcnow(), sid))
    db.commit()
    from .engine import _notify
    _notify(db, s["user_id"], "assignment", "Your submission was reviewed",
            f"{a['title']}: {'approved' if state == 'approved' else 'changes requested'}" + (f", grade {grade}" if grade else ""),
            "#/learning")
    audit("assignment.reviewed", actor_id=user["id"], target=a["title"], detail=state, project_id=s["project_id"])
    return jsonify(ok=True)


@bp.get("/cohorts/<int:cohort_id>/report.csv")
@login_required
def cohort_report(cohort_id):
    c, _ = _cohort(cohort_id, STAFF_ROLES)
    if c is None:
        return _err("Cohort not found.", 404)
    db = get_db()
    assignments = db.execute("SELECT id, title FROM assignments WHERE cohort_id = ? ORDER BY due_at, id", (cohort_id,)).fetchall()
    subs = {(r["assignment_id"], r["user_id"]): r for r in db.execute(
        "SELECT s.* FROM assignment_submissions s JOIN assignments a ON a.id = s.assignment_id WHERE a.cohort_id = ?", (cohort_id,))}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["name", "email"] + [f"{a['title']} ({k})" for a in assignments for k in ("status", "review", "grade", "url")]
               + ["completed"])
    for st in db.execute("SELECT u.id, u.name, u.email FROM cohort_students x JOIN users u ON u.id = x.user_id "
                         "WHERE x.cohort_id = ? ORDER BY u.name", (cohort_id,)):
        row, done = [st["name"], st["email"]], 0
        for a in assignments:
            s = subs.get((a["id"], st["id"]))
            row += [("late " if s and s["late"] else "") + (s["status"] if s else "missing"),
                    (s["review_state"] or "") if s else "", (s["grade"] or "") if s else "", (s["live_url"] or "") if s else ""]
            done += bool(s and s["review_state"] == "approved")
        row.append(f"{done}/{len(assignments)}")
        w.writerow([("'" + v) if isinstance(v, str) and v[:1] in "=+-@" else v for v in row])   # no CSV formula injection
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=cohort-{cohort_id}-report.csv"})
