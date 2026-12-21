"""Queries shared by MAX tools and the monitoring worker."""

from datetime import datetime, timezone

from sqlalchemy import select, update

from app.db.database import SessionLocal
from app.db.models.max_user import MaxAccount, MaxAllowedChat, MaxChatMonitor


def is_expired(deadline: datetime) -> bool:
    # SQLite drops the offset from UTC timestamps. PostgreSQL may return a local offset.
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return deadline <= datetime.now(timezone.utc)


def active_monitors():
    """The separate foreign keys alone do not ensure a common owner and account."""
    return (
        select(MaxChatMonitor, MaxAllowedChat, MaxAccount)
        .join_from(MaxChatMonitor, MaxAllowedChat, MaxAllowedChat.id == MaxChatMonitor.allowed_chat_id)
        .join_from(MaxChatMonitor, MaxAccount, MaxAccount.id == MaxChatMonitor.account_id)
        .where(
            MaxChatMonitor.user_id == MaxAccount.user_id,
            MaxAllowedChat.user_id == MaxAccount.user_id,
            MaxAllowedChat.account_id == MaxAccount.id,
            MaxAccount.status == "active",
            MaxAccount.session_ciphertext.is_not(None),
            MaxChatMonitor.is_active.is_(True),
            MaxAllowedChat.is_enabled.is_(True),
        )
    )


def record_session_result(account: MaxAccount, *, ciphertext: str | None = None, error: str | None = None) -> None:
    """Only the client that opened this exact session may update it."""
    query = update(MaxAccount).where(
        MaxAccount.id == account.id,
        MaxAccount.user_id == account.user_id,
        MaxAccount.status == "active",
        MaxAccount.session_ciphertext == account.session_ciphertext,
    )
    if error is not None:
        query = query.values(last_error=error[:1000])
    else:
        query = query.values(last_sync_at=datetime.now(timezone.utc), last_error=None)
        if ciphertext is not None:
            query = query.values(session_ciphertext=ciphertext)
    with SessionLocal() as db:
        changed = db.execute(query).rowcount
        db.commit()
    if changed and ciphertext is not None:
        account.session_ciphertext = ciphertext
