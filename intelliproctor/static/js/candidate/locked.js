// The locked screen. The questions are already gone from the page; this tells the server why
// (again and again until it hears), sends the photo, and waits. In a drive that forgives a brief
// exit the candidate first gets the chance to go straight back (brief.js). Nothing here can
// unlock the exam: the server decides, or a reviewer does.
import { $, setText } from "../lib/dom.js";
import { sleep } from "../lib/net.js";

const RETRY_MS = 2000;
const BRIEF_POLL_MS = 1000; // while it can still be a brief exit, so the page says when it can't
const PHOTO_ATTEMPTS = 4;

const WHY = {
  tab_hidden: "This page was hidden: another tab was opened, or the window was minimized or covered.",
  fullscreen_exit: "The exam left fullscreen.",
  window_blur: "Another window, app or browser panel was selected.",
  viewport_shrunk: "Something opened beside the exam, such as a browser side panel.",
  page_overlay: "Something covered part of the exam page, such as a browser extension’s panel.",
  phone_confirmed: "The camera saw a phone. Put it out of reach before you go back.",
  page_reloaded: "The exam page was reloaded, closed, or opened again somewhere else.",
  heartbeat_gap: "The exam lost contact with your computer for more than a minute.",
};

/**
 * `report`: the lock to send, or null when the server locked it already. `photo`: a promise of
 * the camera frame at that moment. onBrief(reason, onView) shows the way back while it can still
 * be a brief exit and returns { close }; onWaiting() when it can't, so a reviewer decides.
 * onUnlocked() when the candidate may go back; onFlagged() when this drive only records, so the
 * exam goes on; onEnded() when it's over.
 */
export function showLocked({ api, rules, report = null, photo = null, brief: maybeBrief = false,
                             onBrief, onWaiting, onUnlocked, onFlagged, onEnded }) {
  let over = false;
  let timer = 0;
  let brief = null;
  let known = false; // has the server said how things are?

  function reason(name) {
    setText($("#locked-text"), WHY[name] || "Your exam was locked.");
  }

  function reached(yes) {
    $("#locked-offline").hidden = yes;
  }

  /** The way back to the exam, or (false) the page that waits for a reviewer. */
  function showWayBack(on, name) {
    if (on) {
      brief ??= onBrief(name, (view) => { if (!over) show(view); });
      return;
    }
    if (brief || !known) onWaiting();
    brief?.close();
    brief = null;
    known = true;
    $("#locked-waiting").hidden = false;
    setText($("#locked-title"), "Exam locked.");
    reason(name);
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
      showWayBack(Boolean(view.brief), view.reason);
    } else if (view.resuming) {
      stop();
      onUnlocked();
    } else if (view.flagged) {
      stop();
      onFlagged();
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
    brief?.close();
    brief = null;
  }

  async function keepAsking() {
    if (over) return;
    await poll();
    if (!over) timer = setTimeout(keepAsking, brief ? BRIEF_POLL_MS : rules?.lock?.poll_ms ?? 3000);
  }

  reached(true);
  // Until the server has answered, don't say that a reviewer has to come.
  $("#locked-waiting").hidden = true;
  setText($("#locked-title"), "Exam paused.");
  if (report) {
    if (maybeBrief) showWayBack(true, report.reason);
    else reason(report.reason);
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
