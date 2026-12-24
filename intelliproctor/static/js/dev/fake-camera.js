// Development only: replaces the camera, microphone and fullscreen with simulated ones so the
// whole candidate flow can be exercised in a browser without them. Loaded by /dev/exam; never
// referenced by a page in production. Drive it from the console, for example:
//   __cam.mode = "normal" | "away" | "gone" | "other" | "phone";
//   __cam.tab(true)      hide the tab            __cam.focus(false)   select another window
//   __cam.panel(true)    open a side panel       __cam.zoom(1.5)      zoom the page
//   document.exitFullscreen()                    (undo each with the opposite value)
// "other" is a different person in the seat, for the identity check. "phone" holds up a drawing of
// a phone that the real detector takes for one.
// For the ID check: "card" (an ID close up, with the seated person's photo on it), "together"
// (the person holding that ID beside their face), and "card_other" / "together_other" (an ID
// with someone else's photo).
const img = new Image();
img.src = "/dev/sample/zidane.jpg";
const other = new Image();
other.src = "/dev/sample/bus.jpg";
const canvas = document.createElement("canvas");
canvas.width = 960;
canvas.height = 720;
const g = canvas.getContext("2d");

// Where the two faces are in zidane.jpg: the seated person, and the one beside them.
const PORTRAITS = { own: [868, 40, 232, 300], other: [500, 210, 204, 270] };

/** A made-up ID card at (x, y, w): a light card, a portrait, and some lines of "text". */
function drawCard(x, y, w, portrait) {
  const h = w / 1.585;
  g.fillStyle = "#ecebe4";
  g.fillRect(x, y, w, h);
  g.fillStyle = "#3d5a99";
  g.fillRect(x, y, w, h * 0.16);
  const [sx, sy, sw, sh] = PORTRAITS[portrait];
  const pw = w * 0.3;
  g.drawImage(img, sx, sy, sw, sh, x + w * 0.06, y + h * 0.24, pw, pw * (sh / sw));
  g.fillStyle = "#55565c";
  for (let i = 0; i < 4; i += 1) g.fillRect(x + w * 0.42, y + h * (0.3 + i * 0.13), w * (0.48 - i * 0.06), h * 0.05);
}

function drawPhone(x, y, w, h) {
  const box = (bx, by, bw, bh, radius, fill) => {
    g.fillStyle = fill;
    g.beginPath();
    g.roundRect(bx, by, bw, bh, radius);
    g.fill();
  };
  box(x, y, w, h, w * 0.13, "#111");
  box(x + w * 0.05, y + h * 0.03, w * 0.9, h * 0.94, w * 0.09, "#dfe8f5");
  for (let i = 0; i < 24; i += 1) {
    box(x + w * (0.12 + (i % 4) * 0.2), y + h * (0.12 + Math.floor(i / 4) * 0.12), w * 0.14, w * 0.14,
        w * 0.03, `hsl(${i * 37} 70% 55%)`);
  }
}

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
  if (cam.mode === "card" || cam.mode === "card_other") {
    drawCard(196, 182, 568, cam.mode === "card" ? "own" : "other"); // fills the card guide
    return;
  }
  if (cam.mode === "away") g.setTransform(-1, 0, 0, 1, 960, 0); // mirrored: gaze flips sides
  g.drawImage(img, 700, 0, 520, 390, 0, 0, 960, 720);
  if (cam.mode === "phone") drawPhone(380, 420, 150, 300);
  if (cam.mode === "together" || cam.mode === "together_other") {
    drawCard(40, 450, 300, cam.mode === "together" ? "own" : "other");
  }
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

// The window: focused, as large as its screen, and at 100%, whatever it's really like.
let focused = true;
let panel = false;
let zoom = 1;
const real = { width: window.innerWidth, height: window.innerHeight };
Object.defineProperty(document, "hasFocus", { value: () => focused });
Object.defineProperty(window, "innerWidth", { get: () => Math.round((real.width * (panel ? 0.8 : 1)) / zoom) });
Object.defineProperty(window, "innerHeight", { get: () => Math.round(real.height / zoom) });
Object.defineProperty(window, "devicePixelRatio", { get: () => zoom });
Object.defineProperty(window.screen, "width", { get: () => real.width });
Object.defineProperty(window.screen, "height", { get: () => real.height });
cam.focus = (on) => {
  focused = on;
  window.dispatchEvent(new Event(on ? "focus" : "blur"));
};
cam.panel = (open) => {
  panel = open;
  window.dispatchEvent(new Event("resize"));
};
cam.zoom = (factor) => {
  zoom = factor;
  window.dispatchEvent(new Event("resize"));
};

window.__cam = cam;
