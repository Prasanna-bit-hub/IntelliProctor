// Web Worker: runs YOLOv8n (ONNX) with onnxruntime-web, off the main thread.
//
// Messages in:  { type: "init", modelUrl, det, preferWebGPU }
//               { type: "detect", id, bitmap }            (ImageBitmap, transferred)
// Messages out: { type: "progress", value } | { type: "ready", backend }
//               { type: "result", id, persons, phones, maxPersonScore, maxPhoneScore, ms }
//               { type: "error", id?, message }
import {
  ORT_BASE, ORT_WASM, ORT_WASM_BUNDLE_URL, ORT_WEBGPU_BUNDLE_URL, ORT_WEBGPU_WASM,
} from "../lib/config.js";
import { fetchWithProgress, prefetch } from "../lib/net.js";
import { letterbox, postprocess, toChwFloat } from "./yolo-post.js";

let ort;
let session;
let det;
let size = 320;
let canvas;
let ctx;

async function hasWebGPU() {
  try {
    return Boolean(self.navigator?.gpu && (await self.navigator.gpu.requestAdapter()));
  } catch {
    return false;
  }
}

async function init({ modelUrl, det: detection, preferWebGPU = true }) {
  det = detection;
  size = det.yolo_input_size || 320;
  const webgpu = preferWebGPU && (await hasWebGPU());
  // Progress covers the model and the runtime binary; the runtime then loads it from HTTP cache.
  const parts = { model: 0, runtime: 0 };
  const report = (part) => (value) => {
    parts[part] = value;
    postMessage({ type: "progress", value: 0.5 * parts.model + 0.5 * parts.runtime });
  };
  const [model] = await Promise.all([
    fetchWithProgress(modelUrl, report("model")),
    prefetch(webgpu ? ORT_WEBGPU_WASM : ORT_WASM, report("runtime")).catch(() => {}),
  ]);

  const attempts = webgpu
    ? [[ORT_WEBGPU_BUNDLE_URL, ["webgpu", "wasm"], "webgpu"], [ORT_WASM_BUNDLE_URL, ["wasm"], "wasm"]]
    : [[ORT_WASM_BUNDLE_URL, ["wasm"], "wasm"]];

  let lastError;
  for (const [url, providers, backend] of attempts) {
    try {
      ort = await import(/* webpackIgnore: true */ url);
      ort.env.wasm.wasmPaths = ORT_BASE;
      ort.env.wasm.numThreads = 1; // no cross-origin isolation -> no SharedArrayBuffer threads
      session = await ort.InferenceSession.create(model, {
        executionProviders: providers,
        graphOptimizationLevel: "all",
      });
      canvas = new OffscreenCanvas(size, size);
      ctx = canvas.getContext("2d", { willReadFrequently: true });
      await detect(null); // warm-up run so the first real frame isn't slow
      postMessage({ type: "ready", backend });
      return;
    } catch (err) {
      lastError = err;
      session = undefined;
    }
  }
  throw lastError ?? new Error("No ONNX Runtime backend could load the model");
}

async function detect(bitmap) {
  const t0 = performance.now();
  ctx.fillStyle = "rgb(114,114,114)";
  ctx.fillRect(0, 0, size, size);
  if (bitmap) {
    const lb = letterbox(bitmap.width, bitmap.height, size);
    ctx.drawImage(bitmap, lb.padX, lb.padY, lb.w, lb.h);
    bitmap.close();
  }
  const pixels = ctx.getImageData(0, 0, size, size).data;
  const input = new ort.Tensor("float32", toChwFloat(pixels, size), [1, 3, size, size]);
  const outputs = await session.run({ [session.inputNames[0]]: input });
  const out = outputs[session.outputNames[0]];
  const summary = postprocess(out.data, det, out.dims[2]);
  input.dispose?.();
  out.dispose?.();
  return { ...summary, boxes: undefined, ms: Math.round(performance.now() - t0) };
}

let busy = false;

self.onmessage = async ({ data }) => {
  try {
    if (data.type === "init") {
      await init(data);
    } else if (data.type === "detect") {
      if (busy || !session) {
        data.bitmap?.close();
        postMessage({ type: "result", id: data.id, skipped: true });
        return;
      }
      busy = true;
      try {
        postMessage({ type: "result", id: data.id, ...(await detect(data.bitmap)) });
      } finally {
        busy = false;
      }
    }
  } catch (err) {
    postMessage({ type: "error", id: data.id, message: String(err?.message || err) });
  }
};
