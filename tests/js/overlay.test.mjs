// How much of the exam page something else covers, what it's called, and when that locks.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { LeaveWatch } from "../../intelliproctor/static/js/engine/leave-watch.js";
import { coverage, gridPoints, nameOf } from "../../intelliproctor/static/js/engine/overlay.js";

const { lock } = JSON.parse(readFileSync(new URL("../../intelliproctor/rules.json", import.meta.url), "utf8"));
const VIEW = { width: 1920, height: 1080, screen_width: 1920, screen_height: 1080, zoom: 1, fullscreen: true };

/** The share of a 1920 × 1080 page that a box covers, as the grid sees it. */
const boxShare = (x, y, w, h) => coverage(gridPoints(1920, 1080).map(([px, py]) =>
  (px >= x && px < x + w && py >= y && py < y + h ? "helper" : null))).share;

test("the grid measures a panel's share of the page", () => {
  assert.equal(boxShare(0, 0, 1920, 1080), 1);
  assert.equal(boxShare(1920, 0, 400, 1080), 0);
  assert.ok(Math.abs(boxShare(1500, 0, 420, 1080) - 420 / 1920) < 0.04);
});

test("a chat panel locks and a small button doesn't", () => {
  assert.ok(boxShare(1500, 400, 400, 640) >= lock.overlay_share);
  assert.ok(boxShare(1840, 1000, 56, 56) < lock.overlay_share);
});

test("the biggest one is named", () => {
  assert.deepEqual(coverage(["a", "b", "b", null]), { share: 0.75, what: "b" });
  assert.deepEqual(coverage([]), { share: 0, what: null });
});

test("names say where a frame comes from, and nothing more of its address", () => {
  assert.equal(nameOf({ tag: "iframe", src: "chrome-extension://abcd/panel.html?user=ada" }), "iframe from chrome-extension://abcd");
  assert.equal(nameOf({ tag: "iframe", id: "x", src: "https://ai.example/chat?q=1" }), "iframe#x from ai.example");
  assert.equal(nameOf({ tag: "side-helper", src: "not an address" }), "side-helper");
  assert.equal(nameOf({ tag: "div", id: "a".repeat(200) }).length, 80);
});

/** A watch on a pretend page whose overlay and focus can change. */
function watching() {
  const page = { visible: true, focused: true, view: VIEW, overlay: { share: 0, what: null } };
  const left = [];
  let blips = 0;
  let second = null;
  const watch = new LeaveWatch({
    rules: lock, measure: () => ({ ...page }), onLeave: (reason, details) => left.push([reason, details.meta]),
    onBlip: () => { blips += 1; }, setTimer: (fn) => { second = fn; return 1; }, clearTimer: () => { second = null; },
  });
  watch.start();
  return { page, left, watch, blips: () => blips, secondLook: () => { const fn = second; second = null; fn?.(); } };
}

test("an overlay that's still there at the second look locks, and says what it was", () => {
  const { page, left, watch, secondLook } = watching();
  page.overlay = { share: 0.3, what: "side-helper" };
  watch.check();
  assert.deepEqual(left, []);
  secondLook();
  assert.deepEqual(left, [["page_overlay", { share: 0.3, what: "side-helper" }]]);
});

test("one that's gone by then doesn't, nor does a small one", () => {
  const { page, left, watch, secondLook, blips } = watching();
  page.overlay = { share: 0.3, what: "side-helper" };
  watch.check();
  page.overlay = { share: 0, what: null };
  secondLook();
  page.overlay = { share: lock.overlay_share / 2, what: "badge" };
  watch.check();
  secondLook();
  assert.deepEqual(left, []);
  assert.equal(blips(), 0);
});

test("focus that comes straight back is noted, not locked", () => {
  const { page, left, watch, secondLook, blips } = watching();
  page.focused = false;
  watch.check();
  page.focused = true;
  watch.check();
  secondLook();
  assert.deepEqual(left, []);
  assert.equal(blips(), 1);
});
