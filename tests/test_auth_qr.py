"""Offline cross-provider QR tests. Only fictional tokens and in-memory images."""

import asyncio
from base64 import b64decode
from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
from types import SimpleNamespace
from urllib.parse import quote
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ImageContent
from PIL import Image
import pytest
from sqlalchemy import select
from uvicorn.logging import AccessFormatter
import zxingcpp

from app.config.settings import Settings
from app.db.database import SessionLocal
from app.db.models.max_user import MaxAccount
from app.db.models.telegram_user import TelegramAccount, TelegramAuthFlow
from app.services.auth_qr import qr_payload
from app.services.max_qr_flow import QrAuthFlow
from app.services.max_user_api import MaxUserApi, translate_max_error
from app.services.max_user_auth import MaxQrHandler, MaxUserAuthService, max_qr_runtime
from app.services.telegram_qr_runtime import telegram_qr_runtime
from app.services.telegram_user_auth import TelegramUserAuthError, TelegramUserAuthService
from app.tools import auth_qr, max_user, telegram_user
from app.tools.auth_qr import auth_result
from app.utils.redaction import redact_secrets
from tests.test_max_user_auth import FakeApi, settings
from tests.test_telegram_qr_runtime import FakeClient, FakeQrLogin


def decoded(result):
    assert not result.isError
    images = [item for item in result.content if isinstance(item, ImageContent)]
    assert len(images) == 1 and images[0].mimeType == "image/png"
    png = b64decode(images[0].data, validate=True)
    with Image.open(BytesIO(png)) as image:
        assert image.format == "PNG"
        barcode = zxingcpp.read_barcode(image.convert("L"))
        assert barcode.format == zxingcpp.BarcodeFormat.QRCode
        return barcode.bytes.decode("utf-8")


class TelegramApi:
    def __init__(self):
        self.qr = FakeQrLogin(mode="pending")
        self.opened = 0
        self.identity = 41

    def client(self):
        self.opened += 1
        client = FakeClient()

        async def connect():
            pass

        async def get_me():
            return SimpleNamespace(id=self.identity, first_name="Offline")

        client.connect = connect
        client.get_me = get_me
        return client

    async def qr_login(self, client):
        return self.qr


def telegram_service(api):
    config = Settings(
        database_url="sqlite:///:memory:", default_user_telegram_id=1,
        telegram_api_id=1, telegram_api_hash="offline",
        telegram_session_encryption_key=Fernet.generate_key().decode(),
    )
    return TelegramUserAuthService(config, api)


@pytest.mark.parametrize("provider", ["max", "telegram"])
def test_mcp_client_receives_current_png_without_new_login(monkeypatch, provider, caplog):
    async def scenario():
        if provider == "max":
            module, api = max_user, FakeApi()
            service = MaxUserAuthService(settings(), api)
            monkeypatch.setattr(module, "MaxUserAuthService", lambda: service)
        else:
            module, api = telegram_user, TelegramApi()
            service = telegram_service(api)
            monkeypatch.setattr(module, "TelegramUserAuthService", lambda: service)
        monkeypatch.setattr(module, "_user_id", lambda: 1)
        monkeypatch.setattr(auth_qr, "get_request_user_id", lambda db: 1)
        monkeypatch.setattr(auth_qr, "MaxUserAuthService" if provider == "max" else "TelegramUserAuthService", lambda: service)
        tool = provider + "_connect"
        async with create_connected_server_and_client_session(module.mcp) as client:
            start = await client.call_tool(tool, {"operation": "qr_start", "account_label": "Личный"})
            data = start.structuredContent
            assert data["status"] == "qr_code_required"
            assert data["expires_in_seconds"] > 0
            assert decoded(start) == data["qr_url"]
            assert data["qr_url"] not in caplog.text
            assert data["qr_url"] not in start.content[0].text
            args = {"operation": "qr_status", "flow_id": data["flow_id"]}
            pending = await client.call_tool(tool, args)
            assert pending.structuredContent["status"] == "pending"
            assert decoded(pending) == data["qr_url"]
            flow_id = UUID(data["flow_id"])
            preview = await client.call_tool("auth_qr_preview", {"provider": provider, "flow_id": str(flow_id)})
            assert preview.meta["qrPng"] == pending.content[1].data
            assert "qr_url" not in preview.structuredContent
            assert preview.meta["qrPng"] not in str(preview.content)
            assert data["qr_url"] not in preview.model_dump_json()
            if provider == "max":
                assert api.start_calls == 1
                runtime = max_qr_runtime.current(1, flow_id)
                runtime.qr.expires_at = datetime.now(timezone.utc) + timedelta(seconds=12)
                current = await client.call_tool(tool, args)
                assert 0 < current.structuredContent["expires_in_seconds"] <= 12
                api.release.set()
            else:
                assert api.opened == 1
                runtime = telegram_qr_runtime.current(1, flow_id)
                await api.qr.recreate()
                telegram_qr_runtime._update_runtime_qr(runtime, api.qr)
                current = await client.call_tool(tool, args)
                assert decoded(current) == api.qr.url != data["qr_url"]
                api.qr.release.set()
            await asyncio.wait_for(runtime.task, timeout=2)
            result = await client.call_tool(tool, args)
            assert result.structuredContent["status"] == "connected"
            assert "qr_url" not in result.structuredContent
            assert not any(isinstance(item, ImageContent) for item in result.content)

    asyncio.run(scenario())


