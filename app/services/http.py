"""Bounded JSON response reading shared by the external adapters."""

from __future__ import annotations

import json
from typing import Any

import httpx


class InvalidProviderResponse(Exception):
    pass


async def request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    max_bytes: int,
    **kwargs: Any,
) -> tuple[int, Any]:
    async with client.stream(method, url, **kwargs) as response:
        if response.status_code != 200:
            # Do not echo, log, or retain upstream error bodies.
            return response.status_code, None
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > max_bytes:
                raise InvalidProviderResponse("Response exceeded the configured limit")
            data.extend(chunk)
        try:
            return response.status_code, json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise InvalidProviderResponse("Response was not JSON") from exc
