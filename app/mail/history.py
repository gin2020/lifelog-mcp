"""Descending, snapshot-bounded UID scans. All unsupported predicates run locally."""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from time import monotonic
from unicodedata import normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.mail.imap import MAX_MESSAGE, MONTHS
from app.mail.mime import metadata, unpack
from app.mail.security import MailError, seal, unseal


def encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


def folded(value):
    return normalize("NFC", value).casefold()


@dataclass(frozen=True)
class Filters:
    sender: str | None = None
    recipient: str | None = None
    subject: str | None = None
    text: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    timezone: str = "Europe/Moscow"
    has_attachments: bool | None = None
    attachment_name: str | None = None
    seen: bool | None = None

    def criteria(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise MailError("invalid_period")
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise MailError("invalid_timezone") from None
        # IMAP compares calendar days ignoring the offset. Widen before checking locally.
        result = []
        for field, day, shift in (("SENTSINCE", self.date_from, -2), ("SENTBEFORE", self.date_to, 3)):
            if day:
                try:
                    d = day + timedelta(days=shift)
                except OverflowError:
                    continue
                result.extend([field, f"{d.day}-{MONTHS[d.month-1]}-{d.year:04}"])
        if self.seen is not None:
            result.append("SEEN" if self.seen else "UNSEEN")
        return result

    def matches(self, item):
        if self.seen is not None and item["seen"] != self.seen:
            return False
        if self.date_from or self.date_to:
            if not item["date"]:
                return False
            day = datetime.fromisoformat(item["date"]).astimezone(ZoneInfo(self.timezone)).date()
            if (self.date_from and day < self.date_from) or (self.date_to and day > self.date_to):
                return False
        for query, values in ((self.sender, item["from"]), (self.recipient, item["to"] + item["cc"] + item["bcc"])):
            if query and not any(folded(query) == folded(v) if "@" in query else folded(query) in folded(v)
                                 for v in values):
                return False
        return not self.subject or folded(self.subject) in folded(item["subject"])

    def body_matches(self, text, files):
        if self.has_attachments is not None and self.has_attachments != bool(files):
            return False
        if self.attachment_name and not any(folded(self.attachment_name) in folded(f["filename"]) for f in files):
            return False
        return not self.text or folded(self.text) in folded(text)


def links(item):
    return set(item["references"] + item["in_reply_to"] + ([item["message_id"]] if item["message_id"] else []))


def history(account, box, filters, limit, cursor, thread_uid=None):
    """Continue even on empty pages. Repeat a thread pass if new ancestors were found."""
    criteria = filters.criteria()
    digest = sha256(json.dumps(asdict(filters), default=str).encode()).hexdigest()
    context = ["cursor", account.user_id, account.id, str(account.connected_at), box.name, digest, thread_uid]
    if cursor:
        state = unseal(context, cursor)
        if state["validity"] != box.validity:
            raise MailError("uidvalidity_changed")
    else:
        state = dict(validity=box.validity, upper=box.high, high=box.high, ids=[], emitted=[], changed=False)
        if thread_uid:
            seed = metadata(account.id, box, box.headers([thread_uid])[thread_uid])
            state["ids"] = sorted(links(seed))
    found, skipped = [], []
    total, scanned, transferred, windows = 0, 0, 0, 0
    start = monotonic()
    known, emitted = set(state["ids"]), set(state["emitted"])
    high = state["high"]
    stop = False
    while high and not stop and windows < 4:
        low = max(1, high - 49999)
        uids = box.uids(low, high, criteria)[::-1]
        windows += 1
        for index in range(0, len(uids), 40):
            batch = uids[index:index + 40]
            headers = box.headers(batch)
            for uid in batch:
                if scanned >= 400 or (scanned and monotonic() - start > 12):
                    stop = True
                    break
                scanned += 1
                header = headers[uid]
                try:
                    item = metadata(account.id, box, header)
                except MailError as exc:
                    skipped.append({"uid": uid, "reason": str(exc)})
                    high = uid - 1
                    continue
                if thread_uid:
                    related = links(item)
                    if uid in emitted or (uid != thread_uid and not related.intersection(known)):
                        high = uid - 1
                        continue
                    if related - known:
                        state["changed"] = True
                        known.update(related)
                    emitted.add(uid)
                elif not filters.matches(item):
                    high = uid - 1
                    continue
                else:
                    if transferred and transferred + header.size > MAX_MESSAGE:
                        stop = True
                        break
                    try:
                        raw = box.raw(header)
                        transferred += len(raw)
                        text, files, _ = unpack(raw)
                    except MailError as exc:
                        if str(exc) not in {"message_too_large", "malformed_mime", "mime_too_complex"}:
                            raise
                        skipped.append({"uid": uid, "reason": str(exc)})
                        if filters.text or filters.attachment_name or filters.has_attachments is not None:
                            high = uid - 1
                            continue
                        item.update(attachments=None, warning=str(exc))
                    else:
                        if not filters.body_matches(text, files):
                            high = uid - 1
                            continue
                        item["attachments"] = files
                size = encoded_size(item)
                if total + size > 32000 and found:
                    emitted.discard(uid)
                    stop = True
                    break
                if size > 32000:
                    skipped.append({"uid": uid, "reason": "metadata_too_large"})
                else:
                    found.append(item)
                    total += size
                high = uid - 1
                if len(found) >= limit:
                    stop = True
                    break
            if stop:
                break
        if not stop:
            high = low - 1
    if not high and state["changed"]:
        high, state["changed"] = state["upper"], False
    state.update(high=high, ids=sorted(known), emitted=sorted(emitted),
                 incomplete=bool(skipped or state.get("incomplete")))
    next_cursor = seal(context, state) if high else None
    if next_cursor and len(next_cursor) > 16000:
        raise MailError("thread_too_large")
    return dict(messages=found, next_cursor=next_cursor, scanned=scanned, skipped=skipped,
                complete=not next_cursor and not state["incomplete"], uidvalidity=box.validity, folder=box.name)
