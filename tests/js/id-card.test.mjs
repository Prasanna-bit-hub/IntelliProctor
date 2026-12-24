// ID document check maths: YuNet's decoding, the letterbox, and the capture checks.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  CARD_ASPECT,
  alignmentPointsYunet,
  cardProblems,
  decodeYunet,
  fitInto,
  glareFraction,
  guideRect,
  laplacianVariance,
  largestFace,
  nms,
  toBgrPlanes,
  toGray,
  toSourcePixels,
  togetherFaces,
  YUNET_STRIDES,
} from "../../intelliproctor/static/js/engine/id-card.js";

const rules = JSON.parse(
  readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"),
);
const card = rules.identity.id_card;
const close = (a, b, eps = 1e-4) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

/** Empty YuNet outputs for a 640 square, with one anchor set. */
function outputs(stride, index, { cls = 0.95, obj = 0.95, box = [0.5, 0.5, 1, 1], kps } = {}) {
  const out = {};
  for (const s of YUNET_STRIDES) {
    const n = (640 / s) ** 2;
    out[`cls_${s}`] = new Float32Array(n);
    out[`obj_${s}`] = new Float32Array(n);
    out[`bbox_${s}`] = new Float32Array(n * 4);
    out[`kps_${s}`] = new Float32Array(n * 10);
  }
  out[`cls_${stride}`][index] = cls;
  out[`obj_${stride}`][index] = obj;
  out[`bbox_${stride}`].set(box, index * 4);
  out[`kps_${stride}`].set(kps ?? [0, 0, 1, 0, 0.5, 0.5, 0, 1, 1, 1], index * 10);
  return out;
}

test("one anchor decodes as OpenCV's FaceDetectorYN does", () => {
  // Stride 16: 40 columns. Index 83 is row 2, column 3.
  const [face] = decodeYunet(outputs(16, 83, { box: [0.25, 0.75, Math.log(2), Math.log(3)] }));
  const cx = (3 + 0.25) * 16;
  const cy = (2 + 0.75) * 16;
  close(face.w, 32);
  close(face.h, 48);
  close(face.x, cx - 16);
  close(face.y, cy - 24);
  close(face.score, 0.95);
  assert.deepEqual(face.points[0], [3 * 16, 2 * 16]);
  assert.deepEqual(face.points[4], [4 * 16, 3 * 16]);
});

test("scores below the threshold are dropped, and scores are clamped first", () => {
  assert.equal(decodeYunet(outputs(8, 10, { cls: 0.6, obj: 0.6 }), { scoreThreshold: 0.7 }).length, 0);
  const [face] = decodeYunet(outputs(8, 10, { cls: 1.7, obj: 0.81 }), { scoreThreshold: 0.7 });
  close(face.score, 0.9); // sqrt(1 x 0.81)
});

test("overlapping faces keep only the best one", () => {
  const a = { x: 0, y: 0, w: 10, h: 10, score: 0.8 };
  const b = { x: 1, y: 1, w: 10, h: 10, score: 0.9 };
  const c = { x: 50, y: 50, w: 10, h: 10, score: 0.7 };
  assert.deepEqual(nms([a, b, c], 0.3), [b, c]);
});

test("frames fit the model's square without being enlarged, and map back", () => {
  assert.deepEqual(fitInto(1280, 720), { scale: 0.5, w: 640, h: 360 });
  assert.deepEqual(fitInto(320, 200), { scale: 1, w: 320, h: 200 });
  const [moved] = toSourcePixels([{ x: 10, y: 20, w: 30, h: 40, score: 1, points: [[5, 6]] }], 0.5);
  assert.deepEqual([moved.x, moved.y, moved.w, moved.h, moved.points[0]], [20, 40, 60, 80, [10, 12]]);
});

test("the model gets blue, green and red planes", () => {
  const rgba = new Uint8ClampedArray([10, 20, 30, 255, 40, 50, 60, 255, 0, 0, 0, 255, 0, 0, 0, 255]);
  assert.deepEqual([...toBgrPlanes(rgba, 2)], [30, 60, 0, 0, 20, 50, 0, 0, 10, 40, 0, 0]);
});

test("YuNet's points come out in the template's order, image-left first", () => {
  const face = { points: [[60, 40], [30, 40], [45, 55], [58, 70], [32, 70]] };
  assert.deepEqual(alignmentPointsYunet(face), [[30, 40], [60, 40], [45, 55], [32, 70], [58, 70]]);
});

test("the guide is card-shaped and centred, and fits a narrow frame", () => {
  const g = guideRect(1280, 720, 0.6);
  assert.equal(g.w, 768);
  close(g.w / g.h, CARD_ASPECT, 0.01);
  assert.equal(g.x, 256);
  const tall = guideRect(1280, 300, 0.9);
  assert.ok(tall.h <= 270 && tall.y >= 15);
});

// The same 4 x 4 image is in tests/test_identity_eval.py: both sides must agree.
const TINY = Float32Array.from([0, 0, 0, 0, 0, 100, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);

test("sharpness is the Laplacian's variance over the inner pixels", () => {
  // Inner Laplacians: -400, 100, 100, 0. Mean -50, variance 42500.
  close(laplacianVariance(TINY, 4, 4), 42500);
  assert.equal(laplacianVariance(new Float32Array(16).fill(7), 4, 4), 0); // flat: no edges
});

test("luminance uses OpenCV's weights, and glare counts blown-out pixels", () => {
  const gray = toGray(new Uint8ClampedArray([255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255]));
  close(gray[0], 76.245);
  close(gray[1], 149.685);
  close(gray[2], 29.07);
  close(glareFraction(Float32Array.from([255, 251, 249, 0]), 250), 0.5);
});

test("capture checks name each problem, in the order to fix them", () => {
  const face = { x: 0, y: 0, w: 60, h: 80, score: 0.9, points: [] };
  const good = { sharpness: 300, glare: 0, faces: [face], cropHeight: 300 };
  assert.deepEqual(cardProblems(good, card), []);
  assert.deepEqual(cardProblems({ ...good, sharpness: 20, glare: 0.2 }, card), ["blurry", "glare"]);
  assert.deepEqual(cardProblems({ ...good, faces: [] }, card), ["no_face"]);
  assert.deepEqual(cardProblems({ ...good, cropHeight: 1000 }, card), ["too_far"]);
});

test("the face-and-card shot needs two faces, the nearer one the candidate's", () => {
  const big = { x: 0, y: 0, w: 200, h: 250 };
  const small = { x: 400, y: 300, w: 40, h: 50 };
  assert.equal(togetherFaces([big]), null);
  assert.deepEqual(togetherFaces([small, big]), { live: big, card: small });
  assert.equal(largestFace([small, big]), big);
  assert.equal(largestFace([]), null);
});
