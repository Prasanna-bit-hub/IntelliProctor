// A brief exit, in a drive that forgives one: back to fullscreen, and the exam goes on. The
// questions are already gone from the page. This page only says how it looks now; the server
// decides, by its own clock, whether that was soon enough. When it wasn't, locked.js takes over.
import { enterFullscreen } from "../detectors/browser-events.js";
import { $, setText } from "../lib/dom.js";
import { sleep } from "../lib/net.js";
import { createGate } from "./gate.js";

const RETRY_MS = 700;
const LEDE = {
  heartbeat_gap: "Your connection dropped for a moment. Go back to fullscreen to continue. This was recorded.",
};
const NOW = {
  off: "", // the button says it
  beside: "Something is taking up space beside this page, such as a browser side panel. Close it to continue.",
  over: "Something is covering part of this page, such as a browser extension’s panel. Close it to continue.",
  elsewhere: "Click this page to continue.",
};

/** onView(view) gets the server's answer. close() when the page moves on. */
export function showBrief({ api, rules, reason, onView }) {
  const off = new AbortController();
  const full = $("#brief-fullscreen");
  const status = $("#brief-status");
  let asking = false;

  async function ask() {
    asking = true;
    try {
      const view = await api.lockReturn(gate.measure());
      if (!off.signal.aborted) onView(view);
    } catch (err) {
      if (off.signal.aborted) return;
      setText(status, err.status === 0
        ? "Can’t reach the exam server. Check your internet connection; we keep trying."
        : err.message);
      await sleep(RETRY_MS); // moved again, or offline
    } finally {
      asking = false;
    }
  }

  const gate = createGate({
    rules,
    focus: true,
    onState({ now, settled }) {
      full.hidden = now !== "off";
      if (asking) return;
      setText(status, now === "clear" ? "One moment…" : NOW[now]);
      if (now === "clear" && settled) ask();
    },
  });

  full.addEventListener("click", async () => {
    if (!await enterFullscreen()) {
      setText(status, "Your browser didn’t go into fullscreen. Try again, or press F11 to leave its own fullscreen first.");
    }
    gate.update();
  }, { signal: off.signal });
  setText($("#brief-text"), LEDE[reason] || "Go back to fullscreen to continue. This was recorded.");
  gate.update();
  return {
    close() {
      off.abort();
      gate.close();
    },
  };
}
