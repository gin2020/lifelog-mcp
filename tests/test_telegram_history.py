"""Offline Telegram history tests through the service and Telethon adapter."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.services.telegram_user_service import TelegramUserService, TelegramUserServiceError


class TelegramHistoryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        settings = SimpleNamespace(
            telegram_session_encryption_key=SecretStr(Fernet.generate_key().decode()),
            telegram_max_messages_per_request=100,
        )
        self.service = TelegramUserService(settings)
        self.peer = SimpleNamespace(telegram_peer_id=42, account_id=2)
        self.account = SimpleNamespace(id=2, label="Personal")
        db = self.enterContext(patch("app.services.telegram_user_service.SessionLocal"))
        self.db = db.return_value.__enter__.return_value
        self.db.scalar.return_value = self.peer
        self.db.get.return_value = self.account
        self.ids = list(range(253, 0, -1))
        self.calls = []

        async def client(user_id, account_id):
            self.assertEqual((user_id, account_id), (1, 2))
            yield self

        self.service._client = client

    async def get_messages(self, peer, limit, min_id, offset_id=0, offset_date=None):
        self.calls.append((peer, limit, min_id, offset_id, offset_date))
        return [
            SimpleNamespace(id=i, date=datetime.fromtimestamp(i // 4, timezone.utc), message=str(i))
            for i in self.ids if i > min_id and (not offset_id or i < offset_id)
            and (offset_date is None or i // 4 < offset_date)
        ][:limit]

    async def read(self, limit=100, **kw):
        return await self.service.get_messages(1, 7, limit, account_id=2, **kw)

    async def test_history_over_100_with_tied_dates_gaps_and_new_arrival(self):
        self.ids.remove(135)
        expected = self.ids.copy()
        first = await self.read(500, paginated=True)
        self.ids.insert(0, 254)
        second = await self.read(cursor=first["next_cursor"])
        last = await self.read(cursor=second["next_cursor"])
        pages = [first, second, last]
        self.assertEqual([p["count"] for p in pages], [100, 100, 52])
        self.assertEqual([p["has_more"] for p in pages], [True, True, False])
        self.assertIsNone(last["next_cursor"])
        self.assertEqual([m["id"] for p in pages for m in p["messages"]], expected)
        self.assertEqual(first["messages"][0]["account_id"], 2)
        self.db.commit.assert_not_called()

    async def test_bounds_and_exact_page(self):
        page = await self.read(4, since_ms=2000, until_ms=3001)
        self.assertEqual([m["id"] for m in page["messages"]], [15, 14, 13, 12])
        tail = await self.read(4, cursor=page["next_cursor"])
        self.assertEqual((tail["oldest_ms"], tail["newest_ms"]), (2000, 2000))
        self.assertFalse(tail["has_more"])
        empty = await self.read(since_ms=1001, until_ms=2000)
        self.assertEqual(empty["count"], 0)
        self.assertIsNone(empty["oldest_ms"])
        self.assertIsNone(empty["next_cursor"])

    async def test_invalid_or_reused_cursor_and_revoked_access(self):
        token = (await self.read(paginated=True))["next_cursor"]
        for options in (dict(cursor="bad"), dict(cursor=token, since_ms=1),
                        dict(paginated=True, after_message_id=3), dict(since_ms=4, until_ms=4)):
            with self.assertRaises(TelegramUserServiceError):
                await self.read(**options)
        for user, peer in [(3, 7), (1, 8)]:
            with self.assertRaises(TelegramUserServiceError):
                await self.service.get_messages(user, peer, 100, cursor=token)
        self.peer.telegram_peer_id = 43
        with self.assertRaises(TelegramUserServiceError):
            await self.read(cursor=token)
        self.db.scalar.return_value = None
        with self.assertRaises(TelegramUserServiceError):
            await self.read(cursor=token)
        self.assertEqual(len(self.calls), 1)

    async def test_legacy_and_configured_limit(self):
        self.service._settings.telegram_max_messages_per_request = 3
        rows = await self.read(after_message_id=251)
        self.assertEqual([m["id"] for m in rows], [253, 252])
        self.assertEqual(self.calls[0], (42, 3, 251, 0, None))
        self.assertEqual((await self.read(paginated=True))["count"], 3)
