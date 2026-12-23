"""MCP tools for a user's personal MAX account through the unofficial user API."""

from uuid import UUID

from app.core.dependencies import get_request_user_id
from app.core.mcp import mcp
from app.db.database import SessionLocal
from app.tools.auth_qr import AuthResult, auth_result
from app.services.max_history import HistoryPage
from app.services.max_user_auth import MaxUserAuthError, MaxUserAuthService
from app.services.max_user_service import MaxUserService, MaxUserServiceError


def _user_id() -> int:
    with SessionLocal() as db:
        return get_request_user_id(db)


@mcp.tool()
async def max_connect(operation: str, flow_id: str | None = None, account_id: int | None = None, account_label: str | None = None) -> AuthResult:
    """Use qr_start to add a MAX account with a new account_label (optional only for the first).
    To refresh an existing session, pass its account_id and scan with the same MAX identity.
    Use qr_status with flow_id to retrieve the current PNG without starting another login.
    Display the supplied private image directly. Never print qr_url or send it to a QR service.
    Check expires_in_seconds. Use cancel with flow_id to stop. For already_linked, check max_list_accounts.
    If the image is hidden, use auth_qr_preview with this flow_id.
    """
    service = MaxUserAuthService()
    user_id = _user_id()
    try:
        if operation == "qr_start":
            return auth_result(await service.qr_start(user_id, account_id, account_label))
        if flow_id is None:
            raise MaxUserAuthError("flow_id is required")
        parsed = UUID(flow_id)
        if operation == "qr_status":
            return auth_result(await service.qr_status(user_id, parsed))
        if operation == "cancel":
            return auth_result({"flow_id": flow_id, "status": "cancelled" if await service.cancel(user_id, parsed) else "not_found"})
        raise MaxUserAuthError("operation must be qr_start, qr_status, or cancel")
    except (MaxUserAuthError, ValueError) as error:
        raise RuntimeError(str(error)) from None


@mcp.tool()
def max_status(account_id: int | None = None) -> dict[str, object]:
    """Check a MAX account by account_id, or get an overview of all your accounts."""
    return MaxUserAuthService().status(_user_id(), account_id)


@mcp.tool()
def max_list_accounts() -> list[dict[str, object]]:
    """List your MAX account IDs, labels, MAX identities and connection states. Use account_id to select one."""
    return MaxUserAuthService().list_accounts(_user_id())


@mcp.tool()
def max_rename_account(account_id: int, account_label: str) -> dict[str, object]:
    """Rename your MAX account using a unique label of 1–64 characters. Sessions and chat IDs stay unchanged."""
    try:
        return MaxUserAuthService().rename(_user_id(), account_id, account_label)
    except MaxUserAuthError as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
def max_disconnect(account_id: int | None = None) -> dict[str, object]:
    """Revoke the selected local MAX session. With multiple accounts, account_id is required."""
    service = MaxUserAuthService()
    user_id = _user_id()
    before = service.status(user_id, account_id)
    disconnected = service.disconnect(user_id, account_id)
    return {"account_id": before.get("account_id", account_id), "account_label": before.get("account_label"), "status": "disconnected" if disconnected else "not_connected"}


@mcp.tool()
async def max_list_chats(account_id: int | None = None, query: str | None = None) -> list[dict[str, object]]:
    """Search chats of one MAX account. With multiple accounts, provide account_id."""
    return await MaxUserService().list_chats(_user_id(), account_id, query)


@mcp.tool()
async def max_add_allowed_chat(max_chat_id: int, account_id: int | None = None) -> dict[str, object]:
    """Allow a max_chat_id on one MAX account. With multiple accounts, provide account_id. Keep the returned allowed_chat_id."""
    return await MaxUserService().add_allowed_chat(_user_id(), max_chat_id, account_id)


@mcp.tool()
def max_list_allowed_chats(account_id: int | None = None) -> list[dict[str, object]]:
    """List allowed chats across your MAX accounts, including disabled entries, or filter by account_id."""
    return MaxUserService().list_allowed_chats(_user_id(), account_id)


