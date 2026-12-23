// 09 Velocity tilt. A native <input type=range> underneath (so the keyboard, touch and screen
// readers work as usual), with an ink fill and a value bubble that rides the thumb.
// Dragged with a mouse, the bubble tilts with the drag speed (at most ±18°) and springs
// upright when the drag slows or stops. Touch, keyboard and reduced motion keep it upright.
//
//   <div class="tilt">
//     <input class="tilt__input" type="range" min="0" max="100" value="50" id="pass" …>
//     <span class="tilt__fill" aria-hidden="true"></span>
//     <output class="tilt__bubble" for="pass">50%</output>
//   </div>
import { clamp, finePointer, reducedMotion, spring } from "./motion.js";

export function initTilt(root, { format = (v) => String(v) } = {}) {
  const input = root.querySelector(".tilt__input");
  const fill = root.querySelector(".tilt__fill");
  const bubble = root.querySelector(".tilt__bubble");
  let angle = 0;
  let lastX = null;
  let lastT = 0;
  let dragging = false;
  let travel = 0;

  const draw = () => {
    const min = Number(input.min || 0);
    const max = Number(input.max || 100);
    const pct = (Number(input.value) - min) / (max - min || 1);
    // The thumb's centre moves across the track minus one thumb width.
    const thumb = parseFloat(getComputedStyle(root).getPropertyValue("--thumb")) || 22;
    travel = input.clientWidth - thumb;
    const x = thumb / 2 + pct * travel;
    fill.style.transform = `scaleX(${(x / input.clientWidth).toFixed(4)})`;
    bubble.style.transform = `translateX(${x.toFixed(1)}px) translateX(-50%) rotate(${angle.toFixed(2)}deg)`;
    bubble.textContent = format(Number(input.value));
  };
  const tilt = spring((v) => { angle = v; draw(); }, { stiffness: 200, damping: 11 });

  input.addEventListener("pointerdown", (event) => {
    dragging = event.pointerType === "mouse" && finePointer() && !reducedMotion();
    lastX = event.clientX;
    lastT = performance.now();
  });
  input.addEventListener("pointermove", (event) => {
    if (!dragging || lastX === null || !(event.buttons & 1)) return;
    const now = performance.now();
    const dt = Math.max(8, now - lastT);
    const speed = (event.clientX - lastX) / dt; // px per ms
    lastX = event.clientX;
    lastT = now;
    // Leaning back against the motion, like a sign on a moving cart.
    tilt.set(clamp(-speed * 14, -18, 18));
    clearTimeout(input._settle);
    input._settle = setTimeout(() => tilt.set(0), 60);
  });
  const stop = () => {
    dragging = false;
    lastX = null;
    tilt.set(0);
  };
  input.addEventListener("pointerup", stop);
  input.addEventListener("pointercancel", stop);
  input.addEventListener("input", draw);
  input.addEventListener("redraw", draw); // set from code, without telling anyone it changed
  new ResizeObserver(draw).observe(input);
  draw();
  return { redraw: draw };
}
