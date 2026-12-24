"""One-use bearer grants in the single LifeLog MCP process. No spool or public files."""

from base64 import b64encode
from hashlib import sha256
import secrets
from threading import Lock, Timer
from time import monotonic
from urllib.parse import quote, urljoin

import anyio
from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from app.config.settings import get_settings
from app.core.mcp import mcp
from app.db.database import SessionLocal
from app.db.models.mail import MailAccount
from app.db.models.user import User
from app.mail.security import MailError

TTL = 300
CHUNK = 18000
PATH = "/mail/download"
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
_grants = {}
_lock = Lock()


def take(key):
    with _lock:
        return _grants.pop(key, None)


def transfer(account, info, data, offset):
    result = {**info, "sha256": sha256(data).hexdigest()}
    if offset is not None:
        if offset < 0 or offset > len(data):
            raise MailError("invalid_offset")
        end = min(offset + CHUNK, len(data))
        return dict(result, offset=offset, base64=b64encode(data[offset:end]).decode(),
                    next_offset=end if end < len(data) else None)
    root = str(get_settings().mcp_resource_url)
    if not root.startswith("https://"):
        raise MailError("https_required_use_offset")
    key = secrets.token_urlsafe(32)
    with _lock:
        if len(_grants) >= 48 or sum(len(g[-1]) for g in _grants.values()) + len(data) > 48 * 1024**2:
            raise MailError("download_busy_use_offset")
        _grants[key] = (monotonic() + TTL, account.user_id, account.id, account.connected_at,
                        info["filename"], data)
    timer = Timer(TTL, take, (key,))
    timer.daemon = True
    timer.start()
    return dict(result, download_url=urljoin(root, PATH) + "#" + key, expires_in_seconds=TTL, single_use=True)


def redeem(key):
    grant = take(key)
    if grant:
        expires, user_id, account_id, connected_at, name, data = grant
        with SessionLocal() as db:
            if monotonic() < expires and db.scalar(
                select(MailAccount.id).join(User).where(
                    User.id == user_id, User.is_active.is_(True), MailAccount.id == account_id,
                    MailAccount.secret.is_not(None), MailAccount.connected_at == connected_at,
                )
            ):
                return Response(data, media_type="application/octet-stream", headers={
                    **HEADERS, "Content-Security-Policy": "sandbox",
                    "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
                })
    return Response(status_code=410, headers=HEADERS)


@mcp.custom_route(PATH, methods=["GET", "POST"], include_in_schema=False)
async def download(request: Request):
    # Credentials never appear in request paths, access logs or Referer.
    if request.method == "POST":
        if request.headers.get("content-length") != "49":
            return Response(status_code=400)
        body = await request.body()
        if not body.startswith(b"grant=") or not body.isascii():
            return Response(status_code=400)
        return await anyio.to_thread.run_sync(redeem, body[6:].decode())
    nonce = secrets.token_urlsafe(16)
    return HTMLResponse(f"""<!doctype html><meta charset=utf-8><title>LifeLog Mail</title>
    <form method="post" action="{PATH}"><input type="hidden" name="grant">
    <button disabled>Скачать файл LifeLog (одноразовая ссылка)</button></form>
    <script nonce="{nonce}">
    const key = location.hash.slice(1);
    history.replaceState(null, '', location.pathname);
    if (/^[A-Za-z0-9_-]{{43}}$/.test(key)) {{
        document.querySelector('input').value = key;
        document.querySelector('button').disabled = false;
    }}
    </script>""", headers={**HEADERS, "Content-Security-Policy":
        f"default-src 'none'; script-src 'nonce-{nonce}'; form-action 'self'; frame-ancestors 'none'"})
