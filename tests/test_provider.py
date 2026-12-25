"""Run the provider page, QQ request descriptors and MA queue handoff offline."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from music_assistant_models.enums import PlaybackState, QueueOption

from qqmusic_musicbuddy.client import ASSISTANT_MODULE, MusicBuddyError, Narration, Program, Song

from .harness import make_rig


@pytest.fixture
def rig(monkeypatch):
    return make_rig(monkeypatch)


async def test_unload_releases_subscription_and_removes_only_instance_settings(rig):
    unsubscribe = Mock()
    rig.provider.mass.subscribe = Mock(return_value=unsubscribe)
    await rig.provider.handle_async_init()
    await rig.provider.loaded_in_mass()
    rig.provider.mass.config.set(rig.provider._settings_key, {"sessions": {}})
    await rig.provider.unload()
    assert rig.provider.mass.config.get(rig.provider._settings_key)
    await rig.provider.unload(is_removed=True)
    unsubscribe.assert_called_once_with()
    assert rig.provider.mass.config.get(rig.provider._settings_key) is None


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

    app.router.add_route("*", "/{tail:.*}", route)
    source = {"account_id": "qq-test"}
    async with TestClient(TestServer(app)) as http:
        page = await http.get("/")
        assert page.ok and 'id="original"' in await page.text()
        assert not page.history and "Location" not in page.headers
        assert (await http.get("/manifest.json")).status == 404
        assert (await http.get("/bridge-host.js")).ok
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
                "option": QueueOption.REPLACE,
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


async def test_unbound_chat_title_plays_current_recording_without_search(rig):
    queue = rig.queues.get("speaker")
    queue.current_item.media_item.name = "测试 曲目 A (Live)"
    rig.account.search = AsyncMock()
    await rig.provider._transport({"account_id": "qq-test", "title": "《测试曲目 A》"}, rig.user)
    rig.queues.play_index.assert_awaited_once_with("speaker", queue.current_item.queue_item_id)
    rig.account.search.assert_not_awaited()


async def test_ambiguous_unbound_chat_title_does_not_play_first_search_hit(rig):
    rig.account.search = AsyncMock(
        return_value=SimpleNamespace(
            tracks=[
                SimpleNamespace(item_id="one", name="Paris", available=True),
                SimpleNamespace(item_id="another", name="Paris", available=True),
            ]
        )
    )
    with pytest.raises(MusicBuddyError, match="同名版本"):
        await rig.provider._transport({"account_id": "qq-test", "title": "Paris"}, rig.user)
    rig.queues.play_media.assert_not_awaited()


async def test_chat_selection_preserves_native_song_type(rig):
    setup_songs(rig)
    await rig.provider._transport(
        {"account_id": "qq-test", "song_id": 42, "song_type": 1}, rig.user
    )
    assert rig.queues.play_media.await_args.args[1].item_id == "42"
    assert rig.account._qq_song.query_song.await_args.args[0][0].song_type == 1


@pytest.mark.parametrize("player_status", ["unmuted", "muted", "unknown", "missing"])
@pytest.mark.parametrize("reopen", [False, True])
@pytest.mark.parametrize("fail_first", [False, True])
@pytest.mark.parametrize("separate_ids", [False, True])
async def test_background_voice_mixes_pcm_and_preserves_track(
    rig, monkeypatch, separate_ids, fail_first, reopen, player_status
):
    await rig.provider.handle_async_init()
    provider = rig.provider
    provider.logger = Mock()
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
        continue_program=AsyncMock(return_value=Program("session", (), "")),
    )
    monkeypatch.setattr(rig.module, "build_client", lambda account: buddy)
    mass.webserver = SimpleNamespace(
        auth=SimpleNamespace(get_user=AsyncMock(return_value=rig.user))
    )
    mass.create_task = asyncio.create_task
    mixed = []

    async def mix_voice(queue_id, item_id, pcm):
        assert queue_id == "speaker" and item_id == original.queue_item_id
        assert pcm == bytes(480)
        if fail_first and provider._mixer.play.await_count == 1:
            raise MusicBuddyError("Stream disconnected")
        assert queue.state == PlaybackState.PLAYING
        provider._observe(queue_id)
        await asyncio.sleep(0)
        mixed.append(pcm)

    provider._mixer = SimpleNamespace(
        active={} if reopen else {"speaker": {1}},
        wait_active=AsyncMock(side_effect=lambda *_: bool(provider._mixer.active.get("speaker"))),
        play=AsyncMock(side_effect=mix_voice),
        close=Mock(),
    )

    async def reopen_stream(*args, **kwargs):
        assert args == ("speaker", original.queue_item_id)
        assert kwargs["seek_position"] == max(0, queue.corrected_elapsed_time)
        queue.state = PlaybackState.PAUSED
        provider._observe("speaker")
        assert provider._playing["speaker"] == (original.queue_item_id, "timbre_luming")
        queue.state = PlaybackState.PLAYING
        provider._mixer.active["speaker"] = {1}

    rig.queues.play_index.side_effect = reopen_stream
    reported_player = (
        None
        if player_status == "missing"
        else SimpleNamespace(
            player_id="test",
            volume_muted={"unmuted": False, "muted": True, "unknown": None}[player_status],
        )
    )
    mass.players = SimpleNamespace(get_player=lambda _: reported_player)
    if separate_ids:
        rig.queues.player_id_for = lambda _: "test"
    look_up = Mock(wraps=mass.players.get_player)
    mass.players.get_player = look_up
    provider._decode = AsyncMock(return_value=bytes(480))
    await provider._current_text(rig.user)
    assert provider._player_snapshot()["description"] == "Intro"
    queue.state = PlaybackState.PLAYING
    for _ in range(2):
        await provider._queue_event(SimpleNamespace(object_id="speaker"))
    await provider._speaking["speaker"]
    if fail_first:
        assert "speaker" not in provider._last_spoken
        provider._observe("speaker")
        assert provider._mixer.play.await_count == 1
        provider._speech_retry["speaker"] = 0
        await provider._queue_event(SimpleNamespace(object_id="speaker"))
        await provider._speaking["speaker"]
    look_up.assert_called_with("test" if separate_ids else "speaker")
    assert mixed
    assert provider._last_spoken["speaker"] == (original.queue_item_id, "timbre_luming")
    expected = 2 if fail_first else 1
    assert provider._mixer.play.await_count == expected
    assert buddy.narration.await_count == expected
    provider._observe("speaker")
    assert provider._mixer.play.await_count == expected
    assert queue.current_item is original
    assert rig.queues.play_index.await_count == int(reopen)
    assert not provider._mix_starting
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


@pytest.mark.parametrize("separate_ids", [False, True])
async def test_settings_and_page_use_the_physical_player(rig, monkeypatch, separate_ids):
    await rig.provider.handle_async_init()
    player_id = "living-room" if separate_ids else "speaker"
    if separate_ids:
        rig.queues.player_id_for = lambda _: player_id
    allowed = Mock(side_effect=lambda user, pid, player: pid == player_id)
    monkeypatch.setattr(rig.module, "has_player_access", allowed)
    entries = await rig.provider.get_config_entries()
    assert any(entry.key == "musicbuddy_enabled" for entry in entries)
    request = SimpleNamespace(method="GET")
    state = await rig.provider.handle_page_request(request, "state")
    assert state.status == 200
    assert json.loads(state.body)["queue"]["tracks"]
    allowed.assert_called_with(rig.user, player_id, None)


async def test_forbidden_page_does_not_serve_assets_or_use_other_players(rig, monkeypatch):
    await rig.provider.handle_async_init()
    monkeypatch.setattr(rig.module, "has_player_access", lambda *_: False)
    assert rig.provider._active_queue() is None
    assert rig.provider._player_snapshot()["tracks"] == []
    request = SimpleNamespace(method="GET")
    monkeypatch.setattr(rig.module, "has_scope", lambda *_: False)
    with pytest.raises(web.HTTPForbidden):
        await rig.provider.handle_page_request(request, "bridge-host.js")


async def test_local_view_requires_reviewed_assets(rig, monkeypatch, tmp_path):
    import hashlib
    from zipfile import ZipFile

    from qqmusic_musicbuddy import view

    await rig.provider.handle_async_init()
    rig.provider.mass.storage_path = str(tmp_path)
    request = SimpleNamespace(method="GET")
    with pytest.raises(web.HTTPServiceUnavailable):
        await rig.provider.handle_page_request(request, "frame")
    original = view.WEB_DIR
    monkeypatch.setattr(view, "WEB_DIR", tmp_path)
    payload = {
        "test.min.js": "window.test=1",
        "test.css": "html{}",
        "test.chunk.js": "window.test++",
    }
    (tmp_path / "assets.json").write_text(
        json.dumps(
            {key: hashlib.sha256(value.encode()).hexdigest() for key, value in payload.items()}
        )
    )
    for name in ["frame.html", "bridge-frame.js"]:
        (tmp_path / name).write_bytes((original / name).read_bytes())

    def write():
        with ZipFile(tmp_path / view.VIEW_FILE, "w") as archive:
            for name, body in payload.items():
                archive.writestr(name, body)

    write()
    response = await rig.provider.handle_page_request(request, "frame")
    assert "window.test=1" in response.text and "window.test++" in response.text
    assert 'src="https:' not in response.text and "nonce-" in response.text
    payload["test.min.js"] = "untrusted"
    write()
    with pytest.raises(ValueError, match="Unexpected QQ"):
        view.render_frame(tmp_path)


async def test_player_selection_controls_the_chosen_queue_and_survives_restart(rig):
    from copy import deepcopy

    await rig.provider.handle_async_init()
    speaker = rig.queues.get("speaker")
    bedroom = deepcopy(speaker)
    bedroom.queue_id = "bedroom"
    bedroom.display_name = "卧室 · 小爱音箱"
    bedroom.current_item.queue_id = "bedroom"
    bedroom.current_item.queue_item_id = "bedroom-song"
    rig.queues.all_queues = lambda: [speaker, bedroom]
    rig.queues.get = lambda key: {"speaker": speaker, "bedroom": bedroom}.get(key)
    old_items = rig.queues.items
    rig.queues.items = lambda key, **kwargs: (
        [bedroom.current_item] if key == "bedroom" else old_items(key, **kwargs)
    )
    rig.provider._select_player(rig.user, "bedroom")
    state = rig.provider._page_state(rig.user)
    assert state["selected_player"] == "bedroom"
    assert state["queue"]["tracks"][0]["queue_item_id"] == "bedroom-song"
    assert {p["id"] for p in state["players"]} == {"speaker", "bedroom"}
    assert not rig.queues.play_media.called and not rig.queues.play_index.called
    await rig.provider._transport({"item": "bedroom-song"}, rig.user)
    rig.queues.resume.assert_awaited_once_with("bedroom")
    await rig.provider.handle_async_init()
    assert rig.provider._active_queue() is bedroom


async def test_player_selection_rechecks_access_and_never_falls_back_when_offline(rig, monkeypatch):
    from copy import deepcopy

    await rig.provider.handle_async_init()
    speaker = rig.queues.get("speaker")
    bedroom = deepcopy(speaker)
    bedroom.queue_id = "bedroom"
    rig.queues.all_queues = lambda: [speaker, bedroom]
    rig.queues.get = lambda key: {"speaker": speaker, "bedroom": bedroom}.get(key)
    rig.provider._select_player(rig.user, "bedroom")
    bedroom.available = False
    assert rig.provider._active_queue() is None
    with pytest.raises(MusicBuddyError, match="不可用"):
        rig.provider._select_player(rig.user, "bedroom")
    with pytest.raises(MusicBuddyError, match="播放器"):
        await rig.provider._transport({"item": "fixture-a"}, rig.user)
    rig.queues.resume.assert_not_awaited()
    bedroom.available = True
    monkeypatch.setattr(rig.provider, "_can_control", lambda user, key: key == "speaker")
    assert rig.provider._active_queue() is None
    assert [p["id"] for p in rig.provider._page_state(rig.user)["players"]] == ["speaker"]
    with pytest.raises(MusicBuddyError, match="权限"):
        rig.provider._select_player(rig.user, "bedroom")


async def test_weather_city_setting_avoids_location_and_can_be_cleared(rig, monkeypatch):
    await rig.provider.handle_async_init()
    entries = await rig.provider.get_config_entries()
    entry = next(entry for entry in entries if entry.key == "weather_city")
    assert entry.default_value == "" and not entry.required
    buddy = SimpleNamespace(
        weather=AsyncMock(return_value={"AreaName": "深圳", "Phenomena": "晴", "Temperature": "24"})
    )
    monkeypatch.setattr(rig.module, "build_client", lambda _: buddy)
    location = AsyncMock()
    monkeypatch.setattr(rig.module, "location_weather", location)
    config = rig.module.ProviderConfig.parse(
        entries,
        {
            "type": "plugin",
            "domain": "qqmusic_musicbuddy",
            "instance_id": "musicbuddy-test",
            "values": {"weather_city": " 深圳 "},
        },
    )
    await rig.provider.update_config(config, {"values/weather_city"})
    assert rig.provider._page_state(rig.user)["weather_city"] == "深圳"
    assert (await rig.provider._weather(rig.account, {"city": ""}))["AreaName"] == "深圳"
    buddy.weather.assert_awaited_once_with("深圳")
    location.assert_not_awaited()
    await rig.provider._weather(rig.account, {"city": "上海"})
    buddy.weather.assert_awaited_with("上海")
    blank = rig.module.ProviderConfig.parse(
        entries,
        {
            "type": "plugin",
            "domain": "qqmusic_musicbuddy",
            "instance_id": "musicbuddy-test",
            "values": {},
        },
    )
    await rig.provider.update_config(blank, {"values/weather_city"})
    with pytest.raises(MusicBuddyError, match="授权浏览器定位"):
        await rig.provider._weather(rig.account, {"city": ""})
