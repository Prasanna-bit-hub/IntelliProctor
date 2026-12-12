// Signal maths: head pose from the transformation matrix, gaze, calibration offsets,
// talking (jaw oscillation, not a single yawn), audio, framing.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  TalkDetector,
  blendshapeMap,
  computeBaseline,
  faceConditions,
  faceFraming,
  gazeFromBlendshapes,
  isSpeechLike,
  meanLuma,
  objectConditions,
  poseFromMatrix,
  rms,
  voiceBandRatio,
} from "../../intelliproctor/static/js/engine/signals.js";

const rules = JSON.parse(
  readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"),
);
const det = rules.detection;
const close = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

/** Column-major 4x4 matrix for R = Ry(yaw) * Rx(pitch) * Rz(roll) (degrees). */
function matrix(yawDeg, pitchDeg, rollDeg) {
  const [y, p, r] = [yawDeg, pitchDeg, rollDeg].map((d) => (d * Math.PI) / 180);
  const Ry = [[Math.cos(y), 0, Math.sin(y)], [0, 1, 0], [-Math.sin(y), 0, Math.cos(y)]];
  const Rx = [[1, 0, 0], [0, Math.cos(p), -Math.sin(p)], [0, Math.sin(p), Math.cos(p)]];
  const Rz = [[Math.cos(r), -Math.sin(r), 0], [Math.sin(r), Math.cos(r), 0], [0, 0, 1]];
  const mul = (A, B) => A.map((row) => B[0].map((_, j) => row.reduce((s, v, k) => s + v * B[k][j], 0)));
  const R = mul(mul(Ry, Rx), Rz);
  const data = new Array(16).fill(0);
  for (let row = 0; row < 3; row += 1) for (let col = 0; col < 3; col += 1) data[col * 4 + row] = R[row][col];
  data[15] = 1;
  data[14] = -40; // translation is ignored
  return data;
}

test("pose angles are recovered from the transformation matrix", () => {
  for (const [yaw, pitch, roll] of [[0, 0, 0], [30, 0, 0], [-25, 10, 5], [12, -18, -7], [60, 35, 20]]) {
    const pose = poseFromMatrix(matrix(yaw, pitch, roll));
    close(pose.yaw, yaw);
    close(pose.pitch, pitch);
    close(pose.roll, roll);
  }
  assert.equal(poseFromMatrix([1, 2, 3]), null);
});

test("looking down tilts the face normal towards -Y, which reads as positive pitch", () => {
  const data = matrix(0, 20, 0);
  const normalY = data[2 * 4 + 1]; // R[1][2]: Y component of the rotated +Z axis
  assert.ok(normalY < 0);
  assert.ok(poseFromMatrix(data).pitch > 0);
});

test("gaze from blendshapes", () => {
  const bs = blendshapeMap([
    { categoryName: "eyeLookOutLeft", score: 0.7 },
    { categoryName: "eyeLookInRight", score: 0.6 },
    { categoryName: "eyeLookDownLeft", score: 0.2 },
    { categoryName: "eyeLookDownRight", score: 0.2 },
  ]);
  const g = gazeFromBlendshapes(bs);
  close(g.x, -0.65); // looking to the candidate's left
  close(g.y, -0.2);
  assert.deepEqual(gazeFromBlendshapes({}), { x: 0, y: 0 });
});

test("calibration baseline uses medians and needs enough samples", () => {
  const samples = [
    { yaw: 4, pitch: -6, roll: 1, gazeX: 0.05, gazeY: -0.1 },
    { yaw: 5, pitch: -5, roll: 0, gazeX: 0.04, gazeY: -0.12 },
    { yaw: 40, pitch: 30, roll: 9, gazeX: 0.9, gazeY: 0.9 }, // a twitch
    { yaw: 6, pitch: -4, roll: 2, gazeX: 0.06, gazeY: -0.08 },
    null,
  ];
  const base = computeBaseline(samples, 3);
  assert.deepEqual(
    { yaw: base.yaw, pitch: base.pitch, samples: base.samples },
    { yaw: 5.5, pitch: -4.5, samples: 4 },
  );
  assert.equal(computeBaseline(samples, 10), null);
});

test("head and gaze rules measure deviation from the calibrated baseline", () => {
  const base = { yaw: 15, pitch: -10, roll: 0, gazeX: 0.1, gazeY: -0.1 };
  const face = (yaw, pitch, gx = 0.1, gy = -0.1) => ({
    faces: 1, pose: { yaw, pitch, roll: 0 }, gaze: { x: gx, y: gy },
  });
  // Sitting 15 deg off-axis is "neutral" for this candidate: no head_turned.
  assert.equal(faceConditions(face(15, -10), base, det).head_turned.active, false);
  assert.equal(faceConditions(face(35, -10), base, det).head_turned.active, false); // +20 < 25
  assert.equal(faceConditions(face(41, -10), base, det).head_turned.active, true); // +26
  assert.equal(faceConditions(face(-11, -10), base, det).head_turned.active, true); // -26
  assert.equal(faceConditions(face(15, 11), base, det).head_down.active, true); // +21 down
  assert.equal(faceConditions(face(15, -40), base, det).head_down.active, false); // looking up
  assert.equal(faceConditions(face(15, -10, 0.6), base, det).gaze_away.active, true);
  assert.equal(faceConditions(face(15, -10, 0.1, -0.6), base, det).gaze_away.active, true);
  assert.equal(faceConditions(face(15, -10, 0.1, 0.5), base, det).gaze_away.active, false);
  const meta = faceConditions(face(41, -10), base, det).head_turned.meta;
  assert.equal(meta.yaw, 26);
});

