// Finds what a browser extension (or the browser) adds to the exam page, and how much of the page
// it covers. The exam's page is made of the few parts in OURS and never uses frames, custom
// elements or shadow roots, so anything else was added.
//
// What this can't see: a side panel or window of the browser itself (engine/leave-watch.js looks
// for those), something added deep inside the exam's own parts as a plain element, or a layer the
// mouse passes through, whose size can't be measured this way: that one is only reported.
import { coverage, gridPoints, nameOf } from "../engine/overlay.js";

const OURS = "#main, .topbar, .skip-link";
const UNSEEN = new Set(["SCRIPT", "STYLE", "LINK", "META", "TITLE", "BASE", "NOSCRIPT", "TEMPLATE", "HEAD", "BODY"]);
const FRAMES = new Set(["IFRAME", "FRAME", "EMBED", "OBJECT"]);
const XHTML = "http://www.w3.org/1999/xhtml";
const RESCAN_MS = 2000;  // a shadow root added later changes nothing an observer would see
const REMEASURE_MS = 200;
const MAX_NAMES = 20;

function added(el) {
  if (el.namespaceURI !== XHTML || UNSEEN.has(el.tagName)) return false;
  if (el.parentElement === document.documentElement) return true;
  if (el.parentElement === document.body && !el.matches(OURS)) return true;
  return FRAMES.has(el.tagName) || el.tagName.includes("-") || Boolean(el.shadowRoot);
}

const name = (el) => nameOf({ tag: el.tagName.toLowerCase(), id: el.id, src: el.src || el.data });

/**
 * look() answers { share, what }: how much of the page is covered by something added, and by
 * what. onChange() runs when the page's elements change, which is the moment to look again.
 */
export function createOverlayWatch({ onChange = () => {} } = {}) {
  let found = new Set();
  let dirty = true;
  let scannedAt = -Infinity;
  let measuredAt = -Infinity;
  let last = { share: 0, what: null };
  const told = new Set();

  const observer = new MutationObserver(() => {
    dirty = true;
    onChange();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });

  function scan(now) {
    if (!dirty && now - scannedAt < RESCAN_MS) return;
    dirty = false;
    scannedAt = now;
    const next = new Set([...document.querySelectorAll("*")].filter(added));
    if (next.size !== found.size || [...next].some((el) => !found.has(el))) measuredAt = -Infinity;
    found = next;
  }

  function owner(x, y) {
    const top = document.elementFromPoint(x, y);
    if (!top || top.checkVisibility?.({ opacityProperty: true, visibilityProperty: true }) === false) return null;
    for (let el = top; el; el = el.parentElement) if (found.has(el)) return name(el);
    return null;
  }

  return {
    look() {
      const now = performance.now();
      scan(now);
      if (!found.size) return (last = { share: 0, what: null });
      if (now - measuredAt >= REMEASURE_MS) {
        measuredAt = now;
        last = coverage(gridPoints(window.innerWidth, window.innerHeight).map(([x, y]) => owner(x, y)));
      }
      return last;
    },
    /** Names of what was added since the last call, each once. */
    news() {
      const names = [...new Set([...found].map(name))].filter((n) => !told.has(n));
      const fresh = names.slice(0, Math.max(0, MAX_NAMES - told.size));
      for (const n of fresh) told.add(n);
      return fresh;
    },
    close() {
      observer.disconnect();
    },
  };
}
