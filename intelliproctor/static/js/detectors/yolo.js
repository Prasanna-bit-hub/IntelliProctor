// Main-thread wrapper around the YOLO Web Worker.
import { YOLO_MODEL_URL } from "../lib/config.js";

export function createObjectDetector(det, { onProgress = () => {}, preferWebGPU = true } = {}) {
  const worker = new Worker(new URL("./yolo-worker.js", import.meta.url), { type: "module" });
  const pending = new Map();
  let nextId = 1;
  let ready;

  const loaded = new Promise((resolve, reject) => {
    ready = { resolve, reject };
  });

  worker.onmessage = ({ data }) => {
    if (data.type === "progress") onProgress(data.value);
    else if (data.type === "ready") ready.resolve(data.backend);
    else if (data.type === "result" || data.type === "error") {
      const waiter = pending.get(data.id);
      if (data.type === "error" && !waiter) ready.reject(new Error(data.message));
      if (!waiter) return;
      pending.delete(data.id);
      if (data.type === "error") waiter.reject(new Error(data.message));
      else waiter.resolve(data);
    }
  };
  worker.onerror = (event) => {
    ready.reject(new Error(event.message || "Object detector failed to start"));
  };
  worker.postMessage({ type: "init", modelUrl: YOLO_MODEL_URL, det, preferWebGPU });

  return {
    /** Resolves to the backend in use ("webgpu" or "wasm") once the model is ready. */
    loaded,
    /** Detect people/phones in the current frame of a <video>, <img> or <canvas>. */
    async detect(source) {
      const bitmap = await createImageBitmap(source);
      const id = nextId++;
      return new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject });
        worker.postMessage({ type: "detect", id, bitmap }, [bitmap]);
      });
    },
    close() {
      worker.terminate();
      for (const waiter of pending.values()) waiter.reject(new Error("detector closed"));
      pending.clear();
    },
  };
}
