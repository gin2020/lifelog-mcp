"""Controlled MAX QR authorization lifecycle tests without network access."""

import asyncio
from types import SimpleNamespace
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select

from app.config.settings import Settings
from app.db.database import SessionLocal
from app.db.models.max_user import MaxAccount, MaxAuthFlow
from app.db.models.user import User
from app.services.max_session_crypto import MaxSessionCrypto
from app.services.max_user_api import MaxUserApiError
from app.services.max_user_auth import MaxUserAuthError, MaxUserAuthService, max_qr_runtime


def settings(ttl: int = 600) -> Settings:
    return Settings(
        database_url="postgresql+psycopg://user:pass@localhost/lifelog",
        default_user_telegram_id=1,
        max_session_encryption_key=SecretStr(Fernet.generate_key().decode()),
        max_user_auth_flow_ttl_seconds=ttl,
    )


class FakeHandle:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.closed = asyncio.Event()
        self.close_count = 0

    def read_session(self) -> bytes:
        return b"fake-sqlite-session"

    async def close(self) -> None:
        if self.closed.is_set():
            return
        self.close_count += 1
        self.closed.set()


class FakeClient:
    def __init__(self) -> None:
        self.on_start_handler = None
        self.me = SimpleNamespace(
            contact=SimpleNamespace(id=42, phone=79990000000, names=[{"name": "Test MAX"}]),
        )

    def on_start(self):
        def decorator(handler):
            self.on_start_handler = handler
            return handler

        return decorator


