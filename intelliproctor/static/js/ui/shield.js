// 10 Liquid fill, as a shield: integrity is protection, not love. The liquid rises to the
// score with a slosh, then settles flat. It is ink at or above the drive's
// eligibility line, and red pen below it. The wave only moves while the
// shield is on screen, only one shield sloshes at a time, and reduced motion shows it full.
//
// renderShield(container, { score, threshold, size }) builds the SVG and returns a handle.
import { reducedMotion } from "./motion.js";

const NS = "http://www.w3.org/2000/svg";
// A heater shield in a 100 x 120 box.
const SHAPE = "M50 4 L92 18 C92 62 78 96 50 116 C22 96 8 62 8 18 Z";
// The wave's crests: two periods, 200 wide, so it can slide left by 100 and loop. The liquid
// below the surface (y 6 and down) is a plain rectangle, so flattening the crests settles it.
const CREST = "M0 6 Q25 0 50 6 T100 6 T150 6 T200 6 V10 H0 Z";

let queue = Promise.resolve(); // one wave at a time: the next waits for the current one
let counter = 0;

function el(name, attrs = {}) {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

export function renderShield(container, { score = 0, threshold = 70, label } = {}) {
  const id = `shield-${++counter}`;
  const svg = el("svg", { viewBox: "0 0 100 120", class: "shield", role: "img",
                          "aria-label": label ?? `Integrity ${score} out of 100` });
  const defs = el("defs");
  const clip = el("clipPath", { id: `${id}-clip` });
  clip.append(el("path", { d: SHAPE }));
  defs.append(clip);
  const body = el("path", { d: SHAPE, class: "shield__body" });
  const liquid = el("g", { "clip-path": `url(#${id}-clip)` });
  const level = el("g", { class: "shield__level" });
  const swell = el("g", { class: "shield__swell" });
  const wave = el("path", { d: CREST, class: "shield__liquid" });
  const depth = el("rect", { x: 0, y: 6, width: 100, height: 134, class: "shield__liquid" });
  swell.append(wave);
  level.append(depth, swell);
  liquid.append(level);
  const rim = el("path", { d: SHAPE, class: "shield__rim" });
  const under = el("line", { x1: 9, x2: 91, class: "shield__line shield__line--under" });
  const line = el("line", { x1: 9, x2: 91, class: "shield__line" });
  svg.append(defs, body, liquid, under, line, rim);
  container.replaceChildren(svg);

  const below = score < threshold;
  svg.classList.toggle("shield--below", below);
  // y where the surface sits: 116 is empty, 4 is full.
  const surface = (value) => 116 - (Math.max(0, Math.min(100, value)) / 100) * 112;
  for (const l of [under, line]) {
    l.setAttribute("y1", surface(threshold));
    l.setAttribute("y2", surface(threshold));
  }
  const top = surface(score) - 6;
  const settled = () => {
    level.style.transform = `translateY(${top}px)`;
    swell.style.transform = "scaleY(0.001)";
    wave.style.transform = "translateX(0)";
  };

  let anims = [];
  const stop = () => {
    anims.forEach((a) => a.cancel());
    anims = [];
    settled();
  };

  function play() {
    if (reducedMotion() || !svg.animate) {
      settled();
      return;
    }
    level.style.transform = "translateY(118px)"; // empty while it waits its turn
    queue = queue.then(() => new Promise((resolve) => pour(resolve)));
  }

  function pour(resolve) {
    anims.forEach((a) => a.cancel());
    swell.style.transformOrigin = "0 6px";
    anims = [
      level.animate([{ transform: "translateY(118px)" }, { transform: `translateY(${top}px)` }],
                    { duration: 1400, easing: "cubic-bezier(0.2, 0.8, 0.3, 1)", fill: "forwards" }),
      wave.animate([{ transform: "translateX(0)" }, { transform: "translateX(-100px)" }],
                   { duration: 900, iterations: 3, easing: "linear" }),
      // The slosh: tall waves that calm down to a flat surface.
      swell.animate([
        { transform: "scaleY(1.6)" }, { transform: "scaleY(1)", offset: 0.35 },
        { transform: "scaleY(0.45)", offset: 0.7 }, { transform: "scaleY(0.001)" },
      ], { duration: 2700, easing: "ease-out", fill: "forwards" }),
    ];
    anims[2].finished.then(stop, () => {}).then(resolve);
  }

  // Start when it comes into view; stop (settled) when it leaves.
  settled();
  if ("IntersectionObserver" in window) {
    const seen = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting && !svg.dataset.played) {
          svg.dataset.played = "true";
          play();
        } else if (!entry.isIntersecting && anims.length) {
          stop();
        }
      }
    });
    seen.observe(svg);
  } else {
    play();
  }
  return { svg, replay: () => { svg.dataset.played = "true"; play(); }, stop };
}
