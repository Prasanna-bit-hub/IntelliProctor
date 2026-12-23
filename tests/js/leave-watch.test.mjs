// When does leaving the exam lock it? Sizes, zoom, focus and the second look before locking.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { Baseline, LeaveWatch, missingWidth } from "../../intelliproctor/static/js/engine/leave-watch.js";

const rules = JSON.parse(
  readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"),
).lock;

const FULL = { width: 1920, height: 1080, screen_width: 1920, screen_height: 1080, zoom: 1, fullscreen: true };
const at = (over) => ({ ...FULL, ...over });
const zoomed = (z) => at({ width: Math.round(1920 / z), height: Math.round(1080 / z), zoom: z });

/** A watch on a pretend page: change `page`, call `watch.check()`, move time with `pass(ms)`. */
function setup(view = FULL) {
  const page = { visible: true, focused: true, view };
  const left = [];
  const timers = new Map();
  let now = 0;
  let n = 0;
  let zooms = 0;
  const watch = new LeaveWatch({
    rules,
    measure: () => ({ ...page }),
    onLeave: (reason, views) => left.push({ reason, ...views }),
    onZoom: () => { zooms += 1; },
    setTimer: (fn, ms) => { timers.set(++n, { fn, due: now + ms }); return n; },
    clearTimer: (id) => timers.delete(id),
  });
  const pass = (ms) => {
    now += ms;
    for (const [id, t] of [...timers]) {
      if (t.due <= now) {
        timers.delete(id);
        t.fn();
      }
    }
  };
  watch.start();
  return { page, left, watch, pass, reasons: () => left.map((x) => x.reason), zooms: () => zooms };
}

// ------------------------------------------------------------------ before the start

test("a page that fills its screen is missing nothing, at any zoom", () => {
  for (const z of [0.25, 0.5, 0.67, 0.8, 1, 1.1, 1.25, 1.5, 1.75, 2, 3, 5]) {
    assert.ok(missingWidth(zoomed(z)) < rules.screen_tolerance / 2, `zoom ${z}`);
  }
});

test("Firefox also reports a zoomed screen, which changes nothing", () => {
  assert.ok(missingWidth(at({ width: 1280, height: 720, screen_width: 1280, screen_height: 720 })) < 0.01);
});

test("a menu bar or a camera notch takes height, not width", () => {
  assert.equal(missingWidth(at({ width: 1512, height: 945, screen_width: 1512, screen_height: 982 })), 0);
});

test("a side panel is noticed on small, normal and ultrawide screens, zoomed or not", () => {
  for (const [w, h, panel] of [[1366, 768, 320], [1920, 1080, 360], [3440, 1440, 400]]) {
    for (const z of [0.5, 1, 1.5, 2]) {
      const view = { width: (w - panel) / z, height: h / z, screen_width: w, screen_height: h, zoom: z };
      assert.ok(missingWidth(view) > rules.screen_tolerance, `${w}x${h} at ${z}`);
    }
  }
});

test("without sizes to compare, nobody is held back", () => {
  assert.equal(missingWidth(at({ screen_width: 0, screen_height: 0 })), 0);
});

// ------------------------------------------------------------------ zoom or a panel?

test("zooming moves the baseline instead of locking, and a panel still locks after it", () => {
  for (const z of [0.5, 0.9, 1.1, 1.5, 3, 5]) {
    const base = new Baseline(FULL);
    assert.equal(base.compare(zoomed(z), rules.shrink_tolerance), "zoomed", `zoom ${z}`);
    assert.equal(base.compare(zoomed(z), rules.shrink_tolerance), "same");
    const view = zoomed(z);
    assert.equal(base.compare({ ...view, width: Math.round(view.width * 0.8) }, rules.shrink_tolerance), "shrunk");
  }
});

test("in Safari zoom doesn't change devicePixelRatio, and it still isn't a panel", () => {
  const base = new Baseline(at({ zoom: 2 }));
  assert.equal(base.compare(at({ width: 1280, height: 720, zoom: 2 }), rules.shrink_tolerance), "zoomed");
  assert.equal(base.compare(at({ width: 1000, height: 720, zoom: 2 }), rules.shrink_tolerance), "shrunk");
});

test("a panel dragged open a little at a time is still noticed", () => {
  const base = new Baseline(FULL);
  let seen = "";
  for (let width = 1920; width > 1500 && seen !== "shrunk"; width -= 5) {
    seen = base.compare(at({ width }), rules.shrink_tolerance);
    if (seen === "shrunk") assert.ok(width > 1920 * 0.92, `noticed at ${width}`);
  }
  assert.equal(seen, "shrunk");
});

