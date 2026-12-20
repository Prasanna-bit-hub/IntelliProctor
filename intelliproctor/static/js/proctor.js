// Proctor: wires the detectors to the rule engine and the uploader.
//
//   const proctor = new Proctor({ rules, video, stream, api, onToast, onClearToast, onClosed });
//   await proctor.load(onProgress);          // models (system check)
//   await proctor.calibrate();               // 3 s neutral baseline
//   proctor.start();  ...  await proctor.stop();
import { createAudioMonitor } from "./detectors/audio.js";
import { createBrowserWatcher } from "./detectors/browser-events.js";
import { createFaceDetector } from "./detectors/face.js";
import { createObjectDetector } from "./detectors/yolo.js";
import { RuleEngine } from "./engine/rules-engine.js";
import {
  TalkDetector,
  computeBaseline,
  faceConditions,
  meanLuma,
  objectConditions,
} from "./engine/signals.js";
import { clock, sleep } from "./lib/net.js";
import { Uploader, captureSnapshot } from "./uploader.js";

const HEARTBEAT_MS = 15000;
// Shown when the candidate comes back, not while they're away.
const TOAST_ON_END = new Set(["tab_hidden"]);

export const isMobile = () =>
  Boolean(navigator.userAgentData?.mobile) || window.matchMedia("(pointer: coarse)").matches;

export class Proctor {
  constructor({ rules, video, stream, api = null, onToast = () => {}, onClearToast = () => {},
                onClosed = () => {}, onTick = () => {}, onServerState = () => {} }) {
    Object.assign(this, { rules, video, stream, api, onToast, onClearToast, onClosed, onTick,
                          onServerState });
    this.det = rules.detection;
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

  /** Load all models. onProgress(part, fraction) with part in face | objects. */
  async load(onProgress = () => {}) {
    this.face?.close();
    this.objects?.close();
    const objects = createObjectDetector(this.det, { onProgress: (f) => onProgress("objects", f) });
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

  start() {
    if (this.running) return;
    if (!this.baseline) throw new Error("calibrate() before start()");
    this.running = true;
    this.uploader = this.api ? new Uploader(this.api, { onClosed: (s) => this.#closed(s),
                                                         onError: (e) => console.warn(e),
                                                         onReply: (state) => this.#serverState(state) }) : null;
    this.engine = new RuleEngine(this.rules, { onEvent: (e) => this.#onEvent(e) });
    this.watcher = createBrowserWatcher(this.det, {
      onState: (type, active, meta) => this.engine.update(clock(), { [type]: { active, meta } }),
      onInstant: (type, meta) => this.engine.trigger(type, clock(), meta),
    });
    this.watcher.arm({ inFullscreen: Boolean(document.fullscreenElement) });

    this.#loop(() => this.#faceTick(), this.det.face_interval_ms);
    this.#loop(() => this.#objectTick(),
               isMobile() ? this.det.yolo_interval_mobile_ms : this.det.yolo_interval_ms);
    if (this.api) this.#loop(() => this.#heartbeat(), HEARTBEAT_MS);
    this._onExit = () => this.uploader?.flushOnExit(clock());
    window.addEventListener("pagehide", this._onExit);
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
        console.warn("detector tick failed", err);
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
    this.watcher.poll();
    this.onTick({ face: m, audio: this.last.audio, objects: this.last.objects,
                  active: this.engine.active() });
  }

  async #objectTick() {
    if (this.video.readyState < 2) return;
    const r = await this.objects.detect(this.video);
    if (r.skipped || !this.running) return;
    this.last.objects = r;
    this.engine.update(clock(), objectConditions(r));
  }

  async #heartbeat() {
    this.uploader?.refreshOpen(clock());
    try {
      this.#serverState(await this.api.heartbeat());
    } catch {
      /* offline: the uploader retries events; heartbeats just resume */
    }
  }

  /** The server decides warnings and the auto-end; the page only shows them. */
  #serverState(state) {
    if (!this.running || !state) return;
    if (state.status !== "live") this.#closed(state.status);
    else this.onServerState(state);
  }

  // ------------------------------------------------------------------ events

  #onEvent(e) {
    const rule = this.rules.rules[e.type];
    if (this.uploader) {
      this.uploader.event({ id: e.id, type: e.type, startedAt: e.startedAt,
                            durationMs: e.durationMs, ongoing: e.kind === "start", meta: e.meta });
      if (e.kind !== "end" && rule.snapshot) {
        this.uploader.snapshot(e.id, captureSnapshot(this.video));
      }
    }
    if (e.kind === "start" && !TOAST_ON_END.has(e.type)) this.onToast(e.type, rule.toast, e);
    if (e.kind === "end" && TOAST_ON_END.has(e.type)) this.onToast(e.type, rule.toast, e, 6000);
    if (e.kind === "instant") this.onToast(e.type, rule.toast, e, 4000);
    if (e.kind === "end" && !TOAST_ON_END.has(e.type)) this.onClearToast(e.type);
  }

  async #closed(status) {
    await this.stop();
    this.onClosed(status);
  }
}
