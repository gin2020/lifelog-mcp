"""Only the CLI accepts credentials. Bind encrypted data to its purpose and owner."""

import json
import re
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken

from app.config.settings import get_settings


class MailError(Exception):
    """Only fixed, non-sensitive codes may cross the MCP boundary."""


def now():
    return datetime.now(timezone.utc)


def address(value: str) -> str:
    value = value.strip().casefold()
    if len(value) > 254 or not re.fullmatch(r"[\w.+%-]+@[\w.-]+\.[\w-]+", value):
        raise MailError("invalid_address")
    return value


def label(value: str) -> str:
    value = value.strip()
    if not value.isprintable() or not 1 <= len(value) <= 100:
        raise MailError("invalid_label")
    return value


def cipher():
    key = get_settings().mail_encryption_key
    try:
        if key:
            return Fernet(key.get_secret_value())
    except (ValueError, TypeError):
        pass
    raise MailError("mail_key_unavailable")


def seal(context: list, data) -> str:
    return cipher().encrypt(json.dumps([context, data]).encode()).decode()


def unseal(context: list, token: str):
    try:
        expected, data = json.loads(cipher().decrypt(token))
        if context == expected:
            return data
    except (InvalidToken, ValueError, TypeError):
        pass
    raise MailError("invalid_cursor" if context[0] == "cursor" else "invalid_credentials_store")


def binding(account):
    return ["password", account.user_id, account.id, account.provider, account.email]
