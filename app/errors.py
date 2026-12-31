"""Controlled errors; upstream bodies and credentials never enter public errors."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


logger = logging.getLogger(__name__)


@dataclass
class AppError(Exception):
    code: str
    message: str
    status_code: int
    retryable: bool = False


def error_payload(error: AppError, request_id: str | None = None) -> dict:
    return {
        "request_id": request_id,
        "error": {
            "code": error.code,
            "message": error.message,
            "retryable": error.retryable,
        },
    }


def install_error_handlers(application: FastAPI) -> None:
    @application.exception_handler(AppError)
    async def app_error(request: Request, error: AppError) -> JSONResponse:
        return JSONResponse(
            error_payload(error, getattr(request.state, "request_id", None)),
            status_code=error.status_code,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return await app_error(request, AppError(
            "invalid_request", "Проверьте параметры запроса.", 422
        ))

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        message = (
            "Запрошенный ресурс не найден."
            if error.status_code == 404 else "Не удалось обработать запрос."
        )
        return await app_error(request, AppError(
            "not_found" if error.status_code == 404 else "invalid_request",
            message, error.status_code,
        ))

    @application.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        # Log the exception type only; a transport exception can contain URLs,
        # request bodies or authentication material in its textual representation.
        logger.error("Unhandled request error: %s", type(error).__name__)
        return await app_error(request, AppError(
            "internal_error", "Не удалось обработать запись. Попробуйте снова.", 500, True
        ))
