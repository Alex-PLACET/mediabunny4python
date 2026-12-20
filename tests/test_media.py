"""Resource ownership and async backpressure checks; real codecs run in Chromium."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from mediabunny4python import _runtime, media


async def resolved(value):
    return value


class Frame:
    def __init__(self, timestamp=0):
        self.timestamp = timestamp
        self.closed = False

    def clone(self):
        return Frame(self.timestamp)

    def close(self):
        self.closed = True


class Sample:
    def __init__(self, frame):
        self.frame = frame
        self.timestamp = frame.timestamp
        self.closed = False

    def close(self):
        self.closed = True
        self.frame.close()


@pytest.fixture
def native(monkeypatch):
    state = NS(
        disposed=0,
        canceled=0,
        finalized=0,
        conversion_canceled=0,
        proxies=[],
        samples=[],
        active=0,
        valid=True,
        failure=None,
        decoded=[],
        iterator_closed=0,
    )

    class Blob:
        def __init__(self, parts, *_):
            self.data = b"".join(bytes(part) for part in parts)

    class Proxy:
        def __init__(self, fn):
            self.fn = fn
            self.destroyed = False
            state.proxies.append(self)

        def __call__(self, *args):
            return self.fn(*args)

        def destroy(self):
            self.destroyed = True

    state.runtime = NS(
        JSProxy=Blob,
        to_js=lambda value: value,
        to_py=lambda value: value,
        create_proxy=Proxy,
        js=NS(
            Blob=NS(new=Blob, prototype=NS(isPrototypeOf=lambda value: isinstance(value, Blob))),
            Uint8Array=NS(new=lambda value: value),
        ),
    )
    monkeypatch.setattr(media, "runtime_module", lambda: state.runtime)
    monkeypatch.setattr(_runtime, "runtime_module", lambda: state.runtime)

    def dispose():
        state.disposed += 1

    video = NS(
        getCodec=lambda: resolved("vp8"),
        getDisplayWidth=lambda: resolved(16),
        getDisplayHeight=lambda: resolved(12),
    )
    audio = NS(
        getCodec=lambda: resolved("opus"),
        getSampleRate=lambda: resolved(48000),
        getNumberOfChannels=lambda: resolved(2),
    )
    inp = NS(
        dispose=dispose,
        computeDuration=lambda: resolved(2.5),
        getPrimaryVideoTrack=lambda: resolved(video),
        getPrimaryAudioTrack=lambda: resolved(audio),
    )
    state.input = inp

    class Output:
        def __init__(self, target):
            self.target = target

        async def start(self):
            pass

        async def finalize(self):
            state.finalized += 1

        async def cancel(self):
            state.canceled += 1

        def addVideoTrack(self, source):
            pass

    class Source:
        async def add(self, sample):
            assert not sample.closed
            state.samples.append(sample)
            state.active += 1
            try:
                await asyncio.sleep(0)
                if state.failure:
                    raise state.failure
            finally:
                state.active -= 1

        def close(self):
            pass

    class Conversion:
        onProgress = None

        @property
        def isValid(self):
            return state.valid

        discardedTracks = "no usable tracks"

        async def execute(self):
            if self.onProgress:
                self.onProgress(0.5, 1.25)
            if state.failure:
                raise state.failure

        async def cancel(self):
            state.conversion_canceled += 1

    state.conversion = Conversion()

    class Iterator:
        def __init__(self):
            self.items = iter(state.decoded)

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self.items)
            except StopIteration:
                raise StopAsyncIteration from None

        async def finish(self):
            state.iterator_closed += 1

    setattr(Iterator, "return", Iterator.finish)
    mb = NS(
        ALL_FORMATS=[],
        BlobSource=NS(new=lambda blob: blob),
        BufferSource=NS(new=lambda data: data),
        Input=NS(new=lambda options: inp),
        Output=NS(new=lambda options: Output(options["target"])),
        BufferTarget=NS(new=lambda: NS(buffer=b"encoded media")),
        VideoSampleSource=NS(new=lambda config: Source()),
        VideoSample=NS(
            new=Sample, prototype=NS(isPrototypeOf=lambda item: isinstance(item, Sample))
        ),
        VideoSampleSink=NS(new=lambda track: NS(samples=lambda *args: Iterator())),
        Conversion=NS(init=lambda options: resolved(state.conversion)),
    )
    for class_name in media._FORMATS.values():
        setattr(mb, class_name, NS(new=object))
    state.mb = mb
    monkeypatch.setattr(media, "load", lambda: resolved(mb))
    return state


def test_invalid_source_rejected_without_disposing_unopened_input(native):
    async def run():
        async with media.open_input("not a file"):
            pytest.fail("invalid source was accepted")

    with pytest.raises(TypeError, match="bytes-like"):
        asyncio.run(run())
    assert native.disposed == 0


def test_input_disposed_when_body_fails(native):
    async def run():
        async with media.open_input(b"video"):
            raise ValueError("consumer failed")

    with pytest.raises(ValueError, match="consumer failed"):
        asyncio.run(run())
    assert native.disposed == 1


def test_metadata_reports_tracks_and_disposes_input(native):
    info = asyncio.run(media.metadata(b"video"))
    assert (info.duration, info.video.codec, info.video.width, info.video.height) == (
        2.5,
        "vp8",
        16,
        12,
    )
    assert (info.audio.codec, info.audio.sample_rate, info.audio.channels) == ("opus", 48000, 2)
    assert native.disposed == 1
    native.input.getPrimaryVideoTrack = lambda: resolved(None)
    native.input.getPrimaryAudioTrack = lambda: resolved(None)
    empty = asyncio.run(media.metadata(b"audio"))
    assert empty.video is None and empty.audio is None


def test_conversion_progress_is_released_and_stream_target_does_not_buffer(native):
    progress = []
    assert asyncio.run(media.convert(b"video", on_progress=progress.append)) == b"encoded media"
    assert progress == [0.5]
    assert native.proxies[0].destroyed
    assert native.conversion.onProgress is None
    assert native.disposed == 1
    assert asyncio.run(media.convert(b"video", target=object())) is None


@pytest.mark.parametrize("invalid", [False, True])
def test_conversion_failure_cancels_and_disposes(native, invalid):
    native.valid = not invalid
    native.failure = RuntimeError("write failed") if not invalid else None
    with pytest.raises(ValueError if invalid else RuntimeError):
        asyncio.run(media.convert(b"video", on_progress=lambda _: None))
    assert native.canceled == 1
    assert native.conversion_canceled == 1
    assert native.disposed == 1
    assert all(proxy.destroyed for proxy in native.proxies)


def test_progress_failure_cancels_conversion_and_releases_proxy(native):
    def fail(_progress):
        raise ValueError("progress callback failed")

    with pytest.raises(ValueError, match="progress callback failed"):
        asyncio.run(media.convert(b"video", on_progress=fail))
    assert native.canceled == 1
    assert native.disposed == 1
    assert native.proxies[0].destroyed
    assert native.conversion.onProgress is None


def test_conversion_cleanup_failure_preserves_original_error(native):
    native.failure = ValueError("conversion failed")

    async def cancel():
        raise RuntimeError("cleanup failed")

    native.conversion.cancel = cancel
    with pytest.raises(ValueError, match="conversion failed"):
        asyncio.run(media.convert(b"video", on_progress=lambda _: None))
    assert native.canceled == 1
    assert native.disposed == 1
    assert native.proxies[0].destroyed


def test_encode_waits_for_backpressure_and_preserves_caller_frames(native):
    frames = [Frame(123), Frame(456)]

    def items():
        for frame in frames:
            assert native.active == 0
            yield frame

    assert asyncio.run(media.encode_video(items())) == b"encoded media"
    assert [sample.timestamp for sample in native.samples] == [123, 456]
    assert all(sample.closed for sample in native.samples)
    assert all(not frame.closed for frame in frames)
    assert native.finalized == 1


def test_encode_async_borrowed_samples_and_stream_target(native):
    samples = [Sample(Frame(10)), Sample(Frame(20))]

    async def items():
        for sample in samples:
            assert native.active == 0
            yield sample

    assert asyncio.run(media.encode_video(items(), target=object())) is None
    assert native.samples == samples
    assert all(not sample.closed for sample in samples)


def test_encode_failure_closes_internal_sample_not_caller_frame(native):
    native.failure = RuntimeError("encoder failed")
    frame = Frame()
    with pytest.raises(RuntimeError, match="encoder failed"):
        asyncio.run(media.encode_video([frame]))
    assert native.canceled == 1
    assert native.samples[0].closed
    assert not frame.closed


def test_sample_constructor_failure_closes_clone_but_not_caller(native):
    frame = Frame()
    clone = Frame()
    frame.clone = lambda: clone

    def fail(_frame):
        raise ValueError("invalid frame")

    native.mb.VideoSample.new = fail
    with pytest.raises(ValueError, match="invalid frame"):
        asyncio.run(media.encode_video([frame]))
    assert clone.closed
    assert not frame.closed
    assert native.canceled == 1


def test_decoded_sample_borrow_lifetime_and_early_exit(native):
    first, second = Sample(Frame(10)), Sample(Frame(20))
    native.decoded = [first, second]

    async def run():
        samples = media.video_samples(b"video")
        assert await anext(samples) is first
        assert not first.closed
        assert await anext(samples) is second
        assert first.closed and not second.closed
        await samples.aclose()
        assert second.closed

    asyncio.run(run())
    assert native.iterator_closed == 1
    assert native.disposed == 1


def test_decoding_audio_only_input_has_explicit_error(native):
    native.input.getPrimaryVideoTrack = lambda: resolved(None)

    async def run():
        await anext(media.video_samples(b"audio"))

    with pytest.raises(ValueError, match="no video track"):
        asyncio.run(run())
    assert native.disposed == 1


@pytest.mark.parametrize("operation", [media.convert, media.encode_video])
def test_unsupported_format_rejected_before_runtime_loading(operation):
    with pytest.raises(ValueError, match="unsupported output format"):
        asyncio.run(operation([], "unknown"))
