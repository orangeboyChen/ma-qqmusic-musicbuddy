"""Run the provider page, QQ request descriptors and MA queue handoff offline."""

import asyncio
import json
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from music_assistant_models.enums import MediaType, PlaybackState, QueueOption

from qqmusic_musicbuddy.client import ASSISTANT_MODULE, MusicBuddyError, Narration, Program, Song

from .harness import make_rig


@pytest.fixture
def rig(monkeypatch):
    return make_rig(monkeypatch)


async def test_original_page_route_is_registered_and_removed_with_provider(rig):
    unregister = Mock()
    register = Mock(return_value=unregister)
    rig.provider.mass.webserver = SimpleNamespace(register_dynamic_route=register)

    await rig.provider.handle_async_init()
    await rig.provider.loaded_in_mass()
    register.assert_called_once_with(
        rig.module.ORIGINAL_PAGE_ROUTE, rig.module.serve_original_page, method="GET"
    )

    await rig.provider.unload()
    await rig.provider.unload()
    unregister.assert_called_once_with()


async def test_sdk_adapter_preserves_existing_auth_and_rpc_arguments(rig):
    buddy = rig.module.build_client(rig.account)
    await buddy._call("music.modio.ModioSong", "GetSongTTS", {"timbre_id": "voice"})
    request = rig.account._qq_client.execute.await_args.args[0]
    assert request.require_login
    assert request.module == "music.modio.ModioSong"
    assert request.method == "GetSongTTS"
    assert request.param == {"timbre_id": "voice"}
    assert request.sign and request.comm["ct"] == 6
    for method in ("AiAssist", "PollMessageChunk", "GetHint"):
        await buddy._call(ASSISTANT_MODULE, method, {})
        request = rig.account._qq_client.execute.await_args.args[0]
        assert request.comm == {"ct": 6, "cv": 111200, "platform": "wk_v17"}
        assert request.require_login and not request.override_comm


async def test_weather_relays_device_location_and_city_without_using_server_ip(rig, monkeypatch):
    rig.provider.mass.http_session = object()
    buddy = SimpleNamespace(
        weather=AsyncMock(side_effect=MusicBuddyError("QQ weather unavailable"))
    )
    city = AsyncMock(return_value={"AreaName": "北京", "Temperature": "18"})
    location = AsyncMock(return_value={"AreaName": "深圳", "Temperature": "24"})
    monkeypatch.setattr(rig.module, "build_client", lambda _account: buddy)
    monkeypatch.setattr(rig.module, "city_weather", city)
    monkeypatch.setattr(rig.module, "location_weather", location)

    async def weather(**data):
        request = SimpleNamespace(
            method="POST",
            content_type="application/json",
            content_length=64,
            json=AsyncMock(return_value={"account_id": rig.account.instance_id, **data}),
        )
        return await rig.provider.handle_page_request(request, "weather")

    assert json.loads((await weather(city="北京")).text)["AreaName"] == "北京"
    buddy.weather.assert_awaited_once_with("北京")
    city.assert_awaited_once_with(rig.provider.mass.http_session, "北京")
    response = await weather(city="", latitude=22.54, longitude=114.06)
    assert response.status == 200
    assert json.loads(response.text)["AreaName"] == "深圳"
    location.assert_awaited_once_with(rig.provider.mass.http_session, 22.54, 114.06)
    assert (await weather(city="")).status == 400


async def test_transport_delegates_existing_items_and_rejects_stale_ids(rig):
    await rig.provider._transport({"item": "fixture-a", "seek": None}, rig.user)
    rig.queues.resume.assert_awaited_once_with("speaker")
    await rig.provider._transport({"item": "fixture-a", "seek": None}, rig.user)
    rig.queues.pause.assert_awaited_once_with("speaker")
    await rig.provider._transport({"item": "fixture-b", "seek": 3700}, rig.user)
    rig.queues.play_index.assert_awaited_once_with("speaker", "fixture-b", seek_position=3)

    rig.queues.items("speaker")[0].media_item.provider_mappings[0].provider_domain = "qqmusic"
    rig.queues.all_queues()[0].autoplay_enabled = True
    await rig.provider._transport({"item": "fixture-a", "seek": None}, rig.user)
    rig.queues.play_index.assert_awaited_with("speaker", "fixture-a", seek_position=0)
    with pytest.raises(MusicBuddyError, match="待播列表已更新"):
        await rig.provider._transport({"item": "stale", "seek": None}, rig.user)
    assert rig.queues.play_index.await_count == 2


