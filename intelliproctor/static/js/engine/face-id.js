// Identity check maths: lining a face up for the SFace model, the liveness check, and when to
// compare faces during the exam. Pure (no DOM, no network), so it's unit-tested under node.
// The browser only measures; the server holds the threshold and decides.

// Where SFace (like ArcFace) expects both eyes, the nose tip and the mouth corners in its
// 112 x 112 input. OpenCV's FaceRecognizerSF.alignCrop uses the same points.
export const FACE_SIZE = 112;
export const TEMPLATE = [
  [38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041],
];

// MediaPipe FaceLandmarker indices: the corners of each eye (averaged into its centre, which
// doesn't move with gaze like the iris does), the nose tip and the mouth corners.
const EYE_A = [33, 133];
const EYE_B = [362, 263];
const NOSE = 1;
const MOUTH = [61, 291];

const avg = (p, q) => [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2];

/** The five points the template needs, in pixels, image-left point of each pair first. */
export function alignmentPoints(landmarks, width, height) {
  const px = (i) => [landmarks[i].x * width, landmarks[i].y * height];
  const eyes = [avg(px(EYE_A[0]), px(EYE_A[1])), avg(px(EYE_B[0]), px(EYE_B[1]))]
    .sort((p, q) => p[0] - q[0]);
  const mouth = [px(MOUTH[0]), px(MOUTH[1])].sort((p, q) => p[0] - q[0]);
  return [eyes[0], eyes[1], px(NOSE), mouth[0], mouth[1]];
}

/**
 * Least-squares similarity transform (scale, rotation and shift, no shear) that moves the
 * `src` points onto `dst`. Returns [a, b, c, d, e, f] in canvas setTransform order:
 * x' = a x + c y + e, y' = b x + d y + f.
 */
export function similarityTransform(src, dst = TEMPLATE) {
  const n = src.length;
  const mean = (pts, k) => pts.reduce((sum, p) => sum + p[k], 0) / n;
  const [sx, sy, dx, dy] = [mean(src, 0), mean(src, 1), mean(dst, 0), mean(dst, 1)];
  let dotSum = 0;
  let crossSum = 0;
  let spread = 0;
  for (let i = 0; i < n; i += 1) {
    const x = src[i][0] - sx;
    const y = src[i][1] - sy;
    const u = dst[i][0] - dx;
    const v = dst[i][1] - dy;
    dotSum += x * u + y * v;
    crossSum += x * v - y * u;
    spread += x * x + y * y;
  }
  if (spread === 0) throw new Error("The face points are all in one place");
  const a = dotSum / spread; // scale x cos(angle)
  const b = crossSum / spread; // scale x sin(angle)
  return [a, b, -b, a, dx - (a * sx - b * sy), dy - (b * sx + a * sy)];
}

/** Apply a transform from similarityTransform to one point. */
export function applyTransform([a, b, c, d, e, f], [x, y]) {
  return [a * x + c * y + e, b * x + d * y + f];
}

/** RGBA pixels of the aligned face -> the model's input: RGB planes, 0..255 (it scales itself). */
export function toModelInput(rgba, size = FACE_SIZE) {
  const plane = size * size;
  const out = new Float32Array(3 * plane);
  for (let i = 0; i < plane; i += 1) {
    out[i] = rgba[i * 4];
    out[plane + i] = rgba[i * 4 + 1];
    out[2 * plane + i] = rgba[i * 4 + 2];
  }
  return out;
}

/** Is this measurement good enough to compare? One face, facing the camera, close enough. */
export function goodForIdentity(m, settings) {
  return Boolean(m && m.faces === 1 && m.pose && m.box && m.landmarks
    && Math.abs(m.pose.yaw) <= settings.max_yaw_deg && m.box.w >= settings.min_face_width);
}

// ------------------------------------------------------------------------------- liveness

export const LIVENESS_STEPS = ["blink", "turn", "turn_back", "center"];

