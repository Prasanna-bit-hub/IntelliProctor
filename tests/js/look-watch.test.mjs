// Repeated long looks at one spot off the screen, and a phone in several frames in a row.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { LookWatch, lookDirection, spotName } from "../../intelliproctor/static/js/engine/look-watch.js";
import { InARow, faceConditions } from "../../intelliproctor/static/js/engine/signals.js";

const rules = JSON.parse(readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"));
const settings = rules.looks;
const LEFT = { x: -32, y: -4 };
const RIGHT = { x: 30, y: 0 };

/** Plays [direction or null, ms] steps at ten a second and collects what the watch reports. */
function play(steps, watch = new LookWatch(settings)) {
  const out = [];
  let now = 0;
  for (const [direction, ms] of steps) {
    for (const end = now + ms; now < end; now += 100) {
      const found = watch.push(now, direction);
      if (found) out.push(found);
    }
  }
  return out;
}
const look = (direction, ms = settings.min_ms + 500) => [[direction, ms], [null, 5000]];
const times = (n, steps) => Array.from({ length: n }, () => steps).flat();

test("the same spot three times is reported once, with where and how fast", () => {
  const [found, ...more] = play(times(settings.repeats, look(LEFT)));
  assert.deepEqual(more, []);
  assert.deepEqual([found.spot, found.looks], ["left", settings.repeats]);
  assert.ok(found.within_s >= 15 && found.within_s <= 25, String(found.within_s));
});

test("then the spot has to earn it again", () => {
  assert.equal(play(times(settings.repeats * 2 - 1, look(LEFT))).length, 1);
  assert.equal(play(times(settings.repeats * 2, look(LEFT))).length, 2);
});

test("glances, one very long look, and different spots are not repeats", () => {
  assert.deepEqual(play(times(20, look(LEFT, settings.min_ms - 500))), []);
  assert.deepEqual(play(look(LEFT, 60000)), []);
  assert.deepEqual(play([...look(LEFT), ...look(RIGHT), ...look({ x: 0, y: -30 }), ...look(LEFT)]), []);
});

test("looks far apart in time are not repeats", () => {
  assert.deepEqual(play(times(settings.repeats, [...look(LEFT), [null, settings.window_ms]])), []);
});

test("a flicker in the measurements doesn't split a look", () => {
  const flicker = [[LEFT, 1500], [null, 300], [LEFT, 1900], [null, 5000]];
  assert.equal(play(times(settings.repeats, flicker)).length, 1);
});

test("head and eyes both say where, from the candidate's side", () => {
  const base = { yaw: 0, pitch: 0, gazeX: 0, gazeY: 0 };
  const face = (yaw, pitch, x = 0, y = 0) => ({ faces: 1, pose: { yaw, pitch }, gaze: { x, y }, jawOpen: 0 });
  const spot = (m) => {
    const d = lookDirection(faceConditions(m, base, rules.detection), settings.gaze_deg);
    return d && spotName(d);
  };
  assert.equal(spot(face(0, 0)), null);
  assert.equal(spot(face(35, 0)), "left"); // positive yaw is their left
  assert.equal(spot(face(-35, 0)), "right");
  assert.equal(spot(face(0, 0, 0.6)), "right");
  assert.equal(spot(face(0, 30)), "down");
  assert.equal(spot(face(28, 24)), "down_left");
  assert.equal(lookDirection(faceConditions({ faces: 0 }, base, rules.detection), settings.gaze_deg), null);
});

test("a phone counts only in frames that follow each other", () => {
  const { phone_frames: needed } = rules.lock;
  const row = new InARow(needed);
  const push = (...hits) => hits.map((hit) => row.push(hit)).at(-1);
  assert.equal(push(...Array(needed - 1).fill(true)), false);
  assert.equal(push(false, ...Array(needed - 1).fill(true)), false);
  assert.equal(push(true), true);
});
