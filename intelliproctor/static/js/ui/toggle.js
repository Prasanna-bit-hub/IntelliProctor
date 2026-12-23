// 01 Toggle squash. A real <button role="switch" aria-checked>: click, Enter and Space flip
// it. The knob stretches (scaleX 1.35) while it travels and snaps round with a small
// overshoot; the track fills with the signal colour when on (ui.css).
//
//   <button class="toggle" type="button" role="switch" aria-checked="false">
//     <span class="toggle__track" aria-hidden="true"><span class="toggle__knob"></span></span>
//     <span class="toggle__label">Shuffle questions</span>
//   </button>
//
// In a form, the same switch sits over a native checkbox, so the form reads it as usual
// (initSwitch):
//
//   <label class="toggle">
//     <input class="toggle__input" type="checkbox" role="switch" name="shuffle_questions">
//     <span class="toggle__track" aria-hidden="true"><span class="toggle__knob"></span></span>
//     <span class="toggle__label">Shuffle questions</span>
//   </label>
import { reducedMotion } from "./motion.js";

export function initToggle(button, { onChange } = {}) {
  const knob = button.querySelector(".toggle__knob");
  button.addEventListener("click", () => {
    if (button.disabled || button.getAttribute("aria-disabled") === "true") return;
    setToggle(button, button.getAttribute("aria-checked") !== "true");
    onChange?.(button.getAttribute("aria-checked") === "true");
    button.dispatchEvent(new CustomEvent("toggle-change", { bubbles: true,
      detail: { checked: button.getAttribute("aria-checked") === "true" } }));
  });
  return { set: (on) => setToggle(button, on, { animate: false }), knob };
}

/** Turn the switch on or off, squashing the knob on the way unless asked not to. */
export function setToggle(button, on, { animate = true } = {}) {
  const was = button.getAttribute("aria-checked") === "true";
  button.setAttribute("aria-checked", String(on));
  if (animate) squash(button.querySelector(".toggle__knob"), was, on);
}

/**
 * A switch over a native checkbox. CSS places the knob from :checked, so code that sets
 * ``checked`` needs nothing else; a change made by the person squashes the knob.
 */
export function initSwitch(input) {
  const knob = input.parentElement.querySelector(".toggle__knob");
  input.addEventListener("change", () => squash(knob, !input.checked, input.checked));
}

function squash(knob, was, on) {
  if (was === on || reducedMotion() || !knob?.animate) return;
  const travel = parseFloat(getComputedStyle(knob).getPropertyValue("--toggle-travel")) || 20;
  const from = was ? travel : 0;
  const to = on ? travel : 0;
  const over = on ? travel + 3 : -3;
  // Stretch from the trailing side, toward where it is going.
  knob.style.transformOrigin = on ? "left center" : "right center";
  knob.animate([
    { transform: `translateX(${from}px) scaleX(1)` },
    { transform: `translateX(${(from + to) / 2}px) scaleX(1.35)`, offset: 0.45 },
    { transform: `translateX(${over}px) scaleX(0.94)`, offset: 0.78 },
    { transform: `translateX(${to}px) scaleX(1)` },
  ], { duration: 380, easing: "cubic-bezier(0.3, 0.7, 0.2, 1)" });
}
