"""QQ Music's MusicBuddy program and narration protocol."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from time import monotonic
from typing import Any
from uuid import uuid4

ASSISTANT_MODULE = "music.aiAssistant.AiAssistantCtrlCenter"
NARRATION_MODULE = "music.modio.ModioSong"
WEATHER_MODULE = "music.modio.ModioWeather"
COMPANION_MODULE = "music.modio.ModioCompanion"
MUSIC_CONTENT = re.compile(r'<music-content\b[^>]*\bdata="([^"]*)"[^>]*/>')
MAX_POLL_SECONDS = 30
POLL_INTERVAL = 0.5
MAX_TRACKS = 8
SCENES = frozenset({"work", "relax", "sleep", "exercise", "travel"})

Call = Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]]


class MusicBuddyError(Exception):
    """MusicBuddy refused the operation or returned an unusable response."""


@dataclass(frozen=True)
class Song:
    """A catalog reference returned by MusicBuddy."""

    id: int
    title: str


@dataclass(frozen=True)
class Program:
    """Songs and reply text from one MusicBuddy turn."""

    session_id: str
    songs: tuple[Song, ...]
    reply: str
    progress: tuple[str, ...] = ()


@dataclass(frozen=True)
class Narration:
    """The native voice segments in playback order and their expiry."""

    text: str
    urls: tuple[str, ...]
    expires_at: float


def _object(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MusicBuddyError(f"Invalid MusicBuddy {field}")
    return value


def _check_code(payload: dict[str, Any], key: str, operation: str) -> None:
    code = payload.get(key, 0)
    if type(code) is not int:
        raise MusicBuddyError(f"Invalid MusicBuddy {operation} result code")
    if code != 0:
        raise MusicBuddyError(f"MusicBuddy {operation} failed (code {code})")


def _song_marker(encoded: str) -> tuple[Song, ...]:
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        result = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
    except (binascii.Error, ValueError) as err:
        raise MusicBuddyError("MusicBuddy returned a malformed song marker") from err
    return _songs_from_content(_object(result, "song marker"))


def _songs_from_content(content: dict[str, Any]) -> tuple[Song, ...]:
    if content.get("type", 0) not in (0, "0"):
        return ()
    items = content.get("items")
    if items is None:
        return ()
    if not isinstance(items, list):
        raise MusicBuddyError("MusicBuddy returned an invalid song item list")
    songs: list[Song] = []
    for value in items:
        item = _object(value, "song entry")
        for song_id in (item.get("itemId"), item.get("ID")):
            if (type(song_id) is int and song_id > 0) or (
                isinstance(song_id, str)
                and song_id.isascii()
                and song_id.isdecimal()
                and len(song_id) <= 19
                and int(song_id) > 0
            ):
                title = item.get("mainText")
                songs.append(Song(int(song_id), title if isinstance(title, str) else ""))
                break
    return tuple(songs)


class MusicBuddy:
    """Run MusicBuddy's normal business operations on a supplied QQ client."""

    def __init__(self, call: Call) -> None:
        self._call = call

    async def chat(
        self,
        session_id: str | None,
        prompt: str,
        *,
        current_song_id: int = 0,
        limit: int = 2,
        scene: str = "",
    ) -> Program:
        """Send a turn and consume its chunks in order."""
        if not prompt.strip():
            raise MusicBuddyError("Enter a message for MusicBuddy")
        if not 1 <= limit <= MAX_TRACKS or current_song_id < 0:
            raise MusicBuddyError(f"Use 1 to {MAX_TRACKS} tracks and a nonnegative song ID")
        try:
            async with asyncio.timeout(MAX_POLL_SECONDS):
                client_key = str(uuid4())
                hint_payload = (
                    json.dumps({"scene_mode": scene, "userMsgClientKey": client_key})
                    if scene in SCENES
                    else ""
                )
                params = {
                    "userMsgText": prompt,
                    "userMsgClientKey": client_key,
                    "hintPayload": hint_payload,
                    "clientState": {"currentSongID": current_song_id},
                }
                if session_id:
                    params["sessionID"] = session_id
                response = await self._call(ASSISTANT_MODULE, "AiAssist", params)
                _check_code(response, "retCode", "request")
                message = _object(response.get("respMsg"), "reply")
                if message.get("isLastChunk") == 1:
                    songs, reply = _parse_reply(_chunk_text(message), _chunk_songs(message))
                    progress = _chunk_progress(message)
                else:
                    message_id = message.get("msgId")
                    if not isinstance(message_id, str) or not message_id:
                        raise MusicBuddyError("MusicBuddy did not issue a reply message ID")
                    songs, reply, progress = await self._poll(message_id, message)
        except TimeoutError as err:
            raise MusicBuddyError("MusicBuddy did not complete its reply in time") from err

        returned_session = response.get("sessionID", session_id)
        if not isinstance(returned_session, str) or not returned_session:
            raise MusicBuddyError("MusicBuddy did not return a usable session ID")
        return Program(returned_session, songs[:limit], reply, progress)

    async def _poll(
        self, message_id: str, initial: dict[str, Any]
    ) -> tuple[tuple[Song, ...], str, tuple[str, ...]]:
        text = _chunk_text(initial)
        initial_index = initial.get("chunkIdx")
        seen_index = (
            initial_index if text and type(initial_index) is int and initial_index >= 0 else -1
        )
        cursor = max(0, seen_index)
        fragments = [text] if text else []
        songs = list(_chunk_songs(initial))
        progress = list(_chunk_progress(initial))
        while True:
            response = await self._call(
                ASSISTANT_MODULE,
                "PollMessageChunk",
                {"msgID": message_id, "lastChunkIdx": cursor, "abortReason": 0, "appEntrance": 0},
            )
            status = response.get("retCode")
            if type(status) is not int:
                raise MusicBuddyError("Invalid MusicBuddy poll result code")
            # QQ uses 0 when the reply is still pending and 1 for available chunks.
            if status == 0:
                await asyncio.sleep(POLL_INTERVAL)
                continue
            if status != 1:
                raise MusicBuddyError(f"MusicBuddy poll failed (code {status})")
            messages = response.get("respMsg")
            if not isinstance(messages, list) or not messages:
                raise MusicBuddyError("MusicBuddy returned an invalid chunk list")
            for raw_chunk in messages:
                chunk = _object(raw_chunk, "chunk")
                index = chunk.get("chunkIdx")
                text = _chunk_text(chunk)
                final = chunk.get("isLastChunk", False)
                if type(index) is not int or index < 0 or final not in (0, 1):
                    raise MusicBuddyError("MusicBuddy returned invalid chunk metadata")
                if index > seen_index:
                    fragments.append(text)
                    songs.extend(_chunk_songs(chunk))
                    progress.extend(_chunk_progress(chunk))
                    seen_index = cursor = index
                if final and index >= cursor:
                    tracks, reply = _parse_reply("".join(fragments), songs)
                    return tracks, reply, tuple(dict.fromkeys(progress))
            await asyncio.sleep(POLL_INTERVAL)

    async def weather(self, city: str) -> dict[str, str]:
        """Read the same weather fields used by the original MusicBuddy panel."""
        try:
            async with asyncio.timeout(10):
                response = await self._call(WEATHER_MODULE, "GetWeather", {"CityName": city})
        except TimeoutError as err:
            raise MusicBuddyError("天气服务响应超时。") from err
        _check_code(response, "code", "weather")
        payload = _object(response.get("rsp", response), "weather data")
        fields = ("AreaName", "Phenomena", "Temperature", "PhenomenaIcon")
        return {key: payload[key] for key in fields if isinstance(payload.get(key), str)}

    async def companion(self, operation: str, cursor: str = "") -> dict[str, Any]:
        """Read the companion configuration and diary using the connected QQ source."""
        operations = {
            "config": ("GetCompanionConfig", {"configVersion": ""}),
            "songs": ("GetCompanionSongHistory", {"count": 30}),
            "story": ("GetCompanionStory", {"cursor": cursor, "count": 10}),
        }
        if operation not in operations:
            raise MusicBuddyError("Unknown companion operation")
        method, params = operations[operation]
        try:
            async with asyncio.timeout(10):
                response = await self._call(COMPANION_MODULE, method, params)
        except TimeoutError as err:
            raise MusicBuddyError("陪伴内容请求超时。") from err
        _check_code(response, "code", "companion")
        return _object(response.get("rsp", response), "companion data")

    async def narration(self, session_id: str, song_id: int, timbre_id: str) -> Narration:
        """Resolve existing QQ narration for one MusicBuddy recommendation."""
        try:
            async with asyncio.timeout(MAX_POLL_SECONDS):
                response = await self._call(
                    NARRATION_MODULE,
                    "GetSongTTS",
                    {"session_id": session_id, "songid": song_id, "timbre_id": timbre_id},
                )
        except TimeoutError as err:
            raise MusicBuddyError("MusicBuddy narration timed out") from err

        _check_code(response, "code", "narration")
        payload = _object(response["data"], "narration data") if "data" in response else response
        _check_code(payload, "code", "narration")
        voices = payload.get("voices", [])
        ttl = payload.get("url_ttl", 0)
        text = payload.get("text", "")
        if (
            not isinstance(text, str)
            or not isinstance(voices, list)
            or not all(isinstance(voice, str) and voice for voice in voices)
            or type(ttl) is not int
            or ttl < 0
        ):
            raise MusicBuddyError("MusicBuddy returned invalid narration data")
        return Narration(text, tuple(voices) if ttl > 0 else (), monotonic() + ttl)


def _chunk_text(chunk: dict[str, Any]) -> str:
    text = chunk.get("text", "")
    if text == "":
        text = chunk.get("textAtEnd", "")
    if not isinstance(text, str):
        raise MusicBuddyError("MusicBuddy returned invalid chunk text")
    return text


def _chunk_songs(chunk: dict[str, Any]) -> tuple[Song, ...]:
    content = chunk.get("musicContent")
    if content is None:
        return ()
    return _songs_from_content(_object(content, "music content"))


def _chunk_progress(chunk: dict[str, Any]) -> tuple[str, ...]:
    state = chunk.get("agentState")
    if not isinstance(state, dict):
        return ()
    text = state.get("agentStateText")
    return (text.strip(),) if isinstance(text, str) and text.strip() else ()


def _parse_reply(text: str, structured_songs: Iterable[Song]) -> tuple[tuple[Song, ...], str]:
    songs: dict[int, Song] = {}
    for song in structured_songs:
        songs.setdefault(song.id, song)
    for marker in MUSIC_CONTENT.finditer(text):
        for song in _song_marker(marker[1]):
            songs.setdefault(song.id, song)
    return tuple(songs.values()), MUSIC_CONTENT.sub("", text).strip()
