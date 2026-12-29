"""Newest-first Telegram history using exclusive MTProto message offsets."""

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel
from typing_extensions import TypedDict

from app.services.telegram_session_crypto import TelegramSessionCrypto


class TelegramHistoryPage(TypedDict):
    messages: list[dict[str, Any]]
    count: int
    has_more: bool
    next_cursor: str | None
    oldest_ms: int | None
    newest_ms: int | None


class TelegramHistoryCursor(BaseModel, frozen=True):
    kind: Literal["telegram-history-v1"]
    scope: tuple[int, int, int, int]  # user, account, allowlist entry, Telegram peer
    since_ms: int
    until_ms: int | None
    before_id: int = 0

    @classmethod
    def open(
        cls, crypto: TelegramSessionCrypto, scope: tuple[int, int, int, int],
        cursor: str | None, since_ms: int | None, until_ms: int | None,
    ) -> "TelegramHistoryCursor":
        if cursor is not None:
            try:
                if not cursor.isascii() or not 1 <= len(cursor) <= 1024:
                    raise ValueError
                state = cls.model_validate_json(crypto.decrypt(cursor), strict=True)
                if (state.scope != scope or state.before_id <= 0
                        or since_ms not in (None, state.since_ms)
                        or until_ms not in (None, state.until_ms)):
                    raise ValueError
                return state
            except ValueError:
                raise ValueError("Invalid Telegram history cursor, peer or date range") from None
        start = since_ms if since_ms is not None else 0
        if not 0 <= start < (until_ms if until_ms is not None else 2**53) <= 2**53:
            raise ValueError("Use Unix milliseconds with 0 <= since_ms < until_ms")
        return cls(kind="telegram-history-v1", scope=scope, since_ms=start, until_ms=until_ms)

    def offsets(self) -> dict[str, int]:
        if self.before_id:
            return {"offset_id": self.before_id}
        # Telegram dates are whole seconds. Round the exclusive bound up.
        if self.until_ms is not None and self.until_ms <= 2_147_483_647_000:
            return {"offset_date": (self.until_ms + 999) // 1000}
        return {}

    def page(
        self, rows: list[dict[str, Any]], limit: int, crypto: TelegramSessionCrypto,
    ) -> TelegramHistoryPage:
        messages = []
        stamps = []
        previous = self.before_id
        for row in rows:
            mid, date = row.get("id"), row.get("date")
            if type(mid) is not int or mid <= 0 or (previous and mid >= previous):
                raise ValueError("Telegram history did not advance")
            previous = mid
            if not isinstance(date, datetime):
                raise ValueError("Missing Telegram history timestamp")
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            stamp = int(date.timestamp() * 1000)
            if self.until_ms is not None and stamp >= self.until_ms:
                raise ValueError("Telegram returned history outside the requested range")
            if stamp < self.since_ms:
                break
            stamps.append(stamp)
            messages.append(row)

        # The extra row is only a lookahead. Include it on the next page.
        more = len(messages) > limit
        token = None
        if more:
            state = self.model_copy(update={"before_id": messages[limit - 1]["id"]})
            token = crypto.encrypt(state.model_dump_json())
        return TelegramHistoryPage(
            messages=messages[:limit], count=min(len(messages), limit),
            has_more=more, next_cursor=token,
            oldest_ms=min(stamps[:limit], default=None), newest_ms=max(stamps[:limit], default=None),
        )
