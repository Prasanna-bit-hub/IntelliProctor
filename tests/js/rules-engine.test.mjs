// Rule engine: persistence windows, grace, cooldowns, instant events, flush.
// Run: npm test   (also run by pytest via tests/test_js_engine.py)
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { RuleEngine } from "../../intelliproctor/static/js/engine/rules-engine.js";

const rules = JSON.parse(
  readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"),
);

function setup() {
  const events = [];
  let n = 0;
  const engine = new RuleEngine(rules, { onEvent: (e) => events.push(e), makeId: () => `e${++n}` });
  return { engine, events };
}

/** Drive one condition at 10 Hz from `from` to `to` (inclusive) with value `v`. */
function run(engine, type, from, to, v, step = 100) {
  for (let t = from; t <= to; t += step) engine.update(t, { [type]: v });
}

test("a condition shorter than the persistence window raises nothing", () => {
  const { engine, events } = setup();
  run(engine, "gaze_away", 0, 1900, true); // persist_ms = 2000
  run(engine, "gaze_away", 2000, 4000, false);
  assert.equal(events.length, 0);
});

test("looking away for 5 s gives exactly one event lasting 5 s", () => {
  const { engine, events } = setup();
  run(engine, "gaze_away", 0, 5000, true);
  run(engine, "gaze_away", 5100, 8000, false);
  assert.deepEqual(events.map((e) => e.kind), ["start", "end"]);
  const [start, end] = events;
  assert.equal(start.id, end.id);
  assert.equal(start.startedAt, 0, "start is backdated to when the condition began");
  assert.equal(start.durationMs, 2000, "reported once the persistence window is crossed");
  assert.equal(end.durationMs, 5000);
});

test("brief dropouts inside the grace window don't split an event", () => {
  const { engine, events } = setup();
  run(engine, "no_face", 0, 4000, true);
  run(engine, "no_face", 4100, 4400, false); // 400 ms blink < 600 ms grace
  run(engine, "no_face", 4500, 9000, true);
  run(engine, "no_face", 9100, 11000, false);
  assert.deepEqual(events.map((e) => e.kind), ["start", "end"]);
  assert.equal(events[1].durationMs, 9000);
});

test("a dropout during the persistence window is bridged by the grace period too", () => {
  const { engine, events } = setup();
  run(engine, "gaze_away", 0, 1000, true);
  run(engine, "gaze_away", 1100, 1300, false);
  run(engine, "gaze_away", 1400, 2500, true);
  assert.equal(events[0]?.kind, "start");
  assert.equal(events[0].startedAt, 0);
});

test("a longer gap resets the persistence window", () => {
  const { engine, events } = setup();
  run(engine, "gaze_away", 0, 1500, true);
  run(engine, "gaze_away", 1600, 2600, false); // 1 s > grace
  run(engine, "gaze_away", 2700, 4500, true); // only 1.8 s since restart
  assert.equal(events.length, 0);
});

test("cooldown delays the next event of the same type", () => {
  const { engine, events } = setup();
  // head_turned: persist 2000, cooldown 5000
  run(engine, "head_turned", 0, 3000, true);
  run(engine, "head_turned", 3100, 4000, false); // ends at ~3700 (grace)
  const endAt = 3700;
  run(engine, "head_turned", 4100, 12000, true);
  const starts = events.filter((e) => e.kind === "start");
  assert.equal(starts.length, 2);
  assert.ok(starts[1].startedAt >= endAt + 5000, "second event starts after the cooldown");
});

test("rules are independent of each other", () => {
  const { engine, events } = setup();
  for (let t = 0; t <= 3500; t += 100) engine.update(t, { no_face: true, talking: t < 1000 });
  assert.deepEqual(events.map((e) => `${e.kind}:${e.type}`), ["start:no_face"]);
});

test("event-driven rules (persist 0) start and end immediately", () => {
  const { engine, events } = setup();
  engine.update(1000, { tab_hidden: true });
  engine.update(7500, { tab_hidden: false });
  assert.deepEqual(events.map((e) => e.kind), ["start", "end"]);
  assert.equal(events[0].durationMs, 0);
  assert.equal(events[1].durationMs, 6500);
});

test("instant triggers respect the cooldown", () => {
  const { engine, events } = setup();
  assert.ok(engine.trigger("copy_paste", 0, { action: "paste" }));
  assert.equal(engine.trigger("copy_paste", 1000), null); // cooldown 3000
  assert.ok(engine.trigger("copy_paste", 3500));
  assert.deepEqual(events.map((e) => [e.kind, e.durationMs]), [["instant", 0], ["instant", 0]]);
  assert.deepEqual(events[0].meta, { action: "paste" });
});

test("meta from conditions is attached and merged", () => {
  const { engine, events } = setup();
  for (let t = 0; t <= 2600; t += 100) {
    engine.update(t, { multiple_people: { active: true, meta: { persons: t > 2500 ? 3 : 2 } } });
  }
  run(engine, "multiple_people", 2700, 4000, { active: false });
  assert.equal(events[0].meta.persons, 2);
  assert.equal(events[1].meta.persons, 3);
});

test("flush closes open events at the current time", () => {
  const { engine, events } = setup();
  run(engine, "no_face", 0, 6000, true);
  engine.flush(6000);
  assert.deepEqual(events.map((e) => e.kind), ["start", "end"]);
  assert.equal(events[1].durationMs, 6000);
  assert.deepEqual(engine.active(), []);
});

test("unknown condition names are ignored", () => {
  const { engine, events } = setup();
  run(engine, "levitating", 0, 5000, true);
  assert.equal(events.length, 0);
});
