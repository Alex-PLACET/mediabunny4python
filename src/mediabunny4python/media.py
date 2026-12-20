"""MediaBunny container I/O and native conversion, without a WebCodecs wrapper dependency."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import Any

from ._runtime import is_null, runtime_module, to_bytes
from .models import AudioInfo, MediaInfo, VideoInfo

_FORMATS = {
    "mp4": "Mp4OutputFormat",
    "webm": "WebMOutputFormat",
    "mkv": "MkvOutputFormat",
    "mov": "MovOutputFormat",
    "wav": "WavOutputFormat",
    "mp3": "Mp3OutputFormat",
    "ogg": "OggOutputFormat",
    "flac": "FlacOutputFormat",
    "aac": "AdtsOutputFormat",
    "ts": "MpegTsOutputFormat",
}
_module: Any = None
_load_lock = asyncio.Lock()


async def load() -> Any:
    """Return the bundled MediaBunny ES module. No CDN or network import is used."""
    global _module
    if _module is not None:
        return _module
    async with _load_lock:
        if _module is None:
            runtime = runtime_module()
            source = files(__package__).joinpath("_mediabunny.mjs").read_bytes()
            blob = runtime.js.Blob.new(
                runtime.to_js([source]), runtime.to_js({"type": "text/javascript"})
            )
            url = str(runtime.js.URL.createObjectURL(blob))
            try:
                _module = await runtime.run_js("import(" + json.dumps(url) + ")")
            finally:
                runtime.js.URL.revokeObjectURL(url)
    return _module


@asynccontextmanager
async def open_input(source: Any) -> AsyncIterator[Any]:
    """Open a native MediaBunny Input; dispose it when the async context exits."""
    runtime = runtime_module()
    try:
        data = memoryview(source)
    except TypeError:
        if not (
            isinstance(source, runtime.JSProxy) and runtime.js.Blob.prototype.isPrototypeOf(source)
        ):
            raise TypeError(
                "source must be Python bytes-like data or a browser Blob/File"
            ) from None
        data = None
    mb = await load()
    if data is None:
        native_source = mb.BlobSource.new(source)
    else:
        data = data.cast("B") if data.c_contiguous else data.tobytes()
        native_source = mb.BufferSource.new(runtime.to_js(data))
    inp = mb.Input.new(runtime.to_js({"source": native_source, "formats": mb.ALL_FORMATS}))
    try:
        yield inp
    finally:
        inp.dispose()


async def metadata(source: Any) -> MediaInfo:
    """Read duration (seconds) and primary video/audio track properties."""
    async with open_input(source) as inp:
        duration = float(await inp.computeDuration())
        video = await inp.getPrimaryVideoTrack()
        audio = await inp.getPrimaryAudioTrack()
        video_codec = None if is_null(video) else await video.getCodec()
        audio_codec = None if is_null(audio) else await audio.getCodec()
        return MediaInfo(
            duration=duration,
            video=None
            if is_null(video)
            else VideoInfo(
                codec=None if is_null(video_codec) else str(video_codec),
                width=int(await video.getDisplayWidth()),
                height=int(await video.getDisplayHeight()),
            ),
            audio=None
            if is_null(audio)
            else AudioInfo(
                codec=None if is_null(audio_codec) else str(audio_codec),
                sample_rate=int(await audio.getSampleRate()),
                channels=int(await audio.getNumberOfChannels()),
            ),
        )


@asynccontextmanager
async def _output(format: str, target: Any) -> AsyncIterator[tuple[Any, Any]]:
    try:
        format_class = _FORMATS[format]
    except KeyError:
        raise ValueError(
            f"unsupported output format: {format!r}; choose {', '.join(_FORMATS)}"
        ) from None
    mb = await load()
    runtime = runtime_module()
    if target is None:
        target = mb.BufferTarget.new()
    output = mb.Output.new(
        runtime.to_js({"format": getattr(mb, format_class).new(), "target": target})
    )
    try:
        yield mb, output
    except BaseException:
        with contextlib.suppress(Exception):
            await output.cancel()
        raise


def _output_bytes(output: Any, *, buffered: bool) -> bytes | None:
    if not buffered:
        return None
    return to_bytes(runtime_module().js.Uint8Array.new(output.target.buffer))


async def convert(
    source: Any,
    format: str = "webm",
    *,
    video: dict[str, Any] | None = None,
    audio: dict[str, Any] | None = None,
    trim: dict[str, float] | None = None,
    on_progress: Callable[[float], None] | None = None,
    target: Any = None,
) -> bytes | None:
    """Convert/transmux using MediaBunny, including its native backpressure.

    Options are MediaBunny's native dictionaries. With no target, return the
    complete output bytes (for small files). Pass a native StreamTarget or other
    MediaBunny Target for streaming; in that case return None.
    """
    callback = None
    conversion = None
    try:
        async with _output(format, target) as (mb, output):
            runtime = runtime_module()
            try:
                async with open_input(source) as inp:
                    options = {"input": inp, "output": output}
                    for key, value in (("video", video), ("audio", audio), ("trim", trim)):
                        if value is not None:
                            options[key] = value
                    conversion = await mb.Conversion.init(runtime.to_js(options))
                    if not conversion.isValid:
                        raise ValueError(
                            f"conversion is not supported: {conversion.discardedTracks}"
                        )
                    if on_progress is not None:

                        def report(progress, *_):
                            on_progress(float(progress))

                        callback = runtime.create_proxy(report)
                        conversion.onProgress = callback
                    await conversion.execute()
            except BaseException:
                if conversion is not None:
                    with contextlib.suppress(Exception):
                        await conversion.cancel()
                raise
            return _output_bytes(output, buffered=target is None)
    finally:
        if callback is not None:
            conversion.onProgress = None
            callback.destroy()


async def video_samples(
    source: Any, *, start: float = 0, end: float | None = None
) -> AsyncIterator[Any]:
    """Yield native VideoSamples in presentation order, timestamps in seconds.

    Each sample is borrowed until iteration advances or the generator closes.
    Clone a sample to retain it. Use contextlib.aclosing for early loop exits.
    """
    async with open_input(source) as inp:
        mb = await load()
        track = await inp.getPrimaryVideoTrack()
        if is_null(track):
            raise ValueError("input has no video track")
        sink = mb.VideoSampleSink.new(track)
        iterator = sink.samples(start) if end is None else sink.samples(start, end)
        try:
            async for sample in iterator:
                try:
                    yield sample
                finally:
                    sample.close()
        finally:
            await getattr(iterator, "return")()


async def _iterate(samples: AsyncIterable[Any] | Iterable[Any]) -> AsyncIterator[Any]:
    if hasattr(samples, "__aiter__"):
        async for sample in samples:
            yield sample
    else:
        for sample in samples:
            yield sample


async def encode_video(
    samples: AsyncIterable[Any] | Iterable[Any],
    format: str = "webm",
    *,
    codec: str = "vp8",
    bitrate: int = 1_000_000,
    target: Any = None,
) -> bytes | None:
    """Encode native MediaBunny VideoSamples or WebCodecs VideoFrames.

    Caller-owned samples/frames remain open. Native VideoFrame timestamps are
    microseconds; MediaBunny VideoSample timestamps are seconds. Awaiting each
    add respects encoder/writer backpressure. A supplied native target streams
    output instead of buffering the complete file in Python.
    """
    async with _output(format, target) as (mb, output):
        runtime = runtime_module()
        source = mb.VideoSampleSource.new(runtime.to_js({"codec": codec, "bitrate": bitrate}))
        output.addVideoTrack(source)
        await output.start()
        async for item in _iterate(samples):
            owned = not mb.VideoSample.prototype.isPrototypeOf(item)
            if owned:
                # VideoSample takes ownership of a VideoFrame, so clone first.
                frame = item.clone()
                try:
                    sample = mb.VideoSample.new(frame)
                except BaseException:
                    frame.close()
                    raise
            else:
                sample = item
            try:
                await source.add(sample)
            finally:
                if owned:
                    sample.close()
        source.close()
        await output.finalize()
        return _output_bytes(output, buffered=target is None)
