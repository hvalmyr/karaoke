/**
 * Optional reproducible checks, no packages or bundler required.
 * Run from any directory: node /path/to/karaoke/tests/core_checks.mjs
 * Node.js is a test-only dependency; it is not needed to serve the application.
 * These are parser/clock checks, NOT a MediaRecorder browser acceptance test.
 */
import { readFile } from "node:fs/promises";

async function loadModule(relativePath) {
  const source = await readFile(new URL(relativePath, import.meta.url), "utf8");
  return import("data:text/javascript;base64," + Buffer.from(source, "utf8").toString("base64"));
}
const { parseLrc, findActiveLine } = await loadModule("../app/static/js/lrc.js");
const { TrackClock } = await loadModule("../app/static/js/clock.js");
const recorderModule = await loadModule("../app/static/js/recorder.js");
// Parsing/importing the recorder verifies module syntax, not any browser APIs.
if (typeof recorderModule.Recorder !== "function" || recorderModule.CAPTURE_DURATION_MS !== 5000) {
  throw new Error("Unexpected recorder module exports.");
}
const fixtures = JSON.parse(await readFile(new URL("./fixtures/lrc.json", import.meta.url), "utf8"));

const checks = [];
function check(name, run) {
  run();
  checks.push(name);
}
function equal(actual, expected) {
  if (JSON.stringify(actual) !== JSON.stringify(expected)) {
    throw new Error("Mismatch: " + JSON.stringify({ actual, expected }));
  }
}
function mustThrow(run, code) {
  let error;
  try { run(); } catch (caught) { error = caught; }
  if (!error || (code && error.code !== code)) throw new Error("Expected error " + (code || ""));
}

for (const fixture of fixtures) {
  check("fixture:" + fixture.name, () => {
    const result = parseLrc(fixture.input);
    for (const [key, value] of Object.entries(fixture.expected)) equal(result[key], value);
    if (fixture.hasWarnings && !result.warnings.length) throw new Error("Missing warnings");
  });
}
check("empty_input", () => equal(parseLrc(""), { lines: [], offsetMs: 0, warnings: [], plainText: "" }));
check("LRC_input_type", () => mustThrow(() => parseLrc(null)));
check("input_length_guard", () => mustThrow(() => parseLrc("a".repeat(262145)), "LRC_LIMIT_EXCEEDED"));
check("line_length_guard", () => mustThrow(() => parseLrc("a".repeat(8193)), "LRC_LIMIT_EXCEEDED"));
check("event_count_guard", () => mustThrow(() => parseLrc("[00:01]x\n".repeat(10001)), "LRC_LIMIT_EXCEEDED"));
check("offset_limit_guard", () => mustThrow(() => parseLrc("[offset:600001]\n[00:01]x"), "LRC_LIMIT_EXCEEDED"));
check("minute_limit_guard", () => mustThrow(() => parseLrc("[1000:00]x"), "LRC_LIMIT_EXCEEDED"));
check("exact_event_count_limit", () => equal(parseLrc("[00:01]x\n".repeat(10000)).lines[0].text.split("\n").length, 10000));

const cues = parseLrc("[00:01]A\n[00:02]\n[00:03]B").lines;
check("active_before_first", () => equal(findActiveLine(cues, 999), -1));
check("active_on_boundary", () => equal(findActiveLine(cues, 1000), 0));
check("active_gap_marker", () => equal(findActiveLine(cues, 2500), 1));
check("active_after_last", () => equal(findActiveLine(cues, 99999), 2));
check("active_empty_and_invalid", () => {
  equal(findActiveLine([], 0), -1);
  equal(findActiveLine(cues, NaN), -1);
});
check("binary_search_matches_linear", () => {
  for (let position = -1000; position <= 5000; position += 17) {
    let expected = -1;
    for (let index = 0; index < cues.length; index += 1) {
      if (cues[index].timeMs <= position) expected = index;
    }
    equal(findActiveLine(cues, position), expected);
  }
});

let now = 1000;
const clock = new TrackClock({ now: () => now });
check("clock_initial", () => {
  equal(clock.running, false);
  equal(clock.getPosition(), 0);
});
check("clock_anchor_includes_recording_and_network", () => {
  clock.start({ positionMs: 60000, recordedAt: 1000 });
  now = 8500;
  equal(clock.getPosition(), 67500);
});
check("clock_manual_positive_and_negative", () => {
  equal(clock.adjust(500), 500);
  equal(clock.getPosition(), 68000);
  equal(clock.adjust(-1000), -500);
  equal(clock.getPosition(), 67000);
});
check("clock_no_interval_drift", () => {
  now = 120001;
  equal(clock.getPosition(), 178501);
});
check("clock_restart_preserves_explicit_offsets", () => {
  clock.start({ positionMs: 90000, recordedAt: 100000, manualOffsetMs: 500, baseOffsetMs: 100 });
  equal(clock.getPosition(103000), 93600);
});
check("clock_negative_position_not_clamped", () => {
  clock.start({ positionMs: -200, recordedAt: 1000 });
  equal(clock.getPosition(1000), -200);
});
check("clock_rejects_nonfinite", () => {
  mustThrow(() => clock.start({ positionMs: NaN, recordedAt: 1 }));
  mustThrow(() => clock.start({ positionMs: 1, recordedAt: Infinity }));
  mustThrow(() => clock.adjust(Infinity));
  mustThrow(() => clock.getPosition(NaN));
});
check("clock_reset", () => {
  clock.reset();
  equal(clock.running, false);
  equal(clock.manualOffsetMs, 0);
  equal(clock.getPosition(), 0);
});

console.log("PASS " + checks.length + " parser/clock checks.");
for (const name of checks) console.log("  " + name);
console.log("Parsed 3 JS modules. No browser, microphone or hardware checks were executed.");
