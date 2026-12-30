"""Offline Telegram auth through Telethon QRLogin, the real flow store and MCP."""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
import warnings

from mcp.shared.memory import create_connected_server_and_client_session
import pytest
from sqlalchemy import select
from telethon.errors import PasswordHashInvalidError, SessionExpiredError, SessionPasswordNeededError
from telethon.tl import types
from telethon.tl.custom.qrlogin import QRLogin

from app.db.database import SessionLocal
from app.db.models.telegram_user import TelegramAccount, TelegramAuthFlow
from app.services.telegram_qr_runtime import telegram_qr_runtime
from app.services.telegram_user_auth import TelegramUserAuthError
from app.tools import telegram_user
from scripts import telegram_2fa
from tests.test_auth_qr import TelegramApi, telegram_service


class ScanApi(TelegramApi):
    def __init__(self, *, requires_password=True):
        super().__init__()
        self.requires_password = requires_password
        self.password = str(uuid4())
        self.clients = []
        self.sign_in_error = None

    def client(self, session=None):
        client = super().client()
        self.clients.append(client)
        if session is not None:
            assert session == "after-dc-switch"

            async def sign_in(*, password):
                if self.sign_in_error:
                    raise self.sign_in_error
                if password != self.password:
                    raise PasswordHashInvalidError(None)
                client.session.save = lambda: "authorized"

            client.sign_in = sign_in
        return client

    async def qr_login(self, client):
        class Transport:
            api_id = 1
            api_hash = "offline"
            migrated = False

            def add_event_handler(self, handler, event):
                asyncio.create_task(handler(types.UpdateLoginToken()))

            def remove_event_handler(self, handler):
                pass

            async def _switch_dc(self, dc_id):
                self.migrated = True
                client.session.save = lambda: "after-dc-switch"

            async def __call__(transport, request):
                if not transport.migrated:
                    return types.auth.LoginTokenMigrateTo(dc_id=2, token=b"offline")
                if self.requires_password:
                    raise SessionPasswordNeededError(None)
                return types.auth.LoginTokenSuccess(authorization=types.auth.Authorization(user=await client.get_me()))

            async def _on_login(self, user):
                client.session.save = lambda: "authorized"

        qr = QRLogin(Transport(), [])
        qr._resp = types.auth.LoginToken(expires=self.qr.expires, token=b"offline")
        return qr


async def scan(service):
    start = await service.qr_start(1, account_label="Первый")
    assert start["status"] == "qr_code_required"
    flow_id = UUID(start["flow_id"])
    await asyncio.wait_for(telegram_qr_runtime.current(1, flow_id).task, 2)
    assert telegram_qr_runtime.current(1, flow_id) is None
    return flow_id


def test_flow_column_can_hold_password_required():
    # SQLite accepts overlength values, unlike PostgreSQL.
    assert TelegramAuthFlow.status.type.length >= len("password_required")


@pytest.mark.parametrize("requires_password", [True, False])
def test_scan_and_connect_without_replacing_accounts(monkeypatch, requires_password, caplog):
    api = ScanApi(requires_password=requires_password)
    service = telegram_service(api)
    monkeypatch.setattr(telegram_user, "TelegramUserAuthService", lambda: service)
    monkeypatch.setattr(telegram_user, "_user_id", lambda: 1)
    with SessionLocal.begin() as db:
        originals = [
            TelegramAccount(user_id=1, telegram_user_id=i, label=str(i), status="active",
                            session_ciphertext=service._crypto.encrypt(str(i))) for i in (97, 98)
        ]
        db.add_all(originals)

    async def scenario():
        flow_id = await scan(service)
        args = {"operation": "qr_status", "flow_id": str(flow_id)}
        async with create_connected_server_and_client_session(telegram_user.mcp) as client:
            if requires_password:
                status = await client.call_tool("telegram_connect", args)
                assert status.structuredContent == {"flow_id": str(flow_id), "status": "password_required"}
                assert len(status.content) == 1
                with SessionLocal() as db:
                    flow = db.get(TelegramAuthFlow, flow_id)
                    assert flow.qr_expires_at is None and flow.account_id is None
                    assert service._crypto.decrypt(flow.session_ciphertext) == "after-dc-switch"
                    assert len(db.scalars(select(TelegramAccount)).all()) == 2
                with pytest.raises(TelegramUserAuthError):
                    await service.submit_2fa(2, flow_id, api.password)
                # Legacy MCP client with a synthetic credential only.
                done = await client.call_tool("telegram_connect", {
                    **args, "operation": "submit_2fa", "password": api.password,
                })
                assert done.structuredContent["status"] == "connected"
                assert api.password not in done.model_dump_json()
            status = await client.call_tool("telegram_connect", args)
            assert status.structuredContent == {"flow_id": str(flow_id), "status": "connected"}
        with SessionLocal() as db:
            flow = db.get(TelegramAuthFlow, flow_id)
            assert flow.status == "completed" and flow.session_ciphertext is None
            account = db.get(TelegramAccount, flow.account_id)
            assert account.label == "Первый" and account.telegram_user_id == api.identity
            assert service._crypto.decrypt(account.session_ciphertext) == "authorized"
            for old in originals:
                stored = db.get(TelegramAccount, old.id)
                assert (stored.status, stored.label, stored.session_ciphertext) == ("active", old.label, old.session_ciphertext)

    asyncio.run(scenario())
    assert all(c.disconnect_count == 1 for c in api.clients)
    assert api.password not in caplog.text and "after-dc-switch" not in caplog.text


