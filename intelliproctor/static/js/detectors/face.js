// Face, head pose, gaze and jaw signals with MediaPipe FaceLandmarker (runs on the main thread,
// GPU delegate when available, CPU otherwise).
import "../lib/quiet-mediapipe.js";
import { FACE_MODEL_URL, MEDIAPIPE_BUNDLE_URL, MEDIAPIPE_WASM_BASE } from "../lib/config.js";
import { fetchWithProgress, prefetch } from "../lib/net.js";
import { blendshapeMap, faceBox, gazeFromBlendshapes, poseFromMatrix } from "../engine/signals.js";

/**
 * Load FaceLandmarker. `onProgress(fraction)` covers the model and the WASM runtime.
 * Resolves to { detect(source, tMs), delegate, close() }.
 */
export async function createFaceDetector({ onProgress = () => {} } = {}) {
  let wasmPart = 0;
  let modelPart = 0;
  const report = () => onProgress(0.6 * wasmPart + 0.4 * modelPart);

  const [vision, modelBuffer] = await Promise.all([
    import(/* webpackIgnore: true */ MEDIAPIPE_BUNDLE_URL),
    fetchWithProgress(FACE_MODEL_URL, (f) => { modelPart = f; report(); }),
    // Warm the HTTP cache so the library's own fetch of the 15 MB runtime is instant.
    prefetch(`${MEDIAPIPE_WASM_BASE}/vision_wasm_internal.wasm`, (f) => { wasmPart = f; report(); })
      .catch(() => { wasmPart = 1; }),
  ]);
  const fileset = await vision.FilesetResolver.forVisionTasks(MEDIAPIPE_WASM_BASE);

  const options = (delegate) => ({
    baseOptions: { modelAssetBuffer: modelBuffer, delegate },
    runningMode: "VIDEO",
    numFaces: 2,
    outputFaceBlendshapes: true,
    outputFacialTransformationMatrixes: true,
    minFaceDetectionConfidence: 0.5,
    minFacePresenceConfidence: 0.5,
    minTrackingConfidence: 0.5,
  });

  let landmarker;
  let delegate = "GPU";
  try {
    landmarker = await vision.FaceLandmarker.createFromOptions(fileset, options("GPU"));
  } catch (err) {
    console.info("FaceLandmarker GPU delegate unavailable, using CPU", err);
    delegate = "CPU";
    landmarker = await vision.FaceLandmarker.createFromOptions(fileset, options("CPU"));
  }
  onProgress(1);

  let lastT = -1;
  return {
    delegate,
    /** Analyse one frame. Returns { faces, pose, gaze, jawOpen, box } (pose etc. for face 0). */
    detect(source, tMs) {
      const t = Math.max(tMs, lastT + 1); // timestamps must strictly increase
      lastT = t;
      const result = landmarker.detectForVideo(source, t);
      const faces = result.faceLandmarks?.length ?? 0;
      if (!faces) return { faces: 0, pose: null, gaze: null, jawOpen: 0, box: null };
      const bs = blendshapeMap(result.faceBlendshapes?.[0]?.categories);
      return {
        faces,
        pose: poseFromMatrix(result.facialTransformationMatrixes?.[0]?.data),
        gaze: gazeFromBlendshapes(bs),
        jawOpen: bs.jawOpen ?? 0,
        box: faceBox(result.faceLandmarks[0]),
      };
    },
    close() {
      landmarker.close();
    },
  };
}