def setup_songs(rig):
    def lookup(entries):
        return SimpleNamespace(
            tracks=[
                SimpleNamespace(
                    id=e.id, mid=str(e.id), model_dump=Mock(return_value={"item_id": str(e.id)})
                )
                for e in reversed(entries)
            ]
        )

    rig.account._qq_song = SimpleNamespace(query_song=AsyncMock(side_effect=lookup))
    rig.account._parse_track = lambda info: SimpleNamespace(**info, available=True)


async def test_chat_restores_history_and_replaces_next_in_order(rig, monkeypatch):
    await rig.provider.handle_async_init()
    setup_songs(rig)
    buddy = SimpleNamespace(
        chat=AsyncMock(
            side_effect=[
                Program("original-session", (Song(42, "First"), Song(13, "Second")), "One"),
                Program("original-session", (Song(18, "New"),), "Two"),
            ]
        ),
        history=AsyncMock(return_value=[{"text": "One"}]),
        timbres=AsyncMock(return_value=[{"id": "timbre_extra"}]),
        hints=AsyncMock(return_value=[{"text": "More"}]),
        companion=AsyncMock(return_value={"recentSongs": [{"songId": 13}]}),
    )
    monkeypatch.setattr(rig.module, "build_client", lambda account: buddy)
    app = web.Application()

    async def route(request):
        return await rig.provider.handle_page_request(request, request.match_info["tail"])

    app.router.add_get("/qqmusic-musicbuddy/{asset}", rig.module.serve_original_page)
    app.router.add_route("*", "/{tail:.*}", route)
    source = {"account_id": "qq-test"}
    async with TestClient(TestServer(app)) as http:
        page = await http.get("/")
        assert page.ok and 'id="original"' in await page.text()
        assert (await http.get("/qqmusic-musicbuddy/bridge-host.js")).ok
        assert not (await (await http.get("/state")).json())["enabled"]
        assert (await http.post("/chat", json={**source, "message": "Off"})).status == 400
        assert (await http.post("/enabled", json={**source, "enabled": True})).ok
        assert (await http.post("/chat", json={**source, "message": "轮询请求"})).status == 400
        buddy.chat.assert_not_awaited()
        assert await (await http.post("/history", json=source)).json() == []
        assert (await http.post("/timbres", json=source)).ok
        assert (await http.post("/voice", json={"voice": "timbre_extra"})).ok
        assert (await http.post("/voice", json={"voice": "unknown"})).status == 400
        assert (await http.post("/companion", json={**source, "operation": "songs"})).ok
        buddy.companion.assert_awaited_once_with("songs", "")
        for prompt, expected in [("First", ["42", "13"]), ("Change", ["18"])]:
            response = await http.post(
                "/chat", json={**source, "message": prompt, "sync_queue": True}
            )
            assert response.ok
            reply = await response.json()
            assert "original-session" not in json.dumps(reply)
            assert "queue" in reply
            target, media = rig.queues.play_media.await_args.args
            assert target == "speaker" and [t.item_id for t in media] == expected
            assert rig.queues.play_media.await_args.kwargs == {
                "option": QueueOption.REPLACE_NEXT,
                "shuffle": False,
            }
        assert buddy.chat.await_args.args[0] == "original-session"
        assert await (await http.post("/hints", json={"turn": "old"})).json() == []
        assert await (await http.post("/hints", json={"turn": reply["turn"]})).json() == [
            {"text": "More"}
        ]
        await rig.provider.handle_async_init()
        assert await (await http.post("/history", json=source)).json() == [{"text": "One"}]
        buddy.history.assert_awaited_once_with("original-session")
        state = await (await http.get("/state")).json()
        assert state["enabled"] and state["selected_voice"] == "timbre_extra"
        assert (await http.post("/enabled", json={**source, "enabled": False})).ok
        assert (await http.post("/transport", json={**source, "song_id": 19})).ok
        assert rig.queues.play_media.await_args.args[1].item_id == "19"
        assert rig.queues.play_media.await_args.kwargs == {"option": QueueOption.PLAY}


