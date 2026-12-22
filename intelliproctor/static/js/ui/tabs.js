// 04 Tab pill glide. A signal-coloured pill sits behind the selected item of a group (filter
// buttons with aria-pressed, nav links with aria-current, or tabs with aria-selected). When
// the selection moves, the pill's front edge goes first and its back edge catches up, so it
// stretches across instead of sliding. Animated with clip-path on a full-width pill.
//
//   <div class="pill-group" ...> <span class="pill-group__pill" aria-hidden="true"></span>
//     <button aria-pressed="true">All</button> ... </div>
import { reducedMotion } from "./motion.js";

const SELECTED = '[aria-pressed="true"], [aria-current="page"], [aria-selected="true"]';

export function initPill(group) {
  let pill = group.querySelector(".pill-group__pill");
  if (!pill) {
    pill = document.createElement("span");
    pill.className = "pill-group__pill";
    pill.setAttribute("aria-hidden", "true");
    group.prepend(pill);
  }
  let edges = null; // { left, right } as insets from the group's sides

  const measure = () => {
    const target = group.querySelector(SELECTED);
    if (!target || !group.contains(target)) return null;
    const box = pill.getBoundingClientRect(); // the pill spans the group's inside
    const r = target.getBoundingClientRect();
    return { left: r.left - box.left, right: box.right - r.right };
  };
  const shape = ({ left, right }) => `inset(0px ${right}px 0px ${left}px round 999px)`;

  function place({ animate = true } = {}) {
    pill.hidden = false; // a hidden pill has no box to measure against
    const next = measure();
    pill.hidden = !next;
    if (!next) return;
    const prev = edges;
    edges = next;
    pill.style.clipPath = shape(next);
    if (!animate || !prev || reducedMotion() || !pill.animate) return;
    if (prev.left === next.left && prev.right === next.right) return;
    // Moving right, the right edge leads; moving left, the left edge leads.
    const rightward = next.left > prev.left;
    const lead = rightward ? { left: prev.left, right: next.right } : { left: next.left, right: prev.right };
    pill.animate([
      { clipPath: shape(prev) },
      { clipPath: shape(lead), offset: 0.45, easing: "cubic-bezier(0.5, 0, 0.3, 1)" },
      { clipPath: shape(next) },
    ], { duration: 420, easing: "cubic-bezier(0.25, 0.8, 0.25, 1)" });
  }

  new ResizeObserver(() => place({ animate: false })).observe(group);
  // Wait for fonts, which change the items' widths.
  document.fonts?.ready.then(() => place({ animate: false }));
  place({ animate: false });
  return { update: (options) => place(options) };
}
