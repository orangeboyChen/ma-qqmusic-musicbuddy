"""Serve the MusicBuddy page and add its recommendations to Music Assistant."""

from __future__ import annotations

import asyncio
import wave
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import ClientError, web
from music_assistant.controllers.webserver.helpers.auth_middleware import (
    get_current_user,
    has_scope,
)
from music_assistant.models.plugin import PluginProvider
from music_assistant.providers.qqmusic import QQMusicProvider
from music_assistant_models.auth import Scope
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption, ProviderConfig
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    EventType,
    MediaType,
    PlaybackState,
    QueueOption,
)
from music_assistant_models.errors import MusicAssistantError
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.player import PlayerMedia
from music_assistant_models.queue_item import QueueItem
from qqmusic_api.core.exceptions import CgiApiException, GlobalApiError, HTTPError
from qqmusic_api.core.request import CgiRequest
from qqmusic_api.modules.song import SongQueryInfo

from .client import MAX_TRACKS, MusicBuddy, MusicBuddyError, Program
from .weather import city_weather, location_weather

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from music_assistant_models.auth import User
    from music_assistant_models.player_queue import PlayerQueue

CONF_BUDDY = "musicbuddy_enabled"
CONF_CONSOLE = "web_console"
CONF_VOICE = "voice_enabled"
CONF_TIMBRE = "timbre"
CONF_NARRATION_HOSTS = "narration_hosts"
# QQ Music for Mac 11.12.0 encodes cv as major * 10000 + minor * 100 + patch.
MAC_CHAT_COMM = {"ct": 6, "cv": 111200, "platform": "wk_v17"}
DEFAULT_NARRATION_HOSTS = "qq.com,gtimg.cn,gtimg.com,qpic.cn"
DEFAULT_VOICES = {
    "timbre_luming": "鹿鸣",
    "timbre_jinyi": "晋一",
    "timbre_jingyi_tianqin": "静宜",
    "timbre_linyuan_tianqin": "林渊",
    "timbre_aqing_tianqin": "阿箐",
}
WEB_DIR = Path(__file__).with_name("web")
ORIGINAL_PAGE_ROUTE = "/qqmusic-musicbuddy/*"
PUBLIC_ASSETS = {
    "/qqmusic-musicbuddy/view": ("connected.html", "text/html"),
    "/qqmusic-musicbuddy/bridge-host.js": ("bridge-host.js", "application/javascript"),
    "/qqmusic-musicbuddy/frame": ("frame.html", "text/html"),
    "/qqmusic-musicbuddy/bridge-frame.js": ("bridge-frame.js", "application/javascript"),
}
ORIGINAL_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; frame-src 'self'; "
        "style-src 'unsafe-inline'; "
        "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
    ),
    "Permissions-Policy": "autoplay=(), camera=(), geolocation=(self), microphone=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
FRAME_HEADERS = {
    **ORIGINAL_PAGE_HEADERS,
    "Permissions-Policy": "autoplay=(), camera=(), geolocation=(), microphone=()",
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-forms; default-src 'none'; "
        "script-src 'self' https://y.qq.com/n3/wk_v20/entry/ https://y.qq.com/lib/commercial/h5/; "
        "style-src 'unsafe-inline' https://y.qq.com "
        "https://music-file6.y.qq.com/cosmetic/css/pc-css/skin_deep_default.css; "
        "img-src 'self' https://y.qq.com https://y.gtimg.cn data:; "
        "font-src https://y.qq.com; base-uri https://y.qq.com; form-action 'none'; "
        "upgrade-insecure-requests"
    ),
}


async def serve_original_page(request: web.Request) -> web.Response:
    """Serve static public shell assets; account operations live under the MA provider page."""
    if request.path == "/qqmusic-musicbuddy/original":
        raise web.HTTPFound("/")
    asset = PUBLIC_ASSETS.get(request.path)
    if asset is None:
        raise web.HTTPNotFound
    filename, content_type = asset
    headers = FRAME_HEADERS if filename == "frame.html" else ORIGINAL_PAGE_HEADERS
    content = await asyncio.to_thread((WEB_DIR / filename).read_text, encoding="utf-8")
    return web.Response(text=content, content_type=content_type, headers=headers)


