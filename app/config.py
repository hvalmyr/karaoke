"""Environment configuration; missing recognition keys do not prevent startup."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values


@dataclass(frozen=True, slots=True)
class Settings:
    acrcloud_host: str = ""
    acrcloud_access_key: str = field(default="", repr=False)
    acrcloud_access_secret: str = field(default="", repr=False)
    lrclib_base_url: str = "https://lrclib.net"
    recognition_timeout_seconds: float = 10.0
    lyrics_timeout_seconds: float = 6.0
    pipeline_timeout_seconds: float = 20.0
    upload_timeout_seconds: float = 15.0
    max_audio_bytes: int = 1_000_000
    max_request_bytes: int = 1_100_000
    lyrics_cache_size: int = 128
    lyrics_cache_ttl_seconds: float = 86_400.0
    lyrics_miss_ttl_seconds: float = 300.0

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Settings":
        path = env_file or Path(__file__).resolve().parents[1] / ".env"
        values = {**dotenv_values(path), **os.environ}
        return cls(
            acrcloud_host=str(values.get("ACRCLOUD_HOST") or "").strip(),
            acrcloud_access_key=str(values.get("ACRCLOUD_ACCESS_KEY") or "").strip(),
            acrcloud_access_secret=str(values.get("ACRCLOUD_ACCESS_SECRET") or "").strip(),
            lrclib_base_url=str(values.get("LRCLIB_BASE_URL") or "https://lrclib.net").rstrip("/"),
        )

    @property
    def recognition_configured(self) -> bool:
        valid_host = bool(re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", self.acrcloud_host
        ))
        return valid_host and bool(self.acrcloud_access_key and self.acrcloud_access_secret)

    @property
    def lyrics_configured(self) -> bool:
        try:
            url = urlsplit(self.lrclib_base_url)
            return bool(
                url.scheme == "https" and url.hostname
                and not url.username and not url.password
                and not url.query and not url.fragment
            )
        except ValueError:
            return False
