"""Background continuation with synthetic QQ replies and MA queue events."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from music_assistant_models.enums import PlaybackState, QueueOption

from qqmusic_musicbuddy.client import MusicBuddyError, Program, Song

from .harness import make_rig


@pytest.fixture
async def playing(monkeypatch):
    rig = make_rig(monkeypatch)
    provider = rig.provider
    await provider.handle_async_init()
    provider.logger = Mock()
    queue = rig.queues.get("speaker")
    entries = []
    for index in range(6):
        item = deepcopy(queue.current_item)
        item.queue_item_id = f"item-{index}"
        mapping = item.media_item.provider_mappings[0]
        mapping.provider_instance = "qq-test"
        mapping.item_id = f"mid-{index}"
        entries.append(item)
    rig.queues.items = lambda _, limit=500, offset=0: entries[offset : offset + limit]
    queue.items = len(entries)
    queue.current_index = 2
    queue.current_item = entries[2]
    queue.state = PlaybackState.PLAYING
    provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    provider._selected_voices[rig.user.user_id] = None
    station = provider._stations["speaker"]
    station.update(session="session", songs={f"mid-{i}": i + 100 for i in range(6)}, scene="relax")
    provider.mass.create_task = asyncio.create_task
    provider.mass.webserver = SimpleNamespace(
        auth=SimpleNamespace(get_user=AsyncMock(return_value=rig.user))
    )
    buddy = SimpleNamespace(
        continue_program=AsyncMock(
            return_value=Program(
                "session",
                (
                    Song(102, "Existing"),
                    Song(200, "Next"),
                    Song(200, "Duplicate"),
                    Song(201, "Another"),
                ),
                "已补充接下来要听的歌。",
                ("正在挑选下一段歌曲",),
                "continue-user",
                "continue-assistant",
            )
        )
    )
    monkeypatch.setattr(rig.module, "build_client", lambda _: buddy)
    provider._tracks = AsyncMock(
        return_value=[
            (102, SimpleNamespace(item_id="mid-2")),
            (200, SimpleNamespace(item_id="new-1")),
            (200, SimpleNamespace(item_id="new-1")),
            (201, SimpleNamespace(item_id="new-2")),
        ]
    )
    yield SimpleNamespace(**vars(rig), queue=queue, entries=entries, station=station, buddy=buddy)
    await provider.unload()


async def test_low_watermark_refills_once_without_page_or_voice(playing):
    p = playing.provider
    original = playing.queue.current_item
    p._observe("speaker")
    task = p._refilling["speaker"]
    for _ in range(20):
        await p._queue_event(SimpleNamespace(object_id="speaker"))
    assert p._refilling["speaker"] is task
    await task
    playing.buddy.continue_program.assert_awaited_once()
    args, kwargs = playing.buddy.continue_program.await_args
    assert args == ("session", 102)
    assert kwargs["context"]["scene_mode"] == "relax"
    assert kwargs["context"]["current_track"]["song_id"] == 102
    args, kwargs = playing.queues.play_media.await_args
    assert args[0] == "speaker" and [t.item_id for t in args[1]] == ["new-1", "new-2"]
    assert kwargs == {"option": QueueOption.ADD, "shuffle": False}
    assert playing.queue.current_item is original
    playing.queues.play_index.assert_not_awaited()
    assert playing.station["songs"]["new-1"] == 200
    assert playing.station["songs"]["mid-2"] == 102
    assert p._conversations["alice"].program.reply == "已补充接下来要听的歌。"
    assert p._dialog_revisions["alice"]["qq-test"] == p._conversations["alice"].turn
    assert not p._refilling
    p._observe("speaker")
    assert playing.buddy.continue_program.await_count == 1


@pytest.mark.parametrize(
    "condition", ["full", "paused", "disabled", "unavailable", "empty", "foreign"]
)
async def test_no_refill_without_eligible_playback(playing, condition):
    if condition == "full":
        playing.queue.current_index = 1
    elif condition == "paused":
        playing.queue.state = PlaybackState.PAUSED
    elif condition == "disabled":
        playing.station["enabled"] = False
    elif condition == "unavailable":
        playing.queue.available = False
    elif condition == "empty":
        playing.queue.current_item = None
    elif condition == "foreign":
        playing.queue.current_item.media_item.provider_mappings[
            0
        ].provider_instance = "another-account"
    playing.provider._observe("speaker")
    assert not playing.provider._refilling
    playing.buddy.continue_program.assert_not_awaited()


@pytest.mark.parametrize(
    "change", ["session", "disabled", "paused", "clear", "permissions", "unload"]
)
async def test_inflight_result_cannot_modify_changed_queue(playing, change):
    ready, release = asyncio.Event(), asyncio.Event()
    response = playing.buddy.continue_program.return_value

    async def reply(*_, **__):
        ready.set()
        await release.wait()
        return response

    playing.buddy.continue_program.side_effect = reply
    p = playing.provider
    p._observe("speaker")
    task = p._refilling["speaker"]
    await ready.wait()
    if change == "session":
        playing.station["session"] = "new-chat-session"
    elif change == "disabled":
        p._toggle(playing.user, {"account_id": "qq-test", "enabled": False})
    elif change == "paused":
        playing.queue.state = PlaybackState.PAUSED
    elif change == "clear":
        playing.queue.current_item = None
    elif change == "permissions":
        p._can_control = lambda *_: False
    elif change == "unload":
        await p.unload()
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    playing.queues.play_media.assert_not_awaited()
    assert not p._dialog_revisions


async def test_failed_and_empty_continuations_are_throttled_and_retryable(playing):
    p = playing.provider
    playing.buddy.continue_program.side_effect = MusicBuddyError("Temporary failure")
    p._observe("speaker")
    await p._refilling["speaker"]
    for _ in range(20):
        p._observe("speaker")
    assert playing.buddy.continue_program.await_count == 1
    playing.buddy.continue_program.side_effect = None
    playing.buddy.continue_program.return_value = Program("session", (), "")
    p._refill_retry["speaker"] = 0
    p._observe("speaker")
    await p._refilling["speaker"]
    assert playing.buddy.continue_program.await_count == 2
    playing.queues.play_media.assert_not_awaited()
    playing.provider._tracks.assert_not_awaited()
