// Browser-level signals. Leaving the exam (another tab, window or app, out of fullscreen, a
// panel opened beside the page or over it) locks it, or is recorded in a drive that doesn't lock;
// engine/leave-watch.js decides when. Copy/paste,
// printing, right-click and developer tools below the page only raise events, and selecting or
// dragging anything does nothing. Nothing is watched until arm() is called, while the exam runs:
// camera and microphone prompts come before that.
//
// These are deterrents, not a lockdown: a determined user can bypass any of them.
import { LeaveWatch } from "../engine/leave-watch.js";
import { createOverlayWatch } from "./overlays.js";

/** The page's size and state right now, as engine/leave-watch.js reads it. */
export const measureView = () => ({
  width: window.innerWidth,
  height: window.innerHeight,
  screen_width: window.screen.width,
  screen_height: window.screen.height,
  zoom: window.devicePixelRatio || 1,
  fullscreen: Boolean(document.fullscreenElement),
});

/** Changes that may mean the candidate left. Every one is only a cue to measure again. */
export function onViewChange(run, signal) {
  document.addEventListener("visibilitychange", run, { signal });
  document.addEventListener("fullscreenchange", run, { signal });
  for (const type of ["blur", "focus", "resize"]) window.addEventListener(type, run, { signal });
}

export function createBrowserWatcher(rules, { locks = () => true, onLeave = () => {}, onState = () => {}, onInstant = () => {} } = {}) {
  const det = rules.detection;
  const off = new AbortController();
  const { signal } = off;
  let armed = false;
  let baseGap = { w: 0, h: 0 };

  const gap = () => ({
    w: Math.max(0, window.outerWidth - window.innerWidth),
    h: Math.max(0, window.outerHeight - window.innerHeight),
  });

  const overlays = createOverlayWatch({ onChange: () => { if (armed) leave.check(); } });

  const leave = new LeaveWatch({
    rules: rules.lock,
    locks,
    // hasFocus() is also true while an iframe on this page has the focus, and our own dialogs
    // are part of the page, so neither counts as leaving.
    measure: () => ({ visible: document.visibilityState !== "hidden",
                      focused: document.hasFocus(), view: measureView(),
                      overlay: overlays.look() }),
    onLeave: (reason, views) => {
      if (locks()) armed = false;
      onLeave(reason, views);
    },
    onZoom: () => { baseGap = gap(); }, // the gap is in page pixels, so zooming changes it
    onBlip: () => onInstant("focus_blip"),
  });

  const onClipboard = (event) => {
    if (!armed) return;
    event.preventDefault();
    onInstant("copy_paste", { action: event.type });
  };
  const onContextMenu = (event) => {
    if (!armed) return;
    event.preventDefault();
    onInstant("context_menu");
  };
  const onDragOrSelect = (event) => {
    if (armed) event.preventDefault();
  };
  // A reload locks the exam, and so does the window that Ctrl+P or Ctrl+S opens, so those keys do
  // nothing. The page also prints blank (candidate.css), whichever way printing starts.
  const onKey = (event) => {
    if (!armed) return;
    const key = event.key.toLowerCase();
    const command = event.ctrlKey || event.metaKey;
    if (key !== "f5" && !(command && ["r", "p", "s"].includes(key))) return;
    event.preventDefault();
    if (key === "p") onInstant("copy_paste", { action: "print" });
  };
  const checkDevtools = () => {
    if (!armed) return;
    const g = gap();
    const open = g.w - baseGap.w > det.devtools_gap_px
      || g.h - baseGap.h > (det.devtools_height_gap_px ?? det.devtools_gap_px);
    onState("devtools_open", open, { gap_w: g.w - baseGap.w, gap_h: g.h - baseGap.h });
  };

  // Small or hidden additions are only noted: password managers and grammar checkers make them.
  const reportAdded = () => {
    if (!armed || overlays.look().share >= rules.lock.overlay_share) return;
    const names = overlays.news();
    if (names.length) onInstant("page_injection", { added: names.slice(0, 6), count: names.length });
  };

  onViewChange(() => leave.check(), signal);
  for (const type of ["copy", "cut", "paste"]) document.addEventListener(type, onClipboard, { signal });
  document.addEventListener("contextmenu", onContextMenu, { signal });
  for (const type of ["dragstart", "selectstart"]) document.addEventListener(type, onDragOrSelect, { signal });
  document.addEventListener("keydown", onKey, { signal });

  return {
    /** Start watching. `view`: the page as it was when it passed the check before the start. */
    arm(view = measureView()) {
      baseGap = gap();
      armed = true;
      leave.start(view);
    },
    /** Called from the detection loop, for changes that came without an event. */
    poll() {
      leave.check();
      checkDevtools();
      reportAdded();
    },
    /** The page is being closed or reloaded. */
    gone(reason) {
      leave.gone(reason);
    },
    get armed() {
      return armed;
    },
    destroy() {
      armed = false;
      leave.stop();
      overlays.close();
      off.abort();
    },
  };
}

export const fullscreenSupported = () =>
  Boolean(document.fullscreenEnabled && document.documentElement.requestFullscreen);

/**
 * Why this device can't take an exam, or "". Phones and tablets can't hold a page in fullscreen
 * the way a computer does, and their apps overlap in ways a page can't see.
 */
export function deviceProblem() {
  const ua = navigator.userAgent;
  const tablet = /Macintosh/.test(ua) && navigator.maxTouchPoints > 1; // an iPad says it's a Mac
  if (navigator.userAgentData?.mobile || tablet || /Android|iPhone|iPad|iPod/.test(ua)) {
    return "This exam needs a laptop or desktop computer. Phones and tablets can’t stay in fullscreen.";
  }
  if (!fullscreenSupported()) {
    return "This browser can’t show the exam in fullscreen. Use a recent Chrome, Edge, Firefox or Safari on a computer.";
  }
  return "";
}

/** Ask for fullscreen. Some embedded browsers never answer, so give up waiting after 3 s. */
export async function enterFullscreen(timeoutMs = 3000) {
  if (!fullscreenSupported()) return false;
  const request = document.documentElement.requestFullscreen({ navigationUI: "hide" }).catch(() => {});
  await Promise.race([request, new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
  // Where the browser allows it (Chrome, Edge), Escape then has to be held to leave fullscreen,
  // so tapping it to close a dialog doesn't lock the exam.
  navigator.keyboard?.lock?.(["Escape"]).catch(() => {});
  return Boolean(document.fullscreenElement);
}