@dataclass
class Conversation:
    """The latest MusicBuddy turn for one MA user."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    account_id: str | None = None
    program: Program | None = None
    turn: str | None = None


def _write_speech(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "NONE"))
        output.writeframes(pcm)


def build_client(provider: QQMusicProvider) -> MusicBuddy:
    """Send MusicBuddy business requests through MA's existing QQ SDK client."""
    sdk = provider._qq_client
    if sdk is None:
        raise MusicBuddyError("The QQ Music source is still connecting.")

    async def call(module: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            return await sdk.execute(
                CgiRequest(
                    _executor=sdk,
                    module=module,
                    method=method,
                    param=params,
                    comm=MAC_CHAT_COMM.copy(),
                    sign=module.startswith("music.modio."),
                    require_login=True,
                )
            )

        pending = execute()
        try:
            return await provider._run_with_session(pending)
        except MusicAssistantError as err:
            cause = err.__cause__
            if isinstance(cause, (CgiApiException, GlobalApiError)):
                detail = f"QQ code {cause.code}"
            elif isinstance(cause, HTTPError):
                detail = f"HTTP {cause.status_code}"
            else:
                detail = type(cause or err).__name__
            raise MusicBuddyError(f"MusicBuddy {method} failed ({detail}).") from err
        finally:
            # The provider can fail during credential refresh before it awaits the request.
            pending.close()

    return MusicBuddy(call)


def _allowed_voice_url(url: str, hosts: tuple[str, ...]) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and any(host == domain or host.endswith(f".{domain}") for domain in hosts)
        )
    except ValueError:
        return False