@mcp.tool()
def max_remove_allowed_chat(allowed_chat_id: int, account_id: int | None = None) -> dict[str, object]:
    """Disable an allowed_chat_id. If supplied, account_id must match its owner account."""
    removed = MaxUserService().remove_allowed_chat(_user_id(), allowed_chat_id, account_id)
    return {"allowed_chat_id": allowed_chat_id, "status": "removed" if removed else "not_found"}


@mcp.tool()
def max_send_message(allowed_chat_id: int, text: str, account_id: int | None = None) -> dict[str, object]:
    """Prepare a draft for an allowed MAX chat. Check account_id, recipient and text with the user before confirming. This does not send."""
    return MaxUserService().create_send_request(_user_id(), allowed_chat_id, text, account_id)


@mcp.tool()
async def max_confirm_send(request_id: str, account_id: int | None = None) -> dict[str, object]:
    """Send a pending MAX draft once, only after explicit user approval. The optional account_id must match the draft."""
    try:
        return await MaxUserService().confirm_send(_user_id(), UUID(request_id), account_id)
    except (ValueError, MaxUserServiceError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
def max_cancel_send(request_id: str, account_id: int | None = None) -> dict[str, object]:
    """Cancel a pending MAX draft without sending. The optional account_id must match the draft."""
    try:
        return MaxUserService().cancel_send(_user_id(), UUID(request_id), account_id)
    except (ValueError, MaxUserServiceError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
async def max_get_messages(
    allowed_chat_id: int, limit: int = 20, after_message_id: int | str | None = None,
    account_id: int | None = None, paginated: bool = False, cursor: str | None = None,
    since_ms: int | None = None, until_ms: int | None = None,
) -> list[dict[str, object]] | HistoryPage:
    """Read an allowed MAX chat without advancing monitoring. account_id must match if given.
    For full history use paginated=true, limit=100. Pass next_cursor as cursor for older
    pages until has_more=false. Pages include messages newest first, count, oldest_ms,
    newest_ms, next_cursor and has_more. Optional Unix ms range [since_ms, until_ms) and
    cursor enable paging automatically. Keep large ID strings exact. Calls and attachments
    are in raw.attaches. Legacy mode returns a list. after_message_id only filters recent
    rows and cannot be combined with paging. Only messages available from MAX are returned.
    """
    if isinstance(after_message_id, str):
        try:
            after_message_id = int(after_message_id)
        except ValueError:
            raise RuntimeError("after_message_id must be an integer ID") from None
    try:
        return await MaxUserService().get_messages(
            _user_id(), allowed_chat_id, limit, after_message_id, account_id,
            paginated=paginated, cursor=cursor, since_ms=since_ms, until_ms=until_ms,
        )
    except MaxUserServiceError as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
async def max_get_new_messages(limit: int = 20, account_id: int | None = None) -> list[dict[str, object]]:
    """Read new incoming messages and advance read cursors for all monitored MAX accounts, or only account_id."""
    try:
        return await MaxUserService().get_new_messages(_user_id(), limit, account_id)
    except MaxUserServiceError as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
def max_start_monitoring(allowed_chat_id: int, kind: str = "new_messages", anchor_message_id: int | None = None, account_id: int | None = None) -> dict[str, object]:
    """Monitor an allowed MAX chat for incoming messages. If supplied, account_id must match the chat."""
    try:
        return MaxUserService().start_monitoring(_user_id(), allowed_chat_id, kind, anchor_message_id, account_id)
    except MaxUserServiceError as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
def max_stop_monitoring(allowed_chat_id: int, account_id: int | None = None) -> dict[str, object]:
    """Stop monitoring one allowed MAX chat. If supplied, account_id must match the chat."""
    stopped = MaxUserService().stop_monitoring(_user_id(), allowed_chat_id, account_id)
    return {"allowed_chat_id": allowed_chat_id, "account_id": account_id, "status": "stopped" if stopped else "not_found"}
