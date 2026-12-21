// Development only: replaces the camera, microphone and fullscreen with simulated ones so the
// whole candidate flow can be exercised in a browser without them. Loaded by /dev/exam; never
// referenced by a page in production. Drive it from the console, for example:
//   __cam.mode = "normal" | "away" | "gone" | "other";   __cam.tab(true)   // true = hide the tab
// "other" is a different person in the seat, for the identity check.
const img = new Image();
img.src = "/dev/sample/zidane.jpg";
const other = new Image();
other.src = "/dev/sample/bus.jpg";
const canvas = document.createElement("canvas");
canvas.width = 960;
canvas.height = 720;
const g = canvas.getContext("2d");

const cam = { mode: "normal", stream: null };
setInterval(() => {
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.fillStyle = "#808080";
  g.fillRect(0, 0, 960, 720);
  if (cam.mode === "gone" || !img.complete) return;
  if (cam.mode === "other") {
    if (other.complete) g.drawImage(other, 42, 395, 200, 150, 0, 0, 960, 720);
    return;
  }
  if (cam.mode === "away") g.setTransform(-1, 0, 0, 1, 960, 0); // mirrored: gaze flips sides
  g.drawImage(img, 700, 0, 520, 390, 0, 0, 960, 720);
}, 33);

const audio = new AudioContext();
const hum = audio.createOscillator();
const level = audio.createGain();
const out = audio.createMediaStreamDestination();
hum.frequency.value = 120;
level.gain.value = 0.003;
hum.connect(level).connect(out);
hum.start();

navigator.mediaDevices.getUserMedia = async (constraints) => {
  await img.decode();
  audio.resume();
  cam.stream = canvas.captureStream(30);
  if (constraints.audio) cam.stream.addTrack(out.stream.getAudioTracks()[0].clone());
  return cam.stream;
};

let fullscreen = null;
let visibility = "visible";
const emit = (name) => document.dispatchEvent(new Event(name));
Object.defineProperty(document, "fullscreenEnabled", { get: () => true });
Object.defineProperty(document, "fullscreenElement", { get: () => fullscreen });
Object.defineProperty(document, "visibilityState", { get: () => visibility });
document.documentElement.requestFullscreen = async () => {
  fullscreen = document.documentElement;
  emit("fullscreenchange");
};
document.exitFullscreen = async () => {
  fullscreen = null;
  emit("fullscreenchange");
};
cam.tab = (hidden) => {
  visibility = hidden ? "hidden" : "visible";
  emit("visibilitychange");
};

window.__cam = cam;
