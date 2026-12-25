"""Saved settings messages use the existing chat path without frontend changes."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from music_assistant_models.errors import MusicAssistantError

from qqmusic_musicbuddy.client import MusicBuddyError, Program, Song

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


async def test_native_multiline_entry_has_no_action_or_frontend_dependency(settings):
    entry = next(e for e in await settings.provider.get_config_entries() if e.key == "chat_message")
    assert entry.format == "multiline" and entry.action is None
    assert not entry.immediate_apply


async def test_save_sends_once_with_console_disabled_clears_and_continues_session(settings):
    settings.provider.config.values["web_console"].value = False
    await save(settings, chat_message=" Hello ")
    settings.buddy.chat.assert_awaited_once()
    assert not settings.buddy.chat.await_args.args[0]
    assert settings.buddy.chat.await_args.args[1] == "Hello"
    assert settings.provider.config.get_value("chat_message") == ""
    settings.provider.mass.config.set_raw_provider_config_value.assert_called_once_with(
        settings.provider.instance_id, "chat_message", ""
    )
    await save(settings, weather_city="深圳")
    assert settings.buddy.chat.await_count == 1
    await save(settings, chat_message="Second")
    assert settings.buddy.chat.await_args.args[:2] == ("session", "Second")


@pytest.mark.parametrize("text", ["", "   "])
async def test_blank_settings_never_chat(settings, text):
    await save(settings, chat_message=text)
    settings.buddy.chat.assert_not_awaited()


@pytest.mark.parametrize("failure", ["off", "no_account", "qq_error", "too_long"])
async def test_failed_save_can_be_retried_with_the_same_form_draft(settings, failure):
    text = "Hello"
    if failure == "off":
        settings.provider._stations["speaker"]["enabled"] = False
    elif failure == "no_account":
        settings.provider._accounts = lambda _user: []
    elif failure == "qq_error":
        settings.buddy.chat.side_effect = MusicBuddyError("QQ unavailable")
    else:
        text = "x" * 1001
    with pytest.raises(MusicAssistantError):
        await save(settings, chat_message=text)
    # Consuming the command keeps the same draft a changed value on the next Save.
    assert settings.provider.config.get_value("chat_message") == ""
    if failure == "off":
        settings.provider._stations["speaker"]["enabled"] = True
    elif failure == "no_account":
        settings.provider._accounts = lambda _user: [settings.account]
    elif failure == "qq_error":
        settings.buddy.chat.side_effect = None
    else:
        return
    await save(settings, chat_message=text)
    assert settings.buddy.chat.await_args.args[1] == text


async def test_saved_recommendations_use_the_same_queue_handoff(settings):
    settings.provider._sync = AsyncMock()
    settings.buddy.chat.return_value = Program("session", (Song(42, "Synthetic"),), "Recommended")
    await save(settings, chat_message="Recommend")
    settings.provider._sync.assert_awaited_once()
    assert settings.provider._sync.await_args.args[0].queue_id == "speaker"
    assert settings.provider.config.get_value("chat_message") == ""


async def test_switch_and_message_can_be_saved_together(settings):
    await save(settings, musicbuddy_enabled=False)
    await save(settings, musicbuddy_enabled=True, chat_message="Hello")
    settings.buddy.chat.assert_awaited_once()


async def test_startup_does_not_replay_previously_saved_text(settings):
    settings.provider.config.values["chat_message"].value = "Never replay"
    await settings.provider.handle_async_init()
    settings.buddy.chat.assert_not_awaited()
