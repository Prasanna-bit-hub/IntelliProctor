// ID check step: choose the document, photograph it close up, then hold it beside your face.
// Photos come from the live camera only. The browser checks each photo is usable (sharp, no
// glare, a face on the card, big enough) and embeds the faces; the server decides, and only
// ever answers carry on, try again, wait for a person, or stop.
import {
  cardProblems, glareFraction, guideRect, laplacianVariance, largestFace, toGray, togetherFaces,
} from "../engine/id-card.js";
import { $, $$, h, setText } from "../lib/dom.js";
import { roundVector } from "../proctor.js";

const HINTS = {
  blurry: "Too blurry: hold the card still.",
  glare: "Glare on the card: tilt it slightly away from the light.",
  no_face: "We can’t see the photo on your card. Fill the frame with it, photo side to the camera.",
  too_far: "Bring the card closer, so it fills the frame.",
  together: "We need your face and the photo on your ID in view. Hold the ID beside your face.",
};
const CAPTION = {
  card: "Hold your ID inside the frame",
  together: "Hold your ID beside your face",
  sending: "Checking your ID…",
  wait: "Waiting for a reviewer",
};
const POLL_MS = 4000;
const HINT_MS = 900;

/** Canvas of a video's current frame at its own size (not mirrored, so text reads right). */
function grabFrame(video) {
  const canvas = document.createElement("canvas");
  canvas.width = video.videoWidth;
  canvas.height = video.videoHeight;
  canvas.getContext("2d").drawImage(video, 0, 0);
  return canvas;
}

const toJpeg = (canvas, quality = 0.88) =>
  new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));

/**
 * Runs the step. onDone() when the exam may go on; onRejected(message) when it may not.
 * `start` is the server's view of the check (from GET id-check).
 */
