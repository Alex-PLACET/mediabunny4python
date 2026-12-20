"""Browser integration tests for mediabunny4python.

Run by tests/browser/run.cjs through each runtime's own Python API (pyjs 7
`runPythonAsync`, Pyodide `runPythonAsync`); the suite is runtime-agnostic and
reaches the live interpreter via `mediabunny4python._runtime`.

Plain async test list, no pytest: the runner parses the final `RESULT:{...}`.
"""

import json
import traceback

from mediabunny4python import (
    AudioInfo,
    MediaInfo,
    VideoInfo,
    convert,
    encode_video,
    load,
    metadata,
    open_input,
    video_samples,
)
from mediabunny4python._runtime import runtime_module

runtime = runtime_module()
js = runtime.js
# Injected by run.cjs: which runtime this page must actually be using.
EXPECTED_RUNTIME = globals().get("EXPECTED_RUNTIME")
TESTS = []
STATE = {}


def test(fn):
    TESTS.append(fn)
    return fn


def _bytes(value):
    """Python bytes from a JS ArrayBuffer view, on either runtime."""
    value = runtime.to_py(value)
    try:
        return bytes(memoryview(value))
    except TypeError:  # Pyodide may hand back a list of ints
        return bytes(value)


def _closed(sample):
    """True once a borrowed sample has been released by video_samples."""
    try:
        sample.clone().close()
    except Exception:
        return True
    return False


def _sample(mb, timestamp, color):
    return mb.VideoSample.new(
        runtime.to_js(bytes(color) * (64 * 64)),
        runtime.to_js(
            {
                "format": "RGBA",
                "codedWidth": 64,
                "codedHeight": 64,
                "timestamp": timestamp,
                "duration": 0.1,
            }
        ),
    )


def _video_frame(timestamp):
    """Native browser VideoFrame; WebCodecs timestamps are microseconds."""
    return js.VideoFrame.new(
        runtime.to_js(bytes((0, 255, 0, 255)) * (64 * 64)),
        runtime.to_js(
            {
                "format": "RGBA",
                "codedWidth": 64,
                "codedHeight": 64,
                "timestamp": timestamp,
            }
        ),
    )


def _dominant_channel(sample):
    """Draw through a real canvas; return the strongest RGB channel index."""
    context = js.OffscreenCanvas.new(64, 64).getContext("2d")
    sample.draw(context, 0, 0)
    pixels = _bytes(context.getImageData(0, 0, 64, 64).data)
    return max(range(3), key=lambda index: sum(pixels[index::4]))


async def _count_samples(source, **kwargs):
    count = 0
    async for _ in video_samples(source, **kwargs):
        count += 1
    return count


async def _audio_only_wav():
    """A valid WAV built through raw MediaBunny, with no video track."""
    mb = await load()
    target = mb.BufferTarget.new()
    output = mb.Output.new(runtime.to_js({"format": mb.WavOutputFormat.new(), "target": target}))
    source = mb.AudioSampleSource.new(runtime.to_js({"codec": "pcm-s16"}))
    output.addAudioTrack(source)
    await output.start()
    sample = mb.AudioSample.new(
        runtime.to_js(
            {
                "data": runtime.to_js(bytes(48000 * 2)),
                "format": "s16",
                "numberOfChannels": 1,
                "sampleRate": 48000,
                "timestamp": 0,
            }
        )
    )
    await source.add(sample)
    sample.close()
    source.close()
    await output.finalize()
    return _bytes(js.Uint8Array.new(target.buffer))


@test
async def test_runtime_and_load():
    try:
        import pyodide_js  # noqa: F401
    except ImportError:
        is_pyodide = False
    else:
        is_pyodide = True
    assert is_pyodide == (EXPECTED_RUNTIME == "pyodide"), EXPECTED_RUNTIME
    print("RUNTIME:" + ("pyodide" if is_pyodide else "pyjs"))
    mb = await load()
    assert await load() is mb, "load() must return the same namespace"
    for name in ("VideoSample", "BufferTarget", "StreamTarget", "Output", "Conversion"):
        assert hasattr(mb, name), name


@test
async def test_encode_video_webm():
    mb = await load()
    samples = [
        _sample(mb, 0.0, (255, 0, 0, 255)),
        _sample(mb, 0.1, (0, 255, 0, 255)),
        _sample(mb, 0.2, (0, 0, 255, 255)),
    ]
    data = await encode_video(samples, format="webm", codec="vp8", bitrate=200000)
    assert isinstance(data, bytes) and len(data) > 100, len(data)
    assert data[:4] == b"\x1aE\xdf\xa3", data[:4]  # EBML header
    for sample in samples:  # caller-owned native samples stay open
        assert sample.codedWidth == 64
        sample.close()
    # Native browser VideoFrames are accepted (sync or async iterable) and kept.
    frame = _video_frame(0)

    async def frames():
        yield frame

    other = await encode_video(frames(), format="webm", codec="vp8")
    assert isinstance(other, bytes) and len(other) > 100
    assert frame.codedWidth == 64
    frame.close()
    assert (await metadata(other)).video.codec == "vp8"
    STATE["webm"] = data


