import { recognize, getHealth } from './api.js';
import { Recorder } from './recorder.js';
import { parseLrc, findActiveLine } from './lrc.js';
import { TrackClock } from './clock.js';
import { KaraokeView } from './view.js';

const view = new KaraokeView();
const clock = new TrackClock();
let generation = 0;
let attempt = null;
let current = null;
let frame = null;
let lastFrameAt = -Infinity;
let visibilityStamp = null;
let healthController = null;

const micMessages = {
  MIC_PERMISSION_DENIED: 'Доступ к микрофону запрещён. Разрешите его в настройках сайта в браузере и повторите замер.',
  MIC_NOT_FOUND: 'Микрофон не найден. Подключите устройство и попробуйте ещё раз.',
  MIC_UNAVAILABLE: 'Микрофон недоступен. Проверьте подключение и разрешения устройства.',
  MIC_UNSUPPORTED: 'Этот браузер не поддерживает доступ к микрофону. Попробуйте открыть приложение в другом браузере.',
  RECORDER_BUSY: 'Запись уже идёт. Дождитесь её завершения или отмените замер.',
  RECORDING_FAILED: 'Не удалось записать звук. Проверьте микрофон и повторите замер.',
  UNSUPPORTED_RECORDER: 'Этот браузер не поддерживает запись с микрофона. Откройте приложение в современном браузере.',
  UNSUPPORTED_FORMAT: 'Не удалось выбрать поддерживаемый формат записи. Попробуйте другой браузер.',
  RECORDING_INTERRUPTED: 'Запись прервалась. Оставьте приложение открытым и повторите замер.',
  EMPTY_RECORDING: 'Запись получилась пустой. Проверьте микрофон и повторите замер.',
  INSECURE_CONTEXT: 'Для доступа к микрофону откройте приложение через HTTPS.',
};

function errorMessage(error, capture) {
  const code = String(error?.code || '').toUpperCase();
  if (micMessages[code]) return micMessages[code];
  if (['NO_MATCH', 'TRACK_NOT_RECOGNIZED'].includes(code)) {
    return capture?.lowSignal
      ? 'Звук слишком тихий для распознавания. Поднесите устройство ближе к музыке и повторите замер.'
      : 'Трек не удалось распознать. Попробуйте ещё раз на участке, где хорошо слышна музыка.';
  }
  if (code === 'CONFIGURATION_MISSING') return 'Распознавание ещё не подключено. Владелец сервиса должен завершить настройку.';
  return typeof error?.message === 'string' && error.message
    ? error.message
    : 'Не удалось завершить замер. Попробуйте ещё раз.';
}

function phaseForCurrent() {
  return current ? current.ended ? 'ended' : current.uiStatus : 'idle';
}

function requestId() {
  return typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : 'capture-' + Date.now().toString(36) + '-' + generation.toString(36);
}

function stopFrames() {
  if (frame !== null) cancelAnimationFrame(frame);
  frame = null;
}

function renderPosition(force = false) {
  if (!current || !clock.running) return true;
  const now = performance.now();
  if (!force && now - lastFrameAt < 50) return false;
  lastFrameAt = now;
  const position = clock.getPosition(now);
  view.setPosition(position, current.duration);
  current.ended = current.duration !== null && position >= current.duration;

  if (current.canSync) {
    const index = findActiveLine(current.lines, position);
    view.setActive(index, { center: true, instant: force });
    view.setPlaybackHint(current.ended
      ? 'Трек завершён по расчётному времени'
      : index < 0 ? 'Вступление'
        : current.lines[index].text.trim() ? 'Следим за музыкой' : 'Музыкальная пауза');
  }
  if (current.ended && !attempt) view.setPhase('ended');
  return current.ended;
}

function scheduleFrames() {
  if (frame !== null || !current || !clock.running) return;
  frame = requestAnimationFrame(() => {
    frame = null;
    const ended = renderPosition();
    if (!ended) scheduleFrames();
  });
}

function updateImmediately() {
  const ended = renderPosition(true);
  if (ended) stopFrames();
  else scheduleFrames();
}

function safePlainText(text) {
  return typeof text === 'string' && text.length <= 262144 ? text.trim() : '';
}

