"""Conservative LRCLIB lookup with a shared budget and a bounded lyrics cache."""

from __future__ import annotations

import asyncio
import math
import re
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import httpx

from app.config import Settings
from app.models import LyricsStatus
from app.services.http import InvalidProviderResponse, request_json
from app.services.recognition import TrackMatch


_TIMESTAMP = re.compile(r"\[\d+:[0-5]\d(?:\.\d{1,3})?\]")
_VERSION_WORDS = re.compile(
    r"\b(live|remix|remaster(?:ed)?|acoustic|instrumental|karaoke|extended|"
    r"mono|stereo|radio edit|sped up|slowed)\b"
)


def _normalize(value: str | None) -> str:
    value = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join(re.sub(r"[^\w]+", " ", value, flags=re.UNICODE).split())


def _version_markers(value: str | None) -> frozenset[str]:
    return frozenset(_VERSION_WORDS.findall(_normalize(value)))


def _duration(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        duration = float(value)
    except (OverflowError, ValueError):
        return None
    return duration if math.isfinite(duration) and 0 < duration <= 86_400 else None


def _metadata_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip() and len(value) <= 2048:
        return value.strip()
    return None


def _lyrics_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 100_000:
        raise InvalidProviderResponse("Invalid lyrics field")
    return value.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip() or None


@dataclass(frozen=True, slots=True)
class LyricsResult:
    status: LyricsStatus
    synced_lyrics: str | None = None
    plain_lyrics: str | None = None
    warnings: tuple[str, ...] = ()
    # A usable plain fallback after a search outage must be looked up again.
    cacheable: bool = True


@dataclass(frozen=True, slots=True)
class _Candidate:
    title: str
    artist: str
    album: str | None
    duration_seconds: float | None
    result: LyricsResult


def _candidate(payload: Any) -> _Candidate | None:
    if not isinstance(payload, dict):
        return None
    title = _metadata_text(payload.get("trackName"))
    artist = _metadata_text(payload.get("artistName"))
    if not title or not artist:
        return None
    album = _metadata_text(payload.get("albumName"))
    synced = _lyrics_text(payload.get("syncedLyrics"))
    plain = _lyrics_text(payload.get("plainLyrics"))
    warnings: tuple[str, ...] = ()
    if payload.get("instrumental") is True:
        result = LyricsResult("instrumental")
    else:
        if synced and not any(
            _TIMESTAMP.search(line) and _TIMESTAMP.sub("", line).strip()
            for line in synced.splitlines()
        ):
            synced = None
            warnings = ("lyrics_invalid_lrc",)
        status: LyricsStatus = (
            "synced" if synced else "plain_only" if plain else "not_found"
        )
        result = LyricsResult(status, synced, plain, warnings)
    return _Candidate(title, artist, album, _duration(payload.get("duration")), result)


def _compatible(candidate: _Candidate, track: TrackMatch) -> bool:
    # Preserve version qualifiers. "Song", "Song Live" and "Song Remix" differ.
    if (
        _normalize(candidate.title) != _normalize(track.title)
        or _normalize(candidate.artist) != _normalize(track.artist)
    ):
        return False
    if track.duration_ms is not None:
        if (
            candidate.duration_seconds is None
            or abs(candidate.duration_seconds - track.duration_ms / 1000) > 2.0
        ):
            return False
    if track.album and _normalize(candidate.album) != _normalize(track.album):
        # Another album can contain the same recording. Require duration evidence
        # and consistent version markers before considering that possibility.
        if (
            track.duration_ms is None
            or _version_markers(candidate.album) != _version_markers(track.album)
        ):
            return False
    return True


def select_candidate(payloads: list[Any], track: TrackMatch) -> LyricsResult:
    candidates = [
        candidate
        for item in payloads
        if (candidate := _candidate(item)) is not None and _compatible(candidate, track)
    ]
    if track.album:
        exact_album = [
            item for item in candidates
            if _normalize(item.album) == _normalize(track.album)
        ]
        if exact_album:
            candidates = exact_album
    # Identical duplicate records are harmless; differing text/timing/metadata
    # must not be resolved by accepting the first search result.
    unique = list(dict.fromkeys(candidates))
    if len(unique) == 1:
        return unique[0].result
    if len(unique) > 1:
        synced = [item for item in unique if item.result.status == "synced"]
        if len(synced) == 1 and synced[0].result.plain_lyrics:
            preferred = synced[0]
            metadata = (
                preferred.title, preferred.artist,
                preferred.album, preferred.duration_seconds,
            )
            others = [item for item in unique if item.result.status != "synced"]
            if all(
                item.result.status == "plain_only"
                and (
                    item.title, item.artist, item.album, item.duration_seconds
                ) == metadata
                and item.result.plain_lyrics == preferred.result.plain_lyrics
                for item in others
            ):
                # A single synchronized edition can safely improve identical
                # plain records. Different timings or text remain ambiguous.
                return preferred.result
        return LyricsResult("not_found", warnings=("lyrics_ambiguous",))
    return LyricsResult("not_found")


def _unavailable(fallback: LyricsResult | None = None) -> LyricsResult:
    if fallback is not None:
        warnings = tuple(dict.fromkeys((*fallback.warnings, "lyrics_unavailable")))
        return replace(fallback, warnings=warnings, cacheable=False)
    return LyricsResult(
        "unavailable", warnings=("lyrics_unavailable",), cacheable=False
    )


class LRCLIBClient:
    def __init__(
        self, client: httpx.AsyncClient, settings: Settings,
        *, clock: Callable[[], float] = time.monotonic,
    ):
        self.client = client
        self.settings = settings
        self.clock = clock
        self._cache: OrderedDict[tuple, tuple[float, LyricsResult]] = OrderedDict()

    async def lookup(self, track: TrackMatch) -> LyricsResult:
        key = (
            track.track_id, _normalize(track.title), _normalize(track.artist),
            _normalize(track.album), track.duration_ms,
        )
        cached = self._cache.get(key)
        if cached is not None:
            expires_at, result = cached
            if self.clock() < expires_at:
                self._cache.move_to_end(key)
                return result
            del self._cache[key]
        if not self.settings.lyrics_configured:
            return _unavailable()
        result = await self._lookup(track)
        if (
            result.cacheable and result.status != "unavailable"
            and self.settings.lyrics_cache_size > 0
        ):
            ttl = (
                self.settings.lyrics_miss_ttl_seconds
                if result.status == "not_found"
                else self.settings.lyrics_cache_ttl_seconds
            )
            self._cache[key] = (self.clock() + ttl, result)
            self._cache.move_to_end(key)
            while len(self._cache) > self.settings.lyrics_cache_size:
                self._cache.popitem(last=False)
        return result

    async def _lookup(self, track: TrackMatch) -> LyricsResult:
        fallback: LyricsResult | None = None
        try:
            # One deadline covers both requests, parsing and candidate selection.
            async with asyncio.timeout(self.settings.lyrics_timeout_seconds):
                params: dict[str, str | float] = {
                    "track_name": track.title, "artist_name": track.artist
                }
                exact_params = dict(params)
                if track.album:
                    exact_params["album_name"] = track.album
                if (
                    track.duration_ms is not None
                    and 1 <= track.duration_ms / 1000 <= 3600
                ):
                    exact_params["duration"] = track.duration_ms / 1000
                # Outside LRCLIB's accepted request range, omit this parameter.
                # The original duration still participates in candidate matching.
                status, payload = await self._get("/api/get", exact_params)
                if status == 200:
                    candidate = _candidate(payload)
                    if candidate is None:
                        raise InvalidProviderResponse("Invalid lyrics object")
                    album_matches = (
                        not track.album
                        or _normalize(candidate.album) == _normalize(track.album)
                    )
                    if _compatible(candidate, track) and album_matches:
                        if candidate.result.status in ("synced", "instrumental"):
                            return candidate.result
                        if candidate.result.status == "plain_only":
                            fallback = candidate.result
                elif status != 404:
                    return _unavailable()

                # A miss, a mismatching edition or plain-only result gets one
                # search within the same six-second budget.
                status, payload = await self._get("/api/search", params)
                if status != 200:
                    return _unavailable(fallback)
                if not isinstance(payload, list) or len(payload) > 500:
                    raise InvalidProviderResponse("Invalid search result")
                result = select_candidate(payload, track)
                if result.status == "synced":
                    return result
                if fallback is not None:
                    warnings = tuple(dict.fromkeys(
                        (*fallback.warnings, *result.warnings)
                    ))
                    return replace(fallback, warnings=warnings)
                return result
        except (TimeoutError, httpx.RequestError, InvalidProviderResponse):
            # Preserve a confirmed plain text even if the second request fails.
            # Do not cache that degraded result: the next attempt may find sync.
            return _unavailable(fallback)

    async def _get(self, path: str, params: dict) -> tuple[int, Any]:
        return await request_json(
            self.client, "GET", self.settings.lrclib_base_url + path,
            max_bytes=2_000_000, params=params,
            headers={
                "User-Agent": "RealTimeMicKaraoke/0.1 (https://github.com/hvalmyr/karaoke)",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(self.settings.lyrics_timeout_seconds, connect=3.0),
        )
