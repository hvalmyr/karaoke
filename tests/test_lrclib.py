import asyncio
from dataclasses import replace

import httpx
import pytest

from app.services.lrclib import LRCLIBClient, select_candidate
from app.services.recognition import TrackMatch


@pytest.fixture
def track():
    return TrackMatch(
        "acrcloud:fixture-acrid", "Signal Window", "Test Performer",
        "Fixture Album", 180000, 30000,
    )


@pytest.mark.asyncio
async def test_exact_lookup_uses_seconds_and_encoded_parameters(
    settings, lyrics_payload, track
):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/api/get"
        assert request.url.params["track_name"] == "Signal Window"
        assert float(request.url.params["duration"]) == 180
        assert request.url.params["album_name"] == "Fixture Album"
        assert request.headers["user-agent"].startswith("RealTimeMicKaraoke/")
        return httpx.Response(200, json=lyrics_payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(track)
    assert result.status == "synced"
    assert result.synced_lyrics == lyrics_payload["syncedLyrics"]
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_optional_metadata_is_omitted_from_get_not_invented(
    settings, lyrics_payload, track
):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/api/get"
        assert "duration" not in request.url.params
        assert "album_name" not in request.url.params
        assert request.url.params["track_name"] == track.title
        assert request.url.params["artist_name"] == track.artist
        return httpx.Response(200, json=lyrics_payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(
            replace(track, album=None, duration_ms=None)
        )
    assert result.status == "synced"
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_get_miss_falls_back_to_search(settings, lyrics_payload, track):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/get":
            return httpx.Response(404)
        wrong = {**lyrics_payload, "id": 2, "duration": 250}
        return httpx.Response(200, json=[wrong, lyrics_payload])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(track)
    assert result.status == "synced"
    assert paths == ["/api/get", "/api/search"]


@pytest.mark.asyncio
async def test_mismatching_get_result_does_not_bypass_selection(
    settings, lyrics_payload, track
):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/get":
            return httpx.Response(200, json={
                **lyrics_payload, "trackName": "Signal Window (Live)"
            })
        return httpx.Response(200, json=[lyrics_payload])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(track)
    assert result.status == "synced"
    assert paths == ["/api/get", "/api/search"]


@pytest.mark.parametrize("changes", [
    {"trackName": "Signal Window (Live)"},
    {"trackName": "Signal Window - Remix"},
    {"artistName": "Different Performer"},
    {"duration": 184},
    {"duration": None},
    {"duration": float("nan")},
    {"duration": 10 ** 400},
    {"albumName": "Live Concert"},
    {"albumName": "Fixture Album Remaster"},
])
def test_search_rejects_other_versions_and_durations(
    lyrics_payload, track, changes
):
    result = select_candidate([{**lyrics_payload, **changes}], track)
    assert result.status == "not_found"


def test_ambiguous_search_never_chooses_first(lyrics_payload, track):
    alternative = {
        **lyrics_payload, "id": 2,
        "syncedLyrics": "[00:31.00] Другой тестовый тайминг.",
    }
    for candidates in (
        [lyrics_payload, alternative], [alternative, lyrics_payload]
    ):
        result = select_candidate(candidates, track)
        assert result.status == "not_found"
        assert result.warnings == ("lyrics_ambiguous",)


def test_identical_duplicate_records_are_not_ambiguous(lyrics_payload, track):
    assert select_candidate([
        lyrics_payload, {**lyrics_payload, "id": 2}
    ], track).status == "synced"


def test_exact_album_wins_over_compilation(lyrics_payload, track):
    compilation = {
        **lyrics_payload, "id": 2, "albumName": "Fixture Compilation",
        "syncedLyrics": "[00:31.00] Другой тестовый тайминг.",
    }
    result = select_candidate([compilation, lyrics_payload], track)
    assert result.synced_lyrics == lyrics_payload["syncedLyrics"]


@pytest.mark.parametrize("changes,expected", [
    ({"syncedLyrics": None}, "plain_only"),
    ({
        "syncedLyrics": "[ar:Test Performer]",
        "plainLyrics": "Простой тестовый текст.",
    }, "plain_only"),
    ({"syncedLyrics": None, "plainLyrics": None}, "not_found"),
    ({
        "syncedLyrics": None, "plainLyrics": None, "instrumental": True,
    }, "instrumental"),
])
def test_lyrics_states(lyrics_payload, track, changes, expected):
    result = select_candidate([{**lyrics_payload, **changes}], track)
    assert result.status == expected


@pytest.mark.asyncio
async def test_plain_get_is_upgraded_by_one_search(
    settings, lyrics_payload, track
):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/get":
            return httpx.Response(200, json={
                **lyrics_payload, "syncedLyrics": None
            })
        return httpx.Response(200, json=[lyrics_payload])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(track)
    assert result.status == "synced"
    assert paths == ["/api/get", "/api/search"]


@pytest.mark.asyncio
async def test_plain_get_survives_ambiguous_search(
    settings, lyrics_payload, track
):
    def handler(request):
        if request.url.path == "/api/get":
            return httpx.Response(200, json={
                **lyrics_payload, "syncedLyrics": None
            })
        alternative = {
            **lyrics_payload,
            "syncedLyrics": "[00:31.00] Альтернативный тестовый тайминг.",
        }
        return httpx.Response(200, json=[lyrics_payload, alternative])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(track)
    assert result.status == "plain_only"
    assert result.plain_lyrics == lyrics_payload["plainLyrics"]
    assert result.synced_lyrics is None
    assert "lyrics_ambiguous" in result.warnings


@pytest.mark.asyncio
async def test_plain_fallback_after_outage_is_not_cached(
    settings, lyrics_payload, track
):
    paths = []
    search_calls = [0]

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/get":
            return httpx.Response(200, json={
                **lyrics_payload, "syncedLyrics": None
            })
        search_calls[0] += 1
        if search_calls[0] == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=[lyrics_payload])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = LRCLIBClient(client, settings)
        first = await adapter.lookup(track)
        assert first.status == "plain_only"
        assert first.plain_lyrics == lyrics_payload["plainLyrics"]
        assert first.cacheable is False
        assert "lyrics_unavailable" in first.warnings
        assert not adapter._cache
        second = await adapter.lookup(track)
        assert second.status == "synced"
    assert paths == ["/api/get", "/api/search", "/api/get", "/api/search"]


@pytest.mark.asyncio
async def test_plain_fallback_survives_search_deadline(
    settings, lyrics_payload, track
):
    async def handler(request):
        if request.url.path == "/api/get":
            return httpx.Response(200, json={
                **lyrics_payload, "syncedLyrics": None
            })
        await asyncio.sleep(0.2)
        return httpx.Response(200, json=[lyrics_payload])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = LRCLIBClient(
            client, replace(settings, lyrics_timeout_seconds=0.02)
        )
        result = await adapter.lookup(track)
        assert result.status == "plain_only"
        assert result.plain_lyrics == lyrics_payload["plainLyrics"]
        assert result.cacheable is False
        assert not adapter._cache


@pytest.mark.asyncio
async def test_cache_expires_and_does_not_store_recognition_timing(
    settings, lyrics_payload, track
):
    calls = []
    now = [0.0]

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=lyrics_payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = LRCLIBClient(client, settings, clock=lambda: now[0])
        first = await adapter.lookup(track)
        second = await adapter.lookup(
            replace(track, position_at_sample_start_ms=90000)
        )
        assert first is second
        assert len(calls) == 1
        assert not hasattr(second, "position_at_sample_start_ms")
        now[0] = 86_401
        await adapter.lookup(track)
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_misses_are_short_cached_but_errors_are_not(settings, track):
    calls = []
    now = [0.0]
    response_status = [200]

    def handler(request):
        calls.append(request)
        if request.url.path == "/api/get":
            return httpx.Response(404)
        return httpx.Response(response_status[0], json=[])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = LRCLIBClient(client, settings, clock=lambda: now[0])
        assert (await adapter.lookup(track)).status == "not_found"
        assert (await adapter.lookup(track)).status == "not_found"
        assert len(calls) == 2
        now[0] = 301
        response_status[0] = 503
        assert (await adapter.lookup(track)).status == "unavailable"
        assert (await adapter.lookup(track)).status == "unavailable"
        assert len(calls) == 6


@pytest.mark.asyncio
async def test_positive_cache_is_bounded(settings, lyrics_payload, track):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=lyrics_payload)
    )) as client:
        adapter = LRCLIBClient(client, replace(settings, lyrics_cache_size=2))
        for duration in (180000, 180001, 180002):
            await adapter.lookup(replace(track, duration_ms=duration))
        assert len(adapter._cache) == 2


