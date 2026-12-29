"""The permission matrix from FSD section 1. Anything not listed is denied."""

VIEWER, AUTHOR, STEWARD, ADMIN, AUDITOR = (
    "Viewer",
    "Report Author",
    "Data Steward",
    "Platform Admin",
    "Auditor",
)

ROLES = {
    VIEWER: "Opens, filters and exports dashboards, requests reports and receives alerts",
    AUTHOR: "Builds dashboards, defines KPIs and KRIs and uses recommendations",
    STEWARD: "Maintains and approves definitions",
    ADMIN: "Manages connections, users, policies and settings",
    AUDITOR: "Reads and exports logs",
}

_DATA = {VIEWER, AUTHOR, STEWARD, ADMIN}

MATRIX: dict[str, set[str]] = {
    "dashboards.view": _DATA,
    "reports.request": _DATA,
    "exports.create": _DATA,
    "glossary.view": _DATA,
    "dashboards.create": {AUTHOR, ADMIN},
    "recommendations.use": {AUTHOR, STEWARD, ADMIN},
    "indicators.define": {AUTHOR, STEWARD, ADMIN},
    "definitions.approve": {STEWARD},
    "glossary.edit": {STEWARD},
    "glossary.suggest": {VIEWER, AUTHOR, STEWARD},
    "instructions.use": {AUTHOR, STEWARD, ADMIN},
    "schedules.create": {AUTHOR, STEWARD, ADMIN},
    "platform.manage": {ADMIN},
    "logs.read": {ADMIN, AUDITOR},
}


def permissions_for(roles: set[str]) -> set[str]:
    return {permission for permission, allowed in MATRIX.items() if roles & allowed}
