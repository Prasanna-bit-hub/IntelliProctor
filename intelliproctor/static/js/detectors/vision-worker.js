// Web Worker: runs the ONNX models off the main thread with one onnxruntime-web instance.
//   YOLOv8n finds people and phones (WebGPU when available, else WASM).
//   SFace turns a face into an embedding for the identity check (WASM: it's int8, and small).
//   YuNet finds faces, small ones too, for the ID document check (WASM, 233 KB).
//
// Messages in:  { type: "init", yoloUrl?, faceIdUrl?, faceDetUrl?, det, preferWebGPU }
//               { type: "detect", id, bitmap }            (ImageBitmap, transferred)
//               { type: "embed", id, bitmap, points }     (five face points in bitmap pixels)
//               { type: "faces", id, bitmap, scoreThreshold }
// Messages out: { type: "progress", value } | { type: "ready", backend }
//               { type: "result", id, persons, phones, maxPersonScore, maxPhoneScore, ms }
//               { type: "embedding", id, vector }         (Float32Array of 128, transferred)
//               { type: "faces", id, faces }              (in bitmap pixels, best first)
//               { type: "error", id?, message }
import {
  ORT_BASE, ORT_WASM, ORT_WASM_BUNDLE_URL, ORT_WEBGPU_BUNDLE_URL, ORT_WEBGPU_WASM,
} from "../lib/config.js";
import { fetchWithProgress, prefetch } from "../lib/net.js";
import { FACE_SIZE, similarityTransform, toModelInput } from "../engine/face-id.js";
import { decodeYunet, fitInto, toBgrPlanes, toSourcePixels, YUNET_SIZE } from "../engine/id-card.js";
import { letterbox, postprocess, toChwFloat } from "./yolo-post.js";

let ort;
let session; // YOLO
let faceId; // SFace
let faceDet; // YuNet
let det;
let size = 320;
let canvas;
let ctx;
let faceCanvas;
let faceCtx;
let detCanvas;
let detCtx;

async function hasWebGPU() {
  try {
    return Boolean(self.navigator?.gpu && (await self.navigator.gpu.requestAdapter()));
  } catch {
    return false;
  }
}

