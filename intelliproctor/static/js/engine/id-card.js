// ID document check maths: finding faces with YuNet, and the capture checks that decide
// whether a photo of a card is good enough to send. Pure (no DOM, no network), so it's
// unit-tested under node. scripts/identity_eval.py --id computes the same measures, so the
// limits in rules.json (identity.id_card) can be set from real photos.
//
// The browser only measures and embeds. The server holds the match bands and decides.

// YuNet (OpenCV Zoo, 2023mar) takes a fixed 640 x 640 BGR image, 0..255, and answers for a
// grid at each of three strides.
export const YUNET_SIZE = 640;
export const YUNET_STRIDES = [8, 16, 32];

// An ID-1 card (bank card size: college IDs, Aadhaar, PAN, driving licences) is 85.6 x 54 mm.
export const CARD_ASPECT = 85.6 / 54;

const clamp01 = (v) => Math.min(Math.max(v, 0), 1);

/** How a w x h image fits in the model's square: scaled down (never up), top-left, padded. */
export function fitInto(width, height, size = YUNET_SIZE) {
  const scale = Math.min(size / width, size / height, 1);
  return { scale, w: Math.round(width * scale), h: Math.round(height * scale) };
}

/** RGBA pixels -> YuNet's input: B, G and R planes, 0..255 (as OpenCV's blobFromImage). */
export function toBgrPlanes(rgba, size = YUNET_SIZE) {
  const plane = size * size;
  const out = new Float32Array(3 * plane);
  for (let i = 0; i < plane; i += 1) {
    out[i] = rgba[i * 4 + 2];
    out[plane + i] = rgba[i * 4 + 1];
    out[2 * plane + i] = rgba[i * 4];
  }
  return out;
}

function iou(a, b) {
  const x1 = Math.max(a.x, b.x);
  const y1 = Math.max(a.y, b.y);
  const x2 = Math.min(a.x + a.w, b.x + b.w);
  const y2 = Math.min(a.y + a.h, b.y + b.h);
  const inter = Math.max(0, x2 - x1) * Math.max(0, y2 - y1);
  const union = a.w * a.h + b.w * b.h - inter;
  return union > 0 ? inter / union : 0;
}

/** Keep the best face of each overlapping group, best first. */
export function nms(faces, threshold = 0.3) {
  const kept = [];
  for (const face of [...faces].sort((a, b) => b.score - a.score)) {
    if (kept.every((k) => iou(k, face) <= threshold)) kept.push(face);
  }
  return kept;
}

/**
 * YuNet's outputs -> faces, as OpenCV's FaceDetectorYN decodes them. `outputs` maps each output
 * name (cls_8, obj_8, bbox_8, kps_8, ... _16, _32) to its data. Each face: { x, y, w, h, score,
 * points } in model pixels; points are YuNet's five (eyes, nose tip, mouth corners).
 */
export function decodeYunet(outputs, { size = YUNET_SIZE, scoreThreshold = 0.7,
                                       nmsThreshold = 0.3, topK = 20 } = {}) {
  const faces = [];
  for (const stride of YUNET_STRIDES) {
    const cols = Math.floor(size / stride);
    const cls = outputs[`cls_${stride}`];
    const obj = outputs[`obj_${stride}`];
    const bbox = outputs[`bbox_${stride}`];
    const kps = outputs[`kps_${stride}`];
    for (let i = 0; i < cols * cols; i += 1) {
      const score = Math.sqrt(clamp01(cls[i]) * clamp01(obj[i]));
      if (score < scoreThreshold) continue;
      const r = Math.floor(i / cols);
      const c = i % cols;
      const cx = (c + bbox[i * 4]) * stride;
      const cy = (r + bbox[i * 4 + 1]) * stride;
      const w = Math.exp(bbox[i * 4 + 2]) * stride;
      const h = Math.exp(bbox[i * 4 + 3]) * stride;
      const points = [];
      for (let n = 0; n < 5; n += 1) {
        points.push([(kps[i * 10 + 2 * n] + c) * stride, (kps[i * 10 + 2 * n + 1] + r) * stride]);
      }
      faces.push({ x: cx - w / 2, y: cy - h / 2, w, h, score, points });
    }
  }
  return nms(faces, nmsThreshold).slice(0, topK);
}

