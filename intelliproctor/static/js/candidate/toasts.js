// Gentle, non-blocking notices. One per rule at most; they never steal focus. A notice about an
// ongoing problem stays until the problem clears; one-off notices pass a `ttl` and fade out.
import { $, h } from "../lib/dom.js";

const MAX_VISIBLE = 2;
const MIN_VISIBLE_MS = 2500; // long enough to read even if the condition clears at once

export function createToasts() {
  const region = $("#toasts");
  const active = new Map(); // type -> { el, shownAt, timer }

  function remove(type) {
    const entry = active.get(type);
    if (!entry) return;
    clearTimeout(entry.timer);
    active.delete(type);
    entry.el.dataset.leaving = "";
    setTimeout(() => entry.el.remove(), 220);
  }

  return {
    show(type, message, { ttl = 0, action = null } = {}) {
      remove(type);
      while (active.size >= MAX_VISIBLE) {
        // Drop the oldest, but keep one that needs the candidate to press something.
        const [oldest] = [...active.entries()].find(([, entry]) => !entry.action) ?? [...active.entries()][0];
        remove(oldest);
      }
      const el = h("div", { class: "toast" },
        h("p", {}, message),
        action && h("button", { class: "button button--quiet button--small", type: "button",
                                onclick: action.run }, action.label));
      region.append(el);
      const timer = ttl ? setTimeout(() => remove(type), ttl) : 0;
      active.set(type, { el, action, timer, shownAt: performance.now() });
    },
    clear(type) {
      const entry = active.get(type);
      if (!entry) return;
      const wait = Math.max(0, MIN_VISIBLE_MS - (performance.now() - entry.shownAt));
      clearTimeout(entry.timer);
      entry.timer = setTimeout(() => remove(type), wait);
    },
    clearAll() {
      for (const type of [...active.keys()]) remove(type);
    },
  };
}
