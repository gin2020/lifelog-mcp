"""Stateless reverse pages over PyMax's millisecond-based CHAT_HISTORY."""

import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from typing_extensions import TypedDict

from pydantic import BaseModel

from app.services.max_session_crypto import MaxSessionCrypto
from app.services.max_user_api import MaxUserApiError


Message = dict[str, Any]
Fetch = Callable[[int, int], Awaitable[list[Message]]]
_BATCH = 100
_MAX_FETCHES = 8


class HistoryPage(TypedDict):
    messages: list[Message]
    count: int
    has_more: bool
    next_cursor: str | None
    oldest_ms: int | None
    newest_ms: int | None


class HistoryCursor(BaseModel, frozen=True):
    kind: Literal["max-history-v1"]
    scope: tuple[int, int, int, int]  # user, account, allowlist entry, MAX chat
    since_ms: int
    until_ms: int
    before: tuple[int, int] | None = None  # exclusive (time, numeric ID)

    @classmethod
    def open(
        cls, crypto: MaxSessionCrypto, scope: tuple[int, int, int, int],
        cursor: str | None, since_ms: int | None, until_ms: int | None,
    ) -> "HistoryCursor":
        if cursor is not None:
            try:
                if not cursor.isascii() or not 1 <= len(cursor) <= 1024:
                    raise ValueError
                state = cls.model_validate_json(crypto.decrypt(cursor), strict=True)
                if (state.scope != scope or state.before is None
                        or since_ms not in (None, state.since_ms)
                        or until_ms not in (None, state.until_ms)):
                    raise ValueError
                return state
            except ValueError:
                raise ValueError("Invalid MAX history cursor, chat or date range") from None
        start = since_ms if since_ms is not None else 0
        stop = until_ms if until_ms is not None else time.time_ns() // 1_000_000 + 1
        if not 0 <= start < stop < 2**53:
            raise ValueError("Use Unix milliseconds with 0 <= since_ms < until_ms")
        return cls(kind="max-history-v1", scope=scope, since_ms=start, until_ms=stop)

    async def read(self, fetch: Fetch, limit: int, crypto: MaxSessionCrypto) -> HistoryPage:
        upper = self.before[0] + 1 if self.before else self.until_ms
        seen: dict[int, Message] = {}
        inclusive = False
        for _ in range(_MAX_FETCHES):
            # PyMax translates a zero anchor to "now".
            anchor = upper - int(inclusive)
            if upper <= self.since_ms or anchor == 0:
                break
            batch = await fetch(anchor, _BATCH)
            if not batch:
                break
            times = set()
            for row in batch:
                stamp, mid = row.get("time"), row.get("id")
                if type(stamp) is not int or stamp < 0 or type(mid) is not int:
                    raise MaxUserApiError("Invalid MAX history timestamp or ID", code="invalid_response")
                if stamp >= upper:
                    continue
                times.add(stamp)
                if stamp < self.since_ms or (self.before and (stamp, mid) >= self.before):
                    continue
                if mid in seen and seen[mid]["time"] != stamp:
                    raise MaxUserApiError("Inconsistent MAX message timestamp", code="invalid_response")
                seen[mid] = row

            # Some providers include the anchor. Exclude it even when it fills
            # a whole response. Never treat a repeated page as end of history.
            if not inclusive and any(row["time"] == upper for row in batch):
                inclusive = True
                if len(times) <= 1:
                    continue
            if not times:
                raise MaxUserApiError("MAX history did not advance", code="history_stalled")

            oldest = min(times)
            if oldest < self.since_ms:
                break
            if len(times) == 1:
                if len(batch) >= _BATCH:
                    if oldest + 1 < upper:
                        upper = oldest + 1
                        continue
                    raise MaxUserApiError(
                        "MAX history cannot resolve a full batch at one millisecond",
                        code="history_stalled",
                    )
                upper = oldest
            else:
                # The oldest timestamp may be split across batches in arbitrary
                # order. Re-read it before emitting *any* member of that group.
                upper = oldest + 1
            if len(seen) > limit and sum(row["time"] >= upper for row in seen.values()) >= limit:
                break
        else:
            # A provider may impose a smaller cap. Return only complete
            # timestamp groups, keeping at least one row for lookahead.
            ready = sum(row["time"] >= upper for row in seen.values())
            limit = min(limit, ready, len(seen) - 1)
            if limit < 1:
                raise MaxUserApiError("MAX history did not advance", code="history_stalled")

        ordered = sorted(seen.values(), key=lambda row: (row["time"], row["id"]), reverse=True)
        page = ordered[:limit]
        token = None
        if len(ordered) > limit:
            last = page[-1]
            state = self.model_copy(update={"before": (last["time"], last["id"])})
            token = crypto.encrypt(state.model_dump_json())
        return {
            "messages": page, "count": len(page), "has_more": token is not None,
            "next_cursor": token, "oldest_ms": page[-1]["time"] if page else None,
            "newest_ms": page[0]["time"] if page else None,
        }


def public_json(value: Any) -> Any:
    """Keep integer comparisons internal and protect nested IDs from JS rounding."""
    if isinstance(value, int) and abs(value) >= 2**53:
        return str(value)
    if isinstance(value, dict):
        return {key: public_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [public_json(item) for item in value]
    return value
