"""Read-only history checks against simulated PyMax time windows."""

import asyncio
import inspect
import json

import pytest
from cryptography.fernet import Fernet
from pymax import WebClient
from pymax.exceptions import ApiError
from pymax.types.domain.message import Message

from app.config.settings import Settings
from app.services.max_history import HistoryCursor, public_json
from app.services.max_session_crypto import MaxSessionCrypto
from app.services.max_user_api import MaxUserApi, MaxUserApiError


BIG = 2**60 + 37
SCOPE = (1, 2, 3, 77)


@pytest.fixture
def crypto():
    return MaxSessionCrypto(Settings(max_session_encryption_key=Fernet.generate_key().decode()))


class History:
    def __init__(self, rows, inclusive=False, cap=100):
        self.rows = rows
        self.inclusive = inclusive
        self.cap = cap
        self.calls = []

    async def fetch_history(self, **kwargs):
        inspect.signature(WebClient.fetch_history).bind(self, **kwargs)
        assert kwargs["interactive"] is False and kwargs["get_messages"] is True
        assert kwargs["chat_id"] == 77 and 0 < kwargs["backward"] <= 100
        anchor = kwargs["from_time"]
        self.calls.append(anchor)
        rows = [r for r in self.rows if r["time"] < anchor + self.inclusive]
        # MAX may order equal timestamps differently from numeric IDs.
        return sorted(rows, key=lambda row: -row["time"])[:min(self.cap, kwargs["backward"])][::-1]

    async def fetch(self, anchor, size):
        return await MaxUserApi.get_history(self, 77, size, from_time=anchor)


@pytest.mark.parametrize("inclusive", [True, False])
@pytest.mark.parametrize("limit,cap", [(100, 100), (19, 40), (1, 100)])
def test_walk_tied_pages_without_gaps_or_duplicates(crypto, inclusive, limit, cap):
    rows = [{"id": BIG + i, "time": 1000 + i // 7} for i in range(257)]
    source = History(rows + [rows[82], rows[165]], inclusive, cap)
    source.rows.insert(21, rows[21].copy())
    expected = [r["id"] for r in reversed(rows)]

    async def walk():
        cursor = None
        found = []
        while True:
            state = HistoryCursor.open(crypto, SCOPE, cursor, None, None)
            page = await state.read(source.fetch, limit, crypto)
            messages = page["messages"]
            assert page["count"] == len(messages) == min(limit, len(rows) - len(found))
            assert page["newest_ms"] == messages[0]["time"]
            assert page["oldest_ms"] == messages[-1]["time"]
            found.extend(r["id"] for r in messages)
            assert page["has_more"] == (len(found) < len(rows))
            cursor = page["next_cursor"]
            if not cursor:
                return found
            if len(found) == limit:
                source.rows.append({"id": BIG + 1000, "time": 2000})

    assert asyncio.run(walk()) == expected
    assert len(set(source.calls)) > 1


@pytest.mark.parametrize("size", [0, 1, 99, 100, 101])
def test_exact_end_and_empty_pages(crypto, size):
    source = History([{"id": i + 1, "time": 10 + i} for i in range(size)])
    page = asyncio.run(HistoryCursor.open(crypto, SCOPE, None, None, None).read(source.fetch, 100, crypto))
    assert page["count"] == min(size, 100)
    assert bool(page["next_cursor"]) == page["has_more"] == (size > 100)
    if not size:
        assert page["oldest_ms"] is page["newest_ms"] is None


def test_window_and_cursor_binding(crypto):
    source = History([{"id": i, "time": i} for i in range(1, 100)], True)
    first = HistoryCursor.open(crypto, SCOPE, None, 10, 15)
    page = asyncio.run(first.read(source.fetch, 3, crypto))
    assert [row["time"] for row in page["messages"]] == [14, 13, 12]
    token = page["next_cursor"]
    following = HistoryCursor.open(crypto, SCOPE, token, None, None)
    last = asyncio.run(following.read(source.fetch, 4, crypto))
    assert [row["time"] for row in last["messages"]] == [11, 10]
    assert not last["has_more"]
    for index in range(4):
        wrong = list(SCOPE)
        wrong[index] += 1
        with pytest.raises(ValueError):
            HistoryCursor.open(crypto, tuple(wrong), token, None, None)
    for args in [(token, 11, 15), ("bad", None, None), (None, 20, 10), (None, -1, 1)]:
        with pytest.raises(ValueError):
            HistoryCursor.open(crypto, SCOPE, *args)


def test_actual_pymax_call_metadata_and_exact_ids():
    call = Message(id=BIG, chat_id=-BIG, time=1731000000100, sender=BIG + 1, type="MESSAGE",
                   text="Звонок", attaches=[{"_type": "CALL", "conversationId": BIG + 2,
                       "duration": 12, "contactIds": [BIG + 1], "callType": "AUDIO",
                       "hangupType": "HUNGUP", "token": "private"}])
    normalized = MaxUserApi.message_from_object(call)
    assert normalized["id"] == BIG
    result = json.loads(json.dumps(public_json(normalized)))
    assert result["id"] == result["raw"]["id"] == str(BIG)
    assert result["chat_id"] == str(-BIG)
    assert result["sender_id"] == str(BIG + 1)
    assert result["type"] == "MESSAGE" and result["text"] == "Звонок"
    assert result["time"] == 1731000000100
    assert result["raw"]["attaches"] == [{
        "type": "CALL", "duration": 12, "contact_ids": [str(BIG + 1)],
        "conversation_id": str(BIG + 2), "call_type": "AUDIO", "hangup_type": "HUNGUP",
    }]


@pytest.mark.parametrize("rows", [
    [{"time": 10}], [{"id": 8, "time": 10, "chat_id": 88}],
    [{"id": i + 1, "time": 10} for i in range(101)],
])
def test_ambiguous_or_malformed_history_is_not_reported_complete(crypto, rows):
    state = HistoryCursor.open(crypto, SCOPE, None, None, None)
    with pytest.raises(MaxUserApiError):
        asyncio.run(state.read(History(rows).fetch, 100, crypto))


def test_rate_limit_does_not_leak_payload_or_look_like_empty_history():
    class Limited:
        async def fetch_history(self, **kwargs):
            raise ApiError(opcode=49, error="too.many.requests", message="private")

    with pytest.raises(MaxUserApiError) as failure:
        asyncio.run(MaxUserApi.get_history(Limited(), 77, 100, from_time=42))
    assert failure.value.code == "rate_limit" and "private" not in str(failure.value)


def test_small_provider_cap_returns_resumable_pages(crypto):
    source = History([{"id": i, "time": i} for i in range(1, 120)], True, cap=9)
    found = []
    cursor = None
    while True:
        state = HistoryCursor.open(crypto, SCOPE, cursor, None, None)
        page = asyncio.run(state.read(source.fetch, 100, crypto))
        found.extend(row["id"] for row in page["messages"])
        cursor = page["next_cursor"]
        if not cursor:
            break
        assert 0 < page["count"] < 100 and page["has_more"]
    assert found == list(range(119, 0, -1))


def test_repeated_api_page_fails_instead_of_looping(crypto):
    async def stalled(anchor, size):
        return [{"id": 27, "time": 900}, {"id": 28, "time": 901}]

    state = HistoryCursor.open(crypto, SCOPE, None, None, None)
    with pytest.raises(MaxUserApiError, match="advance"):
        asyncio.run(state.read(stalled, 100, crypto))