@pytest.mark.asyncio
async def test_total_budget_is_shared_by_get_and_search(settings, track):
    paths = []

    async def handler(request):
        paths.append(request.url.path)
        await asyncio.sleep(0.1)
        return httpx.Response(
            404 if request.url.path == "/api/get" else 200, json=[]
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(
            client, replace(settings, lyrics_timeout_seconds=0.15)
        ).lookup(track)
    assert paths == ["/api/get", "/api/search"]
    assert result.status == "unavailable"


@pytest.mark.asyncio
async def test_invalid_json_and_wrong_response_shapes_degrade(settings, track):
    for response in (
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json=[]),
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _, response=response: response
        )) as client:
            result = await LRCLIBClient(client, settings).lookup(track)
            assert result.status == "unavailable"


@pytest.mark.asyncio
async def test_instrumental_result_does_not_need_search(
    settings, lyrics_payload, track
):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={
            **lyrics_payload, "instrumental": True,
            "syncedLyrics": None, "plainLyrics": None,
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(track)
    assert result.status == "instrumental"
    assert paths == ["/api/get"]


@pytest.mark.asyncio
async def test_cache_isolated_by_recognized_track_id(
    settings, lyrics_payload, track
):
    calls = []

    def handler(request):
        calls.append(request)
        payload = dict(lyrics_payload)
        if len(calls) == 2:
            payload["syncedLyrics"] = "[00:32.00] Отдельная тестовая запись."
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = LRCLIBClient(client, settings)
        first = await adapter.lookup(track)
        second = await adapter.lookup(
            replace(track, track_id="acrcloud:different-recording")
        )
    assert len(calls) == 2
    assert first.synced_lyrics == lyrics_payload["syncedLyrics"]
    assert second.synced_lyrics == "[00:32.00] Отдельная тестовая запись."


@pytest.mark.parametrize("synced_first", [False, True])
def test_one_synced_record_improves_identical_plain_record(
    lyrics_payload, track, synced_first
):
    plain = {**lyrics_payload, "id": 2, "syncedLyrics": None}
    candidates = (
        [lyrics_payload, plain] if synced_first else [plain, lyrics_payload]
    )
    result = select_candidate(candidates, track)
    assert result.status == "synced"
    assert result.synced_lyrics == lyrics_payload["syncedLyrics"]


@pytest.mark.parametrize("plain_text", [
    "Другой текст в отдельной тестовой записи.",
    "",
])
def test_synced_and_different_or_missing_plain_text_remain_ambiguous(
    lyrics_payload, track, plain_text
):
    plain = {
        **lyrics_payload, "id": 2,
        "syncedLyrics": None, "plainLyrics": plain_text,
    }
    result = select_candidate([plain, lyrics_payload], track)
    assert result.status == "not_found"
    assert result.warnings == ("lyrics_ambiguous",)


def test_plain_record_cannot_resolve_different_synced_timings(
    lyrics_payload, track
):
    plain = {**lyrics_payload, "id": 2, "syncedLyrics": None}
    another_synced = {
        **lyrics_payload, "id": 3,
        "syncedLyrics": "[00:31.00] Сигнал один.\n[00:36.00] Сигнал два.",
    }
    result = select_candidate([plain, lyrics_payload, another_synced], track)
    assert result.status == "not_found"
    assert result.warnings == ("lyrics_ambiguous",)


def test_plain_upgrade_requires_identical_metadata(lyrics_payload, track):
    plain = {
        **lyrics_payload, "id": 2, "syncedLyrics": None, "duration": 180.1,
    }
    result = select_candidate([lyrics_payload, plain], track)
    assert result.status == "not_found"
    assert result.warnings == ("lyrics_ambiguous",)


@pytest.mark.parametrize("duration_ms,include_parameter", [
    (999, False),
    (1000, True),
    (3_600_000, True),
    (3_600_001, False),
])
@pytest.mark.asyncio
async def test_get_duration_respects_provider_request_range(
    settings, lyrics_payload, track, duration_ms, include_parameter
):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/api/get"
        assert ("duration" in request.url.params) is include_parameter
        if include_parameter:
            assert float(request.url.params["duration"]) == duration_ms / 1000
        return httpx.Response(200, json={
            **lyrics_payload, "duration": duration_ms / 1000,
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(
            replace(track, duration_ms=duration_ms)
        )
    assert result.status == "synced"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_omitting_long_duration_does_not_remove_matching_constraint(
    settings, lyrics_payload, track
):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/get":
            assert "duration" not in request.url.params
            return httpx.Response(200, json=lyrics_payload)
        return httpx.Response(200, json=[lyrics_payload])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await LRCLIBClient(client, settings).lookup(
            replace(track, duration_ms=3_600_001)
        )
    assert result.status == "not_found"
    assert paths == ["/api/get", "/api/search"]
