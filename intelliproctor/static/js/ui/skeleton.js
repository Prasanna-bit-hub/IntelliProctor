// 05 Skeleton handoff. A skeleton layer covers the space the content will fill, laid out like
// it. When the content is in place underneath, a shimmer band sweeps left to right and the
// skeleton is clipped away behind it, so the content is revealed rather than swapped in.
//
//   <div class="handoff">            (position: relative)
//     ...content...
//     <div class="handoff__skeleton" aria-hidden="true">...skeleton shapes...</div>
//   </div>
import { reducedMotion, settled } from "./motion.js";

const SWEEP_MS = 560;

/** Reveal the content under ``layer``, then hide the layer. Resolves when done. */
export function handoff(layer) {
  if (!layer || layer.hidden) return Promise.resolve();
  if (reducedMotion() || !layer.animate) {
    layer.hidden = true;
    return Promise.resolve();
  }
  const band = document.createElement("span");
  band.className = "handoff__band";
  band.setAttribute("aria-hidden", "true");
  layer.after(band);
  // The band starts and ends outside the box: clip it there for the length of the sweep.
  const box = layer.parentElement;
  const overflow = box.style.overflow;
  box.style.overflow = "clip";
  const sweep = layer.animate([
    { clipPath: "inset(0 0 0 0%)" },
    { clipPath: "inset(0 0 0 100%)" },
  ], { duration: SWEEP_MS, easing: "cubic-bezier(0.45, 0, 0.25, 1)", fill: "forwards" });
  // The band is 40% wide: from just off the left edge to just off the right one, riding
  // the edge of the clip.
  band.animate([
    { transform: "translateX(-100%)", opacity: 0 },
    { opacity: 1, offset: 0.15 },
    { opacity: 1, offset: 0.8 },
    { transform: "translateX(250%)", opacity: 0 },
  ], { duration: SWEEP_MS, easing: "cubic-bezier(0.45, 0, 0.25, 1)", fill: "forwards" });
  return settled(sweep, SWEEP_MS).then(() => {
    layer.hidden = true;
    sweep.cancel();
    band.remove();
    box.style.overflow = overflow;
  });
}

/** Put the skeleton back (before loading again). */
export function showSkeleton(layer) {
  if (!layer) return;
  layer.getAnimations?.().forEach((a) => a.cancel());
  layer.hidden = false;
}
