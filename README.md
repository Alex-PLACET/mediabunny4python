# mediabunny4python

Python access to [MediaBunny](https://mediabunny.dev/) on **pyjs 7 and Pyodide**.
Read media containers, decode video samples, encode video and convert files with
MediaBunny's native pipelines. No dependency on `webcodecs4python`.

`webcodecs4python` remains the separate low-level WebCodecs wrapper. This package
handles MP4/WebM and other file containers, and exposes MediaBunny's complete
native API when more control is needed. It does not duplicate its encoders.

## Build and install

```bash
pixi run build                 # installs pinned JS dependencies and builds the wheel
```

Install the wheel from `dist/` into a browser Python environment. In Pyodide:

```python
import micropip

await micropip.install("https://your-site/mediabunny4python-0.1.0-py3-none-any.whl")
```

For pyjs/xeus-python, install or mount the wheel's package in the runtime's
site-packages. The wheel includes MediaBunny **1.66.8**; loading it does not fetch
JavaScript from a CDN. Native CPython can import the package and metadata types,
but media operations need a browser runtime and its codec support.

## Read and convert files

```python
import mediabunny4python as mb

# data: bytes, bytearray, memoryview, or a browser File/Blob
info = await mb.metadata(data)
print(info.duration, info.video, info.audio)

result = await mb.convert(
    data,
    "webm",
    video={"codec": "vp9", "forceTranscode": True},
    audio={"codec": "opus"},
    on_progress=lambda fraction: print(f"{fraction:.0%}"),
)
```

`video`, `audio` and `trim` are MediaBunny's native option dictionaries. Without
`forceTranscode`, MediaBunny may copy compatible packets instead of re-encoding.
Unsupported combinations raise an error; browser codec availability still applies.
Optional MediaBunny codec-extension bundles are not included.

Output formats: `mp4`, `webm`, `mkv`, `mov`, `wav`, `mp3`, `ogg`, `flac`, `aac`, `ts`.

### Large outputs: supply a streaming target

The convenient `bytes` result buffers the complete output and is intended for
small files. Python input buffers go directly into MediaBunny's `BufferSource`,
without an intermediate Blob copy. For large inputs, pass a browser `File`/`Blob` to avoid a Python-side
input copy, and supply a native MediaBunny target for streaming output:

```python
native = await mb.load()
target = native.AppendOnlyStreamTarget.new(writable_byte_stream)
await mb.convert(input_file, "webm", target=target)  # returns None
```

`writable_byte_stream` is a browser `WritableStream<Uint8Array>` supplied by the
application. `StreamTarget` is also available for position-aware writes. Native
MediaBunny controls writer/encoder backpressure and container compatibility.

## Decode and encode video

```python
from contextlib import aclosing

async with aclosing(mb.video_samples(data)) as samples:
    async for sample in samples:
        print(sample.timestamp, sample.displayWidth, sample.displayHeight)
        # sample is borrowed until iteration advances. Clone it to retain it.

# frames can be a sync or async iterable of native browser VideoFrames or
# native MediaBunny VideoSamples. Caller-owned frames/samples remain open.
encoded = await mb.encode_video(frames, "webm", codec="vp8")
```

MediaBunny sample timestamps are **seconds**; native WebCodecs VideoFrame
timestamps are **microseconds**. Each input is awaited before consuming more
samples. Internal wrappers are closed; caller-owned objects remain the caller's
responsibility. Use `aclosing` when leaving sample iteration early.

## Raw MediaBunny access

```python
native = await mb.load()
async with mb.open_input(data) as input:
    track = await input.getPrimaryVideoTrack()
    config = await track.getDecoderConfig()
    sink = native.EncodedPacketSink.new(track)
    async for packet in sink.packets():
        print(packet.timestamp, packet.byteLength)
```

`load()` returns the native ES-module namespace, not a second incomplete class
hierarchy. All native sources, sinks, audio APIs, targets and conversion options
remain available. `open_input()` disposes its input on normal exit or failure.

## Development and verification

Managed with Pixi:

```bash
pixi run lint
pixi run coverage
pixi run build
pixi run playwright install chromium
pixi run browser-test
```

Host tests cover resource cleanup, sample ownership, streaming return behavior,
conversion errors, callback lifetimes and writer backpressure. Browser tests use
real MediaBunny and WebCodecs on **both** pinned pyjs 7.0.0 and Pyodide 314.0.8,
with the same suite and no CDN fallback. GitHub Actions runs lint, coverage,
wheel building and browser tests.

The companion `../webcodecs4python/examples/jupyterlite/` ipywidgets example uses
this package for MediaBunny loading and `webcodecs4python` for explicit codec
operations, on both xeus-python and Pyodide. Keep the two repositories adjacent
for local development; see its README for cross-repository CI setup.

## License

Python wrapper: MIT. Bundled, unmodified MediaBunny: MPL-2.0; its license is
included as `mediabunny4python/MEDIABUNNY-LICENSE`. Corresponding upstream source:
[MediaBunny v1.66.8](https://github.com/Vanilagy/mediabunny/tree/v1.66.8).
