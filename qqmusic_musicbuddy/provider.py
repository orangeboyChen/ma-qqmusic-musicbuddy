"""Serve the MusicBuddy page and add its recommendations to Music Assistant."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, perf_counter
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import ClientError, web
from music_assistant.controllers.webserver.helpers.auth_middleware import (
    get_current_user,
    has_player_access,
    has_scope,
    user_auth_context,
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
from music_assistant_models.queue_item import QueueItem
from qqmusic_api.core.exceptions import CgiApiException, GlobalApiError, HTTPError
from qqmusic_api.core.request import CgiRequest
from qqmusic_api.modules.song import SongQueryInfo

from .chat_stream import ChatRun
from .client import (
    MAX_TRACKS,
    SCENES,
    MusicBuddy,
    MusicBuddyError,
    Program,
    ProgressCallback,
    history_key,
)
from .favorites import Favorites
from .matching import TrackIdentity, choose_match
from .stream_mix import StreamMixer
from .weather import city_weather, location_weather

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from music_assistant_models.auth import User
    from music_assistant_models.player_queue import PlayerQueue

CONF_BUDDY = "musicbuddy_enabled"
CONF_CONSOLE = "web_console"
CONF_VOICE = "voice_enabled"
CONF_TIMBRE = "timbre"
CONF_WEATHER_CITY = "weather_city"
CONF_CHAT_MESSAGE = "chat_message"
CONF_NARRATION_HOSTS = "narration_hosts"
# QQ Music for Mac 11.12.0 encodes cv as major * 10000 + minor * 100 + patch.
MAC_CHAT_COMM = {"ct": 6, "cv": 111200, "platform": "wk_v17"}
QUEUE_SYNC_ATTEMPTS = 3
QUEUE_SYNC_TIMEOUT = 15
QUEUE_SYNC_BACKOFF = 0.5
# Mac QMRadioManager allows continuation when count - playIndex <= 4.
REFILL_REMAINING = 4
REFILL_RETRY_SECONDS = 60
NARRATION_RETRY_INTERVAL = 1.0
DEFAULT_NARRATION_HOSTS = "qq.com,gtimg.cn,gtimg.com,qpic.cn"
DEFAULT_VOICES = {
    "timbre_luming": "鹿鸣",
    "timbre_jinyi": "晋一",
    "timbre_jingyi_tianqin": "静宜",
    "timbre_linyuan_tianqin": "林渊",
    "timbre_aqing_tianqin": "阿箐",
}
WEB_DIR = Path(__file__).with_name("web")
PAGE_ASSETS = {
    "": ("connected.html", "text/html"),
    "original": ("connected.html", "text/html"),
    "bridge-host.js": ("bridge-host.js", "application/javascript"),
}
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' 'unsafe-inline'; connect-src 'self'; "
        "frame-src 'self'; "
        "style-src 'unsafe-inline'; img-src 'self' https://y.qq.com https://y.gtimg.cn data:; "
        "font-src https://y.qq.com; form-action 'none'; base-uri https://y.qq.com"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


@dataclass
class Conversation:
    """The latest MusicBuddy turn for one MA user."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    account_id: str | None = None
    program: Program | None = None
    turn: str | None = None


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


async def _json_response(data: Any, *, status: int = 200) -> web.Response:
    # A large queue/history must not spend the audio loop's time serializing JSON.
    body = await asyncio.to_thread(lambda: json.dumps(data).encode("utf-8"))
    return web.Response(body=body, content_type="application/json", status=status)


class NoNarrationMatch(MusicBuddyError):
    """External metadata does not identify a reliable QQ recording."""


