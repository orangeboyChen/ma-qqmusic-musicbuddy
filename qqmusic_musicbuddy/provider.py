"""Serve the MusicBuddy page and add its recommendations to Music Assistant."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import web
from music_assistant.controllers.webserver.helpers.auth_middleware import get_current_user
from music_assistant.models.plugin import PluginProvider
from music_assistant.providers.qqmusic import QQMusicProvider
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    MediaType,
    PlaybackState,
    QueueOption,
    StreamType,
)
from music_assistant_models.errors import MediaNotFoundError, MusicAssistantError
from music_assistant_models.media_items import AudioFormat, ProviderMapping, SoundEffect, Track
from music_assistant_models.streamdetails import StreamDetails
from qqmusic_api.core.exceptions import CgiApiException, GlobalApiError, HTTPError
from qqmusic_api.core.request import CgiRequest

from .client import MAX_TRACKS, MusicBuddy, MusicBuddyError, Program, Song
from .weather import city_weather, location_weather

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.auth import User
    from music_assistant_models.player_queue import PlayerQueue

CONF_NARRATION_HOSTS = "narration_hosts"
DEFAULT_NARRATION_HOSTS = "qq.com,gtimg.cn,gtimg.com,qpic.cn"
DEFAULT_VOICES = {"timbre_luming": "鹿鸣", "timbre_jinyi": "晋一"}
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
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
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


@dataclass(frozen=True)
class Clip:
    """One expiring QQ MusicBuddy voice segment."""

    name: str
    url: str
    expires_at: float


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
        self._selected_voices: dict[str, str | None] = {}
        self._clips: dict[str, Clip] = {}
        self._unregister_original_page: Callable[[], None] | None = None

    async def loaded_in_mass(self) -> None:
        """Register a static page without inheriting the provider page's opaque origin."""
        self._unregister_original_page = self.mass.webserver.register_dynamic_route(
            ORIGINAL_PAGE_ROUTE, serve_original_page, method="GET"
        )

    async def unload(self, is_removed: bool = False) -> None:
        """Unregister the static original-page host when MA unloads the plugin."""
        if self._unregister_original_page is not None:
            self._unregister_original_page()
            self._unregister_original_page = None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Configure narration CDN hosts."""
        return (
            ConfigEntry(
                key=CONF_NARRATION_HOSTS,
                type=ConfigEntryType.STRING,
                label="Narration domains",
                description="Comma-separated QQ narration domains.",
                default_value=DEFAULT_NARRATION_HOSTS,
                required=False,
                advanced=True,
            ),
        )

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
        items = self.mass.player_queues.items(queue.queue_id, offset=offset)
        tracks = []
        for index, item in enumerate(items, start=offset + 1):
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
            "current_id": offset + 1 if queue.current_item and tracks else None,
            "elapsed": max(0, queue.corrected_elapsed_time),
            "playing": queue.state == PlaybackState.PLAYING,
        }

    def _page_state(self, user: User) -> dict[str, Any]:
        voices = DEFAULT_VOICES
        return {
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
        if request.method == "GET" and path in {"", "original"}:
            provider_path = request.path.rsplit("/", 1)[0] + "/"
            # The trusted outer page can ask for device location; QQ still runs in an opaque frame.
            # The fragment keeps the existing short-lived MA provider address out of HTTP requests.
            raise web.HTTPFound(f"/qqmusic-musicbuddy/view#{provider_path}")
        if request.method == "GET" and path == "state":
            return web.json_response(self._page_state(user))
        if request.method != "POST" or path not in {
            "chat",
            "queue",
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

        if path == "voice":
            voice = data.get("voice")
            if "voice" not in data or (
                voice is not None and (not isinstance(voice, str) or voice not in DEFAULT_VOICES)
            ):
                return web.json_response(
                    {"error": "Select an available MusicBuddy voice."}, status=400
                )
            self._selected_voices[user.user_id] = voice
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
                await self._transport(data)
                return web.json_response(self._player_snapshot())
            except (MusicBuddyError, MusicAssistantError) as err:
                return web.json_response({"error": str(err)}, status=400)

        conversation = self._conversations.setdefault(user.user_id, Conversation())
        async with conversation.lock:
            try:
                if path == "reset":
                    conversation.account_id = None
                    conversation.program = None
                    conversation.turn = None
                    return web.json_response({})
                if path == "chat":
                    return web.json_response(await self._chat(user, conversation, data))
                return web.json_response(await self._queue(user, conversation, data))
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
        return await location_weather(self.mass.http_session, latitude, longitude)

    async def _transport(self, data: dict[str, Any]) -> None:
        """Use MA's existing playback handoff for tracks already in its local queue."""
        queue = self._active_queue()
        if queue is None:
            raise MusicBuddyError("Music Assistant 还没有可用的播放器。")
        if not queue.items:
            raise MusicBuddyError("MA 待播队列为空。请先从本地曲库加入曲目。")

        controller = self.mass.player_queues
        item_id = data.get("item")
        seek = data.get("seek")
        if not isinstance(item_id, str) or not item_id:
            raise MusicBuddyError("请选择 MA 待播列表中的本地曲目。")
        if seek is not None and (type(seek) not in (int, float) or not 0 <= seek <= 86_400_000):
            raise MusicBuddyError("播放进度无效。")

        is_current = bool(queue.current_item and queue.current_item.queue_item_id == item_id)
        if is_current and seek is None and queue.state == PlaybackState.PLAYING:
            await controller.pause(queue.queue_id)
            return

        items = controller.items(queue.queue_id, limit=queue.items)
        if not any(item.queue_item_id == item_id for item in items):
            raise MusicBuddyError("待播列表已更新。请选择当前列表中的曲目。")
        for item in items:
            mappings = item.media_item.provider_mappings if item.media_item else ()
            providers = {mapping.provider_domain for mapping in mappings if mapping.available}
            if providers != {"filesystem_local"}:
                raise MusicBuddyError("请在 MA 使用由本地曲库曲目组成的队列。")
        if queue.autoplay_enabled or queue.is_dynamic:
            raise MusicBuddyError("此队列会自动获取曲目。请在 MA 选择现有的本地曲目队列。")

        if is_current and seek is None and queue.state == PlaybackState.PAUSED:
            await controller.resume(queue.queue_id)
        else:
            await controller.play_index(
                queue.queue_id, item_id, seek_position=int((seek or 0) / 1000)
            )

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
        if not isinstance(scene, str):
            raise MusicBuddyError("Invalid scene")
        program = await build_client(account).chat(
            prior.session_id if prior else None,
            message.strip(),
            limit=MAX_TRACKS,
            scene=scene,
        )
        conversation.account_id = account.instance_id
        conversation.program = program
        conversation.turn = uuid4().hex
        return {
            "turn": conversation.turn,
            "reply": program.reply,
            "progress": program.progress,
            "songs": [{"id": song.id, "title": song.title} for song in program.songs],
        }

    def _account(self, user: User, account_id: object) -> QQMusicProvider:
        for account in self._accounts(user):
            if account.instance_id == account_id:
                return account
        raise MusicBuddyError("Select a connected QQ Music source in Music Assistant.")

    async def _queue(
        self, user: User, conversation: Conversation, data: dict[str, Any]
    ) -> dict[str, Any]:
        program = conversation.program
        if not program or not conversation.turn or conversation.turn != data.get("turn"):
            raise MusicBuddyError("Ask MusicBuddy for a fresh recommendation first.")
        account = self._account(user, conversation.account_id)
        queue_id = data.get("queue_id")
        if not isinstance(queue_id, str) or not any(
            queue.queue_id == queue_id and queue.available
            for queue in self.mass.player_queues.all_queues()
        ):
            raise MusicBuddyError("Choose an available Music Assistant player.")
        timbre = data.get("timbre")
        if timbre is not None and (not isinstance(timbre, str) or timbre not in DEFAULT_VOICES):
            raise MusicBuddyError("Select an available MusicBuddy voice.")

        now = monotonic()
        self._clips = {
            clip_id: clip for clip_id, clip in self._clips.items() if clip.expires_at > now
        }
        client = build_client(account)
        media: list[SoundEffect | Track] = []
        pending_clips: dict[str, Clip] = {}
        skipped: list[int] = []
        narration_missing: list[int] = []
        for song in program.songs:
            try:
                track = await account.get_track(str(song.id))
            except MediaNotFoundError:
                skipped.append(song.id)
                continue
            if not track.available:
                skipped.append(song.id)
                continue
            if timbre is not None:
                new_clips = await self._narration(client, program, song, track.name, timbre)
                if not new_clips:
                    narration_missing.append(song.id)
                pending_clips.update(new_clips)
                media.extend(self._effect(clip_id, clip) for clip_id, clip in new_clips.items())
            media.append(track)
        if not media:
            raise MusicBuddyError("The QQ Music source could not resolve the recommended songs.")

        self._clips.update(pending_clips)
        try:
            await self.mass.player_queues.play_media(queue_id, media, option=QueueOption.NEXT)
        except BaseException:
            for clip_id in pending_clips:
                self._clips.pop(clip_id, None)
            raise
        conversation.turn = None
        return {
            "tracks": len(media) - len(pending_clips),
            "clips": len(pending_clips),
            "skipped_songs": skipped,
            "songs_without_narration": narration_missing,
        }

    async def _narration(
        self, client: MusicBuddy, program: Program, song: Song, title: str, timbre: str
    ) -> dict[str, Clip]:
        try:
            narration = await client.narration(program.session_id, song.id, timbre)
        except MusicBuddyError:
            return {}
        hosts = self._hosts()
        if not all(_allowed_voice_url(url, hosts) for url in narration.urls):
            return {}
        return {
            uuid4().hex: Clip(f"MusicBuddy · {title}", url, narration.expires_at)
            for url in narration.urls
        }

    def _effect(self, clip_id: str, clip: Clip) -> SoundEffect:
        return SoundEffect(
            item_id=clip_id,
            provider=self.instance_id,
            name=clip.name,
            provider_mappings={
                ProviderMapping(
                    item_id=clip_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    is_unique=True,
                )
            },
        )

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """Resolve only the voice segment that was queued for this plugin."""
        clip = self._clips.get(item_id)
        remaining = int(clip.expires_at - monotonic()) if clip else 0
        if media_type != MediaType.SOUND_EFFECT or clip is None or remaining <= 0:
            raise MediaNotFoundError("MusicBuddy narration has expired or is unavailable.")
        return StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            media_type=media_type,
            stream_type=StreamType.HTTP,
            audio_format=AudioFormat(content_type=ContentType.try_parse(urlsplit(clip.url).path)),
            path=clip.url,
            expiration=remaining,
        )
