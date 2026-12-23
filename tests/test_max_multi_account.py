"""Two MAX identities with the same chat and message IDs, entirely offline."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import select

from app.config.settings import Settings
from app.db.database import SessionLocal
from app.db.models.max_user import MaxAccount, MaxChatMonitor, MaxSendRequest
from app.db.models.notification import NotificationOutbox
from app.db.models.user import User
from app.services.max_session_crypto import MaxSessionCrypto
from app.services.max_user_api import MaxChat, MaxUserApi
from app.services.max_user_auth import MaxUserAuthError, MaxUserAuthService
from app.services.max_user_service import MaxUserService, MaxUserServiceError
from app.services.max_user_worker import MaxUserWorker
from app.tools import max_user


class FakeHandle:
    def __init__(self, blob):
        self.blob = blob
        self.client = self
        self.me = {"id": int(blob.split(b"-")[0])}
        self.closed = asyncio.Event()

    def read_session(self):
        return self.blob

    def on_message(self):
        def register(handler):
            self.emit = handler
            return handler
        return register

    async def close(self):
        self.closed.set()


class OfflineApi:
    message_from_object = staticmethod(MaxUserApi.message_from_object)

    def __init__(self):
        self.started = asyncio.Queue()
        self.sent = []

    def create_client(self, session_blob, *, device_id):
        return FakeHandle(session_blob)

    async def connect(self, handle):
        pass

    async def start(self, handle):
        self.started.put_nowait(handle)
        await handle.closed.wait()

    async def get_chats(self, client):
        return [MaxChat(77, f"Chat {client.me['id']}", "DIALOG")]

    async def get_history(self, client, chat_id, limit):
        assert chat_id == 77
        return [{"id": 9, "sender_id": 88, "text": f"for {client.me['id']}"}]

    async def send_message(self, client, chat_id, text):
        self.sent.append((client.me["id"], chat_id, text))
        return 10


@pytest.fixture
def pair():
    config = Settings(database_url="sqlite:///:memory:", default_user_telegram_id=1,
                      max_session_encryption_key=Fernet.generate_key().decode())
    crypto = MaxSessionCrypto(config)
    api = OfflineApi()
    service = MaxUserService(config, api)
    with SessionLocal() as db:
        other = User()
        db.add(other)
        accounts = [
            MaxAccount(user_id=1, label=label, max_user_id=identity, status="active",
                       session_ciphertext=crypto.encrypt(f"{identity}-session"))
            for identity, label in [(11, "home"), (22, "work")]
        ]
        db.add_all(accounts)
        db.commit()
    home, work = accounts
    for account in accounts:
        allowed = asyncio.run(service.add_allowed_chat(1, 77, account.id))
        account.chat = allowed["allowed_chat_id"]
    return SimpleNamespace(
        home=home, work=work, other=other.id, config=config, crypto=crypto, api=api, service=service,
        auth=MaxUserAuthService(config, api), worker=MaxUserWorker(config, api),
    )


def test_rename_tool_checks_owner_and_label_without_replacing_session(pair, monkeypatch):
    home = pair.home
    monkeypatch.setattr(max_user, "_user_id", lambda: 1)
    monkeypatch.setattr(max_user, "MaxUserAuthService", lambda: pair.auth)
    tools = {tool.name: tool for tool in asyncio.run(max_user.mcp.list_tools()) if tool.name.startswith("max_")}
    assert all(tool.description for tool in tools.values())
    assert set(tools["max_rename_account"].inputSchema["required"]) == {"account_id", "account_label"}
    for invalid in (" ", "x" * 65, " work "):
        with pytest.raises(RuntimeError):
            max_user.max_rename_account(home.id, invalid)
    with pytest.raises(MaxUserAuthError):
        pair.auth.rename(pair.other, home.id, "foreign")
    assert max_user.max_rename_account(home.id, " личный ")["account_label"] == "личный"
    assert pair.service.list_allowed_chats(1, home.id)[0]["account_label"] == "личный"
    with SessionLocal() as db:
        assert db.get(MaxAccount, home.id).session_ciphertext == home.session_ciphertext


def test_history_allowlist_and_read_cursors_are_per_account(pair):
    home, work, service = pair.home, pair.work, pair.service
    assert home.chat != work.chat
    with pytest.raises(MaxUserServiceError, match="account_id"):
        asyncio.run(service.list_chats(1))
    with pytest.raises(MaxUserAuthError, match="account_id"):
        pair.auth.disconnect(1)
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.get_messages(1, home.chat, account_id=work.id))
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.get_messages(pair.other, home.chat))
    with pytest.raises(MaxUserServiceError):
        service.start_monitoring(1, home.chat, account_id=work.id)
    assert not service.remove_allowed_chat(1, home.chat, work.id)
    assert service.list_allowed_chats(pair.other) == []
    for account in (home, work):
        history = asyncio.run(service.get_messages(1, account.chat))
        assert history[0]["text"] == f"for {account.max_user_id}"
        assert history[0]["account_id"] == account.id
        service.start_monitoring(1, account.chat, account_id=account.id)
    assert not service.stop_monitoring(1, home.chat, work.id)
    assert asyncio.run(service.get_new_messages(1, account_id=work.id))[0]["text"] == "for 22"
    assert asyncio.run(service.get_new_messages(1, account_id=work.id)) == []
    assert [m["text"] for m in asyncio.run(service.get_new_messages(1))] == ["for 11"]
    assert asyncio.run(pair.worker.run_once())
    assert asyncio.run(pair.worker.run_once())
    with SessionLocal() as db:
        assert {event.payload["account_id"] for event in db.scalars(select(NotificationOutbox))} == {home.id, work.id}


def test_draft_confirmation_cannot_switch_sender_or_recipient(pair):
    home, work, service = pair.home, pair.work, pair.service
    with pytest.raises(MaxUserServiceError):
        service.create_send_request(1, home.chat, "wrong", work.id)
    first = UUID(service.create_send_request(1, home.chat, "private")["request_id"])
    second = UUID(service.create_send_request(1, work.chat, "business", work.id)["request_id"])
    with SessionLocal() as db:
        assert pair.crypto.decrypt(db.get(MaxSendRequest, first).message_ciphertext) == b"private"
        assert pair.crypto.decrypt(db.get(MaxSendRequest, second).message_ciphertext) == b"business"
    for user_id, account_id in [(pair.other, home.id), (1, work.id)]:
        with pytest.raises(MaxUserServiceError):
            asyncio.run(service.confirm_send(user_id, first, account_id))
        with pytest.raises(MaxUserServiceError):
            service.cancel_send(user_id, first, account_id)
    assert pair.api.sent == []
    pair.auth.rename(1, work.id, "office")
    assert asyncio.run(service.confirm_send(1, second))["account_id"] == work.id
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.confirm_send(1, second))
    assert service.remove_allowed_chat(1, home.chat, home.id)
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.confirm_send(1, first, home.id))
    assert pair.api.sent == [(22, 77, "business")]
    with SessionLocal() as db:
        assert all(not draft.message_ciphertext for draft in db.scalars(select(MaxSendRequest)))


def test_inconsistent_chat_references_are_rejected(pair):
    home, work, service = pair.home, pair.work, pair.service
    draft = UUID(service.create_send_request(1, home.chat, "wrong")["request_id"])
    with SessionLocal() as db:
        db.get(MaxSendRequest, draft).allowed_chat_id = work.chat
        db.add(MaxChatMonitor(user_id=1, account_id=home.id, allowed_chat_id=work.chat))
        db.commit()
    assert asyncio.run(service.get_new_messages(1)) == []
    assert not asyncio.run(pair.worker.run_once())
    assert not pair.worker._monitored_accounts()
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.confirm_send(1, draft))
    assert not pair.api.sent


def test_foreground_client_cannot_restore_an_old_session_or_use_another_identity(pair):
    async def scenario():
        home = pair.home
        replacement = pair.crypto.encrypt(b"11-renewed")
        async with pair.service._client(1, home.id) as (_, handle):
            handle.blob = b"11-stale"
            with SessionLocal() as db:
                db.get(MaxAccount, home.id).session_ciphertext = replacement
                db.commit()
        with SessionLocal() as db:
            assert db.get(MaxAccount, home.id).session_ciphertext == replacement
            db.get(MaxAccount, home.id).session_ciphertext = pair.work.session_ciphertext
            db.commit()
        with pytest.raises(MaxUserServiceError, match="different account"):
            await pair.service.get_messages(1, home.chat)

    asyncio.run(scenario())


def test_worker_runs_both_clients_and_reconciles_only_the_changed_account(pair):
    async def scenario():
        home, work, api = pair.home, pair.work, pair.api
        for account in (home, work):
            pair.service.start_monitoring(1, account.chat)
        stop = asyncio.Event()
        task = asyncio.create_task(pair.worker.run_forever(stop, refresh_seconds=0.01))
        try:
            handles = {}
            for _ in range(2):
                handle = await asyncio.wait_for(api.started.get(), timeout=2)
                handles[handle.me["id"]] = handle
            a, b = handles[11], handles[22]
            pair.auth.rename(1, work.id, "office")
            for handle in (a, b):
                await handle.emit({"id": 9, "chat_id": 77, "sender": 88}, handle)
                await handle.emit({"id": 9, "chat_id": 77, "sender": 88}, handle)
                await handle.emit({"id": 10, "chat_id": 77, "sender": handle.me["id"]}, handle)
            with SessionLocal() as db:
                events = [event.payload for event in db.scalars(select(NotificationOutbox))]
                assert len(events) == 2
                assert {(e["account_id"], e["account_label"], e["last_message_id"]) for e in events} == {
                    (home.id, "home", 9), (work.id, "office", 9),
                }
                assert all(m.last_read_message_id is None for m in db.scalars(select(MaxChatMonitor)))
                db.get(MaxAccount, home.id).session_ciphertext = pair.crypto.encrypt(b"11-new")
                db.commit()
            a.blob = b"11-stale"
            await a.emit({"id": 15, "chat_id": 77, "sender": 88}, a)
            renewed = await asyncio.wait_for(api.started.get(), timeout=2)
            assert renewed.blob == b"11-new" and a.closed.is_set()
            pair.service.stop_monitoring(1, home.chat)
            await asyncio.wait_for(renewed.closed.wait(), timeout=2)
            assert not b.closed.is_set() and api.started.empty()
            await b.emit({"id": 11, "chat_id": 77, "sender": 88}, b)
            with SessionLocal() as db:
                assert sorted(e.payload["last_message_id"] for e in db.scalars(select(NotificationOutbox))) == [9, 9, 11]
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2)
        assert b.closed.is_set()

    asyncio.run(scenario())


def test_expired_and_cancelled_drafts_never_reach_the_client(pair):
    home, work, service = pair.home, pair.work, pair.service
    expired = UUID(service.create_send_request(1, home.chat, "expired")["request_id"])
    cancelled = UUID(service.create_send_request(1, work.chat, "cancelled")["request_id"])
    with SessionLocal() as db:
        db.get(MaxSendRequest, expired).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert service.cancel_send(1, cancelled, work.id)["status"] == "cancelled"
    for draft in (expired, cancelled):
        with pytest.raises(MaxUserServiceError):
            asyncio.run(service.confirm_send(1, draft))
    assert not pair.api.sent
    with SessionLocal() as db:
        assert db.get(MaxSendRequest, expired).status == "expired"
        assert db.get(MaxSendRequest, cancelled).status == "cancelled"
        assert all(not draft.message_ciphertext for draft in db.scalars(select(MaxSendRequest)))


def test_failed_websocket_does_not_restart_the_other_client(pair):
    async def scenario():
        home, work, api = pair.home, pair.work, pair.api
        for account in (home, work):
            pair.service.start_monitoring(1, account.chat)
        normal_start = api.start
        failed = asyncio.Event()

        async def fail_once(handle):
            if handle.me["id"] == 11 and not failed.is_set():
                failed.set()
                raise ConnectionError("offline")
            await normal_start(handle)

        api.start = fail_once
        stop = asyncio.Event()
        task = asyncio.create_task(pair.worker.run_forever(stop, refresh_seconds=0.01))
        try:
            healthy = await asyncio.wait_for(api.started.get(), timeout=2)
            retried = await asyncio.wait_for(api.started.get(), timeout=2)
            assert healthy.me["id"] == 22 and not healthy.closed.is_set()
            assert retried.me["id"] == 11 and failed.is_set()
            assert pair.auth.status(1, work.id)["last_error"] is None
            await healthy.emit({"id": 20, "chat_id": 77, "sender": 88}, healthy)
            with SessionLocal() as db:
                assert db.scalars(select(NotificationOutbox)).one().payload["account_id"] == work.id
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


def test_mcp_reverse_pages_are_scoped_and_do_not_advance_monitors(pair, monkeypatch):
    home, work, service = pair.home, pair.work, pair.service
    big = 2**60 + 1
    calls = []

    async def history(client, chat_id, limit, *, from_time=None):
        calls.append(client.me["id"])
        assert chat_id == 77
        return [
            {"time": i, "id": big + i, "sender_id": client.me["id"]}
            for i in range(120, 0, -1) if from_time is None or i <= from_time
        ][:limit]

    monkeypatch.setattr(pair.api, "get_history", history)
    monkeypatch.setattr(max_user, "_user_id", lambda: 1)
    monkeypatch.setattr(max_user, "MaxUserService", lambda: service)

    def invoke(**kwargs):
        _, data = asyncio.run(max_user.mcp.call_tool("max_get_messages", kwargs))
        return data["result"]

    mid = service.start_monitoring(1, home.chat, anchor_message_id=7)["monitor_id"]
    with SessionLocal() as db:
        monitor = db.get(MaxChatMonitor, mid)
        monitor.last_read_message_id, monitor.last_notified_message_id = 9, 8
        db.commit()

    first = invoke(allowed_chat_id=home.chat, account_id=home.id, limit=1000, paginated=True)
    assert first["count"] == 100 and first["has_more"]
    assert first["messages"][0]["id"] == str(big + 120)
    token = first["next_cursor"]
    previous = invoke(allowed_chat_id=home.chat, cursor=token)
    assert previous["count"] == 20 and not previous["has_more"]
    assert previous["messages"][-1]["id"] == str(big + 1)
    assert all(row["sender_id"] == 11 for row in first["messages"] + previous["messages"])
    assert invoke(allowed_chat_id=work.chat, paginated=True)["messages"][0]["sender_id"] == 22
    legacy = invoke(allowed_chat_id=home.chat, after_message_id=str(big + 119))
    assert len(legacy) == 1 and legacy[0]["id"] == str(big + 120)
    before = len(calls)
    for uid, chat, account in [
        (1, work.chat, work.id), (1, home.chat, work.id),
        (pair.other, home.chat, home.id), (1, 99999, home.id),
    ]:
        with pytest.raises(MaxUserServiceError):
            asyncio.run(service.get_messages(uid, chat, account_id=account, cursor=token))
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.get_messages(1, home.chat, cursor=token, after_message_id=1))
    with SessionLocal() as db:
        monitor, = db.scalars(select(MaxChatMonitor)).all()
        assert monitor.id == mid and monitor.is_active
        assert (monitor.anchor_message_id, monitor.last_read_message_id, monitor.last_notified_message_id) == (7, 9, 8)
        assert not db.scalar(select(NotificationOutbox))
        assert not db.scalar(select(MaxSendRequest))
    assert service.remove_allowed_chat(1, home.chat)
    with pytest.raises(MaxUserServiceError):
        asyncio.run(service.get_messages(1, home.chat, cursor=token))
    assert not pair.api.sent and len(calls) == before
