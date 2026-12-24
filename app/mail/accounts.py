"""Ownership, credential lifecycle and explicit sender opt-in."""

from sqlalchemy import select, update

from app.db.models.mail import MailAccount, MailContact
from app.mail import imap
from app.mail.security import MailError, address, binding, label, now, seal


def owned(db, user_id, account_id, *, lock=False):
    stmt = select(MailAccount).where(MailAccount.id == account_id, MailAccount.user_id == user_id)
    account = db.scalar(stmt.with_for_update() if lock else stmt)
    if account is None:
        raise MailError("account_not_found")
    return account


def summary(account):
    status = "disconnected" if not account.secret else "error" if account.error else "active"
    return dict(account_id=account.id, provider=account.provider, email=account.email, label=account.label,
                status=status, connected_at=account.connected_at.isoformat(),
                last_sync=account.last_sync.isoformat() if account.last_sync else None, error=account.error)


def provision(db, user_id, email, name, password):
    email = address(email)
    if not email.isascii() or not password or not password.isascii() or not password.isprintable():
        raise MailError("invalid_login_format")
    name = label(name)
    account = db.scalar(select(MailAccount).where(
        MailAccount.user_id == user_id, MailAccount.email == email, MailAccount.provider == "yandex"
    ).with_for_update())
    if not account:
        account = MailAccount(user_id=user_id, provider="yandex", email=email, label=name, connected_at=now())
        db.add(account)
        db.flush()
    with imap.connect(account, password) as box:
        box.select()
    account.secret = seal(binding(account), password)
    account.label = name
    account.connected_at = account.last_sync = now()
    account.failures, account.error, account.next_poll = 0, None, None
    return account


def disconnect(db, account):
    account.secret = account.error = account.next_poll = None
    account.failures = 0
    db.execute(update(MailContact).where(MailContact.account_id == account.id)
               .values(enabled=False, uidvalidity=None, last_uid=None))


def change_contact(db, account, sender, action):
    sender = address(sender)
    contact = db.scalar(select(MailContact).where(
        MailContact.account_id == account.id, MailContact.sender == sender
    ))
    if action == "allow" and not contact:
        contact = MailContact(account_id=account.id, sender=sender, enabled=False)
        db.add(contact)
    if not contact:
        raise MailError("sender_not_allowed")
    if action == "remove":
        db.delete(contact)
        return {"sender": sender, "removed": True}
    if action == "disable":
        contact.enabled = False
    if action == "enable" and not contact.enabled:
        if not account.secret:
            raise MailError("disconnected")
        with imap.connect(account) as box:
            box.select()
            contact.uidvalidity, contact.last_uid = box.validity, box.high
        contact.enabled = True
        account.next_poll = None
    return {"sender": sender, "monitoring": contact.enabled}
