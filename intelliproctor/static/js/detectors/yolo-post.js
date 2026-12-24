// YOLOv8 pre/post-processing (pure; shared by the Web Worker and node tests).
//
// Model output: Float32Array shaped [1, 4 + numClasses, numAnchors] (channel-major):
// cx, cy, w, h in input pixels, then one sigmoid score per COCO class. No built-in NMS.

/** Letterbox geometry for fitting srcW x srcH into a size x size square. */
export function letterbox(srcW, srcH, size) {
  const scale = Math.min(size / srcW, size / srcH);
  const w = Math.round(srcW * scale);
  const h = Math.round(srcH * scale);
  return { scale, w, h, padX: Math.floor((size - w) / 2), padY: Math.floor((size - h) / 2) };
}

/** RGBA pixels (size x size) -> normalised CHW float32 input tensor data. */
export function toChwFloat(rgba, size) {
  const plane = size * size;
  const out = new Float32Array(3 * plane);
  for (let i = 0, p = 0; p < plane; i += 4, p += 1) {
    out[p] = rgba[i] / 255;
    out[plane + p] = rgba[i + 1] / 255;
    out[2 * plane + p] = rgba[i + 2] / 255;
  }
  return out;
}

/** Candidate boxes for the classes we care about, above the score threshold. */
export function decode(output, { numAnchors, numClasses = 80, classes, threshold }) {
  const boxes = [];
  for (let a = 0; a < numAnchors; a += 1) {
    for (const cls of classes) {
      const score = output[(4 + cls) * numAnchors + a];
      if (score < threshold) continue;
      const cx = output[a];
      const cy = output[numAnchors + a];
      const w = output[2 * numAnchors + a];
      const h = output[3 * numAnchors + a];
      boxes.push({ cls, score, x1: cx - w / 2, y1: cy - h / 2, x2: cx + w / 2, y2: cy + h / 2 });
    }
  }
  return boxes;
}

export function iou(a, b) {
  const ix = Math.max(0, Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1));
  const iy = Math.max(0, Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1));
  const inter = ix * iy;
  const union = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter;
  return union > 0 ? inter / union : 0;
}

/** Greedy per-class non-maximum suppression. */
export function nms(boxes, iouThreshold) {
  const kept = [];
  const sorted = [...boxes].sort((p, q) => q.score - p.score);
  for (const box of sorted) {
    if (kept.every((k) => k.cls !== box.cls || iou(k, box) <= iouThreshold)) kept.push(box);
  }
  return kept;
}

export function summarize(boxes, { personClass = 0, phoneClass = 67 } = {}) {
  let persons = 0, phones = 0, maxPersonScore = 0, maxPhoneScore = 0;
  for (const b of boxes) {
    if (b.cls === personClass) {
      persons += 1;
      maxPersonScore = Math.max(maxPersonScore, b.score);
    } else if (b.cls === phoneClass) {
      phones += 1;
      maxPhoneScore = Math.max(maxPhoneScore, b.score);
    }
  }
  return { persons, phones, maxPersonScore, maxPhoneScore };
}

/** Full post-processing: raw output -> { persons, phones, boxes } in input-pixel space. */
export function postprocess(output, det, numAnchors) {
  const classes = [det.yolo_person_class, det.yolo_phone_class];
  const boxes = nms(
    decode(output, { numAnchors, classes, threshold: det.yolo_score_threshold }),
    det.yolo_iou_threshold,
  );
  return { ...summarize(boxes, { personClass: classes[0], phoneClass: classes[1] }), boxes };
}
