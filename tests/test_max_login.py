"""Exercise the actual PyMax login parser with synthetic, offline frames."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from pymax.api.response import require_payload_model
from pymax.protocol import InboundFrame, Opcode
from pymax.types.domain.login import Login2Response, LoginResponse
from pymax.types.domain.sync import SyncState

from app.services.max_login import login_frame
from app.services.max_user_api import MaxUserApi
from tests.test_max_user_auth import settings


@pytest.mark.parametrize("opcode,model,field", [
    (Opcode.LOGIN, LoginResponse, "contacts"),
    (Opcode.LOGIN2, Login2Response, "contactInfos"),
])
def test_bad_cache_item_does_not_prevent_login(opcode, model, field, caplog):
    payload = {"profile": {"contact": {"id": 123}}, field: [{"id": 12}, {"id": "secret-value"}]}
    frame = InboundFrame(opcode=opcode, payload=payload)
    result = require_payload_model(login_frame(frame), model)
    assert result.profile.contact.id == 123
    assert [contact.id for contact in result.contacts] == [12]
    assert len(frame.payload[field]) == 2
    assert f"opcode={int(opcode)}" in caplog.text
    assert f"{field}.*.id:int_parsing" in caplog.text
    assert "secret-value" not in caplog.text


def test_bad_initial_messages_and_null_chats_do_not_affect_session_or_leak_data(caplog):
    frame = InboundFrame(opcode=Opcode.LOGIN, payload={
        "profile": {"contact": {"id": 123}}, "chats": None,
        "messages": {"123456789": [{"text": "secret-content"}], "100": []},
        "token": "secret-session",
    })
    result = require_payload_model(login_frame(frame), LoginResponse)
    assert result.chats == [] and result.messages == {100: []}
    assert result.token == "secret-session"
    assert "123456789" not in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("critical", [
    {"profile": {"contact": {"id": "not-an-id"}}}, {"token": {}}, {"login2Flags": []},
])
def test_authentication_errors_are_never_suppressed(critical, caplog):
    flow_id = uuid4()
    with pytest.raises(ValidationError) as failure:
        login_frame(InboundFrame(opcode=Opcode.LOGIN, payload={"chats": None, **critical}), flow_id)
    assert failure.value.opcode == Opcode.LOGIN
    assert str(flow_id) in caplog.text
    assert "action=reject" in caplog.text
    assert "not-an-id" not in caplog.text


def test_non_login_frames_and_valid_login_are_unchanged():
    for opcode in (Opcode.LOGIN, Opcode.LOGIN2, Opcode.LOGIN_BY_QR):
        frame = InboundFrame(opcode=opcode, payload={"profile": {"contact": {"id": 42}}})
        assert login_frame(frame) is frame


def test_real_web_client_uses_adapter_only_for_login(monkeypatch):
    async def scenario():
        handle = MaxUserApi(settings()).create_client()
        try:
            mock = AsyncMock(return_value=InboundFrame(opcode=Opcode.LOGIN, payload={
                "chats": None, "profile": {"contact": {"id": 123}},
            }))
            monkeypatch.setattr("pymax.app.App.invoke", mock)
            await handle.client._ensure_runtime()
            app = handle.client._app
            app.session = SimpleNamespace(token="dummy", sync=SyncState())
            app.api.auth._update_session = AsyncMock()
            result = await app.api.auth.web_login()
            assert result.profile.contact.id == 123
            mock.assert_awaited_once()
            app.api.auth._update_session.assert_awaited_once()
        finally:
            await handle.close()

    asyncio.run(scenario())


def test_bad_chat_does_not_remove_other_chats_or_mutate_raw_frame():
    good = {"id": 13, "type": "DIALOG", "owner": 42, "status": "ACTIVE"}
    frame = InboundFrame(opcode=Opcode.LOGIN, payload={
        "profile": {"contact": {"id": 42}}, "chats": [good, {"id": 99}],
    })
    parsed = require_payload_model(login_frame(frame), LoginResponse)
    assert [chat.id for chat in parsed.chats] == [13]
    assert len(frame.payload["chats"]) == 2
