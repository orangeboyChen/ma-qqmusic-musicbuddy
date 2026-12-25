"""Numerical PCM checks and in-memory stream delivery. No audio device is used."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
from music_assistant_models.enums import ContentType
from music_assistant_models.errors import MusicAssistantError
from music_assistant_models.media_items import AudioFormat

from qqmusic_musicbuddy.stream_mix import Playback, StreamMixer, _pack, _samples, mix_chunk


async def wait_pending(mixer):
    async with asyncio.timeout(2):
        while not mixer.pending:
            await asyncio.sleep(0.001)


@pytest.mark.parametrize(
    "kind,bits",
    [
        (ContentType.PCM_S16LE, 16),
        (ContentType.PCM_S16BE, 16),
        (ContentType.PCM_S24LE, 24),
        (ContentType.PCM_S24BE, 24),
        (ContentType.PCM_S32LE, 32),
        (ContentType.PCM_S32BE, 32),
        (ContentType.PCM_F32LE, 32),
        (ContentType.PCM_F64LE, 64),
    ],
)
def test_pcm_ducking_clipping_and_release(kind, bits):
    fmt = AudioFormat(content_type=kind, channels=2, sample_rate=1000, bit_depth=bits)
    music = _pack(np.full(2000, 0.4), fmt)
    voice = _pack(np.full(1000, 0.15), fmt)
    state = Playback()
    result = mix_chunk(music, voice, fmt, state)
    samples = _samples(result, fmt).reshape(-1, 2)
    assert len(result) == len(music)
    assert samples[100, 0] == pytest.approx(0.4 * 0.25 + 0.15, abs=0.0001)
    assert samples[-1, 0] == pytest.approx(0.4, abs=0.0001)
    assert state.gain == 1
    assert np.allclose(samples[:, 0], samples[:, 1])
    loud = mix_chunk(music, _pack(np.full(2000, 1.0), fmt), fmt, Playback())
    assert np.max(_samples(loud, fmt)) <= 1.0
    # A zero-voice stream returns to unity gain without changing its duration.
    assert np.allclose(_samples(mix_chunk(music, b"", fmt, state), fmt), 0.4, atol=0.0001)


def test_ramps_do_not_depend_on_music_chunk_sizes():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    music = _pack(np.full(1000, 0.4), fmt)
    voice = _pack(np.full(500, 0.15), fmt)
    whole = mix_chunk(music, voice, fmt, Playback())
    state = Playback()
    output = bytearray()
    for offset in range(0, len(music), 40):
        output.extend(
            mix_chunk(music[offset : offset + 40], voice[offset : offset + 40], fmt, state)
        )
    assert bytes(output) == whole


async def test_stream_mixes_once_in_place_and_restores_original_bytes():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    music = _pack(np.full(400, 0.4), fmt)
    voice = _pack(np.full(100, 0.2), fmt)
    mixer = StreamMixer(None, Mock())
    mixer._convert = AsyncMock(return_value=voice)

    async def music_source():
        for _ in range(6):
            yield music

    stream = mixer.mix("queue", "song", fmt, music_source())
    assert await anext(stream) == music
    play = asyncio.create_task(mixer.play("queue", "song", bytes(100)))
    await wait_pending(mixer)
    mixed = await anext(stream)
    assert mixed != music and len(mixed) == len(music)
    # Advance the generator so it confirms the clip was consumed.
    second = await anext(stream)
    await play
    assert second == music
    assert await anext(stream) == music
    assert mixer._convert.await_count == 1
    await stream.aclose()
    assert not mixer.active and not mixer.pending


async def test_two_consumers_receive_the_same_clip():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    music = _pack(np.full(200, 0.4), fmt)
    mixer = StreamMixer(None, Mock())
    mixer._convert = AsyncMock(return_value=_pack(np.full(100, 0.2), fmt))

    async def source():
        for _ in range(5):
            yield music

    streams = [mixer.mix("queue", None, fmt, source()) for _ in range(2)]
    for stream in streams:
        assert await anext(stream) == music
    play = asyncio.create_task(mixer.play("queue", "song", bytes(100)))
    await wait_pending(mixer)
    first = await anext(streams[0])
    await anext(streams[0])
    assert not play.done()
    assert await anext(streams[1]) == first
    await anext(streams[1])
    await play
    for stream in streams:
        await stream.aclose()
    assert not mixer.pending


async def test_closing_attached_stream_reports_interrupted_narration():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    mixer = StreamMixer(None, Mock())
    mixer._convert = AsyncMock(return_value=bytes(200))

    async def source():
        yield bytes(200)
        yield bytes(200)

    stream = mixer.mix("queue", "current-song", fmt, source())
    await anext(stream)
    play = asyncio.create_task(mixer.play("queue", "current-song", bytes(100)))
    await wait_pending(mixer)
    await stream.aclose()
    with pytest.raises(MusicAssistantError, match="ended"):
        await play
    assert not mixer.pending and not mixer.active


async def test_wraps_each_pcm_entry_point_and_restores_on_unload():
    fmt = AudioFormat(
        content_type=ContentType.PCM_F32LE, sample_rate=1000, channels=1, bit_depth=32
    )
    queue = SimpleNamespace(queue_id="queue")
    item = SimpleNamespace(queue_id="queue", queue_item_id="song")
    part = SimpleNamespace(pcm_format=fmt)

    async def source():
        yield bytes(400)

    def flow(queue, start_queue_item, pcm_format, session_id=None):
        return source()

    def single(queue, queue_item, player, pcm_format):
        return source()

    def file(stream, queue_item, session_id, start_ms):
        return source()

    streams = SimpleNamespace(
        _flow_audio_input=flow, _item_audio_input=single, _part_audio_input=file
    )
    originals = vars(streams).copy()
    mixer = StreamMixer(streams, Mock())
    mixer.install()
    inputs = [
        streams._flow_audio_input(queue, item, fmt),
        streams._item_audio_input(queue=queue, queue_item=item, player=None, pcm_format=fmt),
        streams._part_audio_input(part, item, "session", 0),
    ]
    for audio in inputs:
        assert [x async for x in audio] == [bytes(400)]
    mixer.close()
    assert vars(streams) == originals


async def test_slow_speech_conversion_never_stalls_the_music_producer():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    music = _pack(np.full(400, 0.4), fmt)
    started, ready = asyncio.Event(), asyncio.Event()
    mixer = StreamMixer(None, Mock())

    async def slow_conversion(*_):
        started.set()
        await ready.wait()
        return _pack(np.full(100, 0.2), fmt)

    mixer._convert = slow_conversion

    async def source():
        for _ in range(8):
            yield music

    stream = mixer.mix("queue", "song", fmt, source())
    assert await anext(stream) == music
    speech = asyncio.create_task(mixer.play("queue", "song", bytes(100)))
    await started.wait()
    # FFmpeg has not returned, but music is still delivered without waiting for it.
    assert await asyncio.wait_for(anext(stream), 0.1) == music
    assert not mixer.pending
    ready.set()
    await wait_pending(mixer)
    assert await anext(stream) != music
    await anext(stream)
    await speech
    await stream.aclose()
    assert not mixer.preparing and not mixer.formats


async def test_old_track_stream_closing_cannot_finish_new_tracks_narration():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    music = _pack(np.full(400, 0.4), fmt)
    mixer = StreamMixer(None, Mock())
    mixer._convert = AsyncMock(return_value=_pack(np.full(100, 0.2), fmt))

    async def source():
        for _ in range(4):
            yield music

    old = mixer.mix("queue", "old-song", fmt, source())
    new = mixer.mix("queue", "new-song", fmt, source())
    await anext(old)
    speaking = asyncio.create_task(mixer.play("queue", "new-song", bytes(100)))
    try:
        await wait_pending(mixer)
        await old.aclose()
        await asyncio.sleep(0)
        assert not speaking.done(), "Closing the old track discarded the new narration"
        assert await anext(new) == music  # conversion starts without blocking music
        await asyncio.sleep(0)
        assert await anext(new) != music
        await anext(new)
        await speaking
    finally:
        speaking.cancel()
        await asyncio.gather(speaking, return_exceptions=True)
        await old.aclose()
        await new.aclose()


async def test_replaced_flow_session_cannot_receive_or_cancel_latest_narration():
    fmt = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=1000, channels=1)
    music = _pack(np.full(400, 0.4), fmt)
    queue_data = SimpleNamespace(session_id="old-session")
    queues = SimpleNamespace(queue_data_or_none=lambda _: queue_data)
    mixer = StreamMixer(SimpleNamespace(mass=SimpleNamespace(player_queues=queues)), Mock())
    mixer._convert = AsyncMock(return_value=_pack(np.full(100, 0.2), fmt))

    async def source():
        for _ in range(5):
            yield music

    old = mixer.mix("queue", None, fmt, source(), "old-session")
    new = mixer.mix("queue", None, fmt, source(), "new-session")
    await anext(old)
    queue_data.session_id = "new-session"
    assert not await mixer.wait_active("queue", 0.001, "last-song")
    speaking = asyncio.create_task(mixer.play("queue", "last-song", bytes(100)))
    try:
        await wait_pending(mixer)
        assert await anext(old) == music
        await old.aclose()
        await asyncio.sleep(0)
        assert not speaking.done()
        assert await anext(new) == music
        assert await mixer.wait_active("queue", 0.01, "last-song")
        await asyncio.sleep(0)
        assert await anext(new) != music
        await anext(new)
        await speaking
    finally:
        speaking.cancel()
        await asyncio.gather(speaking, return_exceptions=True)
        await old.aclose()
        await new.aclose()
