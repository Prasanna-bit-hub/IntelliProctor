// Step 3: capture the candidate's neutral pose, gaze and room noise while they look at a dot.
// Everyone sits differently, so "looking away" is measured from this baseline.
import { $, setText } from "../lib/dom.js";

const PROBLEM = {
  unseen: "We lost sight of your face. Sit facing the camera, then try again.",
  turned: "Your head was turned to the side. Turn your chair to face the screen, then try again.",
};

/** Runs until the candidate's normal position is known, then calls onDone(). */
export function initCalibration({ proctor, rules, onDone }) {
  const target = $("#calibrate-target");
  const ring = $("#calibrate-ring");
  const text = $("#calibrate-text");
  const title = $("#calibrate-title");
  const begin = $("#calibrate-begin");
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
    onDone();
  }

  begin.addEventListener("click", run);
  progress(0);
}
