// Development check: runs both detectors on still images and prints what they see.
import { createFaceDetector } from "../detectors/face.js";
import { createObjectDetector } from "../detectors/vision.js";
import { fetchRules } from "../lib/api.js";

const out = document.getElementById("out");
const status = document.getElementById("status");
const results = { progress: {}, errors: [] };
window.__detectorCheck = results;

const show = () => { out.textContent = JSON.stringify(results, null, 2); };
const loaded = (img) => (img.complete ? Promise.resolve() : new Promise((r) => { img.onload = r; }));

async function main() {
  const rules = await fetchRules();
  const faceImg = document.getElementById("face-sample");
  const busImg = document.getElementById("bus-sample");
  await Promise.all([loaded(faceImg), loaded(busImg)]);

  const t0 = performance.now();
  const objects = createObjectDetector(rules.detection, {
    onProgress: (f) => { results.progress.objects = Math.round(f * 100); show(); },
  });
  const [face, backend] = await Promise.all([
    createFaceDetector({ onProgress: (f) => { results.progress.face = Math.round(f * 100); show(); } }),
    objects.loaded,
  ]);
  results.loadMs = Math.round(performance.now() - t0);
  results.backends = { face: face.delegate, objects: backend };
  window.__dev = { face, objects, rules };

  const m = face.detect(faceImg, performance.now());
  results.face = { faces: m.faces, pose: m.pose, gaze: m.gaze, jawOpen: m.jawOpen, box: m.box };
  results.objects = {
    zidane: await objects.detect(faceImg),
    bus: await objects.detect(busImg),
  };
  status.textContent = "Done";
  results.done = true;
  show();
}

main().catch((err) => {
  results.errors.push(String(err?.stack || err));
  status.textContent = "Failed";
  results.done = true;
  show();
});
