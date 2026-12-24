// Roster photos on the exam page: a reference photo per candidate ID, so check-in can show
// it's the right person. The face is found and turned into an embedding here, in the admin's
// browser, with the same models the candidate's page uses; the server stores the photo (a
// crop around the face) and the embedding, and compares at check-in.
import { createFaceDetector } from "../detectors/face.js";
import { createVisionWorker } from "../detectors/vision.js";
import { alignmentPoints } from "../engine/face-id.js";
import { $, h, setText } from "../lib/dom.js";
import { formatDay } from "../lib/format.js";
import { ZipError, listZip } from "../lib/zip.js";
import { progressButton } from "../ui/progress.js";
import { adminFetch } from "./http.js";

const IMAGE = /\.(jpe?g|png|webp)$/i;
const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const MAX_SIDE = 1280;
const PHOTO_SIDE = 480;

let models = null; // loaded on first use: about 14 MB, cached by the browser after that

async function loadModels(onStatus) {
  if (!models) {
    onStatus("Loading the face models. This happens once…");
    models = (async () => {
      const rules = await adminFetch("/api/rules");
      const [face, vision] = await Promise.all([
        createFaceDetector({ mode: "IMAGE" }),
        (async () => {
          const worker = createVisionWorker(rules.detection, { yolo: false, faceId: true });
          await worker.loaded;
          return worker;
        })(),
      ]);
      return { face, vision };
    })();
    models.catch(() => { models = null; });
  }
  return models;
}

/** A square JPEG around the face. */
async function faceJpeg(bitmap, box) {
  const side = Math.min(Math.max(box.w * bitmap.width, box.h * bitmap.height) * 1.8, bitmap.width, bitmap.height);
  const x = Math.min(Math.max(box.cx * bitmap.width - side / 2, 0), bitmap.width - side);
  const y = Math.min(Math.max(box.cy * bitmap.height - side / 2, 0), bitmap.height - side);
  const out = Math.min(PHOTO_SIDE, Math.round(side));
  const canvas = new OffscreenCanvas(out, out);
  canvas.getContext("2d").drawImage(bitmap, x, y, side, side, 0, 0, out, out);
  return canvas.convertToBlob({ type: "image/jpeg", quality: 0.88 });
}

/** Find the one face in a photo: { embedding, jpeg }, or throws with a plain reason. */
async function prepare(blob, onStatus) {
  const { face, vision } = await loadModels(onStatus);
  let bitmap;
  try {
    const probe = await createImageBitmap(blob);
    const scale = Math.min(1, MAX_SIDE / Math.max(probe.width, probe.height));
    bitmap = scale < 1
      ? await createImageBitmap(probe, { resizeWidth: Math.round(probe.width * scale),
                                         resizeHeight: Math.round(probe.height * scale), resizeQuality: "high" })
      : probe;
    if (bitmap !== probe) probe.close();
  } catch {
    throw new Error("isn’t an image this browser can open");
  }
  const m = face.detect(bitmap);
  if (m.faces === 0) {
    bitmap.close();
    throw new Error("no face found: use a closer, face-on photo");
  }
  if (m.faces > 1) {
    bitmap.close();
    throw new Error("more than one face: use a photo of the candidate alone");
  }
  const jpeg = await faceJpeg(bitmap, m.box);
  const vector = await vision.embed(bitmap, alignmentPoints(m.landmarks, bitmap.width, bitmap.height));
  return { embedding: Array.from(vector, (v) => Math.round(v * 1e5) / 1e5), jpeg };
}

