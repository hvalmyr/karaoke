"""HTTP routes and bounded multipart/audio validation."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Request
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from app.config import Settings
from app.errors import AppError
from app.models import ErrorResponse, HealthResponse, RecognizeResponse
from app.services.recognition import AudioSample


router = APIRouter(prefix="/api")
_FORM_FIELDS = {"audio", "request_id", "captured_duration_ms"}
_MIME_TYPES = {
    "audio/webm": ("webm", "audio/webm"),
    "audio/ogg": ("ogg", "audio/ogg"),
    "application/ogg": ("ogg", "audio/ogg"),
    "audio/mp4": ("m4a", "audio/mp4"),
    "audio/x-m4a": ("m4a", "audio/mp4"),
    "audio/wav": ("wav", "audio/wav"),
    "audio/x-wav": ("wav", "audio/wav"),
}


def validate_audio(data: bytes, content_type: str | None) -> AudioSample:
    if not data:
        raise AppError(
            "invalid_audio", "Запись пуста. Проверьте микрофон и попробуйте снова.",
            422, True,
        )
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    file_type = _MIME_TYPES.get(mime)
    if file_type is None:
        raise AppError(
            "unsupported_audio",
            "Формат записи не поддерживается. Попробуйте другой браузер.", 415
        )
    extension, normalized_mime = file_type
    if extension == "webm":
        valid = data.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in data[:4096]
    elif extension == "ogg":
        valid = len(data) >= 27 and data.startswith(b"OggS")
    elif extension == "m4a":
        valid = len(data) >= 16 and data[4:8] == b"ftyp"
    else:
        valid = len(data) >= 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    # This is only a container signature check. It cannot certify decoding,
    # actual duration, silence or codec correctness without a media decoder.
    if not valid:
        raise AppError(
            "unsupported_audio",
            "Файл не соответствует формату аудиозаписи. Запишите фрагмент заново.",
            415, True,
        )
    return AudioSample(data, normalized_mime, f"sample.{extension}")


def validate_request_id(value: Any) -> str:
    if (
        not isinstance(value, str) or not value.strip() or len(value) > 64
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise AppError(
            "invalid_request", "Некорректный идентификатор запроса.", 422
        )
    return value


def validate_capture_duration(value: Any) -> None:
    if value is None:
        return
    try:
        duration = float(value)
    except (TypeError, ValueError, OverflowError):
        raise AppError(
            "invalid_request", "Некорректная длительность записи.", 422
        ) from None
    if not math.isfinite(duration) or not 0 < duration <= 15_000:
        raise AppError(
            "invalid_request", "Некорректная длительность записи.", 422
        )
    # Diagnostic client data only: never treat this as decoded media duration
    # or derive a timeline correction from this number.


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings: Settings = request.app.state.settings
    return HealthResponse(recognition_configured=settings.recognition_configured)


@router.post(
    "/recognize",
    response_model=RecognizeResponse,
    responses={
        status: {"model": ErrorResponse}
        for status in (404, 408, 413, 415, 422, 500, 502, 503, 504)
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["audio", "request_id"],
                        "properties": {
                            "audio": {"type": "string", "format": "binary"},
                            "request_id": {
                                "type": "string", "minLength": 1, "maxLength": 64,
                            },
                            "captured_duration_ms": {
                                "type": "number", "exclusiveMinimum": 0,
                                "maximum": 15000,
                                "description": "Diagnostic client estimate only.",
                            },
                        },
                        "additionalProperties": False,
                    }
                }
            },
        }
    },
)
async def recognize(request: Request) -> RecognizeResponse:
    settings: Settings = request.app.state.settings
    content_type = (
        request.headers.get("content-type", "").split(";", 1)[0].lower().strip()
    )
    if content_type != "multipart/form-data":
        raise AppError(
            "invalid_request", "Отправьте запись в формате multipart/form-data.", 422
        )
    try:
        async with request.form(
            max_files=1, max_fields=2, max_part_size=65_536
        ) as form:
            if (
                set(form) - _FORM_FIELDS
                or any(len(form.getlist(key)) != 1 for key in form)
            ):
                raise AppError(
                    "invalid_request", "Некорректный набор полей запроса.", 422
                )
            client_request_id = validate_request_id(form.get("request_id"))
            request.state.request_id = client_request_id
            validate_capture_duration(form.get("captured_duration_ms"))
            audio = form.get("audio")
            if not isinstance(audio, UploadFile):
                raise AppError(
                    "invalid_audio", "В запросе отсутствует аудиозапись.", 422
                )
            data = await audio.read(settings.max_audio_bytes + 1)
            if len(data) > settings.max_audio_bytes:
                raise AppError(
                    "audio_too_large",
                    "Запись слишком большая. Повторите пятисекундную запись.",
                    413, True,
                )
            sample = validate_audio(data, audio.content_type)
        # All uploaded files are closed before any external request is made.
    except HTTPException as exc:
        raise AppError(
            "invalid_request",
            "Не удалось прочитать аудиозапись. Повторите запрос.", 422, True
        ) from exc
    return await request.app.state.karaoke_service.recognize(
        sample, client_request_id
    )
