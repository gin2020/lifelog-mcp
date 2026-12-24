"""ORM-модели приложения.

Добавляйте импорт каждой будущей модели в этот модуль, чтобы Alembic включал её
в ``Base.metadata`` при автогенерации миграций.
"""

"""ORM-модели приложения."""

from app.db.models.mail import MailAccount, MailContact
from app.db.models.finance_event import FinanceEvent
from app.db.models.finance_item import FinanceItem
from app.db.models.memory import Memory
from app.db.models.memory_embedding import MemoryEmbedding
from app.db.models.notification import NotificationOutbox, TelegramNotificationSubscription
from app.db.models.oauth import (
    OAuthAuthorizationCode,
    OAuthAuthorizationRequest,
    OAuthClient,
    OAuthRefreshToken,
)
from app.db.models.user import User, UserIdentity
from app.db.models.telegram_user import (
    TelegramAccount,
    TelegramAllowedPeer,
    TelegramAuthFlow,
    TelegramDialogueMonitor,
    TelegramSendRequest,
)
from app.db.models.max_user import (
    MaxAccount,
    MaxAllowedChat,
    MaxAuthFlow,
    MaxChatMonitor,
    MaxSendRequest,
)

__all__ = [
    "MailAccount",
    "MailContact",
    "Memory",
    "MemoryEmbedding",
    "FinanceEvent",
    "FinanceItem",
    "User",
    "UserIdentity",
    "OAuthClient",
    "OAuthAuthorizationRequest",
    "OAuthAuthorizationCode",
    "OAuthRefreshToken",
    "NotificationOutbox",
    "TelegramNotificationSubscription",
    "TelegramAccount",
    "TelegramAuthFlow",
    "TelegramAllowedPeer",
    "TelegramDialogueMonitor",
    "TelegramSendRequest",
    "MaxAccount",
    "MaxAuthFlow",
    "MaxAllowedChat",
    "MaxChatMonitor",
    "MaxSendRequest",
]