function applyResult(data, capture, wasResync) {
  const previous = current;
  const sameTrack = previous?.trackId === data.track_id;
  // A temporary loss of timing must not erase the user's adjustment.
  const previousOffset = sameTrack && Number.isFinite(previous.manualOffsetMs)
    ? previous.manualOffsetMs : 0;
  const reuseLyrics = Boolean(sameTrack && data.status === 'unavailable'
    && (previous.lines.length > 0 || previous.plainText));
  const lyricsStatus = reuseLyrics ? previous.lyricsStatus : data.status;
  let parsed = null;
  let parserFailed = false;
  if (!reuseLyrics && lyricsStatus === 'synced' && data.synced_lyrics) {
    try {
      parsed = parseLrc(data.synced_lyrics);
    } catch {
      parserFailed = true;
    }
  }
  const lines = reuseLyrics ? previous.lines : parsed?.lines || [];
  const plainText = reuseLyrics ? previous.plainText
    : safePlainText(data.plain_lyrics) || safePlainText(parsed?.plainText);
  const hasTiming = data.timing_status === 'available'
    && data.offset_reference === 'sample_start'
    && Number.isFinite(data.play_offset_ms);
  const canSync = lines.length > 0 && hasTiming;
  const warnings = Array.isArray(data.warnings) ? data.warnings : [];
  let presentation = canSync ? 'synced' : plainText ? 'plain' : 'empty';
  let text = plainText;
  let uiStatus = canSync ? 'synced' : plainText ? 'plain_only' : lyricsStatus;
  let modeLabel = canSync ? 'Синхронизация по строкам' : 'Без синхронизации';
  let emptyTitle = 'Текст не найден';
  let emptyDetail = 'Для этой записи пока нет подходящего текста. Можно повторить замер на другом участке песни.';
  let notice = null;

  if (lines.length > 0 && !hasTiming) {
    presentation = 'plain';
    uiStatus = 'plain_only';
    text = plainText || lines.map((line) => line.text).join('\n');
    modeLabel = 'Позиция не определена';
    notice = 'Песня определена, но позицию в записи определить не удалось. Показан текст без синхронизации.';
  } else if (parserFailed || (lyricsStatus === 'synced' && lines.length === 0)) {
    uiStatus = plainText ? 'plain_only' : 'not_found';
    if (!plainText) {
      emptyTitle = 'Не удалось прочитать текст';
      emptyDetail = 'В полученном тексте нет пригодных таймкодов. Попробуйте повторить замер.';
    }
    notice = plainText
      ? 'Не удалось прочитать таймкоды. Показан обычный текст.'
      : 'Текст получен, но пригодных таймкодов в нём нет.';
  } else if (lyricsStatus === 'plain_only') {
    modeLabel = 'Обычный текст';
    notice = 'Для этой записи есть текст без таймкодов. Автоматическая синхронизация недоступна.';
  }

  if (lyricsStatus === 'instrumental') {
    uiStatus = 'instrumental';
    modeLabel = 'Инструментальная запись';
    emptyTitle = 'Здесь музыка без слов';
    emptyDetail = 'Эта версия отмечена как инструментальная. Текст для неё не требуется.';
  } else if (lyricsStatus === 'unavailable') {
    uiStatus = 'unavailable';
    modeLabel = 'Текст временно недоступен';
    emptyTitle = 'Трек найден. Текст пока недоступен.';
    emptyDetail = 'Не удалось связаться с сервисом текстов. Попробуйте повторить замер чуть позже.';
  } else if (warnings.includes('lyrics_ambiguous')) {
    emptyTitle = 'Не найдена подходящая версия текста';
    emptyDetail = 'У песни несколько версий с разным временем строк. Повторите замер на другом участке записи.';
  }

  if (reuseLyrics) {
    const retainedNotice = hasTiming
      ? 'Сервис текста временно недоступен. Позиция обновлена; используем ранее полученный текст.'
      : 'Сервис текста временно недоступен. Сохранён ранее полученный текст.';
    notice = retainedNotice + (notice ? ' ' + notice : '');
  }

  stopFrames();
  if (hasTiming) {
    clock.start({
      positionMs: data.play_offset_ms,
      recordedAt: capture.startedAt,
      manualOffsetMs: previousOffset,
      baseOffsetMs: 0,
    });
  } else {
    clock.reset();
  }

  current = {
    trackId: data.track_id,
    lines,
    plainText: text,
    lyricsStatus: lines.length > 0 ? 'synced' : text ? 'plain_only' : lyricsStatus,
    manualOffsetMs: previousOffset,
    canSync,
    uiStatus,
    ended: false,
    duration: Number.isFinite(data.duration_ms) && data.duration_ms > 0 ? data.duration_ms : null,
  };
  view.showTrack({ data, lines, text, presentation, canSync, modeLabel, emptyTitle, emptyDetail });
  view.setPhase(uiStatus);
  view.setOffset(current.manualOffsetMs);
  view.setPosition(hasTiming ? clock.getPosition() : null, current.duration);
  if (wasResync && !sameTrack) {
    notice = 'Распознана другая песня. Ручная подстройка сброшена.' + (notice ? ' ' + notice : '');
  }
  view.setNotice(notice);
  lastFrameAt = -Infinity;
  updateImmediately();
}

