// Browser-level signals: tab switches, fullscreen exits, copy/paste, right-click and docked
// developer tools. Listeners do nothing until arm() is called (only while the exam runs).
//
// These are deterrents, not a lockdown: a determined user can bypass any of them.

export function createBrowserWatcher(det, { onState = () => {}, onInstant = () => {} } = {}) {
  let armed = false;
  let fullscreenExpected = false;
  let baseGap = { w: 0, h: 0 };
  let devtools = false;

  const gap = () => ({
    w: Math.max(0, window.outerWidth - window.innerWidth),
    h: Math.max(0, window.outerHeight - window.innerHeight),
  });

  const onVisibility = () => {
    if (armed) onState("tab_hidden", document.visibilityState === "hidden");
  };
  const onFullscreen = () => {
    if (armed && fullscreenExpected) onState("fullscreen_exit", !document.fullscreenElement);
  };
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
  const checkDevtools = () => {
    if (!armed) return;
    const g = gap();
    const open = g.w - baseGap.w > det.devtools_gap_px
      || g.h - baseGap.h > (det.devtools_height_gap_px ?? det.devtools_gap_px);
    devtools = open;
    onState("devtools_open", devtools, { gap_w: g.w - baseGap.w, gap_h: g.h - baseGap.h });
  };

  document.addEventListener("visibilitychange", onVisibility);
  document.addEventListener("fullscreenchange", onFullscreen);
  for (const type of ["copy", "cut", "paste"]) document.addEventListener(type, onClipboard);
  document.addEventListener("contextmenu", onContextMenu);
  window.addEventListener("resize", checkDevtools);

  return {
    /** Start watching. `inFullscreen`: whether fullscreen was entered (not possible on iOS). */
    arm({ inFullscreen = Boolean(document.fullscreenElement) } = {}) {
      fullscreenExpected = inFullscreen;
      baseGap = gap();
      devtools = false;
      armed = true;
      onVisibility();
    },
    disarm() {
      armed = false;
    },
    /** Called from the detection loop so docked devtools are noticed without a resize. */
    poll: checkDevtools,
    get armed() {
      return armed;
    },
    destroy() {
      armed = false;
      document.removeEventListener("visibilitychange", onVisibility);
      document.removeEventListener("fullscreenchange", onFullscreen);
      for (const type of ["copy", "cut", "paste"]) document.removeEventListener(type, onClipboard);
      document.removeEventListener("contextmenu", onContextMenu);
      window.removeEventListener("resize", checkDevtools);
    },
  };
}

export const fullscreenSupported = () =>
  Boolean(document.fullscreenEnabled && document.documentElement.requestFullscreen);

/** Ask for fullscreen. Some embedded browsers never answer, so give up waiting after 3 s. */
export async function enterFullscreen(timeoutMs = 3000) {
  if (!fullscreenSupported()) return false;
  const request = document.documentElement.requestFullscreen({ navigationUI: "hide" }).catch(() => {});
  await Promise.race([request, new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
  return Boolean(document.fullscreenElement);
}
