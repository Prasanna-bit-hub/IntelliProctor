// The last screen before the exam, and before going back to it after a resume or an unlock: what
// locks the exam, then fullscreen with nothing open beside the page. Start stays off until both
// are true, and is checked again when it's pressed.
import { enterFullscreen, measureView, onViewChange } from "../detectors/browser-events.js";
import { createOverlayWatch } from "../detectors/overlays.js";
import { missingWidth } from "../engine/leave-watch.js";
import { $, setText } from "../lib/dom.js";
import { clock } from "../lib/net.js";

const POLL_MS = 200;
const SR_STATE = { pending: "waiting", running: "checking", pass: "passed", fail: "needs attention" };
const FULLSCREEN = {
  pass: "On. Stay in it until you submit.",
  fail: "Off. Select Go fullscreen.",
};
const BESIDE = {
  pending: "Checked once you’re in fullscreen.",
  running: "Checking…",
  pass: "Nothing is open beside this page.",
  fail: "Something is taking up space beside this page, such as a browser side panel or AI assistant. Close it to carry on.",
  over: "Something is covering part of this page, such as a browser extension’s panel. Close it or turn that extension off to carry on.",
};

/** onStart(view) starts the exam; it may reject to show why it couldn't. */
export function showReady({ rules, exam, resuming = false, onStart }) {
  const off = new AbortController();
  const { signal } = off;
  const label = resuming ? "Continue exam" : "Start exam";
  const start = $("#ready-start");
  const full = $("#ready-fullscreen");
  const problem = $("#ready-error");
  const items = { fullscreen: $("#ready-check-fullscreen"), beside: $("#ready-check-beside") };
  const overlays = createOverlayWatch();
  let starting = false;
  let since = 0;      // how long the answer below has been the same
  let last = null;

  function set(name, state, detail) {
    const li = items[name];
    li.dataset.state = state;
    setText(li.querySelector("[data-detail]"), detail);
    setText(li.querySelector("[data-sr]"), SR_STATE[state]);
  }

  /** "off" (not in fullscreen), "beside", "over" or "clear", for the page as it is now. */
  function look() {
    const view = measureView();
    if (!view.fullscreen) return "off";
    if (missingWidth(view) > rules.lock.screen_tolerance) return "beside";
    return overlays.look().share >= rules.lock.overlay_share ? "over" : "clear";
  }

  // Going fullscreen is animated, so an answer counts once it has held for a moment.
  function update() {
    const now = look();
    if (now !== last) {
      last = now;
      since = clock();
    }
    const settled = clock() - since >= rules.lock.recheck_ms;
    const beside = now === "off" ? "pending" : !settled ? "running" : now === "clear" ? "pass" : "fail";
    set("fullscreen", now === "off" ? "fail" : "pass", FULLSCREEN[now === "off" ? "fail" : "pass"]);
    set("beside", beside, BESIDE[beside === "fail" && now === "over" ? "over" : beside]);
    full.hidden = now !== "off";
    start.classList.toggle("button--quiet", now === "off");
    start.disabled = starting || beside !== "pass";
  }

  function close() {
    off.abort();
    overlays.close();
    clearInterval(timer);
  }

  full.addEventListener("click", async () => {
    setText(problem, "");
    if (!await enterFullscreen()) {
      setText(problem, "Your browser didn’t go into fullscreen. Try again, or press F11 to leave its own fullscreen first.");
    }
    update();
  }, { signal });

  start.addEventListener("click", async () => {
    if (look() !== "clear") {
      update();
      return;
    }
    const view = measureView();
    starting = true;
    start.disabled = true;
    setText(start, "Starting…");
    setText(problem, "");
    try {
      await onStart(view);
      close();
    } catch (err) {
      if (err.code === "exam_locked") { // the caller shows the locked screen
        close();
        return;
      }
      setText(problem, err.status === 0
        ? "Can’t reach the exam server. Check your internet connection, then try again."
        : err.message);
      starting = false;
      setText(start, label);
      update();
    }
  }, { signal });

  setText($("#ready-title"), resuming ? "Carry on with your exam." : "Before you start.");
  setText($("#ready-text"), resuming
    ? "Your exam picks up where it stopped, with your saved answers and the time you had left."
    : `${exam.name} has a ${exam.duration_min}-minute limit. The clock starts when you select Start exam.`);
  setText(start, label);
  setText(problem, "");
  onViewChange(update, signal);
  const timer = setInterval(update, POLL_MS);
  update();
  return { close };
}
