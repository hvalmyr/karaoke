import asyncio
import base64
import hashlib
import hmac
from dataclasses import replace
from email import policy
from email.parser import BytesParser

import httpx
import pytest

from app.errors import AppError
from app.services.acrcloud import ACRCloudProvider, normalize_offset
from app.services.recognition import AudioSample


def test_normalized_offset_ignores_raw_play_offset(acr_payload):
    metadata = acr_payload["metadata"]["music"][0]
    assert normalize_offset(metadata) == (30000, ())
    metadata["play_offset_ms"] = 999999
    assert normalize_offset(metadata) == (30000, ())


@pytest.mark.parametrize("begin,sample,end,sample_end,expected", [
    (0, 0, 4800, 4800, 0),
    (0, 700, 4000, 4700, -700),
    (30000, 0, 34600, 4800, 30000),
])
def test_valid_alignment_coordinates(begin, sample, end, sample_end, expected):
    assert normalize_offset({
        "db_begin_time_offset_ms": begin,
        "sample_begin_time_offset_ms": sample,
        "db_end_time_offset_ms": end,
        "sample_end_time_offset_ms": sample_end,
    }) == (expected, ())


@pytest.mark.parametrize("field,value", [
    ("sample_begin_time_offset_ms", None),
    ("db_begin_time_offset_ms", float("nan")),
    ("db_begin_time_offset_ms", float("inf")),
    ("db_begin_time_offset_ms", 10 ** 400),
    ("db_begin_time_offset_ms", True),
    ("sample_end_time_offset_ms", -1),
])
def test_missing_or_invalid_alignment_is_unavailable(acr_payload, field, value):
    metadata = acr_payload["metadata"]["music"][0]
    metadata[field] = value
    assert normalize_offset(metadata)[0] is None


def test_raw_offset_alone_is_not_treated_as_sample_start():
    assert normalize_offset({"play_offset_ms": 40000}) == (
        None, ("timing_unavailable",)
    )


def test_inconsistent_alignment_does_not_fake_a_position(acr_payload):
    metadata = acr_payload["metadata"]["music"][0]
    metadata["db_end_time_offset_ms"] += 501
    assert normalize_offset(metadata) == (None, ("timing_inconsistent",))


@pytest.mark.asyncio
async def test_real_request_contract_and_metadata(
    settings, acr_payload, audio_bytes, monkeypatch
):
    monkeypatch.setattr("app.services.acrcloud.time.time", lambda: 1700000000)
    requests = []

    def handler(request):
        requests.append(request)
        assert str(request.url) == "https://identify.test/v1/identify"
        body = request.read()
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: "
            + request.headers["content-type"].encode()
            + b"\r\n\r\n" + body
        )
        parts = {
            part.get_param("name", header="content-disposition"):
                part.get_payload(decode=True)
            for part in message.iter_parts()
        }
        assert parts["sample"] == audio_bytes
        assert parts["sample_bytes"] == str(len(audio_bytes)).encode()
        assert parts["access_key"] == b"test-key"
        assert parts["data_type"] == b"audio"
        assert parts["signature_version"] == b"1"
        assert parts["timestamp"] == b"1700000000"
        canonical_message = (
            b"POST\n/v1/identify\ntest-key\naudio\n1\n1700000000"
        )
        expected = base64.b64encode(hmac.new(
            b"test-secret", canonical_message, hashlib.sha1
        ).digest())
        assert parts["signature"] == expected
        assert b"test-secret" not in body
        return httpx.Response(200, json=acr_payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        track = await ACRCloudProvider(client, settings).recognize(
            AudioSample(audio_bytes, "audio/webm", "sample.webm")
        )
    assert len(requests) == 1
    assert track.track_id == "acrcloud:fixture-acrid"
    assert track.position_at_sample_start_ms == 30000
    assert track.duration_ms == 180000


@pytest.mark.asyncio
async def test_optional_metadata_does_not_block_recognition(
    settings, acr_payload, audio_bytes
):
    item = acr_payload["metadata"]["music"][0]
    for key in ("duration_ms", "album", "play_offset_ms", "score"):
        del item[key]
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=acr_payload)
    )) as client:
        track = await ACRCloudProvider(client, settings).recognize(
            AudioSample(audio_bytes, "audio/webm", "sample.webm")
        )
    assert track.duration_ms is None
    assert track.album is None
    assert track.position_at_sample_start_ms == 30000


