"""Staged QR authorization and encrypted session persistence for MAX."""

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import logging
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.config.settings import Settings, get_settings
from app.db.database import SessionLocal
from app.db.models.max_user import MaxAccount, MaxAuthFlow
from app.db.repositories.max_user_repository import is_expired
from app.services.auth_qr import qr_payload
from app.services.max_session_crypto import MaxSessionCrypto
from app.services.max_user_api import MaxClientHandle, MaxUserApi, MaxUserApiError


logger = logging.getLogger(__name__)

_FLOW_FAILURE_CODES = {
    "qr_unavailable",
    "qr_expired",
    "connection_error",
    "timeout",
    "session_invalid",
    "auth_error",
    "2fa_required",
    "identity_missing",
    "no_login_token",
    "invalid_response",
    "max_error",
    "already_linked",
    "identity_changed",
    "label_in_use",
}


class MaxUserAuthError(RuntimeError):
    """Safe user-facing MAX authorization error."""

    def __init__(self, message: str, *, code: str = "max_auth_error") -> None:
        super().__init__(message)
        self.code = code

    def __str__(self) -> str:
        return f"[{self.code}] {self.args[0]}"


class MaxQrHandler:
    """Capture the QR URL without printing it or blocking the auth flow."""

    def __init__(self, flow_id: UUID | None = None) -> None:
        self.flow_id = flow_id
        self.url: str | None = None
        self.expires_at: datetime | None = None
        self.stage = "connect"
        self.ready = asyncio.Event()

    async def show_qr(self, qr_url: str) -> None:
        self.stage = "poll_qr"
        self.url = qr_url
        self.ready.set()


class MaxQrRuntime:
    def __init__(self, user_id: int, flow_id: UUID, handle: MaxClientHandle, qr: MaxQrHandler, deadline: datetime) -> None:
        self.user_id = user_id
        self.flow_id = flow_id
        self.handle = handle
        self.qr = qr
        self.deadline = deadline
        self.authorized = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.client_task: asyncio.Task | None = None


class MaxQrRuntimeManager:
    """Keep live PyMax QR clients in memory while the user scans the code."""

    def __init__(self) -> None:
        self._runtimes: dict[tuple[int, UUID], MaxQrRuntime] = {}

    def current(self, user_id: int, flow_id: UUID) -> MaxQrRuntime | None:
        return self._runtimes.get((user_id, flow_id))

    async def cancel(self, user_id: int, flow_id: UUID) -> None:
        runtime = self._runtimes.pop((user_id, flow_id), None)
        if runtime is None:
            return
        if runtime.task is not None and not runtime.task.done() and runtime.task is not asyncio.current_task():
            runtime.task.cancel()
            try:
                await runtime.task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        await runtime.handle.close()


max_qr_runtime = MaxQrRuntimeManager()


