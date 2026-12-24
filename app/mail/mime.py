"""Decode untrusted mail into plain data. No rendering, URL resolution or file I/O."""

from datetime import timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from functools import wraps
from html.parser import HTMLParser
import re
import unicodedata

from app.mail.imap import MAX_HEADER
from app.mail.security import MailError


def guarded(func):
    @wraps(func)
    def decode(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except MailError:
            raise
        except Exception:
            raise MailError("malformed_mime") from None
    return decode


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "template", "iframe"):
            self.hidden += 1
        elif tag in ("p", "br", "div", "li", "tr"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "template", "iframe"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def safe_name(name):
    name = re.split(r"[/\\]", unicodedata.normalize("NFC", name))[-1]
    return "".join(c for c in name if c.isprintable() and c not in ':*?"<>|').strip(" .")[:180] or "file"


def parse(data):
    # Bound object amplification before feeding untrusted input to the email parser.
    if data.count(b"\n") > 400000 or data.count(b"\n--") > 1000:
        raise MailError("mime_too_complex")
    return BytesParser(policy=policy.default).parsebytes(data)


def addresses(msg, field):
    return [a.addr_spec for header in msg.get_all(field, []) for a in header.addresses if a.domain]


def sender(data):
    """Reject ambiguous, malformed or repeated From fields for monitoring."""
    try:
        if len(data) >= MAX_HEADER:
            return None
        msg = parse(data)
        values = msg.get_all("From", [])
        if len(values) == 1 and not values[0].defects and len(values[0].addresses) == 1:
            return values[0].addresses[0].addr_spec.casefold()
    except Exception:
        pass
    return None


@guarded
def metadata(account_id, box, header):
    if len(header.data) >= MAX_HEADER:
        raise MailError("header_too_large")
    msg = parse(header.data)
    try:
        date = parsedate_to_datetime(str(msg["Date"]))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        date = None

    def ids(field):
        return re.findall(r"<[^<>\s]+>", " ".join(map(str, msg.get_all(field, []))))

    return {
        "account_id": account_id, "folder": box.name, "uid": header.uid, "uidvalidity": box.validity,
        "message_id": next(iter(ids("Message-ID")), None), "in_reply_to": ids("In-Reply-To"),
        "references": ids("References"), "date": date.isoformat() if date else None,
        "received_at": header.received.isoformat() if header.received else None,
        "from": addresses(msg, "From"), "to": addresses(msg, "To"), "cc": addresses(msg, "Cc"),
        "bcc": addresses(msg, "Bcc"), "subject": str(msg.get("Subject", "")),
        "seen": header.seen, "size": header.size,
    }


def decode_text(data, charset):
    for encoding in (charset, "utf-8", "cp1251", "latin-1"):
        if encoding:
            try:
                return data.decode(encoding)
            except (LookupError, UnicodeError, ValueError):
                continue
    raise MailError("unknown_encoding")


@guarded
def unpack(raw, part_id=None):
    """Number MIME sections recursively, preserving inline files and attached messages."""
    files, plain, html = [], [], []
    selected = None

    def visit(part, path):
        nonlocal selected
        name = part.get_filename()
        mime = part.get_content_type()
        if part.get_content_maintype() == "multipart" and not name and part.is_multipart():
            for n, child in enumerate(part.iter_parts(), 1):
                visit(child, f"{path}.{n}" if path else str(n))
            return
        key = path or "1"
        data = part.get_payload(decode=True)
        if data is None:
            data = b"".join(child.as_bytes(policy=policy.SMTP) for child in part.iter_parts())
        if not name and not part.is_attachment() and mime in ("text/plain", "text/html"):
            (plain if mime == "text/plain" else html).append(decode_text(data, part.get_content_charset()))
            return
        entry = {"part_id": key, "filename": safe_name(name or f"part-{key}"),
                 "mime_type": mime, "size": len(data)}
        files.append(entry)
        if key == part_id:
            if any("Base64" in type(d).__name__ for d in part.defects):
                raise MailError("invalid_transfer_encoding")
            selected = (entry, data)

    visit(parse(raw), "")
    if part_id is not None and selected is None:
        raise MailError("attachment_not_found")
    if not plain and html:
        parser = VisibleText()
        parser.feed("\n".join(html))
        parser.close()
        plain = ["".join(parser.text)]
    return "\n".join(plain), files, selected
