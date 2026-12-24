// Step 2: system check. Camera, microphone, browser, lighting, face framing, models, fullscreen.
// Each item shows a tick or a cross with a plain fix. Nothing here leaves the device.
import { deviceProblem, enterFullscreen } from "../detectors/browser-events.js";
import { faceFraming } from "../engine/signals.js";
import { $, $$, setText } from "../lib/dom.js";
import { Proctor } from "../proctor.js";
import { progressButton } from "../ui/progress.js";

const REQUIRED = ["browser", "camera", "microphone", "lighting", "models", "face", "fullscreen"];
const SR_STATE = { pending: "waiting", running: "checking", pass: "passed", fail: "needs attention" };
const HOLD_MS = 1000; // lighting and framing must hold this long before they pass

const FRAMING_HINT = {
  no_face: "We can’t see your face yet. Sit facing the camera.",
  too_far: "Move a little closer to the camera.",
  too_close: "Move back a little.",
  off_center: "Center your face in the oval.",
  multiple: "Only you should be in view.",
  ok: "Looks good. Keep about this position during the exam.",
};

function browserName() {
  const brands = (navigator.userAgentData?.brands || []).filter((b) => !/not.?a.?brand/i.test(b.brand));
  const brand = brands.find((b) => !/chromium/i.test(b.brand)) || brands[0];
  if (brand) return `${brand.brand} ${brand.version}`;
  const ua = navigator.userAgent;
  const match = ua.match(/(Edg|Firefox|Chrome|Version)\/(\d+)/);
  if (!match) return "Your browser";
  const name = { Edg: "Edge", Version: "Safari" }[match[1]] || match[1];
  return `${name} ${match[2]}`;
}

function browserProblems() {
  const missing = [];
  if (!window.isSecureContext) missing.push("a secure (https) connection");
  if (!navigator.mediaDevices?.getUserMedia) missing.push("camera access");
  if (typeof WebAssembly !== "object") missing.push("WebAssembly");
  if (typeof Worker !== "function" || typeof OffscreenCanvas !== "function") missing.push("background workers");
  if (typeof createImageBitmap !== "function") missing.push("image processing");
  if (!(window.AudioContext || window.webkitAudioContext)) missing.push("audio analysis");
  return missing;
}

function cameraError(err) {
  switch (err?.name) {
    case "NotAllowedError":
    case "SecurityError":
      return "Camera access is blocked. Allow the camera and microphone from the icon in your address bar, then select Try again.";
    case "NotFoundError":
    case "OverconstrainedError":
      return "No camera found. Connect a camera, then select Try again.";
    case "NotReadableError":
    case "AbortError":
      return "Another app is using your camera. Close it, then select Try again.";
    default:
      return "Your camera didn’t start. Reload the page and try again.";
  }
}

