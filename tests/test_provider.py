"""Run the provider page, QQ request descriptors and MA queue handoff offline."""

import importlib
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from music_assistant_models.config_entries import ConfigEntry, ProviderConfig
from music_assistant_models.enums import ConfigEntryType, MediaType, QueueOption
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.provider import ProviderManifest

from qqmusic_musicbuddy.client import MusicBuddyError, Narration, Program, Song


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


@pytest.fixture
def rig(monkeypatch):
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
    player = SimpleNamespace(queue_id="speaker", display_name="Living room", available=True)
    queues = SimpleNamespace(all_queues=lambda: [player], play_media=AsyncMock())
    mass = SimpleNamespace(
        player_queues=queues,
        get_providers_for_user=lambda user: [account],
    )
    manifest = ProviderManifest.from_json(
        (Path(provider_module.__file__).with_name("manifest.json")).read_text()
    )
    config = ProviderConfig.parse(
        [ConfigEntry(key="timbres", type=ConfigEntryType.STRING)],
        {
            "type": "plugin",
            "domain": manifest.domain,
            "instance_id": "musicbuddy-test",
            "values": {"timbres": "鹿鸣=fixture_luming,晋一=fixture_jinyi"},
        },
    )
    return SimpleNamespace(
        module=provider_module,
        account=account,
        user=user,
        queues=queues,
        provider=provider_module.MusicBuddyProvider(mass, manifest, config, set()),
    )


async def test_sdk_adapter_preserves_existing_auth_and_rpc_arguments(rig):
    buddy = rig.module.build_client(rig.account)
    await buddy._call("music.modio.ModioSong", "GetSongTTS", {"timbre_id": "voice"})
    request = rig.account._qq_client.execute.await_args.args[0]
    assert request.require_login
    assert request.module == "music.modio.ModioSong"
    assert request.method == "GetSongTTS"
    assert request.param == {"timbre_id": "voice"}


async def test_chat_page_keeps_session_and_enqueues_selected_original_voice(rig, monkeypatch):
    await rig.provider.handle_async_init()
    buddy = SimpleNamespace(
        chat=AsyncMock(
            side_effect=[
                Program("original-session", (), "下午好。"),
                Program("original-session", (Song(42, "推荐曲目"),), "来听这首。"),
            ]
        ),
        narration=AsyncMock(
            return_value=Narration(
                "口播", ("https://media.qq.com/clip.mp3",), rig.module.monotonic() + 120
            )
        ),
    )
    monkeypatch.setattr(rig.module, "build_client", lambda account: buddy)
    app = web.Application()

    async def route(request):
        return await rig.provider.handle_page_request(request, request.match_info["tail"])

    app.router.add_route("*", "/{tail:.*}", route)
    async with TestClient(TestServer(app)) as http:
        page = await http.get("/")
        assert page.ok and "想听什么" in await page.text()
        assert (await http.get("/app.js")).ok
        state = await (await http.get("/state")).json()
        assert state["voices"][1] == {"name": "晋一", "id": "fixture_jinyi"}
        for prompt in ("你好", "推荐一首"):
            response = await http.post("/chat", json={"account_id": "qq-test", "message": prompt})
            assert response.ok
            reply = await response.json()
        assert buddy.chat.await_args.args[0] == "original-session"
        assert "original-session" not in json.dumps(reply)
        rig.queues.play_media.assert_not_called()

        entry = {"turn": reply["turn"], "queue_id": "speaker", "timbre": "fixture_jinyi"}
        queued = await http.post("/queue", json=entry)
        assert queued.ok
        assert (await queued.json())["clips"] == 1
        buddy.narration.assert_awaited_once_with("original-session", 42, "fixture_jinyi")
        target, media = rig.queues.play_media.await_args.args
        assert target == "speaker"
        assert rig.queues.play_media.await_args.kwargs == {"option": QueueOption.NEXT}
        assert len(media) == 2
        details = await rig.provider.get_stream_details(media[0].item_id, MediaType.SOUND_EFFECT)
        assert details.path == "https://media.qq.com/clip.mp3"
        assert media[1].item_id == "42"
        assert (await http.post("/queue", json=entry)).status == 400
    with pytest.raises(MediaNotFoundError):
        await rig.provider.get_stream_details("unknown", MediaType.SOUND_EFFECT)


async def test_unavailable_narration_keeps_track_and_reports_it(rig, monkeypatch):
    await rig.provider.handle_async_init()
    buddy = SimpleNamespace(
        chat=AsyncMock(return_value=Program("session", (Song(42, ""),), "Try this.")),
        narration=AsyncMock(side_effect=MusicBuddyError("Unavailable")),
    )
    monkeypatch.setattr(rig.module, "build_client", lambda account: buddy)
    conversation = rig.module.Conversation()
    result = await rig.provider._chat(
        rig.user, conversation, {"account_id": "qq-test", "message": "Recommend"}
    )
    report = await rig.provider._queue(
        rig.user,
        conversation,
        {
            "turn": result["turn"],
            "queue_id": "speaker",
            "timbre": "fixture_luming",
        },
    )
    assert report == {
        "tracks": 1,
        "clips": 0,
        "skipped_songs": [],
        "songs_without_narration": [42],
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://media.qq.com/file.mp3",
        "https://qq.com.evil.example/file.mp3",
        "https://user@media.qq.com/file.mp3",
        "https://media.qq.com:8000/file.mp3",
        "file:///tmp/audio.mp3",
    ],
)
def test_narration_urls_must_be_https_on_a_configured_host(rig, url):
    assert not rig.module._allowed_voice_url(url, ("qq.com",))
