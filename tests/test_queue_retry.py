"""Queue retries use synthetic metadata and never contact a playback device."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from music_assistant_models.enums import PlaybackState

from qqmusic_musicbuddy.client import MusicBuddyError, Program, Song

from .harness import make_rig


@pytest.fixture
async def playing(monkeypatch):
    rig = make_rig(monkeypatch)
    await rig.provider.handle_async_init()
    rig.provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    rig.program = Program("session", (Song(42, "First"), Song(13, "Second")), "Recommended")
    rig.provider._stations["speaker"]["session"] = rig.program.session_id
    rig.provider._tracks = AsyncMock(
        return_value=[
            (song.id, SimpleNamespace(item_id=str(song.id))) for song in rig.program.songs
        ]
    )
    monkeypatch.setattr(rig.module, "QUEUE_SYNC_BACKOFF", 0)
    return rig


async def sync(rig):
    await rig.provider._sync(rig.queues.get("speaker"), rig.user, rig.account, rig.program)


def applied(rig, *, playing):
    items = rig.queues.items("speaker")
    for item, song in zip(items, rig.program.songs, strict=True):
        item.media_item.provider_mappings[0].provider_instance = "qq-test"
        item.media_item.provider_mappings[0].item_id = str(song.id)
    queue = rig.queues.get("speaker")
    queue.state = PlaybackState.PLAYING if playing else PlaybackState.IDLE
    return items


async def test_metadata_timeout_retries_same_recommendation_and_starts_in_order(playing):
    resolved = playing.provider._tracks.return_value
    playing.provider._tracks.side_effect = [TimeoutError(), resolved]
    await sync(playing)
    assert playing.provider._tracks.await_count == 2
    playing.queues.play_media.assert_awaited_once()
    assert [track.item_id for track in playing.queues.play_media.await_args.args[1]] == ["42", "13"]


async def test_play_timeout_before_mutation_reuses_metadata(playing):
    playing.queues.play_media.side_effect = [TimeoutError(), None]
    await sync(playing)
    playing.provider._tracks.assert_awaited_once()
    assert playing.queues.play_media.await_count == 2


@pytest.mark.parametrize("started", [False, True])
async def test_timeout_after_queue_applied_does_not_replace_twice(playing, started):
    async def replace(*args, **kwargs):
        applied(playing, playing=started)
        raise TimeoutError

    playing.queues.play_media.side_effect = replace
    await sync(playing)
    playing.queues.play_media.assert_awaited_once()
    assert playing.queues.play_index.await_count == (0 if started else 1)


@pytest.mark.parametrize("change", ["player", "switch", "session", "queue"])
async def test_retry_drops_result_after_user_changes_context(playing, monkeypatch, change):
    original_sleep = asyncio.sleep

    async def backoff(_delay):
        if change == "player":
            monkeypatch.setattr(playing.provider, "_same_queue", lambda _: False)
        elif change == "switch":
            playing.provider._stations["speaker"]["enabled"] = False
        elif change == "session":
            playing.provider._stations["speaker"]["session"] = "new-session"
        else:
            playing.queues.items("speaker")[0].queue_item_id = "user-selection"
        await original_sleep(0)

    playing.queues.play_media.side_effect = TimeoutError
    monkeypatch.setattr(playing.module.asyncio, "sleep", backoff)
    with pytest.raises(MusicBuddyError):
        await sync(playing)
    playing.queues.play_media.assert_awaited_once()


async def test_metadata_lookup_is_actually_cancelled_and_bounded(playing, monkeypatch):
    cancelled = []

    async def slow(*_args):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    monkeypatch.setattr(playing.module, "QUEUE_SYNC_TIMEOUT", 0.01)
    playing.provider._tracks.side_effect = slow
    with pytest.raises(TimeoutError):
        await sync(playing)
    assert len(cancelled) == 3
    playing.queues.play_media.assert_not_awaited()


async def test_permanent_error_and_task_cancellation_are_not_retried(playing):
    playing.queues.play_media.side_effect = MusicBuddyError("Unavailable")
    with pytest.raises(MusicBuddyError, match="Unavailable"):
        await sync(playing)
    playing.queues.play_media.assert_awaited_once()
    playing.queues.play_media.reset_mock(side_effect=True)
    playing.queues.play_media.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await sync(playing)
    playing.queues.play_media.assert_awaited_once()


async def test_chat_does_not_resubmit_ai_turn_when_queue_retries_exhausted(playing, monkeypatch):
    buddy = SimpleNamespace(chat=AsyncMock(return_value=playing.program))
    monkeypatch.setattr(playing.module, "build_client", lambda _: buddy)
    playing.queues.play_media.side_effect = TimeoutError
    conversation = playing.module.Conversation()
    result = await playing.provider._chat(
        playing.user,
        conversation,
        {"account_id": "qq-test", "message": "Recommend", "sync_queue": True},
    )
    assert result["reply"] == "Recommended" and len(result["songs"]) == 2
    assert "多次超时" in result["queue_error"]
    assert playing.queues.play_media.await_count == 3
    buddy.chat.assert_awaited_once()


async def test_final_timeout_is_success_when_player_already_started(playing):
    calls = 0

    async def replace(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            applied(playing, playing=True)
        raise TimeoutError

    playing.queues.play_media.side_effect = replace
    await sync(playing)
    assert calls == 3
    playing.queues.play_index.assert_not_awaited()
