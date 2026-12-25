"""Boot an isolated MA server with the dev folder, without credentials or a player."""

import asyncio
import importlib
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp.test_utils import make_mocked_request
from music_assistant_models.auth import User, UserRole
from music_assistant_models.enums import ContentType, ProviderTier
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.player_queue import PlayerQueue


@pytest.mark.skipif(os.getenv("MA_TEST_BOOT") != "1", reason="Runs in the MA image job")
@pytest.mark.asyncio
async def test_community_provider_boot(tmp_path):
    testing = importlib.import_module("music_assistant.testing")
    root = Path(__file__).resolve().parents[2]
    async with testing.full_mass_context(tmp_path, dev_providers_paths=(root,)) as mass:
        manifest = mass.get_provider_manifest("qqmusic_musicbuddy")
        assert manifest.tier == ProviderTier.COMMUNITY
        assert manifest.depends_on == "qqmusic"
        assert manifest.page and manifest.page.scope.value == "queues.control"
        helper = importlib.import_module("music_assistant.helpers.util")
        plugin = await helper.load_provider_module(manifest)
        assert plugin.setup
        from music_assistant_models.config_entries import ProviderConfig

        config = ProviderConfig.parse(
            [],
            {
                "type": "plugin",
                "domain": manifest.domain,
                "instance_id": "musicbuddy-smoke",
                "values": {},
            },
        )
        buddy = await plugin.setup(mass, manifest, config)
        assert isinstance(
            buddy, importlib.import_module("music_assistant.models.plugin").PluginProvider
        )
        assert buddy.to_dict()["web_console"] is True
        entries = await buddy.get_config_entries()
        assert {o.key for o in entries} >= {
            "musicbuddy_enabled",
            "web_console",
            "timbre",
            "voice_enabled",
            "weather_city",
            "chat_message",
        }
        await buddy.handle_async_init()
        weather_config = ProviderConfig.parse(
            entries,
            {
                "type": "plugin",
                "domain": manifest.domain,
                "instance_id": "musicbuddy-smoke",
                "values": {"weather_city": "深圳"},
            },
        )
        await buddy.update_config(weather_config, {"values/weather_city"})
        assert buddy._weather_city() == "深圳"
        # Exercise MA's real settings persistence, including clearing a submitted field.
        from unittest.mock import AsyncMock

        auth_module = importlib.import_module(
            "music_assistant.controllers.webserver.helpers.auth_middleware"
        )
        settings_user = User(user_id="settings-test", username="settings", role=UserRole.ADMIN)
        message_config = ProviderConfig.parse(
            entries,
            {
                "type": "plugin",
                "domain": manifest.domain,
                "instance_id": buddy.instance_id,
                "values": {"chat_message": "Synthetic settings message"},
            },
        )
        mass.config.set(f"providers/{buddy.instance_id}", message_config.to_raw())
        with (
            auth_module.user_auth_context(settings_user),
            patch.object(
                buddy, "_accounts", return_value=[type("Source", (), {"instance_id": "qq-test"})()]
            ),
            patch.object(
                buddy, "_chat", new=AsyncMock(return_value={"reply": "Synthetic response"})
            ) as chat,
        ):
            await buddy.update_config(message_config, {"values/chat_message"})
            chat.assert_awaited_once()
            assert buddy.config.get_value("chat_message") == ""
            assert (
                mass.config.get_raw_provider_config_value(buddy.instance_id, "chat_message") == ""
            )
            # Exercise the real save controller too: MA must not treat the retry
            # of an identical failed message as an unchanged settings save.
            from music_assistant_models.errors import MusicAssistantError

            original_get_provider = mass.get_provider

            def get_provider(instance_id, *args, **kwargs):
                if instance_id == buddy.instance_id:
                    return buddy
                return original_get_provider(instance_id, *args, **kwargs)

            with (
                patch.object(mass, "get_provider", side_effect=get_provider),
                patch.object(buddy, "available", True),
            ):
                chat.reset_mock()
                chat.side_effect = [MusicAssistantError("Synthetic failure"), {"reply": "Retried"}]
                with pytest.raises(MusicAssistantError, match="Synthetic failure"):
                    await mass.config.save_provider_config(
                        buddy.domain, {"chat_message": "Retry same text"}, buddy.instance_id
                    )
                assert (
                    mass.config.get_raw_provider_config_value(buddy.instance_id, "chat_message")
                    == ""
                )
                saved = await mass.config.save_provider_config(
                    buddy.domain, {"chat_message": "Retry same text"}, buddy.instance_id
                )
                assert chat.await_count == 2
                assert saved.get_value("chat_message") == ""
        try:
            await buddy.loaded_in_mass()
            helper_response = await buddy._location_page(
                make_mocked_request("GET", "/musicbuddy/location/")
            )
            assert helper_response.status == 200
            assert helper_response.headers["Permissions-Policy"] == "geolocation=(self)"
            assert "sandbox" not in helper_response.headers["Content-Security-Policy"]
            assert "frame-ancestors 'none'" in helper_response.headers["Content-Security-Policy"]
            # Matching operates on MA's real media models without mutating their mappings.
            from music_assistant_models.media_items import ProviderMapping, Track

            from qqmusic_musicbuddy.matching import TrackIdentity, choose_match

            external_track = Track.from_dict(
                {
                    "item_id": "external-id",
                    "provider": "spotify-test",
                    "provider_mappings": [],
                    "name": "Synthetic Song",
                    "duration": 180,
                    "artists": [
                        {
                            "item_id": "artist",
                            "provider": "spotify-test",
                            "name": "Example Artist",
                            "media_type": "artist",
                        }
                    ],
                }
            )
            qq_track = Track.from_dict(
                {
                    "item_id": "qq-mid",
                    "provider": "qq-test",
                    "provider_mappings": [],
                    "name": "Synthetic Song",
                    "duration": 180,
                    "artists": [
                        {
                            "item_id": "qq-artist",
                            "provider": "qq-test",
                            "name": "Example Artist",
                            "media_type": "artist",
                        }
                    ],
                }
            )
            qq_track.provider_mappings.add(
                ProviderMapping(
                    item_id="qq-mid",
                    provider_domain="qqmusic",
                    provider_instance="qq-test",
                    available=True,
                )
            )
            assert (
                choose_match(TrackIdentity.read(external_track), [qq_track], "qq-test") == "qq-mid"
            )
            assert not external_track.provider_mappings
            # Real users reach both endpoints after startup, when at least one queue exists.
            auth = importlib.import_module(
                "music_assistant.controllers.webserver.helpers.auth_middleware"
            )
            user = User(user_id="test", username="listener", role=UserRole.ADMIN)
            queue = PlayerQueue(
                queue_id="speaker", active=True, display_name="Speaker", available=True, items=0
            )
            with (
                auth.user_auth_context(user),
                patch.object(type(mass.player_queues), "all_queues", return_value=(queue,)),
            ):
                assert buddy._active_queue() is queue
                entries = await buddy.get_config_entries()
                assert any(o.key == "musicbuddy_enabled" for o in entries)
                response = await buddy.handle_page_request(
                    make_mocked_request("GET", "/state"), "state"
                )
                assert response.status == 200
                assert json.loads(response.body)["queue"]["tracks"] == []
                # Exercise the real MA flow producer and its FFmpeg conversion with silence.
                # It reaches the same PCM tap used by an HA media_player HTTP flow.
                import numpy as np

                from qqmusic_musicbuddy.stream_mix import _pack, _samples

                fmt = AudioFormat(
                    content_type=ContentType.PCM_S16LE,
                    sample_rate=48000,
                    bit_depth=16,
                    channels=2,
                )
                music = _pack(np.full(4800 * 2, 0.4), fmt)

                async def source(**kwargs):
                    for _ in range(12):
                        yield music

                with patch.object(mass.streams.audio, "get_queue_flow_stream", side_effect=source):
                    stream = mass.streams._flow_audio_input(queue, None, fmt, False, "test")
                    assert await anext(stream) == music
                    # 0.1 s of silent existing PCM still exercises resampling and ducking.
                    speaking = asyncio.create_task(
                        buddy._mixer.play("speaker", "song", bytes(4800))
                    )
                    async with asyncio.timeout(10):
                        while not buddy._mixer.pending:
                            await asyncio.sleep(0.01)
                    output = await anext(stream)
                    assert len(output) == len(music)
                    values = _samples(output, fmt)
                    assert values[-1] == pytest.approx(0.1, abs=0.0001)
                    # Resume after the mixed chunk was delivered, then let the speech finish.
                    await anext(stream)
                    await speaking
                    assert not buddy._mixer.pending
                    await stream.aclose()
                    assert not buddy._mixer.active

                # A manual skip starts a new flow session before the old HTTP
                # consumer has finished closing. Only the new one gets speech.
                from types import SimpleNamespace

                flow = SimpleNamespace(session_id="old-flow")

                async def slow_source(**kwargs):
                    for _ in range(500):
                        await asyncio.sleep(0.01)
                        yield music

                with (
                    patch.object(
                        mass.streams.audio, "get_queue_flow_stream", side_effect=slow_source
                    ),
                    patch.object(mass.player_queues, "queue_data_or_none", return_value=flow),
                ):
                    old_stream = mass.streams._flow_audio_input(queue, None, fmt, False, "old-flow")
                    await anext(old_stream)
                    flow.session_id = "latest-flow"
                    assert not await buddy._mixer.wait_active("speaker", 0.01, "latest-song")
                    speaking = asyncio.create_task(
                        buddy._mixer.play("speaker", "latest-song", bytes(4800))
                    )
                    latest_stream = mass.streams._flow_audio_input(
                        queue, None, fmt, False, "latest-flow"
                    )
                    try:
                        async with asyncio.timeout(10):
                            while not buddy._mixer.pending:
                                await asyncio.sleep(0.01)
                            assert await anext(old_stream) == music
                            await old_stream.aclose()
                            await asyncio.sleep(0)
                            assert not speaking.done()
                            while True:
                                output = await anext(latest_stream)
                                if output != music:
                                    break
                            assert _samples(output, fmt)[-1] == pytest.approx(0.1, abs=0.0001)
                            await anext(latest_stream)
                            await speaking
                    finally:
                        speaking.cancel()
                        await asyncio.gather(speaking, return_exceptions=True)
                        await old_stream.aclose()
                        await latest_stream.aclose()

        finally:
            await buddy.unload()
