"""Mail ownership and per-sender INBOX notification watermarks."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base
from app.db.types import PrimaryKeyInteger


class MailAccount(Base):
    __tablename__ = "mail_accounts"
    __table_args__ = (UniqueConstraint("user_id", "provider", "email"),)

    id: Mapped[int] = mapped_column(PrimaryKeyInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(32))
    email: Mapped[str] = mapped_column(String(254))
    label: Mapped[str] = mapped_column(String(100))
    secret: Mapped[str | None]
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(64))
    failures: Mapped[int] = mapped_column(default=0)
    next_poll: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MailContact(Base):
    __tablename__ = "mail_contacts"
    __table_args__ = (UniqueConstraint("account_id", "sender"),)

    id: Mapped[int] = mapped_column(PrimaryKeyInteger, Identity(), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("mail_accounts.id", ondelete="CASCADE"))
    sender: Mapped[str] = mapped_column(String(254))
    enabled: Mapped[bool] = mapped_column(default=False)
    uidvalidity: Mapped[int | None] = mapped_column(BigInteger)
    last_uid: Mapped[int | None] = mapped_column(BigInteger)
