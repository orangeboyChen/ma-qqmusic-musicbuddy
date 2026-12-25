"""Minimal MA host and QQ transport for offline tests."""

import contextlib
import importlib
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from music_assistant_models.config_entries import ProviderConfig
from music_assistant_models.enums import MediaType, PlaybackState
from music_assistant_models.provider import ProviderManifest


class PluginBase:
    def __init__(self, mass, manifest, config, supported_features):
        self.logger = logging.getLogger("musicbuddy.test")
        self.mass = mass
        self.domain = manifest.domain
        self.config = config
        self.instance_id = "musicbuddy-test"

    async def update_config(self, config, changed_keys):
        self.config = config

    def to_dict(self):
        return {"domain": self.domain}

    async def unload(self, is_removed=False):
        self.removed = is_removed

    def _update_config_value(self, key, value):
        self.mass.config.set_raw_provider_config_value(self.instance_id, key, value)


class QQSource:
    instance_id = "qq-test"
    name = "QQ Music"
    available = True

    def __init__(self):
        self._qq_client = SimpleNamespace(execute=AsyncMock(return_value={"ok": True}))
        self.get_track = AsyncMock(
            side_effect=lambda song_id: SimpleNamespace(
                item_id=song_id, name=f"Song {song_id}", available=True
            )
        )

    async def _run_with_session(self, request):
        return await request


def make_rig(monkeypatch):
    user = SimpleNamespace(user_id="alice")
    for name in (
        "music_assistant",
        "music_assistant.controllers",
        "music_assistant.controllers.webserver",
        "music_assistant.controllers.webserver.helpers",
        "music_assistant.controllers.webserver.helpers.auth_middleware",
        "music_assistant.models",
        "music_assistant.models.plugin",
        "music_assistant.providers",
        "music_assistant.providers.qqmusic",
    ):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["music_assistant.models.plugin"].PluginProvider = PluginBase
    sys.modules["music_assistant.providers.qqmusic"].QQMusicProvider = QQSource
    sys.modules[
        "music_assistant.controllers.webserver.helpers.auth_middleware"
    ].get_current_user = lambda: user
    sys.modules["music_assistant.controllers.webserver.helpers.auth_middleware"].has_scope = (
        lambda _, scope: scope.value == "queues.control"
    )
    middleware = sys.modules["music_assistant.controllers.webserver.helpers.auth_middleware"]
    middleware.has_player_access = lambda *_: True
    middleware.user_auth_context = lambda user: contextlib.nullcontext()
    monkeypatch.delitem(sys.modules, "qqmusic_musicbuddy.provider", raising=False)
    provider_module = importlib.import_module("qqmusic_musicbuddy.provider")
    account = QQSource()
    items = [
        SimpleNamespace(
            queue_id="speaker",
            userid="alice",
            media_type=MediaType.TRACK,
            queue_item_id="fixture-a",
            name="测试曲目 A",
            media_item=SimpleNamespace(
                provider_mappings=[
                    SimpleNamespace(
                        provider_domain="filesystem_local",
                        provider_instance="local",
                        item_id="fixture",
                        available=True,
                    )
                ]
            ),
            image=SimpleNamespace(provider="fixture", path="cover.png"),
            duration=165,
        ),
        SimpleNamespace(
            queue_id="speaker",
            userid="alice",
            media_type=MediaType.TRACK,
            queue_item_id="fixture-b",
            name="测试曲目 B",
            media_item=SimpleNamespace(
                provider_mappings=[
                    SimpleNamespace(
                        provider_domain="filesystem_local",
                        provider_instance="local",
                        item_id="fixture",
                        available=True,
                    )
                ],
            ),
            image=SimpleNamespace(provider="fixture", path="next-cover.png"),
            duration=230,
        ),
    ]
    player = SimpleNamespace(
        queue_id="speaker",
        display_name="Living room",
        available=True,
        active=True,
        items=len(items),
        current_index=0,
        current_item=items[0],
        corrected_elapsed_time=20,
        state=PlaybackState.PAUSED,
        autoplay_enabled=False,
        is_dynamic=False,
    )

    async def play_index(_queue_id, item_id, seek_position=0):
        player.current_index = next(
            index for index, item in enumerate(items) if item.queue_item_id == item_id
        )
        player.current_item = items[player.current_index]
        player.corrected_elapsed_time = seek_position
        player.state = PlaybackState.PLAYING

    async def resume(_queue_id):
        player.state = PlaybackState.PLAYING

    async def pause(_queue_id):
        player.state = PlaybackState.PAUSED

    queues = SimpleNamespace(
        all_queues=lambda: [player],
        get=lambda key: player if key == player.queue_id else None,
        items=lambda _queue_id, limit=500, offset=0: items[offset : offset + limit],
        play_index=AsyncMock(side_effect=play_index),
        resume=AsyncMock(side_effect=resume),
        pause=AsyncMock(side_effect=pause),
        play_media=AsyncMock(),
    )
    settings = {}
    mass = SimpleNamespace(
        storage_path="/nonexistent",
        create_task=lambda coroutine, **kwargs: coroutine.close(),
        config=SimpleNamespace(
            get=settings.get, set=settings.__setitem__, remove=lambda k: settings.pop(k, None)
        ),
        subscribe=lambda *_: lambda: None,
        webserver=SimpleNamespace(
            register_dynamic_route=lambda *_, **__: None,
            unregister_dynamic_route=lambda *_, **__: None,
        ),
        players=SimpleNamespace(get_player=lambda _: None),
        player_queues=queues,
        streams=SimpleNamespace(
            _flow_audio_input=lambda queue, start_queue_item, pcm_format, **kwargs: None,
            _item_audio_input=lambda queue, queue_item, player, pcm_format, **kwargs: None,
            _part_audio_input=lambda stream, queue_item, **kwargs: None,
        ),
        metadata=SimpleNamespace(get_image_proxy_id=lambda _provider, path: f"fixture-{path[:-4]}"),
        get_providers_for_user=lambda user: [account],
    )
    manifest = ProviderManifest.from_json(
        (Path(provider_module.__file__).with_name("manifest.json")).read_text()
    )
    config = ProviderConfig.parse(
        [],
        {
            "type": "plugin",
            "domain": manifest.domain,
            "instance_id": "musicbuddy-test",
            "values": {},
        },
    )
    return SimpleNamespace(
        module=provider_module,
        account=account,
        user=user,
        queues=queues,
        provider=provider_module.MusicBuddyProvider(mass, manifest, config, set()),
    )
