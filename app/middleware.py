"""Bound the actual body before multipart parsing can spool uploaded files."""

from __future__ import annotations

import asyncio

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import AppError, error_payload


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp, *, max_bytes: int, timeout_seconds: float):
        self.app = app
        self.max_bytes = max_bytes
        self.timeout_seconds = timeout_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != "/api/recognize"
        ):
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        length = headers.get(b"content-length")
        if length is not None:
            try:
                declared_length = int(length)
                if declared_length < 0:
                    raise ValueError
            except ValueError:
                await self._error(scope, receive, send, AppError(
                    "invalid_request", "Некорректный размер запроса.", 422
                ))
                return
            if declared_length > self.max_bytes:
                await self._too_large(scope, receive, send)
                return
        body = bytearray()
        try:
            async with asyncio.timeout(self.timeout_seconds):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > self.max_bytes:
                        await self._too_large(scope, receive, send)
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await self._error(scope, receive, send, AppError(
                "upload_timeout",
                "Запись не удалось загрузить вовремя. Попробуйте снова.", 408, True
            ))
            return
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {
                    "type": "http.request", "body": bytes(body), "more_body": False
                }
            return await receive()

        await self.app(scope, replay, send)

    async def _too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._error(scope, receive, send, AppError(
            "audio_too_large",
            "Запись слишком большая. Повторите пятисекундную запись.", 413, True
        ))

    @staticmethod
    async def _error(
        scope: Scope, receive: Receive, send: Send, error: AppError
    ) -> None:
        response = JSONResponse(
            error_payload(error), status_code=error.status_code
        )
        await response(scope, receive, send)
