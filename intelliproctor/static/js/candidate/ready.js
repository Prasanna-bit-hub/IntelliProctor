// The last screen before the exam, and before going back to it after a resume or an unlock: what
// locks the exam in this drive, then fullscreen with nothing open beside the page. Start stays off
// until both are true, and is checked again when it's pressed.
import { enterFullscreen, measureView } from "../detectors/browser-events.js";
import { $, setText } from "../lib/dom.js";
import { createGate } from "./gate.js";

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

const times = (n) => (n === 1 ? "once" : `up to ${n} times`);

/** What leaving the exam does here, in plain words: { title, text }. `left`: how many more brief
 *  exits this candidate would be forgiven. */
export function lockRules({ mode = "strict", left = 0, used = false } = {}) {
  const locked = "A locked exam hides your questions and stops the clock. Your saved answers are kept.";
  if (mode === "flag_only") {
    return { title: "These are recorded",
             text: "This exam doesn’t lock. Each of these is recorded, usually with a photo from your camera, and a person looks at it afterwards." };
  }
  if (mode === "grace" && left > 0) {
    return { title: "These lock your exam",
             text: `If you leave the exam ${times(left)} for a few seconds (say, an accidental reload), you can go back in. It’s still recorded. After that, or if you open a side panel, the exam locks until an admin unlocks it. ${locked}` };
  }
  return { title: "These lock your exam",
           text: mode === "grace" && used
             ? `You’ve already been let back in after leaving the exam. From now on, any of these locks it until an admin unlocks it, so you may have to wait. ${locked}`
             : "A locked exam hides your questions and stops the clock. Only an admin can unlock it, so you may have to wait. Your saved answers are kept." };
}

/** `leaving` resolves to what lockRules() needs. `running`: the clock hasn't stopped (a reload in
 *  a drive that only records). onStart(view) starts the exam; it may reject to show why it
 *  couldn't. */
export function showReady({ rules, exam, leaving, resuming = false, running = false, onStart }) {
  const off = new AbortController();
  const { signal } = off;
  const label = resuming || running ? "Continue exam" : "Start exam";
  const start = $("#ready-start");
  const full = $("#ready-fullscreen");
  const problem = $("#ready-error");
  const items = { fullscreen: $("#ready-check-fullscreen"), beside: $("#ready-check-beside") };
  let starting = false;

  function set(name, state, detail) {
    const li = items[name];
    li.dataset.state = state;
    setText(li.querySelector("[data-detail]"), detail);
    setText(li.querySelector("[data-sr]"), SR_STATE[state]);
  }

  function show({ now, settled }) {
    const beside = now === "off" ? "pending" : !settled ? "running" : now === "clear" ? "pass" : "fail";
    set("fullscreen", now === "off" ? "fail" : "pass", FULLSCREEN[now === "off" ? "fail" : "pass"]);
    set("beside", beside, BESIDE[beside === "fail" && now === "over" ? "over" : beside]);
    full.hidden = now !== "off";
    start.classList.toggle("button--quiet", now === "off");
    start.disabled = starting || beside !== "pass";
  }

  const gate = createGate({ rules, onState: show });

  function close() {
    off.abort();
    gate.close();
  }

  function say(how) {
    const { title, text } = lockRules(how);
    setText($("#ready-rules-title"), title);
    setText($("#ready-rules-text"), text);
  }

  full.addEventListener("click", async () => {
    setText(problem, "");
    if (!await enterFullscreen()) {
      setText(problem, "Your browser didn’t go into fullscreen. Try again, or press F11 to leave its own fullscreen first.");
    }
    gate.update();
  }, { signal });

  start.addEventListener("click", async () => {
    if (gate.look() !== "clear") {
      gate.update();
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
      gate.update();
    }
  }, { signal });

  setText($("#ready-title"), resuming || running ? "Carry on with your exam." : "Before you start.");
  setText($("#ready-text"), resuming
    ? "Your exam picks up where it stopped, with your saved answers and the time you had left."
    : running ? "Your answers are saved. The clock kept running while the page reloaded."
    : `${exam.name} has a ${exam.duration_min}-minute limit. The clock starts when you select Start exam.`);
  setText(start, label);
  setText(problem, "");
  say(undefined); // the strictest, until the server has said
  leaving?.then((how) => { if (!signal.aborted && how) say(how); });
  gate.update();
  return { close };
}
