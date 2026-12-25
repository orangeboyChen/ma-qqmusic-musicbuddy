"""Native scene selection persists without generating extra chat turns."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qqmusic_musicbuddy.client import Program

from .harness import make_rig


@pytest.fixture
async def rig(monkeypatch):
    rig = make_rig(monkeypatch)
    await rig.provider.handle_async_init()
    return rig


async def choose(rig, scene):
    request = SimpleNamespace(
        method="POST",
        content_type="application/json",
        content_length=64,
        json=AsyncMock(return_value={"scene": scene}),
    )
    return await rig.provider.handle_page_request(request, "scene")


async def test_scene_round_trip_and_reload_do_not_chat(rig):
    assert rig.provider._page_state(rig.user)["scene"] == "default"
    response = await choose(rig, "work")
    assert response.status == 200 and json.loads(response.text) == {"scene": "work"}
    await rig.provider.handle_async_init()
    assert rig.provider._page_state(rig.user)["scene"] == "work"
    rig.account._qq_client.execute.assert_not_awaited()
    assert (await choose(rig, "default")).status == 200
    assert rig.provider._page_state(rig.user)["scene"] == "default"


@pytest.mark.parametrize("scene", ["unknown", "", None, [], 42])
async def test_invalid_scene_cannot_overwrite_saved_choice(rig, scene):
    await choose(rig, "relax")
    assert (await choose(rig, scene)).status == 400
    assert rig.provider._page_state(rig.user)["scene"] == "relax"


async def test_settings_chat_uses_saved_scene_and_page_can_override_it(rig, monkeypatch):
    rig.provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    await choose(rig, "work")
    buddy = SimpleNamespace(chat=AsyncMock(return_value=Program("session", (), "Reply")))
    monkeypatch.setattr(rig.module, "build_client", lambda _: buddy)
    conversation = rig.module.Conversation()
    await rig.provider._chat(rig.user, conversation, {"account_id": "qq-test", "message": "Hello"})
    assert buddy.chat.await_args.kwargs["scene"] == "work"
    assert rig.provider._stations["speaker"]["scene"] == "work"
    await rig.provider._chat(
        rig.user, conversation, {"account_id": "qq-test", "message": "Hello", "scene": "relax"}
    )
    assert buddy.chat.await_args.kwargs["scene"] == "relax"
