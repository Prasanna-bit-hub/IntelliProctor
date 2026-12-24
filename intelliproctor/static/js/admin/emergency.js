// Emergency requests: the panel on the sessions list, and the dialog for a reviewer's decision
// (Resume, Decline, and Unlock or End exam for a locked one), which the session detail page
// shares. The server decides what's allowed; this only asks.
import { $, h, setText } from "../lib/dom.js";
import { formatClock, formatDay, SEVERITY_LABEL } from "../lib/format.js";
import { initMagnetic } from "../ui/magnetic.js";
import { adminFetch } from "./http.js";

const RESUME_DROP = 15;

export function minutesAgo(iso) {
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  return `at ${formatClock(iso)}`;
}

// The decisions that say the same whoever they're about.
const PLAIN = {
  unlock: {
    title: (name) => `Unlock ${name}’s exam?`,
    text: (name) => `${name} goes back to fullscreen, passes the check for side panels, and carries on with the answers they saved. ` +
      "The time it was locked is given back.",
    save: "Unlock exam",
  },
  end: {
    title: (name) => `End ${name}’s exam?`,
    text: () => "The answers they saved are marked, and they can’t go on. You can still resume the exam afterwards.",
    save: "End exam",
  },
};
const PATH = { end: "terminate" }; // where it isn't the decision's own name

let shared = null; // one dialog in the page, however many places open it
const listeners = new Set();

/**
 * open("resume" | "decline" | "unlock" | "end", { id, candidate_name, auto_end_below }) shows the dialog;
 * onDone(session) runs after the server accepted the decision.
 */
export function createDecisionDialog({ onDone = () => {} } = {}) {
  listeners.add(onDone);
  shared ||= buildDecisionDialog((session) => { for (const done of listeners) done(session); });
  return shared;
}

function buildDecisionDialog(onDone) {
  const dialog = $("#decision-dialog");
  const note = $("#decision-note");
  let target = null;
  let kind = "resume";

  function open(nextKind, session) {
    kind = nextKind;
    target = session;
    const name = session.candidate_name;
    if (PLAIN[kind]) {
      setText($("#decision-title"), PLAIN[kind].title(name));
      setText($("#decision-text"), PLAIN[kind].text(name));
      setText($("#decision-label"), "Note (optional)");
      setText($("#decision-hint"), "Kept with the decision for other reviewers and the PDF. The candidate doesn’t see it.");
      setText($("#decision-save"), PLAIN[kind].save);
    } else if (kind === "resume") {
      const next = Math.max(0, (session.auto_end_below ?? 50) - RESUME_DROP);
      setText($("#decision-title"), `Resume ${name}’s exam?`);
      setText($("#decision-text"), `${name} redoes the camera check and calibration, then continues with the answers they saved. ` +
        `The time it was stopped is added to their exam. From now on it ends below ${next} integrity, not ${session.auto_end_below ?? 50}. ` +
        "If they closed the page, they can open the exam link again on the same device.");
      setText($("#decision-label"), "Note (optional)");
      setText($("#decision-hint"), "Kept with the decision for other reviewers and the PDF. The candidate doesn’t see it.");
      setText($("#decision-save"), "Resume exam");
    } else {
      setText($("#decision-title"), `Decline ${name}’s request?`);
      setText($("#decision-text"), "The exam stays stopped. The answers they saved are already marked.");
      setText($("#decision-label"), "Note for the candidate");
      setText($("#decision-hint"), "The candidate sees this note, so say what they should do next.");
      setText($("#decision-save"), "Decline request");
    }
    note.value = "";
    note.removeAttribute("aria-invalid");
    setText($("#decision-error"), "");
    dialog.showModal();
  }

  $("#decision-cancel").addEventListener("click", () => dialog.close());
  $("#decision-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = note.value.trim();
    if (kind === "decline" && !text) {
      note.setAttribute("aria-invalid", "true");
      setText($("#decision-error"), "Add a note for the candidate.");
      note.focus();
      return;
    }
    const save = $("#decision-save");
    save.disabled = true;
    try {
      const data = await adminFetch(`/admin/api/sessions/${encodeURIComponent(target.id)}/${PATH[kind] || kind}`,
                                    { method: "POST", json: { note: text } });
      dialog.close();
      onDone(data.session);
    } catch (err) {
      if (err.status !== 401) setText($("#decision-error"), err.message);
    } finally {
      save.disabled = false;
    }
  });

  return { open };
}

function requestItem(r, decide) {
  const s = r.session;
  const who = { id: s.id, candidate_name: s.candidate_name, auto_end_below: r.auto_end_below };
  const stopped = r.stopped_at ? `Stopped ${formatDay(r.stopped_at).toLowerCase()} at ${formatClock(r.stopped_at)}` : "Stopped";
  const resume = h("button", { class: "button button--small", type: "button", onclick: () => decide("resume", who) },
    h("span", { class: "magnetic__label" }, "Resume"));
  initMagnetic(resume);
  return h("li", { class: "request" },
    h("div", { class: "request__who" },
      h("a", { href: `/admin/sessions/${encodeURIComponent(s.id)}` }, s.candidate_name),
      h("span", { class: "sub mono" }, s.candidate_id),
      h("span", { class: "sub" }, s.exam_name),
      h("span", { class: "sub" }, `${stopped}, integrity ${r.score}`),
      h("span", { class: "sub" }, `Asked ${minutesAgo(r.requested_at)}. ${r.resumes_left} ${r.resumes_left === 1 ? "resume" : "resumes"} left.`)),
    h("p", { class: "request__reason" }, r.reason),
    r.events_before.length
      ? h("ul", { class: "request__events", "aria-label": "Events before the stop" },
          r.events_before.map((e) => h("li", {},
            h("span", { class: "request__event" },
              h("span", { class: `sev sev--${e.severity}` }, h("span", { class: "visually-hidden" }, `${SEVERITY_LABEL[e.severity]}: `)),
              e.label),
            h("span", { class: "mono muted" }, formatClock(e.started_at)))))
      : h("p", { class: "muted request__events" }, "No events before the stop."),
    h("div", { class: "request__actions" },
      resume,
      h("button", { class: "button button--quiet button--small", type: "button", onclick: () => decide("decline", who) }, "Decline")));
}

/** The "Emergency requests" panel: hidden when nothing is waiting. */
export function createRequestsPanel(root, { onDecided = () => {} } = {}) {
  const dialog = createDecisionDialog({ onDone: (session) => { onDecided(session); refresh(); } });

  async function refresh() {
    try {
      const { requests } = await adminFetch("/admin/api/emergency");
      root.hidden = requests.length === 0;
      setText($("#requests-count"), `${requests.length} waiting`);
      $("#requests-list").replaceChildren(...requests.map((r) => requestItem(r, dialog.open)));
    } catch (err) {
      if (err.status !== 401) console.warn("emergency requests didn’t load", err);
    }
  }

  return { refresh };
}