async def test_diary_empty_queue_and_existing_chat_song(rig):
    await rig.provider.handle_async_init()
    setup_songs(rig)
    queue = rig.queues.get("speaker")
    queue.items = 0
    data = {"account_id": "qq-test", "song_id": 42}
    await rig.provider._transport(data, rig.user)
    assert rig.queues.play_media.await_args.args[1].item_id == "42"
    queue.items = 2
    mapping = queue.current_item.media_item.provider_mappings[0]
    mapping.provider_instance = "qq-test"
    mapping.item_id = "42"
    await rig.provider._transport(data, rig.user)
    rig.queues.play_index.assert_awaited_once_with("speaker", "fixture-a")
    rig.queues.play_media.assert_awaited_once()
    rig.account.search = AsyncMock(
        return_value=SimpleNamespace(
            tracks=[
                SimpleNamespace(item_id="21", name="Other", available=True),
                SimpleNamespace(item_id="99", name="Match", available=True),
            ]
        )
    )
    await rig.provider._transport({"account_id": "qq-test", "title": "Match"}, rig.user)
    assert rig.queues.play_media.await_args.args[1].item_id == "99"


async def test_background_voice_uses_only_native_overlay_and_preserves_track(rig, monkeypatch):
    await rig.provider.handle_async_init()
    provider = rig.provider
    mass = provider.mass
    queue = rig.queues.get("speaker")
    original = queue.current_item
    mapping = original.media_item.provider_mappings[0]
    mapping.provider_instance = "qq-test"
    mapping.item_id = "mid"
    provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    station = provider._stations["speaker"]
    station.update(session="session", songs={"mid": 42})
    buddy = SimpleNamespace(
        song_text=AsyncMock(return_value="Intro"),
        narration=AsyncMock(return_value=Narration("Intro", ("https://media.qq.com/1",), 200)),
    )
    monkeypatch.setattr(rig.module, "build_client", lambda account: buddy)
    monkeypatch.setitem(
        sys.modules,
        "music_assistant.models.player_protocol",
        SimpleNamespace(NativeAnnouncementUnavailable=RuntimeError),
    )
    mass.webserver = SimpleNamespace(
        auth=SimpleNamespace(get_user=AsyncMock(return_value=rig.user))
    )
    mass.create_task = asyncio.create_task
    mass.streams = SimpleNamespace(get_announcement_url=lambda player: "local")
    paths = []

    async def announce(media, volume):
        assert volume is None and media.media_type == MediaType.ANNOUNCEMENT
        path = Path(media.custom_data["announcement_url"])
        paths.append(path)
        with wave.open(str(path), "rb") as voice:
            assert voice.getframerate() == 24000 and voice.getnframes() == 240

    protocol = SimpleNamespace(
        provider=SimpleNamespace(domain="sendspin"),
        protocol_id="test",
        play_announcement=AsyncMock(side_effect=announce),
    )
    mass.players = SimpleNamespace(
        get_player=lambda _: SimpleNamespace(player_id="test", volume_muted=False),
        _announces_in_place=lambda *_: protocol,
    )
    rig.queues.player_id_for = lambda _: "test"
    provider._decode = AsyncMock(return_value=bytes(480))
    await provider._current_text(rig.user)
    assert provider._player_snapshot()["description"] == "Intro"
    queue.state = PlaybackState.PLAYING
    for _ in range(2):
        await provider._queue_event(SimpleNamespace(object_id="speaker"))
    await provider._speaking["speaker"]
    assert paths and not paths[0].exists()
    protocol.play_announcement.assert_awaited_once()
    buddy.narration.assert_awaited_once_with("session", 42, "timbre_luming")
    assert queue.current_item is original
    rig.queues.play_media.assert_not_awaited()
    queue.state = PlaybackState.PAUSED
    provider._observe("speaker")
    assert not provider._speaking
    await provider.unload()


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


