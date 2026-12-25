"""QQ Music's MusicBuddy program and narration protocol."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from time import monotonic, time
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

ASSISTANT_MODULE = "music.aiAssistant.AiAssistantCtrlCenter"
NARRATION_MODULE = "music.modio.ModioSong"
WEATHER_MODULE = "music.modio.ModioWeather"
COMPANION_MODULE = "music.modio.ModioCompanion"
MUSIC_CONTENT = re.compile(r'<music-content\b[^>]*\bdata="([^"]*)"[^>]*/>')
MAX_POLL_SECONDS = 30
POLL_INTERVAL = 0.5
MAX_TRACKS = 10
SCENES = frozenset({"work", "relax", "sleep", "exercise", "travel"})
CHAT_INTENTS = frozenset({"plan_today", "welcomeback"})

Call = Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]]
ProgressCallback = Callable[[tuple[str, ...], int, bool], None]


def history_key(session: str, message: str) -> str:
    """Give the view a stable local identifier without exposing QQ message ids."""
    return "mb-history-" + uuid5(NAMESPACE_URL, session + ":" + message).hex


class MusicBuddyError(Exception):
    """MusicBuddy refused the operation or returned an unusable response."""


@dataclass(frozen=True)
class Song:
    """A catalog reference returned by MusicBuddy."""

    id: int
    title: str
    type: int = 0

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, **({"type": self.type} if self.type else {})}


@dataclass(frozen=True)
class Program:
    """Songs and reply text from one MusicBuddy turn."""

    session_id: str
    songs: tuple[Song, ...]
    reply: str
    progress: tuple[str, ...] = ()
    user_message_id: str = ""
    assistant_message_id: str = ""
    thinking_started_ms: int = 0
    answer_started_ms: int = 0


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
                audio = item.get("audio_play_list") or {}
                info = audio.get("info") if isinstance(audio, dict) else None
                info = info or item.get("songData") or item.get("song_data") or {}
                kind = info.get("type", 0) if isinstance(info, dict) else 0
                songs.append(
                    Song(
                        int(song_id),
                        title if isinstance(title, str) else "",
                        kind if type(kind) is int and 0 <= kind <= 255 else 0,
                    )
                )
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
        intent: str = "",
        on_progress: ProgressCallback | None = None,
    ) -> Program:
        """Send a turn and consume its chunks in order."""
        if intent == "proactive" or prompt.strip() == "轮询请求":
            raise MusicBuddyError("Background probes are not chat messages")
        if not prompt.strip():
            raise MusicBuddyError("Enter a message for MusicBuddy")
        if not 1 <= limit <= MAX_TRACKS or current_song_id < 0:
            raise MusicBuddyError(f"Use 1 to {MAX_TRACKS} tracks and a nonnegative song ID")
        client_key = f"client_{int(time() * 1000)}_{uuid4().hex[:6]}"
        hint = {"userMsgClientKey": client_key}
        if scene in SCENES:
            hint["scene_mode"] = scene
        state = {"enableListenPartner": 1, "currentSongID": current_song_id}
        if intent in CHAT_INTENTS:
            hint["intent"] = intent
            state["chatInterface"] = 3
        else:
            state.update(chatInterface=4, userInputType=2)
        return await self._turn(session_id, prompt, client_key, hint, state, limit, on_progress)

    async def continue_program(
        self, session_id: str, current_song_id: int, *, context: dict[str, Any] | None = None
    ) -> Program:
        """Use the native Mac refill intent, rather than inventing a chat probe."""
        if not session_id or current_song_id <= 0:
            raise MusicBuddyError("Continuation needs an existing session and current song")
        client_key = f"client_{int(time() * 1000)}_{uuid4().hex[:6]}"
        hint = dict(context or {})
        hint["intent"] = "continue"
        return await self._turn(
            session_id, "推荐歌曲", client_key, hint, {"currentSongID": current_song_id}, MAX_TRACKS
        )

    async def _turn(
        self,
        session_id: str | None,
        prompt: str,
        client_key: str,
        hint: dict[str, Any],
        state: dict[str, Any],
        limit: int,
        on_progress: ProgressCallback | None = None,
    ) -> Program:
        try:
            async with asyncio.timeout(MAX_POLL_SECONDS):
                params = {
                    "userMsgText": prompt,
                    "userMsgClientKey": client_key,
                    "hintPayload": json.dumps(hint),
                    "clientState": state,
                    "scenario": 0,
                    "appEntrance": 0,
                    "ctrlParams": {"disableStream": 0},
                }
                if session_id:
                    params["sessionID"] = session_id
                response = await self._call(ASSISTANT_MODULE, "AiAssist", params)
                _check_code(response, "retCode", "request")
                message = _object(response.get("respMsg"), "reply")
                message_id = message.get("msgId")
                if message.get("isLastChunk") == 1:
                    songs, reply = _parse_reply(_chunk_text(message), _chunk_songs(message))
                    progress = _chunk_progress(message)
                    thinking = answer = 0
                else:
                    if not isinstance(message_id, str) or not message_id:
                        raise MusicBuddyError("MusicBuddy did not issue a reply message ID")
                    songs, reply, progress, thinking, answer = await self._poll(
                        message_id, message, on_progress
                    )
        except TimeoutError as err:
            raise MusicBuddyError("MusicBuddy did not complete its reply in time") from err
        returned_session = response.get("sessionID", session_id)
        if not isinstance(returned_session, str) or not returned_session:
            raise MusicBuddyError("MusicBuddy did not return a usable session ID")
        user_id = response.get("userMsgID")
        return Program(
            returned_session,
            songs[:limit],
            reply,
            progress,
            user_id if isinstance(user_id, str) else "",
            message_id if isinstance(message_id, str) else "",
            thinking,
            answer,
        )

    async def history(self, session_id: str) -> list[dict[str, Any]]:
        """Restore the original dialog without exposing identifiers or device context."""
        try:
            async with asyncio.timeout(10):
                result = await self._call(
                    ASSISTANT_MODULE, "GetSessionHistory", {"sessionID": session_id, "maxNum": 50}
                )
        except TimeoutError as err:
            raise MusicBuddyError("History unavailable") from err
        _check_code(result, "retCode", "history")
        messages: list[dict[str, Any]] = []
        skip = False
        for entry in result.get("msgList") or ():
            if not isinstance(entry, dict) or entry.get("msgType") not in (1, 2, 3):
                continue
            text = _chunk_text(entry)
            intent = ""
            try:
                hint = json.loads(entry.get("hintPayload") or "{}")
                if isinstance(hint, dict):
                    intent = hint.get("intent", "")
            except ValueError, TypeError:
                pass
            if entry["msgType"] == 1:
                skip = text.strip() == "轮询请求" or intent == "proactive"
            if skip or not text:
                continue
            try:
                songs, text = _parse_reply(text, _chunk_songs(entry))
            except MusicBuddyError:
                # A malformed old card must not hide the rest of a conversation.
                songs, text = (), MUSIC_CONTENT.sub("", text).strip()
            messages.append(
                {
                    "msgId": history_key(
                        session_id,
                        str(
                            entry.get("msgId")
                            or entry.get("msgID")
                            or (str(entry.get("msgTimestampMs")) + str(entry["msgType"]) + text)
                        ),
                    ),
                    "msgType": entry["msgType"],
                    "msgTimestampMs": entry.get("msgTimestampMs"),
                    "text": text,
                    "songs": [s.public() for s in songs],
                    "hintPayload": json.dumps({"intent": intent}) if intent else "",
                }
            )
        return messages

    async def hints(self, program: Program) -> list[dict[str, str]]:
        """Fetch follow-up prompts for the server's latest pair of messages."""
        if not program.user_message_id or not program.assistant_message_id:
            return []
        params = {
            "scenario": 5,
            "sessionID": program.session_id,
            "lastUserMsgID": program.user_message_id,
            "lastAiMsgID": program.assistant_message_id,
            "enableListenPartner": 1,
        }
        try:
            async with asyncio.timeout(6):
                response = await self._call(ASSISTANT_MODULE, "GetHint", params)
        except TimeoutError, MusicBuddyError:
            return []
        items = response.get("hintList")
        if response.get("retCode", 0) != 0 or not isinstance(items, list):
            return []
        return [
            {"text": item["text"]}
            for item in items
            if isinstance(item, dict)
            and not item.get("schemaUrl")
            and isinstance(item.get("text"), str)
            and item["text"].strip()
        ]

    async def _poll(
        self, message_id: str, initial: dict[str, Any], on_progress: ProgressCallback | None = None
    ) -> tuple[tuple[Song, ...], str, tuple[str, ...], int, int]:
        text = _chunk_text(initial)
        initial_index = initial.get("chunkIdx")
        seen_index = (
            initial_index if text and type(initial_index) is int and initial_index >= 0 else -1
        )
        cursor = max(0, seen_index)
        fragments = [text] if text else []
        songs = list(_chunk_songs(initial))
        progress = list(_chunk_progress(initial))
        thinking = int(time() * 1000) if progress or "<agent-step" in text else 0
        answer = 0
        if on_progress:
            on_progress(
                tuple(progress) + _thinking_steps(text), thinking or int(time() * 1000), False
            )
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
            previous_index = seen_index
            for raw_chunk in messages:
                chunk = _object(raw_chunk, "chunk")
                index = chunk.get("chunkIdx")
                text = _chunk_text(chunk)
                final = chunk.get("isLastChunk", False)
                if type(index) is not int or index < 0 or final not in (0, 1):
                    raise MusicBuddyError("MusicBuddy returned invalid chunk metadata")
                if index > seen_index:
                    # The WebView treats 1001/1002 as replacements for the partial reply.
                    if chunk.get("msgType") in (1001, 1002):
                        fragments.clear()
                        songs.clear()
                        progress.clear()
                        thinking = answer = 0
                    arrived = int(time() * 1000)
                    if not thinking and (_chunk_progress(chunk) or "<agent-step" in text):
                        thinking = arrived
                    if thinking and not answer and "<agent-text" in text:
                        answer = arrived
                    fragments.append(text)
                    songs.extend(_chunk_songs(chunk))
                    progress.extend(_chunk_progress(chunk))
                    if on_progress:
                        on_progress(
                            _chunk_progress(chunk) + _thinking_steps("".join(fragments)),
                            arrived,
                            chunk.get("msgType") in (1001, 1002),
                        )
                    seen_index = cursor = index
                if final and index >= cursor:
                    tracks, reply = _parse_reply("".join(fragments), songs)
                    return (
                        tracks,
                        reply,
                        tuple(dict.fromkeys(progress)),
                        thinking,
                        answer or int(time() * 1000),
                    )
            if previous_index == seen_index:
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

    async def timbres(self) -> list[dict[str, str]]:
        """Use QQ's voice catalogue with the fields the original settings panel reads."""
        try:
            async with asyncio.timeout(6):
                result = await self._call("music.modio.ModioTTS", "GetTimbreList", {})
        except TimeoutError, MusicBuddyError:
            return []
        entries = result.get("timbres")
        if not isinstance(entries, list):
            return []
        return [
            {
                key: value
                for key in ("id", "name", "description", "image_url")
                if isinstance(value := item.get(key), str)
            }
            for item in entries
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].startswith("timbre_")
            and item.get("name")
        ]

    async def prepare_song(self, session_id: str, song_id: int) -> None:
        """Ask QQ to prepare its original introduction for a matched external track."""
        if not session_id or song_id <= 0:
            raise MusicBuddyError("Introduction preparation needs a session and song ID")
        try:
            async with asyncio.timeout(6):
                response = await self._call(
                    NARRATION_MODULE,
                    "UpdateSongText",
                    {"session_id": session_id, "songids": [song_id]},
                )
        except TimeoutError as err:
            raise MusicBuddyError("Introduction preparation timed out") from err
        _check_code(response, "code", "preparation")

    async def song_text(self, session_id: str, song_id: int) -> str:
        """Get the current song's introduction even if spoken output is off."""
        try:
            async with asyncio.timeout(6):
                response = await self._call(
                    NARRATION_MODULE, "GetSongText", {"session_id": session_id, "songid": song_id}
                )
        except TimeoutError as err:
            raise MusicBuddyError("Song introduction timed out") from err
        _check_code(response, "code", "introduction")
        text = response.get("text")
        return text.strip() if isinstance(text, str) and response.get("status") == 2 else ""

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


_AGENT_STEP = re.compile(
    r"<agent[-\u2010-\u2015\u2212]step\b([^>]*)>([\s\S]*?)</agent[-\u2010-\u2015\u2212]step>"
)
_STEP_NAME = re.compile(r"\bstep-name\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")


def _thinking_steps(text: str) -> tuple[str, ...]:
    """Read only the public step labels/text rendered by QQ's original view."""
    steps: list[str] = []
    for match in _AGENT_STEP.finditer(text):
        name = _STEP_NAME.search(match[1])
        for value in (
            (name[1] or name[2]) if name else "",
            re.sub(r"</?agent-text[^>]*>", "", match[2]),
        ):
            value = value.strip()
            if value and value not in steps:
                steps.append(value)
    return tuple(steps)
