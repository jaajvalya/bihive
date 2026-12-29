"""In-app notifications and email."""

import logging
import smtplib
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Notification, UserAccount, UserRole
from ..security.secrets import secret_store
from .settings import get_setting

log = logging.getLogger("bihive.notify")


def notify(db: Session, user_ids, kind: str, title: str, body: str = "", link: str = "", *, email: bool = False):
    people = db.scalars(
        select(UserAccount).where(UserAccount.id.in_({u for u in user_ids if u}), UserAccount.disabled.is_(False))
    )
    for person in people:
        db.add(Notification(user_id=person.id, kind=kind, title=title[:300], body=body, link=link))
        if email:
            send_email(db, person.email, title, body, link)


def users_with_role(db: Session, role: str) -> list[str]:
    return list(db.scalars(select(UserRole.user_id).where(UserRole.role_name == role)))


def send_email(
    db: Session, to: str, subject: str, body: str, link: str = "", attachment: tuple[str, bytes] | None = None
) -> None:
    settings = get_settings()
    message = EmailMessage()
    message["From"], message["To"] = get_setting(db, "email_sender"), to
    message["Subject"] = subject.replace("\r", " ").replace("\n", " ")
    message.set_content(body + (f"\n\nOpen in BIHive: {settings.public_url}{link}" if link else ""))
    if attachment:
        name, content = attachment
        message.add_attachment(content, maintype="application", subtype="octet-stream", filename=name)
    if not settings.smtp_host:
        # Without a mail server, messages are kept as files so local runs can be inspected.
        folder = settings.data_dir / "outbox"
        folder.mkdir(exist_ok=True)
        (folder / f"{message['To']}-{abs(hash(message.as_string()))}.eml").write_bytes(bytes(message))
        return
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
        server.starttls()
        if settings.smtp_username:
            server.login(settings.smtp_username, secret_store().get(settings.smtp_password_name))
        server.send_message(message)
