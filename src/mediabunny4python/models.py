"""Runtime-independent metadata returned by :func:`metadata`."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class VideoInfo:
    codec: str | None
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class AudioInfo:
    codec: str | None
    sample_rate: int
    channels: int


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration: float
    video: VideoInfo | None
    audio: AudioInfo | None
