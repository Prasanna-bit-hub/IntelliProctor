// The check from before the exam: fullscreen, as wide as the screen, and nothing over the page.
// The start page, and the page for coming back from a brief exit, both wait for it.
import { measureView, onViewChange } from "../detectors/browser-events.js";
import { createOverlayWatch } from "../detectors/overlays.js";
import { missingWidth } from "../engine/leave-watch.js";
import { clock } from "../lib/net.js";

const POLL_MS = 200;

/**
 * Runs onState({ now, settled }) again and again until close(). `now` is "off" (not in
 * fullscreen), "beside", "over", "clear", or, with `focus`, "elsewhere" (another tab, window or
 * app). An answer is settled once it has held for a moment, because going fullscreen is animated.
 */
export function createGate({ rules, focus = false, onState }) {
  const off = new AbortController();
  const overlays = createOverlayWatch();
  let last = null;
  let since = 0;

  function look() {
    if (focus && (document.visibilityState === "hidden" || !document.hasFocus())) return "elsewhere";
    const view = measureView();
    if (!view.fullscreen) return "off";
    if (missingWidth(view) > rules.lock.screen_tolerance) return "beside";
    return overlays.look().share >= rules.lock.overlay_share ? "over" : "clear";
  }

  function update() {
    if (off.signal.aborted) return;
    const now = look();
    if (now !== last) {
      last = now;
      since = clock();
    }
    onState({ now, settled: clock() - since >= rules.lock.recheck_ms });
  }

  onViewChange(update, off.signal);
  const timer = setInterval(update, POLL_MS);
  return {
    look,
    update,
    /** What the server is told: the page's size, and how much of it something covers. */
    measure: () => ({ view: measureView(), overlay: overlays.look().share }),
    close() {
      off.abort();
      overlays.close();
      clearInterval(timer);
    },
  };
}
