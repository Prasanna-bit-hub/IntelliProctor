// Step 3: identity. A liveness check (blink twice, turn left, turn right), then three good
// frames become the check-in reference, plus a check-in photo and an optional ID photo.
// The page only measures: the server judges liveness, holds the threshold and decides.
// Embeddings go to the server and nowhere else: never into storage, the URL or the console.
import { LIVENESS_STEPS, LivenessCheck } from "../engine/face-id.js";
import { $, $$, setText } from "../lib/dom.js";
import { bitmapJpeg, roundVector } from "../proctor.js";

const SR_STATE = { pending: "waiting", running: "now", pass: "done", fail: "not done" };
const PROMPT = {
  blink: "Blink twice",
  turn: "Turn your head to the left",
  turn_back: "Now turn it to the right",
  center: "Look straight at the camera",
};
const TICK_MS = 66;
const CAPTURE_GAP_MS = 300;
const CAPTURE_TIMEOUT_MS = 15000;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** A square around the face, padded, in pixels of the bitmap. */
function faceCrop(box, width, height) {
  const side = Math.min(Math.max(box.w * width, box.h * height) * 1.8, width, height);
  const x = Math.min(Math.max(box.cx * width - side / 2, 0), width - side);
  const y = Math.min(Math.max(box.cy * height - side / 2, 0), height - side);
  return [x, y, side, side];
}

/** Runs until the candidate continues. onDone({ enrolled }) when they do. With idCheck the
 * ID check step follows, so the optional ID photo isn't offered here. */
