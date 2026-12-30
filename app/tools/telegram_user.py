"""MCP tools for a user's Telegram account through MTProto."""

from pathlib import Path
from typing import Any
from uuid import UUID

from app.core.dependencies import get_request_user_id
from app.core.mcp import mcp
from app.db.database import SessionLocal
from app.tools.auth_qr import AuthResult, auth_result
from app.services.telegram_history import TelegramHistoryPage
from app.services.telegram_user_auth import TelegramUserAuthError, TelegramUserAuthService
from app.services.telegram_user_service import TelegramUserService, TelegramUserServiceError


TELEGRAM_SEND_CONFIRMATION_UI_URI = "ui://telegram/send-confirmation-v1.html"
TELEGRAM_SEND_CONFIRMATION_UI_PATH = Path(__file__).resolve().parents[1] / "ui" / "telegram_send_confirmation.html"
TELEGRAM_SEND_CONFIRMATION_UI_DOMAIN = "https://mcp.jesarion.com"
TELEGRAM_SEND_CONFIRMATION_TOOL_META = {
    "ui": {
        "resourceUri": TELEGRAM_SEND_CONFIRMATION_UI_URI,
        "visibility": ["model", "app"],
    },
    "openai/outputTemplate": TELEGRAM_SEND_CONFIRMATION_UI_URI,
}
TELEGRAM_SEND_ACTION_META = {
    "ui": {"visibility": ["model", "app"]},
    "openai/widgetAccessible": True,
}


def _user_id() -> int:
    with SessionLocal() as db:
        return get_request_user_id(db)


@mcp.tool()
async def telegram_connect(operation: str, phone: str | None = None, flow_id: str | None = None, code: str | None = None, password: str | None = None, account_id: int | None = None, account_label: str | None = None) -> AuthResult:
    """Use qr_start to add a Telegram account, optionally with a new account_label.
    Use account_id only to refresh the same account. Poll qr_status with the returned flow_id.
    Both return a private PNG image and expires_in_seconds while the QR is available.
    Display the image directly. Never print qr_url or send it to a QR service.
    Phone login uses start and submit_code. Use cancel to stop.
    For password_required, direct the user to scripts.telegram_2fa on the trusted server,
    then poll qr_status. Never ask for a password in chat. submit_2fa is for trusted clients.
    If the image is hidden, use auth_qr_preview with this flow_id.
    """
    service = TelegramUserAuthService()
    user_id = _user_id()
    try:
        if operation == "start":
            if phone is None:
                raise TelegramUserAuthError("phone is required for start")
            return auth_result(await service.start(user_id, phone, account_id, account_label))
        if operation == "qr_start":
            return auth_result(await service.qr_start(user_id, account_id, account_label))
        if flow_id is None:
            raise TelegramUserAuthError("flow_id is required")
        parsed = UUID(flow_id)
        if operation == "qr_status":
            return auth_result(await service.qr_status(user_id, parsed))
        if operation == "cancel":
            return auth_result({"flow_id": flow_id, "status": "cancelled" if await service.cancel(user_id, parsed) else "not_found"})
        if operation == "submit_code":
            if code is None:
                raise TelegramUserAuthError("code is required")
            return auth_result(await service.submit_code(user_id, parsed, code))
        if operation == "submit_2fa":
            if password is None:
                raise TelegramUserAuthError("password is required")
            return auth_result(await service.submit_2fa(user_id, parsed, password))
        raise TelegramUserAuthError(
            "operation must be start, submit_code, submit_2fa, qr_start, qr_status, or cancel"
        )
    except (TelegramUserAuthError, ValueError) as error:
        raise RuntimeError(str(error)) from None


@mcp.tool()
def telegram_status(account_id: int | None = None) -> dict[str, object]:
    return TelegramUserAuthService().status(_user_id(), account_id)


@mcp.tool()
def telegram_list_accounts() -> list[dict[str, object]]:
    return TelegramUserAuthService().list_accounts(_user_id())


@mcp.tool()
def telegram_rename_account(account_id: int, account_label: str) -> dict[str, object]:
    return TelegramUserAuthService().rename(_user_id(), account_id, account_label)


@mcp.tool()
def telegram_disconnect(account_id: int | None = None) -> dict[str, str | int | None]:
    service = TelegramUserAuthService()
    before = service.status(_user_id(), account_id)
    disconnected = service.disconnect(_user_id(), account_id)
    return {"account_id": before.get("account_id", account_id), "account_label": before.get("account_label"), "status": "disconnected" if disconnected else "not_connected"}


@mcp.tool()
async def telegram_search_contacts(query: str, account_id: int | None = None) -> dict[str, object]:
    """Search the connected user's Telegram contacts or exact peer identifiers."""
    return await TelegramUserService().search_contacts(_user_id(), query, account_id)