test("face count rules; pose rules are off without a face", () => {
  const none = faceConditions({ faces: 0 }, { yaw: 0 }, det, true);
  assert.equal(none.no_face, true);
  assert.equal(none.head_turned.active, false);
  assert.equal(none.talking, false);
  assert.equal(faceConditions({ faces: 2, pose: { yaw: 0, pitch: 0 }, gaze: { x: 0, y: 0 } },
    { yaw: 0, pitch: 0, gazeX: 0, gazeY: 0 }, det).multiple_faces, true);
});

function feed(detector, fn, ms = 1500, step = 33) {
  for (let t = 0; t <= ms; t += step) detector.push(t, fn(t));
}

test("talking = sustained jaw oscillation", () => {
  const talk = new TalkDetector({ windowMs: det.talk_window_ms, minStd: det.talk_jaw_std,
                                  minCrossings: det.talk_min_crossings });
  feed(talk, (t) => 0.15 + 0.12 * Math.sin((2 * Math.PI * 4 * t) / 1000)); // ~4 syllables/s
  assert.equal(talk.isTalking(), true);
});

test("a yawn (one slow open-hold-close) is not talking", () => {
  const talk = new TalkDetector({ windowMs: det.talk_window_ms, minStd: det.talk_jaw_std,
                                  minCrossings: det.talk_min_crossings });
  feed(talk, (t) => Math.min(0.9, t / 600)); // slow ramp to wide open
  assert.equal(talk.isTalking(), false);
  talk.reset();
  feed(talk, () => 0.85); // holding the yawn
  assert.equal(talk.isTalking(), false);
});

test("a still mouth and sensor noise are not talking", () => {
  const talk = new TalkDetector({ windowMs: 1500, minStd: 0.06, minCrossings: 3 });
  feed(talk, (t) => 0.05 + 0.01 * Math.sin(t)); // tiny jitter
  assert.equal(talk.isTalking(), false);
  const fresh = new TalkDetector();
  fresh.push(0, 0.5);
  assert.equal(fresh.isTalking(), false, "not enough samples yet");
});

test("audio: voice-band ratio and speech detection relative to the noise floor", () => {
  const binHz = 50;
  const spectrum = new Float32Array(200); // 0..10 kHz
  for (let i = 0; i < spectrum.length; i += 1) {
    const f = i * binHz;
    spectrum[i] = f >= 300 && f <= 3400 ? 10 : 1;
  }
  const ratio = voiceBandRatio(spectrum, binHz, det.audio_band_hz);
  assert.ok(ratio > 0.7, `ratio ${ratio}`);
  const hum = new Float32Array(200).fill(0);
  hum[1] = 100; // 50 Hz mains hum is outside the counted range
  hum[2] = 100;
  assert.equal(voiceBandRatio(hum, binHz, det.audio_band_hz), 0);

  const floor = 0.01;
  assert.equal(isSpeechLike({ level: 0.05, voiceRatio: 0.8 }, floor, det), true);
  assert.equal(isSpeechLike({ level: 0.02, voiceRatio: 0.8 }, floor, det), false); // too quiet
  assert.equal(isSpeechLike({ level: 0.05, voiceRatio: 0.2 }, floor, det), false); // not voice
  close(rms(new Float32Array([0.5, -0.5, 0.5, -0.5])), 0.5);
});

test("object detector conditions", () => {
  const c = objectConditions({ persons: 2, phones: 1, maxPhoneScore: 0.734 });
  assert.equal(c.multiple_people.active, true);
  assert.equal(c.phone_detected.active, true);
  assert.equal(c.phone_detected.meta.score, 0.73);
  assert.equal(objectConditions({ persons: 1, phones: 0, maxPhoneScore: 0 }).multiple_people.active, false);
});

test("face framing guide and brightness", () => {
  assert.equal(faceFraming({ w: 0.3, cx: 0.5, cy: 0.5 }).ok, true);
  assert.equal(faceFraming({ w: 0.1, cx: 0.5, cy: 0.5 }).reason, "too_far");
  assert.equal(faceFraming({ w: 0.8, cx: 0.5, cy: 0.5 }).reason, "too_close");
  assert.equal(faceFraming({ w: 0.3, cx: 0.85, cy: 0.5 }).reason, "off_center");
  assert.equal(faceFraming(null).reason, "no_face");
  const grey = new Uint8ClampedArray(4 * 100).fill(128);
  close(meanLuma(grey), 128, 1e-9);
});
