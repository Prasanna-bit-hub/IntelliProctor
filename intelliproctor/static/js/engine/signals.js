// Pure signal maths: raw detector output -> measurements -> rule conditions.
// No DOM access, so everything here is unit-tested under node.

const RAD = 180 / Math.PI;

/**
 * Yaw/pitch/roll (degrees) from MediaPipe's 4x4 facial transformation matrix
 * (column-major, canonical face model -> camera space, Y up, face looking along +Z).
 * Decomposed as R = Ry(yaw) * Rx(pitch) * Rz(roll). Positive pitch = head tilted down.
 */
export function poseFromMatrix(data) {
  if (!data || data.length < 16) return null;
  const r = (row, col) => data[col * 4 + row];
  const pitch = Math.asin(Math.max(-1, Math.min(1, -r(1, 2))));
  const yaw = Math.atan2(r(0, 2), r(2, 2));
  const roll = Math.atan2(r(1, 0), r(1, 1));
  return { yaw: yaw * RAD, pitch: pitch * RAD, roll: roll * RAD };
}

/** Turn a MediaPipe blendshape category list into a { name: score } map. */
export function blendshapeMap(categories = []) {
  const out = {};
  for (const c of categories) out[c.categoryName] = c.score;
  return out;
}

/**
 * Eye gaze from blendshapes. x > 0: looking to the candidate's right; y > 0: looking up.
 * ARKit-style names: "In" = towards the nose, "Out" = away from it, per eye.
 */
export function gazeFromBlendshapes(bs) {
  const g = (name) => bs[name] ?? 0;
  const right = (g("eyeLookInLeft") + g("eyeLookOutRight")) / 2;
  const left = (g("eyeLookOutLeft") + g("eyeLookInRight")) / 2;
  const up = (g("eyeLookUpLeft") + g("eyeLookUpRight")) / 2;
  const down = (g("eyeLookDownLeft") + g("eyeLookDownRight")) / 2;
  return { x: right - left, y: up - down };
}

/** Normalised bounding box of a landmark list ({x, y} in 0..1). */
export function faceBox(landmarks = []) {
  if (!landmarks.length) return null;
  let minX = 1, minY = 1, maxX = 0, maxY = 0;
  for (const p of landmarks) {
    if (p.x < minX) minX = p.x;
    if (p.y < minY) minY = p.y;
    if (p.x > maxX) maxX = p.x;
    if (p.y > maxY) maxY = p.y;
  }
  return { x: minX, y: minY, w: maxX - minX, h: maxY - minY,
           cx: (minX + maxX) / 2, cy: (minY + maxY) / 2 };
}

const median = (values) => {
  const s = [...values].sort((a, b) => a - b);
  if (!s.length) return 0;
  const mid = s.length >> 1;
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
};

/**
 * Neutral baseline from calibration samples ({yaw, pitch, roll, gazeX, gazeY}).
 * Medians, so a blink or a twitch during the 3 s window doesn't skew it.
 */
export function computeBaseline(samples, minSamples = 1) {
  const usable = samples.filter((s) => s && Number.isFinite(s.yaw));
  if (usable.length < minSamples) return null;
  const pick = (k) => median(usable.map((s) => s[k] ?? 0));
  return { yaw: pick("yaw"), pitch: pick("pitch"), roll: pick("roll"),
           gazeX: pick("gazeX"), gazeY: pick("gazeY"), samples: usable.length };
}

/** Rolling window of jaw-open values; "talking" means sustained oscillation, not one big gap. */
export class TalkDetector {
  constructor({ windowMs = 1500, minStd = 0.06, minCrossings = 3 } = {}) {
    Object.assign(this, { windowMs, minStd, minCrossings });
    this.samples = [];
  }

  push(t, jawOpen) {
    this.samples.push({ t, v: jawOpen });
    while (this.samples.length && t - this.samples[0].t > this.windowMs) this.samples.shift();
  }

  reset() {
    this.samples = [];
  }

  stats() {
    const n = this.samples.length;
    if (n < 4) return { std: 0, crossings: 0, ready: false };
    const values = this.samples.map((s) => s.v);
    const mean = values.reduce((a, b) => a + b, 0) / n;
    const std = Math.sqrt(values.reduce((a, b) => a + (b - mean) ** 2, 0) / n);
    // Count crossings of the mean with a little hysteresis so sensor noise doesn't count.
    const band = std * 0.5;
    let crossings = 0;
    let side = 0;
    for (const v of values) {
      const s = v > mean + band ? 1 : v < mean - band ? -1 : 0;
      if (s !== 0 && side !== 0 && s !== side) crossings += 1;
      if (s !== 0) side = s;
    }
    const span = this.samples[n - 1].t - this.samples[0].t;
    return { std, crossings, ready: span >= this.windowMs * 0.8 };
  }

