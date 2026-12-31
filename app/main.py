"""Application factory, shared HTTP lifecycle, and same-origin static hosting."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import router
from app.config import Settings
from app.errors import install_error_handlers
from app.middleware import RequestBodyLimitMiddleware
from app.services.acrcloud import ACRCloudProvider
from app.services.karaoke import KaraokeService
from app.services.lrclib import LRCLIBClient


STATIC_DIR = Path(__file__).parent / "static"


def create_app(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        async with httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(10.0, connect=3.0, pool=2.0),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        ) as client:
            provider = ACRCloudProvider(client, settings)
            lyrics = LRCLIBClient(client, settings)
            application.state.http_client = client
            application.state.recognition_provider = provider
            application.state.lyrics_client = lyrics
            application.state.karaoke_service = KaraokeService(
                provider, lyrics, settings
            )
            yield

    application = FastAPI(
        title="Real-Time Mic Karaoke", version="0.1.0", lifespan=lifespan
    )
    application.state.settings = settings
    application.add_middleware(
        RequestBodyLimitMiddleware,
        max_bytes=settings.max_request_bytes,
        timeout_seconds=settings.upload_timeout_seconds,
    )
    install_error_handlers(application)
    application.include_router(router)

    @application.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

    application.mount(
        "/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static"
    )
    return application


app = create_app()