@mcp.tool()
async def telegram_add_allowed_contact(
    reference: str | int | None = None,
    telegram_peer_id: int | None = None,
    account_id: int | None = None,
) -> dict[str, object]:
    if reference is not None and telegram_peer_id is not None:
        raise TelegramUserServiceError("Provide either reference or telegram_peer_id, not both")
    if reference is None:
        reference = telegram_peer_id
    if reference is None:
        raise TelegramUserServiceError("reference or telegram_peer_id is required")
    return await TelegramUserService().add_allowed_peer(_user_id(), reference, account_id)


@mcp.tool()
def telegram_list_allowed_contacts(account_id: int | None = None) -> list[dict[str, object]]:
    return TelegramUserService().list_allowed_peers(_user_id(), account_id)


@mcp.tool()
def telegram_remove_allowed_contact(allowed_peer_id: int) -> dict[str, object]:
    user_id = _user_id()
    service = TelegramUserService()
    peer = next((item for item in service.list_allowed_peers(user_id) if item["allowed_peer_id"] == allowed_peer_id), None)
    removed = service.remove_allowed_peer(user_id, allowed_peer_id)
    return {"allowed_peer_id": allowed_peer_id, "account_id": peer.get("account_id") if peer else None, "account_label": peer.get("account_label") if peer else None, "status": "removed" if removed else "not_found"}


@mcp.tool(meta=TELEGRAM_SEND_CONFIRMATION_TOOL_META)
def telegram_send_message(allowed_peer_id: int, text: str, account_id: int | None = None) -> dict[str, object]:
    return TelegramUserService().create_send_request(_user_id(), allowed_peer_id, text, account_id)


@mcp.tool(meta=TELEGRAM_SEND_ACTION_META)
async def telegram_confirm_send(request_id: str) -> dict[str, object]:
    return await TelegramUserService().confirm_send(_user_id(), UUID(request_id))


@mcp.tool(meta=TELEGRAM_SEND_ACTION_META)
def telegram_cancel_send(request_id: str) -> dict[str, object]:
    return TelegramUserService().cancel_send(_user_id(), UUID(request_id))


@mcp.tool()
async def telegram_get_messages(
    allowed_peer_id: int, limit: int = 20, after_message_id: int | None = None,
    account_id: int | None = None, paginated: bool = False, cursor: str | None = None,
    since_ms: int | None = None, until_ms: int | None = None,
) -> list[dict[str, object]] | TelegramHistoryPage:
    """Read an allowed Telegram dialogue without moving the monitoring watermark.
    For more than 100 messages use paginated=true, limit=100. Follow next_cursor
    as cursor on the same account and peer until has_more=false or the target count.
    Pages are newest first. Optional Unix ms range [since_ms, until_ms) or cursor
    enables paging. Legacy calls return a list. Do not mix paging with after_message_id.
    """
    return await TelegramUserService().get_messages(
        _user_id(), allowed_peer_id, limit, after_message_id, account_id,
        paginated=paginated, cursor=cursor, since_ms=since_ms, until_ms=until_ms,
    )


@mcp.tool()
async def telegram_get_new_messages(limit: int = 20, account_id: int | None = None) -> list[dict[str, object]]:
    """Return unread inbound messages from active allowlisted monitors."""
    return await TelegramUserService().get_new_messages(_user_id(), limit, account_id)


@mcp.tool()
def telegram_start_monitoring(allowed_peer_id: int, kind: str = "new_messages", anchor_message_id: int | None = None, account_id: int | None = None) -> dict[str, object]:
    return TelegramUserService().start_monitoring(_user_id(), allowed_peer_id, kind, anchor_message_id, account_id)


@mcp.tool()
def telegram_stop_monitoring(allowed_peer_id: int, account_id: int | None = None) -> dict[str, object]:
    return {"allowed_peer_id": allowed_peer_id, "account_id": account_id, "status": "stopped" if TelegramUserService().stop_monitoring(_user_id(), allowed_peer_id, account_id) else "not_found"}


@mcp.resource(
    TELEGRAM_SEND_CONFIRMATION_UI_URI,
    name="telegram-send-confirmation",
    description="Interactive confirmation card for a prepared Telegram message.",
    mime_type="text/html;profile=mcp-app",
    meta={
        "ui": {
            "prefersBorder": True,
            "domain": TELEGRAM_SEND_CONFIRMATION_UI_DOMAIN,
            "csp": {
                "connectDomains": [],
                "resourceDomains": [],
            },
        },
        "openai/widgetDescription": "Confirms the exact Telegram recipient and message before sending.",
    },
)
def telegram_send_confirmation_resource() -> str:
    return TELEGRAM_SEND_CONFIRMATION_UI_PATH.read_text(encoding="utf-8")