async function init({ yoloUrl = null, faceIdUrl = null, faceDetUrl = null, det: detection,
                      preferWebGPU = true }) {
  det = detection;
  size = det?.yolo_input_size || 320;
  const webgpu = Boolean(yoloUrl) && preferWebGPU && (await hasWebGPU());
  // Progress covers the models and the runtime binary; the runtime then loads it from HTTP cache.
  const parts = { yolo: yoloUrl ? 0 : null, faceId: faceIdUrl ? 0 : null,
                  faceDet: faceDetUrl ? 0 : null, runtime: 0 };
  const weights = { yolo: 12.7, faceId: 9.9, faceDet: 0.23, runtime: webgpu ? 28.7 : 14.8 }; // MB
  const report = (part) => (value) => {
    parts[part] = value;
    let done = 0;
    let total = 0;
    for (const [name, got] of Object.entries(parts)) {
      if (got === null) continue;
      done += got * weights[name];
      total += weights[name];
    }
    postMessage({ type: "progress", value: done / total });
  };
  const [yoloModel, faceModel, faceDetModel] = await Promise.all([
    yoloUrl ? fetchWithProgress(yoloUrl, report("yolo")) : null,
    faceIdUrl ? fetchWithProgress(faceIdUrl, report("faceId")) : null,
    faceDetUrl ? fetchWithProgress(faceDetUrl, report("faceDet")) : null,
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
      // SFace keeps its batch-norm weights as graph inputs, and the runtime warns about each one
      // (through console.error) when it loads. Harmless; real errors still throw.
      ort.env.logLevel = "error";
      if (yoloModel) {
        session = await ort.InferenceSession.create(yoloModel, {
          executionProviders: providers,
          graphOptimizationLevel: "all",
        });
        canvas = new OffscreenCanvas(size, size);
        ctx = canvas.getContext("2d", { willReadFrequently: true });
        await detect(null); // warm-up run so the first real frame isn't slow
      }
      if (faceModel) {
        faceId = await ort.InferenceSession.create(faceModel, {
          executionProviders: ["wasm"],
          graphOptimizationLevel: "all",
          logSeverityLevel: 3, // errors only: see ort.env.logLevel above
        });
        faceCanvas = new OffscreenCanvas(FACE_SIZE, FACE_SIZE);
        faceCtx = faceCanvas.getContext("2d", { willReadFrequently: true });
        await embed(null, null); // warm-up
      }
      if (faceDetModel) {
        faceDet = await ort.InferenceSession.create(faceDetModel, {
          executionProviders: ["wasm"],
          graphOptimizationLevel: "all",
          logSeverityLevel: 3,
        });
        detCanvas = new OffscreenCanvas(YUNET_SIZE, YUNET_SIZE);
        detCtx = detCanvas.getContext("2d", { willReadFrequently: true });
        await findFaces(null); // warm-up
      }
      postMessage({ type: "ready", backend: yoloModel ? backend : "wasm" });
      return;
    } catch (err) {
      lastError = err;
      session = undefined;
      faceId = undefined;
      faceDet = undefined;
    }
  }
  throw lastError ?? new Error("No ONNX Runtime backend could load the models");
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

/** Line the face up on the 112 x 112 template (the canvas does the warp) and embed it. */
async function embed(bitmap, points) {
  faceCtx.setTransform(1, 0, 0, 1, 0, 0);
  faceCtx.fillStyle = "rgb(0,0,0)";
  faceCtx.fillRect(0, 0, FACE_SIZE, FACE_SIZE);
  if (bitmap) {
    faceCtx.imageSmoothingQuality = "low"; // bilinear, as OpenCV's warpAffine
    faceCtx.setTransform(...similarityTransform(points));
    faceCtx.drawImage(bitmap, 0, 0);
    faceCtx.setTransform(1, 0, 0, 1, 0, 0);
    bitmap.close();
  }
  const pixels = faceCtx.getImageData(0, 0, FACE_SIZE, FACE_SIZE).data;
  const input = new ort.Tensor("float32", toModelInput(pixels), [1, 3, FACE_SIZE, FACE_SIZE]);
  const outputs = await faceId.run({ [faceId.inputNames[0]]: input });
  const out = outputs[faceId.outputNames[0]];
  const vector = Float32Array.from(out.data);
  input.dispose?.();
  out.dispose?.();
  return vector;
}

/** Every face YuNet finds in the bitmap, in the bitmap's pixels, best first. The bitmap is
 * scaled down to fit the model's 640 x 640 square (never up), at the top left, on black. */
async function findFaces(bitmap, scoreThreshold = 0.7) {
  detCtx.fillStyle = "rgb(0,0,0)";
  detCtx.fillRect(0, 0, YUNET_SIZE, YUNET_SIZE);
  let scale = 1;
  if (bitmap) {
    const fit = fitInto(bitmap.width, bitmap.height);
    scale = fit.scale;
    detCtx.imageSmoothingQuality = "high";
    detCtx.drawImage(bitmap, 0, 0, fit.w, fit.h);
    bitmap.close();
  }
  const pixels = detCtx.getImageData(0, 0, YUNET_SIZE, YUNET_SIZE).data;
  const input = new ort.Tensor("float32", toBgrPlanes(pixels), [1, 3, YUNET_SIZE, YUNET_SIZE]);
  const outputs = await faceDet.run({ [faceDet.inputNames[0]]: input });
  const data = {};
  for (const name of faceDet.outputNames) data[name] = outputs[name].data;
  const faces = toSourcePixels(decodeYunet(data, { scoreThreshold }), scale);
  input.dispose?.();
  for (const name of faceDet.outputNames) outputs[name].dispose?.();
  return faces;
}

// One model run at a time. A frame for YOLO is dropped if anything is running (the next one
// comes soon); an embedding waits its turn, since it was asked for on purpose.
let queue = Promise.resolve();
let active = 0;
function exclusive(job) {
  active += 1;
  const run = queue.then(job).finally(() => { active -= 1; });
  queue = run.catch(() => {});
  return run;
}

self.onmessage = async ({ data }) => {
  try {
    if (data.type === "init") {
      await init(data);
    } else if (data.type === "detect") {
      if (active || !session) {
        data.bitmap?.close();
        postMessage({ type: "result", id: data.id, skipped: true });
        return;
      }
      postMessage({ type: "result", id: data.id, ...(await exclusive(() => detect(data.bitmap))) });
    } else if (data.type === "embed") {
      if (!faceId) throw new Error("The face model isn't loaded");
      const vector = await exclusive(() => embed(data.bitmap, data.points));
      postMessage({ type: "embedding", id: data.id, vector }, [vector.buffer]);
    } else if (data.type === "faces") {
      if (!faceDet) throw new Error("The face finder isn't loaded");
      const faces = await exclusive(() => findFaces(data.bitmap, data.scoreThreshold));
      postMessage({ type: "faces", id: data.id, faces });
    }
  } catch (err) {
    data.bitmap?.close?.();
    postMessage({ type: "error", id: data.id, message: String(err?.message || err) });
  }
};