def test_cli_rejects_visible_input_and_retries_locally(monkeypatch, capsys, caplog):
    api = ScanApi()
    service = telegram_service(api)
    flow_id = asyncio.run(scan(service))
    args = ["--user-id", "1", "--flow-id", str(flow_id)]
    monkeypatch.setattr(telegram_2fa, "TelegramUserAuthService", lambda: service)
    monkeypatch.setattr(telegram_2fa.sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit):
        telegram_2fa.main(args)
    monkeypatch.setattr(telegram_2fa.sys.stdin, "isatty", lambda: True)

    def fallback(prompt):
        warnings.warn("no echo control", telegram_2fa.getpass.GetPassWarning)
        pytest.fail("must not fall back to visible input")

    monkeypatch.setattr(telegram_2fa.getpass, "getpass", fallback)
    assert telegram_2fa.main(args) == 1
    wrong = str(uuid4())
    inputs = iter([wrong, api.password])
    monkeypatch.setattr(telegram_2fa.getpass, "getpass", lambda prompt: next(inputs))
    assert telegram_2fa.main(args) == 1
    with SessionLocal() as db:
        flow = db.get(TelegramAuthFlow, flow_id)
        assert flow.attempts == 1 and flow.status == "password_required"
        assert service._crypto.decrypt(flow.session_ciphertext) == "after-dc-switch"
    assert telegram_2fa.main(args) == 0
    assert asyncio.run(service.qr_status(1, flow_id))["status"] == "connected"
    output = capsys.readouterr()
    assert "connected" in output.out and "Неверный пароль" in output.err
    for secret in (api.password, wrong, "after-dc-switch", "authorized"):
        assert secret not in output.out + output.err + caplog.text


@pytest.mark.parametrize("cause", ["deadline", "telegram", "attempts", "cancel"])
def test_closed_2fa_flows_cannot_resume(cause):
    async def scenario():
        api = ScanApi()
        service = telegram_service(api)
        flow_id = await scan(service)
        if cause == "deadline":
            with SessionLocal.begin() as db:
                db.get(TelegramAuthFlow, flow_id).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        elif cause == "telegram":
            api.sign_in_error = SessionExpiredError(None)
        elif cause == "cancel":
            assert await service.cancel(1, flow_id)
        else:
            for _ in range(5):
                with pytest.raises(TelegramUserAuthError):
                    await service.submit_2fa(1, flow_id, "wrong")
        with pytest.raises(TelegramUserAuthError):
            await service.submit_2fa(1, flow_id, api.password)
        with SessionLocal() as db:
            assert db.get(TelegramAuthFlow, flow_id).session_ciphertext is None
            assert db.scalar(select(TelegramAccount.id)) is None
        status = await service.qr_status(1, flow_id)
        assert status["status"] == ("cancelled" if cause == "cancel" else "expired")
        assert "qr_url" not in status
        assert await scan(service) != flow_id

    asyncio.run(scenario())


def test_persistence_failure_reports_stage_and_disconnects(monkeypatch, caplog):
    api = ScanApi()
    service = telegram_service(api)

    def fail(*args):
        raise ValueError("sensitive exception details")

    monkeypatch.setattr(service, "_update_flow", fail)
    with caplog.at_level("INFO", logger="app.services.telegram_qr_runtime"):
        flow_id = asyncio.run(scan(service))
    status = asyncio.run(service.qr_status(1, flow_id))
    assert status["status"] == "failed" and status["error_code"] == "auth_error"
    assert api.clients[0].disconnect_count == 1
    assert "stage=persist_2fa" in caplog.text and "rpc_error_class=ValueError" in caplog.text
    assert "sensitive exception details" not in caplog.text
    with SessionLocal() as db:
        assert db.get(TelegramAuthFlow, flow_id).session_ciphertext is None


def test_2fa_duplicate_identity_preserves_original():
    api = ScanApi()
    service = telegram_service(api)
    with SessionLocal.begin() as db:
        original = TelegramAccount(user_id=1, telegram_user_id=api.identity, label="work", status="active",
                                   session_ciphertext=service._crypto.encrypt("old"))
        db.add(original)
    flow_id = asyncio.run(scan(service))
    with pytest.raises(TelegramUserAuthError) as error:
        asyncio.run(service.submit_2fa(1, flow_id, api.password))
    assert error.value.code == "already_linked"
    assert asyncio.run(service.qr_status(1, flow_id))["error_code"] == "already_linked"
    with SessionLocal() as db:
        assert db.scalars(select(TelegramAccount)).one().session_ciphertext == original.session_ciphertext
        assert db.get(TelegramAuthFlow, flow_id).session_ciphertext is None
