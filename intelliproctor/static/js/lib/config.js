// Pinned third-party runtimes. The big WASM binaries come from jsDelivr (version-pinned,
// immutable URLs); the models are served by this app from /static/models.
export const MEDIAPIPE_VERSION = "1.4.0";
export const ORT_VERSION = "1.31.1";

export const MEDIAPIPE_BUNDLE_URL =
  `https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@${MEDIAPIPE_VERSION}/vision_bundle.mjs`;
export const MEDIAPIPE_WASM_BASE =
  `https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@${MEDIAPIPE_VERSION}/wasm`;

export const ORT_BASE = `https://cdn.jsdelivr.net/npm/onnxruntime-web@${ORT_VERSION}/dist/`;
export const ORT_WASM_BUNDLE_URL = `${ORT_BASE}ort.wasm.min.mjs`;
export const ORT_WEBGPU_BUNDLE_URL = `${ORT_BASE}ort.webgpu.min.mjs`;

// The runtime binaries each backend loads, with their unpacked sizes: they are served compressed,
// so Content-Length can't be used for download progress.
export const MEDIAPIPE_WASM = { url: `${MEDIAPIPE_WASM_BASE}/vision_wasm_internal.wasm`, bytes: 14754812 };
export const ORT_WASM = { url: `${ORT_BASE}ort-wasm-simd-threaded.wasm`, bytes: 14848852 };
export const ORT_WEBGPU_WASM = { url: `${ORT_BASE}ort-wasm-simd-threaded.asyncify.wasm`, bytes: 28747738 };

export const FACE_MODEL_URL = "/static/models/face_landmarker.task";
export const YOLO_MODEL_URL = "/static/models/yolov8n-320.onnx";
// OpenCV Zoo's SFace, int8 (Apache 2.0): a face as 128 numbers, for the identity check.
export const FACE_ID_MODEL_URL = "/static/models/face_recognition_sface_2021dec_int8.onnx";
// OpenCV Zoo's YuNet (MIT): finds faces, small ones too, for the ID document check.
export const FACE_DETECT_MODEL_URL = "/static/models/face_detection_yunet_2023mar.onnx";