@pytest.mark.asyncio
async def test_overflowing_optional_duration_does_not_crash(
    settings, acr_payload, audio_bytes
):
    acr_payload["metadata"]["music"][0]["duration_ms"] = 10 ** 400
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=acr_payload)
    )) as client:
        track = await ACRCloudProvider(client, settings).recognize(
            AudioSample(audio_bytes, "audio/webm", "sample.webm")
        )
    assert track.duration_ms is None
    assert track.position_at_sample_start_ms == 30000


@pytest.mark.parametrize("provider_code,http_status,code,retryable", [
    (1001, 404, "no_match", True),
    (3001, 503, "recognition_credentials_invalid", False),
    (3014, 503, "recognition_credentials_invalid", False),
    (3003, 503, "recognition_rate_limited", True),
    (3015, 503, "recognition_rate_limited", True),
    (3010, 502, "recognition_provider_error", True),
])
@pytest.mark.asyncio
async def test_provider_status_is_not_treated_as_success(
    settings, audio_bytes, provider_code, http_status, code, retryable
):
    payload = {
        "status": {"code": provider_code, "msg": "must not appear in client error"}
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=payload)
    )) as client:
        with pytest.raises(AppError) as caught:
            await ACRCloudProvider(client, settings).recognize(
                AudioSample(audio_bytes, "audio/webm", "sample.webm")
            )
    assert caught.value.status_code == http_status
    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert "must not appear" not in caught.value.message


@pytest.mark.parametrize("status,expected", [
    (401, "recognition_credentials_invalid"),
    (403, "recognition_credentials_invalid"),
    (429, "recognition_rate_limited"),
    (500, "recognition_unavailable"),
])
@pytest.mark.asyncio
async def test_http_errors_are_mapped(settings, audio_bytes, status, expected):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(status, content=b"private provider response")
    )) as client:
        with pytest.raises(AppError) as caught:
            await ACRCloudProvider(client, settings).recognize(
                AudioSample(audio_bytes, "audio/webm", "sample.webm")
            )
    assert caught.value.code == expected


@pytest.mark.parametrize("payload", [
    {},
    {"status": {"code": True}},
    {"status": {"code": "0"}},
    {"status": {"code": 0}, "metadata": {"music": []}},
])
@pytest.mark.asyncio
async def test_malformed_success_response(settings, audio_bytes, payload):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=payload)
    )) as client:
        with pytest.raises(AppError) as caught:
            await ACRCloudProvider(client, settings).recognize(
                AudioSample(audio_bytes, "audio/webm", "sample.webm")
            )
    assert caught.value.code == "recognition_invalid_response"


@pytest.mark.asyncio
async def test_provider_total_timeout(settings, audio_bytes):
    async def handler(_):
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(AppError) as caught:
            await ACRCloudProvider(
                client, replace(settings, recognition_timeout_seconds=0.02)
            ).recognize(AudioSample(audio_bytes, "audio/webm", "sample.webm"))
    assert caught.value.code == "recognition_timeout"
    assert caught.value.status_code == 504


@pytest.mark.asyncio
async def test_provider_json_body_is_bounded(settings, audio_bytes):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, content=b" " * 256_001)
    )) as client:
        with pytest.raises(AppError) as caught:
            await ACRCloudProvider(client, settings).recognize(
                AudioSample(audio_bytes, "audio/webm", "sample.webm")
            )
    assert caught.value.code == "recognition_invalid_response"
