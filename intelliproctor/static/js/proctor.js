// Proctor: wires the detectors to the rule engine and the uploader.
//
//   const proctor = new Proctor({ rules, video, stream, api, onToast, onClearToast, onClosed });
//   await proctor.load(onProgress);          // models (system check)
//   await proctor.calibrate();               // 3 s neutral baseline
//   proctor.start({ identity });  ...  await proctor.stop();
import { createAudioMonitor } from "./detectors/audio.js";
import { createBrowserWatcher } from "./detectors/browser-events.js";
import { createFaceDetector } from "./detectors/face.js";
import { createVisionWorker } from "./detectors/vision.js";
import { IdentitySchedule, alignmentPoints, goodForIdentity } from "./engine/face-id.js";
import { alignmentPointsYunet } from "./engine/id-card.js";
import { RELOADED } from "./engine/leave-watch.js";
import { LookWatch, lookDirection } from "./engine/look-watch.js";
import { RuleEngine } from "./engine/rules-engine.js";
import {
  InARow,
  TalkDetector,
  computeBaseline,
  faceConditions,
  meanLuma,
  objectConditions,
} from "./engine/signals.js";
import { clock, sleep } from "./lib/net.js";
import { Uploader, captureSnapshot, copyFrame, frameJpeg, lockReport } from "./uploader.js";

// Events after which the face is compared with the check-in reference again.
const RECORD_ATTEMPTS = 6;
const IDENTITY_AFTER = { no_face: "face_back", multiple_faces: "people", multiple_people: "people" };

