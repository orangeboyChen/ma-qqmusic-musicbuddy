"""Read real favorites state through fake QQ SDK metadata; no media requests."""

import asyncio
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from music_assistant_models.enums import MediaType

from qqmusic_musicbuddy.client import MusicBuddyError
from qqmusic_musicbuddy.favorites import Favorites

from .harness import make_rig


@pytest.fixture
async def fav(monkeypatch):
    rig = make_rig(monkeypatch)
    await rig.provider.handle_async_init()
    source = rig.account
    source._musicid = "local-account"
    source._ensure_user_euin = AsyncMock(return_value="fixture-user")
    source._qq_user = SimpleNamespace(
        get_fav_song=AsyncMock(
            return_value=SimpleNamespace(songs=[SimpleNamespace(id=42, type=0)], total=1)
        )
    )
    source._qq_songlist = SimpleNamespace(
        like_song=AsyncMock(return_value=True), unlike_song=AsyncMock(return_value=True)
    )
    monkeypatch.setattr(rig.module, "has_scope", lambda *_: True)
    owners = ModuleType("music_assistant.helpers.provider_access")
    owners.source_owner = lambda *_: rig.user.user_id
    monkeypatch.setitem(sys.modules, owners.__name__, owners)
    yield rig


async def test_likes_loaded_paginated_and_coalesced(fav):
    source, store = fav.account, Favorites()
    source._qq_user.get_fav_song.side_effect = [
        SimpleNamespace(songs=[SimpleNamespace(id=42, type=0)], total=2),
        SimpleNamespace(songs=[SimpleNamespace(id=43, type=1)], total=2),
    ]
    results = await asyncio.gather(*(store.read(source) for _ in range(10)))
    assert all(result == {(42, 0), (43, 1)} for result in results)
    assert source._qq_user.get_fav_song.await_count == 2
    assert source._qq_user.get_fav_song.await_args.kwargs == {"page": 2, "num": 100}
    await store.write(source, (42, 0), False)
    assert await store.read(source) == {(43, 1)}
    source._qq_songlist.unlike_song.assert_awaited_once_with([(42, 0)])
    await store.write(source, (44, 0), True)
    assert (44, 0) in await store.read(source)
    source._qq_songlist.like_song.return_value = False
    with pytest.raises(MusicBuddyError):
        await store.write(source, (45, 0), True)
    assert (45, 0) not in await store.read(source)


async def test_incomplete_read_and_account_change_do_not_report_false(fav):
    store = Favorites()
    fav.account._qq_user.get_fav_song.return_value = SimpleNamespace(songs=[], total=1)
    with pytest.raises(MusicBuddyError):
        await store.read(fav.account)
    assert not store._cache
    fav.account._qq_user.get_fav_song.return_value.total = 0
    assert await store.read(fav.account) == set()
    fav.account._musicid = "another-login"
    await store.read(fav.account)
    assert fav.account._ensure_user_euin.await_count == 3


async def test_provider_preserves_order_and_resolves_qq_queue_mids(fav):
    p = fav.provider
    snapshot = p._player_snapshot()
    first = snapshot["tracks"][0]["id"]
    mapping = fav.queues.get("speaker").current_item.media_item.provider_mappings[0]
    mapping.provider_instance, mapping.item_id = "qq-test", "mid-42"
    fav.account._resolve_song_info_batch = AsyncMock(return_value={"mid-42": (42, 0)})
    args = {"account_id": "qq-test", "songs": [{"id": 43, "type": 0}, {"id": first, "type": -1}]}
    assert await p._favorite_request(fav.user, args) == {"state": [False, True]}
    assert await p._favorite_request(
        fav.user, {**args, "songs": args["songs"][1:], "favorite": False}
    ) == {"state": [False]}
    fav.account._qq_songlist.unlike_song.assert_awaited_once_with([(42, 0)])


async def test_write_scope_and_foreign_owner_rejected(fav, monkeypatch):
    args = {"account_id": "qq-test", "songs": [{"id": 42, "type": 0}], "favorite": True}
    monkeypatch.setattr(fav.module, "has_scope", lambda *_: False)
    with pytest.raises(MusicBuddyError, match="权限"):
        await fav.provider._favorite_request(fav.user, args)
    monkeypatch.setattr(fav.module, "has_scope", lambda *_: True)
    sys.modules["music_assistant.helpers.provider_access"].source_owner = lambda *_: "bob"
    with pytest.raises(MusicBuddyError, match="其他用户"):
        await fav.provider._favorite_request(fav.user, args)
    fav.account._qq_songlist.like_song.assert_not_awaited()


async def test_other_source_uses_callers_ma_favorite_and_clear_not_dislike(fav):
    p = fav.provider
    first = p._player_snapshot()["tracks"][0]["id"]
    media = fav.queues.get("speaker").current_item.media_item
    media.media_type, media.item_id, media.provider = MediaType.TRACK, "local-42", "library"
    p.mass.music = SimpleNamespace(
        set_item_favorite=AsyncMock(),
        get_item=AsyncMock(return_value=SimpleNamespace(favorite=True)),
    )
    args = {"account_id": "qq-test", "songs": [{"id": first, "type": -1}]}
    assert await p._favorite_request(fav.user, args) == {"state": [True]}
    await p._favorite_request(fav.user, {**args, "favorite": False})
    p.mass.music.set_item_favorite.assert_awaited_once_with(media, None)
