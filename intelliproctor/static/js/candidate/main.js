// Candidate flow controller: details -> setup check -> calibrate -> exam.
// One page, so the camera stream and the loaded models carry through every step.
import { CandidateApi, fetchRules } from "../lib/api.js";
import { $, $$, setText } from "../lib/dom.js";
import { createSystemCheck } from "./check.js";
import { initDetails } from "./details.js";

const STEPS = ["details", "check", "calibrate", "exam"];
const LABELS = { details: "Your details", check: "Setup check", calibrate: "Calibrate", exam: "Exam" };

const ctx = { api: null, rules: null, proctor: null, stream: null };

function go(step) {
  const index = STEPS.indexOf(step);
  for (const section of $$("section.step")) section.hidden = section.dataset.step !== step;
  for (const li of $$("#steps li")) {
    const i = STEPS.indexOf(li.dataset.step);
    li.toggleAttribute("data-done", i < index);
    if (i === index) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  }
  setText($("#steps-compact"), `Step ${index + 1} of ${STEPS.length}: ${LABELS[step]}`);
  document.title = `${LABELS[step]} – IntelliProctor`;
  window.scrollTo(0, 0);
  $(`#step-${step} h1`)?.focus({ preventScroll: true });
}

async function startCheck() {
  go("check");
  if (!ctx.rules) ctx.rules = await fetchRules();
  const check = createSystemCheck({
    rules: ctx.rules,
    onReady: ({ proctor, stream }) => {
      ctx.proctor = proctor;
      ctx.stream = stream;
      go("calibrate");
    },
  });
  check.start();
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
