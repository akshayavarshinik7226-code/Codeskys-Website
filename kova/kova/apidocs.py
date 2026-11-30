"""OpenAPI 3.1 document generated from the live route table, and API versioning.

``/api/v1/...`` is the versioned, stable spelling of every ``/api/...`` route (the
unversioned paths keep working for the dashboard). Responses carry
``X-Codeskys-API-Version``. Errors are always ``{"error": "<message>"}`` with a
meaningful HTTP status.
"""
import re

from flask import Blueprint, current_app, jsonify

bp = Blueprint("apidocs", __name__)
API_VERSION = "1"
_PARAM = re.compile(r"<(?:(\w+):)?(\w+)>")
TAGS = (("/api/admin", "admin"), ("/api/projects", "projects"), ("/api/deployments", "deployments"),
        ("/api/git", "git"), ("/api/hooks", "incoming webhooks"), ("/api/tokens", "account"),
        ("/api/account", "account"), ("/api/auth", "auth"), ("/api/billing", "billing"),
        ("/api/public", "public"), ("/api/upload", "projects"), ("/api/teams", "teams"), ("/api/invites", "teams"),
        ("/api/institutions", "institutions"), ("/api/cohorts", "institutions"), ("/api/assignments", "institutions"),
        ("/api/submissions", "institutions"), ("/api/my", "institutions"), ("/api/internal", "internal"))


class VersionPrefix:
    """WSGI middleware: /api/v1/x -> /api/x."""

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path.startswith("/api/v1/"):
            environ["PATH_INFO"] = "/api/" + path[len("/api/v1/"):]

        def start(status, headers, exc_info=None):
            if path.startswith("/api/"):
                headers.append(("X-Codeskys-API-Version", API_VERSION))
            return start_response(status, headers, exc_info)
        return self.app(environ, start)


def spec():
    paths = {}
    for rule in sorted(current_app.url_map.iter_rules(), key=lambda r: r.rule):
        if not rule.rule.startswith("/api/") or rule.endpoint.startswith("apidocs."):
            continue
        path = "/api/v1/" + _PARAM.sub(lambda m: "{" + m.group(2) + "}", rule.rule)[len("/api/"):]
        fn = current_app.view_functions[rule.endpoint]
        doc = (fn.__doc__ or "").strip()
        summary = doc.splitlines()[0] if doc else rule.endpoint.split(".", 1)[-1].replace("_", " ")
        tag = next((t for prefix, t in TAGS if rule.rule.startswith(prefix)), "other")
        params = [{"name": m.group(2), "in": "path", "required": True,
                   "schema": {"type": "integer" if m.group(1) == "int" else "string"}}
                  for m in _PARAM.finditer(rule.rule)]
        for method in sorted((rule.methods or set()) - {"HEAD", "OPTIONS"}):
            paths.setdefault(path, {})[method.lower()] = {
                "summary": summary[:120], "description": doc, "tags": [tag], "parameters": params,
                "operationId": f"{rule.endpoint}.{method.lower()}",
                "responses": {"200": {"description": "Success (JSON)"},
                              "4XX": {"description": "Error", "content": {"application/json": {
                                  "schema": {"$ref": "#/components/schemas/Error"}}}}},
            }
    return {
        "openapi": "3.1.0",
        "info": {"title": "Codeskys API", "version": API_VERSION,
                 "description": "Authenticate with `Authorization: Bearer kova_…` (Settings → API tokens). "
                                "Token scopes: full, deploy, read. Generated from the server's route table."},
        "servers": [{"url": "/"}],
        "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
                       "schemas": {"Error": {"type": "object", "properties": {"error": {"type": "string"}},
                                             "required": ["error"]}}},
        "security": [{"bearer": []}],
        "paths": paths,
    }


@bp.get("/api/openapi.json")
def openapi():
    return jsonify(spec())
