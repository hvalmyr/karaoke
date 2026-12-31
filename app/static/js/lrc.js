const MAX_INPUT_LENGTH = 262144; // UTF-16 code units, not bytes.
const MAX_LINE_LENGTH = 8192;
const MAX_EVENTS = 10000;
const MAX_OFFSET_MS = 600000;
const MAX_MINUTES = 999;

/**
 * Parse simple LRC into sorted line-level cues. Metadata is not displayed.
 * Global [offset:+N] means earlier: effective time = timestamp - N.
 * offsetMs is informational: it has ALREADY been applied to every returned cue.
 * Malformed timed rows are skipped; size limits throw LRC_LIMIT_EXCEEDED.
 * Plain/cue text is untrusted: render it with textContent.
 */
export function parseLrc(raw) {
  if (typeof raw !== "string") throw new TypeError("LRC must be a string.");
  if (raw.length > MAX_INPUT_LENGTH) limit("Слишком большой файл текста.");

  const events = [];
  const plainRows = [];
  const warnings = [];
  let offsetMs = 0;
  let offsetCount = 0;
  let invalidOffsets = 0;
  let malformedCount = 0;
  let untimedCount = 0;
  let removedWordTimes = false;

  for (const sourceRow of raw.replace(/^\uFEFF/, "").split(/\r\n?|\n/)) {
    if (sourceRow.length > MAX_LINE_LENGTH) limit("Слишком длинная строка текста.");
    const row = sourceRow.trim();
    if (!row) {
      plainRows.push("");
      continue;
    }

    const metadata = /^\[([a-z][a-z0-9_-]*)\s*:(.*?)\]\s*$/i.exec(row);
    if (metadata) {
      if (metadata[1].toLowerCase() === "offset") {
        const value = metadata[2].trim();
        if (!/^[+-]?\d+$/.test(value)) {
          invalidOffsets += 1;
          continue;
        }
        const parsed = Number(value);
        if (!Number.isFinite(parsed) || Math.abs(parsed) > MAX_OFFSET_MS) {
          limit("Поправка LRC должна быть в пределах ±600000 мс.");
        }
        offsetMs = parsed;
        offsetCount += 1;
      }
      continue;
    }

    const times = [];
    let remaining = row;
    let malformed = false;
    while (remaining.startsWith("[")) {
      const match = /^\[(\d+):(\d{2})(?:\.(\d{1,3}))?\]/.exec(remaining);
      if (!match) {
        malformed = /^\[\s*\d/.test(remaining);
        break;
      }
      const minutes = Number(match[1]);
      const seconds = Number(match[2]);
      if (minutes > MAX_MINUTES) limit("Слишком большое значение минут в LRC.");
      if (seconds > 59) {
        malformed = true;
        break;
      }
      const fractionMs = Number((match[3] || "").padEnd(3, "0"));
      times.push(minutes * 60000 + seconds * 1000 + fractionMs);
      if (events.length + times.length > MAX_EVENTS) limit("Слишком много временных меток.");
      remaining = remaining.slice(match[0].length).trimStart();
    }
    if (malformed) {
      malformedCount += 1;
      continue;
    }

    // Enhanced LRC is deliberately rendered at line granularity in this MVP.
    const text = remaining.replace(/<\d+:[0-5]\d(?:\.\d{1,3})?>/g, () => {
      removedWordTimes = true;
      return "";
    }).trim();
    plainRows.push(text);
    if (!times.length) {
      if (text) untimedCount += 1;
      continue;
    }
    for (const timeMs of times) events.push({ timeMs, text, order: events.length });
  }

  if (offsetCount > 1) warnings.push("Указано несколько offset; применён последний корректный.");
  if (invalidOffsets) warnings.push("Пропущены неверные теги offset: " + invalidOffsets + ".");
  if (malformedCount) warnings.push("Пропущены строки с неверными таймкодами: " + malformedCount + ".");
  if (untimedCount && events.length) {
    warnings.push("Строки без таймкодов доступны только в обычном тексте: " + untimedCount + ".");
  }
  if (removedWordTimes) warnings.push("Пословные метки убраны; используется построчная синхронизация.");

  events.sort((left, right) => left.timeMs - right.timeMs || left.order - right.order);
  const lines = [];
  for (const event of events) {
    const timeMs = event.timeMs - offsetMs;
    const previous = lines[lines.length - 1];
    if (previous && previous.timeMs === timeMs) {
      if (event.text) previous.text = previous.text ? previous.text + "\n" + event.text : event.text;
    } else {
      // Empty timestamped entries remain cues and clear the active text in a gap.
      lines.push({ timeMs, text: event.text });
    }
  }
  return { lines, offsetMs, warnings, plainText: plainRows.join("\n").trim() };
}

/** Find the last cue at or before positionMs in a sorted array, in O(log n). */
export function findActiveLine(lines, positionMs) {
  if (!Array.isArray(lines) || !lines.length || !Number.isFinite(positionMs)) return -1;
  let low = 0;
  let high = lines.length - 1;
  let active = -1;
  while (low <= high) {
    const middle = low + Math.floor((high - low) / 2);
    if (lines[middle].timeMs <= positionMs) {
      active = middle;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  return active;
}

function limit(message) {
  const error = new Error(message);
  error.code = "LRC_LIMIT_EXCEEDED";
  throw error;
}
