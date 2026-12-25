"""Run the real plugin page and its handlers on an offline test host."""

import argparse
import asyncio
from base64 import b64decode
from copy import deepcopy
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from music_assistant_models.enums import MediaType

from qqmusic_musicbuddy.client import MusicBuddyError, Narration, Program, Song

from .harness import make_rig

PAGE = "/provider_page/local-preview/"
FIXTURE_COVERS = {
    "fixture-cover": (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOI9JoC"
        "AAI3ATibz086AAAAAElFTkSuQmCC"
    ),
    "fixture-next-cover": (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGPQrSsB"
        "AAH7ASCB1iqfAAAAAElFTkSuQmCC"
    ),
}


class FixtureBuddy:
    """Return safe, deterministic recommendation fixtures."""

    async def chat(self, session_id, prompt, *, limit, scene="", intent="", on_progress=None):
        if not session_id:
            return Program("preview-session", (), "你好。说说今天想听的歌。")
        return Program(
            session_id,
            (Song(101, "测试曲目 A"), Song(102, "测试曲目 B")),
            f"收到。这是「{prompt}」的两条模拟推荐。",
        )

    async def history(self, session_id):
        return []

    async def timbres(self):
        return []

    async def hints(self, program):
        return []

    async def narration(self, session_id, song_id, timbre_id):
        # The fake MA queue records the stream reference without fetching audio.
        return Narration("模拟播报", ("https://media.qq.com/fixture.mp3",), monotonic() + 120)

    async def weather(self, city):
        return {"AreaName": city, "Phenomena": "晴", "Temperature": "18"}

    async def companion(self, operation, cursor):
        if operation == "songs":
            return {"recentSongs": [{"songId": 101, "songName": "测试曲目 A"}]}
        if operation == "story":
            return {"stories": [{"title": "测试事件"}]}
        raise MusicBuddyError("预览没有连接 QQ 陪伴资料。")


