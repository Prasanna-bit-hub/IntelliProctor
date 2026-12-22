// Shared by the interaction modules in static/js/ui/: reduced motion, pointer kind, and a
// small spring for things that settle back (the magnetic button, the slider's bubble).
// Everything here animates transform, opacity or clip-path only.

const reducedQuery = matchMedia("(prefers-reduced-motion: reduce)");
const fineQuery = matchMedia("(hover: hover) and (pointer: fine)");

/** True when the person asked for less motion: show end states at once. */
export const reducedMotion = () => reducedQuery.matches;

/** True for a mouse or trackpad. Magnetic and tilt effects only run then. */
export const finePointer = () => fineQuery.matches;

export const clamp = (value, lo, hi) => Math.min(hi, Math.max(lo, value));

/**
 * Resolves when ``animation`` finishes or is cancelled, or after ``ms`` plus a margin,
 * whichever comes first. Browsers pause animations in hidden tabs, so work that waits on
 * one (a download, a reveal) must never depend on it finishing.
 */
export function settled(animation, ms) {
  return Promise.race([
    animation.finished.catch(() => {}),
    new Promise((resolve) => setTimeout(resolve, ms + 150)),
  ]);
}

/**
 * A damped spring stepped by requestAnimationFrame. ``set(target)`` moves the goal;
 * ``onFrame(value)`` gets each value. Stops itself once it has settled.
 */
export function spring(onFrame, { stiffness = 260, damping = 18, value = 0 } = {}) {
  let target = value;
  let velocity = 0;
  let frame = 0;
  let last = 0;
  const step = (now) => {
    const dt = Math.min(0.032, (now - (last || now)) / 1000 || 1 / 60);
    last = now;
    const force = (target - value) * stiffness - velocity * damping;
    velocity += force * dt;
    value += velocity * dt;
    if (Math.abs(target - value) < 0.01 && Math.abs(velocity) < 0.01) {
      value = target;
      onFrame(value);
      frame = 0;
      last = 0;
      return;
    }
    onFrame(value);
    frame = requestAnimationFrame(step);
  };
  return {
    set(next, { instant = false } = {}) {
      target = next;
      if (instant || reducedMotion()) {
        cancelAnimationFrame(frame);
        frame = 0;
        value = next;
        velocity = 0;
        onFrame(value);
        return;
      }
      if (!frame) frame = requestAnimationFrame(step);
    },
    /** Add speed, as a flick does. */
    kick(amount) {
      if (reducedMotion()) return;
      velocity += amount;
      if (!frame) frame = requestAnimationFrame(step);
    },
    get value() { return value; },
  };
}

/** Run ``fn`` at most once a frame. */
export function perFrame(fn) {
  let queued = false;
  let args = [];
  return (...next) => {
    args = next;
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      fn(...args);
    });
  };
}
