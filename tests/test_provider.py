"""Run the provider page, QQ request descriptors and MA queue handoff offline."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from music_assistant_models.enums import MediaType, QueueOption
from music_assistant_models.errors import MediaNotFoundError

from qqmusic_musicbuddy.client import MusicBuddyError, Narration, Program, Song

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


async def test_transport_uses_ma_local_queue_and_does_not_start_external_music(rig):
    await rig.provider._transport({"item": "fixture-a", "seek": None})
    rig.queues.resume.assert_awaited_once_with("speaker")
    await rig.provider._transport({"item": "fixture-a", "seek": None})
    rig.queues.pause.assert_awaited_once_with("speaker")
    await rig.provider._transport({"item": "fixture-b", "seek": 3700})
    rig.queues.play_index.assert_awaited_once_with("speaker", "fixture-b", seek_position=3)

    rig.queues.items("speaker")[0].media_item.provider_mappings[0].provider_domain = "qqmusic"
    with pytest.raises(MusicBuddyError, match="本地曲库"):
        await rig.provider._transport({"item": "fixture-a", "seek": None})
    assert rig.queues.play_index.await_count == 1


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

    app.router.add_get("/qqmusic-musicbuddy/{asset}", rig.module.serve_original_page)
    app.router.add_route("*", "/{tail:.*}", route)
    async with TestClient(TestServer(app)) as http:
        page = await http.get("/")
        assert page.ok and 'id="original"' in await page.text()
        assert (await http.get("/qqmusic-musicbuddy/bridge-host.js")).ok
        state = await (await http.get("/state")).json()
        assert state["voices"][1] == {"name": "晋一", "id": "timbre_jinyi"}
        for prompt in ("你好", "推荐一首"):
            response = await http.post("/chat", json={"account_id": "qq-test", "message": prompt})
            assert response.ok
            reply = await response.json()
        assert buddy.chat.await_args.args[0] == "original-session"
        assert "original-session" not in json.dumps(reply)
        rig.queues.play_media.assert_not_called()

        entry = {"turn": reply["turn"], "queue_id": "speaker", "timbre": "timbre_jinyi"}
        queued = await http.post("/queue", json=entry)
        assert queued.ok
        assert (await queued.json())["clips"] == 1
        buddy.narration.assert_awaited_once_with("original-session", 42, "timbre_jinyi")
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
            "timbre": "timbre_luming",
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
