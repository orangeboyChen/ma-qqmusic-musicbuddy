"""Live native chunks without issuing extra chat prompts or fetching any audio."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qqmusic_musicbuddy.chat_stream import ChatRun
from qqmusic_musicbuddy.client import MusicBuddyError, Program, Song

from .harness import make_rig


async def request(rig, path, **data):
    req = SimpleNamespace(
        method="POST",
        content_type="application/json",
        content_length=128,
        json=AsyncMock(return_value=data),
    )
    response = await rig.provider.handle_page_request(req, path)
    return response.status, json.loads(response.text)


@pytest.fixture
async def live(monkeypatch):
    rig = make_rig(monkeypatch)
    await rig.provider.handle_async_init()
    rig.provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    rig.provider.mass.create_task = lambda coro, **_: asyncio.create_task(coro)
    yield rig
    await rig.provider.unload()


async def test_live_stages_arrive_before_reply_without_extra_aiassist(live, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def chat(*_, on_progress, **__):
        on_progress(("正在理解听歌偏好",), 1000, False)
        entered.set()
        await release.wait()
        on_progress(("正在挑选曲目",), 2000, False)
        return Program("session", (Song(42, "Song"),), "《Song》", ("正在挑选曲目",))

    buddy = SimpleNamespace(chat=AsyncMock(side_effect=chat))
    monkeypatch.setattr(live.module, "build_client", lambda _: buddy)
    live.provider._sync_program_queue = AsyncMock()
    status, start = await request(live, "chat/start", account_id="qq-test", message="推荐歌曲")
    assert status == 200
    await asyncio.wait_for(entered.wait(), 1)
    status, pending = await request(live, "chat/poll", turn=start["turn"], cursor=0)
    assert status == 200 and "result" not in pending
    assert pending["chunks"][0]["agentState"]["agentStateText"] == "正在理解听歌偏好"
    assert not any(c["isLastChunk"] for c in pending["chunks"])
    release.set()
    await live.provider._chat_runs["alice"].task
    _, final = await request(live, "chat/poll", turn=start["turn"], cursor=1)
    assert final["result"]["reply"] == "《Song》" and final["chunks"][-1]["isLastChunk"] == 1
    assert final["chunks"][0]["agentState"]["agentStateText"] == "正在挑选曲目"
    buddy.chat.assert_awaited_once()


@pytest.mark.parametrize(
    "exception", [MusicBuddyError("upstream failed"), ValueError("unexpected")]
)
async def test_failed_run_ends_polling(live, monkeypatch, exception):
    monkeypatch.setattr(
        live.module,
        "build_client",
        lambda _: SimpleNamespace(chat=AsyncMock(side_effect=exception)),
    )
    _, start = await request(live, "chat/start", account_id="qq-test", message="测试")
    await live.provider._chat_runs["alice"].task
    _, result = await request(live, "chat/poll", turn=start["turn"], cursor=0)
    assert result["error"]


async def test_abort_and_new_session_invalidate_old_run(live, monkeypatch):
    entered = asyncio.Event()

    async def chat(*_, **__):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(live.module, "build_client", lambda _: SimpleNamespace(chat=chat))
    _, first = await request(live, "chat/start", account_id="qq-test", message="测试")
    await entered.wait()
    assert (await request(live, "chat/start", account_id="qq-test", message="重复"))[0] == 400
    assert (await request(live, "chat/abort", turn=first["turn"]))[0] == 200
    _, second = await request(
        live, "chat/start", account_id="qq-test", message="新对话", new_session=True
    )
    assert first["turn"] != second["turn"]
    assert (await request(live, "chat/poll", turn=first["turn"], cursor=0))[0] == 410


def test_chunk_buffer_is_bounded_and_replacements_reset_stages():
    run = ChatRun("account", "queue")
    run.progress(("old",), 10)
    run.progress(("old",), 11)
    assert len(run.chunks) == 1
    run.progress(("new",), 12, True)
    assert run.chunks[1]["msgType"] == 1001 and run.stages == {"new"}
    for i in range(256):
        run.append(text=str(i))
    assert len(run.chunks) == 128 and run.sequence == 259


async def test_pending_poll_waits_and_wakes_for_a_stage_or_error():
    run = ChatRun("account", "queue")
    waiting = asyncio.create_task(run.wait(0))
    await asyncio.sleep(0)
    assert not waiting.done()
    run.progress(("Public stage",), 100)
    await asyncio.wait_for(waiting, 0.1)
    waiting = asyncio.create_task(run.wait(1))
    await asyncio.sleep(0)
    run.fail("Cancelled")
    await asyncio.wait_for(waiting, 0.1)
    assert run.poll(1)["error"] == "Cancelled"
