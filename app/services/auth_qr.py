"""Ephemeral authorization QR payloads. Nothing here opens a file or a URL."""

from datetime import datetime, timezone
from io import BytesIO
from math import ceil
from uuid import UUID

import qrcode


def as_utc(value: datetime) -> datetime:
    # SQLite drops the UTC offset on round trips.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def qr_payload(
    flow_id: UUID, status: str, url: str | None, expires_at: datetime, deadline: datetime,
) -> dict[str, object]:
    expiry = min(as_utc(expires_at), as_utc(deadline))
    remaining = max(0, ceil((expiry - datetime.now(timezone.utc)).total_seconds()))
    if not url or not remaining:
        # A provider may be refreshing a token or finishing a confirmed login.
        return {"flow_id": str(flow_id), "status": "pending", "expires_in_seconds": 0}
    return {
        "flow_id": str(flow_id), "status": status, "qr_url": url,
        "expires_at": expiry.isoformat(), "expires_in_seconds": remaining,
    }


def render_qr_png(url: str) -> bytes:
    """Encode the provider's original string, without parsing or re-encoding its token."""
    from qrcode.image.pil import PilImage

    code = qrcode.QRCode(box_size=8, border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(url.encode("utf-8"), optimize=0)
    output = BytesIO()
    code.make_image(image_factory=PilImage).save(output, format="PNG")
    return output.getvalue()
