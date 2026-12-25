"""Narrate synthetic external tracks without replacing them or fetching their audio."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from music_assistant_models.enums import PlaybackState

from qqmusic_musicbuddy.client import MusicBuddyError, Narration

from .harness import make_rig
from .test_matching import track


@pytest.fixture
async def external(monkeypatch):
    rig = make_rig(monkeypatch)
    provider = rig.provider
    await provider.handle_async_init()
    provider.logger = Mock()
    queue = rig.queues.get("speaker")
    original = queue.current_item
    source = track()
    source.provider_mappings = [
        SimpleNamespace(
            provider_instance="spotify-test",
            provider_domain="spotify",
            item_id="spotify-id",
            available=True,
        )
    ]
    source.provider = "spotify-test"
    source.metadata = SimpleNamespace(lyrics="Existing source lyrics")
    original.media_item = source
    original.duration = 180
    provider._toggle(rig.user, {"account_id": "qq-test", "enabled": True})
    station = provider._stations["speaker"]
    station["session"] = "session"
    provider.mass.create_task = asyncio.create_task
    provider.mass.webserver = SimpleNamespace(
        auth=SimpleNamespace(get_user=AsyncMock(return_value=rig.user))
    )
    rig.account.search = AsyncMock(return_value=SimpleNamespace(tracks=[track()]))
    rig.account._resolve_song_id = AsyncMock(return_value=2000)
    buddy = SimpleNamespace(
        prepare_song=AsyncMock(),
        song_text=AsyncMock(return_value="QQ introduction"),
        narration=AsyncMock(
            return_value=Narration("QQ introduction", ("https://media.qq.com/existing.mp3",), 100)
        ),
    )
    monkeypatch.setattr(rig.module, "build_client", lambda _: buddy)
    provider._decode = AsyncMock(return_value=bytes(480))
    provider._mixer = SimpleNamespace(
        active={"speaker": {1}},
        wait_active=AsyncMock(return_value=True),
        play=AsyncMock(),
        close=Mock(),
    )
    queue.state = PlaybackState.PLAYING
    yield SimpleNamespace(**vars(rig), queue=queue, original=original, station=station, buddy=buddy)
    await provider.unload()


@pytest.mark.parametrize("domain", ["spotify", "filesystem_local", "ytmusic"])
async def test_other_sources_receive_qq_voice_without_changing_playback(external, domain):
    p = external.provider
    original = external.original
    original.media_item.provider_mappings[0].provider_domain = domain
    original.media_item.provider_mappings[0].provider_instance = domain + "-test"
    before = deepcopy(vars(original))
    p._observe("speaker")
    await p._speaking["speaker"]
    external.account.search.assert_awaited_once()
    assert external.account.search.await_args.args[0] == "Synthetic Song Example Artist"
    external.account._resolve_song_id.assert_awaited_once_with("qq-mid")
    external.buddy.prepare_song.assert_awaited_once_with("session", 2000)
    external.buddy.narration.assert_awaited_once_with("session", 2000, "timbre_luming")
    p._mixer.play.assert_awaited_once_with("speaker", original.queue_item_id, bytes(480))
    assert vars(original) == before
    assert external.queue.current_item is original
    external.queues.play_media.assert_not_awaited()
    external.queues.play_index.assert_not_awaited()
    assert not p._needs_refill(external.queue, external.station)


@pytest.mark.parametrize("switch", ["voice", "buddy"])
async def test_disabled_switches_do_not_search_or_prepare_other_sources(external, switch):
    p = external.provider
    if switch == "voice":
        p._set_voice(external.user, None)
    else:
        p._toggle(external.user, {"account_id": "qq-test", "enabled": False})
    p._observe("speaker")
    await p._current_text(external.user)
    external.account.search.assert_not_awaited()
    external.buddy.prepare_song.assert_not_awaited()
    external.buddy.narration.assert_not_awaited()


async def test_caption_and_voice_share_match_and_preparation(external):
    p = external.provider
    contexts = await asyncio.gather(
        *[p._context(external.station, external.original) for _ in range(3)]
    )
    assert all(song_id == 2000 for _, song_id in contexts)
    await p._current_text(external.user)
    external.account.search.assert_awaited_once()
    external.buddy.prepare_song.assert_awaited_once_with("session", 2000)
    external.buddy.song_text.assert_awaited_once_with("session", 2000)
    assert p._descriptions["speaker"] == (external.original.queue_item_id, "QQ introduction")


async def test_unmatched_tracks_are_cached_without_requesting_voice(external):
    p = external.provider
    external.account.search.return_value = SimpleNamespace(tracks=[track(artist="Wrong Artist")])
    for _ in range(2):
        with pytest.raises(MusicBuddyError, match="No reliable"):
            await p._context(external.station, external.original)
    external.account.search.assert_awaited_once()
    external.buddy.prepare_song.assert_not_awaited()
    external.account._resolve_song_id.assert_not_awaited()
    for key, (_, song_id) in p._song_matches.items():
        p._song_matches[key] = 0, song_id
    with pytest.raises(MusicBuddyError):
        await p._context(external.station, external.original)
    assert external.account.search.await_count == 2


@pytest.mark.parametrize(
    "change", ["track", "voice", "buddy", "session", "account", "access", "pause"]
)
async def test_slow_match_is_discarded_after_playback_or_settings_change(external, change):
    p = external.provider
    started, release = asyncio.Event(), asyncio.Event()

    async def search(*_, **__):
        started.set()
        await release.wait()
        return SimpleNamespace(tracks=[track()])

    external.account.search.side_effect = search
    p._observe("speaker")
    speech = p._speaking["speaker"]
    await started.wait()
    if change == "track":
        external.queue.current_item = SimpleNamespace(queue_item_id="another-track")
    elif change == "voice":
        p._selected_voices[external.user.user_id] = None
    elif change == "buddy":
        external.station["enabled"] = False
    elif change == "session":
        external.station["session"] = "new-session"
    elif change == "account":
        external.station["account"] = "another-account"
    elif change == "access":
        p._can_control = lambda *_: False
    elif change == "pause":
        external.queue.state = PlaybackState.PAUSED
    release.set()
    await speech
    external.buddy.prepare_song.assert_not_awaited()
    external.buddy.narration.assert_not_awaited()
    p._mixer.play.assert_not_awaited()


async def test_qq_generation_retries_without_a_new_queue_event(external, monkeypatch):
    p = external.provider
    monkeypatch.setattr(external.module, "NARRATION_RETRY_INTERVAL", 0)
    external.buddy.narration.side_effect = [
        Narration("Preparing", (), 0),
        Narration("Ready", ("https://media.qq.com/existing.mp3",), 100),
    ]
    p._observe("speaker")
    await p._speaking["speaker"]
    assert p._last_spoken["speaker"] == (external.original.queue_item_id, "timbre_luming")
    assert external.buddy.narration.await_count == 2
    external.account.search.assert_awaited_once()
    external.buddy.prepare_song.assert_awaited_once()
    p._mixer.play.assert_awaited_once()


async def test_unload_cancels_shared_matching_jobs(external):
    p = external.provider
    started = asyncio.Event()

    async def search(*_, **__):
        started.set()
        await asyncio.Event().wait()

    external.account.search.side_effect = search
    p._observe("speaker")
    await started.wait()
    await p.unload()
    assert not p._match_tasks and not p._intro_tasks


async def test_thirty_quick_skips_narrate_only_the_final_track(external):
    p = external.provider
    p._context = AsyncMock(return_value=(external.buddy, 2000))
    ready = asyncio.Event()
    entered = asyncio.Queue()

    async def narration(*_):
        entered.put_nowait(True)
        await ready.wait()
        return external.buddy.narration.return_value

    external.buddy.narration.side_effect = narration
    tasks = []
    for index in range(30):
        item = deepcopy(external.original)
        item.queue_item_id = f"rapid-track-{index}"
        external.queue.current_item = item
        p._observe("speaker")
        tasks.append(p._speaking["speaker"])
        await asyncio.wait_for(entered.get(), 1)
    ready.set()
    await tasks[-1]
    await asyncio.gather(*tasks[:-1], return_exceptions=True)
    assert all(task.cancelled() for task in tasks[:-1])
    p._mixer.play.assert_awaited_once_with("speaker", "rapid-track-29", bytes(480))
    assert p._last_spoken["speaker"] == ("rapid-track-29", "timbre_luming")
    external.queues.play_index.assert_not_awaited()


async def test_stale_stream_wait_cannot_reopen_old_track(external):
    p = external.provider
    started, release = asyncio.Event(), asyncio.Event()

    async def wait_active(*_):
        if not started.is_set():
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return False
        return True

    p._mixer.wait_active.side_effect = wait_active
    p._observe("speaker")
    old = p._speaking["speaker"]
    await started.wait()
    item = deepcopy(external.original)
    item.queue_item_id = "new-track"
    external.queue.current_item = item
    p._observe("speaker")
    latest = p._speaking["speaker"]
    await latest
    release.set()
    await old
    external.queues.play_index.assert_not_awaited()
    p._mixer.play.assert_awaited_once_with("speaker", "new-track", bytes(480))
    assert p._last_spoken["speaker"][0] == "new-track"


async def test_late_old_match_failure_cannot_throttle_latest_track(external):
    p = external.provider
    entered, release = asyncio.Event(), asyncio.Event()
    current_context = p._context

    async def context(station, target):
        if target.queue_item_id == external.original.queue_item_id:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            raise external.module.NoNarrationMatch("Stale unmatched track")
        return await current_context(station, target)

    p._context = context
    p._observe("speaker")
    old = p._speaking["speaker"]
    await entered.wait()
    item = deepcopy(external.original)
    item.queue_item_id = "final-track"
    external.queue.current_item = item
    p._observe("speaker")
    await p._speaking["speaker"]
    release.set()
    await old
    assert "speaker" not in p._speech_retry
    assert p._last_spoken["speaker"][0] == "final-track"
