// Identity check maths: lining a face up on the SFace template, the liveness check, and when
// the exam compares faces.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  IdentitySchedule,
  LivenessCheck,
  TEMPLATE,
  alignmentPoints,
  applyTransform,
  goodForIdentity,
  similarityTransform,
  toModelInput,
} from "../../intelliproctor/static/js/engine/face-id.js";

const rules = JSON.parse(
  readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"),
);
const identity = rules.identity;
const close = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

test("the transform recovers a known scale, rotation and shift", () => {
  const angle = 0.3;
  const scale = 2.5;
  const [tx, ty] = [140, -30];
  // Template points moved into a camera frame; aligning must move them straight back.
  const src = TEMPLATE.map(([x, y]) => [
    scale * (Math.cos(angle) * x - Math.sin(angle) * y) + tx,
    scale * (Math.sin(angle) * x + Math.cos(angle) * y) + ty,
  ]);
  const m = similarityTransform(src);
  src.forEach((p, i) => {
    const [x, y] = applyTransform(m, p);
    close(x, TEMPLATE[i][0], 1e-9);
    close(y, TEMPLATE[i][1], 1e-9);
  });
  close(Math.hypot(m[0], m[1]), 1 / scale); // pure similarity: no shear
  assert.equal(m[2], -m[1]);
  assert.equal(m[3], m[0]);
});

test("the transform is the least-squares fit when the points don't fit exactly", () => {
  const src = TEMPLATE.map(([x, y], i) => [x * 2 + (i % 2 ? 1.5 : -1.5), y * 2 + 3]);
  const m = similarityTransform(src);
  const err = (mm) => src.reduce((sum, p, i) => {
    const [x, y] = applyTransform(mm, p);
    return sum + (x - TEMPLATE[i][0]) ** 2 + (y - TEMPLATE[i][1]) ** 2;
  }, 0);
  const best = err(m);
  for (const nudge of [[1e-3, 0], [0, 1e-3], [-1e-3, 0], [0, -1e-3]]) {
    const other = [m[0] + nudge[0], m[1] + nudge[1], -(m[1] + nudge[1]), m[0] + nudge[0], m[4], m[5]];
    assert.ok(err(other) > best);
  }
  assert.throws(() => similarityTransform(TEMPLATE.map(() => [5, 5])));
});

/** Landmarks with only the points alignment and turnSide read, in 0..1 coordinates. */
function landmarks({ eyeA, eyeB, nose, mouthA, mouthB }) {
  const l = Array.from({ length: 478 }, () => ({ x: 0, y: 0 }));
  const put = (i, [x, y]) => { l[i] = { x, y }; };
  put(33, [eyeA[0] - 0.02, eyeA[1]]); put(133, [eyeA[0] + 0.02, eyeA[1]]);
  put(362, [eyeB[0] - 0.02, eyeB[1]]); put(263, [eyeB[0] + 0.02, eyeB[1]]);
  put(1, nose); put(61, mouthA); put(291, mouthB);
  return l;
}

const FACE = { eyeA: [0.4, 0.4], eyeB: [0.6, 0.4], nose: [0.5, 0.5], mouthA: [0.42, 0.6], mouthB: [0.58, 0.6] };

test("alignment points come in template order whichever way MediaPipe lists them", () => {
  const straight = alignmentPoints(landmarks(FACE), 1000, 500);
  assert.deepEqual(straight.map((p) => p.map((v) => Math.round(v))),
                   [[400, 200], [600, 200], [500, 250], [420, 300], [580, 300]]);
  const swapped = alignmentPoints(landmarks({ ...FACE, eyeA: FACE.eyeB, eyeB: FACE.eyeA,
                                              mouthA: FACE.mouthB, mouthB: FACE.mouthA }), 1000, 500);
  assert.deepEqual(swapped, straight);
});

test("the model input is RGB planes of raw 0..255 values", () => {
  const rgba = new Uint8ClampedArray([10, 20, 30, 255, 40, 50, 60, 255]);
  assert.deepEqual(Array.from(toModelInput(rgba, 1).slice(0, 3)), [10, 20, 30]);
  const two = toModelInput(new Uint8ClampedArray(4 * 4).fill(7), 2);
  assert.equal(two.length, 12);
});

test("goodForIdentity reads the face", () => {
  const m = { faces: 1, pose: { yaw: 5 }, box: { w: 0.25 }, landmarks: [] };
  assert.ok(goodForIdentity(m, identity));
  assert.ok(!goodForIdentity({ ...m, pose: { yaw: 31 } }, identity));
  assert.ok(!goodForIdentity({ ...m, box: { w: 0.05 } }, identity));
  assert.ok(!goodForIdentity({ ...m, faces: 2 }, identity));
});

// ------------------------------------------------------------------------- liveness

