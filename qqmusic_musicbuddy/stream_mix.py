"""Mix one QQ speech clip into the PCM stream MA already sends to the player."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from music_assistant_models.enums import ContentType
from music_assistant_models.errors import MusicAssistantError
from music_assistant_models.media_items import AudioFormat

FormatKey = tuple[str, int, int, int]


def format_key(fmt: AudioFormat) -> FormatKey:
    return fmt.content_type.value, fmt.sample_rate, fmt.channels, fmt.bit_depth


@dataclass(eq=False)
class Speech:
    item_id: str
    pcm: bytes
    session_id: str | None = None
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    consumed: bool = False
    receivers: set[int] = field(default_factory=set)
    completed: set[int] = field(default_factory=set)
    conversions: dict[FormatKey, asyncio.Task[bytes]] = field(default_factory=dict)


@dataclass
class Playback:
    speech: Speech | None = None
    offset: int = 0
    converted: bytes = b""
    gain: float = 1.0


class StreamMixer:
    """Tap MA's PCM producers, preserving the queue and downstream encoder."""

    def __init__(self, streams: Any, logger: Any) -> None:
        self.streams = streams
        self.logger = logger
        self.pending: dict[str, Speech] = {}
        self.active: dict[str, set[int]] = {}
        self.formats: dict[int, tuple[str | None, AudioFormat]] = {}
        self.sessions: dict[int, str | None] = {}
        self.preparing: set[Speech] = set()
        self.hooks: dict[str, tuple[Any, Any]] = {}
        self.closed = False

    def install(self) -> None:
        for name in ("_flow_audio_input", "_item_audio_input", "_part_audio_input"):
            original = getattr(self.streams, name)
            parameters = inspect.signature(original)
            wrapper = self._wrapper(original, parameters)
            self.hooks[name] = original, wrapper
            setattr(self.streams, name, wrapper)

    def _wrapper(self, original: Any, parameters: inspect.Signature) -> Any:
        def wrapped(*args: Any, **kwargs: Any) -> AsyncGenerator[bytes]:
            values = parameters.bind(*args, **kwargs).arguments
            queue = values.get("queue")
            item = values.get("queue_item")
            queue_id = queue.queue_id if queue is not None else item.queue_id
            fmt = values.get("pcm_format") or values["stream"].pcm_format
            # Flow spans multiple items. Per-item streams must match the selected track.
            item_id = item.queue_item_id if item is not None else None
            return self.mix(
                queue_id, item_id, fmt, original(*args, **kwargs), values.get("session_id")
            )

        return wrapped

    def close(self) -> None:
        self.closed = True
        for queue_id in tuple(self.pending):
            self.cancel(queue_id)
        for speech in tuple(self.preparing):
            for task in speech.conversions.values():
                task.cancel()
        for name, (original, wrapper) in self.hooks.items():
            if getattr(self.streams, name) is wrapper:
                setattr(self.streams, name, original)
        self.hooks.clear()

    def cancel(self, queue_id: str) -> None:
        if speech := self.pending.pop(queue_id, None):
            speech.finished.set()
            for task in speech.conversions.values():
                task.cancel()

    def _conversion(self, speech: Speech, fmt: AudioFormat) -> asyncio.Task[bytes]:
        key = format_key(fmt)
        if key not in speech.conversions:
            speech.conversions[key] = asyncio.create_task(self._convert(speech.pcm, fmt))
        return speech.conversions[key]

    def _session(self, queue_id: str) -> str | None:
        mass = getattr(self.streams, "mass", None)
        data = mass.player_queues.queue_data_or_none(queue_id) if mass is not None else None
        return data.session_id if data else None

    def _receivers(self, queue_id: str, item_id: str | None, session_id: str | None) -> set[int]:
        return {
            receiver
            for receiver in self.active.get(queue_id, ())
            if (item_id is None or self.formats[receiver][0] in (None, item_id))
            and (session_id is None or self.sessions[receiver] in (None, session_id))
        }

    async def wait_active(self, queue_id: str, seconds: float, item_id: str | None = None) -> bool:
        try:
            async with asyncio.timeout(seconds):
                while (
                    not self._receivers(queue_id, item_id, self._session(queue_id))
                    and not self.closed
                ):
                    await asyncio.sleep(0.05)
        except TimeoutError:
            return False
        return bool(self._receivers(queue_id, item_id, self._session(queue_id)))

    async def play(self, queue_id: str, item_id: str, pcm: bytes) -> None:
        if not pcm or len(pcm) % 2:
            raise MusicAssistantError("Invalid speech PCM")
        self.cancel(queue_id)
        speech = Speech(item_id, pcm, self._session(queue_id))
        self.preparing.add(speech)
        try:
            # Conversion happens on the caller task while the music producer keeps yielding.
            conversions = [
                self._conversion(speech, self.formats[receiver][1])
                for receiver in self._receivers(queue_id, item_id, speech.session_id)
            ]
            if conversions:
                await asyncio.gather(*conversions)
            if self.closed:
                raise MusicAssistantError("MusicBuddy stream mixer is closed")
            speech.receivers = self._receivers(queue_id, item_id, speech.session_id)
            self.pending[queue_id] = speech
            self.preparing.discard(speech)
            async with asyncio.timeout(len(pcm) / 48000 + 45):
                await speech.finished.wait()
            if not speech.consumed:
                raise MusicAssistantError("Music stream ended before narration finished")
        finally:
            self.preparing.discard(speech)
            for task in speech.conversions.values():
                task.cancel()
            if self.pending.get(queue_id) is speech:
                del self.pending[queue_id]

    async def _convert(self, pcm: bytes, fmt: AudioFormat) -> bytes:
        from music_assistant.helpers.ffmpeg import get_ffmpeg_stream

        async def input_audio() -> AsyncGenerator[bytes]:
            yield pcm

        chunks = bytearray()
        async for chunk in get_ffmpeg_stream(
            audio_input=input_audio(),
            input_format=AudioFormat(
                content_type=ContentType.PCM_S16LE, sample_rate=24000, channels=1, bit_depth=16
            ),
            output_format=fmt,
        ):
            chunks.extend(chunk)
        return bytes(chunks)

    async def mix(
        self,
        queue_id: str,
        item_id: str | None,
        fmt: AudioFormat,
        source: AsyncGenerator[bytes],
        session_id: str | None = None,
    ) -> AsyncGenerator[bytes]:
        state = Playback()
        receiver = id(state)
        self.active.setdefault(queue_id, set()).add(receiver)
        self.formats[receiver] = item_id, fmt
        self.sessions[receiver] = session_id
        waiting = self.pending.get(queue_id)
        if waiting and receiver in self._receivers(queue_id, waiting.item_id, waiting.session_id):
            waiting.receivers.add(receiver)
        frame_size = fmt.channels * (fmt.bit_depth // 8)
        try:
            async with aclosing(source):
                async for chunk in source:
                    speech = self.pending.get(queue_id)
                    if (
                        self.closed
                        or speech is None
                        or (item_id is not None and item_id != speech.item_id)
                        or (
                            speech.session_id is not None
                            and session_id not in (None, speech.session_id)
                        )
                    ):
                        if state.gain != 1.0:
                            # Finish releasing the ducking even after a toggle or cancelled clip.
                            yield await asyncio.to_thread(mix_chunk, chunk, b"", fmt, state)
                        else:
                            yield chunk
                        continue
                    if state.speech is not speech:
                        try:
                            conversion = self._conversion(speech, fmt)
                            if not conversion.done():
                                # New output format: keep music flowing while it prepares.
                                yield chunk
                                continue
                            converted = conversion.result()
                            if not converted or len(converted) % frame_size:
                                raise ValueError("Unaligned speech samples")
                        except MusicAssistantError, OSError, ValueError:
                            self.logger.exception("MusicBuddy could not convert the speech clip")
                            self.cancel(queue_id)
                            yield chunk
                            continue
                        if self.closed or self.pending.get(queue_id) is not speech:
                            yield chunk
                            continue
                        state.speech = speech
                        state.offset = 0
                        state.converted = converted
                    if len(chunk) % frame_size:
                        # Preserve a malformed upstream chunk rather than corrupt the player stream.
                        yield chunk
                        continue
                    voice = state.converted[state.offset : state.offset + len(chunk)]
                    state.offset += len(voice)
                    try:
                        output = await asyncio.to_thread(mix_chunk, chunk, voice, fmt, state)
                    except ValueError:
                        self.logger.exception("MusicBuddy PCM mixing failed")
                        self.cancel(queue_id)
                        yield chunk
                        continue
                    yield output
                    if state.offset >= len(state.converted):
                        speech.consumed = True
                        speech.completed.add(receiver)
                        if speech.receivers <= speech.completed:
                            speech.finished.set()
        finally:
            self.formats.pop(receiver, None)
            self.sessions.pop(receiver, None)
            receivers = self.active[queue_id]
            receivers.discard(receiver)
            # A draining old stream cannot complete a clip it never received.
            if (waiting := self.pending.get(queue_id)) and receiver in waiting.receivers:
                waiting.receivers.discard(receiver)
                if waiting.receivers <= waiting.completed:
                    waiting.finished.set()
            if not receivers:
                del self.active[queue_id]


def _samples(data: bytes, fmt: AudioFormat) -> np.ndarray:
    kind = fmt.content_type.value
    if kind in ("s24le", "s24be"):
        packed = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
        if kind.endswith("be"):
            packed = packed[:, ::-1]
        values = packed.astype(np.int32)
        signed = values[:, 0] | values[:, 1] << 8 | values[:, 2] << 16
        return np.where(signed & 0x800000, signed - 0x1000000, signed).astype(np.float64) / 8388608
    dtypes = {
        "s16le": "<i2",
        "s16be": ">i2",
        "s32le": "<i4",
        "s32be": ">i4",
        "f32le": "<f4",
        "f64le": "<f8",
    }
    if kind not in dtypes:
        raise ValueError(f"Unsupported stream PCM {kind}")
    values = np.frombuffer(data, dtype=dtypes[kind]).astype(np.float64)
    if kind.startswith("s"):
        values /= 2 ** (fmt.bit_depth - 1)
    return values


def _pack(values: np.ndarray, fmt: AudioFormat) -> bytes:
    kind = fmt.content_type.value
    if kind.startswith("f"):
        return np.clip(values, -1, 1).astype("<f4" if kind == "f32le" else "<f8").tobytes()
    scale = 2 ** (fmt.bit_depth - 1)
    integers = np.clip(np.rint(values * scale), -scale, scale - 1).astype(np.int64)
    if fmt.bit_depth == 24:
        shifts = np.array([0, 8, 16] if kind.endswith("le") else [16, 8, 0])
        return ((integers[:, None] >> shifts) & 255).astype(np.uint8).tobytes()
    dtype = ("<" if kind.endswith("le") else ">") + ("i2" if fmt.bit_depth == 16 else "i4")
    return integers.astype(dtype).tobytes()


def mix_chunk(music: bytes, speech: bytes, fmt: AudioFormat, state: Playback) -> bytes:
    """Ducking attack/release is sample-based, independent of producer chunk sizes."""
    samples = _samples(music, fmt).reshape(-1, fmt.channels)
    frames = samples.shape[0]
    spoken_frames = len(speech) // (fmt.channels * fmt.bit_depth // 8)
    gains = np.empty(frames, dtype=np.float64)
    level = state.gain
    # Linear ramps are short and bounded, then settle at -12 dB or the original level.
    for start, end, target, seconds in (
        (0, spoken_frames, 0.25, 0.08),
        (spoken_frames, frames, 1.0, 0.25),
    ):
        length = end - start
        if length <= 0:
            continue
        step = 0.75 / (fmt.sample_rate * seconds)
        ramp = np.arange(1, length + 1) * step
        gains[start:end] = level + np.sign(target - level) * np.minimum(abs(target - level), ramp)
        level = float(gains[end - 1])
    state.gain = level
    samples *= gains[:, None]
    if speech:
        samples[:spoken_frames] += _samples(speech, fmt).reshape(-1, fmt.channels)
    return _pack(samples.reshape(-1), fmt)