/** A JPEG of an ImageBitmap, at most `maxWidth` wide, optionally cropped to `box` (pixels). */
export function bitmapJpeg(bitmap, { maxWidth = 640, quality = 0.8, box = null } = {}) {
  const [sx, sy, sw, sh] = box ?? [0, 0, bitmap.width, bitmap.height];
  const scale = Math.min(1, maxWidth / sw);
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(sw * scale);
  canvas.height = Math.round(sh * scale);
  canvas.getContext("2d").drawImage(bitmap, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
}

/** Embedding values to send: five decimals is far finer than the model's own precision. */
export const roundVector = (vector) => Array.from(vector, (x) => Math.round(x * 1e5) / 1e5);

export const isMobile = () =>
  Boolean(navigator.userAgentData?.mobile) || window.matchMedia("(pointer: coarse)").matches;

export class Proctor {
  constructor({ rules, video, stream, api = null, onToast = () => {}, onClearToast = () => {},
                onClosed = () => {}, onLocked = () => {}, onRecorded = () => {}, onTick = () => {},
                onServerState = () => {} }) {
    this.recordsOnly = false; // the drive's lock mode is flag_only: leaving doesn't stop the exam
    Object.assign(this, { rules, video, stream, api, onToast, onClearToast, onClosed, onLocked, onRecorded,
                          onTick, onServerState });
    this.det = rules.detection;
    this.identity = rules.identity;
    this.identitySchedule = null;
    this.identityBusy = false;
    this.face = null;
    this.objects = null;
    this.audio = null;
    this.baseline = null;
    this.engine = null;
    this.running = false;
    this.timers = [];
    this.talk = new TalkDetector({ windowMs: this.det.talk_window_ms, minStd: this.det.talk_jaw_std,
                                   minCrossings: this.det.talk_min_crossings });
    this.last = { face: null, objects: null, audio: null, faceMs: 0 };
  }

  /** Load all models. onProgress(part, fraction) with part in face | objects. The vision
   * worker ("objects") runs YOLO, the identity check's face model and the ID check's face
   * finder (YuNet, 233 KB). */
  async load(onProgress = () => {}) {
    this.face?.close();
    this.objects?.close();
    const objects = createVisionWorker(this.det, { yolo: true, faceId: true, faceDet: true,
                                                   onProgress: (f) => onProgress("objects", f) });
    const [face, backend] = await Promise.all([
      createFaceDetector({ onProgress: (f) => onProgress("face", f) }),
      objects.loaded,
    ]);
    this.face = face;
    this.objects = objects;
    this.backends = { face: face.delegate, objects: backend };
    this.startAudio();
    return this.backends;
  }

  /** Start microphone analysis once a stream with an audio track is attached. */
  startAudio() {
    if (!this.audio && this.stream?.getAudioTracks().length) {
      this.audio = createAudioMonitor(this.stream, this.det);
    }
    return this.audio;
  }

  /** One face measurement of the current frame (used by the system check too). */
  measureFace() {
    if (!this.face || this.video.readyState < 2) return null;
    const t0 = performance.now();
    const m = this.face.detect(this.video, t0);
    this.last.faceMs = performance.now() - t0;
    this.last.face = m;
    return m;
  }

  /** Average brightness of the frame, 0..255. */
  brightness() {
    if (this.video.readyState < 2) return null;
    const canvas = (this._lumaCanvas ??= document.createElement("canvas"));
    canvas.width = 64;
    canvas.height = 48;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(this.video, 0, 0, 64, 48);
    return meanLuma(ctx.getImageData(0, 0, 64, 48).data, 1);
  }

  /** Capture the neutral pose/gaze for `ms` and keep it as the baseline. */
  async calibrate(ms = this.rules.calibration.duration_ms, onSample = () => {}) {
    const samples = [];
    const { min_samples: needed, max_duration_ms: longest = ms } = this.rules.calibration;
    const begin = performance.now();
    const elapsed = () => performance.now() - begin;
    // Slow machines measure fewer frames per second, so allow extra time to reach the minimum.
    while (elapsed() < ms || (samples.length < needed && elapsed() < longest)) {
      const m = this.measureFace();
      if (m?.faces === 1 && m.pose) {
        samples.push({ yaw: m.pose.yaw, pitch: m.pose.pitch, roll: m.pose.roll,
                       gazeX: m.gaze.x, gazeY: m.gaze.y });
      }
      onSample(Math.min(elapsed() / ms, samples.length / needed, 1), m);
      await sleep(this.det.face_interval_ms);
    }
    this.baseline = computeBaseline(samples, needed);
    return this.baseline;
  }

  /**
   * The current frame and its face, for the identity check: { bitmap, m }, or null unless
   * exactly one face is in view. The face is measured on that very frame.
   */
  async grabFace() {
    if (!this.face || this.video.readyState < 2) return null;
    const bitmap = await createImageBitmap(this.video);
    const m = this.face.detect(bitmap, performance.now());
    if (m.faces !== 1 || !m.landmarks || !m.box) {
      bitmap.close();
      return null;
    }
    return { bitmap, m };
  }

  /** Faces YuNet finds in a bitmap, for the ID check. The bitmap goes to the worker. */
  async findFaces(bitmap, scoreThreshold) {
    return this.objects.faces(bitmap, scoreThreshold);
  }

  /** The embedding of a face YuNet found (its five points). The bitmap goes to the worker. */
  async embedFace(bitmap, face) {
    return this.objects.embed(bitmap, alignmentPointsYunet(face));
  }

  /** The face embedding of a grabbed frame (128 numbers). The bitmap goes to the worker. */
  async embed({ bitmap, m }) {
    return this.objects.embed(bitmap, alignmentPoints(m.landmarks, bitmap.width, bitmap.height));
  }

  /**
   * Start proctoring. `identity`: null when this session has no check-in reference, or
   * { trigger } to compare faces during the exam, first right away when trigger is set
   * ("resume" after an emergency resume or an unlock, "rejoin" after a reload). `view`: the
   * page's size when it passed the check before the start.
   */
  start({ identity = null, view } = {}) {
    if (this.running) return;
    if (!this.baseline) throw new Error("calibrate() before start()");
    this.running = true;
    this.identitySchedule = identity && this.api
      ? new IdentitySchedule(this.identity, clock(), identity.trigger ?? null) : null;
    this.uploader = this.api ? new Uploader(this.api, { onClosed: (s) => this.#closed(s),
                                                         onError: (e) => console.warn(e),
                                                         onReply: (state) => this.#serverState(state) }) : null;
    this.engine = new RuleEngine(this.rules, { onEvent: (e) => this.#onEvent(e) });
    this.looks = new LookWatch(this.rules.looks, this.det.event_end_grace_ms);
    this.phone = new InARow(this.rules.lock.phone_frames);
    this.watcher = createBrowserWatcher(this.rules, {
      locks: () => !this.recordsOnly,
      onLeave: (reason, details) => this.#left(reason, details),
      onState: (type, active, meta) => this.engine.update(clock(), { [type]: { active, meta } }),
      onInstant: (type, meta) => this.engine.trigger(type, clock(), meta),
    });

    this.#loop(() => this.#faceTick(), this.det.face_interval_ms);
    this.#loop(() => this.#objectTick(),
               isMobile() ? this.det.yolo_interval_mobile_ms : this.det.yolo_interval_ms);
    if (this.api) this.#loop(() => this.#heartbeat(), this.rules.heartbeat.interval_ms);
    this._onExit = () => {
      this.uploader?.flushOnExit(clock());
      this.watcher.gone(RELOADED);
    };
    window.addEventListener("pagehide", this._onExit);
    this.watcher.arm(view); // last: it locks at once if they've already left
  }

  async stop() {
    if (!this.running) return;
    this.running = false;
    for (const t of this.timers) clearTimeout(t.id);
    this.timers = [];
    this.watcher?.destroy();
    this.engine?.flush(clock());
    window.removeEventListener("pagehide", this._onExit);
    if (this.uploader) await this.uploader.drain();
  }

  /** Switch detection to another <video> showing the same stream (each step has its own). */
  async attachVideo(video) {
    video.srcObject = this.stream;
    await video.play().catch(() => {});
    for (let i = 0; i < 40 && video.readyState < 2; i += 1) await sleep(50);
    this.video = video;
  }

  close() {
    this.running = false;
    this.face?.close();
    this.objects?.close();
    this.audio?.close();
  }

  // ------------------------------------------------------------------ loops

  #loop(fn, everyMs) {
    const timer = { id: 0 };
    const tick = async () => {
      if (!this.running) return;
      const t0 = performance.now();
      try {
        await fn();
      } catch (err) {
        // A tick still running when monitoring stops fails with "detector closed": expected.
        if (this.running) console.warn("detector tick failed", err);
      }
      // Never queue up work: wait the interval *after* a slow tick finishes.
      timer.id = setTimeout(tick, Math.max(everyMs - (performance.now() - t0), 16));
    };
    timer.id = setTimeout(tick, 0);
    this.timers.push(timer);
  }

  #faceTick() {
    const now = clock();
    const m = this.measureFace();
    if (!m) return;
    if (m.faces >= 1) this.talk.push(now, m.jawOpen);
    else this.talk.reset();
    const conditions = faceConditions(m, this.baseline, this.det, this.talk.isTalking());
    if (this.audio) {
      const a = this.audio.check();
      this.last.audio = a;
      conditions.speech_audio = a.speech;
    }
    this.engine.update(now, conditions);
    const repeated = this.looks.push(now, lookDirection(conditions, this.rules.looks.gaze_deg));
    if (repeated) this.engine.trigger("repeated_looks", now, repeated);
    this.watcher.poll();
    if (!this.running) return; // that locked it
    if (this.identitySchedule && !this.identityBusy) this.#identityTick(now, m);
    this.onTick({ face: m, audio: this.last.audio, objects: this.last.objects,
                  active: this.engine.active() });
  }

  async #objectTick() {
    if (this.video.readyState < 2) return;
    const looking = this.objects.detect(this.video);
    // The frame that settles it is the evidence, so copy it now if the one before had a phone.
    const frame = this.phone.count > 0 ? copyFrame(this.video) : null;
    const r = await looking;
    if (r.skipped || !this.running) return;
    this.last.objects = r;
    this.engine.update(clock(), objectConditions(r));
    const score = r.maxPhoneScore ?? 0;
    // Once for each time a phone is held up, where the exam goes on.
    if (this.phone.push(score >= this.rules.lock.phone_score) && this.phone.count === this.phone.needed) {
      this.#left("phone_confirmed",
                 { meta: { score: Math.round(score * 100) / 100, frames: this.phone.count } }, frame);
    }
  }

  async #heartbeat() {
    this.uploader?.refreshOpen(clock());
    try {
      this.#serverState(await this.api.heartbeat());
    } catch {
      /* offline: the uploader retries events; heartbeats just resume */
    }
  }

  /**
   * Compare the face with the check-in reference when one is due. The browser only measures:
   * the server holds the threshold and decides, and asks for the frame when it raises
   * "Identity mismatch".
   */
  async #identityTick(now, m) {
    const trigger = this.identitySchedule.decide(now, { good: goodForIdentity(m, this.identity),
                                                        oneFace: m.faces === 1 });
    if (!trigger) return;
    this.identityBusy = true;
    try {
      const grabbed = await this.grabFace();
      if (!grabbed) {
        this.identitySchedule?.request(trigger, now); // the face moved off in between
        return;
      }
      const snapshot = await bitmapJpeg(grabbed.bitmap);
      const { m: frame } = grabbed;
      const embedding = roundVector(await this.embed(grabbed));
      if (!this.running) return;
      const reply = await this.api.identityCheck({
        embedding, trigger, yaw: frame.pose?.yaw ?? 0, faceWidth: frame.box.w,
      });
      if (reply.snapshot_for && snapshot) {
        await this.api.uploadSnapshot(reply.snapshot_for, snapshot).catch(() => {});
      }
      this.#serverState(reply.proctoring);
    } catch (err) {
      if (err.code === "session_closed") this.#closed(err.body?.status || "completed");
      else if (err.code === "exam_locked") this.#lockedElsewhere();
      else if (err.code === "not_enrolled") this.identitySchedule = null; // an older session
      else console.warn("identity check failed", err);
    } finally {
      this.identityBusy = false;
    }
  }

  /** The server decides warnings and the auto-end; the page only shows them. */
  #serverState(state) {
    if (!this.running || !state) return;
    if (state.lock_mode) this.recordsOnly = state.lock_mode === "flag_only";
    if (state.status !== "live") this.#closed(state.status);
    else if (state.locked) this.#lockedElsewhere();
    else this.onServerState(state);
  }

  /** The exam has to lock: stop, and hand over what the server and reviewers need. `frame`: the
   *  camera frame that shows why, when it isn't the one on screen now. */
  #left(reason, details, frame = null) {
    if (!this.running) return;
    const report = lockReport(reason, clock(), details);
    const photo = reason === RELOADED ? null : frame ? frameJpeg(frame) : captureSnapshot(this.video);
    if (this.recordsOnly) {
      this.#record(report, photo).catch((err) => console.warn("not recorded", err));
      return;
    }
    this.stop();
    this.onLocked(report, photo);
  }

  /** This drive doesn't lock: tell the server, with the photo, while the exam goes on. */
  async #record(report, photo) {
    this.onRecorded(report);
    for (let attempt = 1; ; attempt += 1) {
      try {
        const view = await this.api.lock(report);
        if (view.locked) { // the drive locks since a moment ago
          this.#lockedElsewhere();
          return;
        }
        break;
      } catch (err) {
        if (!err.retryable || attempt === RECORD_ATTEMPTS) throw err;
        await sleep(Math.min(8000, 500 * 2 ** (attempt - 1)));
      }
    }
    this.onRecorded(null, report);
    const blob = await photo;
    if (blob) await this.api.uploadSnapshot(report.id, blob);
  }

  /** The server says it's locked, and it wasn't this page that asked. */
  #lockedElsewhere() {
    if (!this.running) return;
    this.stop();
    this.onLocked(null, null);
  }

  // ------------------------------------------------------------------ events

  #onEvent(e) {
    const rule = this.rules.rules[e.type];
    if (e.kind === "end" && IDENTITY_AFTER[e.type]) {
      this.identitySchedule?.request(IDENTITY_AFTER[e.type], clock());
    }
    if (this.uploader) {
      this.uploader.event({ id: e.id, type: e.type, startedAt: e.startedAt,
                            durationMs: e.durationMs, ongoing: e.kind === "start", meta: e.meta });
      if (e.kind !== "end" && rule.snapshot) {
        this.uploader.snapshot(e.id, captureSnapshot(this.video));
      }
    }
    if (e.kind === "start" && rule.toast) this.onToast(e.type, rule.toast, e);
    if (e.kind === "instant" && rule.toast) this.onToast(e.type, rule.toast, e, 4000);
    if (e.kind === "end") this.onClearToast(e.type);
  }

  async #closed(status) {
    await this.stop();
    this.onClosed(status);
  }
}
