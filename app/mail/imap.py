"""Small read-only IMAP adapter. No caller-supplied hosts or raw search expressions."""

import base64
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
import imaplib
import re
import ssl

from app.mail.security import MailError, binding, unseal


@dataclass(frozen=True)
class Provider:
    hosts: tuple[str, ...]
    port: int = 993


PROVIDERS = {"yandex": Provider(("imap.yandex.ru", "imap.ya.ru"))}
MAX_MESSAGE = 16 * 1024 * 1024
MAX_HEADER = 65536
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
ROLES = {
    "inbox": ("inbox", "входящие"),
    "sent": ("sent", "sent items", "sent mail", "отправленные"),
    "drafts": ("drafts", "черновики"),
    "archive": ("archive", "архив"),
    "trash": ("trash", "удаленные", "удалённые"),
    "junk": ("spam", "junk", "спам"),
}


class BoundedIMAP(imaplib.IMAP4_SSL):
    def _log(self, *args):
        # imaplib otherwise keeps a trace including LOGIN and message headers.
        pass

    def read(self, size):
        if size > MAX_MESSAGE:
            raise MailError("message_too_large")
        return super().read(size)


@contextmanager
def connect(account, password=None):
    provider = PROVIDERS.get(account.provider)
    if not provider:
        raise MailError("unsupported_provider")
    if password is None:
        password = unseal(binding(account), account.secret)
    client = None
    try:
        for host in provider.hosts:
            try:
                client = BoundedIMAP(host, provider.port, ssl_context=ssl.create_default_context(), timeout=12)
                break
            except ssl.SSLError:
                raise
            except (OSError, imaplib.IMAP4.abort):
                continue
        if client is None:
            raise MailError("imap_unavailable")
        try:
            client.login(account.email, password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise MailError("authentication_failed") from None
        yield Mailbox(client)
    except ssl.SSLError:
        raise MailError("tls_error") from None
    except (OSError, imaplib.IMAP4.abort):
        raise MailError("imap_unavailable") from None
    except imaplib.IMAP4.error:
        raise MailError("imap_error") from None
    finally:
        if client is not None:
            with suppress(Exception):
                client.logout()


def decode_folder(raw: bytes) -> str:
    """IMAP modified UTF-7 (UTF8=ACCEPT is deliberately never enabled)."""
    def decode(match):
        data = match[1].encode().replace(b",", b"/")
        return base64.b64decode(data + b"===").decode("utf-16-be") if data else "&"

    return re.sub(r"&([A-Za-z0-9+,]*)-", decode, raw.decode("ascii"))


def folders(rows):
    result = []
    for row in rows:
        if row in (None, b""):
            continue
        prefix, literal = row if isinstance(row, tuple) else (row, None)
        match = re.fullmatch(rb'\(([^)]*)\) (?:NIL|"(?:\\.|[^"])*") (.+)', prefix)
        if not match:
            raise MailError("unsupported_folder_format")
        flags = match[1].decode("ascii").lower().split()
        if "\\noselect" in flags or "\\nonexistent" in flags:
            continue
        raw = literal if literal is not None else match[2]
        if literal is None and raw.startswith(b'"'):
            raw = re.sub(rb'\\(.)', rb'\1', raw[1:-1])
        name = decode_folder(raw)
        if not name.isprintable() or len(name) > 512:
            raise MailError("invalid_folder")
        role = next((r for r in ROLES if "\\" + r in flags), None)
        if "\\spam" in flags:
            role = "junk"
        result.append({"name": name, "role": role, "raw": raw})
    assigned = {item["role"] for item in result}
    for item in result:
        if not item["role"]:
            item["role"] = next((r for r, names in ROLES.items()
                                 if r not in assigned and item["name"].casefold() in names), None)
    return result


def checked(response):
    status, data = response
    if status != "OK":
        raise MailError("imap_error")
    return data


def internal_date(data):
    match = re.search(rb'INTERNALDATE "([^"]+)"', data, re.I)
    if match:
        try:
            day, month, rest = match[1].decode().strip().split("-", 2)
            return datetime.strptime(f"{day}-{MONTHS.index(month.title()) + 1}-{rest}", "%d-%m-%Y %H:%M:%S %z")
        except ValueError:
            pass
    return None


@dataclass
class Header:
    uid: int
    size: int
    seen: bool
    received: datetime | None
    data: bytes


class Mailbox:
    def __init__(self, client):
        self.client = client

    def folders(self):
        # Yandex advertises XLIST, which can return roles missing from LIST.
        if "XLIST" in getattr(self.client, "capabilities", ()):
            try:
                status, _ = self.client.xatom("XLIST", '""', "*")
                if status == "OK":
                    items = folders(self.client.response("XLIST")[1])
                    if items:
                        return items
            except imaplib.IMAP4.abort:
                raise
            except (imaplib.IMAP4.error, MailError, ValueError):
                pass
        return folders(checked(self.client.list()))

    def select(self, folder="inbox", validity=None):
        if folder in ("inbox", "INBOX"):
            raw, self.name = b"INBOX", "INBOX"
        else:
            items = self.folders()
            matches = [f for f in items if f["role"] == folder] if folder in ROLES else []
            if not matches:
                matches = [f for f in items if f["name"] == folder.removeprefix("name:")]
            if len(matches) != 1:
                raise MailError("folder_missing_or_ambiguous")
            raw, self.name = matches[0]["raw"], matches[0]["name"]
        quoted = b'"' + raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        checked(self.client.select(quoted, readonly=True))
        self.validity = self._number("UIDVALIDITY")
        self.high = self._number("UIDNEXT") - 1
        if validity is not None and validity != self.validity:
            raise MailError("uidvalidity_changed")

    def _number(self, key):
        value = self.client.response(key)[1][0]
        if not value or not value.isdigit() or int(value) <= 0:
            raise MailError("missing_uid_state")
        return int(value)

    def uids(self, low, high, criteria=()):
        if high < low:
            return []
        args = ("SEARCH", None, "UID", f"{low}:{high}")
        try:
            data = checked(self.client.uid(*args, *criteria))
        except imaplib.IMAP4.abort:
            raise
        except (imaplib.IMAP4.error, MailError):
            if not criteria:
                raise
            data = checked(self.client.uid(*args))
        if not data or data[0] is None:
            raise MailError("incomplete_search")
        return sorted({int(x) for x in data[0].split() if low <= int(x) <= high})

    def headers(self, uids, *, sender_only=False):
        if not uids:
            return {}
        fields = "FROM" if sender_only else "FROM TO CC BCC DATE SUBJECT MESSAGE-ID REFERENCES IN-REPLY-TO"
        query = f"(UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({fields})]<0.{MAX_HEADER}>)"
        data = checked(self.client.uid("FETCH", ",".join(map(str, uids)), query))
        result = {}
        for i, row in enumerate(data):
            if not isinstance(row, tuple):
                continue
            meta, value = row
            if i + 1 < len(data) and isinstance(data[i + 1], bytes):
                meta += b" " + data[i + 1]
            uid = re.search(rb'\bUID (\d+)', meta, re.I)
            size = re.search(rb'\bRFC822.SIZE (\d+)', meta, re.I)
            flags = re.search(rb'\bFLAGS \(([^)]*)\)', meta, re.I)
            if not uid or not size or not flags:
                raise MailError("incomplete_header")
            key = int(uid[1])
            result[key] = Header(key, int(size[1]), b"\\seen" in flags[1].lower().split(), internal_date(meta), value)
        if result.keys() != set(uids):
            raise MailError("message_missing_retry")
        return result

    def raw(self, header):
        if header.size > MAX_MESSAGE:
            raise MailError("message_too_large")
        data = checked(self.client.uid("FETCH", str(header.uid), "(UID BODY.PEEK[])"))
        for i, row in enumerate(data):
            if isinstance(row, tuple):
                meta, raw = row
                if i + 1 < len(data) and isinstance(data[i + 1], bytes):
                    meta += b" " + data[i + 1]
                uid = re.search(rb'\bUID (\d+)', meta, re.I)
                if uid and int(uid[1]) == header.uid and len(raw) == header.size:
                    return raw
        raise MailError("message_missing_retry")
