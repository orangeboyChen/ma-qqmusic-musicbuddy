"""Run the real plugin page and its handlers on an offline test host."""

import argparse
from time import monotonic
from types import SimpleNamespace

import pytest
from aiohttp import web

from qqmusic_musicbuddy.client import Narration, Program, Song

from .harness import make_rig

PAGE = "/provider_page/local-preview/"


class FixtureBuddy:
    """Return safe, deterministic recommendation fixtures."""

    async def chat(self, session_id, prompt, *, limit):
        if not session_id:
            return Program("preview-session", (), "你好。说说今天想听的歌。")
        return Program(
            session_id,
            (Song(101, "测试曲目 A"), Song(102, "测试曲目 B")),
            f"收到。这是「{prompt}」的两条模拟推荐。",
        )

    async def narration(self, session_id, song_id, timbre_id):
        # The fake MA queue records the stream reference without fetching audio.
        return Narration("模拟播报", ("https://media.qq.com/fixture.mp3",), monotonic() + 120)


def preview(monkeypatch):
    """Expose the plugin under a sandboxed provider-page path."""
    rig = make_rig(monkeypatch)
    rig.account.get_track.side_effect = lambda song_id: SimpleNamespace(
        item_id=song_id, name=f"测试曲目 {song_id}", available=True
    )
    rig.module.build_client = lambda account: FixtureBuddy()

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
            response = await handler(request)
        response.headers["Content-Security-Policy"] = (
            "sandbox allow-scripts allow-forms allow-popups allow-modals; frame-ancestors 'none'"
        )
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    async def start(_app):
        await rig.provider.handle_async_init()

    async def home(_request):
        raise web.HTTPFound(PAGE)

    async def page(request):
        tail = request.match_info["tail"]
        response = await rig.provider.handle_page_request(request, tail)
        if not tail and isinstance(response, web.Response) and response.text:
            response.text = response.text.replace(
                "<main>",
                '<main><p role="note">本地预览 · 模拟 QQ 音乐和 MA 播放队列</p>',
                1,
            )
        return response

    app = web.Application(middlewares=[policy])
    app.on_startup.append(start)
    app.router.add_get("/", home)
    app.router.add_get(rig.module.ORIGINAL_PAGE_PATH, rig.module.serve_original_page)
    app.router.add_route("*", PAGE + "{tail:.*}", page)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8896)
    options = parser.parse_args()
    with pytest.MonkeyPatch.context() as patch:
        web.run_app(preview(patch), host="127.0.0.1", port=options.port)
