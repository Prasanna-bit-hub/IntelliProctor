// Ordered, retrying delivery of events and snapshots to the server.
//
// Events go out in the order they happened. A snapshot is sent only after its event has been
// created on the server. Network failures, 429 and 5xx are retried with backoff; other errors
// are dropped (logged), except "session closed", which stops the exam.
import { sleep, uuid } from "./lib/net.js";

const MAX_ATTEMPTS = 6;

export class Uploader {
  constructor(api, { onClosed = () => {}, onError = () => {}, onReply = () => {} } = {}) {
    this.api = api;
    this.onClosed = onClosed;
    this.onError = onError;
    this.onReply = onReply; // the server's warning state, sent back with every event
    this.queue = [];
    this.running = false;
    this.closed = false;
    this.open = new Map(); // id -> latest event body, for keepalive flush on page exit
    this.created = new Set();
  }

  event(ev) {
    if (ev.ongoing) this.open.set(ev.id, ev);
    else this.open.delete(ev.id);
    this.#push({ kind: "event", ev });
  }

  snapshot(eventId, blobPromise) {
    this.#push({ kind: "snapshot", eventId, blobPromise });
  }

  /** Re-send what's still going on with its length so far, so the server's score keeps up. */
  refreshOpen(now) {
    for (const ev of this.open.values()) {
      if (this.queue.some((job) => job.kind === "event" && job.ev.id === ev.id)) continue; // already on its way
      this.#push({ kind: "event", ev: { ...ev, durationMs: now - ev.startedAt } });
    }
  }

  /** Resolve once everything queued so far has been delivered (or given up on). */
  async drain(timeoutMs = 10000) {
    const end = performance.now() + timeoutMs;
    while ((this.queue.length || this.running) && performance.now() < end) await sleep(100);
    return this.queue.length === 0;
  }

  /** Best-effort delivery of open events when the page is closing. */
  flushOnExit(now) {
    for (const ev of this.open.values()) {
      this.api.upsertEvent({ ...ev, durationMs: now - ev.startedAt }, { keepalive: true })
        .catch(() => {});
    }
  }

  #push(job) {
    if (this.closed) return;
    this.queue.push(job);
    if (!this.running) this.#run();
  }

  async #run() {
    this.running = true;
    while (this.queue.length && !this.closed) {
      const job = this.queue[0];
      await this.#deliver(job);
      this.queue.shift();
    }
    this.running = false;
  }

  async #deliver(job) {
    for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
      try {
        if (job.kind === "event") {
          const reply = await this.api.upsertEvent(job.ev);
          this.created.add(job.ev.id);
          if (reply?.proctoring) this.onReply(reply.proctoring);
        } else {
          if (!this.created.has(job.eventId)) return; // event never reached the server
          const blob = await job.blobPromise;
          if (blob) await this.api.uploadSnapshot(job.eventId, blob);
        }
        return;
      } catch (err) {
        if (err.code === "session_closed") {
          this.closed = true;
          this.queue = [];
          this.onClosed(err.body?.status || "completed");
          return;
        }
        if (err.code === "snapshot_exists") return;
        if (!err.retryable || attempt === MAX_ATTEMPTS) {
          this.onError(err, job);
          return;
        }
        await sleep(Math.min(8000, 500 * 2 ** (attempt - 1)));
      }
    }
  }
}

/** What the server is told when the candidate leaves the exam (CandidateApi.lock). `views` is
 *  { before, after }: the page's size at the start and at that moment. */
export const lockReport = (reason, startedAt, views = {}) => ({ id: uuid(), reason, startedAt, ...views });

/** Grab the current camera frame as a JPEG (the raw frame: no overlay, not mirrored). */
export function captureSnapshot(video, { maxWidth = 640, quality = 0.78 } = {}) {
  const w = video.videoWidth;
  const h = video.videoHeight;
  if (!w || !h) return Promise.resolve(null);
  const scale = Math.min(1, maxWidth / w);
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
}