export function initIdentity({ proctor, rules, api, onDone, idCheck = false }) {
  const settings = rules.identity;
  const live = settings.liveness;
  const viewfinder = $("#identity-viewfinder");
  const caption = $("#identity-caption");
  const status = $("#identity-status");
  const begin = $("#identity-begin");
  const retry = $("#identity-retry");
  const anyway = $("#identity-anyway");
  const items = Object.fromEntries($$("#identity-steps .check-item").map((li) => [li.dataset.check, li]));
  let running = false;
  let enrolled = false;
  let livenessPassed = false;
  let missedCaptures = 0;

  function mark(step, state) {
    const li = items[step];
    li.dataset.state = state;
    setText(li.querySelector("[data-sr]"), SR_STATE[state]);
  }

  function showStep(step) {
    const at = LIVENESS_STEPS.indexOf(step);
    LIVENESS_STEPS.forEach((s, i) => mark(s, i < at ? "pass" : i === at ? "running" : "pending"));
    setText(caption, PROMPT[step] ?? "");
  }

  /** Stop and say why. `skipLabel` names what the second button does, when it's offered. */
  function idle(message, { canRetry = true, skipLabel = null } = {}) {
    running = false;
    viewfinder.dataset.guide = "idle";
    setText(status, message);
    begin.hidden = true;
    retry.hidden = !canRetry;
    anyway.hidden = !skipLabel;
    if (skipLabel) setText(anyway, skipLabel);
    (canRetry ? retry : anyway).focus();
  }

  // ------------------------------------------------------------------ liveness

  async function liveness() {
    const check = new LivenessCheck(live, performance.now());
    showStep(check.step);
    while (!check.done && !check.timedOut(performance.now())) {
      const m = proctor.measureFace();
      if (m) {
        const before = check.step;
        check.update(performance.now(), m);
        if (check.step !== before) showStep(check.step);
        viewfinder.dataset.guide = m.faces === 1 ? "ok" : "adjust";
      }
      await sleep(TICK_MS);
    }
    if (check.done) LIVENESS_STEPS.forEach((s) => mark(s, "pass"));
    else mark(check.step, "fail");
    return api.identityLiveness(check.report(performance.now()));
  }

  // ------------------------------------------------------------------ capture

  /** Three good frames, spaced out: their embeddings and a check-in photo of the first. */
  async function capture() {
    setText(caption, "Hold still, looking at the camera");
    setText(status, "Taking your check-in photo…");
    const vectors = [];
    let photo = null;
    const until = performance.now() + CAPTURE_TIMEOUT_MS;
    while (vectors.length < settings.enroll_frames && performance.now() < until) {
      const grabbed = await proctor.grabFace();
      const m = grabbed?.m;
      // The same angle the checks during the exam accept, so a camera off to one side works.
      const good = m && Math.abs(m.pose?.yaw ?? 90) <= settings.max_yaw_deg && m.blink < live.blink_open
        && m.box.w >= settings.min_face_width;
      if (!good) {
        grabbed?.bitmap.close();
        await sleep(TICK_MS);
        continue;
      }
      const { bitmap } = grabbed;
      if (!photo) {
        photo = await bitmapJpeg(bitmap, { maxWidth: 480, quality: 0.85,
                                           box: faceCrop(m.box, bitmap.width, bitmap.height) });
      }
      vectors.push(roundVector(await proctor.embed(grabbed)));
      await sleep(CAPTURE_GAP_MS);
    }
    return vectors.length >= settings.enroll_frames ? { vectors, photo } : null;
  }

  // ------------------------------------------------------------------ flow

  async function run({ skipLiveness = false } = {}) {
    if (running) return;
    running = true;
    begin.hidden = retry.hidden = anyway.hidden = true;
    setText(status, "");
    try {
      if (!skipLiveness) {
        setText(status, "Follow the steps on the left.");
        const verdict = await liveness();
        livenessPassed = verdict.passed;
        if (!verdict.passed) {
          setText(caption, "");
          retry.onclick = () => run();
          anyway.onclick = () => run({ skipLiveness: true });
          if (verdict.attempts_left > 0) {
            idle(`That didn’t work. Make sure only you are in view and the room is bright, then try again. ${verdict.attempts_left} ${verdict.attempts_left === 1 ? "try" : "tries"} left.`);
          } else {
            idle("That didn’t work, so your reviewers will check your photo by hand instead. You can still take the exam.",
                 { canRetry: false, skipLabel: "Take my check-in photo" });
          }
          return;
        }
      }
      const shot = await capture();
      if (!shot) {
        missedCaptures += 1;
        // Not stuck for good: going on without a reference shows "Identity not checked".
        idle("We couldn’t get a clear look at your face. Face the camera with your eyes open, then try again.",
             { skipLabel: missedCaptures >= 2 ? "Continue without a check-in photo" : null });
        retry.onclick = () => run({ skipLiveness: true });
        anyway.onclick = () => onDone({ enrolled: false });
        return;
      }
      await api.identityEnroll(shot.vectors);
      enrolled = true;
      if (shot.photo) await api.identityPhoto("checkin", shot.photo).catch(() => {});
      finishCheck();
    } catch (err) {
      if (err.code === "frames_disagree") {
        idle("Someone else came into view while we took your photo. Make sure only you are in view, then try again.");
        retry.onclick = () => run({ skipLiveness: true });
      } else if (err.code === "liveness_required") {
        idle("That took too long. Let’s do the check again.");
        retry.onclick = () => run();
      } else if (err.code === "enrollment_closed") {
        onDone({ enrolled: false }); // the exam already started (another tab): carry on
      } else {
        console.warn("identity check failed", err.code || err);
        idle("Something went wrong saving your check-in. Check your connection, then try again.");
        retry.onclick = () => run();
      }
    }
  }

  function finishCheck() {
    running = false;
    if (livenessPassed) LIVENESS_STEPS.forEach((s) => mark(s, "pass")); // else they stay as they were
    viewfinder.dataset.guide = "ok";
    setText(caption, "Checked in");
    setText(status, livenessPassed ? "Done. Your check-in photo is saved."
      : "Your check-in photo is saved. Your reviewers will compare it with you by hand.");
    retry.hidden = anyway.hidden = true;
    $("#identity-card-optional").hidden = idCheck;
    setText($("#identity-continue"), idCheck ? "Continue to the ID check" : "Continue to calibration");
    $("#identity-card").hidden = false;
    $("#identity-continue").focus();
  }

  // ------------------------------------------------------------------ ID card (optional)

  const cardStatus = $("#identity-card-status");
  const cardTake = $("#identity-card-take");
  cardTake.addEventListener("click", async () => {
    cardTake.disabled = true;
    setText(cardStatus, "Taking the photo…");
    try {
      const bitmap = await createImageBitmap(proctor.video);
      const blob = await bitmapJpeg(bitmap, { maxWidth: 960, quality: 0.85 });
      bitmap.close();
      await api.identityPhoto("id_card", blob);
      const preview = $("#identity-card-preview");
      if (preview.src) URL.revokeObjectURL(preview.src);
      preview.src = URL.createObjectURL(blob);
      preview.hidden = false;
      setText(cardTake, "Retake ID photo");
      setText(cardStatus, "Saved. Check the name and photo on the card can be read; retake it if not.");
    } catch (err) {
      console.warn("ID photo failed", err.code || err);
      setText(cardStatus, "That photo didn’t save. Try again, or continue without it.");
    } finally {
      cardTake.disabled = false;
    }
  });

  begin.addEventListener("click", () => run());
  retry.onclick = () => run();
  anyway.onclick = () => run({ skipLiveness: true });
  $("#identity-continue").addEventListener("click", () => onDone({ enrolled }));
  begin.hidden = false;
  begin.focus();
}