export function createSystemCheck({ rules, onReady }) {
  const det = rules.detection;
  const video = $("#camera");
  const viewfinder = $("#viewfinder");
  const caption = $("#guide-caption");
  const continueBtn = $("#check-continue");
  const items = Object.fromEntries($$("#step-check .check-item").map((li) => [li.dataset.check, li]));
  const state = {};
  const timers = [];
  let stream = null;
  let proctor = new Proctor({ rules, video, stream: null });
  const modelsButton = $("#models-button");
  const modelsBar = progressButton(modelsButton);
  let lightOkSince = 0;
  let faceOkSince = 0;
  let done = false;

  function set(name, st, detail) {
    const li = items[name];
    state[name] = st;
    li.dataset.state = st;
    if (detail !== undefined) setText(li.querySelector("[data-detail]"), detail);
    setText(li.querySelector("[data-sr]"), SR_STATE[st]);
    // The models' button is also their progress bar, so it stays.
    if (name === "models") modelsButton.disabled = st !== "fail";
    else li.querySelector("[data-retry]")?.toggleAttribute("hidden", st !== "fail");
    refresh();
  }

  function refresh() {
    const passed = Object.keys(items).filter((k) => state[k] === "pass").length;
    const ready = REQUIRED.every((k) => state[k] === "pass");
    continueBtn.disabled = !ready;
    setText($("#check-summary"), ready
      ? "All set. Your camera stays on from here until you submit."
      : `${passed} of ${Object.keys(items).length} checks done`);
  }

  // ---------------------------------------------------------------- browser + fullscreen

  function checkBrowser() {
    const missing = browserProblems();
    if (missing.length) {
      set("browser", "fail", `${browserName()} is missing ${missing.join(", ")}. Use a recent Chrome, Edge, Firefox or Safari.`);
    } else {
      set("browser", "pass", `${browserName()} is supported.`);
    }
    const problem = deviceProblem();
    set("fullscreen", problem ? "fail" : "pass",
        problem || "You’ll switch to fullscreen when you continue. Stay in it until you submit.");
  }

  // ---------------------------------------------------------------- camera + microphone

  async function startCamera() {
    set("camera", "running", "Waiting for permission…");
    set("microphone", "running", "Waiting for permission…");
    const video720 = { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" };
    const audio = { echoCancellation: true, noiseSuppression: false, autoGainControl: false };
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: video720, audio });
    } catch (err) {
      if (err?.name === "NotFoundError") {
        // Maybe only the microphone is missing: try the camera alone so we can say which.
        try {
          stream = await navigator.mediaDevices.getUserMedia({ video: video720 });
          set("microphone", "fail", "No microphone found. Connect one, then reload this page.");
        } catch (err2) {
          set("camera", "fail", cameraError(err2));
          set("microphone", "pending", "Needs camera access first.");
          return;
        }
      } else {
        set("camera", "fail", cameraError(err));
        set("microphone", "pending", "Needs camera access first.");
        return;
      }
    }
    proctor.stream = stream;
    video.srcObject = stream;
    try {
      await video.play();
    } catch {
      /* autoplay of a muted video is allowed; ignore odd rejections and keep going */
    }
    $("#viewfinder-empty").hidden = true;
    viewfinder.dataset.guide = "adjust";
    setText(caption, "Getting ready to check your position");
    const settings = stream.getVideoTracks()[0]?.getSettings() || {};
    const size = settings.width ? ` (${settings.width}×${settings.height})` : "";
    set("camera", "pass", `Working${size}.`);
    stream.getVideoTracks()[0]?.addEventListener("ended", () => {
      set("camera", "fail", "Your camera stopped. Reconnect it, then select Try again.");
    });
    startMicrophone();
    startLighting();
    maybeStartFace();
  }

  function startMicrophone() {
    const track = stream.getAudioTracks()[0];
    if (!track) return;
    const monitor = proctor.startAudio();
    monitor.resume().catch(() => {});
    const meter = $("#mic-meter");
    const update = () => {
      if (track.readyState !== "live") {
        set("microphone", "fail", "Your microphone stopped. Reconnect it, then reload this page.");
        return;
      }
      if (track.muted) {
        if (state.microphone !== "fail") set("microphone", "fail", "Your microphone is muted. Unmute it in your system settings.");
      } else if (state.microphone !== "pass") {
        set("microphone", "pass", "Working. The bar moves when you speak.");
      }
      const { level } = monitor.sample();
      const db = 20 * Math.log10(Math.max(level, 1e-5));
      const fraction = Math.min(1, Math.max(0, (db + 60) / 50));
      meter.style.width = `${Math.round(fraction * 100)}%`;
    };
    timers.push(setInterval(update, 100));
  }

  function startLighting() {
    const band = $("#light-band");
    const pin = $("#light-pin");
    band.style.left = `${(det.min_brightness / 255) * 100}%`;
    band.style.width = `${((det.max_brightness - det.min_brightness) / 255) * 100}%`;
    set("lighting", "running", "Measuring…");
    timers.push(setInterval(() => {
      const luma = proctor.brightness();
      if (luma === null) return;
      pin.style.left = `${Math.min(100, (luma / 255) * 100)}%`;
      const now = performance.now();
      if (luma < det.min_brightness) {
        lightOkSince = 0;
        if (state.lighting !== "pass") set("lighting", "fail", "Too dark. Turn on a light in front of you, not behind you.");
      } else if (luma > det.max_brightness) {
        lightOkSince = 0;
        if (state.lighting !== "pass") set("lighting", "fail", "Too bright. Move away from a window or a bright light behind you.");
      } else {
        lightOkSince ||= now;
        if (state.lighting !== "pass" && now - lightOkSince >= HOLD_MS) set("lighting", "pass", "Your face is evenly lit.");
      }
    }, 400));
  }

  // ---------------------------------------------------------------- models + face

  async function loadModels() {
    const parts = { face: 0, objects: 0 };
    const show = () => {
      // "objects" is the vision worker: YOLO and the identity check's face model.
      const pct = Math.round((parts.face * 0.15 + parts.objects * 0.85) * 100);
      modelsBar.report(pct / 100);
      setText(items.models.querySelector("[data-detail]"), pct >= 100
        ? "Downloaded. Starting up, which can take up to 20 seconds."
        : `Downloading, ${pct}%. This only happens once.`);
    };
    set("models", "running", "Downloading…");
    modelsBar.start(); // not awaited: the download doesn't wait for the button to fold
    try {
      const backends = await proctor.load((part, f) => { parts[part] = f; show(); });
      modelsBar.finish("Ready ✓");
      const gpu = backends.objects === "webgpu" || backends.face === "GPU";
      set("models", "pass", gpu ? "Ready, running on your graphics card." : "Ready, running on your processor.");
      maybeStartFace();
    } catch (err) {
      console.warn("model load failed", err);
      modelsBar.fail("The models didn’t download.");
      set("models", "fail", "The detection models didn’t download. Check your connection, then select Try again.");
    }
  }

  let faceLoop = 0;
  function maybeStartFace() {
    if (faceLoop || state.camera !== "pass" || state.models !== "pass") {
      if (state.camera === "pass" && state.models !== "pass") set("face", "pending", "Waiting for the models…");
      return;
    }
    set("face", "running", "Looking for your face…");
    faceLoop = setInterval(() => {
      const m = proctor.measureFace();
      if (!m) return;
      const framing = m.faces > 1 ? { ok: false, reason: "multiple" } : faceFraming(m.box, det.face_center_tolerance);
      const hint = FRAMING_HINT[framing.reason];
      viewfinder.dataset.guide = framing.ok ? "ok" : "adjust";
      setText(caption, framing.ok ? "Face centered" : hint);
      const now = performance.now();
      if (framing.ok) {
        faceOkSince ||= now;
        if (state.face !== "pass" && now - faceOkSince >= HOLD_MS) set("face", "pass", FRAMING_HINT.ok);
      } else {
        faceOkSince = 0;
        if (state.face !== "pass") set("face", "fail", hint);
      }
    }, 150);
    timers.push(faceLoop);
  }

  // ---------------------------------------------------------------- retry + continue

  items.camera.querySelector("[data-retry]").addEventListener("click", () => {
    stream?.getTracks().forEach((t) => t.stop());
    $("#viewfinder-empty").hidden = false;
    startCamera();
  });
  items.models.querySelector("[data-retry]").addEventListener("click", loadModels);

  continueBtn.addEventListener("click", async () => {
    if (done) return;
    continueBtn.disabled = true;
    proctor.audio?.resume().catch(() => {}); // the click is the user gesture audio needs
    await enterFullscreen(); // if the browser refuses now, the last screen before the exam asks again
    done = true;
    for (const t of timers) clearInterval(t);
    onReady({ proctor, stream, checks: summary() });
  });

  /** What the reviewer sees about this device, stored with the session. */
  function summary() {
    const settings = stream.getVideoTracks()[0]?.getSettings() || {};
    return {
      browser: browserName(),
      camera: settings.width ? `${settings.width}x${settings.height}` : "unknown",
      brightness: Math.round(proctor.brightness() ?? 0),
      fullscreen: Boolean(document.fullscreenElement),
      engine: proctor.backends,
    };
  }

  return {
    start() {
      checkBrowser();
      loadModels();
      if (state.browser === "pass" || navigator.mediaDevices?.getUserMedia) startCamera();
      else set("camera", "fail", "This browser can’t use a camera here.");
    },
    stop() {
      for (const t of timers) clearInterval(t);
      stream?.getTracks().forEach((t) => t.stop());
      proctor.close();
      proctor = null;
    },
  };
}