def test_png_exact_bytes_legacy_url_and_no_expired_image(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = datetime.now(timezone.utc)
    url = "https://max.ru/login?token=a_B-0%2F9+Z==&value=тест"
    data = qr_payload(uuid4(), "pending", url, now + timedelta(seconds=100), now + timedelta(seconds=20))
    assert 0 < data["expires_in_seconds"] <= 20
    assert decoded(auth_result(data)) == url
    assert list(tmp_path.iterdir()) == []
    expired = qr_payload(uuid4(), "pending", url, now - timedelta(seconds=1), now + timedelta(seconds=20))
    assert expired["expires_in_seconds"] == 0 and "qr_url" not in expired
    assert len(auth_result(expired).content) == 1


def test_pymax_flow_uses_provider_expiry_and_hides_scanned_qr():
    async def scenario():
        provider = MaxQrHandler()
        expires = int((datetime.now(timezone.utc).timestamp() + 40) * 1000)

        async def request_qr():
            return SimpleNamespace(qr_link="max://qr/offline", expires_at=expires, track_id="stub", polling_interval=10)

        async def check_qr(track_id):
            assert provider.url == "max://qr/offline" and provider.stage == "poll_qr"
            assert provider.expires_at == datetime.fromtimestamp(expires / 1000, tz=timezone.utc)
            return SimpleNamespace(status=SimpleNamespace(login_available=True))

        async def confirm_qr(track_id):
            assert provider.url is None and provider.stage == "confirm_qr"
            return SimpleNamespace(login_token="offline")

        auth = SimpleNamespace(request_qr=request_qr, check_qr=check_qr, confirm_qr=confirm_qr)
        result = await QrAuthFlow(provider).authenticate(SimpleNamespace(api=SimpleNamespace(auth=auth)))
        assert result.token == "offline" and provider.stage == "login"

    asyncio.run(scenario())


def test_max_diagnostic_keeps_cause_but_never_secret(caplog):
    class BrokenApi(FakeApi):
        async def start(self, handle):
            async def fail():
                await handle.qr_provider.show_qr("max://qr/fake-private")
                await self.release.wait()
                raise ValueError("private-error-payload")
            handle.client.start = fail
            await MaxUserApi.start(handle)

    async def scenario():
        api = BrokenApi()
        service = MaxUserAuthService(settings(), api)
        flow_id = UUID((await service.qr_start(1))["flow_id"])
        task = max_qr_runtime.current(1, flow_id).task
        api.release.set()
        await asyncio.gather(task, return_exceptions=True)
        status = await service.qr_status(1, flow_id)
        assert status["status"] == "failed" and status["error_code"] == "max_error"
        assert "exception_class=ValueError" in caplog.text and "stage=poll_qr" in caplog.text
        assert "fake-private" not in caplog.text and "private-error-payload" not in caplog.text
        assert "qr_url" not in status and len(auth_result(status).content) == 1

    asyncio.run(scenario())


def test_max_completed_login_survives_socket_close_in_same_tick():
    class ClosingApi(FakeApi):
        async def start(self, handle):
            await handle.qr_provider.show_qr("max://qr/test")
            await self.release.wait()
            await handle.client.on_start_handler(handle.client)
            raise ConnectionError("closed after login")

    async def scenario():
        api = ClosingApi()
        service = MaxUserAuthService(settings(), api)
        flow_id = UUID((await service.qr_start(1))["flow_id"])
        task = max_qr_runtime.current(1, flow_id).task
        api.release.set()
        await task
        assert (await service.qr_status(1, flow_id))["status"] == "connected"
        with SessionLocal() as db:
            assert db.scalars(select(MaxAccount)).one().max_user_id == 42

    asyncio.run(scenario())


def test_telegram_failure_preserves_first_account_and_closes_flow():
    async def scenario():
        api = TelegramApi()
        service = telegram_service(api)
        with SessionLocal() as db:
            original = TelegramAccount(user_id=1, telegram_user_id=99, label="work", status="active",
                                       session_ciphertext=service._crypto.encrypt("first"))
            db.add(original)
            db.commit()
        with pytest.raises(TelegramUserAuthError, match="account_label"):
            await service.qr_start(1)
        for target, identity, code in [
            ({"account_id": original.id}, 41, "identity_changed"),
            ({"account_label": "personal"}, 99, "already_linked"),
        ]:
            api.identity = identity
            api.qr = FakeQrLogin()
            flow_id = UUID((await service.qr_start(1, **target))["flow_id"])
            await telegram_qr_runtime.current(1, flow_id).task
            result = await service.qr_status(1, flow_id)
            assert result["status"] == "failed" and result["error_code"] == code
            assert "qr_url" not in result
            with SessionLocal() as db:
                assert db.scalars(select(TelegramAccount)).one().session_ciphertext == original.session_ciphertext
                assert db.get(TelegramAuthFlow, flow_id).session_ciphertext is None

    asyncio.run(scenario())


def test_auth_log_redaction_preserves_uvicorn_access_format():
    url = "tg://login?token=offline-private"
    for value in (url, quote(url, safe=""), "max://offline-private", "https://max.ru/qr/offline-private",
                  "{'qr_url': 'https://test.invalid/offline-private'}"):
        assert "offline-private" not in redact_secrets(value)
    record = logging.getLogger("uvicorn.access").makeRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "GET", "/test?url=" + quote(url, safe=""), "1.1", 200), None,
    )
    message = AccessFormatter("%(request_line)s %(status_code)s", use_colors=False).format(record)
    assert "offline-private" not in message and "200" in message
    assert translate_max_error(TimeoutError(), "test").code == "timeout"
    assert translate_max_error(RuntimeError("Authentication failed: no token received"), "test").code == "no_login_token"


