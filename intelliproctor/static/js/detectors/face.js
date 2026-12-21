// Face, head pose, gaze and jaw signals with MediaPipe FaceLandmarker (runs on the main thread,
// GPU delegate when available, CPU otherwise).
import "../lib/quiet-mediapipe.js";
import { FACE_MODEL_URL, MEDIAPIPE_BUNDLE_URL, MEDIAPIPE_WASM, MEDIAPIPE_WASM_BASE } from "../lib/config.js";
import { fetchWithProgress, prefetch } from "../lib/net.js";
import { blendshapeMap, faceBox, gazeFromBlendshapes, poseFromMatrix } from "../engine/signals.js";

/**
 * Load FaceLandmarker. `onProgress(fraction)` covers the model and the WASM runtime. `mode` is
 * "VIDEO" for the camera, or "IMAGE" for unrelated still photos (the admin's roster photos).
 * Resolves to { detect(source, tMs), delegate, close() }.
 */
export async function createFaceDetector({ onProgress = () => {}, mode = "VIDEO" } = {}) {
  let wasmPart = 0;
  let modelPart = 0;
  const report = () => onProgress(0.6 * wasmPart + 0.4 * modelPart);

  const [vision, modelBuffer] = await Promise.all([
    import(/* webpackIgnore: true */ MEDIAPIPE_BUNDLE_URL),
    fetchWithProgress(FACE_MODEL_URL, (f) => { modelPart = f; report(); }),
    // Warm the HTTP cache so the library's own fetch of the 15 MB runtime is instant.
    prefetch(MEDIAPIPE_WASM, (f) => { wasmPart = f; report(); })
      .catch(() => { wasmPart = 1; }),
  ]);
  const fileset = await vision.FilesetResolver.forVisionTasks(MEDIAPIPE_WASM_BASE);

  const options = (delegate) => ({
    baseOptions: { modelAssetBuffer: modelBuffer, delegate },
    runningMode: mode,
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
    /**
     * Analyse one frame. Returns { faces, pose, gaze, jawOpen, blink, box, landmarks }, all for
     * face 0. `blink` is 0 (eyes open) to 1 (closed); `landmarks` are MediaPipe's 478 points.
     */
    detect(source, tMs = 0) {
      let result;
      if (mode === "IMAGE") {
        result = landmarker.detect(source);
      } else {
        const t = Math.max(tMs, lastT + 1); // timestamps must strictly increase
        lastT = t;
        result = landmarker.detectForVideo(source, t);
      }
      const faces = result.faceLandmarks?.length ?? 0;
      if (!faces) {
        return { faces: 0, pose: null, gaze: null, jawOpen: 0, blink: 0, box: null, landmarks: null };
      }
      const bs = blendshapeMap(result.faceBlendshapes?.[0]?.categories);
      return {
        faces,
        pose: poseFromMatrix(result.facialTransformationMatrixes?.[0]?.data),
        gaze: gazeFromBlendshapes(bs),
        jawOpen: bs.jawOpen ?? 0,
        blink: ((bs.eyeBlinkLeft ?? 0) + (bs.eyeBlinkRight ?? 0)) / 2,
        box: faceBox(result.faceLandmarks[0]),
        landmarks: result.faceLandmarks[0],
      };
    },
    close() {
      landmarker.close();
    },
  };
}
