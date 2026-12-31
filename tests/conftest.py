"""Synthetic metadata and text only. External calls must use MockTransport."""

import json
from pathlib import Path

import pytest

from app.config import Settings


@pytest.fixture
def settings():
    return Settings(
        acrcloud_host="identify.test",
        acrcloud_access_key="test-key",
        acrcloud_access_secret="test-secret",
    )


@pytest.fixture
def acr_payload():
    path = Path(__file__).parent / "fixtures" / "acrcloud.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def lyrics_payload():
    path = Path(__file__).parent / "fixtures" / "lyrics.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def audio_bytes():
    # Container-shaped bytes test routing, not real decoding or recognition.
    return b"\x1a\x45\xdf\xa3" + b"\x00webm\x00" + bytes(64)
