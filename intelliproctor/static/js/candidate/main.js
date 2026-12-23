// Candidate flow controller: details (-> track) -> setup check -> identity (-> ID check) ->
// calibrate -> exam -> done. One page, so the camera stream and the loaded models carry
// through every step.
import { CandidateApi, fetchRules } from "../lib/api.js";
import { $, $$, setText } from "../lib/dom.js";
import { initCalibration } from "./calibrate.js";
import { createSystemCheck } from "./check.js";
import { initDetails } from "./details.js";
import { startExam } from "./exam.js";
import { initIdCheck } from "./idcheck.js";
import { initIdentity } from "./identity.js";
import { showStopped } from "./stopped.js";
import { chooseTrack } from "./track.js";

const ALL_STEPS = ["details", "check", "identity", "idcheck", "calibrate", "exam"];
const LABELS = { details: "Your details", track: "Choose your track", check: "Setup check",
                 identity: "Identity", idcheck: "ID check", calibrate: "Calibrate", exam: "Exam",
                 stopped: "Exam stopped", refused: "Check-in", done: "Finished" };
// Steps shown as part of another in the progress list.
const PART_OF = { track: "details", refused: "details" };
// Ended without a submit. A reviewer can resume it, so the page keeps the session and waits.
const STOPPED = ["auto_ended", "terminated"];

// Candidates never see marks: the result is emailed after review.
const emailed = (email) => `Your result will be emailed to ${email || "you"} after review.`;
const DONE_TEXT = {
  submitted: (email) => emailed(email),
  time_up: (email) => `Time ran out, so we submitted the answers you’d given. ${emailed(email)}`,
  closed: () => "This exam session has ended. If you didn’t expect that, contact whoever runs your exam.",
};

// identity: what the server says about the face check: "enroll" (check in first), "check"
// (compare during the exam) or "off" (no reference; nothing to compare with).
// startedBefore: the exam had started before this page loaded (a reload or a resume).
// idCheck: the drive asks for an ID ("capture", "waiting" or "done"), or null if it doesn't.
const ctx = { api: null, rules: null, proctor: null, stream: null, resuming: false,
              identity: "enroll", startedBefore: false, idCheck: null };

/** The steps this candidate goes through: the ID check only where the drive asks for it. */
const steps = () => ALL_STEPS.filter((s) => s !== "idcheck" || ctx.idCheck);

function go(step) {
  const STEPS = steps();
  const shown = PART_OF[step] || step;
  const index = STEPS.includes(shown) ? STEPS.indexOf(shown) : STEPS.length;
  document.body.dataset.step = step;
  for (const section of $$("section.step")) section.hidden = section.dataset.step !== step;
  for (const li of $$("#steps li")) {
    const i = STEPS.indexOf(li.dataset.step);
    li.hidden = i < 0;
    if (i >= 0) setText(li.querySelector(".steps__n"), String(i + 1));
    li.toggleAttribute("data-done", i >= 0 && i < index);
    if (i === index) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  }
  setText($("#steps-compact"), STEPS.includes(shown) ? `Step ${index + 1} of ${STEPS.length}: ${LABELS[step]}` : LABELS[step]);
  document.title = `${LABELS[step]} – IntelliProctor`;
  window.scrollTo(0, 0);
  $(`#step-${step} h1`)?.focus({ preventScroll: true });
}

/** In drives where candidates pick a track, they do it before the setup check. */
async function pickTrackThenCheck() {
  if (ctx.api.saved.chooseTrack) {
    go("track");
    await chooseTrack({ api: ctx.api });
  }
  startCheck();
}

async function startCheck() {
  go("check");
  try {
    ctx.rules ||= await fetchRules();
  } catch {
    setText($("#check-error"), "Can’t reach the exam server. Check your internet connection, then reload the page.");
    return;
  }
  const check = createSystemCheck({
    rules: ctx.rules,
    onReady: ({ proctor, stream, checks }) => {
      ctx.proctor = proctor;
      ctx.stream = stream;
      // Waiting for a reviewer to decide on the ID: back to the waiting screen, face kept.
      const next = ctx.identity !== "enroll" ? startCalibration
        : ctx.idCheck === "waiting" ? startIdCheck : startIdentity;
      next(checks).catch(reportFailure);
    },
  });
  check.start();
}

async function startIdentity(checks) {
  go("identity");
  await ctx.proctor.attachVideo($("#identity-video"));
  initIdentity({
    proctor: ctx.proctor,
    rules: ctx.rules,
    api: ctx.api,
    idCheck: Boolean(ctx.idCheck),
    onDone: ({ enrolled }) => {
      ctx.identity = enrolled ? "check" : "off";
      (ctx.idCheck ? startIdCheck : startCalibration)(checks).catch(reportFailure);
    },
  });
}

async function startIdCheck(checks) {
  go("idcheck");
  const video = $("#idcheck-video");
  await ctx.proctor.attachVideo(video);
  const step = initIdCheck({
    proctor: ctx.proctor,
    rules: ctx.rules,
    api: ctx.api,
    video,
    onDone: () => {
      ctx.idCheck = "done";
      if (ctx.identity === "enroll") ctx.identity = "check"; // back from waiting after a reload
      startCalibration(checks).catch(reportFailure);
    },
    onRejected: (message) => notConfirmed(message),
  });
  step.start(await ctx.api.idCheckState());
}