class MusicBuddyProvider(PluginProvider):
    """Use the QQ MusicBuddy service and MA's existing player queues."""

    async def handle_async_init(self) -> None:
        """Initialize the transient state of the page."""
        self._conversations: dict[str, Conversation] = {}
        self._settings_key = f"musicbuddy/{self.instance_id}"
        self._selected_voices: dict[str, str | None] = dict(
            self.mass.config.get(f"{self._settings_key}/voices", {})
        )
        self._sessions: dict[str, dict[str, str]] = dict(
            self.mass.config.get(f"{self._settings_key}/sessions", {})
        )
        self._stations: dict[str, dict[str, Any]] = dict(
            self.mass.config.get(f"{self._settings_key}/stations", {})
        )
        self._pending = self.mass.config.get(f"{self._settings_key}/pending")
        self._timbres: dict[str, list[dict[str, str]]] = {}
        self._text_retry: dict[str, float] = {}
        self._descriptions: dict[str, tuple[str, str]] = {}
        self._unsubscribe: Callable[[], None] | None = None
        self._speaking: dict[str, asyncio.Task[None]] = {}
        self._playing: dict[str, tuple[str, str] | None] = {}
        self._last_spoken: dict[str, tuple[str, str]] = {}
        self._cleaned: set[str] = set()
        self._row_ids: dict[str, int] = {}
        self._row_sequence = 0
        self._unregister_original_page: Callable[[], None] | None = None

    async def loaded_in_mass(self) -> None:
        """Register a static page without inheriting the provider page's opaque origin."""
        self._unregister_original_page = self.mass.webserver.register_dynamic_route(
            ORIGINAL_PAGE_ROUTE, serve_original_page, method="GET"
        )

        self._unsubscribe = self.mass.subscribe(
            self._queue_event,
            (EventType.QUEUE_ADDED, EventType.QUEUE_ITEMS_UPDATED, EventType.QUEUE_UPDATED),
        )
        for queue in self.mass.player_queues.all_queues():
            self._observe(queue.queue_id)

    async def unload(self, is_removed: bool = False) -> None:
        """Unregister the static original-page host when MA unloads the plugin."""
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        for task in self._speaking.values():
            task.cancel()
        await asyncio.gather(*self._speaking.values(), return_exceptions=True)
        if self._unregister_original_page is not None:
            self._unregister_original_page()
            self._unregister_original_page = None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """MA also resolves these entries before handle_async_init."""
        voices = DEFAULT_VOICES.copy()
        user = get_current_user()
        enabled = False
        voice = next(iter(voices))
        spoken = True
        if user and hasattr(self, "_stations"):
            enabled = self._enabled(user)
            selected = self._selected_voices.get(user.user_id, voice)
            spoken = selected is not None
            if selected:
                voice = selected
            for account in self._accounts(user):
                for option in self._timbres.get(account.instance_id, []):
                    voices[option["id"]] = option["name"]
        return (
            ConfigEntry(
                key=CONF_BUDDY,
                type=ConfigEntryType.BOOLEAN,
                label="音乐搭子",
                default_value=enabled,
                description="为当前播放器开启音乐搭子。关闭后保留原有队列。",
            ),
            ConfigEntry(
                key=CONF_VOICE,
                type=ConfigEntryType.BOOLEAN,
                label="语音播报",
                default_value=spoken,
                description="在支持混音的 Sendspin 播放器上播报歌曲解说。",
            ),
            ConfigEntry(
                key=CONF_TIMBRE,
                type=ConfigEntryType.STRING,
                label="音色",
                options=[ConfigValueOption(key, title) for key, title in voices.items()],
                default_value=voice,
                depends_on=CONF_VOICE,
            ),
            ConfigEntry(
                key=CONF_CONSOLE,
                type=ConfigEntryType.BOOLEAN,
                label="网页控制台",
                default_value=True,
                description="允许打开音乐搭子网页。关闭后仍可在后台播报。",
            ),
            ConfigEntry(
                key=CONF_NARRATION_HOSTS,
                type=ConfigEntryType.STRING,
                label="解说音频域名",
                description="多个域名使用英文逗号分隔。",
                default_value=DEFAULT_NARRATION_HOSTS,
                required=False,
                advanced=True,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        """Let an integrated MA client hide the page while the plugin keeps running."""
        return {**super().to_dict(), CONF_CONSOLE: self.config.get_value(CONF_CONSOLE, True)}

    async def update_config(self, config: ProviderConfig, changed_keys: set[str]) -> None:
        """Apply options without reloading a player or losing an open conversation."""
        await super().update_config(
            config, {k for k in changed_keys if k in {"name", "values/log_level"}}
        )
        if f"values/{CONF_CONSOLE}" in changed_keys:
            self.mass.signal_event(EventType.PROVIDERS_UPDATED, data=self.mass.providers)
        user = get_current_user()
        if user is None:
            return
        if changed_keys.intersection({f"values/{CONF_VOICE}", f"values/{CONF_TIMBRE}"}):
            voice = str(config.get_value(CONF_TIMBRE) or "timbre_luming")
            self._set_voice(user, voice if config.get_value(CONF_VOICE, True) else None)
        if f"values/{CONF_BUDDY}" in changed_keys:
            enabled = bool(config.get_value(CONF_BUDDY))
            accounts = self._accounts(user)
            queue = self._active_queue()
            if not enabled:
                self._save_pending(None)
                for key, station in self._stations.items():
                    if station["user"] == user.user_id:
                        station["enabled"] = False
                        self._descriptions.pop(key, None)
                        self._observe(key)
                self.mass.config.set(f"{self._settings_key}/stations", self._stations)
            elif queue and accounts:
                last = self._stations.get(queue.queue_id, {})
                account = next(
                    (a for a in accounts if a.instance_id == last.get("account")), accounts[0]
                )
                self._toggle(user, {"account_id": account.instance_id, "enabled": True})
            else:
                self._save_pending(user.user_id)

    def _save_pending(self, owner: str | None) -> None:
        self._pending = owner
        self.mass.config.set(f"{self._settings_key}/pending", owner)

    def _mirror(self, user: User, key: str, value: str | bool) -> None:
        # Queue control alone never grants write access to server options.
        if has_scope(user, Scope.CONFIG_PROVIDERS_WRITE) and self.config.get_value(key) != value:
            self.mass.config.set_raw_provider_config_value(self.instance_id, key, value)

    def _set_voice(self, user: User, voice: str | None) -> None:
        self._selected_voices[user.user_id] = voice
        self.mass.config.set(f"{self._settings_key}/voices", self._selected_voices)
        for queue_id, station in self._stations.items():
            if station["user"] == user.user_id:
                self._observe(queue_id)

    def _accounts(self, user: User) -> list[QQMusicProvider]:
        return [
            provider
            for provider in self.mass.get_providers_for_user(user)
            if isinstance(provider, QQMusicProvider) and provider.available
        ]

    def _hosts(self) -> tuple[str, ...]:
        hosts = str(self.config.get_value(CONF_NARRATION_HOSTS) or DEFAULT_NARRATION_HOSTS)
        return tuple(host.strip().lower() for host in hosts.split(",") if host.strip())

    def _active_queue(self) -> PlayerQueue | None:
        queues = [queue for queue in self.mass.player_queues.all_queues() if queue.available]
        return (
            next((entry for entry in queues if entry.active), None)
            or next((entry for entry in queues if entry.items), None)
            or next(iter(queues), None)
        )

    def _player_snapshot(self) -> dict[str, Any]:
        """Read the active MA queue without resolving any media streams."""
        queue = self._active_queue()
        if queue is None:
            return {"tracks": [], "current_id": None, "elapsed": 0, "playing": False}

        offset = queue.current_index or 0
        items = self.mass.player_queues.items(queue.queue_id, limit=queue.items)
        tracks = []
        current = None
        for position, item in enumerate(items):
            if self._ours(item):
                continue
            if item.queue_item_id not in self._row_ids:
                self._row_sequence += 1
                self._row_ids[item.queue_item_id] = self._row_sequence
            index = self._row_ids[item.queue_item_id]
            if current is None and position >= offset and queue.current_item:
                current = len(tracks) + 1
            image_id = (
                self.mass.metadata.get_image_proxy_id(item.image.provider, item.image.path)
                if item.image
                else None
            )
            tracks.append(
                {
                    "id": index,
                    "queue_item_id": item.queue_item_id,
                    "title": getattr(item.media_item, "name", None) or item.name,
                    "artist": getattr(item.media_item, "artist_str", ""),
                    "duration": item.duration or 0,
                    "cover": f"/imageproxy/{image_id}?size=256&fmt=webp" if image_id else "",
                }
            )
        return {
            "tracks": tracks,
            "description": self._description(
                queue.queue_id, tracks[current - 1 :] if current else []
            ),
            "current_id": tracks[current - 1]["id"] if current else None,
            "elapsed": 0
            if queue.current_item and self._ours(queue.current_item)
            else max(0, queue.corrected_elapsed_time),
            "playing": queue.state == PlaybackState.PLAYING,
        }

    def _page_state(self, user: User) -> dict[str, Any]:
        voices = DEFAULT_VOICES
        return {
            "enabled": self._enabled(user),
            "accounts": [
                {"id": account.instance_id, "name": account.name}
                for account in self._accounts(user)
            ],
            "voices": [{"id": timbre, "name": label} for timbre, label in voices.items()],
            "selected_voice": self._selected_voices.get(user.user_id, next(iter(voices), None)),
            "queue": self._player_snapshot(),
        }

    async def handle_page_request(self, request: web.Request, path: str) -> web.StreamResponse:
        """Dispatch the authenticated MA provider page requests."""
        if (user := get_current_user()) is None:
            raise web.HTTPUnauthorized
        if not self.config.get_value(CONF_CONSOLE, True):
            message = "网页控制台已关闭。可在 MA 的音乐搭子插件设置中开启。"
            if path in {"", "original"}:
                raise web.HTTPForbidden(text=message)
            return web.json_response({"error": message}, status=403)
        if request.method == "GET" and path in {"", "original"}:
            provider_path = request.path.rsplit("/", 1)[0] + "/"
            # The trusted outer page can ask for device location; QQ still runs in an opaque frame.
            # The fragment keeps the existing short-lived MA provider address out of HTTP requests.
            raise web.HTTPFound(f"/qqmusic-musicbuddy/view#{provider_path}")
        if request.method == "GET" and path == "state":
            if self._stations:
                self.mass.create_task(
                    self._current_text(user),
                    task_id=f"{self.instance_id}.text.{user.user_id}",
                    abort_existing=False,
                )
            return web.json_response(self._page_state(user))
        if request.method != "POST" or path not in {
            "chat",
            "timbres",
            "hints",
            "history",
            "enabled",
            "reset",
            "voice",
            "weather",
            "transport",
            "companion",
        }:
            raise web.HTTPNotFound
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType
        if request.content_length is None or request.content_length > 8192:
            raise web.HTTPBadRequest(text="Send a JSON body no larger than 8 KiB.")
        try:
            data = await request.json()
        except (UnicodeError, ValueError) as err:
            raise web.HTTPBadRequest(text="Invalid JSON.") from err
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="Expected a JSON object.")

        if path == "enabled":
            try:
                return web.json_response({"enabled": self._toggle(user, data)})
            except MusicBuddyError as err:
                return web.json_response({"error": str(err)}, status=400)

        if path == "timbres":
            account = self._account(user, data.get("account_id"))
            voices = await build_client(account).timbres()
            if voices:
                self._timbres[account.instance_id] = voices
            return web.json_response(voices)

        if path == "voice":
            voice = data.get("voice")
            if "voice" not in data or (
                voice is not None
                and (not isinstance(voice, str) or not self._valid_voice(voice, user))
            ):
                return web.json_response(
                    {"error": "Select an available MusicBuddy voice."}, status=400
                )
            self._set_voice(user, voice)
            self._mirror(user, CONF_VOICE, voice is not None)
            if voice:
                self._mirror(user, CONF_TIMBRE, voice)
            return web.json_response({"voice": voice})

        if path == "weather":
            try:
                account = self._account(user, data.get("account_id"))
                weather = await self._weather(account, data)
                return web.json_response(weather)
            except MusicBuddyError as err:
                return web.json_response({"error": str(err)}, status=400)

        if path == "companion":
            operation, cursor = data.get("operation"), data.get("cursor", "")
            if not isinstance(operation, str) or not isinstance(cursor, str) or len(cursor) > 512:
                raise web.HTTPBadRequest(text="Invalid companion request.")
            try:
                account = self._account(user, data.get("account_id"))
                response = await build_client(account).companion(operation, cursor)
                return web.json_response(response)
            except MusicBuddyError as err:
                return web.json_response({"error": str(err)}, status=400)

        if path == "transport":
            try:
                await self._transport(data, user)
                return web.json_response(self._player_snapshot())
            except (MusicBuddyError, MusicAssistantError) as err:
                return web.json_response({"error": str(err)}, status=400)

        conversation = self._conversations.setdefault(user.user_id, Conversation())
        if path == "history":
            try:
                account = self._account(user, data.get("account_id"))
                session = self._last_session(user, account)
                if not session:
                    return web.json_response([])
                messages = await build_client(account).history(session)
                return web.json_response(messages)
            except MusicBuddyError:
                return web.json_response([])
        if path == "hints":
            program = conversation.program
            if not program or not conversation.turn or data.get("turn") != conversation.turn:
                return web.json_response([])
            try:
                account = self._account(user, conversation.account_id)
                hints = await build_client(account).hints(program)
            except MusicBuddyError:
                hints = []
            return web.json_response(hints)
        async with conversation.lock:
            try:
                if path == "reset":
                    self._sessions.pop(user.user_id, None)
                    self.mass.config.set(f"{self._settings_key}/sessions", self._sessions)
                    conversation.account_id = None
                    conversation.program = None
                    conversation.turn = None
                    return web.json_response({})
                if path == "chat":
                    return web.json_response(await self._chat(user, conversation, data))
                raise web.HTTPNotFound
            except (MusicBuddyError, MusicAssistantError) as err:
                return web.json_response({"error": str(err)}, status=400)

    async def _weather(self, account: QQMusicProvider, data: dict[str, Any]) -> dict[str, str]:
        city = data.get("city")
        if not isinstance(city, str) or len(city) > 80:
            raise MusicBuddyError("请选择有效的城市。")
        if city := city.strip():
            try:
                weather = await build_client(account).weather(city)
                if weather.get("Phenomena") and weather.get("Temperature"):
                    return weather
            except MusicBuddyError:
                pass
            return await city_weather(self.mass.http_session, city)

        latitude, longitude = data.get("latitude"), data.get("longitude")
        if (
            type(latitude) not in (int, float)
            or not -90 <= latitude <= 90
            or type(longitude) not in (int, float)
            or not -180 <= longitude <= 180
        ):
            raise MusicBuddyError("请授权浏览器定位。也可以在原版天气面板选择城市。")
        local = await location_weather(self.mass.http_session, latitude, longitude)
        try:
            weather = await build_client(account).weather(local["AreaName"])
            if weather.get("Phenomena") and weather.get("Temperature"):
                return {**local, **weather}
        except MusicBuddyError:
            pass
        return local

    async def _tracks(self, account: QQMusicProvider, ids: list[int]) -> list[tuple[int, Any]]:
        """Resolve QQ metadata in recommendation order through the connected MA source."""
        result = await account._run_with_session(
            account._qq_song.query_song([SongQueryInfo(id=song_id) for song_id in ids])
        )
        found = {item.id: item for item in result.tracks if item.mid}
        tracks = []
        for song_id in ids:
            if song_id in found:
                track = account._parse_track(found[song_id].model_dump())
                if track.available:
                    tracks.append((song_id, track))
        return tracks

    async def _select_song(self, user: User, queue: PlayerQueue, data: dict[str, Any]) -> None:
        """Handle an explicit song selection from the chat or diary, even on an empty queue."""
        account = self._account(user, data.get("account_id"))
        song_id, title = data.get("song_id"), data.get("title")
        try:
            async with asyncio.timeout(10):
                if type(song_id) is int and 0 < song_id < 2**53:
                    tracks = [track for _, track in await self._tracks(account, [song_id])]
                elif isinstance(title, str) and 0 < len(title.strip()) <= 150:
                    result = await account.search(title.strip(), [MediaType.TRACK], limit=8)
                    tracks = [
                        track
                        for track in result.tracks
                        if track.available
                        and track.name.strip().casefold() == title.strip().casefold()
                    ]
                else:
                    raise MusicBuddyError("未收到有效的歌曲信息。")
        except TimeoutError as err:
            raise MusicBuddyError("查询歌曲超时。请重试。") from err
        if not tracks:
            raise MusicBuddyError("当前 QQ 音乐账号没有找到可用的对应曲目。")
        if not self._same_queue(queue):
            raise MusicBuddyError("播放器已切换。请重新点歌。")
        controller = self.mass.player_queues
        for item in controller.items(queue.queue_id, limit=queue.items) if queue.items else ():
            if (
                self._target({"user": user.user_id, "account": account.instance_id}, item)
                == tracks[0].item_id
            ):
                await controller.play_index(queue.queue_id, item.queue_item_id)
                return
        # Like aiRadioFetchSongInfoAndPlay, insert and start in one operation.
        # MA owns the boundary for anything the player has already buffered.
        await controller.play_media(queue.queue_id, tracks[0], option=QueueOption.PLAY)

    def _same_queue(self, queue: PlayerQueue) -> bool:
        active = self._active_queue()
        return active is not None and active.queue_id == queue.queue_id

    async def _transport(self, data: dict[str, Any], user: User) -> None:
        """Route each explicit selection or player control to MA."""
        queue = self._active_queue()
        if queue is None:
            raise MusicBuddyError("Music Assistant 还没有可用的播放器。")
        if data.get("song_id") is not None or data.get("title") is not None:
            await self._select_song(user, queue, data)
            return

        controller = self.mass.player_queues
        item_id = data.get("item")
        seek = data.get("seek")
        if not isinstance(item_id, str) or not item_id:
            raise MusicBuddyError("未收到有效的歌曲信息。")
        if seek is not None and (type(seek) not in (int, float) or not 0 <= seek <= 86_400_000):
            raise MusicBuddyError("播放进度无效。")

        items = controller.items(queue.queue_id, limit=queue.items)
        position = next((i for i, item in enumerate(items) if item.queue_item_id == item_id), None)
        if position is None or self._ours(items[position]):
            raise MusicBuddyError("待播列表已更新。请选择当前列表中的曲目。")
        current = queue.current_item
        if current and seek is None and current.queue_item_id == item_id:
            if queue.state == PlaybackState.PLAYING:
                await controller.pause(queue.queue_id)
                return
            if queue.state == PlaybackState.PAUSED:
                await controller.resume(queue.queue_id)
                return
        if seek is not None and current and current.queue_item_id == item_id and queue.active:
            await controller.seek(queue.queue_id, int(seek / 1000))
            return
        await controller.play_index(queue.queue_id, item_id, seek_position=int((seek or 0) / 1000))

    def _last_session(self, user: User, account: QQMusicProvider) -> str | None:
        session = self._sessions.get(user.user_id, {}).get(account.instance_id)
        if not session:
            for station in self._stations.values():
                if station["user"] == user.user_id and station["account"] == account.instance_id:
                    return station["session"]
        return session

    async def _chat(
        self, user: User, conversation: Conversation, data: dict[str, Any]
    ) -> dict[str, Any]:
        message = data.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 1000:
            raise MusicBuddyError("Enter a message between 1 and 1,000 characters.")
        account = self._account(user, data.get("account_id"))
        prior = (
            conversation.program
            if conversation.account_id == account.instance_id
            and data.get("new_session") is not True
            else None
        )

        scene = data.get("scene", "")
        intent = data.get("intent", "")
        if not isinstance(scene, str) or not isinstance(intent, str):
            raise MusicBuddyError("Invalid chat context")
        if intent == "proactive" or message.strip() == "轮询请求":
            raise MusicBuddyError("Background probes are not chat messages")
        if not self._enabled(user):
            raise MusicBuddyError("请先打开右上角的音乐搭子。")
        selected = self._active_queue()
        session = prior.session_id if prior else self._last_session(user, account)
        program = await build_client(account).chat(
            None if data.get("new_session") is True else session,
            message.strip(),
            limit=MAX_TRACKS,
            scene=scene,
            intent=intent,
        )
        self._sessions.setdefault(user.user_id, {})[account.instance_id] = program.session_id
        self.mass.config.set(f"{self._settings_key}/sessions", self._sessions)
        conversation.account_id = account.instance_id
        conversation.program = program
        conversation.turn = uuid4().hex
        result: dict[str, Any] = {
            "turn": conversation.turn,
            "reply": program.reply,
            "progress": program.progress,
            "thinking_ms": program.thinking_started_ms,
            "answer_ms": program.answer_started_ms,
            "songs": [{"id": song.id, "title": song.title} for song in program.songs],
        }

        if selected and self._enabled(user) and self._same_queue(selected):
            self._stations[selected.queue_id].update(
                session=program.session_id, account=account.instance_id
            )
            self.mass.config.set(f"{self._settings_key}/stations", self._stations)
        if data.get("sync_queue") is True and program.songs:
            queue = self._active_queue()
            if (
                not queue
                or not selected
                or not self._same_queue(selected)
                or not self._enabled(user)
            ):
                result["queue_error"] = "播放器或音乐搭子开关已更改。推荐未入队。"
            elif not (intent in {"plan_today", "welcomeback"} and queue.items):
                try:
                    await self._sync(queue, user, account, program)
                    result["queue"] = self._player_snapshot()
                except (MusicAssistantError, MusicBuddyError, TimeoutError) as err:
                    result["queue_error"] = f"MA 未能更新待播列表 ({type(err).__name__})。"
        return result

    def _valid_voice(self, voice: str, user: User) -> bool:
        return voice in DEFAULT_VOICES or any(
            voice == option["id"]
            for account in self._accounts(user)
            for option in self._timbres.get(account.instance_id, [])
        )

    def _account(self, user: User, account_id: object) -> QQMusicProvider:
        for account in self._accounts(user):
            if account.instance_id == account_id:
                return account
        raise MusicBuddyError("Select a connected QQ Music source in Music Assistant.")

    async def _sync(
        self, queue: PlayerQueue, user: User, account: QQMusicProvider, program: Program
    ) -> None:
        """Replace pending metadata, leaving the playing and buffered items with MA."""
        async with asyncio.timeout(8):
            resolved = await self._tracks(account, [song.id for song in program.songs])
            tracks = [track for _, track in resolved]
            ids = {track.item_id: song_id for song_id, track in resolved}
            if not tracks or not self._same_queue(queue) or not self._enabled(user):
                raise MusicBuddyError("Recommendations or player no longer available")
            await self.mass.player_queues.play_media(
                queue.queue_id, tracks, option=QueueOption.REPLACE_NEXT, shuffle=False
            )
        station = self._stations[queue.queue_id]
        if station["user"] != user.user_id or station["account"] != account.instance_id:
            return
        station["songs"] = ids
        self.mass.config.set(f"{self._settings_key}/stations", self._stations)
        self._observe(queue.queue_id)

    def _ours(self, item: QueueItem) -> bool:
        media = item.media_item
        return getattr(media, "provider", None) == self.instance_id

    def _target(self, station: dict[str, Any], item: QueueItem) -> str | None:
        """Only use the QQ mapping the user chose for this station."""
        if item.userid and item.userid != station["user"]:
            return None
        if not item.media_item or item.media_type != MediaType.TRACK:
            return None
        return next(
            (
                m.item_id
                for m in item.media_item.provider_mappings
                if m.provider_instance == station["account"] and m.available
            ),
            None,
        )

    def _voice(self, station: dict[str, Any]) -> str | None:
        return self._selected_voices.get(station["user"], "timbre_luming")

    def _enabled(self, user: User) -> bool:
        queue = self._active_queue()
        station = self._stations.get(queue.queue_id) if queue else None
        return bool(station and station["user"] == user.user_id and station.get("enabled"))

    def _toggle(self, user: User, data: dict[str, Any]) -> bool:
        enabled = data.get("enabled")
        queue = self._active_queue()
        if not queue or type(enabled) is not bool:
            raise MusicBuddyError("请先连接 MA 播放器。")
        account = self._account(user, data.get("account_id"))
        key = queue.queue_id
        prior = self._stations.get(key, {})
        session = self._last_session(user, account)
        same = prior.get("user") == user.user_id and prior.get("account") == account.instance_id
        self._stations[key] = {
            "user": user.user_id,
            "account": account.instance_id,
            "enabled": enabled,
            "session": session or "",
            "songs": prior.get("songs", {}) if same else {},
        }
        self.mass.config.set(f"{self._settings_key}/stations", self._stations)
        self._descriptions.pop(key, None)
        if queue.current_item:
            self._text_retry.pop(queue.current_item.queue_item_id, None)
        self._last_spoken.pop(key, None)
        if self._pending == user.user_id:
            self._save_pending(None)
        self._mirror(user, CONF_BUDDY, enabled)
        self._observe(key)
        return enabled

    async def _queue_event(self, event: Any) -> None:
        if self._pending and self._active_queue():
            user = await self.mass.webserver.auth.get_user(self._pending)
            if user and self._pending == user.user_id and (accounts := self._accounts(user)):
                self._toggle(user, {"account_id": accounts[0].instance_id, "enabled": True})
        self._observe(str(event.object_id))

    def _observe(self, queue_id: str) -> None:
        """Follow MA playback after the page closes. Never change the underlying track."""
        controller = self.mass.player_queues
        queue = controller.get(queue_id)
        if not queue:
            return
        # Retire only our legacy speech placeholders. Never reorder a live buffer.
        if queue_id not in self._cleaned and queue.items and queue.state == PlaybackState.IDLE:
            items = controller.items(queue_id, limit=queue.items)
            clean = [item for item in items if not self._ours(item)]
            if len(clean) != len(items) and clean:
                if queue.current_index is not None:
                    position = sum(not self._ours(item) for item in items[: queue.current_index])
                    queue.current_index = min(position, len(clean) - 1)
                    queue.current_item = clean[queue.current_index]
                    queue.index_in_buffer = None
                    queue.next_item = clean[position + 1] if position + 1 < len(clean) else None
                controller.update_items(queue_id, clean)
            self._cleaned.add(queue_id)
        station = self._stations.get(queue_id)
        if not station:
            return
        item = queue.current_item
        voice = self._voice(station)
        key = (
            (item.queue_item_id, voice)
            if (
                station.get("enabled")
                and station.get("session")
                and voice
                and item
                and queue.state == PlaybackState.PLAYING
                and self._target(station, item)
            )
            else None
        )
        task = self._speaking.get(queue_id)
        if task and self._playing.get(queue_id) != key:
            task.cancel()
            self._speaking.pop(queue_id, None)
        self._playing[queue_id] = key
        if not key or not item or not voice:
            return
        if self._last_spoken.get(queue_id) == key:
            return
        self._last_spoken[queue_id] = key
        self._speaking[queue_id] = self.mass.create_task(
            self._speak(queue_id, station, item, voice)
        )

    async def _speak(
        self, queue_id: str, station: dict[str, Any], target: QueueItem, voice: str
    ) -> None:
        """Render one spoken announcement over an already playing Sendspin session."""
        from music_assistant.models.player_protocol import NativeAnnouncementUnavailable

        try:
            async with asyncio.timeout(25):
                client, song_id = await self._context(station, target)
                for attempt in range(3):
                    if text := await client.song_text(station["session"], song_id):
                        self._descriptions[queue_id] = target.queue_item_id, text
                        break
                    if attempt < 2:
                        await asyncio.sleep(1)
                else:
                    return
                narration = await client.narration(station["session"], song_id, voice)
                if not narration.urls or not all(
                    _allowed_voice_url(url, self._hosts()) for url in narration.urls
                ):
                    return
                pcm = await self._decode(narration.urls)
            if not pcm or self._playing.get(queue_id) != (target.queue_item_id, voice):
                return
            controller = self.mass.player_queues
            player = self.mass.players.get_player(controller.player_id_for(queue_id))
            if not player or player.volume_muted:
                return
            # MA's generic announcement fallback pauses the music. Only use the
            # protocol that can duck the live stream while retaining all metadata.
            protocol = self.mass.players._announces_in_place(player, None)
            if not protocol or protocol.provider.domain != "sendspin":
                self.logger.info("No active Sendspin announcement mixer for this player")
                return
            with TemporaryDirectory(prefix="musicbuddy-") as tmp:
                path = Path(tmp) / "speech.wav"
                await asyncio.to_thread(_write_speech, path, pcm)
                queue = controller.get(queue_id)
                if (
                    not queue
                    or queue.state != PlaybackState.PLAYING
                    or (
                        not queue.current_item
                        or queue.current_item.queue_item_id != target.queue_item_id
                    )
                ):
                    return
                audio = PlayerMedia(
                    uri=self.mass.streams.get_announcement_url(player.player_id),
                    media_type=MediaType.ANNOUNCEMENT,
                    custom_data={
                        "announcement_url": str(path),
                        "pre_announce": False,
                        "pre_announce_url": "",
                        "announce_player_id": protocol.protocol_id,
                    },
                )
                await protocol.play_announcement(audio, None)
        except (
            NativeAnnouncementUnavailable,
            ClientError,
            TimeoutError,
            MusicAssistantError,
            MusicBuddyError,
            OSError,
        ) as err:
            self.logger.warning("MusicBuddy narration skipped (%s)", type(err).__name__)

    def _description(self, queue_id: str, tracks: list[dict[str, Any]]) -> str:
        target, text = self._descriptions.get(queue_id, ("", ""))
        return text if tracks and tracks[0]["queue_item_id"] == target else ""

    async def _context(self, station: dict[str, Any], target: QueueItem) -> tuple[MusicBuddy, int]:
        user = await self.mass.webserver.auth.get_user(station["user"])
        mid = self._target(station, target)
        if not user or not mid:
            raise MusicBuddyError("Song no longer available")
        account = self._account(user, station["account"])
        song_id = station["songs"].get(mid) or await account._resolve_song_id(mid)
        return build_client(account), song_id

    async def _current_text(self, user: User) -> None:
        queue = self._active_queue()
        if not queue or not (station := self._stations.get(queue.queue_id)):
            return
        if not station.get("enabled") or not station["session"] or station["user"] != user.user_id:
            return
        items = self.mass.player_queues.items(
            queue.queue_id, limit=2, offset=queue.current_index or 0
        )
        target = next((item for item in items if not self._ours(item)), None)
        if not target or not self._target(station, target):
            return
        key = target.queue_item_id
        if self._text_retry.get(key, 0) > monotonic():
            return
        self._text_retry = {k: v for k, v in self._text_retry.items() if v > monotonic()}
        self._text_retry[key] = monotonic() + 25
        if self._descriptions.get(queue.queue_id, (None,))[0] == key:
            return
        try:
            client, song_id = await self._context(station, target)
            text = await client.song_text(station["session"], song_id)
            if text:
                self._descriptions[queue.queue_id] = key, text
        except MusicBuddyError, MusicAssistantError:
            return

    @staticmethod
    def _pcm_format() -> AudioFormat:
        return AudioFormat(
            content_type=ContentType.PCM_S16LE, sample_rate=24000, channels=1, bit_depth=16
        )

    async def _decode(self, urls: tuple[str, ...]) -> bytes:
        """Join QQ's MP3 speech segments in order at one sample rate."""
        from music_assistant.helpers.ffmpeg import get_ffmpeg_stream

        pcm = bytearray()
        for url in urls:
            async with self.mass.http_session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    raise MusicBuddyError("Voice segment unavailable")

                async def chunks() -> AsyncGenerator[bytes]:
                    async for chunk in response.content.iter_chunked(32768):
                        yield chunk

                async for data in get_ffmpeg_stream(
                    audio_input=chunks(),
                    input_format=AudioFormat(content_type=ContentType.MP3),
                    output_format=self._pcm_format(),
                ):
                    pcm.extend(data)
                    if len(pcm) > 48000 * 120:
                        raise MusicBuddyError("Voice segment too long")
        return bytes(pcm)
