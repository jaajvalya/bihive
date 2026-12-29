"""Writers for the audit log and the system log."""

from sqlalchemy.orm import Session

from .context import client_ip, correlation_id, redact
from .models import AuditEvent, SystemEvent, UserAccount


def audit(
    db: Session,
    action: str,
    *,
    user: UserAccount | None = None,
    user_name: str = "",
    object_type: str = "",
    object_id: str = "",
    object_name: str = "",
    result: str = "success",
    detail: dict | None = None,
) -> None:
    db.add(
        AuditEvent(
            user_id=user.id if user else None,
            user_name=user.email if user else user_name,
            action=action,
            object_type=object_type,
            object_id=str(object_id or ""),
            object_name=(object_name or "")[:300],
            result=result,
            detail=redact(detail or {}),
            ip=client_ip.get(),
            correlation_id=correlation_id.get(),
        )
    )


def system_event(
    db: Session, severity: str, area: str, message: str, *, link: str = "", detail: str = ""
) -> None:
    db.add(
        SystemEvent(
            severity=severity,
            area=area,
            message=redact(message),
            link=link,
            detail=redact(detail)[:4000],
            correlation_id=correlation_id.get(),
        )
    )
