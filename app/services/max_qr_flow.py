"""Keep PyMax's login implementation while capturing the provider's QR deadline."""

from datetime import datetime, timezone

from pymax import QrAuthFlow as PyMaxQrAuthFlow


class QrAuthFlow(PyMaxQrAuthFlow):
    async def _poll_qr(self, app, qr_info) -> bool:
        # PyMax calls show_qr immediately before _poll_qr. It uses epoch milliseconds.
        self.qr_provider.expires_at = datetime.fromtimestamp(qr_info.expires_at / 1000, tz=timezone.utc)
        self.qr_provider.stage = "poll_qr"
        confirmed = await super()._poll_qr(app, qr_info)
        if confirmed:
            self.qr_provider.stage = "confirm_qr"
            self.qr_provider.url = None
        return confirmed

    async def authenticate(self, app):
        self.qr_provider.stage = "request_qr"
        result = await super().authenticate(app)
        if result.token:
            self.qr_provider.stage = "login"
        return result