async function startCapture(wasResync = false) {
  if (attempt || view.configured === false) return;
  const localGeneration = ++generation;
  const controller = new AbortController();
  const recorder = new Recorder();
  const local = { generation: localGeneration, controller, recorder, requestId: requestId(), capture: null };
  attempt = local;
  view.setNotice(null);
  view.setPhase('permission');

  try {
    local.capture = await recorder.start({
      signal: controller.signal,
      onProgress: (progress) => {
        if (attempt !== local || localGeneration !== generation) return;
        if (view.phase !== 'recording') view.setPhase('recording');
        view.setProgress(progress);
      },
      onLevel: (level) => {
        if (attempt === local && localGeneration === generation) view.setLevel(level);
      },
    });
    if (attempt !== local || localGeneration !== generation) return;
    view.setPhase('recognizing');
    const data = await recognize(local.capture, { requestId: local.requestId, signal: controller.signal });
    if (attempt !== local || localGeneration !== generation) return;
    applyResult(data, local.capture, wasResync);
    attempt = null;
    view.setPhase(phaseForCurrent());
  } catch (error) {
    if (attempt !== local || localGeneration !== generation) return;
    attempt = null;
    if (error?.name === 'AbortError') {
      view.setPhase(phaseForCurrent());
    } else {
      view.setPhase(current ? phaseForCurrent() : 'error');
      view.setNotice(errorMessage(error, local.capture), 'error');
      if (String(error?.code || '').toLowerCase() === 'configuration_missing') view.setConfiguration(false);
    }
    if (current) updateImmediately();
  } finally {
    if (attempt === local) {
      attempt = null;
      view.setPhase(phaseForCurrent());
    }
  }
}

function cancelAttempt() {
  const previous = attempt;
  attempt = null;
  generation += 1;
  if (previous) {
    previous.controller.abort();
    previous.recorder.cancel();
  }
  view.setPhase(phaseForCurrent());
}

function newTrack() {
  cancelAttempt();
  stopFrames();
  current = null;
  clock.reset();
  view.reset();
  view.el['listen-button'].focus();
}

function adjustOffset(delta) {
  if (!current?.canSync) return;
  clock.adjust(delta);
  current.manualOffsetMs = clock.manualOffsetMs;
  view.setOffset(current.manualOffsetMs);
  const wasEnded = current.ended;
  updateImmediately();
  if (wasEnded && !current.ended && !attempt) view.setPhase(current.uiStatus);
}

function pauseFollowing() {
  if (current?.canSync) view.setFollowing(false);
}

async function checkHealth() {
  healthController?.abort();
  const local = new AbortController();
  healthController = local;
  view.el['setup-retry'].disabled = true;
  try {
    const health = await getHealth({ signal: local.signal });
    if (healthController !== local) return;
    view.setConfiguration(typeof health.recognition_configured === 'boolean' ? health.recognition_configured : null);
  } catch (error) {
    if (healthController !== local || error?.name === 'AbortError') return;
    view.setConfiguration(null);
  } finally {
    if (healthController === local) {
      healthController = null;
      view.el['setup-retry'].disabled = false;
    }
  }
}

view.el['listen-button'].addEventListener('click', () => startCapture(false));
view.el['cancel-button'].addEventListener('click', cancelAttempt);
view.el['resync-button'].addEventListener('click', () => startCapture(true));
view.el['new-track-button'].addEventListener('click', newTrack);
view.el['offset-minus'].addEventListener('click', () => adjustOffset(-500));
view.el['offset-plus'].addEventListener('click', () => adjustOffset(500));
view.el['dismiss-notice'].addEventListener('click', () => view.setNotice(null));
view.el['setup-retry'].addEventListener('click', checkHealth);
view.el['follow-button'].addEventListener('click', () => {
  view.setFollowing(true);
  view.centerActive(true);
});

const scroll = view.el['lyrics-scroll'];
scroll.addEventListener('wheel', pauseFollowing, { passive: true });
scroll.addEventListener('touchstart', pauseFollowing, { passive: true });
scroll.addEventListener('pointerdown', (event) => {
  if (event.pointerType === 'mouse') pauseFollowing();
});
scroll.addEventListener('keydown', (event) => {
  if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) pauseFollowing();
});

if ('ResizeObserver' in window) {
  new ResizeObserver(() => {
    if (current?.canSync && view.following) view.centerActive(true);
  }).observe(scroll);
}
window.addEventListener('resize', () => {
  if (current?.canSync && view.following) view.centerActive(true);
});

document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    visibilityStamp = { monotonic: performance.now(), wall: Date.now() };
    stopFrames();
    return;
  }
  if (current && visibilityStamp) {
    const monotonicElapsed = performance.now() - visibilityStamp.monotonic;
    const wallElapsed = Date.now() - visibilityStamp.wall;
    if (Math.abs(wallElapsed - monotonicElapsed) > 2000) {
      view.setNotice('Устройство было приостановлено. Повторите замер, чтобы проверить синхронизацию.');
    }
    updateImmediately();
  }
  visibilityStamp = null;
});

window.addEventListener('pagehide', () => {
  cancelAttempt();
  stopFrames();
  healthController?.abort();
});
window.addEventListener('pageshow', (event) => {
  if (event.persisted && current) {
    view.setNotice('Страница была восстановлена. При необходимости повторите замер.');
    updateImmediately();
  }
});

view.reset();
checkHealth();
