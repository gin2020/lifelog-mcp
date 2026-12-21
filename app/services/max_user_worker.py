"""Realtime and polling workers for allowlisted MAX personal chats."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import logging

from app.config.settings import Settings, get_settings
from app.db.database import SessionLocal
from app.db.models.max_user import MaxAccount, MaxAllowedChat, MaxChatMonitor
from app.db.models.notification import NotificationOutbox
from app.db.repositories.max_user_repository import active_monitors, record_session_result
from app.services.max_session_crypto import MaxSessionCrypto
from app.services.max_user_api import MaxClientHandle, MaxUserApi
from app.services.max_user_service import MaxUserService, MaxUserServiceError


logger = logging.getLogger(__name__)


@dataclass
class _LiveClient:
    account: MaxAccount
    handle: MaxClientHandle
    task: asyncio.Task


class MaxUserWorker:
    """Keep one WebSocket per monitored account, or poll one monitor on demand."""

    def __init__(self, settings: Settings | None = None, api: MaxUserApi | None = None) -> None:
        self._settings = settings or get_settings()
        self._api = api or MaxUserApi(self._settings)
        self._crypto = MaxSessionCrypto(self._settings)

    async def run_once(self) -> bool:
        with SessionLocal() as db:
            row = db.execute(
                active_monitors().order_by(MaxChatMonitor.updated_at, MaxChatMonitor.id)
                .with_for_update(skip_locked=True).limit(1)
            ).first()
            if row is None:
                return False
            monitor, chat, account = row
            watermark = self._watermark(monitor)
            monitor.updated_at = datetime.now(timezone.utc)
            db.commit()

        service = MaxUserService(self._settings, self._api)
        try:
            async with service._client(account.user_id, account.id) as (_, handle):
                messages = await self._api.get_history(
                    handle.client, chat.max_chat_id, self._settings.max_max_messages_per_request,
                )
                incoming = [
                    message["id"] for message in messages
                    if not service._is_outgoing(message, account.max_user_id)
                    and isinstance(message.get("id"), int)
                    and (watermark is None or message["id"] > watermark)
                ]
                if incoming:
                    self._advance_monitor(account, chat.max_chat_id, max(incoming), len(incoming))
        except MaxUserServiceError:
            logger.warning("MAX User API monitor failed: account_id=%s monitor_id=%s", account.id, monitor.id)
        except Exception:
            record_session_result(account, error="Unexpected MAX User API worker error")
            logger.exception("MAX monitor failed unexpectedly: account_id=%s monitor_id=%s", account.id, monitor.id)
        return True

    async def run_forever(self, stop_event: asyncio.Event, refresh_seconds: float = 10.0) -> None:
        live: dict[int, _LiveClient] = {}
        try:
            while not stop_event.is_set():
                accounts = self._monitored_accounts()
                for account_id, client in list(live.items()):
                    current = accounts.get(account_id)
                    if current is None or current.session_ciphertext != client.account.session_ciphertext:
                        await self._stop_client(live.pop(account_id))
                        continue
                    try:
                        if client.task.done():
                            client.task.result()
                        self._sync_session(client)
                        if not client.task.done():
                            continue
                    except (Exception, asyncio.CancelledError):
                        record_session_result(client.account, error="MAX realtime client stopped")
                        logger.warning("MAX realtime client stopped: account_id=%s", account_id)
                    await self._stop_client(live.pop(account_id))
                    # Retry on the next refresh, with a fresh session snapshot.
                    del accounts[account_id]

                for account_id, account in accounts.items():
                    if account_id in live:
                        continue
                    try:
                        live[account_id] = await self._start_client(account)
                    except Exception:
                        record_session_result(account, error="MAX realtime client could not be started")
                        logger.exception("MAX realtime client startup failed: account_id=%s", account_id)

                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=refresh_seconds)
                except asyncio.TimeoutError:
                    pass
        finally:
            for client in live.values():
                await self._stop_client(client)

    async def _start_client(self, account: MaxAccount) -> _LiveClient:
        handle = self._api.create_client(self._crypto.decrypt(account.session_ciphertext), device_id=account.device_id)
        try:
            @handle.client.on_message()
            async def _on_message(message, _client):
                MaxUserApi.check_identity(handle.client, account.max_user_id)
                normalized = self._api.message_from_object(message)
                chat_id = normalized.get("chat_id")
                message_id = normalized.get("id")
                if not isinstance(chat_id, int) or not isinstance(message_id, int):
                    return
                if not MaxUserService._is_outgoing(normalized, account.max_user_id):
                    self._advance_monitor(account, chat_id, message_id, 1)

            task = asyncio.create_task(self._api.start(handle), name=f"max-ws-{account.id}")
            return _LiveClient(account, handle, task)
        except Exception:
            await handle.close()
            raise

    def _sync_session(self, client: _LiveClient) -> None:
        MaxUserApi.check_identity(client.handle.client, client.account.max_user_id)
        blob = client.handle.read_session()
        if blob and blob != self._crypto.decrypt(client.account.session_ciphertext):
            record_session_result(client.account, ciphertext=self._crypto.encrypt(blob))

    @staticmethod
    async def _stop_client(client: _LiveClient) -> None:
        client.task.cancel()
        await asyncio.gather(client.task, return_exceptions=True)
        try:
            await client.handle.close()
        except Exception:
            logger.warning("MAX realtime client cleanup failed: account_id=%s", client.account.id)

    @staticmethod
    def _monitored_accounts() -> dict[int, MaxAccount]:
        with SessionLocal() as db:
            query = active_monitors().with_only_columns(MaxAccount).distinct()
            return {account.id: account for account in db.scalars(query)}

    @staticmethod
    def _watermark(monitor: MaxChatMonitor) -> int | None:
        return max((value for value in (monitor.anchor_message_id, monitor.last_notified_message_id)
                    if value is not None), default=None)

    @classmethod
    def _advance_monitor(cls, account: MaxAccount, chat_id: int, message_id: int, message_count: int) -> None:
        with SessionLocal() as db:
            row = db.execute(active_monitors().where(
                MaxAccount.id == account.id,
                MaxAccount.user_id == account.user_id,
                MaxAccount.session_ciphertext == account.session_ciphertext,
                MaxAllowedChat.max_chat_id == chat_id,
            ).with_for_update()).first()
            if row is None:
                return
            monitor, chat, current_account = row
            current = cls._watermark(monitor)
            if current is not None and message_id <= current:
                return
            monitor.last_notified_message_id = message_id
            monitor.updated_at = datetime.now(timezone.utc)
            db.add(NotificationOutbox(
                aggregate_type="max_chat_monitor",
                aggregate_id=monitor.id,
                event_type="max.new_messages",
                user_id=account.user_id,
                payload={
                    "aggregate_type": "max_chat_monitor",
                    "aggregate_id": monitor.id,
                    "event_type": "max.new_messages",
                    "message_count": message_count,
                    "last_message_id": message_id,
                    "display_name": chat.display_name or f"MAX chat {chat_id}",
                    "account_id": account.id,
                    "account_label": current_account.label,
                },
            ))
            db.commit()
