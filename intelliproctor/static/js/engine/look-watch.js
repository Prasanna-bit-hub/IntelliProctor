// Repeated long looks at one spot off the screen: a second device, or notes on the desk or wall.
// One long look means little, and each already has its own event; the same spot again and again
// is worth more. It costs points and never locks the exam. No DOM here.

const median = (values) => {
  const s = [...values].sort((a, b) => a - b);
  return s.length ? s[s.length >> 1] : 0;
};

/**
 * Where the candidate looks, in degrees from the middle of the screen as { x, y }: x > 0 is their
 * right and y > 0 is up. null while they look at the screen or can't be measured. `conditions`
 * come from faceConditions, which decides what counts as off the screen.
 */
export function lookDirection(conditions, gazeDeg) {
  const away = [conditions.head_turned, conditions.gaze_away, conditions.head_down]
    .find((c) => c?.active && c.meta);
  if (!away) return null;
  const { yaw, pitch, gaze_x: gazeX, gaze_y: gazeY } = away.meta;
  // Positive yaw is the candidate's left and positive pitch is down (engine/signals.js).
  return { x: -yaw + gazeX * gazeDeg, y: -pitch + gazeY * gazeDeg };
}

const SIDE_DEG = 12; // less than this to a side doesn't name that side

/** "down_left", "right" and so on, from the candidate's side. */
export function spotName({ x, y }) {
  const across = x <= -SIDE_DEG ? "left" : x >= SIDE_DEG ? "right" : "";
  const along = y <= -SIDE_DEG ? "down" : y >= SIDE_DEG ? "up" : "";
  if (across || along) return [along, across].filter(Boolean).join("_");
  return Math.abs(x) > Math.abs(y) ? (x < 0 ? "left" : "right") : y < 0 ? "down" : "up";
}

export class LookWatch {
  /** `settings`: "looks" in rules.json. `graceMs`: a gap this short doesn't end a look. */
  constructor(settings, graceMs = 600) {
    this.s = settings;
    this.grace = graceMs;
    this.look = null;  // { since, last, xs, ys, counted }
    this.long = [];    // long looks so far: { at, x, y }
  }

  /** Feed every measurement. Answers { spot, looks, within_s } when a spot has had enough long
   *  looks, and then starts counting that spot again. */
  push(now, direction) {
    if (!direction) {
      if (this.look && now - this.look.last > this.grace) this.look = null;
      return null;
    }
    if (this.look && now - this.look.last > this.grace) this.look = null;
    this.look ??= { since: now, last: now, xs: [], ys: [], counted: false };
    const look = this.look;
    look.last = now;
    if (look.counted) return null;
    look.xs.push(direction.x);
    look.ys.push(direction.y);
    if (now - look.since < this.s.min_ms) return null;

    look.counted = true;
    const spot = { at: look.since, x: median(look.xs), y: median(look.ys) };
    this.long = this.long.filter((l) => spot.at - l.at <= this.s.window_ms);
    this.long.push(spot);
    const same = this.long.filter((l) => Math.hypot(l.x - spot.x, l.y - spot.y) <= this.s.spot_deg);
    if (same.length < this.s.repeats) return null;
    this.long = this.long.filter((l) => !same.includes(l));
    return { spot: spotName(spot), looks: same.length,
             within_s: Math.round((now - Math.min(...same.map((l) => l.at))) / 1000) };
  }
}