/** A reviewer rejected the ID: the session is over, and the candidate is told why. */
function notConfirmed(message) {
  stopMonitoring();
  CandidateApi.clear();
  setText($("#done-title"), "We couldn’t confirm your ID.");
  setText($("#done-text"), message || "Contact the drive’s organisers if you think this is a mistake.");
  go("done");
}

/** What the exam's face comparison starts with: none, or a check now after a resume/reload. */
function identityStart() {
  if (ctx.identity !== "check") return null;
  return { trigger: !ctx.startedBefore ? null : ctx.resuming ? "resume" : "rejoin" };
}

async function startCalibration(checks) {
  go("calibrate");
  await ctx.proctor.attachVideo($("#calibrate-video"));
  initCalibration({
    proctor: ctx.proctor,
    rules: ctx.rules,
    exam: ctx.api.exam,
    resuming: ctx.resuming, // back after an emergency resume
    onStart: async (baseline) => {
      const times = await ctx.api.start(baseline, checks);
      go("exam");
      await ctx.proctor.attachVideo($("#exam-camera")); // not shown: see .camera-feed
      startExam({ api: ctx.api, proctor: ctx.proctor, times, onDone: finish,
                  identity: identityStart() });
    },
  });
}

function stopMonitoring() {
  ctx.stream?.getTracks().forEach((track) => track.stop());
  ctx.proctor?.close();
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
}

/** The server's view of a session that ended without a submit, or null if it can't say. */
async function stoppedView(api) {
  try {
    const view = await api.emergency();
    return STOPPED.includes(view.status) || view.resuming ? view : null;
  } catch {
    return null;
  }
}

function stopped(view) {
  go("stopped");
  // The session stays in this tab, so the candidate can ask to continue and wait for the answer.
  showStopped({
    api: ctx.api,
    view,
    onResumed: () => window.location.reload(),
    onLeave: () => {
      CandidateApi.clear();
      window.location.reload();
    },
  });
}

async function finish(reason) {
  stopMonitoring();
  if (reason === "closed") {
    const view = await stoppedView(ctx.api);
    if (view) {
      stopped(view);
      return;
    }
  }
  const { email } = ctx.api.saved;
  CandidateApi.clear();
  setText($("#done-title"), reason === "closed" ? "This session has ended." : "Submitted.");
  setText($("#done-text"), DONE_TEXT[reason](email));
  go("done");
}

function reportFailure(err) {
  console.error(err);
  setText($("#check-error"), "Something stopped the setup. Reload the page to try again; your details are kept.");
}

async function resume(restored) {
  // A refresh mid-flow keeps the session, but only while the server still has it open.
  try {
    const { status, resuming, identity, choose_track: chooseTrackNow, id_check: idCheck } =
      await restored.heartbeat();
    restored.save({ chooseTrack: Boolean(chooseTrackNow) });
    ctx.resuming = Boolean(resuming);
    ctx.identity = identity || "off";
    ctx.idCheck = idCheck || null; // only while checking in, on drives that ask for an ID
    ctx.startedBefore = ctx.identity !== "enroll";
    return status === "live" ? "live" : "ended";
  } catch (err) {
    return err.retryable ? "live" : null; // offline for a moment: keep it; revoked or deleted: start over
  }
}

/** Back into a session this browser already had. False when there's nothing to go back to. */
async function comeBack(api) {
  const state = await resume(api);
  if (state === "live") {
    ctx.api = api;
    pickTrackThenCheck().catch(reportFailure);
    return true;
  }
  if (state === "ended") {
    // Stopped by the server: back to the stopped screen, still waiting if a request is out.
    const view = await stoppedView(api);
    if (view) {
      ctx.api = api;
      stopped(view);
      return true;
    }
  }
  CandidateApi.clear();
  return false;
}

/** Turned away at check-in: held for review or blocked (with a reference), or already done. */
function refused(err) {
  const { reference } = err.body || {};
  if (reference) {
    setText($("#refused-title"), "You can’t take this exam right now.");
    setText($("#refused-text"), "Your previous attempt is being reviewed. Contact the exam admin.");
  } else {
    setText($("#refused-title"), "You’ve already completed this exam.");
    setText($("#refused-text"), "If you think that’s a mistake, contact whoever runs your exam.");
  }
  $("#refused-reference").hidden = !reference;
  setText($("#refused-code"), reference || "");
  go("refused");
}

async function init() {
  const restored = CandidateApi.restore();
  if (restored && await comeBack(restored)) return;
  $("#refused-back").addEventListener("click", () => go("details"));
  initDetails({
    onRefused: refused,
    onCreated: async (api) => {
      if (api.resumed) { // they closed the tab and checked in again
        await comeBack(api);
        return;
      }
      ctx.api = api;
      ctx.idCheck = api.saved.idCheck ? "capture" : null;
      pickTrackThenCheck().catch(reportFailure);
    },
  });
  // Fetch the rules while the candidate types; the check needs them.
  fetchRules().then((rules) => { ctx.rules = rules; }).catch(() => {});
}

init();