@test
async def test_metadata_and_video_samples():
    webm = STATE["webm"]
    info = await metadata(webm)
    assert isinstance(info, MediaInfo), type(info)
    assert 0.1 < info.duration < 1.0, info.duration
    assert isinstance(info.video, VideoInfo), info.video
    assert info.video.codec == "vp8", info.video.codec
    assert (info.video.width, info.video.height) == (64, 64), info.video
    assert info.audio is None, info.audio

    seen = []
    async for sample in video_samples(webm):
        assert not _closed(sample), "yielded sample must be open"
        assert sample.format is not None, sample.format
        assert sample.allocationSize() > 0
        seen.append((round(sample.timestamp, 3), _dominant_channel(sample)))
    assert len(seen) == 3, seen
    assert seen[0][0] == 0.0, seen
    assert [ts for ts, _ in seen] == sorted(ts for ts, _ in seen), "in presentation order"
    assert [channel for _, channel in seen] == [0, 1, 2], seen  # red, green, blue

    # Borrowed samples are released when iteration advances or the generator ends.
    generator = video_samples(webm)
    first = await generator.__anext__()
    assert first.codedWidth == 64
    await generator.aclose()
    assert _closed(first), "early asyncgen close must release the borrowed sample"

    assert await _count_samples(webm, start=0.1, end=0.2) == 1


@test
async def test_convert():
    mb = await load()
    webm = STATE["webm"]
    progress = []
    assert await mb.canEncodeVideo("avc"), "the browser must support the tested MP4 conversion"
    converted = await convert(webm, "mp4", video={"codec": "avc"}, on_progress=progress.append)
    expected = "avc"
    assert isinstance(converted, bytes) and len(converted) > 100
    info = await metadata(converted)
    assert expected in info.video.codec, info.video.codec
    assert (info.video.width, info.video.height) == (64, 64), info.video
    assert 0.1 < info.duration < 1.0, info.duration
    assert progress and all(0.0 <= value <= 1.0 for value in progress), progress


@test
async def test_native_targets():
    mb = await load()
    webm = STATE["webm"]

    target = mb.BufferTarget.new()
    assert await convert(webm, "webm", target=target) is None, "target= returns None"
    assert target.buffer is not None
    assert _bytes(js.Uint8Array.new(target.buffer))[:4] == b"\x1aE\xdf\xa3"

    runtime.run_js(
        "globalThis.__mbChunks = [];"
        "globalThis.__mbStream = () => new WritableStream({"
        " write(chunk) {"
        "  globalThis.__mbChunks.push({"
        "   type: chunk.type, position: chunk.position, length: chunk.data.byteLength,"
        "  });"
        " },"
        "}); void 0"
    )
    stream_target = mb.StreamTarget.new(runtime.run_js("globalThis.__mbStream()"))
    assert await convert(webm, "webm", target=stream_target) is None
    chunks = json.loads(str(runtime.run_js("JSON.stringify(globalThis.__mbChunks)")))
    assert chunks, "stream target received no chunks"
    assert all(chunk["type"] == "write" for chunk in chunks), chunks
    # The chunks tile a contiguous file region starting at byte 0.
    end = 0
    for start, stop in sorted((c["position"], c["position"] + c["length"]) for c in chunks):
        assert start <= end, chunks
        end = max(end, stop)
    assert end > 100, chunks


@test
async def test_sources_and_open_input():
    webm = STATE["webm"]

    # Sliced memoryview: non-zero offset, still contiguous.
    sliced = memoryview(b"\x00" * 6 + webm)[6:]
    assert (await metadata(sliced)).video.codec == "vp8"
    interleaved = bytearray(2 * len(webm))
    interleaved[::2] = webm
    assert (await metadata(memoryview(interleaved)[::2])).video.codec == "vp8"
    blob = js.Blob.new(runtime.to_js([webm]))
    assert (await metadata(blob)).video.codec == "vp8"

    try:
        await metadata(12345)
    except TypeError:
        pass
    else:
        raise AssertionError("an invalid source type must raise TypeError")

    async with open_input(webm) as inp:
        assert not inp.disposed
        assert str(await inp.getMimeType()).startswith("video/webm")
        assert await inp.getPrimaryVideoTrack() is not None
    assert inp.disposed, "open_input must dispose the native Input"


@test
async def test_failures():
    webm = STATE["webm"]
    try:
        await metadata(b"\x00" * 1024)
    except Exception as exc:  # native MediaBunny surfaces JS errors
        assert "format" in str(exc).lower() or getattr(exc, "name", ""), exc
    else:
        raise AssertionError("corrupt input must fail")

    for call in (lambda: convert(webm, "nope"), lambda: encode_video([], "nope")):
        try:
            await call()
        except ValueError as exc:
            assert "nope" in str(exc), exc
        else:
            raise AssertionError("unsupported format must raise ValueError")

    wav = await _audio_only_wav()
    assert isinstance(wav, bytes) and wav[:4] == b"RIFF", wav[:4]
    info = await metadata(wav)
    assert info.video is None, info.video
    assert isinstance(info.audio, AudioInfo), info.audio
    assert (info.audio.codec, info.audio.sample_rate, info.audio.channels) == (
        "pcm-s16",
        48000,
        1,
    ), info.audio
    try:
        async for _ in video_samples(wav):
            pass
    except ValueError as exc:
        assert "video" in str(exc), exc
    else:
        raise AssertionError("audio-only input must raise ValueError for video_samples")


async def main():
    passed = 0
    failed = 0
    for fn in TESTS:
        try:
            await fn()
        except BaseException:
            failed += 1
            print(f"TEST FAIL {fn.__name__}")
            traceback.print_exc()
        else:
            passed += 1
            print(f"TEST OK {fn.__name__}")
    ok = failed == 0 and passed >= 7
    print("RESULT:" + json.dumps({"ok": ok, "tests": passed, "failed": failed}))


await main()
