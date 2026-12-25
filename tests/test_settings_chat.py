"""Messages submitted through standard MA settings use the existing chat path."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from music_assistant_models.errors import MusicAssistantError

from qqmusic_musicbuddy.client import MusicBuddyError, Program

from .harness import make_rig


@pytest.fixture
async def settings(monkeypatch):
    rig = make_rig(monkeypatch)
    await rig.provider.handle_async_init()
    entries = await rig.provider.get_config_entries()
    rig.provider.config = rig.module.ProviderConfig.parse(
        entries,
        {
            "type": "plugin",
            "domain": rig.provider.domain,
            "instance_id": rig.provider.instance_id,
            "values": {},
        },
    )
    rig.provider.mass.config.set_raw_provider_config_value = Mock()
    rig.provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    rig.buddy = SimpleNamespace(chat=AsyncMock(return_value=Program("session", (), "Hello")))
    monkeypatch.setattr(rig.module, "build_client", lambda _: rig.buddy)
    return rig


async def save(rig, **values):
    config = rig.provider.config
    await rig.provider.update_config(config, config.update(values))


async def send(rig, message):
    return await rig.provider.handle_config_action(
        "musicbuddy_send:" + json.dumps({"message": message})
    )


async def test_settings_sends_once_with_console_disabled_and_clears_text(settings):
    settings.provider.config.values["web_console"].value = False
    await send(settings, " Hello ")
    settings.buddy.chat.assert_awaited_once()
    assert not settings.buddy.chat.await_args.args[0]
    assert settings.buddy.chat.await_args.args[1] == "Hello"
    assert settings.provider.config.get_value("chat_message") == ""
    settings.provider.mass.config.set_raw_provider_config_value.assert_called_once_with(
        settings.provider.instance_id, "chat_message", ""
    )
    await save(settings, weather_city="深圳")
    assert settings.buddy.chat.await_count == 1
    await save(settings, chat_message="Draft is not sent")
    assert settings.buddy.chat.await_count == 1
    await send(settings, "Second")
    assert settings.buddy.chat.await_args.args[:2] == ("session", "Second")


@pytest.mark.parametrize("text", ["", "   "])
async def test_blank_settings_never_chat(settings, text):
    await save(settings, chat_message=text)
    settings.buddy.chat.assert_not_awaited()


@pytest.mark.parametrize("failure", ["off", "no_account", "qq_error", "too_long"])
async def test_settings_retains_text_on_failure_without_silent_send(settings, failure):
    text = "Hello"
    if failure == "off":
        settings.provider._stations["speaker"]["enabled"] = False
    elif failure == "no_account":
        settings.provider._accounts = lambda _user: []
    elif failure == "qq_error":
        settings.buddy.chat.side_effect = MusicBuddyError("QQ unavailable")
    else:
        text = "x" * 1001
    await save(settings, chat_message=text)
    with pytest.raises(MusicAssistantError):
        await send(settings, text)
    assert settings.provider.config.get_value("chat_message") == text
    settings.provider.mass.config.set_raw_provider_config_value.assert_not_called()


async def test_settings_recommendations_use_the_same_queue_handoff(settings, monkeypatch):
    sync = AsyncMock()
    settings.provider._sync = sync
    from qqmusic_musicbuddy.client import Song

    settings.buddy.chat.return_value = Program("session", (Song(42, "Synthetic"),), "Recommended")
    await send(settings, "Recommend")
    sync.assert_awaited_once()
    assert sync.await_args.args[0].queue_id == "speaker"
    assert settings.provider.config.get_value("chat_message") == ""


async def test_startup_does_not_replay_previously_saved_text(settings):
    settings.provider.config.values["chat_message"].value = "Never replay"
    await settings.provider.handle_async_init()
    settings.buddy.chat.assert_not_awaited()


@pytest.mark.parametrize("payload", ["bad json", "[]", "{}", '{"message":false}', '{"message":""}'])
async def test_send_rejects_invalid_payloads(settings, payload):
    with pytest.raises(MusicAssistantError):
        await settings.provider.handle_config_action("musicbuddy_send:" + payload)
    settings.buddy.chat.assert_not_awaited()


async def test_stored_draft_requires_explicit_action_and_success_returns_empty_field(settings):
    await save(settings, chat_message="Stored draft")
    settings.buddy.chat.assert_not_awaited()
    response = await settings.provider.handle_config_action("musicbuddy_send")
    assert len(response) == 1 and response[0].key == "chat_message"
    assert response[0].value == response[0].default_value == ""
    assert settings.buddy.chat.await_args.args[1] == "Stored draft"
