"""Compatibility for optional initial snapshots in PyMax Web login responses."""

import logging
from uuid import UUID

from pydantic import ValidationError
from pymax import WebClient
from pymax.protocol import InboundFrame, Opcode
from pymax.types.domain.login import Login2Response, LoginResponse


logger = logging.getLogger(__name__)

_LOGIN = {
    Opcode.LOGIN: (LoginResponse, {"chats", "contacts", "messages"}),
    Opcode.LOGIN2: (Login2Response, {"contactInfos", "contacts"}),
}

# Validation locations can include arbitrary dictionary keys, including chat IDs.
_PUBLIC_FIELDS = {
    "chats", "contacts", "contactInfos", "messages", "profile", "contact", "id",
    "names", "options", "profileOptions", "login2Flags", "config", "updates", "time",
    "token", "lastMessage", "pinnedMessage", "attaches", "participants", "type",
    "link", "reactionInfo", "counters", "reaction", "sender", "text", "elements",
    "status", "message", "attributes", "phone", "photoId", "baseUrl", "hash",
}


def _safe_path(location: tuple) -> str:
    return ".".join(part if part in _PUBLIC_FIELDS else "*" for part in location[:8])


def login_frame(frame: InboundFrame, flow_id: UUID | None = None) -> InboundFrame:
    """Let PyMax validate all authentication fields, even when a cache entry is malformed."""
    spec = _LOGIN.get(frame.opcode)
    if not spec or not frame.payload:
        return frame

    model, snapshots = spec
    try:
        model.model_validate(frame.payload)
        return frame
    except ValidationError as error:
        issues = error.errors(include_input=False, include_context=False, include_url=False)
        locations = [issue["loc"] for issue in issues]
        recoverable = all(loc and loc[0] in snapshots for loc in locations)
        logger.warning(
            "MAX login validation: flow_id=%s opcode=%d model=%s count=%d fields=%s action=%s",
            flow_id, frame.opcode, model.__name__, len(issues),
            ",".join(f"{_safe_path(issue['loc'])}:{issue['type']}" for issue in issues[:5]),
            "filter_snapshot" if recoverable else "reject",
        )
        if not recoverable:
            # Preserve the frame opcode for MaxUserAuthService._log_failure.
            error.opcode = frame.opcode
            raise

    # These are PyMax's optional startup caches. LifeLog fetches chats and
    # history separately. Never modify the provider's raw frame or retry LOGIN.
    payload = frame.payload.copy()
    for field in {loc[0] for loc in locations}:
        invalid = [loc for loc in locations if loc[0] == field]
        values = payload[field]
        if isinstance(values, list) and all(len(loc) > 1 and isinstance(loc[1], int) for loc in invalid):
            indexes = {loc[1] for loc in invalid}
            payload[field] = [value for i, value in enumerate(values) if i not in indexes]
        elif field == "messages" and isinstance(values, dict) and all(len(loc) > 1 for loc in invalid):
            keys = {loc[1] for loc in invalid}
            payload[field] = {key: value for key, value in values.items() if key not in keys}
        else:
            del payload[field]
    # The normal PyMax require_payload_model call validates the edited payload again.
    return frame.model_copy(update={"payload": payload})


class MaxWebClient(WebClient):
    """Attach the login adapter to this client only, leaving the installed SDK intact."""

    def _build_app(self):
        app = super()._build_app()
        invoke = app.invoke
        provider = getattr(app.auth_flow, "qr_provider", None)
        flow_id = getattr(provider, "flow_id", None)

        async def invoke_with_login_check(opcode, *args, **kwargs):
            frame = await invoke(opcode, *args, **kwargs)
            if opcode in _LOGIN and frame.opcode == opcode:
                return login_frame(frame, flow_id)
            return frame

        app.invoke = invoke_with_login_check
        return app