class MaxUserAuthService:
    """Start QR login and persist only encrypted PyMax session files."""

    def __init__(self, settings: Settings | None = None, api: MaxUserApi | None = None) -> None:
        self._settings = settings or get_settings()
        self._api = api or MaxUserApi(self._settings)
        self._crypto = MaxSessionCrypto(self._settings)

    async def qr_start(self, user_id: int, account_id: int | None = None, account_label: str | None = None) -> dict[str, object]:
        if account_label is not None:
            account_label = self._normalize_label(account_label)
        self._validate_target(user_id, account_id, account_label)
        if account_id is None and account_label is None:
            account_label = "legacy"
        flow_id = uuid4()
        now = datetime.now(timezone.utc)
        deadline = now + timedelta(seconds=self._settings.max_user_auth_flow_ttl_seconds)
        qr = MaxQrHandler(flow_id)
        handle = self._api.create_client(qr_provider=qr)
        runtime = MaxQrRuntime(user_id, flow_id, handle, qr, deadline)
        try:
            with SessionLocal() as db:
                cancelled = self._cancel_active_flows(db, user_id, account_id, account_label)
                db.add(MaxAuthFlow(
                    id=flow_id,
                    user_id=user_id,
                    account_id=account_id,
                    account_label=account_label,
                    status="qr_code_required",
                    expires_at=deadline,
                ))
                db.commit()

            @handle.client.on_start()
            async def _authorized(_client) -> None:
                qr.stage = "authorized"
                qr.url = None
                runtime.authorized.set()

            max_qr_runtime._runtimes[(user_id, flow_id)] = runtime
            runtime.task = asyncio.create_task(self._run_qr(runtime, account_id), name=f"max-qr-{user_id}-{flow_id}")
            runtime.task.add_done_callback(self._consume_task_exception)
        except Exception:
            max_qr_runtime._runtimes.pop((user_id, flow_id), None)
            await handle.close()
            raise

        for previous in cancelled:
            await max_qr_runtime.cancel(user_id, previous)

        qr_wait = asyncio.create_task(qr.ready.wait(), name=f"max-qr-ready-{flow_id}")
        try:
            done, _ = await asyncio.wait(
                {qr_wait, runtime.task},
                timeout=min(30, self._settings.max_user_auth_flow_ttl_seconds),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if runtime.task in done:
                self._raise_task_error(runtime.task)
                result = await self.qr_status(user_id, flow_id)
                if result.get("status") == "connected":
                    return result
                raise MaxUserAuthError("MAX QR authorization ended before returning a QR code", code="qr_unavailable")
            if qr_wait not in done:
                self._mark_flow_failure(flow_id, "qr_unavailable")
                raise MaxUserAuthError("MAX did not return a QR code", code="qr_unavailable")
        except MaxUserAuthError:
            await max_qr_runtime.cancel(user_id, flow_id)
            raise
        finally:
            if not qr_wait.done():
                qr_wait.cancel()
            with suppress(asyncio.CancelledError):
                await qr_wait

        return qr_payload(flow_id, "qr_code_required", qr.url, qr.expires_at or deadline, deadline)

    async def _run_qr(self, runtime: MaxQrRuntime, account_id: int | None) -> None:
        runtime.client_task = asyncio.create_task(self._api.start(runtime.handle), name=f"max-client-{runtime.flow_id}")
        authorized_wait: asyncio.Task | None = None
        try:
            authorized_wait = asyncio.create_task(runtime.authorized.wait(), name=f"max-authorized-{runtime.flow_id}")
            done, _ = await asyncio.wait(
                {authorized_wait, runtime.client_task},
                timeout=max(1, (runtime.deadline - datetime.now(timezone.utc)).total_seconds()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise MaxUserAuthError("The MAX QR code expired; start a new authorization flow", code="qr_expired")
            # A WebSocket can close just after on_start. A verified profile and
            # session are still usable even if the long-running task also ended.
            if not runtime.authorized.is_set():
                self._raise_task_error(runtime.client_task)
                raise MaxUserAuthError("MAX authorization ended before login", code="auth_error")
            runtime.qr.stage = "persist"
            self._finish(runtime, account_id)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            safe_error = self._safe_auth_error(error)
            self._mark_flow_failure(runtime.flow_id, safe_error.code)
            self._log_failure(runtime, error, safe_error.code)
            if error is safe_error:
                raise
            raise safe_error from error
        finally:
            if authorized_wait is not None and not authorized_wait.done():
                authorized_wait.cancel()
            if authorized_wait is not None:
                with suppress(asyncio.CancelledError):
                    await authorized_wait
            await self._stop_runtime_client(runtime)
            max_qr_runtime._runtimes.pop((runtime.user_id, runtime.flow_id), None)

    @staticmethod
    def _log_failure(runtime: MaxQrRuntime, error: Exception, code: str) -> None:
        # Never log exception strings, validation inputs, frames' locals or provider responses.
        cause = error
        while isinstance(cause, (MaxUserAuthError, MaxUserApiError)) and cause.__cause__ not in (None, cause):
            cause = cause.__cause__
        trace = cause.__traceback__
        while trace and trace.tb_next:
            trace = trace.tb_next
        opcode = getattr(cause, "opcode", None)
        logger.warning(
            "MAX QR authorization failed: flow_id=%s stage=%s error_code=%s exception_class=%s "
            "function=%s line=%s opcode=%s authorized=%s",
            runtime.flow_id, runtime.qr.stage, code if code in _FLOW_FAILURE_CODES else "max_error",
            type(cause).__name__, trace.tb_frame.f_code.co_name if trace else "unknown",
            trace.tb_lineno if trace else 0, int(opcode) if isinstance(opcode, int) else None,
            runtime.authorized.is_set(),
        )

    async def _stop_runtime_client(self, runtime: MaxQrRuntime) -> None:
        client_task = runtime.client_task
        if client_task is not None and not client_task.done():
            with suppress(Exception):
                await runtime.handle.close()
            try:
                await asyncio.wait_for(asyncio.shield(client_task), timeout=5)
            except asyncio.TimeoutError:
                client_task.cancel()
                with suppress(asyncio.CancelledError):
                    await client_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        elif client_task is not None:
            with suppress(asyncio.CancelledError, Exception):
                await client_task
        with suppress(Exception):
            await runtime.handle.close()

    @staticmethod
    def _safe_auth_error(error: Exception) -> MaxUserAuthError:
        if isinstance(error, MaxUserAuthError):
            return error
        if isinstance(error, MaxUserApiError):
            return MaxUserAuthError(str(error), code=error.code)
        return MaxUserAuthError("MAX authorization failed", code="auth_error")

    @classmethod
    def _raise_task_error(cls, task: asyncio.Task) -> None:
        try:
            task.result()
        except asyncio.CancelledError as error:
            raise MaxUserAuthError("MAX authorization was cancelled", code="auth_error") from error
        except MaxUserAuthError:
            raise
        except Exception as error:
            raise cls._safe_auth_error(error) from error

    @staticmethod
    def _consume_task_exception(task: asyncio.Task) -> None:
        with suppress(asyncio.CancelledError, Exception):
            task.exception()

    @staticmethod
    def _failure_message(code: str) -> str:
        return {
            "qr_unavailable": "MAX did not return a QR code",
            "qr_expired": "The MAX QR code expired; start a new authorization flow",
            "connection_error": "MAX connection failed during authorization",
            "timeout": "MAX authorization timed out",
            "session_invalid": "The MAX session is no longer authorized",
            "auth_error": "MAX authorization failed",
            "2fa_required": "MAX requires a 2FA password; headless QR authorization cannot continue",
            "identity_missing": "MAX did not return an account identity or session",
            "no_login_token": "MAX did not issue a login token after confirmation",
            "invalid_response": "MAX returned an unexpected response format",
            "max_error": "MAX authorization failed",
            "already_linked": "This MAX account is already linked. Check max_list_accounts before reconnecting by account_id.",
            "identity_changed": "The scanned MAX account does not match the selected account_id",
            "label_in_use": "MAX account label is already in use",
        }.get(code, "MAX authorization failed")

    @staticmethod
    def _mark_flow_failure(flow_id: UUID, code: str) -> None:
        status = code if code in _FLOW_FAILURE_CODES else "max_error"
        with SessionLocal() as db:
            db.execute(update(MaxAuthFlow).where(
                MaxAuthFlow.id == flow_id, MaxAuthFlow.status == "qr_code_required",
            ).values(status=status))
            db.commit()

    @classmethod
    def _account_conflict(cls, error: IntegrityError) -> MaxUserAuthError:
        # A concurrent QR or rename can win after validation.
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if constraint == "uq_max_account_max_user_id" or "max_accounts.max_user_id" in str(error.orig):
            code = "already_linked"
        elif constraint == "uq_max_account_user_label" or "max_accounts.user_id, max_accounts.label" in str(error.orig):
            code = "label_in_use"
        else:
            raise error
        return MaxUserAuthError(cls._failure_message(code), code=code)

    def _finish(self, runtime: MaxQrRuntime, account_id: int | None) -> None:
        profile = self._api.profile_from_client(runtime.handle.client)
        max_user_id = profile.get("max_user_id")
        session_blob = runtime.handle.read_session()
        if type(max_user_id) is not int or not session_blob:
            raise MaxUserAuthError("MAX did not return an account identity or session", code="identity_missing")
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            flow = db.scalar(select(MaxAuthFlow).where(
                MaxAuthFlow.id == runtime.flow_id,
                MaxAuthFlow.user_id == runtime.user_id,
                MaxAuthFlow.status == "qr_code_required",
            ).with_for_update())
            if flow is None or flow.account_id != account_id:
                raise MaxUserAuthError("MAX authorization is no longer active", code="auth_error")
            if is_expired(flow.expires_at):
                raise MaxUserAuthError(self._failure_message("qr_expired"), code="qr_expired")

            if account_id is None:
                # A new QR is insert-only, even if the label was taken during scanning.
                if db.scalar(select(MaxAccount.id).where(MaxAccount.max_user_id == max_user_id)) is not None:
                    raise MaxUserAuthError(self._failure_message("already_linked"), code="already_linked")
                account = MaxAccount(user_id=runtime.user_id, label=flow.account_label or "legacy", max_user_id=max_user_id)
                db.add(account)
            else:
                account = db.scalar(select(MaxAccount).where(
                    MaxAccount.id == account_id, MaxAccount.user_id == runtime.user_id,
                ).with_for_update())
                if account is None or account.max_user_id != max_user_id:
                    raise MaxUserAuthError(self._failure_message("identity_changed"), code="identity_changed")
            account.device_id = getattr(getattr(runtime.handle.client, "extra_config", None), "device_id", None)
            account.phone = str(profile.get("phone")) if profile.get("phone") is not None else None
            account.display_name = profile.get("display_name")
            account.session_ciphertext = self._crypto.encrypt(session_blob)
            account.status = "active"
            account.last_connected_at = now
            account.last_sync_at = now
            account.last_error = None
            try:
                db.flush()
                flow.account_id = account.id
                flow.status = "completed"
                db.commit()
            except IntegrityError as error:
                raise self._account_conflict(error) from None

    async def qr_status(self, user_id: int, flow_id: UUID) -> dict[str, object]:
        with SessionLocal() as db:
            flow = db.scalar(select(MaxAuthFlow).where(MaxAuthFlow.id == flow_id, MaxAuthFlow.user_id == user_id).with_for_update())
            if flow is None:
                raise MaxUserAuthError("MAX authorization flow was not found")
            if flow.status == "completed":
                result = {"flow_id": str(flow_id), "status": "connected"}
                account = db.scalar(select(MaxAccount).where(MaxAccount.id == flow.account_id, MaxAccount.user_id == user_id))
                if account is not None:
                    result.update(account_id=account.id, account_label=account.label, max_user_id=account.max_user_id)
                return result
            if flow.status == "cancelled":
                return {"flow_id": str(flow_id), "status": "cancelled"}
            if flow.status in _FLOW_FAILURE_CODES:
                if flow.status == "qr_expired":
                    return {"flow_id": str(flow_id), "status": "expired", "expires_in_seconds": 0, "error_code": flow.status, "error": self._failure_message(flow.status)}
                return {"flow_id": str(flow_id), "status": "failed", "error_code": flow.status, "error": self._failure_message(flow.status)}
            runtime = max_qr_runtime.current(user_id, flow_id)
            if is_expired(flow.expires_at) or runtime is None:
                flow.status = "qr_expired"
                db.commit()
                return {"flow_id": str(flow_id), "status": "expired", "expires_in_seconds": 0, "error_code": "qr_expired", "error": self._failure_message("qr_expired")}
            qr = runtime.qr
            if qr.url and qr.expires_at and is_expired(qr.expires_at):
                flow.status = "qr_expired"
                db.commit()
                return {"flow_id": str(flow_id), "status": "expired", "expires_in_seconds": 0, "error_code": "qr_expired",
                        "error": self._failure_message("qr_expired")}
            return qr_payload(flow_id, "pending", qr.url, qr.expires_at or runtime.deadline, runtime.deadline)

    async def cancel(self, user_id: int, flow_id: UUID) -> bool:
        await max_qr_runtime.cancel(user_id, flow_id)
        with SessionLocal() as db:
            flow = db.scalar(select(MaxAuthFlow).where(MaxAuthFlow.id == flow_id, MaxAuthFlow.user_id == user_id).with_for_update())
            if flow is None or flow.status in {"cancelled", "completed", *_FLOW_FAILURE_CODES}:
                return False
            flow.status = "cancelled"
            db.commit()
            return True

    def status(self, user_id: int, account_id: int | None = None) -> dict[str, object]:
        with SessionLocal() as db:
            query = select(MaxAccount).where(MaxAccount.user_id == user_id)
            if account_id is not None:
                query = query.where(MaxAccount.id == account_id)
            accounts = list(db.scalars(query.order_by(MaxAccount.id)))
            if not accounts:
                return {"connected": False, "status": "not_connected"}
            if account_id is None and len(accounts) > 1:
                return {"connected": any(account.status == "active" for account in accounts), "status": "multiple", "accounts": [self._account_result(account) for account in accounts]}
            return self._account_result(accounts[0])

    def list_accounts(self, user_id: int) -> list[dict[str, object]]:
        with SessionLocal() as db:
            return [self._account_result(account) for account in db.scalars(select(MaxAccount).where(MaxAccount.user_id == user_id).order_by(MaxAccount.id))]

    def disconnect(self, user_id: int, account_id: int | None = None) -> bool:
        with SessionLocal() as db:
            query = select(MaxAccount).where(MaxAccount.user_id == user_id)
            if account_id is not None:
                query = query.where(MaxAccount.id == account_id)
            accounts = list(db.scalars(query.with_for_update()))
            if account_id is None and len(accounts) > 1:
                raise MaxUserAuthError("Multiple MAX accounts are connected; choose account_id")
            if not accounts:
                return False
            account = accounts[0]
            account.status = "revoked"
            account.session_ciphertext = None
            db.commit()
            return True

    @staticmethod
    def _normalize_label(label: str) -> str:
        label = label.strip()
        if not label or len(label) > 64 or "\x00" in label:
            raise MaxUserAuthError("Account label must contain 1 to 64 characters")
        return label

    def rename(self, user_id: int, account_id: int, label: str) -> dict[str, object]:
        label = self._normalize_label(label)
        with SessionLocal() as db:
            account = db.scalar(select(MaxAccount).where(
                MaxAccount.id == account_id, MaxAccount.user_id == user_id,
            ).with_for_update())
            if account is None:
                raise MaxUserAuthError("MAX account was not found")
            account.label = label
            try:
                db.commit()
            except IntegrityError as error:
                raise self._account_conflict(error) from None
            return self._account_result(account)

    def _validate_target(self, user_id: int, account_id: int | None, account_label: str | None) -> None:
        with SessionLocal() as db:
            owned = select(MaxAccount).where(MaxAccount.user_id == user_id)
            if account_id is not None:
                target = db.scalar(owned.where(MaxAccount.id == account_id))
                if target is None:
                    raise MaxUserAuthError("MAX account was not found")
                if account_label is not None and account_label != target.label:
                    raise MaxUserAuthError("account_label does not match account_id")
            elif account_label is None:
                if db.scalar(owned.limit(1)) is not None:
                    raise MaxUserAuthError("Specify a new account_label or an existing account_id to reconnect")
            elif db.scalar(owned.where(MaxAccount.label == account_label)) is not None:
                raise MaxUserAuthError(self._failure_message("label_in_use"), code="label_in_use")

    @staticmethod
    def _cancel_active_flows(db, user_id: int, account_id: int | None, account_label: str | None) -> list[UUID]:
        query = update(MaxAuthFlow).where(
            MaxAuthFlow.user_id == user_id,
            MaxAuthFlow.status == "qr_code_required",
            MaxAuthFlow.account_id == account_id,
        )
        if account_id is None:
            query = query.where(MaxAuthFlow.account_label == account_label)
        return list(db.scalars(query.values(status="cancelled").returning(MaxAuthFlow.id)))

    @staticmethod
    def _account_result(account: MaxAccount) -> dict[str, object]:
        return {"account_id": account.id, "account_label": account.label, "connected": account.status == "active", "status": account.status, "max_user_id": account.max_user_id, "display_name": account.display_name, "phone": account.phone, "device_id": account.device_id, "last_connected_at": account.last_connected_at.isoformat() if account.last_connected_at else None, "last_sync_at": account.last_sync_at.isoformat() if account.last_sync_at else None, "last_error": account.last_error}
