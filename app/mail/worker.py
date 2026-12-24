"""Claim one account, fetch From headers only and commit watermarks with the outbox."""

from datetime import timedelta
import logging

from sqlalchemy import or_, select

from app.config.settings import get_settings
from app.db.database import SessionLocal
from app.db.models.mail import MailAccount, MailContact
from app.db.models.user import User
from app.mail import imap
from app.mail.mime import sender
from app.mail.security import MailError, now
from app.services.notification_outbox_service import NotificationOutboxService


def interval():
    return max(10, get_settings().mail_poll_interval_seconds)


def poll(account, contacts):
    """No changes on network failure. Bound the UID search even on sparse mailboxes."""
    with imap.connect(account) as box:
        box.select()
        low = min((c.last_uid + 1 for c in contacts
                   if c.uidvalidity == box.validity and c.last_uid is not None), default=box.high + 1)
        high = min(box.high, low + 49999)
        ids = box.uids(low, high)
        if len(ids) > 200:
            ids = ids[:200]
            high = ids[-1]
        messages = {}
        for i in range(0, len(ids), 40):
            for uid, header in box.headers(ids[i:i+40], sender_only=True).items():
                messages[uid] = sender(header.data)
        return box.validity, box.high, high, messages


def run_once():
    with SessionLocal.begin() as db:
        # All configuration writers also lock the account. A crash rolls back both
        # the outbox and the cursor. Other workers skip this account during I/O.
        account = db.scalar(
            select(MailAccount).join(User).where(
                User.is_active.is_(True), MailAccount.secret.is_not(None),
                or_(MailAccount.next_poll.is_(None), MailAccount.next_poll <= now()),
                select(MailContact.id).where(MailContact.account_id == MailAccount.id,
                                             MailContact.enabled.is_(True)).exists(),
            ).order_by(MailAccount.next_poll.asc().nullsfirst(), MailAccount.id)
            .limit(1).with_for_update(of=MailAccount, skip_locked=True)
        )
        if not account:
            return False
        contacts = db.scalars(select(MailContact).where(
            MailContact.account_id == account.id, MailContact.enabled.is_(True)
        )).all()
        try:
            validity, latest, high, messages = poll(account, contacts)
        except Exception as exc:
            account.error = str(exc) if isinstance(exc, MailError) else "poll_failed"
            account.failures = min(8, account.failures + 1)
            delay = min(3600, interval() * 2**account.failures)
            if account.error == "authentication_failed":
                delay = 3600
            account.next_poll = now() + timedelta(seconds=delay)
            logging.warning("Mail poll failed account_id=%d code=%s", account.id, account.error)
            return True

        for contact in contacts:
            if contact.uidvalidity != validity or contact.last_uid is None:
                contact.uidvalidity, contact.last_uid = validity, latest
                continue
            hits = [uid for uid, value in messages.items() if uid > contact.last_uid and value == contact.sender]
            if hits:
                NotificationOutboxService(db).enqueue_event(
                    user_id=account.user_id, aggregate_type="mail_contact", aggregate_id=contact.id,
                    event_type="mail.new_messages",
                    payload={"account_id": account.id, "account_label": account.label,
                             "sender": contact.sender, "message_count": len(hits),
                             "uidvalidity": validity, "last_uid": max(hits)},
                )
            contact.last_uid = max(contact.last_uid, high)
        account.error, account.failures, account.last_sync = None, 0, now()
        account.next_poll = now() + timedelta(seconds=interval() if high == latest else 1)
        return True