def preview(monkeypatch):
    """Expose the plugin under a sandboxed provider-page path."""
    rig = make_rig(monkeypatch)

    def fixture_task(coroutine, **_):
        if coroutine.cr_code.co_name == "_run_chat":
            return asyncio.create_task(coroutine)
        coroutine.close()
        return None

    rig.provider.mass.create_task = fixture_task
    main_queue = rig.queues.get("speaker")
    for item in rig.queues.items("speaker"):
        item.media_item.media_type = MediaType.TRACK
        item.media_item.item_id = item.queue_item_id
        item.media_item.provider = "library"
    rig.provider.mass.music = SimpleNamespace(
        get_item=AsyncMock(return_value=SimpleNamespace(favorite=False))
    )
    rig.account._musicid = "preview"
    rig.account._ensure_user_euin = AsyncMock(return_value="preview")
    rig.account._qq_user = SimpleNamespace(
        get_fav_song=AsyncMock(return_value=SimpleNamespace(songs=[], total=0))
    )
    choices = [main_queue]
    for queue_id, name, available in (
        ("bedroom", "卧室 · 小爱音箱", True),
        ("desktop", "书房 · 桌面音箱", True),
        ("offline", "阳台 · 音箱", False),
    ):
        queue = deepcopy(main_queue)
        queue.queue_id, queue.display_name, queue.available = queue_id, name, available
        queue.active, queue.items, queue.current_item = False, 0, None
        choices.append(queue)
    main_queue.display_name = "客厅 · 小爱音箱"
    original_items = rig.queues.items
    rig.queues.all_queues = lambda: choices
    rig.queues.get = lambda key: next((queue for queue in choices if queue.queue_id == key), None)
    rig.queues.items = lambda queue_id, **kwargs: (
        original_items(queue_id, **kwargs) if queue_id == "speaker" else []
    )
    rig.account.get_track.side_effect = lambda song_id: SimpleNamespace(
        item_id=song_id, name=f"测试曲目 {song_id}", available=True
    )
    rig.account._qq_song = SimpleNamespace(query_song=lambda entries: fixture_tracks(entries))

    async def fixture_tracks(entries):
        return SimpleNamespace(
            tracks=[
                SimpleNamespace(
                    id=e.id, mid=str(e.id), model_dump=lambda key=e.id: {"item_id": str(key)}
                )
                for e in entries
            ]
        )

    rig.account._parse_track = lambda info: SimpleNamespace(**info, available=True)
    rig.module.build_client = lambda account: FixtureBuddy()

    async def fixture_location(_http, _latitude, _longitude):
        return {"AreaName": "北京", "Phenomena": "晴", "Temperature": "18"}

    rig.provider.mass.http_session = None
    monkeypatch.setattr(rig.module, "location_weather", fixture_location)

    @web.middleware
    async def policy(request, handler):
        if not request.path.startswith(PAGE):
            return await handler(request)
        if request.method == "OPTIONS":
            response = web.Response(
                status=204,
                headers={
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type",
                },
            )
        else:
            try:
                response = await handler(request)
            except web.HTTPException as err:
                response = web.Response(status=err.status, text=err.text)
        response.headers.add(
            "Content-Security-Policy",
            "sandbox allow-scripts allow-forms allow-popups allow-modals; frame-ancestors 'none'",
        )
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    async def start(_app):
        await rig.provider.handle_async_init()
        rig.provider._stations["speaker"] = {
            "enabled": True,
            "user": "alice",
            "session": "",
            "account": "qq-test",
            "songs": {},
        }

    async def home(_request):
        raise web.HTTPFound(PAGE)

    async def page(request):
        name = request.match_info["tail"]
        if name in {"frame.html", "bridge-frame.js"}:
            return web.Response(text=(rig.module.WEB_DIR / name).read_text(encoding="utf-8"))
        return await rig.provider.handle_page_request(request, request.match_info["tail"])

    async def configure_weather(request):
        from music_assistant_models.config_entries import ProviderConfig

        city = (await request.json()).get("city", "")
        entries = await rig.provider.get_config_entries()
        config = ProviderConfig.parse(
            entries,
            {
                "type": "plugin",
                "domain": "qqmusic_musicbuddy",
                "instance_id": "musicbuddy-test",
                "values": {"weather_city": city},
            },
        )
        await rig.provider.update_config(config, {"values/weather_city"})
        return web.json_response({"city": rig.provider._weather_city()})

    async def in_app(_request):
        return web.Response(
            content_type="text/html",
            text=(
                '<iframe id="buddy" title="MA MusicBuddy" '
                'style="position:fixed;inset:0;width:100%;height:100%;border:0" '
                'src="/assets/musicbuddy/connected.html#' + PAGE + '" '
                'sandbox="allow-scripts allow-same-origin" allow="geolocation \'self\'"></iframe>'
            ),
        )

    async def trusted(request):
        name = request.match_info["asset"]
        if name not in {"connected.html", "bridge-host.js"}:
            raise web.HTTPNotFound
        return web.Response(
            text=(rig.module.WEB_DIR / name).read_text(),
            content_type="text/html" if name.endswith(".html") else "application/javascript",
        )

    async def cover(request):
        asset = FIXTURE_COVERS.get(request.match_info["asset"])
        if asset is None:
            raise web.HTTPNotFound
        return web.Response(body=b64decode(asset), content_type="image/png")

    app = web.Application(middlewares=[policy])
    app.on_startup.append(start)
    from os import environ

    rig.provider.mass.storage_path = environ.get("MUSICBUDDY_VIEW_DIR", "/nonexistent")
    app.router.add_get("/musicbuddy/location/", rig.provider._location_page)
    app.router.add_get("/musicbuddy/location/location.js", rig.provider._location_page)
    app.router.add_post("/fixture/weather-city", configure_weather)
    app.router.add_get("/in-app", in_app)
    app.router.add_get("/assets/musicbuddy/{asset}", trusted)
    app.router.add_get("/", home)
    app.router.add_get("/imageproxy/{asset}", cover)
    app.router.add_route("*", PAGE + "{tail:.*}", page)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8896)
    options = parser.parse_args()
    with pytest.MonkeyPatch.context() as patch:
        web.run_app(preview(patch), host="127.0.0.1", port=options.port)