class FakeApi:
    def __init__(self, *, failure: MaxUserApiError | None = None, failure_after_qr: bool = False) -> None:
        self.failure = failure
        self.failure_after_qr = failure_after_qr
        self.release = asyncio.Event()
        self.handles: list[FakeHandle] = []
        self.start_calls = 0

    def create_client(self, session_blob=None, *, device_id=None, qr_provider=None):
        client = FakeClient()
        handle = FakeHandle(client)
        handle.qr_provider = qr_provider
        self.handles.append(handle)
        return handle

    async def start(self, handle: FakeHandle) -> None:
        self.start_calls += 1
        if self.failure is not None and not self.failure_after_qr:
            raise self.failure
        await handle.qr_provider.show_qr("max://qr/test-token")
        if self.failure is not None:
            raise self.failure
        release_wait = asyncio.create_task(self.release.wait())
        close_wait = asyncio.create_task(handle.closed.wait())
        done, pending = await asyncio.wait({release_wait, close_wait}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if close_wait in done:
            return
        await handle.client.on_start_handler(handle.client)
        await handle.closed.wait()

    @staticmethod
    def profile_from_client(client):
        return {"max_user_id": client.me.contact.id, "phone": client.me.contact.phone, "display_name": "Test MAX"}


async def cancel_runtime(flow_id: str) -> None:
    await max_qr_runtime.cancel(1, UUID(flow_id))


def test_qr_start_starts_client_and_returns_qr_while_runtime_is_live():
    async def scenario():
        api = FakeApi()
        service = MaxUserAuthService(settings(), api=api)
        result = await service.qr_start(1)
        flow_id = result["flow_id"]

        assert api.start_calls == 1
        assert result["qr_url"] == "max://qr/test-token"
        pending = await service.qr_status(1, UUID(flow_id))
        assert pending["status"] == "pending"
        assert pending["qr_url"] == result["qr_url"]
        await cancel_runtime(flow_id)
        assert api.handles[0].close_count == 1

    asyncio.run(scenario())


def test_client_error_before_qr_is_not_reported_as_qr_unavailable():
    async def scenario():
        api = FakeApi(failure=MaxUserApiError("MAX connection failed", code="connection_error"))
        service = MaxUserAuthService(settings(), api=api)
        try:
            await service.qr_start(1)
        except Exception as error:
            assert getattr(error, "code", None) == "connection_error"
            assert "qr_unavailable" not in str(error)
        else:
            raise AssertionError("qr_start must fail")
        assert api.handles[0].close_count == 1
        with SessionLocal() as db:
            flow = db.scalar(select(MaxAuthFlow).order_by(MaxAuthFlow.created_at.desc()))
            assert flow.status == "connection_error"

    asyncio.run(scenario())


def test_success_persists_encrypted_session_and_closes_once():
    async def scenario():
        api = FakeApi()
        service_settings = settings()
        service = MaxUserAuthService(service_settings, api=api)
        result = await service.qr_start(1, account_label="personal")
        api.release.set()
        for _ in range(20):
            status = await service.qr_status(1, UUID(result["flow_id"]))
            if status["status"] == "connected":
                break
            await asyncio.sleep(0.01)
        assert status["status"] == "connected"
        assert api.handles[0].close_count == 1
        with SessionLocal() as db:
            account = db.scalar(select(MaxAccount).where(MaxAccount.label == "personal"))
            assert account is not None
            assert account.session_ciphertext is not None
            assert MaxSessionCrypto(service_settings).decrypt(account.session_ciphertext) == b"fake-sqlite-session"

    asyncio.run(scenario())


def test_two_factor_requirement_finishes_flow_without_console_hang():
    async def scenario():
        api = FakeApi(
            failure=MaxUserApiError("MAX requires a password", code="2fa_required"),
            failure_after_qr=True,
        )
        service = MaxUserAuthService(settings(), api=api)
        result = await service.qr_start(1)
        for _ in range(20):
            status = await service.qr_status(1, UUID(result["flow_id"]))
            if status["status"] == "failed":
                break
            await asyncio.sleep(0.01)
        assert status["error_code"] == "2fa_required"
        await asyncio.sleep(0.05)
        assert api.handles[0].close_count == 1

    asyncio.run(scenario())


def test_expiration_and_repeated_start_cleanup_old_runtime():
    async def scenario():
        api = FakeApi()
        service = MaxUserAuthService(settings(ttl=1), api=api)
        first = await service.qr_start(1)
        second = await service.qr_start(1)
        assert api.handles[0].close_count == 1
        first_status = await service.qr_status(1, UUID(first["flow_id"]))
        assert first_status["status"] == "cancelled"
        await asyncio.sleep(1.1)
        second_status = await service.qr_status(1, UUID(second["flow_id"]))
        assert second_status["status"] == "expired"
        await asyncio.sleep(0.05)
        assert api.handles[1].close_count == 1

    asyncio.run(scenario())


async def complete_qr(service, api, result, identity, blob):
    flow_id = UUID(result["flow_id"])
    handle = api.handles[-1]
    handle.client.me.contact.id = identity
    handle.read_session = lambda: blob
    task = max_qr_runtime.current(1, flow_id).task
    api.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)
    assert handle.close_count == 1
    return await service.qr_status(1, flow_id)


def test_second_qr_preserves_first_session_and_rejects_implicit_overwrite():
    async def scenario():
        config = settings()
        crypto = MaxSessionCrypto(config)
        api = FakeApi()
        auth = MaxUserAuthService(config, api)
        first = await complete_qr(auth, api, await auth.qr_start(1), 42, b"private-session")
        assert first["account_label"] == "legacy"
        with SessionLocal() as db:
            original = db.get(MaxAccount, first["account_id"]).session_ciphertext

        with pytest.raises(MaxUserAuthError, match="account_label"):
            await auth.qr_start(1)
        with pytest.raises(MaxUserAuthError, match="already in use"):
            await auth.qr_start(1, account_label=" legacy ")
        assert len(api.handles) == 1

        api.release.clear()
        second = await complete_qr(auth, api, await auth.qr_start(1, account_label=" work "), 84, b"work-session")
        assert second["account_label"] == "work"
        assert second["account_id"] != first["account_id"]
        assert auth.status(1)["status"] == "multiple"
        assert (await auth.qr_status(1, UUID(first["flow_id"])))["status"] == "connected"
        with SessionLocal() as db:
            saved = db.get(MaxAccount, first["account_id"])
            assert saved.session_ciphertext == original
            assert saved.max_user_id == 42
            assert crypto.decrypt(original) == b"private-session"
            assert crypto.decrypt(db.get(MaxAccount, second["account_id"]).session_ciphertext) == b"work-session"

    asyncio.run(scenario())