const look = (yaw, blink = 0) => ({ faces: 1, blink, pose: { yaw, pitch: 0, roll: 0 } });

function run(check, frames, t0 = 0) {
  let t = t0;
  for (const f of frames) check.update((t += 100), f);
  return t;
}

test("liveness: two blinks, a turn each way, then straight ahead", () => {
  const live = identity.liveness;
  const check = new LivenessCheck(live, 0);
  let t = run(check, [look(0, 0.8), look(0, 0.05)]);
  assert.equal(check.step, "blink");
  t = run(check, [look(0, 0.9), look(0, 0.1)], t);
  assert.equal(check.step, "turn");
  t = run(check, [look(29)], t); // their left: positive yaw, the nose moves to the image's right
  assert.equal(check.step, "turn_back");
  t = run(check, [look(27)], t); // the same side again doesn't count
  assert.equal(check.step, "turn_back");
  t = run(check, [look(-26)], t);
  assert.equal(check.step, "center");
  t = run(check, [look(4)], t);
  assert.ok(check.done);
  assert.deepEqual(check.report(t), { blinks: 2, left_deg: 29, right_deg: 26, ms: t, max_faces: 1 });
});

test("liveness: turns are measured from where the head rests, for a camera off to one side", () => {
  const check = new LivenessCheck(identity.liveness, 0);
  // Resting at 15 degrees (the camera is to their right), with one stray reading while blinking.
  let t = run(check, [look(15), look(15, 0.8), look(16, 0.05), look(40, 0.9), look(14, 0.1)]);
  assert.equal(check.step, "turn");
  t = run(check, [look(28)], t); // only 13 degrees from rest: not a turn yet
  assert.equal(check.step, "turn");
  t = run(check, [look(-6)], t); // 21 degrees to their right
  assert.equal(check.step, "turn_back");
  t = run(check, [look(37)], t); // 22 to their left
  assert.equal(check.step, "center");
  t = run(check, [look(1)], t); // straight at the lens is 14 from rest: not back yet
  assert.equal(check.step, "center");
  t = run(check, [look(12)], t);
  assert.ok(check.done);
  assert.deepEqual(check.report(t), { blinks: 2, left_deg: 22, right_deg: 21, ms: t, max_faces: 1 });
});

test("liveness: a photo never blinks, and a second face is reported", () => {
  const check = new LivenessCheck(identity.liveness, 0);
  const t = run(check, Array.from({ length: 50 }, () => look(0, 0.02)));
  assert.equal(check.step, "blink");
  check.update(t + 100, { faces: 2, blink: 0, pose: { yaw: 0 }, landmarks: [] });
  assert.equal(check.report(t + 100).max_faces, 2);
  assert.ok(!check.timedOut(identity.liveness.timeout_ms));
  assert.ok(check.timedOut(identity.liveness.timeout_ms + 1));
});

test("liveness: half-closed eyes don't count as a blink", () => {
  const check = new LivenessCheck(identity.liveness, 0);
  run(check, Array.from({ length: 6 }, (_, i) => look(0, i % 2 ? 0.4 : 0.1)));
  assert.equal(check.blinks, 0);
});

// ------------------------------------------------------------------------- during the exam

test("checks run every interval, waiting for a good frame", () => {
  const s = new IdentitySchedule(identity, 0);
  const interval = identity.check_interval_ms;
  assert.equal(s.decide(1000, { good: true, oneFace: true }), null);
  assert.equal(s.decide(interval, { good: false, oneFace: true }), null); // due, but a bad angle
  assert.equal(s.decide(interval + 3000, { good: true, oneFace: true }), "interval");
  assert.equal(s.decide(interval + 3100, { good: true, oneFace: true }), null);
  assert.equal(s.decide(2 * interval + 3000, { good: true, oneFace: true }), "interval");
});

test("after the grace period a bad-angle frame is sent, and no face means skip it", () => {
  const s = new IdentitySchedule(identity, 0, "resume");
  assert.equal(s.decide(100, { good: false, oneFace: true }), null);
  assert.equal(s.decide(identity.grace_ms, { good: false, oneFace: true }), "resume");
  s.request("face_back", 50_000);
  assert.equal(s.decide(50_000 + identity.grace_ms, { good: false, oneFace: false }), null);
  assert.equal(s.decide(50_000 + 2 * identity.grace_ms, { good: false, oneFace: false }), null);
  assert.equal(s.pending, null); // gave up; the next interval check comes later
});

test("a trigger runs as soon as the face is good, and keeps the latest reason", () => {
  const s = new IdentitySchedule(identity, 0);
  s.request("face_back", 5000);
  s.request("people", 5200);
  assert.equal(s.decide(5300, { good: true, oneFace: true }), "people");
});
