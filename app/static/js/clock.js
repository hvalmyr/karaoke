/**
 * A track-position anchor in the page's monotonic clock domain.
 * The UI owns end-of-track handling and clamping; this clock does not clamp.
 */
export class TrackClock {
  constructor({ now = () => performance.now() } = {}) {
    if (typeof now !== "function") throw new TypeError("now must be a function.");
    this.now = now;
    this.reset();
  }

  /** positionMs refers to the beginning of the sample recorded at recordedAt. */
  start({ positionMs, recordedAt, manualOffsetMs = 0, baseOffsetMs = 0 }) {
    finite(positionMs, "positionMs");
    finite(recordedAt, "recordedAt");
    finite(manualOffsetMs, "manualOffsetMs");
    finite(baseOffsetMs, "baseOffsetMs");
    this._positionMs = positionMs;
    this._recordedAt = recordedAt;
    this._manualOffsetMs = manualOffsetMs;
    this._baseOffsetMs = baseOffsetMs;
    this._running = true;
    return this;
  }

  /** Returns milliseconds, or 0 when no anchor has been established. */
  getPosition(at = this.now()) {
    finite(at, "at");
    if (!this._running) return 0;
    return finite(this._positionMs + (at - this._recordedAt) +
      this._baseOffsetMs + this._manualOffsetMs, "position");
  }

  /** Positive adjustments advance the lyrics. Returns the new manual offset. */
  adjust(deltaMs) {
    finite(deltaMs, "deltaMs");
    this._manualOffsetMs = finite(this._manualOffsetMs + deltaMs, "manualOffsetMs");
    return this._manualOffsetMs;
  }

  reset() {
    this._positionMs = 0;
    this._recordedAt = 0;
    this._manualOffsetMs = 0;
    this._baseOffsetMs = 0;
    this._running = false;
  }

  get manualOffsetMs() { return this._manualOffsetMs; }
  get running() { return this._running; }
}

function finite(value, name) {
  if (!Number.isFinite(value)) throw new TypeError(name + " must be finite.");
  return value;
}