  isTalking() {
    const { std, crossings, ready } = this.stats();
    return ready && std >= this.minStd && crossings >= this.minCrossings;
  }
}

/**
 * Face-derived rule conditions. `m` is the latest face measurement, `base` the calibration
 * baseline. Pose/gaze rules only apply while exactly one face is visible.
 */
export function faceConditions(m, base, det, talking = false) {
  const faces = m?.faces ?? 0;
  const one = faces >= 1 && m.pose && base;
  const dYaw = one ? m.pose.yaw - base.yaw : 0;
  const dPitch = one ? m.pose.pitch - base.pitch : 0;
  const dGazeX = one ? m.gaze.x - base.gazeX : 0;
  const dGazeY = one ? m.gaze.y - base.gazeY : 0;
  const meta = one ? { yaw: round1(dYaw), pitch: round1(dPitch),
                       gaze_x: round2(dGazeX), gaze_y: round2(dGazeY) } : undefined;
  return {
    no_face: faces === 0,
    multiple_faces: faces >= 2,
    head_turned: { active: Boolean(one) && Math.abs(dYaw) > det.head_yaw_deg, meta },
    head_down: { active: Boolean(one) && dPitch > det.head_pitch_down_deg, meta },
    gaze_away: {
      active: Boolean(one) && (Math.abs(dGazeX) > det.gaze_away_threshold
        || -dGazeY > det.gaze_away_threshold),
      meta,
    },
    talking: Boolean(one) && talking,
  };
}

/** Object-detector conditions from a YOLO summary ({ persons, phones }). */
export function objectConditions(summary) {
  return {
    multiple_people: { active: summary.persons >= 2, meta: { persons: summary.persons } },
    phone_detected: { active: summary.phones >= 1, meta: { score: round2(summary.maxPhoneScore) } },
  };
}

/** Counts hits in a row: push(hit) is true from the `needed`-th one on, until a miss. */
export class InARow {
  constructor(needed) {
    this.needed = needed;
    this.count = 0;
  }

  push(hit) {
    this.count = hit ? this.count + 1 : 0;
    return this.count >= this.needed;
  }
}

/**
 * Speech-like audio: loud relative to the room's noise floor AND energy concentrated in the
 * voice band. `spectrum` is linear power per FFT bin, `binHz` the bin width.
 */
export function voiceBandRatio(spectrum, binHz, [lo, hi], [totalLo, totalHi] = [80, 8000]) {
  let band = 0;
  let total = 0;
  for (let i = 0; i < spectrum.length; i += 1) {
    const f = i * binHz;
    if (f < totalLo || f > totalHi) continue;
    total += spectrum[i];
    if (f >= lo && f <= hi) band += spectrum[i];
  }
  return total > 0 ? band / total : 0;
}

export function rms(samples) {
  let sum = 0;
  for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
  return samples.length ? Math.sqrt(sum / samples.length) : 0;
}

export function isSpeechLike({ level, voiceRatio }, floor, det) {
  return level > Math.max(floor, 1e-4) * det.audio_rms_over_floor
    && voiceRatio >= det.audio_voice_ratio;
}

/** Is the face centred and big enough for the system-check guide? */
export function faceFraming(box, tolerance = 0.18) {
  if (!box) return { ok: false, reason: "no_face" };
  if (box.w < 0.15) return { ok: false, reason: "too_far" };
  if (box.w > 0.75) return { ok: false, reason: "too_close" };
  if (Math.abs(box.cx - 0.5) > tolerance || Math.abs(box.cy - 0.5) > tolerance + 0.05) {
    return { ok: false, reason: "off_center" };
  }
  return { ok: true, reason: "ok" };
}

/** Mean luma (0..255) of RGBA pixel data, sampling every `step`-th pixel. */
export function meanLuma(rgba, step = 4) {
  let sum = 0;
  let n = 0;
  for (let i = 0; i < rgba.length; i += 4 * step) {
    sum += 0.2126 * rgba[i] + 0.7152 * rgba[i + 1] + 0.0722 * rgba[i + 2];
    n += 1;
  }
  return n ? sum / n : 0;
}

function round1(v) {
  return Math.round(v * 10) / 10;
}

function round2(v) {
  return Math.round((v ?? 0) * 100) / 100;
}
