"""The role matrix from the functional specification, checked against every route."""

import pytest
from fastapi.routing import APIRoute

from bihive.app import app
from bihive.security.rbac import ADMIN, AUDITOR, AUTHOR, MATRIX, STEWARD, VIEWER

from .conftest import API

ROLE_OF = {"viewer": VIEWER, "author": AUTHOR, "steward": STEWARD, "admin": ADMIN, "auditor": AUDITOR}
UNKNOWN = "00000000-0000-4000-8000-000000000000"
# Routes open before sign-in, or to every signed-in person.
OPEN = {"/auth/options", "/auth/login", "/auth/callback", "/auth/local", "/auth/demo", "/health"}
SIGNED_IN = {
    "/auth/logout", "/me", "/me/active", "/me/preview", "/notifications", "/notifications/read",
    "/exports", "/exports/{item_id}/file", "/datasets", "/datasets/import", "/datasets/{item_id}", "/fields/{item_id}",
    "/terms/import",
}  # fmt: skip

# Expected access, written out by hand from the specification and not read from the code.
EXPECTED = {
    "dashboards.view": {VIEWER, AUTHOR, STEWARD, ADMIN},
    "reports.request": {VIEWER, AUTHOR, STEWARD, ADMIN},
    "exports.create": {VIEWER, AUTHOR, STEWARD, ADMIN},
    "glossary.view": {VIEWER, AUTHOR, STEWARD, ADMIN},
    "platform.manage": {ADMIN},
}


def routes():
    found = []

    def walk(items, prefix=""):
        for route in items:
            if isinstance(route, APIRoute):
                found.append((sorted(route.methods)[0], prefix + route.path, route))
            elif getattr(route, "original_router", None) is not None:
                walk(route.original_router.routes, prefix + route.include_context.prefix)

    walk(app.routes)
    return [(m, p.removeprefix(API), r) for m, p, r in found if p.startswith(API) and r.include_in_schema]


def permission_of(route) -> str | None:
    def search(dependant):
        permission = getattr(dependant.call, "permission", None)
        return permission or next((p for p in map(search, dependant.dependencies) if p), None)

    return search(route.dependant)


def test_matrix_matches_the_specification():
    for permission, roles in EXPECTED.items():
        assert MATRIX[permission] == roles, permission
    assert AUTHOR not in MATRIX["definitions.approve"]
    assert VIEWER not in MATRIX["dashboards.create"]
    assert MATRIX["logs.read"] >= {AUDITOR, ADMIN}
    assert not any(AUDITOR in roles for name, roles in MATRIX.items() if name != "logs.read")


def test_every_route_declares_who_may_call_it():
    assert len(routes()) > 100
    undeclared = {p for _, p, r in routes() if not permission_of(r)} - OPEN - SIGNED_IN
    assert undeclared == set()


@pytest.mark.parametrize("role", ROLE_OF)
def test_roles_are_refused_outside_the_matrix(people, role):
    person = people[role]
    for method, path, route in routes():
        permission = permission_of(route)
        if not permission or ROLE_OF[role] in MATRIX[permission]:
            continue
        address = path
        for name in ("item_id", "key", "version", "kind"):
            address = address.replace("{" + name + "}", "1" if name == "version" else UNKNOWN)
        response = person.call(method, address, {} if method != "GET" else None)
        # The body is empty, so 422 would mean the permission check did not come first.
        assert response.status_code == 403, f"{method} {path}"


def test_refusals_are_logged(viewer, auditor):
    viewer.get("/users", status=403)
    entry = auditor.get("/audit-events?action=access.denied")["items"][0]
    assert entry["result"] == "denied"
    assert entry["object_name"] == "GET /api/v1/users"
    assert entry["user_name"] == "grace.lin@example.com"


def test_calls_without_a_session_are_refused(viewer):
    for method, path, _ in routes():
        if path in OPEN:
            continue
        address = path.replace("{item_id}", UNKNOWN).replace("{key}", UNKNOWN).replace("{version}", "1").replace("{kind}", "audit")
        viewer.client.cookies.clear()
        response = viewer.client.request(method, API + address, json={})
        assert response.status_code == 401, f"{method} {path}"


def test_writes_need_the_csrf_token(author):
    response = author.client.post(f"{API}/notifications/read")
    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"
