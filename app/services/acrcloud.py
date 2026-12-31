"""ACRCloud Identification API adapter with explicit coordinate normalization."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import math
import time
from typing import Any

import httpx

from app.config import Settings
from app.errors import AppError
from app.services.http import InvalidProviderResponse, request_json
from app.services.recognition import AudioSample, TrackMatch


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _text(value: Any, max_length: int = 512) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= max_length else None


def normalize_offset(metadata: dict[str, Any]) -> tuple[int | None, tuple[str, ...]]:
    """Map recognized coordinates to sample time zero at normal playback speed.

    The end coordinate must corroborate the beginning within 500 ms. No constant
    derived from the nominal capture duration or raw play_offset_ms is used.
    Negative results are valid when a recording begins before the identified track.
    """
    names = (
        "db_begin_time_offset_ms", "sample_begin_time_offset_ms",
        "db_end_time_offset_ms", "sample_end_time_offset_ms",
    )
    values = [_number(metadata.get(name)) for name in names]
    if any(value is None or value < 0 or value > 86_400_000 for value in values):
        return None, ("timing_unavailable",)
    db_begin, sample_begin, db_end, sample_end = values
    assert db_begin is not None and sample_begin is not None
    assert db_end is not None and sample_end is not None
    if db_end <= db_begin or sample_end <= sample_begin:
        return None, ("timing_inconsistent",)
    start_offset = db_begin - sample_begin
    end_offset = db_end - sample_end
    if abs(start_offset - end_offset) > 500:
        return None, ("timing_inconsistent",)
    return round(start_offset), ()


class ACRCloudProvider:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self.client = client
        self.settings = settings

    async def recognize(self, sample: AudioSample) -> TrackMatch:
        if not self.settings.recognition_configured:
            raise AppError(
                "configuration_missing", "Распознавание ещё не настроено на сервере.", 503
            )
        timestamp = str(int(time.time()))
        signed_text = "\n".join((
            "POST", "/v1/identify", self.settings.acrcloud_access_key,
            "audio", "1", timestamp,
        ))
        signature = base64.b64encode(hmac.new(
            self.settings.acrcloud_access_secret.encode("utf-8"),
            signed_text.encode("utf-8"), hashlib.sha1,
        ).digest()).decode("ascii")
        data = {
            "access_key": self.settings.acrcloud_access_key,
            "sample_bytes": str(len(sample.data)),
            "timestamp": timestamp,
            "signature": signature,
            "data_type": "audio",
            "signature_version": "1",
        }
        try:
            async with asyncio.timeout(self.settings.recognition_timeout_seconds):
                status, payload = await request_json(
                    self.client, "POST",
                    f"https://{self.settings.acrcloud_host}/v1/identify",
                    max_bytes=256_000,
                    data=data,
                    files={"sample": (sample.filename, sample.data, sample.content_type)},
                    timeout=httpx.Timeout(
                        self.settings.recognition_timeout_seconds, connect=3.0
                    ),
                )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise AppError(
                "recognition_timeout",
                "Сервис распознавания не ответил вовремя. Попробуйте снова.", 504, True
            ) from exc
        except httpx.RequestError as exc:
            raise AppError(
                "recognition_unavailable",
                "Сервис распознавания временно недоступен.", 502, True
            ) from exc
        except InvalidProviderResponse as exc:
            raise self._invalid_response() from exc

        if status in (401, 403):
            raise self._credentials_error()
        if status == 429:
            raise self._rate_limit_error()
        if status != 200:
            raise AppError(
                "recognition_unavailable",
                "Сервис распознавания временно недоступен.", 502, True
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("status"), dict):
            raise self._invalid_response()
        code = payload["status"].get("code")
        if isinstance(code, bool) or not isinstance(code, int):
            raise self._invalid_response()
        if code == 1001:
            raise AppError(
                "no_match",
                "Трек не распознан. Поднесите устройство ближе к музыке и попробуйте снова.",
                404, True,
            )
        if code in (3001, 3014):
            raise self._credentials_error()
        if code in (3003, 3015):
            raise self._rate_limit_error()
        if code != 0:
            raise AppError(
                "recognition_provider_error",
                "Сервис не смог обработать запись. Попробуйте снова.", 502, True
            )
        metadata = payload.get("metadata")
        music = metadata.get("music") if isinstance(metadata, dict) else None
        if not isinstance(music, list) or not music:
            raise self._invalid_response()
        candidates = [item for item in music if isinstance(item, dict)]
        if not candidates:
            raise self._invalid_response()
        candidate = max(candidates, key=lambda item: _number(item.get("score")) or 0)
        title = _text(candidate.get("title"))
        acrid = _text(candidate.get("acrid"), 256)
        artists = candidate.get("artists")
        artist_names = (
            [_text(item.get("name")) for item in artists if isinstance(item, dict)]
            if isinstance(artists, list) else []
        )
        artist = ", ".join(dict.fromkeys(name for name in artist_names if name))
        if not title or not acrid or not artist or len(artist) > 2048:
            raise self._invalid_response()
        duration = _number(candidate.get("duration_ms"))
        duration_ms = (
            round(duration)
            if duration is not None and 0 < duration <= 86_400_000 else None
        )
        album_metadata = candidate.get("album")
        album = (
            _text(album_metadata.get("name"))
            if isinstance(album_metadata, dict) else None
        )
        position, warnings = normalize_offset(candidate)
        if position is not None and duration_ms is not None and position > duration_ms:
            position, warnings = None, ("timing_inconsistent",)
        return TrackMatch(
            track_id=f"acrcloud:{acrid}", title=title, artist=artist,
            album=album, duration_ms=duration_ms,
            position_at_sample_start_ms=position, warnings=warnings,
        )

    @staticmethod
    def _invalid_response() -> AppError:
        return AppError(
            "recognition_invalid_response",
            "Сервис распознавания вернул некорректный ответ.", 502, True
        )

    @staticmethod
    def _credentials_error() -> AppError:
        return AppError(
            "recognition_credentials_invalid",
            "Проверьте настройки доступа к распознаванию на сервере.", 503
        )

    @staticmethod
    def _rate_limit_error() -> AppError:
        return AppError(
            "recognition_rate_limited",
            "Достигнут лимит запросов распознавания. Попробуйте позднее.", 503, True
        )
