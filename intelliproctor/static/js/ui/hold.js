// 02 Hold to confirm. For actions that can't be undone, and the candidate's Submit exam. A
// fill sweeps left to right while the button is held (pointer, touch, or Space/Enter), drains
// back if it's let go early, and the action fires at 100%. A click alone does nothing. The fill
// holds a copy of the label in its own colour, so the words stay readable as it passes them.
//
//   <button class="hold" type="button" data-hold-ms="1000" aria-describedby="hold-hint">
//     <span class="hold__fill" aria-hidden="true"></span>
//     <span class="hold__label">Hold to delete</span>
//   </button>
//   <span class="visually-hidden" id="hold-hint">Press and hold for 1 second.</span>
//
// Fires "hold-confirm" on the button, and calls onConfirm.
import { reducedMotion } from "./motion.js";

const DRAIN_MS = 380;

export function initHold(button, { onConfirm, duration } = {}) {
  const fill = button.querySelector(".hold__fill");
  // The rest of the button's content again, for the filled side of the edge.
  const copy = () => fill.replaceChildren(...[...button.childNodes].filter((n) => n !== fill)
    .map((n) => n.cloneNode(true)));
  copy();
  const uncover = (amount) => `inset(0 ${((1 - amount) * 100).toFixed(2)}% 0 0)`;
  const ms = duration ?? Number(button.dataset.holdMs || 1000);
  let anim = null;
  let progress = 0; // 0..1 when the current hold or drain started
  let started = 0;
  let holding = false;
  let done = false;
  let timer = 0; // fires the action; the fill only shows it (animations pause in background tabs)

  const current = () => {
    if (!anim) return progress;
    const t = anim.currentTime ?? 0;
    const total = anim.effect.getComputedTiming().duration || 1;
    const from = anim.from;
    const to = anim.to;
    return from + (to - from) * Math.min(1, t / total);
  };

  function run(from, to, time, easing) {
    anim?.cancel();
    fill.style.clipPath = uncover(from);
    anim = fill.animate([{ clipPath: uncover(from) }, { clipPath: uncover(to) }],
                        { duration: Math.max(1, time), easing, fill: "forwards" });
    anim.from = from;
    anim.to = to;
    return anim;
  }

  function press(event) {
    if (holding || done || button.disabled) return;
    if (event?.pointerType && event.button !== 0) return;
    copy(); // the label may have changed since
    holding = true;
    started = performance.now();
    button.dataset.state = "holding";
    const from = current();
    const remaining = ms * (1 - from);
    run(from, 1, remaining, "linear");
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!holding) return;
      holding = false;
      done = true;
      progress = 1;
      anim?.cancel();
      anim = null;
      fill.style.clipPath = uncover(1);
      button.dataset.state = "done";
      onConfirm?.();
      button.dispatchEvent(new CustomEvent("hold-confirm", { bubbles: true }));
    }, remaining);
  }

  function release() {
    if (!holding) return;
    holding = false;
    clearTimeout(timer);
    const from = current();
    button.dataset.state = "";
    if (reducedMotion()) {
      anim?.cancel();
      anim = null;
      progress = 0;
      fill.style.clipPath = uncover(0);
      return;
    }
    run(from, 0, DRAIN_MS * from, "cubic-bezier(0.3, 0.6, 0.3, 1)");
    progress = 0;
  }

  button.addEventListener("pointerdown", (event) => {
    button.setPointerCapture?.(event.pointerId);
    press(event);
  });
  button.addEventListener("pointerup", release);
  button.addEventListener("pointercancel", release);
  button.addEventListener("lostpointercapture", release);
  button.addEventListener("contextmenu", (event) => event.preventDefault()); // long press on touch
  button.addEventListener("keydown", (event) => {
    if ((event.key === " " || event.key === "Enter") && !event.repeat) {
      event.preventDefault();
      press();
    }
  });
  button.addEventListener("keyup", (event) => {
    if (event.key === " " || event.key === "Enter") release();
  });
  button.addEventListener("blur", release);
  // A plain click (or a screen reader's activate) does nothing on its own.
  button.addEventListener("click", (event) => event.preventDefault());

  return {
    /** Empty the fill again, so the control can be used a second time. */
    reset() {
      clearTimeout(timer);
      anim?.cancel();
      anim = null;
      progress = 0;
      done = false;
      holding = false;
      button.dataset.state = "";
      fill.style.clipPath = uncover(0);
    },
    get started() { return started; },
  };
}
