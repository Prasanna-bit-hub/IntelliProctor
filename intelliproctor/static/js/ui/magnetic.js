// 03 Magnetic button, for the primary call to action only. With a mouse, the button leans up to
// 6px toward the pointer and its label up to 10px, then springs back when the pointer
// leaves. Touch, keyboard and reduced motion get a still button. Uses the individual
// `translate` property, so it never fights the button's own `transform` (the press).
import { finePointer, reducedMotion, spring } from "./motion.js";

export function initMagnetic(button, { pull = 6, labelPull = 10, reach = 28 } = {}) {
  if (!button || !finePointer() || reducedMotion()) return () => {};
  const label = button.querySelector(".magnetic__label") || button;
  const pos = { x: 0, y: 0 };
  const apply = () => {
    button.style.translate = `${(pos.x * pull).toFixed(2)}px ${(pos.y * pull).toFixed(2)}px`;
    if (label !== button) {
      const extra = labelPull - pull;
      label.style.translate = `${(pos.x * extra).toFixed(2)}px ${(pos.y * extra).toFixed(2)}px`;
    }
  };
  const sx = spring((v) => { pos.x = v; apply(); }, { stiffness: 320, damping: 16 });
  const sy = spring((v) => { pos.y = v; apply(); }, { stiffness: 320, damping: 16 });

  // The pull starts a little outside the button, so it reaches for the pointer.
  const zone = (event) => {
    const r = button.getBoundingClientRect();
    const inside = event.clientX > r.left - reach && event.clientX < r.right + reach
      && event.clientY > r.top - reach && event.clientY < r.bottom + reach;
    if (!inside) return null;
    const x = (event.clientX - (r.left + r.width / 2)) / (r.width / 2 + reach);
    const y = (event.clientY - (r.top + r.height / 2)) / (r.height / 2 + reach);
    return { x: Math.max(-1, Math.min(1, x)), y: Math.max(-1, Math.min(1, y)) };
  };
  let engaged = false;
  const move = (event) => {
    if (event.pointerType && event.pointerType !== "mouse") return;
    if (!button.isConnected) { // a list that was redrawn: nothing left to lean
      document.removeEventListener("pointermove", move);
      return;
    }
    const at = button.disabled ? null : zone(event);
    if (at) {
      engaged = true;
      sx.set(at.x);
      sy.set(at.y);
    } else if (engaged) {
      engaged = false;
      sx.set(0);
      sy.set(0);
    }
  };
  document.addEventListener("pointermove", move, { passive: true });
  return () => {
    document.removeEventListener("pointermove", move);
    button.style.translate = "";
    if (label !== button) label.style.translate = "";
  };
}
