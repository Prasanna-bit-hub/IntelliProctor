// Things on the exam page that the exam didn't put there: a browser extension's panel, a frame,
// a floating assistant. This is the part without a DOM; detectors/overlays.js finds them.

/** The middle of each cell of a grid over the page. Counting which points something covers also
 *  measures what an extension hides inside a closed shadow root. */
export function gridPoints(width, height, cols = 20, rows = 14) {
  const points = [];
  for (let row = 0; row < rows; row += 1) {
    for (let col = 0; col < cols; col += 1) {
      points.push([((col + 0.5) * width) / cols, ((row + 0.5) * height) / rows]);
    }
  }
  return points;
}

/**
 * Who covers what: `owners` has, for each point, the name of the added element on top there, or
 * null for the exam's own page. Returns { share: 0..1 of the page, what: the biggest one }.
 */
export function coverage(owners) {
  const counts = new Map();
  let covered = 0;
  for (const name of owners) {
    if (name === null) continue;
    covered += 1;
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  const [what = null] = [...counts].sort((a, b) => b[1] - a[1])[0] ?? [];
  return { share: owners.length ? Math.round((covered / owners.length) * 1000) / 1000 : 0, what };
}

const NAME_MAX = 80;

/** A short name for an added element, which often says which extension it is. */
export function nameOf({ tag, id = "", src = "" }) {
  let from = "";
  try {
    const url = src ? new URL(src) : null;
    // Only where a frame comes from: the rest of its address could hold anything.
    if (url?.host) from = ` from ${url.protocol === "https:" || url.protocol === "http:" ? "" : `${url.protocol}//`}${url.host}`;
  } catch { /* not an address */ }
  return `${tag}${id ? `#${id}` : ""}${from}`.slice(0, NAME_MAX);
}
