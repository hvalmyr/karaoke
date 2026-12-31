"""Browser checks using synthetic text and a mocked recognition service.

No test downloads music or lyrics, or contacts ACRCloud or LRCLIB.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time

import httpx
import pytest
from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.browser


@pytest.fixture(scope="session")
def frontend_server(tmp_path_factory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    log_path = tmp_path_factory.mktemp("web") / "server.log"
    env = dict(os.environ)
    env.update(ACRCLOUD_HOST="", ACRCLOUD_ACCESS_KEY="", ACRCLOUD_ACCESS_SECRET="")
    with log_path.open("w+") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            ready = False
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    response = httpx.get(f"{address}/api/health", timeout=0.25)
                    if response.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
            if not ready:
                log.flush()
                pytest.fail(f"Frontend server failed to start:\n{log_path.read_text()}")
            assert httpx.get(f"{address}/api/health", timeout=1).json()["recognition_configured"] is False
            yield address
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)


@pytest.fixture(scope="session")
def browser():
    executable = os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or shutil.which("chromium") or shutil.which("google-chrome")
    with sync_playwright() as pw:
        options = {
            "headless": True,
            "args": ["--no-sandbox", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
        }
        if executable:
            options["executable_path"] = executable
        instance = pw.chromium.launch(**options)
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(
        viewport={"width": 1280, "height": 900}, permissions=["microphone"], reduced_motion="reduce",
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    context.close()
    assert not errors, f"Uncaught browser errors: {errors}"


RECORDER_STUB = """
export const CAPTURE_DURATION_MS = 5000;
export class Recorder {
  constructor() { this.cancelled = false; }
  async start({onProgress, onLevel, signal} = {}) {
    this.cancelled = false;
    onProgress?.(0); onLevel?.(0.5);
    await new Promise(resolve => setTimeout(resolve, 25));
    if (signal?.aborted || this.cancelled) throw new DOMException('Отменено', 'AbortError');
    onProgress?.(1);
    const stoppedAt = performance.now();
    return {blob:new Blob(['synthetic test upload'],{type:'audio/webm'}),
      startedAt:stoppedAt-5000,stoppedAt,durationMs:5000,mimeType:'audio/webm',lowSignal:false,
      timing:{startEventAt:stoppedAt-5000}};
  }
  cancel() { this.cancelled = true; }
}
"""


def install_ui_mocks(page, handler=None):
    page.route("**/static/js/recorder.js", lambda route: route.fulfill(
        status=200, content_type="application/javascript", body=RECORDER_STUB,
    ))
    page.route("**/api/health", lambda route: route.fulfill(
        json={"status": "ok", "recognition_configured": True},
    ))
    if handler:
        page.route("**/api/recognize", handler)


def recognition_response(route, **updates):
    payload = (route.request.post_data_buffer or b"").decode("utf-8", errors="replace")
    found = re.search(r'name="request_id"\r?\n\r?\n([^\r\n]+)', payload)
    assert found, "Client must send its request ID in multipart form data"
    result = {
        "request_id": found.group(1), "track_id": "test-recording-1",
        "title": "Проверка синхронизации", "artist": "Тестовый исполнитель", "album": None,
        "duration_ms": 60000, "play_offset_ms": 0, "offset_reference": "sample_start",
        "timing_status": "available", "status": "synced", "warnings": [],
        "synced_lyrics": "[00:00.00]Первая тестовая строка\n[00:07.00]Вторая тестовая строка\n[00:10.00]\n[00:12.00]Последняя тестовая строка",
        "plain_lyrics": "Первая тестовая строка\nВторая тестовая строка\nПоследняя тестовая строка",
    }
    result.update(updates)
    return result


def test_lrc_contract_and_boundaries(page, frontend_server):
    page.goto(frontend_server)
    result = page.evaluate("""async () => {
      const {parseLrc,findActiveLine}=await import('/static/js/lrc.js');
      const fractional=parseLrc('[00:01.2]А\\n[00:02.03]Б\\n[00:03.004]В');
      const grouped=parseLrc('[00:01][00:03]Повтор\\n[00:01]Перевод\\n[00:02]\\n[ar:Тест]\\n[offset:+500]');
      const invalid=parseLrc('[00:61]Ошибка\\n[00:04]Верная строка');
      let limited=null;
      try{parseLrc('x'.repeat(262145));}catch(error){limited=error.code;}
      return {fractional:fractional.lines,grouped:grouped.lines,
        before:findActiveLine(grouped.lines,499),exact:findActiveLine(grouped.lines,500),
        gap:findActiveLine(grouped.lines,1500),last:findActiveLine(grouped.lines,2500),
        empty:findActiveLine([],0),invalid:invalid.lines,limited,
        plain:parseLrc('Первая строка\\nВторая строка').plainText};
    }""")
    assert [line["timeMs"] for line in result["fractional"]] == [1200, 2030, 3004]
    assert result["grouped"] == [
        {"timeMs": 500, "text": "Повтор\nПеревод"},
        {"timeMs": 1500, "text": ""},
        {"timeMs": 2500, "text": "Повтор"},
    ]
    assert [result[k] for k in ["before", "exact", "gap", "last", "empty"]] == [-1, 0, 1, 2, -1]
    assert result["invalid"] == [{"timeMs": 4000, "text": "Верная строка"}]
    assert result["limited"] == "LRC_LIMIT_EXCEEDED"
    assert result["plain"] == "Первая строка\nВторая строка"


def test_clock_network_compensation_and_no_drift(page, frontend_server):
    page.goto(frontend_server)
    result = page.evaluate("""async () => {
      const {TrackClock}=await import('/static/js/clock.js');
      let now=1000;const clock=new TrackClock({now:()=>now});
      const idle=clock.getPosition();
      clock.start({positionMs:62000,recordedAt:1000});
      const arrivals=[5000,7000,15000].map(elapsed=>{now=1000+elapsed;return clock.getPosition();});
      now=601000;const afterLongGap=clock.getPosition();
      clock.adjust(-500);const corrected=clock.getPosition();const manual=clock.manualOffsetMs;
      clock.reset();
      return {idle,arrivals,afterLongGap,corrected,manual,reset:clock.getPosition(),running:clock.running};
    }""")
    assert result == {
        "idle": 0, "arrivals": [67000, 69000, 77000], "afterLongGap": 662000,
        "corrected": 661500, "manual": -500, "reset": 0, "running": False,
    }


def test_synced_controls_and_resync_preserve_correction(page, frontend_server):
    install_ui_mocks(page, lambda route: route.fulfill(json=recognition_response(route)))
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#track-title")).to_have_text("Проверка синхронизации")
    expect(page.locator("#lyrics-list")).to_contain_text("Первая тестовая строка")
    page.locator("#offset-plus").click()
    page.locator("#offset-plus").click()
    expect(page.locator("#offset-value")).to_contain_text(re.compile(r"\+1[.,]0"))
    with page.expect_response("**/api/recognize"):
        page.locator("#resync-button").click()
    expect(page.locator("#offset-value")).to_contain_text(re.compile(r"\+1[.,]0"))
    page.locator("#new-track-button").click()
    expect(page.locator("#listen-button")).to_be_visible()
    expect(page.locator("#offset-value")).not_to_contain_text(re.compile(r"\+1[.,]0"))


@pytest.mark.parametrize("updates", [
    {"status": "plain_only", "synced_lyrics": None},
    {"timing_status": "unavailable", "play_offset_ms": None, "offset_reference": None},
    {"status": "unavailable", "synced_lyrics": None, "plain_lyrics": None},
    {"status": "not_found", "synced_lyrics": None, "plain_lyrics": None},
    {"status": "instrumental", "synced_lyrics": None, "plain_lyrics": None},
])
def test_partial_results_preserve_track_metadata(page, frontend_server, updates):
    install_ui_mocks(page, lambda route: route.fulfill(json=recognition_response(route, **updates)))
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#track-title")).to_have_text("Проверка синхронизации")
    expect(page.locator("#track-artist")).to_have_text("Тестовый исполнитель")
    expect(page.locator("#offset-plus")).to_be_disabled()
    expect(page.locator("#resync-button")).to_be_visible()


def test_resync_failure_preserves_existing_result(page, frontend_server):
    attempts = []
    def handle(route):
        attempts.append(route.request.url)
        if len(attempts) == 1:
            route.fulfill(json=recognition_response(route))
        else:
            route.fulfill(status=504, json={
                "request_id": None,
                "error": {"code": "provider_timeout", "message": "Сервис не ответил вовремя", "retryable": True},
            })
    install_ui_mocks(page, handle)
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#track-title")).to_have_text("Проверка синхронизации")
    page.locator("#offset-minus").click()
    page.locator("#resync-button").click()
    expect(page.locator("#notice")).to_contain_text("Сервис не ответил вовремя")
    expect(page.locator("#track-title")).to_have_text("Проверка синхронизации")
    expect(page.locator("#lyrics-list")).to_contain_text("Первая тестовая строка")
    expect(page.locator("#offset-value")).to_contain_text(re.compile(r"[−-]0[.,]5"))


def test_new_track_ignores_old_pending_resync(page, frontend_server):
    pending = []
    calls = []
    def handle(route):
        calls.append(route)
        if len(calls) == 1:
            route.fulfill(json=recognition_response(route))
        else:
            pending.append(route)
    install_ui_mocks(page, handle)
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#track-title")).to_have_text("Проверка синхронизации")
    with page.expect_request("**/api/recognize"):
        page.locator("#resync-button").click()
    page.locator("#new-track-button").click()
    expect(page.locator("#listen-button")).to_be_visible()
    assert pending
    try:
        pending[0].fulfill(json=recognition_response(pending[0], title="Устаревший ответ"))
    except PlaywrightError:
        pass
    page.wait_for_timeout(100)
    expect(page.locator("#track-title")).not_to_have_text("Устаревший ответ")
    expect(page.locator("#listen-button")).to_be_visible()


def test_lyrics_are_text_and_layout_fits_mobile(page, frontend_server):
    text = "Тестовая строка <em>это обычный текст</em>"
    install_ui_mocks(page, lambda route: route.fulfill(
        json=recognition_response(route, synced_lyrics=f"[00:00]{text}"),
    ))
    page.set_viewport_size({"width": 360, "height": 800})
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#lyrics-list")).to_contain_text(text)
    assert page.locator("#lyrics-list em").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    expect(page.locator("#offset-plus")).to_be_visible()


def test_real_mediarecorder_target_duration_and_cleanup(page, frontend_server):
    page.goto(frontend_server)
    result = page.evaluate("""async () => {
      const {Recorder}=await import('/static/js/recorder.js');
      const original=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
      let tracks=[];
      navigator.mediaDevices.getUserMedia=async(...args)=>{
        const stream=await original(...args);tracks=stream.getTracks();return stream;
      };
      const recorder=new Recorder();const capture=await recorder.start();
      return {duration:capture.durationMs,size:capture.blob.size,mime:capture.mimeType,
        stopped:tracks.every(track=>track.readyState==='ended')};
    }""")
    assert 4800 <= result["duration"] <= 7500
    assert result["size"] > 100
    assert result["mime"].startswith("audio/")
    assert result["stopped"] is True


def test_cancel_pending_permission_stops_late_stream(page, frontend_server):
    page.goto(frontend_server)
    result = page.evaluate("""async () => {
      const {Recorder}=await import('/static/js/recorder.js');
      let resolvePermission;let stopped=false;
      navigator.mediaDevices.getUserMedia=()=>new Promise(resolve=>{resolvePermission=resolve;});
      const recorder=new Recorder();
      const task=recorder.start().then(()=>({resolved:true}),error=>({name:error.name,code:error.code}));
      await new Promise(resolve=>setTimeout(resolve,0));recorder.cancel();
      const outcome=await Promise.race([
        task,new Promise(resolve=>setTimeout(()=>resolve({timeout:true}),500))
      ]);
      resolvePermission({getTracks:()=>[{stop(){stopped=true;}}]});
      await new Promise(resolve=>setTimeout(resolve,25));
      return {outcome,stopped};
    }""")
    assert not result["outcome"].get("timeout")
    assert result["outcome"].get("name") == "AbortError"
    assert result["stopped"] is True


def test_resync_preserves_correction_across_temporary_missing_timing(page, frontend_server):
    calls = []
    def handle(route):
        calls.append(route)
        updates = (
            {"timing_status": "unavailable", "play_offset_ms": None, "offset_reference": None}
            if len(calls) == 2 else {}
        )
        route.fulfill(json=recognition_response(route, **updates))
    install_ui_mocks(page, handle)
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#track-title")).to_have_text("Проверка синхронизации")
    page.locator("#offset-plus").click()
    expect(page.locator("#offset-value")).to_contain_text(re.compile(r"\+0[.,]5"))
    page.locator("#resync-button").click()
    expect(page.locator("#offset-plus")).to_be_disabled()
    expect(page.locator("#offset-value")).to_contain_text(re.compile(r"\+0[.,]5"))
    with page.expect_response("**/api/recognize"):
        page.locator("#resync-button").click()
    expect(page.locator("#offset-plus")).to_be_enabled()
    expect(page.locator("#offset-value")).to_contain_text(re.compile(r"\+0[.,]5"))


def test_resync_uses_previous_text_when_lyrics_service_fails(page, frontend_server):
    calls = []
    def handle(route):
        calls.append(route)
        updates = (
            {"status": "unavailable", "synced_lyrics": None, "plain_lyrics": None, "play_offset_ms": 10000}
            if len(calls) == 2 else {}
        )
        route.fulfill(json=recognition_response(route, **updates))
    install_ui_mocks(page, handle)
    page.goto(frontend_server)
    page.locator("#listen-button").click()
    expect(page.locator("#lyrics-list")).to_contain_text("Первая тестовая строка")
    with page.expect_response("**/api/recognize"):
        page.locator("#resync-button").click()
    expect(page.locator("#lyrics-list")).to_contain_text("Первая тестовая строка")
    expect(page.locator("#offset-plus")).to_be_enabled()
    expect(page.locator("#notice")).to_be_visible()
