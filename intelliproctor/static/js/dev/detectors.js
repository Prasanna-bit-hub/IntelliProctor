// Development check: runs the detectors on still images and prints what they see: MediaPipe
// faces, YOLO people and phones, and YuNet faces with an SFace embedding (the ID check's).
import { createFaceDetector } from "../detectors/face.js";
import { createObjectDetector, createVisionWorker } from "../detectors/vision.js";
import { alignmentPointsYunet } from "../engine/id-card.js";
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

  // The ID check's models: YuNet finds the faces, SFace embeds the largest one.
  const idModels = createVisionWorker(rules.detection, { yolo: false, faceId: true, faceDet: true,
    onProgress: (f) => { results.progress.idCheck = Math.round(f * 100); show(); } });
  await idModels.loaded;
  const t1 = performance.now();
  const faces = await idModels.faces(await createImageBitmap(faceImg), rules.identity.id_card.face_score);
  results.yunet = {
    ms: Math.round(performance.now() - t1),
    faces: faces.map((f) => ({ box: [f.x, f.y, f.w, f.h].map(Math.round), score: +f.score.toFixed(3) })),
  };
  if (faces.length) {
    const vector = await idModels.embed(await createImageBitmap(faceImg), alignmentPointsYunet(faces[0]));
    results.yunet.embeddingLength = vector.length;
  }
  idModels.close();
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
