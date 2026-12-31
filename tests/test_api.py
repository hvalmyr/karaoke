import asyncio
from copy import deepcopy
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from app.config import Settings
from app.main import create_app
from app.middleware import RequestBodyLimitMiddleware


def _post(client, audio_bytes, *, request_id="request-1", duration="5000", mime="audio/webm;codecs=opus"):
    data = {"request_id": request_id}
    if duration is not None:
        data["captured_duration_ms"] = duration
    return client.post(
        "/api/recognize",
        files={"audio": ("capture.webm", audio_bytes, mime)},
        data=data,
    )


def _no_network(request):
    raise AssertionError(f"Unexpected external request to {request.url.host}")


def test_health_and_page_do_not_require_keys():
    app = create_app(Settings(), transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok", "recognition_configured": False
        }
        page = client.get("/")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        stylesheet = client.get("/static/css/app.css")
        assert stylesheet.status_code == 200


def test_success_contract_and_shared_http_lifecycle(
    settings, acr_payload, lyrics_payload, audio_bytes
):
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.host == "identify.test":
            return httpx.Response(200, json=acr_payload)
        assert request.url.host == "lrclib.net"
        assert request.url.path == "/api/get"
        return httpx.Response(200, json=lyrics_payload)

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
        assert response.status_code == 200
        result = response.json()
        assert result == {
            "request_id": "request-1",
            "track_id": "acrcloud:fixture-acrid",
            "title": "Signal Window",
            "artist": "Test Performer",
            "album": "Fixture Album",
            "duration_ms": 180000,
            "play_offset_ms": 30000,
            "offset_reference": "sample_start",
            "timing_status": "available",
            "synced_lyrics": lyrics_payload["syncedLyrics"],
            "plain_lyrics": lyrics_payload["plainLyrics"],
            "status": "synced",
            "warnings": [],
        }
        assert len(calls) == 2
        assert not app.state.http_client.is_closed
    assert app.state.http_client.is_closed


