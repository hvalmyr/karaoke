"""Stable API response contracts, independent of upstream response shapes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


LyricsStatus = Literal["synced", "plain_only", "not_found", "instrumental", "unavailable"]


class RecognizeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    track_id: str
    title: str
    artist: str
    album: str | None
    duration_ms: int | None
    # Our normalized position at sample start, not ACRCloud's raw play_offset_ms.
    play_offset_ms: int | None
    offset_reference: Literal["sample_start"] | None
    timing_status: Literal["available", "unavailable"]
    synced_lyrics: str | None
    plain_lyrics: str | None
    status: LyricsStatus
    warnings: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    recognition_configured: bool


class ErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool


class ErrorResponse(BaseModel):
    request_id: str | None = None
    error: ErrorDetail