/** The roster section. `api` is the exam's admin API URL; `ask` the page's confirm dialog. */
export function initRoster({ api, ask, announce }) {
  const list = $("#roster-list");
  const status = $("#roster-status");
  const problems = $("#roster-problems");
  const singleForm = $("#roster-one");
  // The button that opens the file picker is also the bar: one step per photo stored.
  const manyButton = $("#roster-many-button");
  const manyProgress = progressButton(manyButton);
  let photos = [];
  let busy = false;

  function render() {
    setText($("#roster-count"), photos.length
      ? `${photos.length} ${photos.length === 1 ? "photo" : "photos"}`
      : "No roster photos yet. Without them, the identity check can only show that the same person took the whole exam.");
    list.replaceChildren(...photos.map((p) => h("li", { class: "roster-item" },
      h("img", { src: p.url, alt: `Roster photo for ${p.candidate_id}`, loading: "lazy", width: "96", height: "96" }),
      h("span", { class: "roster-item__id mono" }, p.candidate_id),
      h("span", { class: "roster-item__meta muted" }, `Added ${formatDay(p.uploaded_at)}`),
      h("button", { type: "button", class: "button button--quiet button--small", "aria-label": `Remove the roster photo for ${p.candidate_id}`,
                    onclick: () => remove(p) }, "Remove"))));
  }

  async function load() {
    try {
      const data = await adminFetch(`${api}/roster`);
      photos = data.photos;
      setText($("#roster-retention"), `Roster photos are deleted ${data.retention_days} days after they’re added, like session photos.`);
      render();
    } catch (err) {
      if (err.status !== 401) setText(status, `The roster photos didn’t load: ${err.message}`);
    }
  }

  function remove(p) {
    ask({
      title: `Remove the roster photo for ${p.candidate_id}?`,
      text: "Sessions already checked in keep their result. New check-ins for this ID won’t be compared with a roster photo.",
      yes: "Remove photo",
      no: "Keep it",
      run: async () => {
        await adminFetch(`${api}/roster/${p.id}`, { method: "DELETE" });
        photos = photos.filter((x) => x.id !== p.id);
        render();
        announce(`Removed the roster photo for ${p.candidate_id}.`);
      },
    });
  }

  async function upload(candidateId, blob) {
    const { embedding, jpeg } = await prepare(blob, (text) => setText(status, text));
    const form = new FormData();
    form.append("candidate_id", candidateId);
    form.append("embedding", JSON.stringify(embedding));
    form.append("photo", jpeg, "photo.jpg");
    const { photo } = await adminFetch(`${api}/roster`, { method: "POST", form });
    photos = [...photos.filter((x) => x.id !== photo.id && x.candidate_id.toUpperCase() !== photo.candidate_id.toUpperCase()), photo]
      .sort((a, b) => a.candidate_id.localeCompare(b.candidate_id));
  }

  /** Files from the picker: images named <candidate_id>.jpg, or ZIPs of them. */
  async function collect(files) {
    const items = [];
    const skipped = [];
    for (const file of files) {
      if (/\.zip$/i.test(file.name)) {
        try {
          for (const entry of listZip(await file.arrayBuffer())) {
            const base = entry.name.split("/").pop();
            if (entry.name.startsWith("__MACOSX/") || base.startsWith(".")) continue;
            if (!IMAGE.test(base)) skipped.push(`${base}: not a photo`);
            else if (entry.problem) skipped.push(`${base}: ${entry.problem}`);
            else items.push({ name: base, blob: async () => new Blob([await entry.read()]) });
          }
        } catch (err) {
          skipped.push(`${file.name}: ${err instanceof ZipError ? err.message : "couldn’t be read"}`);
        }
      } else if (IMAGE.test(file.name)) {
        items.push({ name: file.name, blob: async () => file });
      } else {
        skipped.push(`${file.name}: not a photo or a ZIP`);
      }
    }
    return { items, skipped };
  }

  async function addMany(files) {
    if (busy) return;
    busy = true;
    problems.replaceChildren();
    manyProgress.reset();
    await manyProgress.start();
    manyProgress.report(null); // until the models are in and the files are counted
    const { items, skipped } = await collect(files);
    const failed = [...skipped];
    let added = 0;
    for (const [i, item] of items.entries()) {
      const id = item.name.replace(IMAGE, "");
      if (i) manyProgress.report(i / items.length);
      setText(status, `Adding ${i + 1} of ${items.length}: ${id}`);
      if (!ID_PATTERN.test(id)) {
        failed.push(`${item.name}: name it after the candidate ID, like S-1001.jpg`);
        continue;
      }
      try {
        await upload(id, await item.blob());
        added += 1;
      } catch (err) {
        if (err.status === 401) return; // off to the sign-in page
        failed.push(`${item.name}: ${err.message}`);
      }
    }
    render();
    busy = false;
    manyProgress.report(1);
    await (added || !items.length ? manyProgress.finish(added ? "Done ✓ Add more" : "Choose photos or a ZIP") : manyProgress.fail("None of the photos worked."));
    const summary = `Added ${added} of ${items.length} ${items.length === 1 ? "photo" : "photos"}.`;
    setText(status, failed.length ? `${summary} ${failed.length} didn’t work:` : summary);
    problems.replaceChildren(...failed.map((text) => h("li", {}, text)));
    announce(summary);
  }

  singleForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    const id = $("#roster-id").value.trim();
    const file = $("#roster-file").files[0];
    setText($("#roster-id-error"), "");
    setText($("#roster-file-error"), "");
    if (!ID_PATTERN.test(id)) {
      setText($("#roster-id-error"), "Enter the candidate ID: letters, numbers, dots, dashes or underscores.");
      $("#roster-id").focus();
      return;
    }
    if (!file) {
      setText($("#roster-file-error"), "Choose a photo of the candidate.");
      $("#roster-file").focus();
      return;
    }
    busy = true;
    $("#roster-add").disabled = true;
    problems.replaceChildren();
    try {
      await upload(id, file);
      render();
      singleForm.reset();
      setText(status, `Added the roster photo for ${id}.`);
      announce(`Added the roster photo for ${id}.`);
    } catch (err) {
      if (err.status !== 401) setText($("#roster-file-error"), `That photo didn’t work: ${err.message}.`);
    } finally {
      busy = false;
      $("#roster-add").disabled = false;
    }
  });

  manyButton.addEventListener("click", () => { if (!busy) $("#roster-many").click(); });
  $("#roster-many").addEventListener("change", (event) => {
    const files = [...event.target.files];
    event.target.value = "";
    if (files.length) addMany(files);
  });

  load();
}
