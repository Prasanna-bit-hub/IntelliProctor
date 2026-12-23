// Has the candidate left the exam? Decides when to lock it, from measurements the page takes.
// Where the drive only records, it tells each time instead, and keeps watching.
// No DOM here: tests/js/leave-watch.test.mjs runs it under Node.
//
// Hidden and out of fullscreen lock at once. A lost focus, a changed window size or something
// covering the page is measured again after `recheck_ms` first, because all three also happen for
// harmless reasons.
//
// A view is { width, height, screen_width, screen_height, zoom, fullscreen }, where width and
// height are the page's (innerWidth, innerHeight) and zoom is devicePixelRatio.

/** The reason when the page itself goes away. The others are named in LeaveWatch. */
export const RELOADED = "page_reloaded";
/** The reason when something added to the page covers too much of it. */
export const OVERLAY = "page_overlay";

const shape = (width, height) => width / Math.max(height, 1);

/**
 * How much narrower than the screen the page is, from 0 to 1. Compares shapes, not widths:
 * browser zoom changes the width a page reports (and in Firefox the screen's too), but never
 * its shape. A panel beside the page does. A menu bar or a camera notch only takes height,
 * which makes the page relatively wider: that's 0.
 */
export function missingWidth(view) {
  if (!view.width || !view.height || !view.screen_width || !view.screen_height) return 0;
  return Math.max(0, 1 - shape(view.width, view.height) / shape(view.screen_width, view.screen_height));
}

// A pure zoom keeps the shape, but page sizes are whole pixels: 384 × 216 at 500%.
const SAME_SHAPE = 0.01;

/** The page's size when the exam started, following zoom but nothing else. */
export class Baseline {
  constructor(view) {
    this.first = view;
    this.view = view;
  }

  /** "same", "zoomed" (and the baseline follows) or "shrunk": something is beside the page. */
  compare(view, tolerance) {
    const lostShape = 1 - shape(view.width, view.height) / shape(this.first.width, this.first.height);
    // In the screen's own pixels, which zoom doesn't change (except in Safari, where the shape
    // decides). Both must fall, so gaining height isn't mistaken for losing width.
    const lostWidth = 1 - (view.width * view.zoom) / (this.view.width * this.view.zoom);
    if (lostShape > tolerance && lostWidth > tolerance) return "shrunk";
    const resized = Math.abs(view.width - this.view.width) > 1;
    // Measured against the first shape, so a panel dragged open a little at a time can't take
    // the baseline along with it.
    if (resized && Math.abs(lostShape) <= SAME_SHAPE) {
      this.view = view;
      return "zoomed";
    }
    return "same";
  }
}

/**
 * Watches from start() until something locks the exam, then calls onLeave(reason, { before,
 * after, meta }) once. While `locks()` is false it calls it for every reason, each time that one
 * begins, and doesn't stop. `measure()` answers { visible, focused, view, overlay } for this moment;
 * overlay, if anything was added to the page, is { share, what } (engine/overlay.js). onBlip()
 * runs when the focus was lost and back before the second look.
 */
export class LeaveWatch {
  constructor({ rules, measure, onLeave, locks = () => true, onZoom = () => {}, onBlip = () => {}, setTimer = setTimeout, clearTimer = clearTimeout }) {
    Object.assign(this, { rules, measure, onLeave, locks, onZoom, onBlip });
    // Called as plain functions: a browser's own refuse any other `this`.
    this.setTimer = (fn, ms) => setTimer(fn, ms);
    this.clearTimer = (id) => clearTimer(id);
    this.timer = null;
    this.suspected = null; // what the second look is waiting to confirm
    this.told = new Set(); // what's going on and has been told, while nothing locks
    this.on = false;
  }

  start(view = this.measure().view) {
    this.baseline = new Baseline(view);
    this.on = true;
    this.check();
  }

  stop() {
    this.on = false;
    this.clearTimer(this.timer);
    this.timer = null;
  }

  /** Call on every sign of a change, and now and then without one. */
  check() {
    if (!this.on) return;
    const now = this.measure();
    if (!this.locks()) this.#note(now);
    else if (!now.visible) this.#leave("tab_hidden", now);
    else if (!now.view.fullscreen) this.#leave("fullscreen_exit", now);
    else if (this.timer === null) {
      this.suspected = this.#suspect(now);
      if (this.suspected) this.timer = this.setTimer(() => this.#recheck(), this.rules.recheck_ms);
    }
  }

  #suspect(now) {
    const change = this.baseline.compare(now.view, this.rules.shrink_tolerance);
    if (change === "zoomed") this.onZoom();
    if (change === "shrunk") return "viewport_shrunk"; // says more than the focus it also takes
    if ((now.overlay?.share ?? 0) >= this.rules.overlay_share) return OVERLAY;
    return now.focused ? null : "window_blur";
  }

  /** Nothing locks: tell what has begun since the last look, and forget what is over. */
  #note(now, second = false) {
    const sure = !now.visible ? "tab_hidden" : !now.view.fullscreen ? "fullscreen_exit" : null;
    // Out of fullscreen the page is smaller for that reason alone, so only the focus counts.
    const maybe = !now.visible ? null : !sure ? this.#suspect(now) : now.focused ? null : "window_blur";
    if (now.visible) {
      for (const old of this.told) if (old !== sure && old !== maybe) this.told.delete(old);
    }
    const suspected = second ? this.suspected : null;
    if (second) this.suspected = null;
    if (sure && !this.told.has(sure)) {
      this.told.add(sure);
      this.#tell(sure, now);
    }
    if (maybe && !this.told.has(maybe)) {
      if (second) {
        this.told.add(maybe);
        this.#tell(maybe, now);
      } else if (this.timer === null) {
        this.suspected = maybe;
        this.timer = this.setTimer(() => this.#recheck(), this.rules.recheck_ms);
      }
    } else if (suspected === "window_blur" && now.visible && !maybe) this.onBlip();
  }

  #recheck() {
    this.timer = null;
    if (!this.on) return;
    const now = this.measure();
    if (!this.locks()) {
      this.#note(now, true);
      return;
    }
    const reason = this.#suspect(now);
    if (reason && now.visible && now.view.fullscreen) this.#leave(reason, now);
    else {
      if (!reason && this.suspected === "window_blur") this.onBlip();
      this.check();
    }
  }

  /** The page itself is going: a reload, a closed tab, a followed link. */
  gone(reason) {
    if (this.on) this.#leave(reason, this.measure());
  }

  #leave(reason, now) {
    if (this.locks()) this.stop();
    this.#tell(reason, now);
  }

  #tell(reason, now) {
    const before = this.baseline.view;
    this.onLeave(reason, { before, after: now.view, ...(reason === OVERLAY && { meta: now.overlay }) });
  }
}