test("losing a sliver, or gaining height, is neither", () => {
  const base = new Baseline(at({ height: 900 }));
  assert.equal(base.compare(at({ height: 1080 }), rules.shrink_tolerance), "same");
  assert.equal(new Baseline(FULL).compare(at({ width: 1880 }), rules.shrink_tolerance), "same");
});

// ------------------------------------------------------------------ locking

test("hiding the page or leaving fullscreen locks at once", () => {
  const hidden = setup();
  hidden.page.visible = false;
  hidden.watch.check();
  assert.deepEqual(hidden.reasons(), ["tab_hidden"]);

  const windowed = setup();
  windowed.page.view = at({ height: 940, fullscreen: false });
  windowed.watch.check();
  assert.deepEqual(windowed.reasons(), ["fullscreen_exit"]);
});

test("a panel locks once it's still there after the second look, with both sizes", () => {
  const { page, left, watch, pass } = setup();
  page.view = at({ width: 1500 });
  page.focused = false; // it takes the focus too, but the size says more
  watch.check();
  pass(rules.recheck_ms - 1);
  assert.equal(left.length, 0);
  pass(1);
  assert.deepEqual(left, [{ reason: "viewport_shrunk", before: FULL, after: at({ width: 1500 }) }]);
});

test("focus lost for a moment is ignored; lost for longer locks", () => {
  const { page, reasons, watch, pass } = setup();
  page.focused = false;
  watch.check();
  pass(200);
  page.focused = true;
  watch.check();
  pass(1000);
  assert.deepEqual(reasons(), []);
  page.focused = false;
  watch.check();
  watch.check(); // more events don't push the second look back
  pass(rules.recheck_ms);
  assert.deepEqual(reasons(), ["window_blur"]);
});

test("zooming during the exam doesn't lock, and the page is told", () => {
  const { page, reasons, watch, pass, zooms } = setup();
  page.view = zoomed(1.5);
  watch.check();
  pass(5000);
  watch.check();
  assert.deepEqual(reasons(), []);
  assert.equal(zooms(), 1);
});

test("the page going away locks, and only the first reason counts", () => {
  const { page, reasons, watch, pass } = setup();
  watch.gone("page_reloaded");
  page.visible = false;
  watch.check();
  watch.gone("page_reloaded");
  pass(1000);
  assert.deepEqual(reasons(), ["page_reloaded"]);
});

test("someone who had already left when the exam began is locked straight away", () => {
  const { reasons } = setup(at({ fullscreen: false }));
  assert.deepEqual(reasons(), ["fullscreen_exit"]);
});

test("nothing locks after stop()", () => {
  const { page, reasons, watch, pass } = setup();
  page.focused = false;
  watch.check();
  watch.stop();
  page.visible = false;
  watch.check();
  pass(1000);
  assert.deepEqual(reasons(), []);
});

// ------------------------------------------------------------------ a drive that only records

function recording() {
  const s = setup();
  s.watch.locks = () => false;
  return s;
}

test("where nothing locks, each exit is told once and the watch goes on", () => {
  const { page, watch, reasons, pass } = recording();
  page.visible = false;
  for (let i = 0; i < 3; i += 1) watch.check();
  assert.deepEqual(reasons(), ["tab_hidden"]);
  page.visible = true;
  watch.check();
  page.visible = false;
  watch.check();
  assert.deepEqual(reasons(), ["tab_hidden", "tab_hidden"], "a second time counts again");
  page.visible = true;
  watch.check();
  page.view = at({ width: 1536 });
  watch.check();
  pass(rules.recheck_ms);
  watch.check();
  pass(rules.recheck_ms);
  assert.deepEqual(reasons().slice(2), ["viewport_shrunk"], "a panel left open is told once");
});

test("where nothing locks, leaving windows is still told while out of fullscreen", () => {
  const { page, watch, reasons, pass } = recording();
  page.view = at({ fullscreen: false, width: 1400, height: 800 });
  watch.check();
  watch.check();
  page.focused = false;
  watch.check();
  pass(rules.recheck_ms);
  page.focused = true;
  watch.check();
  page.focused = false;
  watch.check();
  pass(rules.recheck_ms);
  assert.deepEqual(reasons(), ["fullscreen_exit", "window_blur", "window_blur"]);
});

test("a drive that starts locking again locks the next time", () => {
  const { page, watch, reasons } = recording();
  page.visible = false;
  watch.check();
  page.visible = true;
  watch.check();
  watch.locks = () => true;
  watch.check();
  assert.deepEqual(reasons(), ["tab_hidden"]);
  page.visible = false;
  watch.check();
  page.visible = true;
  watch.check();
  page.visible = false;
  watch.check();
  assert.deepEqual(reasons(), ["tab_hidden", "tab_hidden"], "and then only once");
});