def test_expired_max_token_is_not_shown_until_flow_deadline():
    async def scenario():
        api = FakeApi()
        service = MaxUserAuthService(settings(), api)
        flow_id = UUID((await service.qr_start(1))["flow_id"])
        runtime = max_qr_runtime.current(1, flow_id)
        runtime.qr.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        try:
            status = await service.qr_status(1, flow_id)
            assert status["status"] == "expired" and status["expires_in_seconds"] == 0
            assert "qr_url" not in status and len(auth_result(status).content) == 1
        finally:
            await max_qr_runtime.cancel(1, flow_id)

    asyncio.run(scenario())


def test_telegram_expired_flow_releases_session_and_does_not_show_qr():
    async def scenario():
        api = TelegramApi()
        service = telegram_service(api)
        flow_id = UUID((await service.qr_start(1))["flow_id"])
        with SessionLocal() as db:
            db.get(TelegramAuthFlow, flow_id).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        try:
            with pytest.raises(TelegramUserAuthError):
                await service.qr_status(2, flow_id)
            status = await service.qr_status(1, flow_id)
            assert status["status"] == "expired" and status["expires_in_seconds"] == 0
            assert "qr_url" not in status
            with SessionLocal() as db:
                assert db.get(TelegramAuthFlow, flow_id).session_ciphertext is None
        finally:
            await telegram_qr_runtime.cancel(1, flow_id)

    asyncio.run(scenario())
