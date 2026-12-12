// YOLOv8 post-processing: decode, NMS, counting people and phones.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  decode,
  iou,
  letterbox,
  nms,
  postprocess,
  toChwFloat,
} from "../../intelliproctor/static/js/detectors/yolo-post.js";

const det = { yolo_person_class: 0, yolo_phone_class: 67, yolo_score_threshold: 0.45,
              yolo_iou_threshold: 0.45 };
const ANCHORS = 10;

/** Build a fake [84, ANCHORS] output with the given anchors filled in. */
function output(entries) {
  const out = new Float32Array(84 * ANCHORS);
  for (const { a, cx, cy, w, h, cls, score } of entries) {
    out[a] = cx;
    out[ANCHORS + a] = cy;
    out[2 * ANCHORS + a] = w;
    out[3 * ANCHORS + a] = h;
    out[(4 + cls) * ANCHORS + a] = score;
  }
  return out;
}

test("letterbox keeps aspect ratio and centres the image", () => {
  assert.deepEqual(letterbox(640, 480, 320), { scale: 0.5, w: 320, h: 240, padX: 0, padY: 40 });
  assert.deepEqual(letterbox(480, 640, 320), { scale: 0.5, w: 240, h: 320, padX: 40, padY: 0 });
});

test("pixels become a normalised CHW tensor", () => {
  // 2x2 image: red, green, blue, grey
  const rgba = new Uint8ClampedArray([255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 51, 51, 51, 255]);
  const chw = [...toChwFloat(rgba, 2)].map((v) => Math.round(v * 100) / 100);
  assert.deepEqual(chw, [1, 0, 0, 0.2, 0, 1, 0, 0.2, 0, 0, 1, 0.2]);
});

test("decode keeps only wanted classes above the threshold", () => {
  const out = output([
    { a: 0, cx: 100, cy: 100, w: 50, h: 120, cls: 0, score: 0.9 },
    { a: 1, cx: 200, cy: 100, w: 20, h: 40, cls: 67, score: 0.6 },
    { a: 2, cx: 50, cy: 50, w: 10, h: 10, cls: 2, score: 0.99 }, // a car: ignored
    { a: 3, cx: 60, cy: 60, w: 10, h: 10, cls: 0, score: 0.3 }, // too weak
  ]);
  const boxes = decode(out, { numAnchors: ANCHORS, classes: [0, 67], threshold: 0.45 });
  assert.deepEqual(boxes.map((b) => [b.cls, b.score]), [[0, 0.8999999761581421], [67, 0.6000000238418579]]);
  assert.deepEqual([boxes[0].x1, boxes[0].y1, boxes[0].x2, boxes[0].y2], [75, 40, 125, 160]);
});

test("NMS merges overlapping boxes of the same class only", () => {
  const a = { cls: 0, score: 0.9, x1: 0, y1: 0, x2: 100, y2: 100 };
  const b = { cls: 0, score: 0.8, x1: 5, y1: 5, x2: 105, y2: 105 }; // same person
  const c = { cls: 0, score: 0.7, x1: 200, y1: 0, x2: 300, y2: 100 }; // another person
  const d = { cls: 67, score: 0.6, x1: 5, y1: 5, x2: 95, y2: 95 }; // phone in hand
  assert.ok(iou(a, b) > 0.8);
  assert.equal(iou(a, c), 0);
  assert.deepEqual(nms([b, c, a, d], 0.45), [a, c, d]);
});

test("postprocess counts people and phones after NMS", () => {
  const out = output([
    { a: 0, cx: 100, cy: 160, w: 120, h: 300, cls: 0, score: 0.88 },
    { a: 1, cx: 102, cy: 158, w: 118, h: 296, cls: 0, score: 0.80 }, // duplicate anchor
    { a: 2, cx: 250, cy: 160, w: 100, h: 280, cls: 0, score: 0.70 }, // second person
    { a: 3, cx: 140, cy: 200, w: 30, h: 60, cls: 67, score: 0.55 },
  ]);
  const r = postprocess(out, det, ANCHORS);
  assert.equal(r.persons, 2);
  assert.equal(r.phones, 1);
  assert.ok(Math.abs(r.maxPhoneScore - 0.55) < 1e-6);
});