def test_duplicate_identity_wrong_reconnect_and_label_race_keep_original():
    async def scenario():
        config = settings()
        api = FakeApi()
        auth = MaxUserAuthService(config, api)
        first = await complete_qr(auth, api, await auth.qr_start(1), 42, b"original")
        account_id = first["account_id"]
        with SessionLocal() as db:
            original = db.get(MaxAccount, account_id).session_ciphertext

        for target, identity, code in [
            ({"account_label": "new"}, 42, "already_linked"),
            ({"account_id": account_id}, 84, "identity_changed"),
            ({"account_label": "taken"}, 84, "label_in_use"),
        ]:
            api.release.clear()
            pending = await auth.qr_start(1, **target)
            if code == "label_in_use":
                auth.rename(1, account_id, "taken")
            failed = await complete_qr(auth, api, pending, identity, b"wrong")
            assert failed["status"] == "failed"
            assert failed["error_code"] == code
            assert len(auth.list_accounts(1)) == 1
            with SessionLocal() as db:
                saved = db.get(MaxAccount, account_id)
                assert saved.max_user_id == 42 and saved.session_ciphertext == original

        api.release.clear()
        renewed = await complete_qr(auth, api, await auth.qr_start(1, account_id), 42, b"renewed")
        assert renewed["account_id"] == account_id and renewed["account_label"] == "taken"
        with SessionLocal() as db:
            assert MaxSessionCrypto(config).decrypt(db.get(MaxAccount, account_id).session_ciphertext) == b"renewed"

    asyncio.run(scenario())


def test_parallel_qr_flows_only_replace_the_same_target():
    async def scenario():
        config = settings()
        api1, api2 = FakeApi(), FakeApi()
        auth1, auth2 = MaxUserAuthService(config, api1), MaxUserAuthService(config, api2)
        old = await auth1.qr_start(1, account_label="home")
        work = await auth2.qr_start(1, account_label="work")
        home = await auth1.qr_start(1, account_label=" home ")
        assert (await auth1.qr_status(1, UUID(old["flow_id"])))["status"] == "cancelled"
        assert (await auth2.qr_status(1, UUID(work["flow_id"])))["status"] == "pending"
        assert not await auth1.cancel(2, UUID(home["flow_id"]))
        results = await asyncio.gather(
            complete_qr(auth1, api1, home, 42, b"home"),
            complete_qr(auth2, api2, work, 84, b"work"),
        )
        assert {result["account_label"] for result in results} == {"home", "work"}

    asyncio.run(scenario())


def test_identity_already_linked_by_another_user_does_not_reveal_their_account():
    async def scenario():
        config = settings()
        api = FakeApi()
        auth = MaxUserAuthService(config, api)
        with SessionLocal() as db:
            owner = User()
            db.add(owner)
            db.flush()
            original = MaxSessionCrypto(config).encrypt(b"other-session")
            foreign = MaxAccount(user_id=owner.id, label="hidden", max_user_id=42,
                                 status="active", session_ciphertext=original)
            db.add(foreign)
            db.commit()
        with pytest.raises(MaxUserAuthError, match="not found"):
            await auth.qr_start(1, account_id=foreign.id)
        result = await complete_qr(auth, api, await auth.qr_start(1), 42, b"duplicate")
        assert result["error_code"] == "already_linked"
        assert "hidden" not in str(result) and "account_id" not in result
        assert auth.list_accounts(1) == []
        with SessionLocal() as db:
            assert db.get(MaxAccount, foreign.id).session_ciphertext == original

    asyncio.run(scenario())
