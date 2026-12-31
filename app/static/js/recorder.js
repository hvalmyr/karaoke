export const CAPTURE_DURATION_MS = 5000;

const METER_INTERVAL_MS = 50;
const FINALIZE_TIMEOUT_MS = 3000;
const MAX_OVERRUN_MS = 1500;
const SILENCE_RMS = 0.003;
const MIME_CANDIDATES = [
  "audio/webm;codecs=opus", "audio/ogg;codecs=opus",
  "audio/mp4;codecs=mp4a.40.2", "audio/mp4",
];

/**
 * One explicit five-second microphone capture at a time.
 * start({onProgress, onLevel, signal}) resolves after the final Blob event.
 * startedAt/stoppedAt are estimates in performance.now()'s clock domain, not
 * hardware sample timestamps. durationMs is their difference, not a decoded
 * container duration. lowSignal is advisory and false when analysis is absent.
 */
export class Recorder {
  constructor() { this._operation = null; }

  async start({ onProgress, onLevel, signal } = {}) {
    if (this._operation) throw captureError("RECORDER_BUSY", "Запись уже выполняется.");
    if (signal?.aborted) throw aborted();
    if (globalThis.isSecureContext === false) {
      throw captureError("INSECURE_CONTEXT", "Для микрофона откройте приложение по HTTPS или на localhost.");
    }
    const mediaDevices = globalThis.navigator?.mediaDevices;
    if (typeof mediaDevices?.getUserMedia !== "function") {
      throw captureError("MIC_UNSUPPORTED", "Этот браузер не предоставляет доступ к микрофону.");
    }
    if (typeof globalThis.MediaRecorder !== "function") {
      throw captureError("UNSUPPORTED_RECORDER", "Этот браузер не поддерживает запись аудио.");
    }

    const op = {
      closed: false, failure: null, cleanups: [], timeouts: new Set(),
      stream: null, recorder: null, audioContext: null, source: null,
      analyser: null, meterId: null, startedAt: null, stoppedAt: null,
      startEventAt: null, stopRequested: false, chunks: [],
      levelSamples: 0, audibleSamples: 0, mimeType: "",
    };
    op.failurePromise = new Promise((resolve, reject) => { op.reject = reject; });
    // Covers cancellation by an observer before the first Promise.race.
    op.failurePromise.catch(() => {});
    this._operation = op;

    try {
      if (signal) listen(op, signal, "abort", () => this._fail(op, aborted()), { once: true });
      // Resume before awaiting permission so Safari receives the user gesture.
      // Meter failure does not prevent MediaRecorder from recording.
      this._prepareAudioContext(op);
      const acquisition = mediaDevices.getUserMedia(musicConstraints(mediaDevices)).then((stream) => {
        if (op.closed || op.failure) {
          stopTracks(stream);
          throw op.failure || aborted();
        }
        op.stream = stream;
        return stream;
      });
      // Promise.race attaches a rejection handler even if the permission promise
      // rejects long after cancellation. A late successful stream is stopped above.
      await Promise.race([acquisition, op.failurePromise]);
      if (op.failure) throw op.failure;

      const tracks = op.stream.getAudioTracks();
      if (!tracks.length) throw captureError("MIC_NOT_FOUND", "Микрофон не найден.");
      const interrupted = () => this._fail(op,
        captureError("RECORDING_INTERRUPTED", "Запись прервалась. Держите вкладку открытой и попробуйте снова."));
      for (const track of tracks) {
        if (track.readyState === "ended" || track.muted) {
          throw captureError("MIC_UNAVAILABLE", "Микрофон не передаёт звук. Проверьте устройство и повторите запись.");
        }
        listen(op, track, "mute", interrupted);
        listen(op, track, "ended", interrupted);
      }
      const document = globalThis.document;
      if (document) {
        if (document.hidden) throw captureError("RECORDING_INTERRUPTED", "Вернитесь во вкладку и повторите запись.");
        listen(op, document, "visibilitychange", () => { if (document.hidden) interrupted(); });
      }
      if (typeof globalThis.addEventListener === "function") listen(op, globalThis, "pagehide", interrupted);
      this._connectAnalyser(op);
      op.recorder = createMediaRecorder(op.stream);
      op.mimeType = op.recorder.mimeType;

      const completed = new Promise((resolve) => {
        listen(op, op.recorder, "start", () => {
          op.startEventAt = performance.now();
          if (op.recorder.mimeType) op.mimeType = op.recorder.mimeType;
        });
        listen(op, op.recorder, "dataavailable", (event) => {
          if (event.data?.size) {
            op.chunks.push(event.data);
            if (event.data.type) op.mimeType = event.data.type;
          }
        });
        listen(op, op.recorder, "error", (event) => this._fail(op, recordingError(event.error)));
        listen(op, op.recorder, "stop", () => {
          if (op.failure || op.closed) return;
          if (!op.stopRequested) { interrupted(); return; }
          // The final dataavailable precedes stop by the MediaRecorder contract.
          const blob = new Blob(op.chunks, { type: op.mimeType });
          if (!blob.size) {
            this._fail(op, captureError("EMPTY_RECORDING", "Получена пустая запись. Попробуйте снова."));
            return;
          }
          if (!/^audio\/(webm|ogg|mp4)(?:;|$)/i.test(blob.type)) {
            this._fail(op, captureError("UNSUPPORTED_FORMAT", "Браузер записал неподдерживаемый формат аудио."));
            return;
          }
          resolve({
            blob, startedAt: op.startedAt, stoppedAt: op.stoppedAt,
            durationMs: op.stoppedAt - op.startedAt, mimeType: blob.type,
            lowSignal: op.levelSamples > 0 &&
              op.audibleSamples < Math.max(1, Math.ceil(op.levelSamples * 0.05)),
            timing: { startEventAt: op.startEventAt },
          });
        });
      });

      op.startedAt = performance.now();
      try { op.recorder.start(); } catch (error) { throw recordingError(error); }
      observe(onProgress, 0); // First progress event means permission was granted.
      observe(onLevel, 0);
      if (op.failure) throw op.failure;

      const updateMeter = () => {
        if (op.closed || op.failure) return;
        const elapsed = performance.now() - op.startedAt;
        observe(onProgress, Math.min(1, Math.max(0, elapsed / CAPTURE_DURATION_MS)));
        if (op.closed || op.failure) return; // An observer may have cancelled.
        try {
          if (op.analyser && op.audioContext?.state === "running") {
            op.analyser.getFloatTimeDomainData(op.levelBuffer);
            let sum = 0;
            for (const value of op.levelBuffer) sum += value * value;
            const rms = Math.sqrt(sum / op.levelBuffer.length);
            op.levelSamples += 1;
            if (rms >= SILENCE_RMS) op.audibleSamples += 1;
            observe(onLevel, Math.min(1, rms * 6));
          }
        } catch {
          op.analyser = null;
          op.levelSamples = op.audibleSamples = 0;
          observe(onLevel, 0);
        }
      };
      op.meterId = setInterval(updateMeter, METER_INTERVAL_MS);
      schedule(op, () => {
        if (op.closed || op.failure) return;
        op.stoppedAt = performance.now();
        if (op.stoppedAt - op.startedAt > CAPTURE_DURATION_MS + MAX_OVERRUN_MS) {
          interrupted();
          return;
        }
        op.stopRequested = true;
        observe(onProgress, 1);
        if (op.closed || op.failure) return;
        clearInterval(op.meterId);
        op.meterId = null;
        schedule(op, () => this._fail(op,
          captureError("RECORDING_FAILED", "Браузер не завершил запись. Попробуйте снова.")), FINALIZE_TIMEOUT_MS);
        try { op.recorder.stop(); } catch (error) { this._fail(op, recordingError(error)); }
      }, Math.max(0, CAPTURE_DURATION_MS - (performance.now() - op.startedAt)));

      return await Promise.race([completed, op.failurePromise]);
    } catch (error) {
      throw normalizeError(error);
    } finally {
      this._cleanup(op);
      if (this._operation === op) this._operation = null;
    }
  }