export function initIdCheck({ proctor, rules, api, video, onDone, onRejected }) {
  const s = rules.identity.id_card;
  const viewfinder = $("#idcheck-viewfinder");
  const guide = $("#idcheck-card-guide");
  const caption = $("#idcheck-caption");
  const status = $("#idcheck-status");
  const take = $("#idcheck-take");
  const unreadableButton = $("#idcheck-unreadable");
  const masked = $("#idcheck-masked");

  let stage = "card"; // card | together | sending | wait
  let card = null; // { blob, embedding } or { blob, unreadable: true }
  let refused = 0;
  let lastRefused = null; // the last close-up the checks turned down, for "send it anyway"
  let hintTimer = 0;
  let pollTimer = 0;
  let busy = false;
  let ended = false;

  function setStage(next) {
    stage = next;
    viewfinder.dataset.stage = next;
    setText(caption, CAPTION[next]);
    $("#idcheck-capture").hidden = next === "wait";
    $("#idcheck-wait").hidden = next !== "wait";
    setText(take, next === "together" ? "Take photo of you with your ID" : "Take photo of your ID");
    take.disabled = next === "sending";
    clearTimeout(hintTimer);
    if (next === "card") hintTimer = setTimeout(liveHint, HINT_MS);
  }

  function mark(step, state) {
    const item = $(`#idcheck-steps [data-check="${step}"]`);
    item.dataset.state = state;
    setText(item.querySelector("[data-sr]"), state === "pass" ? "done" : "waiting");
  }

  // ---------------------------------------------------------------- the guide on screen

  /** Place the card guide over exactly the part of the frame that will be cropped. The video
   * is shown with object-fit: cover, so work out how the frame sits in the box. */
  function placeGuide() {
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    const box = viewfinder.getBoundingClientRect();
    if (!vw || !vh || !box.width) return;
    const scale = Math.max(box.width / vw, box.height / vh);
    const offX = (box.width - vw * scale) / 2;
    const offY = (box.height - vh * scale) / 2;
    const g = guideRect(vw, vh, s.guide_width);
    guide.style.left = `${((offX + g.x * scale) / box.width) * 100}%`;
    guide.style.top = `${((offY + g.y * scale) / box.height) * 100}%`;
    guide.style.width = `${((g.w * scale) / box.width) * 100}%`;
    guide.style.height = `${((g.h * scale) / box.height) * 100}%`;
  }

  // ---------------------------------------------------------------- the close-up

  /** The guide's part of the current frame, and what's wrong with it, if anything. */
  async function measureCard() {
    const frame = grabFrame(video);
    const g = guideRect(frame.width, frame.height, s.guide_width);
    const crop = document.createElement("canvas");
    crop.width = g.w;
    crop.height = g.h;
    crop.getContext("2d").drawImage(frame, g.x, g.y, g.w, g.h, 0, 0, g.w, g.h);
    const mw = s.metric_width;
    const mh = Math.max(1, Math.round((g.h * mw) / g.w));
    const small = document.createElement("canvas");
    small.width = mw;
    small.height = mh;
    const sctx = small.getContext("2d", { willReadFrequently: true });
    sctx.imageSmoothingQuality = "high";
    sctx.drawImage(crop, 0, 0, mw, mh);
    const gray = toGray(sctx.getImageData(0, 0, mw, mh).data);
    const faces = await proctor.findFaces(await createImageBitmap(crop), s.face_score);
    const problems = cardProblems({ sharpness: laplacianVariance(gray, mw, mh),
                                    glare: glareFraction(gray, s.glare_level),
                                    faces, cropHeight: g.h }, s);
    return { crop, faces, problems };
  }

  async function liveHint() {
    if (stage !== "card" || busy || ended || !video.videoWidth) {
      if (stage === "card" && !ended) hintTimer = setTimeout(liveHint, HINT_MS);
      return;
    }
    try {
      const { problems } = await measureCard();
      if (stage !== "card") return;
      viewfinder.dataset.guide = problems.length ? "idle" : "ok";
      setText(caption, problems.length ? HINTS[problems[0]] : "Looks good. Take the photo.");
    } catch (err) {
      console.warn("ID hint failed", err);
    }
    if (stage === "card" && !ended) hintTimer = setTimeout(liveHint, HINT_MS);
  }

  async function takeCard() {
    const { crop, faces, problems } = await measureCard();
    if (problems.length) {
      refused += 1;
      lastRefused = crop;
      setText(status, HINTS[problems[0]]);
      // After the allowed tries a face that won't read goes to a person instead.
      unreadableButton.hidden = refused < s.max_tries;
      return;
    }
    const embedding = roundVector(await proctor.embedFace(await createImageBitmap(crop), largestFace(faces)));
    card = { blob: await toJpeg(crop), embedding };
    showPreview("#idcheck-card-preview", card.blob);
    mark("card", "pass");
    setText(status, "");
    unreadableButton.hidden = true;
    setStage("together");
  }

  async function sendUnreadable() {
    if (!lastRefused || busy) return;
    card = { blob: await toJpeg(lastRefused), unreadable: true };
    showPreview("#idcheck-card-preview", card.blob);
    mark("card", "pass");
    setText(status, "");
    unreadableButton.hidden = true;
    setStage("together");
  }

  function showPreview(selector, blob) {
    const img = $(selector);
    if (img.src) URL.revokeObjectURL(img.src);
    img.src = URL.createObjectURL(blob);
    img.hidden = false;
    $("#idcheck-shots").hidden = false;
  }

  // ---------------------------------------------------------------- beside the face

  async function takeTogether() {
    const frame = grabFrame(video);
    const faces = await proctor.findFaces(await createImageBitmap(frame), s.face_score);
    const pair = togetherFaces(faces);
    if (!pair) {
      setText(status, HINTS.together);
      return;
    }
    const live = roundVector(await proctor.embedFace(await createImageBitmap(frame), pair.live));
    const together = await toJpeg(frame, 0.85);
    showPreview("#idcheck-together-preview", together);
    mark("together", "pass");
    setStage("sending");
    setText(status, "Checking your ID…");
    await api.idCheckPhoto("card", card.blob);
    await api.idCheckPhoto("together", together);
    const attempt = { document: chosenDocument(), together_embedding: live };
    if (attempt.document === "aadhaar") attempt.masked_confirmed = masked.checked;
    if (card.unreadable) attempt.unreadable = true;
    else attempt.card_embedding = card.embedding;
    show(await api.idCheckSubmit(attempt));
  }

  // ---------------------------------------------------------------- the server's answer

  function show(view) {
    if (ended) return;
    clearTimeout(pollTimer);
    if (view.state === "done") {
      finish();
      onDone();
      return;
    }
    if (view.state === "rejected") {
      finish();
      onRejected(view.message);
      return;
    }
    if (view.state === "waiting") {
      setStage("wait");
      setText(status, "");
      pollTimer = setTimeout(poll, POLL_MS);
      return;
    }
    // Try again: back to the close-up, with what to change.
    card = null;
    refused = 0;
    unreadableButton.hidden = true;
    mark("card", "pending");
    mark("together", "pending");
    renderDocuments(view.documents);
    setText(status, view.message || "");
    setStage("card");
  }

  async function poll() {
    try {
      show(await api.idCheckState());
    } catch (err) {
      if (err.code === "session_closed") {
        finish();
        onRejected();
        return;
      }
      pollTimer = setTimeout(poll, POLL_MS); // a blip in the connection: keep waiting
    }
  }

  function finish() {
    ended = true;
    clearTimeout(hintTimer);
    clearTimeout(pollTimer);
    window.removeEventListener("resize", placeGuide);
  }

  // ---------------------------------------------------------------- the document

  let documents = [];
  function renderDocuments(list) {
    if (!list || JSON.stringify(list) === JSON.stringify(documents)) return;
    documents = list;
    const current = chosenDocument() || (list.find((d) => d.kind === "college_id") || list[0]).kind;
    const option = (d) => h("label", { class: "id-doc" },
      h("input", { type: "radio", name: "id-document", value: d.kind,
                   checked: d.kind === current ? "" : null, onchange: documentChanged }),
      h("span", null, d.label));
    const college = list.filter((d) => d.kind === "college_id");
    const others = list.filter((d) => d.kind !== "college_id");
    // The college ID first, since campus drives use it; the rest under "No college ID?".
    $("#idcheck-doc-main").replaceChildren(...(college.length ? college : others).map(option));
    $("#idcheck-doc-others").replaceChildren(...(college.length ? others : []).map(option));
    $("#idcheck-doc-more").hidden = !college.length || !others.length;
    if (current !== "college_id" && college.length) $("#idcheck-doc-more").open = true;
    documentChanged();
  }

  function chosenDocument() {
    return $$('input[name="id-document"]').find((r) => r.checked)?.value || null;
  }

  function documentChanged() {
    $("#idcheck-aadhaar").hidden = chosenDocument() !== "aadhaar";
  }

  // ---------------------------------------------------------------- wiring

  take.addEventListener("click", async () => {
    if (busy || ended) return;
    if (chosenDocument() === "aadhaar" && !masked.checked) {
      setText(status, "Tick the box to confirm your Aadhaar number is masked.");
      masked.focus();
      return;
    }
    busy = true;
    take.disabled = true;
    try {
      if (stage === "card") await takeCard();
      else if (stage === "together") await takeTogether();
    } catch (err) {
      console.warn("ID check failed", err.code || err);
      if (err.code === "photos_missing" || err.code === "id_check_not_open") {
        poll();
      } else {
        setText(status, err.message && err.status === 400 ? err.message
          : "That didn’t go through. Check your connection, then try again.");
        if (stage === "sending") setStage("together");
      }
    } finally {
      busy = false;
      if (stage !== "sending" && stage !== "wait") take.disabled = false;
    }
  });
  unreadableButton.addEventListener("click", () => sendUnreadable());
  video.addEventListener("loadedmetadata", placeGuide);
  window.addEventListener("resize", placeGuide);
  placeGuide();

  return {
    /** Begin from the server's view (capture, waiting, done or rejected). */
    start(view) {
      setStage(view.state === "waiting" ? "wait" : "card");
      show(view);
    },
    stop: finish,
  };
}