async def test_sdk_error_preserves_only_the_operation_and_error_code(rig, monkeypatch):
    from music_assistant_models.errors import ResourceTemporarilyUnavailable
    from qqmusic_api.core.exceptions import CgiApiException

    async def rejected(request):
        raise ResourceTemporarilyUnavailable("private account data") from CgiApiException(
            code=12345, data={"private": "response payload"}
        )

    monkeypatch.setattr(rig.account, "_run_with_session", rejected)
    buddy = rig.module.build_client(rig.account)
    with pytest.raises(MusicBuddyError, match=r"^MusicBuddy AiAssist failed \(QQ code 12345\)\.$"):
        await buddy.chat(None, "Test")


async def test_native_settings_and_console_access_are_independent(rig, monkeypatch):
    provider = rig.provider
    entries = await provider.get_config_entries()
    config = rig.module.ProviderConfig.parse(
        entries,
        {
            "type": "plugin",
            "domain": provider.domain,
            "instance_id": provider.instance_id,
            "values": {},
        },
    )
    provider.config = config
    await provider.handle_async_init()
    assert provider.to_dict()["web_console"] is True
    assert config.get_value("musicbuddy_enabled") is False
    assert len(config.values["timbre"].options) >= 5
    provider.mass.signal_event = Mock()
    provider.mass.providers = [provider]

    async def save(**values):
        await provider.update_config(config, config.update(values))

    await save(musicbuddy_enabled=True, timbre="timbre_jinyi", web_console=False)
    assert provider._enabled(rig.user)
    assert provider._voice(provider._stations["speaker"]) == "timbre_jinyi"
    assert provider.to_dict()["web_console"] is False
    assert (
        await provider.handle_page_request(SimpleNamespace(method="GET"), "state")
    ).status == 403
    assert (
        await provider.handle_page_request(SimpleNamespace(method="POST"), "transport")
    ).status == 403
    with pytest.raises(web.HTTPForbidden):
        await provider.handle_page_request(SimpleNamespace(method="GET"), "")
    await save(web_console=True, voice_enabled=False)
    assert (
        await provider.handle_page_request(SimpleNamespace(method="GET"), "state")
    ).status == 200
    assert provider._page_state(rig.user)["selected_voice"] is None
    assert provider._enabled(rig.user)
    await save(musicbuddy_enabled=False)
    assert not provider._enabled(rig.user)
    rig.queues.get("speaker").available = False
    await save(musicbuddy_enabled=True)
    assert provider._pending == rig.user.user_id
    rig.queues.get("speaker").available = True
    provider.mass.webserver = SimpleNamespace(
        auth=SimpleNamespace(get_user=AsyncMock(return_value=rig.user))
    )
    await provider._queue_event(SimpleNamespace(object_id="speaker"))
    assert provider._pending is None and provider._enabled(rig.user)
    monkeypatch.setattr(rig.module, "has_scope", lambda *_: True)
    provider.mass.config.set_raw_provider_config_value = Mock()
    provider._toggle(rig.user, {"enabled": False, "account_id": "qq-test"})
    provider.mass.config.set_raw_provider_config_value.assert_called_once_with(
        provider.instance_id, "musicbuddy_enabled", False
    )


async def test_migrate_only_legacy_speech_in_an_idle_queue(rig):
    await rig.provider.handle_async_init()
    queue = rig.queues.get("speaker")
    old, current = rig.queues.items("speaker")
    old.media_item.provider = rig.provider.instance_id
    queue.current_index = 1
    queue.current_item = current
    rig.queues.update_items = Mock()
    rig.provider._observe("speaker")
    rig.queues.update_items.assert_not_called()
    queue.state = PlaybackState.IDLE
    rig.provider._observe("speaker")
    rig.queues.update_items.assert_called_once_with("speaker", [current])
    assert queue.current_item is current and queue.current_index == 0
