// Main-thread wrapper around the vision worker (YOLO for people and phones, SFace for faces).
import { FACE_ID_MODEL_URL, YOLO_MODEL_URL } from "../lib/config.js";

/**
 * Start the worker. `yolo` and `faceId` choose the models it loads. Resolves `loaded` to the
 * backend in use ("webgpu" or "wasm") once they're ready.
 */
export function createVisionWorker(det, { yolo = true, faceId = false, onProgress = () => {},
                                          preferWebGPU = true } = {}) {
  const worker = new Worker(new URL("./vision-worker.js", import.meta.url), { type: "module" });
  const pending = new Map();
  let nextId = 1;
  let ready;

  const loaded = new Promise((resolve, reject) => {
    ready = { resolve, reject };
  });

  worker.onmessage = ({ data }) => {
    if (data.type === "progress") onProgress(data.value);
    else if (data.type === "ready") ready.resolve(data.backend);
    else if (["result", "embedding", "error"].includes(data.type)) {
      const waiter = pending.get(data.id);
      if (data.type === "error" && !waiter) ready.reject(new Error(data.message));
      if (!waiter) return;
      pending.delete(data.id);
      if (data.type === "error") waiter.reject(new Error(data.message));
      else waiter.resolve(data);
    }
  };
  worker.onerror = (event) => {
    ready.reject(new Error(event.message || "The detection worker failed to start"));
  };
  worker.postMessage({ type: "init", det, preferWebGPU, yoloUrl: yolo ? YOLO_MODEL_URL : null,
                       faceIdUrl: faceId ? FACE_ID_MODEL_URL : null });

  const send = (message, transfer) => {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject });
      worker.postMessage({ ...message, id }, transfer);
    });
  };

  return {
    loaded,
    /** Detect people/phones in the current frame of a <video>, <img> or <canvas>. */
    async detect(source) {
      const bitmap = await createImageBitmap(source);
      return send({ type: "detect", bitmap }, [bitmap]);
    },
    /**
     * The face embedding (Float32Array of 128) of an ImageBitmap, given its five alignment
     * points in pixels (see alignmentPoints). The bitmap is handed to the worker.
     */
    async embed(bitmap, points) {
      const reply = await send({ type: "embed", bitmap, points }, [bitmap]);
      return reply.vector;
    },
    close() {
      worker.terminate();
      for (const waiter of pending.values()) waiter.reject(new Error("detector closed"));
      pending.clear();
    },
  };
}

/** People and phones only (the dev detectors page). */
export function createObjectDetector(det, options = {}) {
  return createVisionWorker(det, { ...options, yolo: true, faceId: false });
}
