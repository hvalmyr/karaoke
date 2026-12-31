"""Recognition and lyrics orchestration under one application-level deadline."""

from __future__ import annotations

import asyncio

from app.config import Settings
from app.errors import AppError
from app.models import RecognizeResponse
from app.services.lrclib import LRCLIBClient
from app.services.recognition import AudioSample, RecognitionProvider


class KaraokeService:
    def __init__(
        self, provider: RecognitionProvider, lyrics: LRCLIBClient, settings: Settings
    ):
        self.provider = provider
        self.lyrics = lyrics
        self.settings = settings

    async def recognize(self, sample: AudioSample, request_id: str) -> RecognizeResponse:
        try:
            async with asyncio.timeout(self.settings.pipeline_timeout_seconds):
                track = await self.provider.recognize(sample)
                lyrics = await self.lyrics.lookup(track)
        except TimeoutError as exc:
            raise AppError(
                "pipeline_timeout",
                "Обработка записи заняла слишком много времени. Попробуйте снова.",
                504, True,
            ) from exc
        offset = track.position_at_sample_start_ms
        return RecognizeResponse(
            request_id=request_id, track_id=track.track_id,
            title=track.title, artist=track.artist, album=track.album,
            duration_ms=track.duration_ms, play_offset_ms=offset,
            offset_reference="sample_start" if offset is not None else None,
            timing_status="available" if offset is not None else "unavailable",
            synced_lyrics=lyrics.synced_lyrics, plain_lyrics=lyrics.plain_lyrics,
            status=lyrics.status,
            warnings=list(dict.fromkeys((*track.warnings, *lyrics.warnings))),
        )