class MusicBuddyProvider(PluginProvider):
    """Use the QQ MusicBuddy service and MA's existing player queues."""

    async def handle_async_init(self) -> None:
        """Initialize the transient state of the page."""
        self._conversations: dict[str, Conversation] = {}
        self._chat_runs: dict[str, ChatRun] = {}
        self._favorites = Favorites()
        self._dialog_revisions: dict[str, dict[str, str]] = {}
        self._message_aliases: dict[tuple[str, str], dict[str, str]] = {}
        self._settings_key = f"musicbuddy/{self.instance_id}"
        self._selected_voices: dict[str, str | None] = dict(
            self.mass.config.get(f"{self._settings_key}/voices", {})
        )
        self._sessions: dict[str, dict[str, str]] = dict(
            self.mass.config.get(f"{self._settings_key}/sessions", {})
        )
        self._scenes: dict[str, str] = dict(
            self.mass.config.get(f"{self._settings_key}/scenes", {})
        )
        self._stations: dict[str, dict[str, Any]] = dict(
            self.mass.config.get(f"{self._settings_key}/stations", {})
        )
        self._queue_selections: dict[str, str] = dict(
            self.mass.config.get(f"{self._settings_key}/players", {})
        )
        self._pending = self.mass.config.get(f"{self._settings_key}/pending")
        self._timbres: dict[str, list[dict[str, str]]] = {}
        self._song_matches: dict[tuple[str, str, TrackIdentity], tuple[float, int | None]] = {}
        self._match_tasks: dict[tuple[str, str, TrackIdentity], asyncio.Task[int | None]] = {}
        self._prepared_intros: dict[tuple[str, str, str, int], float] = {}
        self._intro_tasks: dict[tuple[str, str, str, int], asyncio.Task[None]] = {}
        self._text_retry: dict[str, float] = {}
        self._descriptions: dict[str, tuple[str, str]] = {}
        self._location_routes: list[str] = []
        self._unsubscribe: Callable[[], None] | None = None
        self._speaking: dict[str, asyncio.Task[None]] = {}
        self._text_tasks: set[asyncio.Task[None]] = set()
        self._playing: dict[str, tuple[str, str] | None] = {}
        self._last_spoken: dict[str, tuple[str, str]] = {}
        self._speech_retry: dict[str, float] = {}
        self._refilling: dict[str, asyncio.Task[None]] = {}
        self._refill_retry: dict[str, float] = {}
        self._closing = False
        self._mix_starting: dict[str, asyncio.Task[None] | None] = {}
        self._mixer: StreamMixer | None = None
        self._row_ids: dict[str, int] = {}
        self._row_sequence = 0
        self._view: bytes | None = None
        self._view_lock = asyncio.Lock()

    async def loaded_in_mass(self) -> None:
        """Subscribe once MA has made the instance available."""
        for suffix in ("", "location.js"):
            path = "/musicbuddy/location/" + suffix
            self.mass.webserver.register_dynamic_route(path, self._location_page, method="GET")
            self._location_routes.append(path)
        self._mixer = StreamMixer(self.mass.streams, self.logger)
        self._mixer.install()
        self._unsubscribe = self.mass.subscribe(
            self._queue_event,
            (EventType.QUEUE_ADDED, EventType.QUEUE_ITEMS_UPDATED, EventType.QUEUE_UPDATED),
        )
        for queue in self.mass.player_queues.all_queues():
            self._observe(queue.queue_id)

    async def unload(self, is_removed: bool = False) -> None:
        """Stop background work and forget the local UI on unload."""
        self._closing = True
        for path in self._location_routes:
            self.mass.webserver.unregister_dynamic_route(path, method="GET")
        self._location_routes.clear()
        if self._mixer:
            self._mixer.close()
            self._mixer = None
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        tasks = (
            *(run.task for run in self._chat_runs.values() if run.task),
            *self._speaking.values(),
            *self._text_tasks,
            *self._refilling.values(),
            *self._match_tasks.values(),
            *self._intro_tasks.values(),
        )
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._chat_runs.clear()
        self._speaking.clear()
        self._refilling.clear()
        self._match_tasks.clear()
        self._intro_tasks.clear()
        self._song_matches.clear()
        self._prepared_intros.clear()
        self._view = None
        self._text_tasks.clear()
        if is_removed:
            self.mass.config.remove(self._settings_key)
        await super().unload(is_removed)

    async def _location_page(self, request: web.Request) -> web.Response:
        """Serve only the local permission helper, never a QQ document or MA credentials."""
        if not self.config.get_value(CONF_CONSOLE, True):
            raise web.HTTPForbidden
        script = request.path.endswith("/location.js")
        content = await asyncio.to_thread(
            (WEB_DIR / ("location.js" if script else "location.html")).read_text, encoding="utf-8"
        )
        return web.Response(
            text=content,
            content_type="application/javascript" if script else "text/html",
            headers={
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                ),
                "Permissions-Policy": "geolocation=(self)",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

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
                default_value=enabled,
            ),
            ConfigEntry(
                key=CONF_VOICE,
                type=ConfigEntryType.BOOLEAN,
                default_value=spoken,
            ),
            ConfigEntry(
                key=CONF_TIMBRE,
                type=ConfigEntryType.STRING,
                options=[ConfigValueOption(key, title) for key, title in voices.items()],
                default_value=voice,
                depends_on=CONF_VOICE,
            ),
            ConfigEntry(
                key=CONF_CONSOLE,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
            ),
            ConfigEntry(
                key=CONF_CHAT_MESSAGE,
                type=ConfigEntryType.STRING,
                format="multiline",
                default_value="",
                required=False,
            ),
            ConfigEntry(
                key=CONF_WEATHER_CITY,
                type=ConfigEntryType.STRING,
                default_value="",
                required=False,
            ),
            ConfigEntry(
                key=CONF_NARRATION_HOSTS,
                type=ConfigEntryType.STRING,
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
        message = (
            config.get_value(CONF_CHAT_MESSAGE)
            if f"values/{CONF_CHAT_MESSAGE}" in changed_keys
            else None
        )
        if isinstance(message, str) and message.strip():
            # MA persists options before calling us. Consume this one-shot value
            # before awaiting QQ, so retrying a failed Save is still a change.
            # MA keeps the unsaved form draft when we report a failure.
            self._update_config_value(CONF_CHAT_MESSAGE, "")
            config.values[CONF_CHAT_MESSAGE].value = ""
        user = get_current_user()
        if user is None:
            if isinstance(message, str) and message.strip():
                raise MusicAssistantError("请先登录 MA。")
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
        if isinstance(message, str) and message.strip():
            await self._settings_chat(user, message)

    async def _settings_chat(self, user: User, message: str) -> None:
        """Send a saved message through the existing chat and playback path."""
        accounts = self._accounts(user)
        if not accounts:
            raise MusicAssistantError("请先连接 QQ 音乐账号。")
        queue = self._active_queue()
        station = self._stations.get(queue.queue_id, {}) if queue else {}
        account = next(
            (account for account in accounts if account.instance_id == station.get("account")),
            accounts[0],
        )
        conversation = self._conversations.setdefault(user.user_id, Conversation())
        async with conversation.lock:
            try:
                result = await self._chat(
                    user,
                    conversation,
                    {
                        "account_id": account.instance_id,
                        "message": message,
                        "sync_queue": True,
                    },
                )
            except MusicBuddyError as err:
                raise MusicAssistantError(str(err)) from err
            if error := result.get("queue_error"):
                raise MusicAssistantError(error)

    def _save_pending(self, owner: str | None) -> None:
        self._pending = owner
        self.mass.config.set(f"{self._settings_key}/pending", owner)

    def _mirror(self, user: User, key: str, value: str | bool) -> None:
        # Queue control alone never grants write access to server options.
        if has_scope(user, Scope.CONFIG_PROVIDERS_WRITE) and self.config.get_value(key) != value:
            self._update_config_value(key, value)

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

    def _queue_player_id(self, queue_id: str) -> str:
        """MA 2.11 uses the player ID directly. Newer servers map independent queue IDs."""
        resolve = getattr(self.mass.player_queues, "player_id_for", None)
        return queue_id if resolve is None else resolve(queue_id)

    def _can_control(self, user: User | None, queue_id: str) -> bool:
        """Recheck the physical player and user even for background callbacks."""
        if not user or not has_scope(user, Scope.QUEUES_CONTROL):
            return False
        player_id = self._queue_player_id(queue_id)
        return has_player_access(user, player_id, self.mass.players.get_player(player_id))

    def _visible_queues(self, user: User | None) -> list[PlayerQueue]:
        return [
            queue
            for queue in self.mass.player_queues.all_queues()
            if self._can_control(user, queue.queue_id)
        ]

    def _select_player(self, user: User, queue_id: object) -> None:
        if not isinstance(queue_id, str) or not queue_id or len(queue_id) > 256:
            raise MusicBuddyError("请选择有效的 MA 播放器。")
        queue = next((q for q in self._visible_queues(user) if q.queue_id == queue_id), None)
        if queue is None or not queue.available:
            raise MusicBuddyError("该播放器不可用或你没有控制权限。")
        self._queue_selections[user.user_id] = queue_id
        self.mass.config.set(f"{self._settings_key}/players", self._queue_selections)

    def _active_queue(self) -> PlayerQueue | None:
        user = get_current_user()
        queues = [
            queue
            for queue in self.mass.player_queues.all_queues()
            if queue.available and self._can_control(user, queue.queue_id)
        ]
        if user and (selected := getattr(self, "_queue_selections", {}).get(user.user_id)):
            # An offline/revoked selection must never redirect controls to another room.
            return next((queue for queue in queues if queue.queue_id == selected), None)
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
        self._row_ids = {
            item.queue_item_id: self._row_ids[item.queue_item_id]
            for item in items
            if item.queue_item_id in self._row_ids
        }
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
            "player_id": self._queue_player_id(queue.queue_id),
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

    def _weather_city(self) -> str:
        city = self.config.get_value(CONF_WEATHER_CITY, "")
        return city.strip()[:80] if isinstance(city, str) else ""

    def _page_state(self, user: User) -> dict[str, Any]:
        voices = DEFAULT_VOICES
        selected = self._active_queue()
        return {
            "players": [
                {
                    "id": queue.queue_id,
                    "name": queue.display_name,
                    "available": queue.available,
                    "playing": queue.state == PlaybackState.PLAYING,
                }
                for queue in self._visible_queues(user)
            ],
            "dialog_revisions": self._dialog_revisions.get(user.user_id, {}),
            "weather_city": self._weather_city(),
            "scene": self._scenes.get(user.user_id, "default"),
            "selected_player": selected.queue_id
            if selected
            else self._queue_selections.get(user.user_id),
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
        """Identify slow plugin requests without logging session addresses or payloads."""
        started = perf_counter()
        try:
            return await self._handle_page_request(request, path)
        finally:
            elapsed = perf_counter() - started
            if elapsed >= 0.1:
                operation = (
                    path
                    if path
                    in {
                        *PAGE_ASSETS,
                        "frame",
                        "state",
                        "chat",
                        "history",
                        "weather",
                        "transport",
                        "timbres",
                        "voice",
                        "companion",
                        "enabled",
                        "scene",
                        "reset",
                        "hints",
                    }
                    else "unknown"
                )
                self.logger.debug(
                    "MusicBuddy page %s completed in %.3fs", operation or "root", elapsed
                )

    async def _handle_page_request(self, request: web.Request, path: str) -> web.StreamResponse:
        """Dispatch the authenticated MA provider page requests."""
        if (user := get_current_user()) is None:
            raise web.HTTPUnauthorized
        if not has_scope(user, Scope.QUEUES_CONTROL):
            raise web.HTTPForbidden
        if not self.config.get_value(CONF_CONSOLE, True):
            message = "网页控制台已关闭。可在 MA 的音乐搭子插件设置中开启。"
            if path in {"", "original"}:
                raise web.HTTPForbidden(text=message)
            return await _json_response({"error": message}, status=403)
        if request.method == "GET" and path in PAGE_ASSETS:
            filename, mime = PAGE_ASSETS[path]
            content = await asyncio.to_thread((WEB_DIR / filename).read_text, encoding="utf-8")
            return web.Response(text=content, content_type=mime, headers=PAGE_HEADERS)
        if request.method == "GET" and path == "frame":
            async with self._view_lock:
                from .view import render_frame

                try:
                    self._view = self._view or await asyncio.to_thread(
                        lambda: render_frame(Path(self.mass.storage_path)).encode("utf-8")
                    )
                except (OSError, ValueError) as err:
                    raise web.HTTPServiceUnavailable(text="Original view unavailable") from err
            return web.Response(
                body=self._view,
                content_type="text/plain",
                headers={"X-Content-Type-Options": "nosniff"},
            )
        if request.method == "GET" and path == "state":
            if self._stations:
                task = self.mass.create_task(
                    self._current_text(user),
                    task_id=f"{self.instance_id}.text.{user.user_id}",
                    abort_existing=False,
                )
                if task:
                    self._text_tasks.add(task)
                    task.add_done_callback(self._text_tasks.discard)
            return await _json_response(self._page_state(user))
        if request.method != "POST" or path not in {
            "chat",
            "chat/start",
            "chat/poll",
            "chat/abort",
            "player",
            "timbres",
            "hints",
            "history",
            "enabled",
            "scene",
            "reset",
            "voice",
            "weather",
            "transport",
            "favorites",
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

        if path == "player":
            try:
                self._select_player(user, data.get("queue_id"))
                return await _json_response(self._page_state(user))
            except MusicBuddyError as err:
                return await _json_response({"error": str(err)}, status=400)

        if path == "enabled":
            try:
                return await _json_response({"enabled": self._toggle(user, data)})
            except MusicBuddyError as err:
                return await _json_response({"error": str(err)}, status=400)

        if path == "scene":
            scene = data.get("scene")
            if not isinstance(scene, str) or scene not in {*SCENES, "default"}:
                return await _json_response({"error": "场景无效。"}, status=400)
            self._scenes[user.user_id] = scene
            self.mass.config.set(f"{self._settings_key}/scenes", self._scenes)
            if queue := self._active_queue():
                station = self._stations.get(queue.queue_id)
                if station and station["user"] == user.user_id:
                    self._cancel_refill(queue.queue_id)
                    station["scene"] = "" if scene == "default" else scene
                    self.mass.config.set(f"{self._settings_key}/stations", self._stations)
            return await _json_response({"scene": scene})

        if path == "timbres":
            account = self._account(user, data.get("account_id"))
            voices = await build_client(account).timbres()
            if voices:
                self._timbres[account.instance_id] = voices
            return await _json_response(voices)

        if path == "voice":
            voice = data.get("voice")
            if "voice" not in data or (
                voice is not None
                and (not isinstance(voice, str) or not self._valid_voice(voice, user))
            ):
                return await _json_response(
                    {"error": "Select an available MusicBuddy voice."}, status=400
                )
            self._set_voice(user, voice)
            self._mirror(user, CONF_VOICE, voice is not None)
            if voice:
                self._mirror(user, CONF_TIMBRE, voice)
            return await _json_response({"voice": voice})

        if path == "weather":
            try:
                account = self._account(user, data.get("account_id"))
                weather = await self._weather(account, data)
                return await _json_response(weather)
            except MusicBuddyError as err:
                return await _json_response({"error": str(err)}, status=400)

        if path == "companion":
            operation, cursor = data.get("operation"), data.get("cursor", "")
            if not isinstance(operation, str) or not isinstance(cursor, str) or len(cursor) > 512:
                raise web.HTTPBadRequest(text="Invalid companion request.")
            try:
                if operation == "config":
                    return await _json_response({"skins": [], "scenes": [], "skinLevels": []})
                account = self._account(user, data.get("account_id"))
                response = await build_client(account).companion(operation, cursor)
                return await _json_response(response)
            except MusicBuddyError as err:
                return await _json_response({"error": str(err)}, status=400)

        if path == "favorites":
            try:
                return await _json_response(await self._favorite_request(user, data))
            except CgiApiException, GlobalApiError, HTTPError:
                return await _json_response(
                    {"error": "QQ 音乐收藏操作失败。请稍后重试。"}, status=400
                )
            except (
                MusicBuddyError,
                MusicAssistantError,
                ClientError,
                TimeoutError,
                OSError,
            ) as err:
                return await _json_response(
                    {"error": str(err) or "收藏操作超时。请重试。"}, status=400
                )

        if path == "transport":
            try:
                await self._transport(data, user)
                return await _json_response(self._player_snapshot())
            except (MusicBuddyError, MusicAssistantError) as err:
                return await _json_response({"error": str(err)}, status=400)

        conversation = self._conversations.setdefault(user.user_id, Conversation())
        if path == "chat/start":
            try:
                account = self._account(user, data.get("account_id"))
                message = data.get("message")
                if not isinstance(message, str) or not message.strip() or len(message) > 1000:
                    raise MusicBuddyError("请输入 1 到 1000 个字符。")
                if not self._enabled(user) or not (queue := self._active_queue()):
                    raise MusicBuddyError("请先打开右上角的音乐搭子。")
                prior = self._chat_runs.get(user.user_id)
                if prior and prior.task and not prior.task.done():
                    if data.get("new_session") is not True:
                        raise MusicBuddyError("上一条消息正在回复。请稍候。")
                    prior.task.cancel()
                    await asyncio.gather(prior.task, return_exceptions=True)
                run = ChatRun(account.instance_id, queue.queue_id)
                self._chat_runs[user.user_id] = run
                run.task = self.mass.create_task(self._run_chat(user, conversation, data, run))
                return await _json_response({"turn": run.turn, "started_ms": run.started_ms})
            except MusicBuddyError as err:
                return await _json_response({"error": str(err)}, status=400)
        if path in {"chat/poll", "chat/abort"}:
            run = self._chat_runs.get(user.user_id)
            if not run or data.get("turn") != run.turn:
                return await _json_response({"error": "该回复已结束或被新对话替换。"}, status=410)
            try:
                self._account(user, run.account_id)
                if not self._can_control(user, run.queue_id):
                    raise MusicBuddyError("播放器访问权限已更改。")
            except MusicBuddyError as err:
                if run.task:
                    run.task.cancel()
                return await _json_response({"error": str(err)}, status=403)
            if path == "chat/abort":
                if run.task and not run.task.done():
                    run.task.cancel()
                    await asyncio.gather(run.task, return_exceptions=True)
                return await _json_response({})
            cursor = data.get("cursor")
            if type(cursor) is not int or cursor < 0:
                raise web.HTTPBadRequest(text="Invalid reply cursor")
            await run.wait(cursor)
            return await _json_response(run.poll(cursor))
        if path == "history":
            try:
                account = self._account(user, data.get("account_id"))
                session = self._last_session(user, account)
                if not session:
                    return await _json_response([])
                messages = await build_client(account).history(session)
                aliases = self._message_aliases.get((user.user_id, account.instance_id), {})
                for message in messages:
                    if alias := aliases.get(message.get("msgId", "")):
                        message["msgId"] = alias
                        if message.get("msgType") == 1:
                            hint = json.loads(message.get("hintPayload") or "{}")
                            hint["userMsgClientKey"] = alias
                            message["hintPayload"] = json.dumps(hint)
                        elif conversation.program and alias == conversation.turn:
                            message["progress"] = conversation.program.progress
                return await _json_response(messages)
            except MusicBuddyError:
                return await _json_response([])
        if path == "hints":
            program = conversation.program
            if not program or not conversation.turn or data.get("turn") != conversation.turn:
                return await _json_response([])
            try:
                account = self._account(user, conversation.account_id)
                hints = await build_client(account).hints(program)
            except MusicBuddyError:
                hints = []
            return await _json_response(hints)
        async with conversation.lock:
            try:
                if path == "reset":
                    self._sessions.pop(user.user_id, None)
                    self.mass.config.set(f"{self._settings_key}/sessions", self._sessions)
                    conversation.account_id = None
                    conversation.program = None
                    conversation.turn = None
                    return await _json_response({})
                if path == "chat":
                    return await _json_response(await self._chat(user, conversation, data))
                raise web.HTTPNotFound
            except (MusicBuddyError, MusicAssistantError) as err:
                return await _json_response({"error": str(err)}, status=400)

    async def _weather(self, account: QQMusicProvider, data: dict[str, Any]) -> dict[str, str]:
        city = data.get("city")
        if not isinstance(city, str) or len(city) > 80:
            raise MusicBuddyError("请选择有效的城市。")
        if city := city.strip() or self._weather_city():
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

    async def _tracks(
        self, account: QQMusicProvider, ids: list[int], song_type: int = 0
    ) -> list[tuple[int, Any]]:
        """Resolve QQ metadata in recommendation order through the connected MA source."""
        result = await account._run_with_session(
            account._qq_song.query_song(
                [SongQueryInfo(id=song_id, song_type=song_type) for song_id in ids]
            )
        )

        def parse() -> list[tuple[int, Any]]:
            found = {item.id: item for item in result.tracks if item.mid}
            tracks = []
            for song_id in ids:
                if song_id in found:
                    track = account._parse_track(found[song_id].model_dump())
                    if track.available:
                        tracks.append((song_id, track))
            return tracks

        return await asyncio.to_thread(parse)

    async def _favorite_request(self, user: User, data: dict[str, Any]) -> dict[str, Any]:
        """Read and edit QQ likes or the caller's MA favorites for other sources."""
        account = self._account(user, data.get("account_id"))
        songs = data.get("songs")
        if not isinstance(songs, list) or not 1 <= len(songs) <= 100:
            raise MusicBuddyError("无效的收藏查询。")
        favorite = data.get("favorite")
        if favorite is not None:
            if (
                type(favorite) is not bool
                or len(songs) != 1
                or not has_scope(user, Scope.LIBRARY_WRITE)
            ):
                raise MusicBuddyError("没有修改收藏的权限。")
        parsed = []
        for song in songs:
            if not isinstance(song, dict):
                raise MusicBuddyError("无效的歌曲信息。")
            ident, kind = song.get("id"), song.get("type", 0)
            if (
                type(ident) is not int
                or not 0 < ident < 2**53
                or type(kind) is not int
                or not -1 <= kind <= 255
            ):
                raise MusicBuddyError("无效的歌曲信息。")
            parsed.append((ident, kind))
        queue = self._active_queue()
        rows = (
            {
                self._row_ids.get(item.queue_item_id): item
                for item in self.mass.player_queues.items(queue.queue_id, limit=queue.items)
            }
            if queue
            else {}
        )
        mids = {}
        for ident, kind in parsed:
            if kind == -1:
                if ident not in rows:
                    raise MusicBuddyError("待播列表已更新。请重试。")
                if mid := self._target(
                    {"user": user.user_id, "account": account.instance_id}, rows[ident]
                ):
                    mids[ident] = mid
        info = (
            await account._resolve_song_info_batch(list(dict.fromkeys(mids.values())))
            if mids
            else {}
        )
        liked: set[tuple[int, int]] | None = None
        states = []
        for ident, kind in parsed:
            media = None
            if kind == -1:
                if mid := mids.get(ident):
                    if mid not in info:
                        raise MusicBuddyError("未能查询对应歌曲。")
                    ident, kind = info[mid]
                else:
                    media = rows[ident].media_item
            if media is not None:
                if favorite is not None:
                    await self.mass.music.set_item_favorite(media, True if favorite else None)
                item = await self.mass.music.get_item(
                    media.media_type, media.item_id, media.provider, allow_update_metadata=False
                )
                states.append(item.favorite is True)
                continue
            if favorite is not None:
                from music_assistant.helpers.provider_access import source_owner

                if source_owner(self.mass, account.instance_id) not in (None, user.user_id):
                    raise MusicBuddyError("不能修改其他用户 QQ 音乐账号的收藏。")
                await self._favorites.write(account, (ident, kind), favorite)
                states.append(favorite)
            else:
                if liked is None:
                    liked = await self._favorites.read(account)
                states.append((ident, kind) in liked)
        return {"state": states}

    async def _select_song(self, user: User, queue: PlayerQueue, data: dict[str, Any]) -> None:
        """Handle an explicit song selection from the chat or diary, even on an empty queue."""
        account = self._account(user, data.get("account_id"))
        song_id, title = data.get("song_id"), data.get("title")
        controller = self.mass.player_queues
        if song_id is None and isinstance(title, str):
            title = title.strip().removeprefix("《").removesuffix("》").strip()
            if not 0 < len(title) <= 150:
                raise MusicBuddyError("未收到有效的歌曲信息。")

            def normalized(value: str) -> str:
                # The pinned view's title-binding normalizer ignores whitespace
                # and parenthesized version labels when matching queue entries.
                return re.sub(r"\s+|[\uff08(][^\uff08\uff09()]*[\uff09)]", "", value).casefold()

            # An unbound mention often names the current song rather than one
            # of the recommended cards. Prefer that exact queued recording.
            matches = [
                item
                for item in controller.items(queue.queue_id, limit=queue.items)
                if not self._ours(item)
                and normalized(getattr(item.media_item, "name", None) or item.name)
                == normalized(title)
            ]
            current = queue.current_item
            chosen = next(
                (
                    item
                    for item in matches
                    if current and item.queue_item_id == current.queue_item_id
                ),
                matches[0] if len(matches) == 1 else None,
            )
            if chosen:
                await controller.play_index(queue.queue_id, chosen.queue_item_id)
                return
        try:
            async with asyncio.timeout(10):
                if type(song_id) is int and 0 < song_id < 2**53:
                    kind = data.get("song_type", 0)
                    if type(kind) is not int or not 0 <= kind <= 255:
                        raise MusicBuddyError("无效的歌曲类型。")
                    resolved = (
                        await self._tracks(account, [song_id], kind)
                        if kind
                        else await self._tracks(account, [song_id])
                    )
                    tracks = [track for _, track in resolved]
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
        if song_id is None and len({track.item_id for track in tracks}) > 1:
            raise MusicBuddyError("找到多个同名版本。请在聊天中指定歌手后再点歌。")
        if not self._same_queue(queue):
            raise MusicBuddyError("播放器已切换。请重新点歌。")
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
        self,
        user: User,
        conversation: Conversation,
        data: dict[str, Any],
        *,
        on_progress: ProgressCallback | None = None,
        on_reply: Callable[[dict[str, Any]], None] | None = None,
        turn: str | None = None,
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

        scene = data.get("scene", self._scenes.get(user.user_id, ""))
        if scene == "default":
            scene = ""
        intent = data.get("intent", "")
        if not isinstance(scene, str) or not isinstance(intent, str):
            raise MusicBuddyError("Invalid chat context")
        if intent == "proactive" or message.strip() == "轮询请求":
            raise MusicBuddyError("Background probes are not chat messages")
        if not self._enabled(user):
            raise MusicBuddyError("请先打开右上角的音乐搭子。")
        selected = self._active_queue()
        if selected:
            self._cancel_refill(selected.queue_id)
        session = prior.session_id if prior else self._last_session(user, account)
        options: dict[str, Any] = {"limit": MAX_TRACKS, "scene": scene, "intent": intent}
        if on_progress is not None:
            options["on_progress"] = on_progress
        program = await build_client(account).chat(
            None if data.get("new_session") is True else session, message.strip(), **options
        )
        self._sessions.setdefault(user.user_id, {})[account.instance_id] = program.session_id
        self.mass.config.set(f"{self._settings_key}/sessions", self._sessions)
        conversation.account_id = account.instance_id
        conversation.program = program
        conversation.turn = turn or uuid4().hex
        self._remember_messages(
            user, account.instance_id, program, conversation.turn, data.get("client_key")
        )
        result: dict[str, Any] = {
            "turn": conversation.turn,
            "reply": program.reply,
            "progress": program.progress,
            "thinking_ms": program.thinking_started_ms,
            "answer_ms": program.answer_started_ms,
            "songs": [song.public() for song in program.songs],
        }

        if on_reply:
            on_reply(result)

        if selected and self._enabled(user) and self._same_queue(selected):
            self._stations[selected.queue_id].update(
                session=program.session_id,
                account=account.instance_id,
                scene=scene if scene in {"work", "relax", "sleep", "exercise", "travel"} else "",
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
            else:
                try:
                    await self._sync(queue, user, account, program)
                    result["queue"] = self._player_snapshot()
                except (
                    MusicAssistantError,
                    MusicBuddyError,
                    TimeoutError,
                    ClientError,
                    OSError,
                ) as err:
                    result["queue_error"] = (
                        "MA 更新待播列表多次超时。请稍后重试。"
                        if isinstance(err, TimeoutError)
                        else f"MA 未能更新待播列表 ({type(err).__name__})。"
                    )
        if selected and self._same_queue(selected):
            self._observe(selected.queue_id)
        return result

    async def _run_chat(
        self, user: User, conversation: Conversation, data: dict[str, Any], run: ChatRun
    ) -> None:
        try:
            with user_auth_context(user):
                async with conversation.lock:
                    run.finish(
                        await self._chat(
                            user,
                            conversation,
                            data,
                            on_progress=run.progress,
                            on_reply=run.answer,
                            turn=run.turn,
                        )
                    )
        except asyncio.CancelledError:
            run.fail("回复已取消。")
            raise
        except (MusicBuddyError, MusicAssistantError, ClientError, TimeoutError, OSError) as err:
            run.fail(str(err) or "音乐搭子暂时没有回应。")
        except Exception:
            self.logger.exception("MusicBuddy chat failed")
            run.fail("音乐搭子回复失败。请重试。")

    def _remember_messages(
        self, user: User, account_id: str, program: Program, turn: str, client_key: object = None
    ) -> None:
        aliases = self._message_aliases.setdefault((user.user_id, account_id), {})
        if program.assistant_message_id:
            aliases[history_key(program.session_id, program.assistant_message_id)] = turn
        if program.user_message_id and isinstance(client_key, str) and 0 < len(client_key) < 200:
            aliases[history_key(program.session_id, program.user_message_id)] = client_key
        while len(aliases) > 256:
            aliases.pop(next(iter(aliases)))

    def _publish_continuation(self, user: User, account_id: str, program: Program) -> None:
        if not program.reply:
            return
        conversation = self._conversations.setdefault(user.user_id, Conversation())
        if conversation.lock.locked():
            return
        conversation.account_id = account_id
        conversation.program = program
        conversation.turn = uuid4().hex
        self._remember_messages(user, account_id, program, conversation.turn)
        self._dialog_revisions.setdefault(user.user_id, {})[account_id] = conversation.turn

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
        """Retry transient failures without replaying an already applied replacement."""
        controller = self.mass.player_queues
        station = self._stations[queue.queue_id]
        original = tuple(
            item.queue_item_id for item in controller.items(queue.queue_id, limit=queue.items)
        )
        resolved: list[tuple[int, Any]] | None = None
        submitted = False

        def check_context() -> None:
            if (
                self._closing
                or not self._same_queue(queue)
                or not self._enabled(user)
                or self._stations.get(queue.queue_id) is not station
                or station.get("session") != program.session_id
                or station.get("user") != user.user_id
                or station.get("account") != account.instance_id
            ):
                raise MusicBuddyError("播放器或会话已更改。推荐未入队。")

        for attempt in range(QUEUE_SYNC_ATTEMPTS):
            check_context()
            items = controller.items(queue.queue_id, limit=queue.items)
            applied = bool(
                submitted
                and resolved
                and [self._target(station, item) for item in items]
                == [track.item_id for _, track in resolved]
            )
            if not applied and tuple(item.queue_item_id for item in items) != original:
                raise MusicBuddyError("待播列表已更改。已取消自动重试。")
            try:
                async with asyncio.timeout(QUEUE_SYNC_TIMEOUT):
                    if resolved is None:
                        resolved = await self._tracks(account, [song.id for song in program.songs])
                    if not resolved:
                        raise MusicBuddyError("没有可播放的推荐曲目。")
                    check_context()
                    if applied:
                        # play_media may time out after loading the queue. Preserve that list
                        # and its position if playback already started.
                        if not (
                            queue.state == PlaybackState.PLAYING
                            and queue.current_item
                            and queue.current_item.queue_item_id
                            in {item.queue_item_id for item in items}
                        ):
                            await controller.play_index(queue.queue_id, items[0].queue_item_id)
                    else:
                        current = controller.items(queue.queue_id, limit=queue.items)
                        if tuple(item.queue_item_id for item in current) != original:
                            raise MusicBuddyError("待播列表已更改。已取消自动重试。")
                        submitted = True
                        await controller.play_media(
                            queue.queue_id,
                            [track for _, track in resolved],
                            option=QueueOption.REPLACE,
                            shuffle=False,
                        )
                break
            except (TimeoutError, ClientError, OSError) as err:
                self.logger.warning(
                    "MusicBuddy queue update attempt %s/%s failed (%s)",
                    attempt + 1,
                    QUEUE_SYNC_ATTEMPTS,
                    type(err).__name__,
                )
                if attempt + 1 == QUEUE_SYNC_ATTEMPTS:
                    check_context()
                    current = controller.items(queue.queue_id, limit=queue.items)
                    if (
                        submitted
                        and resolved
                        and [self._target(station, item) for item in current]
                        == [track.item_id for _, track in resolved]
                        and queue.state == PlaybackState.PLAYING
                        and queue.current_item
                        and queue.current_item.queue_item_id
                        in {item.queue_item_id for item in current}
                    ):
                        break
                    raise
                await asyncio.sleep(QUEUE_SYNC_BACKOFF * 2**attempt)
        check_context()
        assert resolved is not None
        ids = {track.item_id: song_id for song_id, track in resolved}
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

    def _narratable(self, station: dict[str, Any], item: QueueItem) -> bool:
        return bool(
            item.media_type == MediaType.TRACK
            and item.media_item
            and not self._ours(item)
            and (not item.userid or item.userid == station["user"])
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
        self._cancel_refill(key)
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
        self._speech_retry.pop(key, None)
        if self._pending == user.user_id:
            self._save_pending(None)
        self._mirror(user, CONF_BUDDY, enabled)
        self._observe(key)
        return enabled

    async def _queue_event(self, event: Any) -> None:
        if self._pending:
            user = await self.mass.webserver.auth.get_user(self._pending)
            if user and self._pending == user.user_id and (accounts := self._accounts(user)):
                with user_auth_context(user):
                    if self._active_queue():
                        self._toggle(user, {"account_id": accounts[0].instance_id, "enabled": True})
        self._observe(str(event.object_id))

    def _observe(self, queue_id: str) -> None:
        """Follow MA playback after the page closes. Never change the underlying track."""
        controller = self.mass.player_queues
        station = self._stations.get(queue_id)
        if not station or not (queue := controller.get(queue_id)):
            return
        self._consider_refill(queue, station)
        item = queue.current_item
        voice = self._voice(station)
        # Reopening a pre-existing stream can momentarily pause the same queue.
        prior = self._playing.get(queue_id)
        if (
            queue_id in self._mix_starting
            and station.get("enabled")
            and prior
            and voice == prior[1]
            and (item is None or item.queue_item_id == prior[0])
        ):
            return
        key = (
            (item.queue_item_id, voice)
            if (
                station.get("enabled")
                and station.get("session")
                and voice
                and item
                and queue.state == PlaybackState.PLAYING
                and self._narratable(station, item)
            )
            else None
        )
        task = self._speaking.get(queue_id)
        if task and self._playing.get(queue_id) != key:
            task.cancel()
            self._speaking.pop(queue_id, None)
            task = None
        if self._playing.get(queue_id) != key:
            self._speech_retry.pop(queue_id, None)
        self._playing[queue_id] = key
        if not key or not item or not voice:
            return
        if self._last_spoken.get(queue_id) == key or (task and not task.done()):
            return
        if self._speech_retry.get(queue_id, 0) > monotonic():
            return
        self._speech_retry[queue_id] = monotonic() + 20
        self._speaking[queue_id] = self.mass.create_task(
            self._speak(queue_id, station, item, voice)
        )

    def _cancel_refill(self, queue_id: str) -> None:
        if task := self._refilling.pop(queue_id, None):
            task.cancel()
        self._refill_retry.pop(queue_id, None)

    def _needs_refill(self, queue: PlayerQueue, station: dict[str, Any]) -> bool:
        return bool(
            not self._closing
            and station.get("enabled")
            and station.get("session")
            and queue.available
            and queue.state == PlaybackState.PLAYING
            and queue.current_item
            and queue.current_index is not None
            and 0 < queue.items - queue.current_index <= REFILL_REMAINING
            and self._target(station, queue.current_item)
        )

    def _consider_refill(self, queue: PlayerQueue, station: dict[str, Any]) -> None:
        """Refill on playback events, independently of the page and voice setting."""
        queue_id = queue.queue_id
        if not self._needs_refill(queue, station):
            if (
                not station.get("enabled")
                or queue.state != PlaybackState.PLAYING
                or not queue.available
            ):
                if task := self._refilling.pop(queue_id, None):
                    task.cancel()
            return
        task = self._refilling.get(queue_id)
        if (task and not task.done()) or self._refill_retry.get(queue_id, 0) > monotonic():
            return
        self._refill_retry[queue_id] = monotonic() + REFILL_RETRY_SECONDS
        task = self.mass.create_task(self._refill(queue_id, station))
        if task:
            self._refilling[queue_id] = task

    async def _refill(self, queue_id: str, station: dict[str, Any]) -> None:
        session = station["session"]
        controller = self.mass.player_queues

        def current() -> PlayerQueue | None:
            queue = controller.get(queue_id)
            if (
                self._stations.get(queue_id) is station
                and station.get("session") == session
                and queue
                and self._needs_refill(queue, station)
            ):
                return queue
            return None

        try:
            user = await self.mass.webserver.auth.get_user(station["user"])
            if not self._can_control(user, queue_id) or not (queue := current()):
                return
            with user_auth_context(user):
                account = self._account(user, station["account"])
                target = queue.current_item
                client, song_id = await self._context(station, target)
                track = target.media_item
                context = {
                    "current_track": {
                        "song_id": song_id,
                        "song_name": target.name,
                        "album_name": getattr(getattr(track, "album", None), "name", ""),
                        "singer_name": ", ".join(a.name for a in getattr(track, "artists", ())),
                    }
                }
                if station.get("scene"):
                    context["scene_mode"] = station["scene"]
                async with asyncio.timeout(45):
                    program = await client.continue_program(session, song_id, context=context)
                    resolved = (
                        await self._tracks(account, [song.id for song in program.songs])
                        if program.songs
                        else []
                    )
                if not (queue := current()) or not self._can_control(user, queue_id):
                    return
                existing = {
                    self._target(station, item)
                    for item in controller.items(queue_id, limit=queue.items)
                }
                additions = []
                ids = {}
                for numeric_id, track in resolved:
                    if track.item_id not in existing:
                        additions.append(track)
                        ids[track.item_id] = numeric_id
                        existing.add(track.item_id)
                if not additions:
                    self._publish_continuation(user, account.instance_id, program)
                    self.logger.info(
                        "MusicBuddy continuation returned no new playable songs; will retry"
                    )
                    return
                # Store IDs before MA emits the queue event, so narration can resolve them.
                old_songs = station["songs"]
                station["songs"] = {**old_songs, **ids}
                try:
                    await controller.play_media(
                        queue_id, additions, option=QueueOption.ADD, shuffle=False
                    )
                except BaseException:
                    station["songs"] = old_songs
                    raise
                station["session"] = program.session_id
                self._sessions.setdefault(user.user_id, {})[account.instance_id] = (
                    program.session_id
                )
                self.mass.config.set(f"{self._settings_key}/sessions", self._sessions)
                self.mass.config.set(f"{self._settings_key}/stations", self._stations)
                self._publish_continuation(user, account.instance_id, program)
                self.logger.info("MusicBuddy appended %d recommended songs", len(additions))
        except (ClientError, MusicAssistantError, MusicBuddyError, TimeoutError, OSError) as err:
            self.logger.warning(
                "MusicBuddy continuation failed (%s); will retry", type(err).__name__
            )
        finally:
            if self._refilling.get(queue_id) is asyncio.current_task():
                self._refilling.pop(queue_id, None)

    async def _speak(
        self, queue_id: str, station: dict[str, Any], target: QueueItem, voice: str
    ) -> None:
        """Mix QQ's speech into the music PCM before MA encodes it for the player."""
        session = station["session"]

        def current() -> bool:
            owner = self._speaking.get(queue_id)
            return owner is asyncio.current_task() and self._external_current(
                station, target, session, voice
            )

        try:
            async with asyncio.timeout(25):
                client, song_id = await self._context(station, target)
                if not current():
                    return
                while True:
                    narration = await client.narration(session, song_id, voice)
                    if not current():
                        return
                    if narration.text:
                        self._descriptions[queue_id] = target.queue_item_id, narration.text
                    if narration.urls:
                        break
                    await asyncio.sleep(NARRATION_RETRY_INTERVAL)
                if not all(_allowed_voice_url(url, self._hosts()) for url in narration.urls):
                    self.logger.warning("MusicBuddy narration URL is outside configured domains")
                    return
                pcm = await self._decode(narration.urls)
            if not pcm or self._playing.get(queue_id) != (target.queue_item_id, voice):
                return
            controller = self.mass.player_queues
            queue = controller.get(queue_id)
            if (
                not queue
                or not queue.available
                or queue.state != PlaybackState.PLAYING
                or not queue.current_item
                or queue.current_item.queue_item_id != target.queue_item_id
            ):
                return
            user = await self.mass.webserver.auth.get_user(station["user"])
            if not self._can_control(user, queue_id):
                raise MusicBuddyError("Player access revoked")
            if not current():
                return
            if self._mixer is None:
                raise MusicBuddyError("MusicBuddy stream mixer is not loaded")
            # A stream opened before the plugin was installed has no tap. Reopen the
            # same queue item at its current time to attach it without replacing metadata.
            active = await self._mixer.wait_active(queue_id, 3, target.queue_item_id)
            if not current():
                return
            if not active:
                self._mix_starting[queue_id] = asyncio.current_task()
                try:
                    with user_auth_context(user):
                        await controller.play_index(
                            queue_id,
                            target.queue_item_id,
                            seek_position=max(0, queue.corrected_elapsed_time),
                        )
                    if not await self._mixer.wait_active(queue_id, 15, target.queue_item_id):
                        raise MusicBuddyError("Current music stream did not become available")
                finally:
                    if self._mix_starting.get(queue_id) is asyncio.current_task():
                        self._mix_starting.pop(queue_id, None)
            if not current():
                return
            await self._mixer.play(queue_id, target.queue_item_id, pcm)
            if not current():
                return
            self._last_spoken[queue_id] = target.queue_item_id, voice
            self._speech_retry.pop(queue_id, None)
            self.logger.info("MusicBuddy narration mixed into the music stream")
        except NoNarrationMatch as err:
            if self._speaking.get(queue_id) is asyncio.current_task():
                self._speech_retry[queue_id] = monotonic() + 300
            self.logger.info("MusicBuddy skipped external narration: %s", err)
        except (
            ClientError,
            TimeoutError,
            MusicAssistantError,
            MusicBuddyError,
            OSError,
        ) as err:
            self.logger.warning("MusicBuddy narration failed (%s); will retry", type(err).__name__)

    def _description(self, queue_id: str, tracks: list[dict[str, Any]]) -> str:
        target, text = self._descriptions.get(queue_id, ("", ""))
        return text if tracks and tracks[0]["queue_item_id"] == target else ""

    @staticmethod
    def _finish_lookup(tasks: dict[Any, Any], key: Any, task: asyncio.Task[Any]) -> None:
        if tasks.get(key) is task:
            tasks.pop(key, None)
        if not task.cancelled():
            task.exception()  # A stopped caller may have left a shared lookup without waiters.

    async def _matched_song(self, user: User, account: QQMusicProvider, target: QueueItem) -> int:
        profile = TrackIdentity.read(target.media_item, target.duration)
        if not profile.searchable:
            raise NoNarrationMatch("Source track has insufficient matching metadata")
        key = user.user_id, account.instance_id, profile
        if (cached := self._song_matches.get(key)) and cached[0] > monotonic():
            if cached[1] is None:
                raise NoNarrationMatch("No reliable QQ match for this track")
            return cached[1]

        async def search() -> int | None:
            try:
                media = target.media_item
                artists = " ".join(a.name for a in getattr(media, "artists", ()) or ())
                query = f"{media.name} {artists}".strip()[:250]
                with user_auth_context(user):
                    async with asyncio.timeout(10):
                        result = await account.search(query, [MediaType.TRACK], limit=8)
                        mid = await asyncio.to_thread(
                            choose_match, profile, result.tracks, account.instance_id
                        )
                        song_id = await account._resolve_song_id(mid) if mid else None
                self._song_matches[key] = monotonic() + (21600 if song_id else 300), song_id
                while len(self._song_matches) > 256:
                    self._song_matches.pop(next(iter(self._song_matches)))
                return song_id
            finally:
                if self._match_tasks.get(key) is asyncio.current_task():
                    self._match_tasks.pop(key, None)

        if key not in self._match_tasks:
            task = asyncio.create_task(search())
            self._match_tasks[key] = task
            task.add_done_callback(lambda done: self._finish_lookup(self._match_tasks, key, done))
        song_id = await asyncio.shield(self._match_tasks[key])
        if song_id is None:
            raise NoNarrationMatch("No reliable QQ match for this track")
        return song_id

    async def _prepare_intro(
        self, station: dict[str, Any], client: MusicBuddy, song_id: int
    ) -> None:
        key = station["user"], station["account"], station["session"], song_id
        if self._prepared_intros.get(key, 0) > monotonic():
            return

        async def prepare() -> None:
            try:
                await client.prepare_song(key[2], song_id)
                self._prepared_intros[key] = monotonic() + 600
                while len(self._prepared_intros) > 256:
                    self._prepared_intros.pop(next(iter(self._prepared_intros)))
            finally:
                if self._intro_tasks.get(key) is asyncio.current_task():
                    self._intro_tasks.pop(key, None)

        if key not in self._intro_tasks:
            task = asyncio.create_task(prepare())
            self._intro_tasks[key] = task
            task.add_done_callback(lambda done: self._finish_lookup(self._intro_tasks, key, done))
        await asyncio.shield(self._intro_tasks[key])

    def _external_current(
        self, station: dict[str, Any], target: QueueItem, session: str, voice: str | None
    ) -> bool:
        queue = self.mass.player_queues.get(target.queue_id)
        return bool(
            not self._closing
            and self._stations.get(target.queue_id) is station
            and station.get("enabled")
            and station.get("session") == session
            and voice
            and self._voice(station) == voice
            and queue
            and queue.available
            and queue.state == PlaybackState.PLAYING
            and queue.current_item
            and queue.current_item.queue_item_id == target.queue_item_id
            and self._narratable(station, target)
        )

    async def _context(self, station: dict[str, Any], target: QueueItem) -> tuple[MusicBuddy, int]:
        user = await self.mass.webserver.auth.get_user(station["user"])
        if not user or not self._narratable(station, target):
            raise MusicBuddyError("Song no longer available")
        if not self._can_control(user, target.queue_id):
            raise MusicBuddyError("Player access revoked")
        account = self._account(user, station["account"])
        client = build_client(account)
        if mid := self._target(station, target):
            song_id = station["songs"].get(mid) or await account._resolve_song_id(mid)
            return client, song_id
        session, voice = station["session"], self._voice(station)
        if not self._external_current(station, target, session, voice):
            raise MusicBuddyError("External narration is no longer enabled")
        song_id = await self._matched_song(user, account, target)
        user = await self.mass.webserver.auth.get_user(station["user"])
        if (
            station["account"] != account.instance_id
            or not self._external_current(station, target, session, voice)
            or not self._can_control(user, target.queue_id)
        ):
            raise MusicBuddyError("Playback or access changed while matching")
        await self._prepare_intro(station, client, song_id)
        if station["account"] != account.instance_id or not self._external_current(
            station, target, session, voice
        ):
            raise MusicBuddyError("Playback changed while preparing narration")
        return client, song_id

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
        if not target or not self._narratable(station, target):
            return
        if not self._target(station, target) and (
            not self._voice(station) or queue.state != PlaybackState.PLAYING
        ):
            return
        session = station["session"]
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
            current = self.mass.player_queues.get(queue.queue_id)
            if (
                text
                and self._stations.get(queue.queue_id) is station
                and station.get("enabled")
                and station.get("session") == session
                and current
                and current.current_item
                and current.current_item.queue_item_id == key
            ):
                self._descriptions[queue.queue_id] = key, text
        except MusicBuddyError, MusicAssistantError, TimeoutError, ClientError, OSError:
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
