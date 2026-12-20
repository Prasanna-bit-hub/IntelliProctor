// The stopped screen: the server ended the exam (repeated issues, or the connection was lost).
// The candidate can ask a reviewer to let them continue, then waits here for the answer. The page
// asks the server every few seconds; a reload comes back to the same state.
import { $, setText } from "../lib/dom.js";

const POLL_MS = 3000;        // while a reviewer decides
const IDLE_POLL_MS = 10000;  // otherwise: a reviewer can still resume it
const REASON_MAX = 300;

const STOPPED_TEXT = {
  auto_end: "Your exam has been stopped because of repeated proctoring issues.",
  connection_lost: "Your exam was stopped because this page lost its connection to the exam server for too long.",
  admin: "A reviewer ended your exam.",
};

const CLOSED_TEXT = {
  admin: "If you think that’s a mistake, contact whoever runs your exam. If a reviewer lets you continue, this page shows it.",
  other: "You can’t ask to continue this exam. If you need help, contact whoever runs your exam.",
};

/**
 * `view` is the server's GET /emergency reply. onResumed runs when the candidate continues after
 * a reviewer resumed the exam; onLeave when someone else wants to check in on this device.
 */
export function showStopped({ api, view, onResumed, onLeave }) {
  const form = $("#emergency-form");
  const reason = $("#emergency-reason");
  let timer = 0;
  let stopped = false;

  const panels = ["#emergency-start", "#emergency-form", "#emergency-waiting", "#emergency-resumed",
                  "#emergency-declined", "#emergency-closed"];
  function only(...visible) {
    for (const id of panels) $(id).hidden = !visible.includes(id);
  }

  function title(text) {
    setText($("#stopped-title"), `${text}.`);
    document.title = `${text} – IntelliProctor`;
  }

  function render(v) {
    if (v.status === "live") {
      // A reviewer resumed it: the camera check comes first, as at the start.
      clearInterval(timer);
      title("You can carry on");
      setText($("#stopped-text"), "A reviewer has resumed your exam.");
      only("#emergency-resumed");
      $("#emergency-continue").focus();
      return;
    }
    title(v.end_reason === "admin" ? "Exam ended" : "Exam stopped");
    setText($("#stopped-text"), STOPPED_TEXT[v.end_reason] || STOPPED_TEXT.auto_end);
    const request = v.request;
    if (request?.status === "pending") {
      only("#emergency-waiting");
      poll(POLL_MS);
      return;
    }
    poll(IDLE_POLL_MS);
    const shown = [];
    if (request?.status === "declined") {
      setText($("#emergency-note"), request.note || "");
      shown.push("#emergency-declined");
    }
    if (v.can_request) shown.push("#emergency-start");
    else {
      setText($("#emergency-closed"), CLOSED_TEXT[v.end_reason === "admin" ? "admin" : "other"]);
      shown.push("#emergency-closed");
    }
    only(...shown);
  }

  async function refresh() {
    try {
      render(await api.emergency());
    } catch (err) {
      if (!err.retryable) { // the session was deleted
        clearInterval(timer);
        only("#emergency-closed");
        setText($("#emergency-closed"), CLOSED_TEXT.other);
      } // offline: try again on the next tick
    }
  }

  let period = 0;
  function poll(ms) {
    if (stopped || (timer && period === ms)) return;
    clearInterval(timer);
    period = ms;
    timer = setInterval(refresh, ms);
  }

  function count() {
    const n = reason.value.length;
    setText($("#emergency-chars"), `${n} of ${REASON_MAX} characters`);
  }

  $("#emergency-open").addEventListener("click", () => {
    only("#emergency-form", ...(!$("#emergency-declined").hidden ? ["#emergency-declined"] : []));
    reason.focus();
  });
  $("#emergency-cancel").addEventListener("click", () => {
    form.hidden = true;
    $("#emergency-start").hidden = false;
    $("#emergency-open").focus();
  });
  reason.addEventListener("input", () => {
    count();
    reason.removeAttribute("aria-invalid");
    setText($("#emergency-error"), "");
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = reason.value.trim();
    if (!text) {
      reason.setAttribute("aria-invalid", "true");
      setText($("#emergency-error"), "Say briefly what happened.");
      reason.focus();
      return;
    }
    const send = $("#emergency-send");
    send.disabled = true;
    try {
      const v = await api.requestResume(text);
      reason.value = "";
      count();
      render(v);
    } catch (err) {
      setText($("#emergency-error"), err.status === 429
        ? "Too many requests from this exam. Wait a few minutes, then send it again."
        : err.status === 0 ? "Can’t reach the exam server. Check your internet connection, then send it again."
          : err.message);
      if (err.status === 409) refresh(); // someone already decided, or nothing is left to ask for
    } finally {
      send.disabled = false;
    }
  });
  $("#emergency-continue").addEventListener("click", onResumed);
  $("#stopped-new").addEventListener("click", onLeave);

  count();
  render(view);
  return {
    stop() {
      stopped = true;
      clearInterval(timer);
    },
  };
}
