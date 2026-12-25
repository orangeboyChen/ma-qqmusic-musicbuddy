"""Account-scoped QQ favorites, using the connected source's existing SDK."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any

from .client import MusicBuddyError


class Favorites:
    """Coalesce library reads; never turn an incomplete/failed read into unliked state."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str], tuple[float, set[tuple[int, int]]]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def _key(account: Any) -> tuple[str, str]:
        return account.instance_id, str(account._musicid)

    async def read(self, account: Any) -> set[tuple[int, int]]:
        async with self._locks.setdefault(account.instance_id, asyncio.Lock()):
            key = self._key(account)
            cached = self._cache.get(key)
            if cached and cached[0] > monotonic():
                return set(cached[1])
            async with asyncio.timeout(20):
                euin = await account._ensure_user_euin()
                songs: set[tuple[int, int]] = set()
                count = 0
                for page in range(1, 501):
                    result = await account._run_with_session(
                        account._qq_user.get_fav_song(euin, page=page, num=100)
                    )
                    songs.update((song.id, song.type) for song in result.songs)
                    count += len(result.songs)
                    if count >= result.total:
                        break
                    if not result.songs:
                        raise MusicBuddyError("QQ 音乐收藏列表不完整。请重试。")
                else:
                    raise MusicBuddyError("QQ 音乐收藏列表过大。未能完成读取。")
            # Drop snapshots from older logins on this source.
            self._cache = {k: v for k, v in self._cache.items() if k[0] != key[0]}
            self._cache[key] = monotonic() + 120, songs
            return set(songs)

    async def write(self, account: Any, song: tuple[int, int], favorite: bool) -> None:
        async with self._locks.setdefault(account.instance_id, asyncio.Lock()):
            key = self._key(account)
            operation = (
                account._qq_songlist.like_song if favorite else account._qq_songlist.unlike_song
            )
            async with asyncio.timeout(15):
                ok = await account._run_with_session(operation([song]))
            if not ok:
                raise MusicBuddyError("QQ 音乐未能更新收藏。请重试。")
            if cached := self._cache.get(key):
                if favorite:
                    cached[1].add(song)
                else:
                    cached[1].discard(song)
