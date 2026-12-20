// Candidate flow controller: details -> setup check -> calibrate -> exam -> done.
// One page, so the camera stream and the loaded models carry through every step.
import { CandidateApi, fetchRules } from "../lib/api.js";
import { $, $$, setText } from "../lib/dom.js";
import { formatMarks } from "../lib/format.js";
import { initCalibration } from "./calibrate.js";
import { createSystemCheck } from "./check.js";
import { initDetails } from "./details.js";
import { startExam } from "./exam.js";

const STEPS = ["details", "check", "calibrate", "exam"];
const LABELS = { details: "Your details", check: "Setup check", calibrate: "Calibrate", exam: "Exam" };

const DONE_TEXT = {
  submitted: "Your exam is submitted. Your reviewers have everything they need.",
  time_up: "Time ran out, so we submitted the answers you’d given. Your reviewers have everything they need.",
  closed: "This exam session was ended before you submitted it. If you didn’t expect that, contact whoever runs your exam.",
};

const ctx = { api: null, rules: null, proctor: null, stream: null };

function go(step) {
  const index = step === "done" ? STEPS.length : STEPS.indexOf(step);
  document.body.dataset.step = step;
  for (const section of $$("section.step")) section.hidden = section.dataset.step !== step;
  for (const li of $$("#steps li")) {
    const i = STEPS.indexOf(li.dataset.step);
    li.toggleAttribute("data-done", i < index);
    if (i === index) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  }
  setText($("#steps-compact"), step === "done" ? "Finished" : `Step ${index + 1} of ${STEPS.length}: ${LABELS[step]}`);
  document.title = `${LABELS[step] || "Finished"} – IntelliProctor`;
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
      startCalibration(checks).catch(reportFailure);
    },
  });
  check.start();
}

async function startCalibration(checks) {
  go("calibrate");
  await ctx.proctor.attachVideo($("#calibrate-video"));
  initCalibration({
    proctor: ctx.proctor,
    rules: ctx.rules,
    exam: ctx.api.exam,
    onStart: async (baseline) => {
      const times = await ctx.api.start(baseline, checks);
      go("exam");
      await ctx.proctor.attachVideo($("#selfview"));
      startExam({ api: ctx.api, proctor: ctx.proctor, times, onDone: finish });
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

function finish(reason, result) {
  CandidateApi.clear();
  ctx.stream?.getTracks().forEach((track) => track.stop());
  ctx.proctor?.close();
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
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
    const { status } = await restored.heartbeat();
    return status === "live";
  } catch (err) {
    return err.retryable; // offline for a moment: keep it; revoked or deleted: start over
  }
}

async function init() {
  const restored = CandidateApi.restore();
  if (restored && (await resume(restored))) {
    ctx.api = restored;
    startCheck();
    return;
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
