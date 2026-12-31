"""Provider-neutral recognition contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class AudioSample:
    data: bytes
    content_type: str
    filename: str


@dataclass(frozen=True, slots=True)
class TrackMatch:
    track_id: str
    title: str
    artist: str
    album: str | None = None
    duration_ms: int | None = None
    position_at_sample_start_ms: int | None = None
    warnings: tuple[str, ...] = ()


class RecognitionProvider(Protocol):
    async def recognize(self, sample: AudioSample) -> TrackMatch:
        """Return metadata and a sample-start offset, or raise a controlled AppError."""
        ...
