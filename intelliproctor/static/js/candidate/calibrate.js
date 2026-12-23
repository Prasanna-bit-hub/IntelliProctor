// Step 3: capture the candidate's neutral pose, gaze and room noise while they look at a dot.
// Everyone sits differently, so "looking away" is measured from this baseline.
import { $, setText } from "../lib/dom.js";
import { initMagnetic } from "../ui/magnetic.js";

const PROBLEM = {
  unseen: "We lost sight of your face. Sit facing the camera, then try again.",
  turned: "Your head was turned to the side. Turn your chair to face the screen, then try again.",
};

/** Runs until the candidate starts the exam. onStart(baseline) may reject to show an error. */
export function initCalibration({ proctor, rules, exam, resuming = false, onStart }) {
  const label = resuming ? "Continue exam" : "Start exam";
  const target = $("#calibrate-target");
  const ring = $("#calibrate-ring");
  const text = $("#calibrate-text");
  const title = $("#calibrate-title");
  const begin = $("#calibrate-begin");
  const start = $("#calibrate-start");
  const startLabel = $("#calibrate-start-label");
  const letGo = initMagnetic(start);
  const problem = $("#calibrate-error");
  const length = ring.getTotalLength();
  ring.style.strokeDasharray = `${length}`;

  const progress = (f) => { ring.style.strokeDashoffset = `${length * (1 - f)}`; };

  async function run() {
    begin.hidden = true;
    setText(problem, "");
    setText(title, "Look at the dot");
    setText(text, "Keep your head still. This takes three seconds.");
    target.dataset.state = "running";
    progress(0);
    const { duration_ms: ms, max_yaw_deg: maxYaw } = rules.calibration;
    const [baseline] = await Promise.all([
      proctor.calibrate(ms, progress),
      proctor.audio?.calibrate(ms).catch(() => null),
    ]);
    const issue = !baseline ? "unseen" : Math.abs(baseline.yaw) > maxYaw ? "turned" : null;
    if (issue) {
      target.dataset.state = "idle";
      progress(0);
      setText(title, "Let’s try that again");
      setText(text, "Sit the way you’ll sit during the exam, then look at the dot.");
      setText(problem, PROBLEM[issue]);
      setText(begin, "Try again");
      begin.hidden = false;
      begin.focus();
      return;
    }
    target.dataset.state = "done";
    progress(1);
    setText(title, "You’re ready");
    setText(text, resuming
      ? "Your exam picks up where it stopped, with your saved answers and the time you had left."
      : `${exam.name} has a ${exam.duration_min}-minute limit. The clock starts when you select Start exam.`);
    setText(startLabel, label);
    start.hidden = false;
    start.focus();
  }

  begin.addEventListener("click", run);
  start.addEventListener("click", async () => {
    start.disabled = true;
    setText(startLabel, "Starting…");
    setText(problem, "");
    try {
      await onStart(proctor.baseline);
      letGo(); // the exam page has no pointer effects
    } catch (err) {
      setText(problem, err.status === 0
        ? "Can’t reach the exam server. Check your internet connection, then try again."
        : err.message);
      start.disabled = false;
      setText(startLabel, label);
    }
  });
  progress(0);
}
