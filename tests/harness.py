"""Minimal MA host and QQ transport for offline tests."""

import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from music_assistant_models.config_entries import ProviderConfig
from music_assistant_models.enums import PlaybackState
from music_assistant_models.provider import ProviderManifest


class PluginBase:
    def __init__(self, mass, manifest, config, supported_features):
        self.mass = mass
        self.domain = manifest.domain
        self.config = config
        self.instance_id = "musicbuddy-test"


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
    monkeypatch.delitem(sys.modules, "qqmusic_musicbuddy.provider", raising=False)
    provider_module = importlib.import_module("qqmusic_musicbuddy.provider")
    account = QQSource()
    items = [
        SimpleNamespace(
            name="测试曲目 A",
            media_item=None,
            image=SimpleNamespace(provider="fixture", path="cover.png"),
            duration=165,
        ),
        SimpleNamespace(name="测试曲目 B", media_item=None, image=None, duration=230),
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
    )
    queues = SimpleNamespace(
        all_queues=lambda: [player],
        items=lambda _queue_id, offset=0: items[offset:],
        play_media=AsyncMock(),
    )
    mass = SimpleNamespace(
        player_queues=queues,
        metadata=SimpleNamespace(get_image_proxy_id=lambda _provider, _path: "fixture-cover"),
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
