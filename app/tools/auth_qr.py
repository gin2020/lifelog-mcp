"""MCP presentation shared by MAX and Telegram authorization."""

from base64 import b64encode
import json
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from mcp.types import CallToolResult, ImageContent, TextContent

from app.core.dependencies import get_request_user_id
from app.core.mcp import mcp
from app.db.database import SessionLocal
from app.services.auth_qr import render_qr_png
from app.services.max_user_auth import MaxUserAuthService
from app.services.telegram_user_auth import TelegramUserAuthService


AuthResult = Annotated[CallToolResult, dict[str, object]]


def auth_result(payload: dict[str, object], *, widget: bool = False) -> CallToolResult:
    # Retain qr_url for structured clients. Never echo a login link in prose.
    summary = {key: value for key, value in payload.items() if key != "qr_url"}
    result = CallToolResult(
        content=[TextContent(type="text", text=json.dumps(summary, ensure_ascii=False))],
        structuredContent=summary if widget else payload,
    )
    url = payload.get("qr_url")
    if isinstance(url, str) and url and payload.get("status") in {"qr_code_required", "pending"}:
        try:
            png = render_qr_png(url)
        except Exception:
            # Keep flow_id usable for a retry, even if the image backend is unavailable.
            result.structuredContent = {**result.structuredContent, "image_error": "qr_render_failed"}
            result.content[0].text = json.dumps({**summary, "image_error": "qr_render_failed"}, ensure_ascii=False)
            return result
        encoded = b64encode(png).decode("ascii")
        if widget:
            result.meta = {"qrPng": encoded}
        else:
            result.content.append(ImageContent(type="image", mimeType="image/png", data=encoded))
    return result


QR_UI = "ui://lifelog/auth-qr-v1.html"


@mcp.tool(meta={"ui": {"resourceUri": QR_UI}, "openai/outputTemplate": QR_UI})
async def auth_qr_preview(provider: Literal["max", "telegram"], flow_id: UUID) -> AuthResult:
    """Show an existing login QR in a private card if the client did not display the PNG.
    Use the original provider and flow_id. Never start another login to refresh this card.
    """
    with SessionLocal() as db:
        user_id = get_request_user_id(db)
    service = MaxUserAuthService() if provider == "max" else TelegramUserAuthService()
    payload = await service.qr_status(user_id, flow_id)
    return auth_result({**payload, "provider": provider}, widget=True)


@mcp.resource(
    QR_UI, name="auth-qr", description="Private view for an existing MAX or Telegram QR flow.",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": True, "csp": {"connectDomains": [], "resourceDomains": []}}},
)
def auth_qr_resource() -> str:
    return (Path(__file__).resolve().parents[1] / "ui" / "auth_qr.html").read_text(encoding="utf-8")
