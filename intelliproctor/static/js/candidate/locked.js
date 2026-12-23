// The locked screen. The questions are already gone from the page; this tells the server why
// (again and again until it hears), sends the photo, and waits for a reviewer. Nothing here can
// unlock the exam: it only asks the server whether someone has.
import { $, setText } from "../lib/dom.js";
import { sleep } from "../lib/net.js";

const RETRY_MS = 2000;
const PHOTO_ATTEMPTS = 4;

const WHY = {
  tab_hidden: "This page was hidden: another tab was opened, or the window was minimized or covered.",
  fullscreen_exit: "The exam left fullscreen.",
  window_blur: "Another window, app or browser panel was selected.",
  viewport_shrunk: "Something opened beside the exam, such as a browser side panel.",
  page_overlay: "Something covered part of the exam page, such as a browser extension’s panel.",
  phone_confirmed: "The camera saw a phone. Put it out of reach before you go back.",
  page_reloaded: "The exam page was reloaded, closed, or opened again somewhere else.",
};

/**
 * `report`: the lock to send, or null when the server locked it already. `photo`: a promise of
 * the camera frame at that moment. onUnlocked() when a reviewer let the candidate back in;
 * onEnded() when the exam is over.
 */
export function showLocked({ api, rules, report = null, photo = null, onUnlocked, onEnded }) {
  let over = false;
  let timer = 0;

  function reason(name) {
    setText($("#locked-text"), WHY[name] || "Your exam was locked.");
  }

  function reached(yes) {
    $("#locked-offline").hidden = yes;
  }

  async function deliver() {
    for (;;) {
      try {
        // The first request leaves before anything is awaited: the page may be closing.
        const view = await api.lock(report);
        reached(true);
        return view;
      } catch (err) {
        if (!err.retryable) {
          console.warn("lock refused", err); // already settled, say: the server's word is next
          return null;
        }
        reached(false);
        await sleep(RETRY_MS);
      }
    }
  }

  async function sendPhoto() {
    const blob = await photo;
    for (let attempt = 1; blob && attempt <= PHOTO_ATTEMPTS; attempt += 1) {
      try {
        await api.uploadSnapshot(report.id, blob);
        return;
      } catch (err) {
        if (!err.retryable) return; // it has one, or another lock came first
        await sleep(RETRY_MS * attempt);
      }
    }
  }

  function show(view) {
    if (view.status !== "live") {
      stop();
      onEnded();
    } else if (view.locked) {
      reason(view.reason);
    } else if (view.resuming) {
      stop();
      onUnlocked();
    } else {
      // Unlocked and already going on, but not on this page.
      setText($("#locked-text"), "Your exam is open in another tab or window. You can close this one.");
    }
  }

  async function poll() {
    try {
      const view = await api.lockState();
      if (over) return;
      reached(true);
      show(view);
    } catch (err) {
      if (err.retryable) reached(false);
      else if (!over) { // the session was deleted
        stop();
        onEnded();
      }
    }
  }

  function stop() {
    over = true;
    clearTimeout(timer);
  }

  async function keepAsking() {
    if (over) return;
    await poll();
    if (!over) timer = setTimeout(keepAsking, rules?.lock?.poll_ms ?? 3000);
  }

  reached(true);
  if (report) {
    reason(report.reason);
    api.save({ pendingLock: report }); // survives a reload, if the server hasn't heard yet
    deliver().then((view) => {
      api.save({ pendingLock: null });
      if (photo) sendPhoto().catch(() => {});
      if (over) return;
      if (view) show(view);
      keepAsking();
    });
  } else {
    setText($("#locked-text"), "");
    keepAsking();
  }
  return { stop };
}