def test_missing_configuration_is_controlled(audio_bytes):
    app = create_app(Settings(), transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    assert response.status_code == 503
    assert response.json()["request_id"] == "request-1"
    assert response.json()["error"]["code"] == "configuration_missing"
    assert response.json()["error"]["retryable"] is False


def test_no_match_is_distinct_from_lyrics_not_found(settings, audio_bytes):
    def handler(request):
        assert request.url.host == "identify.test"
        return httpx.Response(200, json={"status": {"code": 1001}})

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "no_match"
    assert response.json()["error"]["retryable"] is True


def test_lyrics_outage_preserves_recognized_track(
    settings, acr_payload, audio_bytes
):
    def handler(request):
        if request.url.host == "identify.test":
            return httpx.Response(200, json=acr_payload)
        return httpx.Response(503, content=b"internal lyrics diagnostics")

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    result = response.json()
    assert response.status_code == 200
    assert result["title"] == "Signal Window"
    assert result["play_offset_ms"] == 30000
    assert result["status"] == "unavailable"
    assert result["synced_lyrics"] is None
    assert "lyrics_unavailable" in result["warnings"]
    assert "diagnostics" not in response.text


def test_missing_lyrics_is_successful_recognition(
    settings, acr_payload, audio_bytes
):
    def handler(request):
        if request.url.host == "identify.test":
            return httpx.Response(200, json=acr_payload)
        if request.url.path == "/api/get":
            return httpx.Response(404)
        return httpx.Response(200, json=[])

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    assert response.status_code == 200
    assert response.json()["status"] == "not_found"
    assert response.json()["track_id"] == "acrcloud:fixture-acrid"


def test_missing_alignment_is_null_not_zero(
    settings, acr_payload, lyrics_payload, audio_bytes
):
    del acr_payload["metadata"]["music"][0]["sample_begin_time_offset_ms"]

    def handler(request):
        payload = acr_payload if request.url.host == "identify.test" else lyrics_payload
        return httpx.Response(200, json=payload)

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        result = _post(client, audio_bytes).json()
    assert result["play_offset_ms"] is None
    assert result["offset_reference"] is None
    assert result["timing_status"] == "unavailable"
    assert result["status"] == "synced"
    assert "timing_unavailable" in result["warnings"]


def test_real_zero_alignment_is_available(
    settings, acr_payload, lyrics_payload, audio_bytes
):
    item = acr_payload["metadata"]["music"][0]
    item["db_begin_time_offset_ms"] = item["sample_begin_time_offset_ms"]
    item["db_end_time_offset_ms"] = item["sample_end_time_offset_ms"]

    def handler(request):
        payload = acr_payload if request.url.host == "identify.test" else lyrics_payload
        return httpx.Response(200, json=payload)

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        result = _post(client, audio_bytes).json()
    assert result["play_offset_ms"] == 0
    assert result["offset_reference"] == "sample_start"
    assert result["timing_status"] == "available"


def test_resync_caches_lyrics_but_not_track_position(
    settings, acr_payload, lyrics_payload, audio_bytes
):
    recognition_calls = [0]
    lyrics_calls = [0]

    def handler(request):
        if request.url.host == "identify.test":
            payload = deepcopy(acr_payload)
            item = payload["metadata"]["music"][0]
            delta = recognition_calls[0] * 10000
            item["db_begin_time_offset_ms"] += delta
            item["db_end_time_offset_ms"] += delta
            recognition_calls[0] += 1
            return httpx.Response(200, json=payload)
        lyrics_calls[0] += 1
        return httpx.Response(200, json=lyrics_payload)

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        first = _post(client, audio_bytes, request_id="first").json()
        second = _post(client, audio_bytes, request_id="second").json()
    assert first["play_offset_ms"] == 30000
    assert second["play_offset_ms"] == 40000
    assert first["request_id"] == "first"
    assert second["request_id"] == "second"
    assert recognition_calls[0] == 2
    assert lyrics_calls[0] == 1


@pytest.mark.parametrize("duration", ["nan", "inf", "-1", "0", "15001", "oops"])
def test_invalid_client_duration_is_rejected(settings, audio_bytes, duration):
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = _post(client, audio_bytes, duration=duration)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("request_id", ["", " " * 4, "a" * 65, "bad\nid"])
def test_invalid_request_id_is_rejected(settings, audio_bytes, request_id):
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = _post(client, audio_bytes, request_id=request_id)
    assert response.status_code == 422
    assert response.json()["request_id"] is None


@pytest.mark.parametrize("data,mime,expected_status,expected_code", [
    (b"", "audio/webm", 422, "invalid_audio"),
    (b"not an audio container", "audio/webm", 415, "unsupported_audio"),
    (b"\x1a\x45\xdf\xa3webm", "text/plain", 415, "unsupported_audio"),
])
def test_invalid_audio_never_reaches_provider(
    settings, data, mime, expected_status, expected_code
):
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = _post(client, data, mime=mime)
    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == expected_code


def test_audio_byte_limit_is_independent_of_reported_duration(
    settings, audio_bytes
):
    data = audio_bytes + b"\x00" * (
        settings.max_audio_bytes + 1 - len(audio_bytes)
    )
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = _post(client, data, duration="1")
    assert response.status_code == 413
    assert response.json()["request_id"] == "request-1"
    assert response.json()["error"]["code"] == "audio_too_large"


def test_raw_body_is_rejected_before_multipart_parsing(settings):
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = client.post(
            "/api/recognize",
            content=b"x" * (settings.max_request_bytes + 1),
            headers={"content-type": "multipart/form-data; boundary=example"},
        )
    assert response.status_code == 413
    assert response.json()["request_id"] is None
    assert response.json()["error"]["code"] == "audio_too_large"


def test_upload_is_closed_on_validation_failure(
    settings, audio_bytes, monkeypatch
):
    closed = []
    original_close = UploadFile.close

    async def tracked_close(upload):
        await original_close(upload)
        closed.append(upload.file.closed)

    monkeypatch.setattr(UploadFile, "close", tracked_close)
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = _post(client, audio_bytes, duration="nan")
    assert response.status_code == 422
    assert closed and all(closed)


def test_upload_is_closed_before_external_request(
    settings, acr_payload, lyrics_payload, audio_bytes, monkeypatch
):
    closed = []
    original_close = UploadFile.close

    async def tracked_close(upload):
        await original_close(upload)
        closed.append(upload.file.closed)

    monkeypatch.setattr(UploadFile, "close", tracked_close)

    def handler(request):
        assert closed and all(closed)
        payload = acr_payload if request.url.host == "identify.test" else lyrics_payload
        return httpx.Response(200, json=payload)

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    assert response.status_code == 200


def test_duplicate_form_fields_are_rejected(settings, audio_bytes):
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = client.post(
            "/api/recognize",
            files=[
                ("audio", ("capture.webm", audio_bytes, "audio/webm")),
                ("request_id", (None, "first")),
                ("request_id", (None, "second")),
            ],
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_non_multipart_request_has_uniform_error(settings):
    app = create_app(settings, transport=httpx.MockTransport(_no_network))
    with TestClient(app) as client:
        response = client.post("/api/recognize", json={"audio": "not a file"})
    assert response.status_code == 422
    assert set(response.json()) == {"request_id", "error"}


def test_provider_failure_never_echoes_credentials(settings, audio_bytes):
    def handler(_):
        return httpx.Response(200, json={
            "status": {
                "code": 3014,
                "msg": "test-key test-secret raw upstream diagnostics",
            }
        })

    app = create_app(settings, transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    assert response.status_code == 503
    assert "test-key" not in response.text
    assert "test-secret" not in response.text
    assert "diagnostics" not in response.text
    assert response.json()["error"]["code"] == "recognition_credentials_invalid"


def test_malformed_provider_json_is_controlled(settings, audio_bytes):
    app = create_app(settings, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, content=b"not-json")
    ))
    with TestClient(app) as client:
        response = _post(client, audio_bytes)
    assert response.status_code == 502
    assert response.json()["request_id"] == "request-1"
    assert response.json()["error"]["code"] == "recognition_invalid_response"


def test_pipeline_deadline_is_enforced(settings, audio_bytes):
    class SlowProvider:
        async def recognize(self, sample):
            await asyncio.sleep(0.2)
            raise AssertionError("This line must be cancelled by the deadline")

    app = create_app(
        replace(settings, pipeline_timeout_seconds=0.02),
        transport=httpx.MockTransport(_no_network),
    )
    with TestClient(app) as client:
        app.state.karaoke_service.provider = SlowProvider()
        response = _post(client, audio_bytes)
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "pipeline_timeout"


@pytest.mark.asyncio
async def test_body_guard_counts_streamed_bytes_without_content_length():
    downstream_calls = []
    sent = []
    chunks = iter([
        {"type": "http.request", "body": b"abcd", "more_body": True},
        {"type": "http.request", "body": b"efgh", "more_body": False},
    ])

    async def receive():
        return next(chunks)

    async def send(message):
        sent.append(message)

    async def downstream(scope, receive, send):
        downstream_calls.append(scope)

    middleware = RequestBodyLimitMiddleware(
        downstream, max_bytes=6, timeout_seconds=1.0
    )
    await middleware({
        "type": "http", "method": "POST", "path": "/api/recognize", "headers": []
    }, receive, send)
    assert not downstream_calls
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413


@pytest.mark.asyncio
async def test_body_guard_has_a_receive_deadline():
    sent = []

    async def receive():
        await asyncio.sleep(0.2)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def downstream(scope, receive, send):
        raise AssertionError("Timed out body must not enter the application")

    middleware = RequestBodyLimitMiddleware(
        downstream, max_bytes=100, timeout_seconds=0.02
    )
    await middleware({
        "type": "http", "method": "POST", "path": "/api/recognize", "headers": []
    }, receive, send)
    assert sent[0]["status"] == 408


def test_env_file_and_environment_precedence(tmp_path, monkeypatch):
    for name in (
        "ACRCLOUD_HOST", "ACRCLOUD_ACCESS_KEY", "ACRCLOUD_ACCESS_SECRET",
        "LRCLIB_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "test.env"
    path.write_text(
        "ACRCLOUD_HOST=identify.test\n"
        "ACRCLOUD_ACCESS_KEY=file-key\n"
        "ACRCLOUD_ACCESS_SECRET=file-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ACRCLOUD_ACCESS_KEY", "environment-key")
    configuration = Settings.from_env(path)
    assert configuration.acrcloud_access_key == "environment-key"
    assert configuration.acrcloud_access_secret == "file-secret"
    assert configuration.recognition_configured
    assert "file-secret" not in repr(configuration)
    assert "environment-key" not in repr(configuration)