  /** Cancels recording or an unresolved permission prompt; no recording is sent. */
  cancel() { if (this._operation) this._fail(this._operation, aborted()); }

  _fail(op, error) {
    if (op.closed || op.failure) return;
    op.failure = error;
    op.reject(error);
    this._cleanup(op);
  }

  _prepareAudioContext(op) {
    const Context = globalThis.AudioContext || globalThis.webkitAudioContext;
    if (!Context) return;
    try {
      op.audioContext = new Context({ latencyHint: "interactive" });
      Promise.resolve(op.audioContext.resume()).catch(() => {});
    } catch { /* The level meter is optional; the recording is not. */ }
  }

  _connectAnalyser(op) {
    const context = op.audioContext;
    if (!context || context.state === "closed") return;
    try {
      op.source = context.createMediaStreamSource(op.stream);
      op.analyser = context.createAnalyser();
      op.analyser.fftSize = 2048;
      op.levelBuffer = new Float32Array(op.analyser.fftSize);
      op.source.connect(op.analyser);
      // No node is connected to context.destination: never monitor the mic.
      if (context.state === "suspended") Promise.resolve(context.resume()).catch(() => {});
    } catch { op.analyser = null; }
  }

  _cleanup(op) {
    if (op.closed) return;
    op.closed = true;
    clearInterval(op.meterId);
    for (const timer of op.timeouts) clearTimeout(timer);
    op.timeouts.clear();
    for (const cleanup of op.cleanups) { try { cleanup(); } catch { /* Still release the device. */ } }
    op.cleanups.length = 0;
    try {
      if (op.recorder && op.recorder.state !== "inactive") op.recorder.stop();
    } catch { /* A device may already have stopped its recorder. */ }
    stopTracks(op.stream);
    try { op.source?.disconnect(); } catch { /* Already disconnected. */ }
    try { op.analyser?.disconnect(); } catch { /* Already disconnected. */ }
    try {
      if (op.audioContext?.state !== "closed") Promise.resolve(op.audioContext?.close()).catch(() => {});
    } catch { /* Closing an interrupted context is best-effort. */ }
    op.chunks.length = 0;
  }
}

