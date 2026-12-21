// Candidate flow controller: details -> setup check -> identity -> calibrate -> exam -> done.
// One page, so the camera stream and the loaded models carry through every step.
import { CandidateApi, fetchRules } from "../lib/api.js";
import { $, $$, setText } from "../lib/dom.js";
import { formatMarks } from "../lib/format.js";
import { initCalibration } from "./calibrate.js";
import { createSystemCheck } from "./check.js";
import { initDetails } from "./details.js";
import { startExam } from "./exam.js";
import { initIdentity } from "./identity.js";
import { showStopped } from "./stopped.js";

const STEPS = ["details", "check", "identity", "calibrate", "exam"];
const LABELS = { details: "Your details", check: "Setup check", identity: "Identity",
                 calibrate: "Calibrate", exam: "Exam", stopped: "Exam stopped", done: "Finished" };
// Ended without a submit. A reviewer can resume it, so the page keeps the session and waits.
const STOPPED = ["auto_ended", "terminated"];

const DONE_TEXT = {
  submitted: "Your exam is submitted. Your reviewers have everything they need.",
  time_up: "Time ran out, so we submitted the answers you’d given. Your reviewers have everything they need.",
  closed: "This exam session has ended. If you didn’t expect that, contact whoever runs your exam.",
};

// identity: what the server says about the face check: "enroll" (check in first), "check"
// (compare during the exam) or "off" (no reference; nothing to compare with).
// startedBefore: the exam had started before this page loaded (a reload or a resume).
const ctx = { api: null, rules: null, proctor: null, stream: null, resuming: false,
              identity: "enroll", startedBefore: false };

function go(step) {
  const index = STEPS.includes(step) ? STEPS.indexOf(step) : STEPS.length;
  document.body.dataset.step = step;
  for (const section of $$("section.step")) section.hidden = section.dataset.step !== step;
  for (const li of $$("#steps li")) {
    const i = STEPS.indexOf(li.dataset.step);
    li.toggleAttribute("data-done", i < index);
    if (i === index) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  }
  setText($("#steps-compact"), STEPS.includes(step) ? `Step ${index + 1} of ${STEPS.length}: ${LABELS[step]}` : LABELS[step]);
  document.title = `${LABELS[step]} – IntelliProctor`;
  window.scrollTo(0, 0);
  $(`#step-${step} h1`)?.focus({ preventScroll: true });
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
      const next = ctx.identity === "enroll" ? startIdentity : startCalibration;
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
    onDone: ({ enrolled }) => {
      ctx.identity = enrolled ? "check" : "off";
      startCalibration(checks).catch(reportFailure);
    },
  });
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

// Sent only when the exam's settings show results to candidates.
function showResult(result) {
  $("#done-result").hidden = !result;
  if (!result) return;
  setText($("#done-percent"), `${formatMarks(result.percent)}%`);
  setText($("#done-of"), `${formatMarks(result.awarded)} of ${formatMarks(result.total)} marks`);
  setText($("#done-pass"), result.passed ? "You passed." : "You didn’t reach the pass mark.");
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

async function finish(reason, result) {
  stopMonitoring();
  if (reason === "closed") {
    const view = await stoppedView(ctx.api);
    if (view) {
      stopped(view);
      return;
    }
  }
  CandidateApi.clear();
  setText($("#done-title"), reason === "closed" ? "This session has ended." : "That’s it, you’re done.");
  setText($("#done-text"), DONE_TEXT[reason]);
  showResult(result);
  go("done");
}

function reportFailure(err) {
  console.error(err);
  setText($("#check-error"), "Something stopped the setup. Reload the page to try again; your details are kept.");
}

async function resume(restored) {
  // A refresh mid-flow keeps the session, but only while the server still has it open.
  try {
    const { status, resuming, identity } = await restored.heartbeat();
    ctx.resuming = Boolean(resuming);
    ctx.identity = identity || "off";
    ctx.startedBefore = ctx.identity !== "enroll";
    return status === "live" ? "live" : "ended";
  } catch (err) {
    return err.retryable ? "live" : null; // offline for a moment: keep it; revoked or deleted: start over
  }
}

async function init() {
  const restored = CandidateApi.restore();
  const state = restored && (await resume(restored));
  if (state === "live") {
    ctx.api = restored;
    startCheck();
    return;
  }
  if (state === "ended") {
    // Stopped by the server: back to the stopped screen, still waiting if a request is out.
    const view = await stoppedView(restored);
    if (view) {
      ctx.api = restored;
      stopped(view);
      return;
    }
  }
  CandidateApi.clear();
  initDetails({
    onCreated: (api) => {
      ctx.api = api;
      startCheck();
    },
  });
  // Fetch the rules while the candidate types; the check needs them.
  fetchRules().then((rules) => { ctx.rules = rules; }).catch(() => {});
}

init();