/** Faces found in the model's square, moved back to the source image's pixels. */
export function toSourcePixels(faces, scale) {
  return faces.map((f) => ({
    ...f, x: f.x / scale, y: f.y / scale, w: f.w / scale, h: f.h / scale,
    points: f.points.map(([x, y]) => [x / scale, y / scale]),
  }));
}

export function largestFace(faces) {
  return faces.reduce((best, f) => (!best || f.w * f.h > best.w * best.h ? f : best), null);
}

/** YuNet's five points in the order SFace's template wants: image-left eye and mouth corner
 * first (the same order as face-id.js alignmentPoints). */
export function alignmentPointsYunet(face) {
  const [p0, p1, nose, m0, m1] = face.points;
  const eyes = [p0, p1].sort((a, b) => a[0] - b[0]);
  const mouth = [m0, m1].sort((a, b) => a[0] - b[0]);
  return [eyes[0], eyes[1], nose, mouth[0], mouth[1]];
}

/** The card guide: a card-shaped box in the middle of the frame, `widthShare` of its width. */
export function guideRect(frameW, frameH, widthShare = 0.6, aspect = CARD_ASPECT) {
  let w = frameW * widthShare;
  let h = w / aspect;
  if (h > frameH * 0.9) {
    h = frameH * 0.9;
    w = h * aspect;
  }
  return { x: Math.round((frameW - w) / 2), y: Math.round((frameH - h) / 2),
           w: Math.round(w), h: Math.round(h) };
}

// ----------------------------------------------------------------------- photo quality

/** RGBA -> luminance, 0..255, with OpenCV's BGR2GRAY weights (kept as floats). */
export function toGray(rgba) {
  const n = rgba.length / 4;
  const gray = new Float32Array(n);
  for (let i = 0; i < n; i += 1) {
    gray[i] = 0.299 * rgba[i * 4] + 0.587 * rgba[i * 4 + 1] + 0.114 * rgba[i * 4 + 2];
  }
  return gray;
}

/**
 * Sharpness: the variance of the 4-neighbour Laplacian over the inner pixels (the border has
 * no neighbours). A blurred photo has soft edges, so a low number. Measured on the guide's
 * crop scaled to identity.id_card.metric_width, so it doesn't depend on the camera.
 */
export function laplacianVariance(gray, width, height) {
  let sum = 0;
  let sumSq = 0;
  let n = 0;
  for (let y = 1; y < height - 1; y += 1) {
    for (let x = 1; x < width - 1; x += 1) {
      const i = y * width + x;
      const v = gray[i - width] + gray[i + width] + gray[i - 1] + gray[i + 1] - 4 * gray[i];
      sum += v;
      sumSq += v * v;
      n += 1;
    }
  }
  if (!n) return 0;
  const mean = sum / n;
  return sumSq / n - mean * mean;
}

/** Glare: the share of pixels at or above `level` (blown out by a reflection). */
export function glareFraction(gray, level = 250) {
  if (!gray.length) return 0;
  let bright = 0;
  for (let i = 0; i < gray.length; i += 1) if (gray[i] >= level) bright += 1;
  return bright / gray.length;
}

// Problems with a close-up of a card, in the order the candidate should fix them.
export const CARD_PROBLEMS = ["blurry", "glare", "no_face", "too_far"];

/**
 * What's wrong with a close-up, if anything: [] when it's good enough to send.
 * `m`: { sharpness, glare, faces (in the crop), cropHeight }. `s`: identity.id_card settings.
 */
export function cardProblems(m, s) {
  const problems = [];
  if (m.sharpness < s.min_sharpness) problems.push("blurry");
  if (m.glare > s.max_glare) problems.push("glare");
  const face = largestFace(m.faces || []);
  if (!face) problems.push("no_face");
  else if (face.h / m.cropHeight < s.min_face_height) problems.push("too_far");
  return problems;
}

/** The face-and-card shot needs the candidate's face and the face on the card: two at least.
 * The larger is the candidate's (it's much nearer the camera). */
export function togetherFaces(faces) {
  if (faces.length < 2) return null;
  const sorted = [...faces].sort((a, b) => b.w * b.h - a.w * a.h);
  return { live: sorted[0], card: sorted[1] };
}