function createMediaRecorder(stream) {
  const Constructor = globalThis.MediaRecorder;
  for (const mimeType of MIME_CANDIDATES) {
    try {
      if (typeof Constructor.isTypeSupported === "function" && !Constructor.isTypeSupported(mimeType)) continue;
      return new Constructor(stream, { mimeType, audioBitsPerSecond: 128000 });
    } catch (error) {
      if (!["NotSupportedError", "TypeError"].includes(error.name)) throw recordingError(error);
    }
  }
  throw captureError("UNSUPPORTED_FORMAT", "Браузер не поддерживает подходящий формат записи аудио.");
}

function musicConstraints(mediaDevices) {
  let supported = {};
  try { supported = mediaDevices.getSupportedConstraints?.() || {}; } catch { /* Optional capability query. */ }
  const audio = {};
  for (const name of ["echoCancellation", "noiseSuppression", "autoGainControl"]) {
    if (supported[name]) audio[name] = { ideal: false };
  }
  if (supported.channelCount) audio.channelCount = { ideal: 1 };
  return { audio: Object.keys(audio).length ? audio : true, video: false };
}

function listen(op, target, type, listener, options) {
  target.addEventListener(type, listener, options);
  op.cleanups.push(() => target.removeEventListener(type, listener, options));
}

function schedule(op, callback, delay) {
  if (op.closed || op.failure) return;
  const timer = setTimeout(() => {
    op.timeouts.delete(timer);
    if (!op.closed && !op.failure) callback();
  }, delay);
  op.timeouts.add(timer);
}

function stopTracks(stream) {
  for (const track of stream?.getTracks() || []) {
    try { track.stop(); } catch { /* The device may have disappeared. */ }
  }
}

function observe(callback, value) {
  if (typeof callback !== "function") return;
  try { callback(value); } catch { /* An observer must not leak the microphone. */ }
}

function captureError(code, message, cause) {
  const error = new Error(message);
  error.code = code;
  if (cause) error.cause = cause;
  return error;
}

function aborted() {
  const error = captureError("ABORTED", "Запись отменена.");
  error.name = "AbortError";
  return error;
}

function recordingError(error) {
  if (error?.name === "NotSupportedError") {
    return captureError("UNSUPPORTED_FORMAT", "Браузер не смог записать выбранный формат аудио.", error);
  }
  return captureError("RECORDING_FAILED", "Не удалось записать звук. Проверьте микрофон и попробуйте снова.", error);
}

function normalizeError(error) {
  if (typeof error?.code === "string") return error;
  if (error?.name === "AbortError") return aborted();
  if (["NotAllowedError", "PermissionDeniedError", "SecurityError"].includes(error?.name)) {
    return captureError("MIC_PERMISSION_DENIED", "Разрешите доступ к микрофону в настройках браузера.", error);
  }
  if (["NotFoundError", "DevicesNotFoundError"].includes(error?.name)) {
    return captureError("MIC_NOT_FOUND", "Микрофон не найден. Подключите устройство и повторите попытку.", error);
  }
  if (["NotReadableError", "TrackStartError", "OverconstrainedError"].includes(error?.name)) {
    return captureError("MIC_UNAVAILABLE", "Микрофон недоступен. Проверьте устройство и приложения, которые его используют.", error);
  }
  return recordingError(error);
}
