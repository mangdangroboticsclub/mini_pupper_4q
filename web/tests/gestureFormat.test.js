import assert from "node:assert/strict";
import test from "node:test";

import {
  DEADZONE_FIELDS,
  DEFAULT_DEADZONE_PATCH,
  armDisplayLabel,
  armProgressPct,
  armTone,
  deadzonePatchFromUi,
  deadzoneUiValue,
  fingerBadges,
  poseStatusLabel,
} from "../src/unoq/gesture_format.js";

test("default deadzone patch matches backend defaults", () => {
  assert.deepEqual({ ...DEFAULT_DEADZONE_PATCH }, { roll_dead_deg: 20, follow_center_db: 0.08, follow_span_db: 0.12 });
  assert.equal(DEADZONE_FIELDS.length, 3);
});

test("deadzone UI percent/degree conversion roundtrips cleanly", () => {
  const cfg = { roll_dead_deg: 20.0, follow_center_db: 0.08, follow_span_db: 0.12 };
  assert.equal(deadzoneUiValue("roll_dead_deg", cfg), 20);
  assert.equal(deadzoneUiValue("follow_center_db", cfg), 8);
  assert.equal(deadzoneUiValue("follow_span_db", cfg), 12);

  assert.deepEqual(deadzonePatchFromUi("follow_center_db", 8), { follow_center_db: 0.08 });
  assert.deepEqual(deadzonePatchFromUi("follow_center_db", 12.5), { follow_center_db: 0.125 });
  assert.deepEqual(deadzonePatchFromUi("follow_span_db", 12), { follow_span_db: 0.12 });
  assert.deepEqual(deadzonePatchFromUi("roll_dead_deg", 22.5), { roll_dead_deg: 22.5 });
});

test("deadzone patch clamps to slider bounds and ignores invalid input", () => {
  assert.deepEqual(deadzonePatchFromUi("roll_dead_deg", -5), { roll_dead_deg: 0 });
  assert.deepEqual(deadzonePatchFromUi("roll_dead_deg", 99), { roll_dead_deg: 40 });
  assert.deepEqual(deadzonePatchFromUi("follow_center_db", 50), { follow_center_db: 0.25 });
  assert.deepEqual(deadzonePatchFromUi("follow_span_db", 99), { follow_span_db: 0.3 });
  assert.deepEqual(deadzonePatchFromUi("follow_span_db", "abc"), {});
  assert.deepEqual(deadzonePatchFromUi("unknown_key", 5), {});
  assert.equal(deadzoneUiValue("follow_span_db", {}), null);
});

test("finger badges always render in T I M R P order and coerce booleans", () => {
  const b = fingerBadges({ thumb: true, index: false, middle: 1, ring: 0, pinky: true });
  assert.deepEqual(b.map((x) => x.short), ["T", "I", "M", "R", "P"]);
  assert.deepEqual(b.map((x) => x.on), [true, false, true, false, true]);
  assert.equal(fingerBadges(null).filter((x) => x.on).length, 0);
});

test("arm state tones, labels and progress bar clamping", () => {
  assert.equal(armTone("DISARMED"), "off");
  assert.equal(armTone("WAIT_PALM"), "wait");
  assert.equal(armTone("COUNTDOWN"), "count");
  assert.equal(armTone("ACTIVE"), "active");

  assert.equal(armDisplayLabel({ state: "COUNTDOWN", remaining: 2.34 }), "Starting follow in 2.3s");
  assert.equal(armDisplayLabel({ state: "DISARMED", label: "Show FIST" }), "Show FIST");
  assert.equal(armProgressPct({ progress: 0.456 }), 46);
  assert.equal(armProgressPct({ progress: 5 }), 100);
  assert.equal(armProgressPct({ progress: -1 }), 0);
});

test("pose status label reports tracker state and thread liveness", () => {
  assert.equal(poseStatusLabel(null), "Gestures off");
  assert.equal(poseStatusLabel({ on: false }), "Gestures off");
  assert.equal(poseStatusLabel({ on: true, label: "LOOK UP" }), "LOOK UP");
  assert.equal(poseStatusLabel({ on: true, thread_alive: false, label: "LOOK UP" }), "Tracker thread stopped");
});
