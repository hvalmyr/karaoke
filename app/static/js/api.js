const REQUEST_TIMEOUT_MS = 25_000;

export class ApiError extends Error {
  constructor(message, { code = 'request_failed', status = 0, retryable = true } = {}) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.retryable = retryable;
  }
}

function abortError() {
  return new DOMException('Запрос отменён.', 'AbortError');
}

async function requestJson(url, options, { signal, timeoutMs = REQUEST_TIMEOUT_MS } = {}) {
  if (signal?.aborted) throw abortError();
  const controller = new AbortController();
  let timedOut = false;
  const onAbort = () => controller.abort();
  signal?.addEventListener('abort', onAbort, { once: true });
  const timeout = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    let data;
    try {
      data = await response.json();
    } catch (error) {
      if (controller.signal.aborted) throw error;
      throw new ApiError('Сервер вернул непонятный ответ. Попробуйте ещё раз.', {
        code: 'invalid_response', status: response.status,
      });
    }
    if (!response.ok) {
      const error = data?.error;
      throw new ApiError(
        typeof error?.message === 'string' ? error.message : 'Не удалось выполнить запрос. Попробуйте ещё раз.',
        {
          code: typeof error?.code === 'string' ? error.code : 'request_failed',
          status: response.status,
          retryable: typeof error?.retryable === 'boolean' ? error.retryable : true,
        },
      );
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) {
      throw new ApiError('Сервер вернул непонятный ответ.', { code: 'invalid_response' });
    }
    return data;
  } catch (error) {
    if (signal?.aborted) throw abortError();
    if (timedOut) {
      throw new ApiError('Поиск занял слишком много времени. Проверьте соединение и повторите замер.', {
        code: 'request_timeout',
      });
    }
    if (error instanceof ApiError) throw error;
    if (error?.name === 'AbortError') throw error;
    throw new ApiError('Не удалось связаться с сервером. Проверьте подключение к интернету.', {
      code: 'network_error',
    });
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener('abort', onAbort);
  }
}

export async function recognize(capture, { requestId, signal } = {}) {
  if (!(capture?.blob instanceof Blob) || !capture.blob.size) {
    throw new ApiError('Запись получилась пустой. Повторите замер.', { code: 'empty_recording' });
  }
  const mime = capture.mimeType || capture.blob.type;
  const extension = mime.includes('ogg') ? 'ogg' : mime.includes('mp4') ? 'mp4' : 'webm';
  const body = new FormData();
  body.append('audio', capture.blob, 'capture.' + extension);
  body.append('request_id', requestId);
  body.append('captured_duration_ms', String(Math.round(capture.durationMs)));
  const data = await requestJson('/api/recognize', { method: 'POST', body }, { signal });
  const statuses = ['synced', 'plain_only', 'not_found', 'instrumental', 'unavailable'];
  if (
    data.request_id !== requestId
    || typeof data.track_id !== 'string'
    || !data.track_id
    || typeof data.title !== 'string'
    || typeof data.artist !== 'string'
    || !statuses.includes(data.status)
    || !['available', 'unavailable'].includes(data.timing_status)
    || (data.synced_lyrics != null && typeof data.synced_lyrics !== 'string')
    || (data.plain_lyrics != null && typeof data.plain_lyrics !== 'string')
  ) {
    throw new ApiError('Ответ распознавания оказался неполным. Повторите замер.', {
      code: 'invalid_response',
    });
  }
  return data;
}

export async function getHealth({ signal } = {}) {
  return requestJson('/api/health', { method: 'GET', cache: 'no-store' }, { signal, timeoutMs: 5_000 });
}
