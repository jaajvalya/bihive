"""Platform settings: defaults, validation and typed access."""

from zoneinfo import available_timezones

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import Invalid
from ..models import Setting

DATA_ROLES = ["Viewer", "Report Author", "Data Steward", "Platform Admin"]
AI_FEATURES = ["recommendations", "definitions", "insights", "instructions", "adhoc"]

DEFAULTS = {
    "timezone": "America/New_York",
    "fiscal_year_start_month": 1,
    "currency": "USD",
    "session_idle_minutes": 30,
    "session_absolute_hours": 12,
    "email_sender": "bihive@example.com",
    "logo_text": "Rheem workspace",
    "local_login_enabled": False,
    "audit_days": 400,
    "system_days": 90,
    "excel_row_limit": 100_000,
    "csv_row_limit": 1_000_000,
    "export_roles": DATA_ROLES,
    "ai_enabled": True,
    "ai_features": {name: True for name in AI_FEATURES},
    "ai_model": "",
    "ai_small_model": "",
    "ai_embedding_model": "",
    "ai_monthly_budget_usd": 500.0,
    "ai_user_monthly_calls": 500,
    "ai_usd_per_million_input": 2.5,
    "ai_usd_per_million_output": 10.0,
}

_RANGES = {
    "fiscal_year_start_month": (1, 12),
    "session_idle_minutes": (5, 30),
    "session_absolute_hours": (1, 12),
    "audit_days": (30, 3650),
    "system_days": (7, 3650),
    "excel_row_limit": (100, 100_000),
    "csv_row_limit": (100, 1_000_000),
    "ai_monthly_budget_usd": (0, 1_000_000),
    "ai_user_monthly_calls": (0, 1_000_000),
    "ai_usd_per_million_input": (0, 1000),
    "ai_usd_per_million_output": (0, 1000),
}


def all_settings(db: Session) -> dict:
    stored = {row.name: row.value["v"] for row in db.scalars(select(Setting))}
    return {name: stored.get(name, default) for name, default in DEFAULTS.items()}


def get_setting(db: Session, name: str):
    row = db.scalar(select(Setting).where(Setting.name == name))
    return row.value["v"] if row else DEFAULTS[name]


def _validate(name: str, value):
    if name not in DEFAULTS:
        raise Invalid(f"Unknown setting: {name}")
    default = DEFAULTS[name]
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, int | float):
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        if ok and isinstance(default, int) and value != int(value):
            ok = False
    else:
        ok = isinstance(value, type(default))
    if not ok:
        raise Invalid(f"{name} has the wrong type")
    if name in _RANGES:
        low, high = _RANGES[name]
        if not low <= value <= high:
            raise Invalid(f"{name} must be between {low:,} and {high:,}")
    if name == "timezone" and value not in available_timezones():
        raise Invalid("Choose a time zone from the list")
    if name == "currency" and not (len(value) == 3 and value.isalpha() and value.isupper()):
        raise Invalid("Currency must be a three-letter code such as USD")
    if name == "email_sender" and "@" not in value:
        raise Invalid("Enter a valid sender address")
    if name == "export_roles" and set(value) - set(DATA_ROLES):
        raise Invalid("Unknown role in export permission")
    if name == "ai_features" and (set(value) - set(AI_FEATURES) or not all(isinstance(v, bool) for v in value.values())):
        raise Invalid("Unknown AI feature")
    return value


def update_settings(db: Session, changes: dict) -> dict:
    """Validates every change first, then saves. Returns {name: {"old", "new"}} for the audit log."""
    current = all_settings(db)
    if "ai_features" in changes and isinstance(changes["ai_features"], dict):
        changes["ai_features"] = {**current["ai_features"], **changes["ai_features"]}
    checked = {name: _validate(name, value) for name, value in changes.items()}
    applied = {}
    for name, value in checked.items():
        if value == current[name]:
            continue
        row = db.scalar(select(Setting).where(Setting.name == name))
        if row:
            row.value = {"v": value}
        else:
            db.add(Setting(name=name, value={"v": value}))
        applied[name] = {"old": current[name], "new": value}
    return applied