/**
 * The liveness check: blink twice, turn the head one way, then the other, then look straight
 * at the camera. Feed it face measurements (with `blink` and `pose`); it reports the step and,
 * when done, the measurements the server judges.
 *
 * Turns are measured from where the head rests while the candidate blinks, not from straight
 * at the lens: a camera off to one side makes the resting yaw 10 or 15 degrees, and that
 * candidate should turn as far as anyone else. Either turn may come first: the page asks for
 * left then right, but some cameras mirror the picture.
 */
export class LivenessCheck {
  constructor(settings, start) {
    this.s = settings;
    this.start = start;
    this.step = "blink";
    this.blinks = 0;
    this.closed = false;
    this.restYaws = [];
    this.rest = null;
    this.sides = { left: 0, right: 0 };
    this.firstSide = null;
    this.maxFaces = 0;
    this.done = false;
  }

  /** Update with one measurement taken at `now`. Returns the current step. */
  update(now, m) {
    if (this.done) return this.step;
    const faces = m?.faces ?? 0;
    this.maxFaces = Math.max(this.maxFaces, faces);
    if (faces !== 1 || !m.pose) return this.step;
    const s = this.s;

    // Blinks count whenever they happen; the first step just waits for two.
    if (m.blink >= s.blink_closed) this.closed = true;
    else if (this.closed && m.blink <= s.blink_open) {
      this.closed = false;
      this.blinks += 1;
    }

    if (this.step === "blink") {
      this.restYaws.push(m.pose.yaw);
      if (this.blinks >= s.blinks) {
        this.rest = median(this.restYaws);
        this.step = "turn";
      }
      return this.step;
    }

    const offset = m.pose.yaw - this.rest;
    const turned = Math.abs(offset);
    // Positive yaw is the candidate's left: the camera sees them face on, so their nose moves
    // to the image's right.
    const side = offset >= 0 ? "left" : "right";
    if (turned >= s.turn_deg * 0.5) this.sides[side] = Math.max(this.sides[side], turned);
    if (this.step === "turn" && turned >= s.turn_deg) {
      this.firstSide = side;
      this.step = "turn_back";
    } else if (this.step === "turn_back" && turned >= s.turn_deg && side !== this.firstSide) {
      this.step = "center";
    } else if (this.step === "center" && turned <= 10) {
      this.done = true;
    }
    return this.step;
  }

  timedOut(now) {
    return !this.done && now - this.start > this.s.timeout_ms;
  }

  /** What the server decides on. */
  report(now) {
    return { blinks: this.blinks, left_deg: round1(this.sides.left), right_deg: round1(this.sides.right),
             ms: Math.round(now - this.start), max_faces: this.maxFaces };
  }
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

const round1 = (x) => Math.round(x * 10) / 10;

// ------------------------------------------------------------------------------- during the exam

/**
 * When to compare the face during the exam: every `check_interval_ms`, and soon after a
 * trigger (the face came back, other people left the frame, a resume). A due check waits up
 * to `grace_ms` for a good frame; after that it sends what it has (one face at a bad angle,
 * which the server records as skipped), or gives up if no face was in view at all.
 */
export class IdentitySchedule {
  constructor(settings, now, trigger = null) {
    this.interval = settings.check_interval_ms;
    this.grace = settings.grace_ms;
    this.nextAt = now + this.interval;
    this.pending = trigger ? { trigger, since: now } : null;
  }

  request(trigger, now) {
    if (!this.pending) this.pending = { trigger, since: now };
    else this.pending.trigger = trigger; // the latest reason, still from the first wait
  }

  /** Returns the trigger to check with on this frame, or null. */
  decide(now, { good, oneFace }) {
    if (!this.pending && now >= this.nextAt) this.pending = { trigger: "interval", since: now };
    if (!this.pending) return null;
    const waited = now - this.pending.since;
    if (good || (oneFace && waited >= this.grace)) {
      const { trigger } = this.pending;
      this.pending = null;
      this.nextAt = now + this.interval;
      return trigger;
    }
    if (waited >= this.grace * 2) { // nobody in view for a long time: no_face covers that
      this.pending = null;
      this.nextAt = now + this.interval;
    }
    return null;
  }
}
